import com.sun.source.tree.BinaryTree;
import com.sun.source.tree.BlockTree;
import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.ConditionalExpressionTree;
import com.sun.source.tree.ExpressionStatementTree;
import com.sun.source.tree.ExpressionTree;
import com.sun.source.tree.IfTree;
import com.sun.source.tree.LambdaExpressionTree;
import com.sun.source.tree.LiteralTree;
import com.sun.source.tree.MemberSelectTree;
import com.sun.source.tree.MethodInvocationTree;
import com.sun.source.tree.NewClassTree;
import com.sun.source.tree.ParenthesizedTree;
import com.sun.source.tree.ReturnTree;
import com.sun.source.tree.StatementTree;
import com.sun.source.tree.Tree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.TreePath;
import com.sun.source.util.TreePathScanner;
import com.sun.source.util.TreeScanner;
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
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.stream.Collectors;
import java.util.stream.Stream;
import javax.lang.model.element.Element;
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
 * 逐一改壞受測類別的一小段原始碼，檢查候選測試是否會失敗。
 *
 * <p>只使用 JDK 內建的編譯器 API。改壞的類別寫在暫存目錄，並以較前面的 classpath 蓋過
 * {@code target/classes}，因此不會修改正式原始碼或 Maven 產物。
 *
 * <p>只能使用 Java 8 的語法與 API，因為它會以受測專案的 JDK 編譯與執行。
 *
 * <p>參數依序為：原始檔、受測類別、候選測試類別、測試 classpath、暫存目錄、平行數量、
 * {@code MutationTestRunner.java} 的路徑。結果以單行 JSON 寫到標準輸出。
 */
public final class MutationTester {

    static final long BASELINE_TIMEOUT_MILLIS = 120_000;
    private static final long MINIMUM_TIMEOUT_MILLIS = 10_000;

    private static final Map<Tree.Kind, String> BOUNDARY = mapOf(
            Tree.Kind.LESS_THAN, "<=",
            Tree.Kind.LESS_THAN_EQUAL, "<",
            Tree.Kind.GREATER_THAN, ">=",
            Tree.Kind.GREATER_THAN_EQUAL, ">"
    );
    private static final Map<Tree.Kind, String> EQUALITY = mapOf(
            Tree.Kind.EQUAL_TO, "!=",
            Tree.Kind.NOT_EQUAL_TO, "=="
    );
    private static final Map<Tree.Kind, String> ARITHMETIC = mapOf(
            Tree.Kind.PLUS, "-",
            Tree.Kind.MINUS, "+",
            Tree.Kind.MULTIPLY, "/",
            Tree.Kind.DIVIDE, "*",
            Tree.Kind.REMAINDER, "*"
    );
    private static final Map<String, String> OPPOSITE_METHOD = mapOf(
            "add", "subtract",
            "subtract", "add",
            "plus", "minus",
            "minus", "plus"
    );

    private static final class Mutant {
        final int line;
        final String operator;
        final String original;
        final String mutated;
        final String source;

        Mutant(int line, String operator, String original, String mutated, String source) {
            this.line = line;
            this.operator = operator;
            this.original = original;
            this.mutated = mutated;
            this.source = source;
        }
    }

    private static final class Compiled {
        final Mutant mutant;
        final Path directory;

        Compiled(Mutant mutant, Path directory) {
            this.mutant = mutant;
            this.directory = directory;
        }
    }

    enum Outcome { KILLED, SURVIVED, TIMED_OUT }

    private MutationTester() {
    }

    @SuppressWarnings("unchecked")
    private static <K> Map<K, String> mapOf(Object... pairs) {
        Map<K, String> result = new HashMap<>();
        for (int index = 0; index < pairs.length; index += 2) {
            result.put((K) pairs[index], (String) pairs[index + 1]);
        }
        return result;
    }

    static String read(Path file) throws IOException {
        return new String(Files.readAllBytes(file), StandardCharsets.UTF_8);
    }

    /** 受測專案的原始碼不一定是 UTF-8。 */
    static String readTarget(Path file) throws IOException {
        return new String(Files.readAllBytes(file),
                Charset.forName(System.getProperty("opencode.sourceEncoding", "UTF-8")));
    }

    public static void main(String[] arguments) throws Exception {
        Path sourceFile = Paths.get(arguments[0]);
        String targetClass = arguments[1];
        String candidateClass = arguments[2];
        String classpath = arguments[3];
        Path work = Paths.get(arguments[4]);
        int workers = Integer.parseInt(arguments[5]);
        Path runnerSource = Paths.get(arguments[6]);

        Path runner = Files.createDirectories(work.resolve("runner"));
        String runnerError = compile(
                runnerSource, read(runnerSource), classpath, runner);
        if (runnerError != null) {
            fail("無法編譯測試執行程式：" + runnerError);
            return;
        }

        String source = readTarget(sourceFile);
        Path baseline = Files.createDirectories(work.resolve("baseline"));
        String baselineError = compile(sourceFile, source, classpath, baseline);
        if (baselineError != null) {
            fail("無法單獨編譯未修改的受測類別：" + baselineError);
            return;
        }

        long started = System.nanoTime();
        Outcome unmodified = run(candidateClass, classpath, runner, baseline, BASELINE_TIMEOUT_MILLIS);
        long elapsed = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);
        if (unmodified != Outcome.SURVIVED) {
            fail("候選測試在 Maven 通過，但在突變測試環境中對未修改的受測類別沒有通過");
            return;
        }
        // 平行執行會互相拖慢，因此逾時值保留足夠餘裕，避免把慢誤判成抓到錯誤。
        long timeout = Math.max(MINIMUM_TIMEOUT_MILLIS, elapsed * 10);

        List<Mutant> planned = new Planner(sourceFile, targetClass, source, classpath).plan();
        List<Compiled> mutants = new ArrayList<>();
        Set<String> seen = new HashSet<>();
        seen.add(fingerprint(baseline));
        int notCompilable = 0;
        int redundant = 0;
        for (Mutant mutant : planned) {
            Path directory = Files.createDirectories(work.resolve("mutant-" + mutants.size()));
            clear(directory);
            if (compile(sourceFile, mutant.source, classpath, directory) != null) {
                notCompilable++;
            } else if (!seen.add(fingerprint(directory))) {
                redundant++;
            } else {
                mutants.add(new Compiled(mutant, directory));
            }
        }

        ExecutorService pool = Executors.newFixedThreadPool(workers);
        List<Future<Outcome>> futures = new ArrayList<>();
        for (Compiled mutant : mutants) {
            Callable<Outcome> job =
                    () -> run(candidateClass, classpath, runner, mutant.directory, timeout);
            futures.add(pool.submit(job));
        }
        int killed = 0;
        int timedOut = 0;
        List<String> survivors = new ArrayList<>();
        for (int index = 0; index < mutants.size(); index++) {
            Outcome outcome = futures.get(index).get();
            if (outcome == Outcome.KILLED) {
                killed++;
            } else if (outcome == Outcome.TIMED_OUT) {
                timedOut++;
            } else {
                survivors.add(json(mutants.get(index).mutant));
            }
        }
        pool.shutdown();
        System.out.printf(
                "{\"total\":%d,\"killed\":%d,\"timed_out\":%d,\"not_compilable\":%d,"
                        + "\"redundant\":%d,\"survivors\":[%s]}%n",
                mutants.size(), killed, timedOut, notCompilable, redundant, String.join(",", survivors)
        );
    }

    static void fail(String message) {
        System.out.println("{\"error\":" + quote(message) + "}");
    }

    static Outcome run(
            String candidateClass, String classpath, Path runner, Path classes, long timeoutMillis,
            String... jvmOptions
    ) throws IOException, InterruptedException {
        String separator = System.getProperty("path.separator");
        File discard = new File("/dev/null");
        List<String> command = new ArrayList<>(Arrays.asList(
                Paths.get(System.getProperty("java.home"), "bin", "java").toString(),
                "-XX:TieredStopAtLevel=1"));
        command.addAll(Arrays.asList(jvmOptions));
        command.addAll(Arrays.asList(
                "-cp",
                String.join(separator, classes.toString(), classpath, runner.toString()),
                "MutationTestRunner",
                candidateClass));
        Process process = new ProcessBuilder(command)
                .redirectOutput(discard)
                .redirectError(discard)
                .start();
        if (!process.waitFor(timeoutMillis, TimeUnit.MILLISECONDS)) {
            process.destroyForcibly().waitFor();
            return Outcome.TIMED_OUT;
        }
        return process.exitValue() == 0 ? Outcome.SURVIVED : Outcome.KILLED;
    }

    static List<String> options(String classpath) {
        // 不輸出行號資訊，才能用位元組碼判斷兩個版本是否相同。
        List<String> options = new ArrayList<>(
                Arrays.asList("-nowarn", "-g:none", "-parameters"));
        // Lombok 會改寫受測類別本身，不啟用就無法單獨編譯；其他處理器產生的類別已在 target/classes。
        String lombok = lombokJar(classpath);
        if (lombok == null) {
            options.add("-proc:none");
        } else {
            options.addAll(Arrays.asList("-processorpath", lombok));
        }
        return options;
    }

    static List<File> classpathFiles(String classpath) {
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
    static JavaFileObject memorySource(Path file, String source) {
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

    private static List<Path> classFiles(Path directory) throws IOException {
        try (Stream<Path> paths = Files.walk(directory)) {
            return paths.filter(Files::isRegularFile).sorted().collect(Collectors.toList());
        }
    }

    private static void clear(Path directory) throws IOException {
        for (Path file : classFiles(directory)) {
            Files.delete(file);
        }
    }

    private static String fingerprint(Path directory) throws IOException {
        StringBuilder value = new StringBuilder();
        for (Path file : classFiles(directory)) {
            value.append(directory.relativize(file)).append(':')
                    .append(new String(Files.readAllBytes(file), StandardCharsets.ISO_8859_1));
        }
        return value.toString();
    }

    private static String json(Mutant mutant) {
        return "{\"line\":" + mutant.line
                + ",\"operator\":" + quote(mutant.operator)
                + ",\"original\":" + quote(mutant.original)
                + ",\"mutated\":" + quote(mutant.mutated) + "}";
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

    /** 依語法樹與型別資訊，列出每一個要嘗試的改法。 */
    private static final class Planner extends TreePathScanner<Void, Void> {

        private final Path file;
        private final String targetClass;
        private final String source;
        private final String classpath;
        /** 原始碼裡實際寫出的節點；Lombok 之後加入的節點不在其中，不能拿來改。 */
        private final Set<Tree> written = Collections.newSetFromMap(new IdentityHashMap<>());
        private final List<Mutant> mutants = new ArrayList<>();
        private CompilationUnitTree unit;
        private Trees trees;
        private JavacTask task;

        Planner(Path file, String targetClass, String source, String classpath) {
            this.file = file;
            this.targetClass = targetClass;
            this.source = source;
            this.classpath = classpath;
        }

        List<Mutant> plan() throws IOException {
            JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
            StandardJavaFileManager files =
                    compiler.getStandardFileManager(null, null, StandardCharsets.UTF_8);
            files.setLocation(StandardLocation.CLASS_PATH, classpathFiles(classpath));
            task = (JavacTask) compiler.getTask(
                    new StringWriter(), files, null, options(classpath), null,
                    Collections.singletonList(memorySource(file, source))
            );
            unit = task.parse().iterator().next();
            new TreeScanner<Void, Void>() {
                @Override
                public Void scan(Tree tree, Void unused) {
                    written.add(tree);
                    return super.scan(tree, unused);
                }
            }.scan(unit, null);
            task.analyze();
            trees = Trees.instance(task);
            scan(unit, null);
            mutants.sort(Comparator.comparingInt(mutant -> mutant.line));
            return mutants;
        }

        @Override
        public Void visitBinary(BinaryTree tree, Void unused) {
            Tree.Kind kind = tree.getKind();
            String replacement = BOUNDARY.get(kind);
            if (replacement != null) {
                replaceOperator(tree, replacement, "界線值");
            }
            replacement = EQUALITY.get(kind);
            if (replacement != null) {
                replaceOperator(tree, replacement, "相等條件");
            }
            replacement = ARITHMETIC.get(kind);
            if (replacement != null && typeOf(tree).getKind().isPrimitive()) {
                replaceOperator(tree, replacement, "算術運算");
            }
            if (kind == Tree.Kind.CONDITIONAL_OR || kind == Tree.Kind.CONDITIONAL_AND) {
                String ignored = kind == Tree.Kind.CONDITIONAL_OR ? "false" : "true";
                for (ExpressionTree operand : Arrays.asList(tree.getLeftOperand(), tree.getRightOperand())) {
                    if (operand.getKind() != kind) {
                        replace(operand, ignored, "忽略條件");
                    }
                }
            }
            return super.visitBinary(tree, unused);
        }

        @Override
        public Void visitIf(IfTree tree, Void unused) {
            forceCondition(tree.getCondition());
            hoistLeadingCall(tree);
            return super.visitIf(tree, unused);
        }

        @Override
        public Void visitConditionalExpression(ConditionalExpressionTree tree, Void unused) {
            forceCondition(tree.getCondition());
            return super.visitConditionalExpression(tree, unused);
        }

        @Override
        public Void visitMemberSelect(MemberSelectTree tree, Void unused) {
            Element element = trees.getElement(getCurrentPath());
            // UNNECESSARY 代表本來就不需要取位，改成其他方式通常不影響結果。
            if (element != null && element.getEnclosingElement() instanceof TypeElement
                    && !tree.getIdentifier().contentEquals("UNNECESSARY")
                    && ((TypeElement) element.getEnclosingElement()).getQualifiedName().contentEquals("java.math.RoundingMode")
                    && element.getKind().isField()) {
                String name = tree.getIdentifier().toString();
                String other = name.equals("DOWN") || name.equals("FLOOR") ? "HALF_UP" : "DOWN";
                replace(tree, tree.getExpression() + "." + other, "取位方式");
            }
            return super.visitMemberSelect(tree, unused);
        }

        @Override
        public Void visitExpressionStatement(ExpressionStatementTree tree, Void unused) {
            if (tree.getExpression() instanceof MethodInvocationTree
                    && !isConstructorCall((MethodInvocationTree) tree.getExpression())
                    && !isNullCheck()
                    && getCurrentPath().getParentPath().getLeaf() instanceof BlockTree) {
                replace(tree, ";", "移除呼叫");
            }
            return super.visitExpressionStatement(tree, unused);
        }

        @Override
        public Void visitMethodInvocation(MethodInvocationTree tree, Void unused) {
            swapOppositeMethod(tree);
            skipCall(tree);
            corruptArguments(tree.getArguments());
            return super.visitMethodInvocation(tree, unused);
        }

        @Override
        public Void visitNewClass(NewClassTree tree, Void unused) {
            corruptArguments(tree.getArguments());
            return super.visitNewClass(tree, unused);
        }

        @Override
        public Void visitReturn(ReturnTree tree, Void unused) {
            if (tree.getExpression() != null) {
                corrupt(tree.getExpression(), "回傳值");
            }
            return super.visitReturn(tree, unused);
        }

        @Override
        public Void visitLambdaExpression(LambdaExpressionTree tree, Void unused) {
            if (tree.getBodyKind() == LambdaExpressionTree.BodyKind.EXPRESSION) {
                corrupt((ExpressionTree) tree.getBody(), "回傳值");
            }
            return super.visitLambdaExpression(tree, unused);
        }

        private void forceCondition(ExpressionTree condition) {
            ExpressionTree inner = condition;
            while (inner instanceof ParenthesizedTree) {
                inner = ((ParenthesizedTree) inner).getExpression();
            }
            if (inner.getKind() != Tree.Kind.CONDITIONAL_OR
                    && inner.getKind() != Tree.Kind.CONDITIONAL_AND) {
                replace(inner, "false", "忽略條件");
                replace(inner, "true", "忽略條件");
            }
        }

        /** 把條件內的第一個呼叫移到條件外，模擬「不該執行時也執行」。 */
        private void hoistLeadingCall(IfTree tree) {
            if (!written.contains(tree)
                    || !(getCurrentPath().getParentPath().getLeaf() instanceof BlockTree)
                    || !(tree.getThenStatement() instanceof BlockTree)) {
                return;
            }
            BlockTree block = (BlockTree) tree.getThenStatement();
            if (block.getStatements().isEmpty()) {
                return;
            }
            StatementTree first = block.getStatements().get(0);
            if (!(first instanceof ExpressionStatementTree)
                    || !(((ExpressionStatementTree) first).getExpression()
                            instanceof MethodInvocationTree)) {
                return;
            }
            String call = text(first);
            String condition = "if " + text(tree.getCondition());
            int start = start(tree);
            int callStart = start(first);
            String mutated = source.substring(0, start) + call + " "
                    + source.substring(start, callStart)
                    + source.substring(end(first));
            add(first, "無條件執行", condition + " { " + call + " }", call + " " + condition + " { }", mutated);
        }

        private void swapOppositeMethod(MethodInvocationTree tree) {
            if (!written.contains(tree) || !(tree.getMethodSelect() instanceof MemberSelectTree)) {
                return;
            }
            MemberSelectTree select = (MemberSelectTree) tree.getMethodSelect();
            String opposite = OPPOSITE_METHOD.get(select.getIdentifier().toString());
            if (opposite == null) {
                return;
            }
            Element method = trees.getElement(new TreePath(getCurrentPath(), select));
            String owner = method == null ? "" : ownerName(method);
            if (!owner.startsWith("java.math.") && !owner.startsWith("java.time.")) {
                return;
            }
            int end = end(select);
            int start = end - select.getIdentifier().length();
            add(tree, "相反運算", select.getIdentifier().toString(), opposite,
                    source.substring(0, start) + opposite + source.substring(end));
        }

        /** 不執行呼叫，直接使用型別相同的參數，模擬遺漏檢查或轉換。 */
        private void skipCall(MethodInvocationTree tree) {
            Element method = trees.getElement(getCurrentPath());
            if (method == null || ownerName(method).startsWith("java.")) {
                return;
            }
            TypeMirror result = typeOf(tree);
            for (ExpressionTree argument : tree.getArguments()) {
                TypeMirror type = typeOf(argument);
                if (type != null && result != null && task.getTypes().isSameType(type, result)) {
                    replace(tree, text(argument), "略過呼叫");
                }
            }
        }

        private void corruptArguments(List<? extends ExpressionTree> arguments) {
            Element method = trees.getElement(getCurrentPath());
            if (method == null) {
                return;
            }
            String owner = ownerName(method);
            // 類別自己的方法會在內部各自檢查；JDK 方法與例外訊息的參數不是業務行為。
            if (owner.equals(targetClass) || owner.startsWith("java.") || isThrowable(method)) {
                return;
            }
            for (ExpressionTree argument : arguments) {
                corrupt(argument, "傳入參數");
            }
        }

        private void corrupt(ExpressionTree tree, String operator) {
            if (!written.contains(tree)
                    || tree instanceof LambdaExpressionTree
                    || tree instanceof LiteralTree && ((LiteralTree) tree).getValue() == null) {
                return;
            }
            String value = text(tree);
            TypeMirror type = typeOf(tree);
            String replacement;
            if (type.getKind() == TypeKind.VOID) {
                return;
            } else if (type.getKind() == TypeKind.BOOLEAN) {
                replacement = "!(" + value + ")";
            } else if (type.getKind().isPrimitive()) {
                replacement = "(" + type + ") ((" + value + ") + 1)";
            } else if (isType(type, "java.lang.String")) {
                // 測試替身常以 anyString() 接受任何非 null 字串，因此不能只改成 null。
                replacement = "((" + value + ") + \"#\")";
            } else if (isType(type, "java.math.BigDecimal")) {
                replacement = "(" + value + ").add(java.math.BigDecimal.ONE)";
            } else {
                replacement = "null";
            }
            replace(tree, replacement, operator);
        }

        private boolean isConstructorCall(MethodInvocationTree call) {
            String name = call.getMethodSelect().toString();
            return name.equals("super") || name.equals("this") || name.endsWith(".super");
        }

        /** 移除 {@code Objects.requireNonNull} 後，通常仍會在稍後拋出相同例外，因此不列入。 */
        private boolean isNullCheck() {
            Tree call = ((ExpressionStatementTree) getCurrentPath().getLeaf()).getExpression();
            Element method = trees.getElement(new TreePath(getCurrentPath(), call));
            return method != null && ownerName(method).equals("java.util.Objects");
        }

        private boolean isThrowable(Element method) {
            TypeMirror throwable = task.getElements().getTypeElement("java.lang.Throwable").asType();
            return task.getTypes().isSubtype(method.getEnclosingElement().asType(), throwable);
        }

        private String ownerName(Element method) {
            TypeMirror type = method.getEnclosingElement().asType();
            return type instanceof DeclaredType
                    ? ((TypeElement) ((DeclaredType) type).asElement()).getQualifiedName().toString()
                    : "";
        }

        /** 不能比對 {@code toString()}，因為型別帶有 {@code @NonNull} 等註解時內容會不同。 */
        private boolean isType(TypeMirror type, String name) {
            return type instanceof DeclaredType && ((TypeElement) ((DeclaredType) type).asElement())
                    .getQualifiedName().contentEquals(name);
        }

        private TypeMirror typeOf(Tree tree) {
            return trees.getTypeMirror(TreePath.getPath(unit, tree));
        }

        private void replaceOperator(BinaryTree tree, String replacement, String operator) {
            if (!written.contains(tree)) {
                return;
            }
            String left = text(tree.getLeftOperand());
            String right = text(tree.getRightOperand());
            replace(tree, left + " " + replacement + " " + right, operator);
        }

        private void replace(Tree tree, String replacement, String operator) {
            if (!written.contains(tree)) {
                return;
            }
            add(tree, operator, text(tree), replacement,
                    source.substring(0, start(tree)) + replacement + source.substring(end(tree)));
        }

        private void add(Tree tree, String operator, String original, String mutated, String result) {
            int line = 1 + (int) source.substring(0, start(tree)).chars()
                    .filter(character -> character == '\n')
                    .count();
            mutants.add(new Mutant(line, operator, compact(original), compact(mutated), result));
        }

        private String compact(String value) {
            return value.replaceAll("\\s+", " ").trim();
        }

        private String text(Tree tree) {
            return source.substring(start(tree), end(tree));
        }

        private int start(Tree tree) {
            return (int) trees.getSourcePositions().getStartPosition(unit, tree);
        }

        private int end(Tree tree) {
            return (int) trees.getSourcePositions().getEndPosition(unit, tree);
        }
    }
}
