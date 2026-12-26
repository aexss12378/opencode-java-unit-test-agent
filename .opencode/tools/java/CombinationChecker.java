import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.MethodTree;
import com.sun.source.tree.VariableTree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.TreePath;
import com.sun.source.util.TreePathScanner;
import com.sun.source.util.Trees;
import java.io.IOException;
import java.io.StringWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.stream.Collectors;
import javax.lang.model.element.Element;
import javax.lang.model.element.ElementKind;
import javax.lang.model.element.Modifier;
import javax.lang.model.element.TypeElement;
import javax.lang.model.type.DeclaredType;
import javax.lang.model.type.TypeKind;
import javax.lang.model.type.TypeMirror;
import javax.tools.JavaCompiler;
import javax.tools.StandardJavaFileManager;
import javax.tools.StandardLocation;
import javax.tools.ToolProvider;

/**
 * 執行候選測試，記錄受測類別的方法實際收到哪些 enum 與 boolean 參數。
 *
 * <p>做法是在暫存的受測類別中，於方法開頭插入記錄程式；不修改正式原始碼。
 * 只能使用 Java 8 的語法與 API，因為它會以受測專案的 JDK 編譯與執行。
 *
 * <p>參數依序為：原始檔、候選測試類別、測試 classpath、暫存目錄、
 * {@code MutationTestRunner.java} 的路徑。結果以單行 JSON 寫到標準輸出。
 */
public final class CombinationChecker {

    private static final String RECORDER_PACKAGE = "opencodecombinations";
    private static final String RECORDER = "package " + RECORDER_PACKAGE + ";\n"
            + "public final class Recorder {\n"
            + "    private static final java.util.Set<String> SEEN = new java.util.HashSet<String>();\n"
            + "    public static synchronized void record(int method, Object... values) {\n"
            + "        StringBuilder line = new StringBuilder().append(method);\n"
            + "        for (Object value : values) {\n"
            + "            if (value == null) {\n"
            + "                return;\n"
            + "            }\n"
            + "            line.append('\\t').append(value instanceof Enum ? ((Enum<?>) value).name() : value);\n"
            + "        }\n"
            + "        if (SEEN.add(line.toString())) {\n"
            + "            try {\n"
            // 測試執行程式會直接結束 JVM，因此每筆都立即寫入。
            + "                java.nio.file.Files.write(\n"
            + "                        java.nio.file.Paths.get(System.getProperty(\"" + RECORDER_PACKAGE + "\")),\n"
            + "                        line.append('\\n').toString().getBytes(\"UTF-8\"),\n"
            + "                        java.nio.file.StandardOpenOption.CREATE,\n"
            + "                        java.nio.file.StandardOpenOption.APPEND);\n"
            + "            } catch (java.io.IOException exception) {\n"
            + "                throw new java.io.UncheckedIOException(exception);\n"
            + "            }\n"
            + "        }\n"
            + "    }\n"
            + "}\n";

    private static final class Method {
        private String name;
        private long line;
        private int bodyStart;
        private final List<String> parameters = new ArrayList<>();
        private final List<String> types = new ArrayList<>();
        private final List<List<String>> constants = new ArrayList<>();
    }

    private CombinationChecker() {
    }

    public static void main(String[] arguments) throws Exception {
        Path sourceFile = Paths.get(arguments[0]);
        String candidateClass = arguments[1];
        String classpath = arguments[2];
        Path work = Paths.get(arguments[3]);
        Path runnerSource = Paths.get(arguments[4]);

        String source = MutationTester.readTarget(sourceFile);
        List<Method> methods = methods(sourceFile, source, classpath);
        if (methods.isEmpty()) {
            System.out.println("{\"methods\":[]}");
            return;
        }

        StringBuilder instrumented = new StringBuilder(source);
        for (int index = methods.size() - 1; index >= 0; index--) {
            Method method = methods.get(index);
            instrumented.insert(method.bodyStart, RECORDER_PACKAGE + ".Recorder.record(" + index + ", "
                    + String.join(", ", method.parameters) + ");");
        }
        Path runner = Files.createDirectories(work.resolve("runner"));
        Path classes = Files.createDirectories(work.resolve("classes"));
        String recorded = work.resolve("recorded.txt").toString();
        String separator = System.getProperty("path.separator");
        String error = MutationTester.compile(
                runnerSource, MutationTester.read(runnerSource), classpath, runner);
        if (error == null) {
            error = MutationTester.compile(
                    work.resolve("Recorder.java"), RECORDER, classpath, classes);
        }
        if (error == null) {
            error = MutationTester.compile(
                    sourceFile, instrumented.toString(), classes + separator + classpath, classes);
        }
        if (error != null) {
            MutationTester.fail("無法編譯用來記錄參數的受測類別：" + error);
            return;
        }
        MutationTester.Outcome outcome = MutationTester.run(
                candidateClass, classpath, runner, classes, MutationTester.BASELINE_TIMEOUT_MILLIS,
                "-D" + RECORDER_PACKAGE + "=" + recorded);
        if (outcome != MutationTester.Outcome.SURVIVED) {
            MutationTester.fail("候選測試在 Maven 通過，但在記錄參數的環境中沒有通過");
            return;
        }

        List<List<String>> observed = new ArrayList<>();
        for (int index = 0; index < methods.size(); index++) {
            observed.add(new ArrayList<>());
        }
        if (Files.exists(Paths.get(recorded))) {
            for (String line : Files.readAllLines(Paths.get(recorded), StandardCharsets.UTF_8)) {
                List<String> values = Arrays.asList(line.split("\t"));
                observed.get(Integer.parseInt(values.get(0))).add(array(values.subList(1, values.size())));
            }
        }
        List<String> results = new ArrayList<>();
        for (int index = 0; index < methods.size(); index++) {
            Method method = methods.get(index);
            results.add("{\"method\":" + MutationTester.quote(method.name)
                    + ",\"line\":" + method.line
                    + ",\"parameters\":" + array(method.parameters)
                    + ",\"types\":" + array(method.types)
                    + ",\"constants\":[" + method.constants.stream()
                            .map(CombinationChecker::array).collect(Collectors.joining(",")) + "]"
                    + ",\"observed\":[" + String.join(",", observed.get(index)) + "]}");
        }
        System.out.println("{\"methods\":[" + String.join(",", results) + "]}");
    }

    private static String array(List<String> values) {
        return values.stream().map(MutationTester::quote).collect(Collectors.joining(",", "[", "]"));
    }

    /** 找出參數含有 enum 或 boolean 的非 private 方法；private 方法只能經由它們執行。 */
    private static List<Method> methods(Path file, String source, String classpath) throws IOException {
        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        StandardJavaFileManager files =
                compiler.getStandardFileManager(null, null, StandardCharsets.UTF_8);
        files.setLocation(StandardLocation.CLASS_PATH, MutationTester.classpathFiles(classpath));
        JavacTask task = (JavacTask) compiler.getTask(
                new StringWriter(), files, null, MutationTester.options(classpath), null,
                Collections.singletonList(MutationTester.memorySource(file, source)));
        CompilationUnitTree unit = task.parse().iterator().next();
        // 分析之後 Lombok 會加入原始碼沒有的方法，因此先記下實際寫出的方法。
        List<TreePath> written = new ArrayList<>();
        new TreePathScanner<Void, Void>() {
            @Override
            public Void visitMethod(MethodTree tree, Void unused) {
                if (tree.getBody() != null && tree.getReturnType() != null) {
                    written.add(getCurrentPath());
                }
                return super.visitMethod(tree, unused);
            }
        }.scan(unit, null);
        task.analyze();

        Trees trees = Trees.instance(task);
        SourcePositions positions = trees.getSourcePositions();
        List<Method> methods = new ArrayList<>();
        for (TreePath path : written) {
            MethodTree tree = (MethodTree) path.getLeaf();
            Element element = trees.getElement(path);
            if (element == null || element.getModifiers().contains(Modifier.PRIVATE)) {
                continue;
            }
            Method method = new Method();
            method.name = tree.getName().toString();
            int start = (int) positions.getStartPosition(unit, tree);
            method.line = source.substring(0, start).chars().filter(value -> value == '\n').count() + 1;
            method.bodyStart = (int) positions.getStartPosition(unit, tree.getBody()) + 1;
            for (VariableTree parameter : tree.getParameters()) {
                addParameter(method, parameter, trees.getTypeMirror(new TreePath(path, parameter)));
            }
            if (!method.parameters.isEmpty()) {
                methods.add(method);
            }
        }
        methods.sort((first, second) -> Integer.compare(first.bodyStart, second.bodyStart));
        return methods;
    }

    private static void addParameter(Method method, VariableTree parameter, TypeMirror type) {
        if (type == null) {
            return;
        }
        List<String> constants = new ArrayList<>();
        String name = type.toString();
        if (type.getKind() == TypeKind.BOOLEAN) {
            constants.addAll(Arrays.asList("false", "true"));
        } else if (type.getKind() == TypeKind.DECLARED) {
            TypeElement element = (TypeElement) ((DeclaredType) type).asElement();
            name = element.getQualifiedName().toString();
            if (name.equals("java.lang.Boolean")) {
                constants.addAll(Arrays.asList("false", "true"));
            } else if (element.getKind() == ElementKind.ENUM) {
                for (Element member : element.getEnclosedElements()) {
                    if (member.getKind() == ElementKind.ENUM_CONSTANT) {
                        constants.add(member.getSimpleName().toString());
                    }
                }
            }
        }
        if (!constants.isEmpty()) {
            method.parameters.add(parameter.getName().toString());
            method.types.add(name);
            method.constants.add(constants);
        }
    }
}
