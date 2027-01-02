import com.sun.source.tree.BinaryTree;
import com.sun.source.tree.BlockTree;
import com.sun.source.tree.ClassTree;
import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.ConditionalExpressionTree;
import com.sun.source.tree.ExpressionStatementTree;
import com.sun.source.tree.ExpressionTree;
import com.sun.source.tree.IdentifierTree;
import com.sun.source.tree.IfTree;
import com.sun.source.tree.LambdaExpressionTree;
import com.sun.source.tree.MemberSelectTree;
import com.sun.source.tree.MethodInvocationTree;
import com.sun.source.tree.MethodTree;
import com.sun.source.tree.ParenthesizedTree;
import com.sun.source.tree.ReturnTree;
import com.sun.source.tree.StatementTree;
import com.sun.source.tree.Tree;
import com.sun.source.tree.VariableTree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.TreePath;
import com.sun.source.util.TreePathScanner;
import com.sun.source.util.Trees;
import java.io.File;
import java.io.IOException;
import java.io.StringWriter;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.TreeMap;
import java.util.concurrent.TimeUnit;
import java.util.stream.Collectors;
import javax.lang.model.element.Element;
import javax.lang.model.element.ElementKind;
import javax.lang.model.element.ExecutableElement;
import javax.lang.model.element.Modifier;
import javax.lang.model.element.TypeElement;
import javax.lang.model.type.DeclaredType;
import javax.lang.model.type.TypeKind;
import javax.lang.model.type.TypeMirror;
import javax.tools.JavaCompiler;
import javax.tools.JavaFileObject;
import javax.tools.SimpleJavaFileObject;
import javax.tools.StandardJavaFileManager;
import javax.tools.StandardLocation;
import javax.tools.ToolProvider;

/**
 * 執行候選測試，記錄受測類別的方法實際收到哪些 enum 與 boolean 參數，
 * 以及收到的物件和受測物件自己處於哪些狀態。
 *
 * <p>做法是在暫存的受測類別中，於方法與寫成欄位的 lambda 開頭插入記錄程式；不修改正式原始碼。
 * 只能使用 Java 8 的語法與 API，因為它會以受測專案的 JDK 編譯與執行。
 *
 * <p>參數依序為：原始檔、候選測試類別、測試 classpath、暫存目錄、
 * {@code CandidateTestRunner.java} 的路徑、{@code Recorder.java} 的路徑。結果以單行 JSON 寫到標準輸出。
 */
public final class CombinationChecker {

    private static final long TIMEOUT_MILLIS = 120_000;
    private static final String RECORDER_PACKAGE = "opencodecombinations";

    private static final class Method {
        private String name;
        private String packageName;
        /** 所在類別的執行期名稱；內部類別以 {@code $} 分隔。 */
        private String className;
        /** 只有一個動作、沒有回傳值，例如 setter。 */
        private boolean single;
        private long line;
        private int bodyStart;
        /** 本體右大括號的位置；{@code -1} 表示無法加上記錄結果的程式，不核對結果。 */
        private int bodyEnd = -1;
        /** 每個 {@code return} 的運算式起訖位置。 */
        private final List<int[]> returns = new ArrayList<>();
        /** 要記錄狀態的變數；非靜態方法包含 {@code this}。 */
        private final List<String> objects = new ArrayList<>();
        /** 有值時就是這個方法結果的狀態，例如 null 當成 false 的 getter 所回傳的欄位。 */
        private final List<String> echoes = new ArrayList<>();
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
        Path recorderSource = Paths.get(arguments[5]);

        // 有第七個參數時，改為列出每個測試傳入的內容與結果，不核對組合。
        boolean inputs = arguments.length > 6;

        String source = readTarget(sourceFile);
        List<Method> methods = methods(sourceFile, source, classpath);
        if (methods.isEmpty()) {
            System.out.println(inputs ? "{\"inputs\":[]}" : "{\"methods\":[],\"crashes\":[]}");
            return;
        }

        Path runner = Files.createDirectories(work.resolve("runner"));
        Path classes = Files.createDirectories(work.resolve("classes"));
        Path recorded = work.resolve("recorded.txt");
        String separator = System.getProperty("path.separator");
        String error = compile(
                runnerSource, read(runnerSource), classpath, runner);
        if (error == null) {
            error = compile(recorderSource, read(recorderSource), classpath, classes);
        }
        if (error == null) {
            error = compile(sourceFile, instrument(source, methods), classes + separator + classpath, classes);
            if (error != null) {
                // 少數寫法包住回傳值後無法編譯，例如回傳 byte 常數；找出是哪些方法，其他方法照樣核對結果。
                dropUnwrappable(sourceFile, source, methods, classes + separator + classpath, classes);
                error = compile(sourceFile, instrument(source, methods), classes + separator + classpath, classes);
            }
        }
        // 只有物件狀態要核對的類別，讀不到狀態時照樣驗證其他項目。
        boolean required = methods.stream().anyMatch(method -> !method.parameters.isEmpty());
        if (error != null && required) {
            fail("無法編譯用來記錄參數的受測類別：" + error);
            return;
        }
        String output = "-D" + RECORDER_PACKAGE + "=" + recorded;
        String test = "-D" + RECORDER_PACKAGE + ".test=" + candidateClass;
        String project = projectPackage(methods.get(0).packageName);
        boolean statesRead = error == null && project != null && passes(candidateClass, classpath, runner, classes,
                output, test, "-D" + RECORDER_PACKAGE + ".project=" + project,
                "-D" + RECORDER_PACKAGE + ".inputs=" + inputs);
        if (inputs) {
            if (!statesRead) {
                fail("無法記錄每個測試傳入的內容" + (error == null ? "" : "：" + error));
                return;
            }
            List<String> lines = Files.exists(recorded)
                    ? Files.readAllLines(recorded, StandardCharsets.UTF_8) : new ArrayList<>();
            System.out.println("{\"inputs\":[" + lines.stream()
                    .map(line -> array(Arrays.asList(line.split("\t", -1)).subList(1, 4)))
                    .collect(Collectors.joining(",")) + "]}");
            return;
        }
        if (!statesRead) {
            // 讀取狀態會呼叫專案的方法，可能影響測試；這時改成只記錄參數。
            Files.deleteIfExists(recorded);
            if (required && !passes(candidateClass, classpath, runner, classes, output, test)) {
                fail("候選測試在 Maven 通過，但在記錄參數的環境中沒有通過");
                return;
            }
        }

        List<List<String>> observed = new ArrayList<>();
        List<List<String>> states = new ArrayList<>();
        List<List<String>> calls = new ArrayList<>();
        List<String> crashes = new ArrayList<>();
        for (int index = 0; index < methods.size(); index++) {
            observed.add(new ArrayList<>());
            states.add(new ArrayList<>());
            calls.add(new ArrayList<>());
        }
        if (Files.exists(recorded)) {
            List<String> lines = Files.readAllLines(recorded, StandardCharsets.UTF_8);
            Set<List<String>> readable = statesRead ? readable(lines, methods, classpath, project) : new HashSet<>();
            for (String line : lines) {
                List<String> values = Arrays.asList(line.split("\t", -1));
                if (values.get(0).equals("crash")) {
                    crashes.add(array(values.subList(1, values.size())));
                    continue;
                }
                int index = Integer.parseInt(values.get(1));
                if (values.get(0).equals("values")) {
                    observed.get(index).add(array(values.subList(2, values.size())));
                } else if (values.get(0).equals("call")) {
                    List<String> seen = new ArrayList<>();
                    int details = 4 + 3 * Integer.parseInt(values.get(3));
                    for (int position = 4; position < details; position += 3) {
                        if (readable.contains(Arrays.asList(
                                values.get(1), values.get(position), values.get(position + 1)))) {
                            seen.add(array(values.subList(position, position + 3)));
                        }
                    }
                    calls.get(index).add("{\"outcome\":" + quote(values.get(2))
                            + ",\"states\":[" + String.join(",", seen)
                            + "],\"details\":" + array(values.subList(details, values.size())) + "}");
                } else if (readable.contains(values.subList(1, 4))) {
                    states.get(index).add("{\"object\":" + quote(values.get(2))
                            + ",\"property\":" + quote(values.get(3))
                            + ",\"value\":" + quote(values.get(4))
                            + ",\"constants\":" + array(values.subList(8, values.size())) + "}");
                }
            }
        }
        List<String> results = new ArrayList<>();
        for (int index = 0; index < methods.size(); index++) {
            Method method = methods.get(index);
            results.add("{\"method\":" + quote(method.name)
                    + ",\"line\":" + method.line
                    + ",\"parameters\":" + array(method.parameters)
                    + ",\"types\":" + array(method.types)
                    + ",\"constants\":[" + method.constants.stream()
                            .map(CombinationChecker::array).collect(Collectors.joining(",")) + "]"
                    + ",\"observed\":[" + String.join(",", observed.get(index)) + "]"
                    + ",\"objects\":" + array(method.objects)
                    + ",\"echoes\":" + array(method.echoes)
                    + ",\"states\":"
                    + (statesRead ? "[" + String.join(",", states.get(index)) + "]" : "null")
                    + ",\"calls\":"
                    + (method.bodyEnd < 0 ? "null" : "[" + String.join(",", calls.get(index)) + "]") + "}");
        }
        System.out.println("{\"methods\":[" + String.join(",", results)
                + "],\"crashes\":[" + String.join(",", crashes) + "]}");
    }

    /**
     * 要核對的狀態，每項依序為方法編號、物件、屬性。
     *
     * <p>同一個類別的其他方法會讀的狀態也要核對：這個方法現在沒讀，正是誤加條件時最容易用到的。
     * 整個類別都不讀的狀態則和它的規則無關。setter 這種只有一個動作的方法，只看自己讀的。
     */
    private static Set<List<String>> readable(
            List<String> lines, List<Method> methods, String classpath, String project) throws IOException {
        StateReads reads = new StateReads(classpath, project);
        Set<List<String>> result = new HashSet<>();
        for (String line : lines) {
            List<String> values = Arrays.asList(line.split("\t", -1));
            if (values.get(0).equals("state") && !result.contains(values.subList(1, 4))) {
                Method method = methods.get(Integer.parseInt(values.get(1)));
                // 沒有類別的是參數本身。
                if (values.get(5).isEmpty() || reads.canRead(
                        method.className, method.single ? method.name : null, values.get(5), values.get(6), values.get(7))) {
                    result.add(new ArrayList<>(values.subList(1, 4)));
                }
            }
        }
        return result;
    }

    /** 逐一確認每個方法包住回傳值後能不能編譯，不能的就不核對結果。 */
    private static void dropUnwrappable(
            Path file, String source, List<Method> methods, String classpath, Path output) throws IOException {
        List<Integer> ends = methods.stream().map(method -> method.bodyEnd).collect(Collectors.toList());
        for (int index = 0; index < methods.size(); index++) {
            for (Method method : methods) {
                method.bodyEnd = -1;
            }
            methods.get(index).bodyEnd = ends.get(index);
            if (ends.get(index) >= 0
                    && compile(file, instrument(source, methods), classpath, output) != null) {
                ends.set(index, -1);
            }
        }
        for (int index = 0; index < methods.size(); index++) {
            methods.get(index).bodyEnd = ends.get(index);
        }
    }

    /** 插入記錄程式；能包住回傳值的方法連每次呼叫的結果一起記錄。 */
    private static String instrument(String source, List<Method> methods) {
        // 由後往前插入，前面的位置才不會移動。
        TreeMap<Integer, String> insertions = new TreeMap<>(Collections.reverseOrder());
        for (int index = 0; index < methods.size(); index++) {
            Method method = methods.get(index);
            StringBuilder calls = new StringBuilder();
            if (!method.parameters.isEmpty()) {
                calls.append(RECORDER_PACKAGE).append(".Recorder.record(").append(index).append(", ")
                        .append(String.join(", ", method.parameters)).append(");");
            }
            String names = method.objects.stream()
                    .map(name -> "\"" + name + "\"").collect(Collectors.joining(", "));
            String call = RECORDER_PACKAGE + ".Recorder.states(" + index + ", new String[] {" + names
                    + "}, new Object[] {" + String.join(", ", method.objects) + "});";
            if (method.bodyEnd >= 0) {
                String variable = "opencodeStates" + index;
                calls.append("final Object ").append(variable).append(" = ").append(call).append("try {");
                for (int[] range : method.returns) {
                    insertions.merge(range[0],
                            RECORDER_PACKAGE + ".Recorder.returned(" + variable + ", ", String::concat);
                    insertions.merge(range[1], ")", String::concat);
                }
                insertions.merge(method.bodyEnd, "} catch (Throwable opencodeThrown" + index + ") {"
                        + RECORDER_PACKAGE + ".Recorder.thrown(" + variable + ", opencodeThrown" + index + "); throw opencodeThrown" + index + ";}", String::concat);
            } else {
                calls.append(call);
            }
            insertions.merge(method.bodyStart, calls.toString(), String::concat);
        }
        StringBuilder result = new StringBuilder(source);
        insertions.forEach(result::insert);
        return result.toString();
    }

    /** 專案自己的套件開頭，例如 {@code com.example.}；第三方物件的狀態不核對。 */
    static String projectPackage(String name) {
        if (name.isEmpty()) {
            return null;
        }
        String[] parts = name.split("\\.");
        return parts[0] + "." + (parts.length > 1 ? parts[1] + "." : "");
    }

    private static String array(List<String> values) {
        return values.stream().map(CombinationChecker::quote).collect(Collectors.joining(",", "[", "]"));
    }

    /** 找出非 private 的方法與寫成欄位的 lambda；private 方法只能經由它們執行。 */
    private static List<Method> methods(Path file, String source, String classpath) throws IOException {
        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        StandardJavaFileManager files =
                compiler.getStandardFileManager(null, null, StandardCharsets.UTF_8);
        files.setLocation(StandardLocation.CLASS_PATH, classpathFiles(classpath));
        JavacTask task = (JavacTask) compiler.getTask(
                new StringWriter(), files, null, options(classpath), null,
                Collections.singletonList(memorySource(file, source)));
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

            @Override
            public Void visitVariable(VariableTree tree, Void unused) {
                // 業務規則常寫成靜態常數的 lambda；只有一個運算式的沒有地方插入記錄程式。
                if (tree.getInitializer() instanceof LambdaExpressionTree
                        && getCurrentPath().getParentPath().getLeaf() instanceof ClassTree
                        && ((LambdaExpressionTree) tree.getInitializer()).getBody() instanceof BlockTree) {
                    written.add(getCurrentPath());
                }
                return super.visitVariable(tree, unused);
            }
        }.scan(unit, null);
        task.analyze();

        Trees trees = Trees.instance(task);
        SourcePositions positions = trees.getSourcePositions();
        // equals 常把逐欄比對交給另一個方法，例如 sameValueAs；兩者一樣不核對。
        Set<Element> comparisons = new HashSet<>();
        for (TreePath path : written) {
            if (path.getLeaf() instanceof MethodTree && isObjectMethod((MethodTree) path.getLeaf())
                    && ((MethodTree) path.getLeaf()).getName().contentEquals("equals")) {
                new TreePathScanner<Void, Void>() {
                    @Override
                    public Void visitMethodInvocation(MethodInvocationTree call, Void unused) {
                        if (call.getMethodSelect() instanceof IdentifierTree && call.getArguments().size() == 1) {
                            comparisons.add(trees.getElement(new TreePath(getCurrentPath(), call.getMethodSelect())));
                        }
                        return super.visitMethodInvocation(call, unused);
                    }
                }.scan(path, null);
            }
        }
        List<Method> methods = new ArrayList<>();
        for (TreePath path : written) {
            Element element = trees.getElement(path);
            if (element == null || element.getModifiers().contains(Modifier.PRIVATE)) {
                continue;
            }
            Tree tree = path.getLeaf();
            boolean isMethod = tree instanceof MethodTree;
            if (isMethod && (isGetter((MethodTree) tree) || isConvertedField(trees, path)
                    || isObjectMethod((MethodTree) tree)
                    || comparisons.contains(element))) {
                continue;
            }
            LambdaExpressionTree lambda =
                    isMethod ? null : (LambdaExpressionTree) ((VariableTree) tree).getInitializer();
            Tree body = isMethod ? ((MethodTree) tree).getBody() : lambda.getBody();
            Method method = new Method();
            method.name = element.getSimpleName().toString();
            method.className = task.getElements().getBinaryName((TypeElement) element.getEnclosingElement()).toString();
            method.single = isMethod && isSingleAction((MethodTree) tree);
            method.packageName = unit.getPackageName() == null ? "" : unit.getPackageName().toString();
            int start = (int) positions.getStartPosition(unit, tree);
            method.line = source.substring(0, start).chars().filter(value -> value == '\n').count() + 1;
            method.bodyStart = (int) positions.getStartPosition(unit, body) + 1;
            for (VariableTree parameter
                    : isMethod ? ((MethodTree) tree).getParameters() : lambda.getParameters()) {
                method.objects.add(parameter.getName().toString());
                if (isMethod) {
                    addParameter(method, parameter, trees.getTypeMirror(new TreePath(path, parameter)));
                }
            }
            if (isMethod && !element.getModifiers().contains(Modifier.STATIC)) {
                method.objects.add("this");
                addEchoes(method, path);
            }
            method.bodyEnd = (int) positions.getEndPosition(unit, body) - 1;
            new TreePathScanner<Void, Void>() {
                @Override
                public Void visitReturn(ReturnTree returned, Void unused) {
                    if (returned.getExpression() != null) {
                        int[] range = {(int) positions.getStartPosition(unit, returned.getExpression()),
                                (int) positions.getEndPosition(unit, returned.getExpression())};
                        if (range[0] < 0 || range[1] < 0) {
                            // Lombok 改寫過的運算式沒有位置。
                            method.bodyEnd = -1;
                        }
                        method.returns.add(range);
                    }
                    return null;
                }

                @Override
                public Void visitLambdaExpression(LambdaExpressionTree inner, Void unused) {
                    return null;
                }

                @Override
                public Void visitClass(ClassTree inner, Void unused) {
                    return null;
                }
            }.scan(new TreePath(path, body), null);
            if (!method.objects.isEmpty()) {
                methods.add(method);
            }
        }
        methods.sort((first, second) -> Integer.compare(first.bodyStart, second.bodyStart));
        return methods;
    }

    /**
     * 只回傳欄位的方法沒有判斷：回傳值就是狀態本身，要求每種狀態配每種結果只會列出不可能的組合。
     * 欄位的值由設定它的方法負責測試。
     */
    private static boolean isGetter(MethodTree method) {
        if (!method.getParameters().isEmpty() || method.getBody().getStatements().size() != 1
                || !(method.getBody().getStatements().get(0) instanceof ReturnTree)) {
            return false;
        }
        Tree value = ((ReturnTree) method.getBody().getStatements().get(0)).getExpression();
        if (value instanceof MethodInvocationTree) {
            // 例如 getId() 直接轉給 getOrderId()，由那個方法負責。
            MethodInvocationTree call = (MethodInvocationTree) value;
            return call.getArguments().isEmpty() && call.getMethodSelect() instanceof IdentifierTree;
        }
        return value instanceof IdentifierTree
                || value instanceof MemberSelectTree
                && ((MemberSelectTree) value).getExpression().toString().equals("this");
    }

    /**
     * 欄位是 null 就給預設值、否則原樣回傳的 getter：欄位有值時，結果一定就是那個值。
     *
     * <p>記下這個欄位，以及只回傳它或轉給這個方法的 {@code isXxx()}；其他狀態照樣核對。
     */
    private static void addEchoes(Method method, TreePath path) {
        MethodTree tree = (MethodTree) path.getLeaf();
        String field = tree.getParameters().isEmpty() ? defaultedField(tree.getBody().getStatements()) : null;
        if (field == null) {
            return;
        }
        ClassTree owner = (ClassTree) path.getParentPath().getLeaf();
        boolean declared = false;
        List<String> forwarded = new ArrayList<>();
        for (Tree member : owner.getMembers()) {
            if (member instanceof VariableTree) {
                declared |= ((VariableTree) member).getName().contentEquals(field);
            } else if (member instanceof MethodTree && ((MethodTree) member).getBody() != null
                    && isGetter((MethodTree) member)) {
                String value = ((ReturnTree) ((MethodTree) member).getBody().getStatements().get(0))
                        .getExpression().toString();
                if (value.equals(field) || value.equals("this." + field) || value.equals(tree.getName() + "()")) {
                    forwarded.add(((MethodTree) member).getName() + "()");
                }
            }
        }
        if (declared) {
            method.echoes.add(field);
            method.echoes.addAll(forwarded);
        }
    }

    /** 只認得欄位和 null 比較的三種寫法；條件多一點就可能是規則，回傳 {@code null}。 */
    private static String defaultedField(List<? extends StatementTree> statements) {
        StatementTree last = statements.isEmpty() ? null : statements.get(statements.size() - 1);
        if (!(last instanceof ReturnTree) || ((ReturnTree) last).getExpression() == null) {
            return null;
        }
        ExpressionTree returned = ((ReturnTree) last).getExpression();
        ExpressionTree condition;
        ExpressionTree whenNull;
        ExpressionTree otherwise;
        if (statements.size() == 1 && returned instanceof ConditionalExpressionTree) {
            condition = ((ConditionalExpressionTree) returned).getCondition();
            whenNull = ((ConditionalExpressionTree) returned).getTrueExpression();
            otherwise = ((ConditionalExpressionTree) returned).getFalseExpression();
        } else if (statements.size() == 2 && statements.get(0) instanceof IfTree
                && ((IfTree) statements.get(0)).getElseStatement() == null) {
            condition = ((IfTree) statements.get(0)).getCondition();
            whenNull = onlyReturned(((IfTree) statements.get(0)).getThenStatement());
            otherwise = returned;
        } else {
            return null;
        }
        while (condition instanceof ParenthesizedTree) {
            condition = ((ParenthesizedTree) condition).getExpression();
        }
        if (condition.getKind() != Tree.Kind.EQUAL_TO && condition.getKind() != Tree.Kind.NOT_EQUAL_TO) {
            return null;
        }
        ExpressionTree left = ((BinaryTree) condition).getLeftOperand();
        ExpressionTree right = ((BinaryTree) condition).getRightOperand();
        ExpressionTree compared = left.getKind() == Tree.Kind.NULL_LITERAL ? right
                : right.getKind() == Tree.Kind.NULL_LITERAL ? left : null;
        ExpressionTree value = condition.getKind() == Tree.Kind.EQUAL_TO ? otherwise : whenNull;
        String field = compared == null ? null : fieldName(compared);
        return field != null && value != null && field.equals(fieldName(value)) ? field : null;
    }

    private static ExpressionTree onlyReturned(StatementTree statement) {
        StatementTree only = statement;
        if (statement instanceof BlockTree && ((BlockTree) statement).getStatements().size() == 1) {
            only = ((BlockTree) statement).getStatements().get(0);
        }
        return only instanceof ReturnTree ? ((ReturnTree) only).getExpression() : null;
    }

    private static String fieldName(ExpressionTree value) {
        if (value instanceof IdentifierTree) {
            return ((IdentifierTree) value).getName().toString();
        }
        return value instanceof MemberSelectTree
                && ((MemberSelectTree) value).getExpression().toString().equals("this")
                ? ((MemberSelectTree) value).getIdentifier().toString() : null;
    }

    /**
     * 把自己的一個欄位交給靜態方法，再回傳相同型別的內容，例如 {@code return Proxies.unwrap(parent);}。
     *
     * <p>結果是 enum 或 boolean 時可能是規則，仍要核對。
     */
    private static boolean isConvertedField(Trees trees, TreePath path) {
        MethodTree method = (MethodTree) path.getLeaf();
        if (!method.getParameters().isEmpty() || method.getBody().getStatements().size() != 1
                || !(method.getBody().getStatements().get(0) instanceof ReturnTree)) {
            return false;
        }
        ReturnTree returned = (ReturnTree) method.getBody().getStatements().get(0);
        if (!(returned.getExpression() instanceof MethodInvocationTree)) {
            return false;
        }
        MethodInvocationTree call = (MethodInvocationTree) returned.getExpression();
        if (call.getArguments().size() != 1) {
            return false;
        }
        TreePath callPath = new TreePath(new TreePath(new TreePath(path, method.getBody()), returned), call);
        Element called = trees.getElement(new TreePath(callPath, call.getMethodSelect()));
        Tree argument = call.getArguments().get(0);
        Element field = trees.getElement(new TreePath(callPath, argument));
        if (called == null || !called.getModifiers().contains(Modifier.STATIC)
                || field == null || field.getKind() != ElementKind.FIELD
                || !(argument instanceof IdentifierTree || argument.toString().startsWith("this."))
                || field.asType().getKind() != TypeKind.DECLARED) {
            return false;
        }
        TypeElement type = (TypeElement) ((DeclaredType) field.asType()).asElement();
        return type.getKind() != ElementKind.ENUM && !type.getQualifiedName().contentEquals("java.lang.Boolean")
                && field.asType().toString().equals(
                        ((ExecutableElement) trees.getElement(path)).getReturnType().toString());
    }

    private static boolean isSingleAction(MethodTree method) {
        return method.getReturnType() != null && method.getReturnType().toString().equals("void")
                && method.getBody().getStatements().size() == 1
                && method.getBody().getStatements().get(0) instanceof ExpressionStatementTree;
    }

    /** {@code equals}、{@code hashCode} 與 {@code toString} 逐欄比對或輸出，不是依狀態決定結果的規則。 */
    private static boolean isObjectMethod(MethodTree method) {
        String name = method.getName().toString();
        int parameters = method.getParameters().size();
        return parameters == 0 && (name.equals("hashCode") || name.equals("toString"))
                || parameters == 1 && name.equals("equals")
                && method.getParameters().get(0).getType().toString().matches("(java\\.lang\\.)?Object");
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

    static String read(Path file) throws IOException {
        return new String(Files.readAllBytes(file), StandardCharsets.UTF_8);
    }

    /** 受測專案的原始碼不一定是 UTF-8。 */
    private static String readTarget(Path file) throws IOException {
        return new String(Files.readAllBytes(file),
                Charset.forName(System.getProperty("opencode.sourceEncoding", "UTF-8")));
    }

    private static void fail(String message) {
        System.out.println("{\"error\":" + quote(message) + "}");
    }

    /** 執行候選測試；全部通過時回傳 {@code true}。 */
    static boolean passes(
            String candidateClass, String classpath, Path runner, Path classes, String... jvmOptions
    ) throws IOException, InterruptedException {
        File discard = new File("/dev/null");
        List<String> command = new ArrayList<>(Arrays.asList(
                Paths.get(System.getProperty("java.home"), "bin", "java").toString(),
                "-XX:TieredStopAtLevel=1"));
        command.addAll(Arrays.asList(jvmOptions));
        command.addAll(Arrays.asList(
                "-cp",
                String.join(File.pathSeparator, classes.toString(), classpath, runner.toString()),
                "CandidateTestRunner",
                candidateClass));
        Process process = new ProcessBuilder(command)
                .redirectOutput(discard)
                .redirectError(discard)
                .start();
        if (!process.waitFor(TIMEOUT_MILLIS, TimeUnit.MILLISECONDS)) {
            process.destroyForcibly().waitFor();
            return false;
        }
        return process.exitValue() == 0;
    }

    private static List<String> options(String classpath) {
        // 插入的程式都不換行，行號和原始檔相同，才能指出例外是哪一行造成的。
        List<String> options = new ArrayList<>(
                Arrays.asList("-nowarn", "-g:source,lines", "-parameters"));
        // Lombok 會改寫受測類別本身，不啟用就無法單獨編譯；其他處理器產生的類別已在 target/classes。
        String lombok = lombokJar(classpath);
        if (lombok == null) {
            options.add("-proc:none");
        } else {
            options.addAll(Arrays.asList("-processorpath", lombok));
        }
        return options;
    }

    private static List<File> classpathFiles(String classpath) {
        return Arrays.stream(classpath.split(File.pathSeparator))
                .filter(entry -> !entry.isEmpty())
                .map(File::new)
                .collect(Collectors.toList());
    }

    private static String lombokJar(String classpath) {
        for (String entry : classpath.split(File.pathSeparator)) {
            if (new File(entry).getName().matches("lombok-\\d.*\\.jar")) {
                return entry;
            }
        }
        return null;
    }

    /** 內容來自記憶體，但沿用原始檔的路徑，Lombok 才找得到專案的 {@code lombok.config}。 */
    private static JavaFileObject memorySource(Path file, String source) {
        return new SimpleJavaFileObject(file.toUri(), JavaFileObject.Kind.SOURCE) {
            @Override
            public CharSequence getCharContent(boolean ignoreEncodingErrors) {
                return source;
            }
        };
    }

    /** 編譯成功時回傳 {@code null}，失敗時回傳編譯器訊息。 */
    static String compile(Path file, String source, String classpath, Path output)
            throws IOException {
        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        StringWriter messages = new StringWriter();
        try (StandardJavaFileManager files =
                     compiler.getStandardFileManager(null, null, StandardCharsets.UTF_8)) {
            // Java 8 在呼叫 setLocation 後會忽略 -classpath 選項，因此兩者都直接設定。
            files.setLocation(StandardLocation.CLASS_PATH, classpathFiles(classpath));
            files.setLocation(StandardLocation.CLASS_OUTPUT, Collections.singletonList(output.toFile()));
            boolean successful = compiler.getTask(
                    messages, files, null, options(classpath), null,
                    Collections.singletonList(memorySource(file, source))
            ).call();
            return successful ? null : messages.toString().trim();
        }
    }

    static String quote(String value) {
        StringBuilder result = new StringBuilder("\"");
        for (char character : value.toCharArray()) {
            if (character == '"' || character == '\\') {
                result.append('\\').append(character);
            } else if (character < 0x20 || character > 0x7e) {
                result.append(String.format("\\u%04x", (int) character));
            } else {
                result.append(character);
            }
        }
        return result.append('"').toString();
    }
}
