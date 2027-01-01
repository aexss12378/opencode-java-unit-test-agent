import com.sun.source.tree.AnnotationTree;
import com.sun.source.tree.AssignmentTree;
import com.sun.source.tree.BinaryTree;
import com.sun.source.tree.BlockTree;
import com.sun.source.tree.CaseTree;
import com.sun.source.tree.CatchTree;
import com.sun.source.tree.ClassTree;
import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.ConditionalExpressionTree;
import com.sun.source.tree.DoWhileLoopTree;
import com.sun.source.tree.EnhancedForLoopTree;
import com.sun.source.tree.ExpressionTree;
import com.sun.source.tree.ForLoopTree;
import com.sun.source.tree.IdentifierTree;
import com.sun.source.tree.IfTree;
import com.sun.source.tree.LiteralTree;
import com.sun.source.tree.MemberSelectTree;
import com.sun.source.tree.MethodInvocationTree;
import com.sun.source.tree.MethodTree;
import com.sun.source.tree.NewClassTree;
import com.sun.source.tree.ParenthesizedTree;
import com.sun.source.tree.PrimitiveTypeTree;
import com.sun.source.tree.ReturnTree;
import com.sun.source.tree.StatementTree;
import com.sun.source.tree.ThrowTree;
import com.sun.source.tree.Tree;
import com.sun.source.tree.VariableTree;
import com.sun.source.tree.WhileLoopTree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.TreeScanner;
import com.sun.source.util.Trees;
import java.io.File;
import java.io.IOException;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import javax.lang.model.type.TypeKind;
import javax.tools.Diagnostic;
import javax.tools.DiagnosticCollector;
import javax.tools.JavaCompiler;
import javax.tools.JavaFileObject;
import javax.tools.StandardJavaFileManager;
import javax.tools.ToolProvider;

/**
 * 找出程式裡「換個寫法，結果就不同」的決定：條件、門檻數值、取位、預設值，以及例外怎麼處理。
 *
 * <p>只解析語法，不需要編譯得過。每個決定輸出一行「檔案、行號、名稱、程式內容」，以 Tab 分隔；
 * 同一個敘述裡的條件與數值合併成一項。
 */
public final class DecisionLocator {

    /** 沒有值時用什麼代替。 */
    private static final Set<String> DEFAULTS = new HashSet<>(Arrays.asList(
            "orElse", "orElseGet", "getOrDefault", "requireNonNullElse", "requireNonNullElseGet"));
    /** 參數就是條件。 */
    private static final Set<String> FILTERS = new HashSet<>(Arrays.asList(
            "filter", "removeIf", "anyMatch", "allMatch", "noneMatch", "takeWhile", "dropWhile",
            "partitioningBy"));
    private static final Set<String> IGNORED_METHODS = new HashSet<>(Arrays.asList(
            "hashCode", "equals", "toString"));
    private static final Pattern NUMBER_TEXT = Pattern.compile("-?\\d+(\\.\\d+)?");
    private static final Pattern STRING_OR_COMMENT = Pattern.compile(
            "\"(?:\\\\.|[^\"\\\\])*\"|'(?:\\\\.|[^'\\\\])+'|//[^\\n]*|/\\*.*?\\*/", Pattern.DOTALL);

    private DecisionLocator() {
    }

    /** 參數是清單檔，每行一個檔案；檔案太多時會超過命令列長度上限。 */
    public static void main(String[] arguments) throws IOException {
        PrintStream output = new PrintStream(System.out, true, "UTF-8");
        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        for (String path : Files.readAllLines(Paths.get(arguments[0]), StandardCharsets.UTF_8)) {
            DiagnosticCollector<JavaFileObject> messages = new DiagnosticCollector<>();
            try (StandardJavaFileManager files =
                         compiler.getStandardFileManager(null, null, StandardCharsets.UTF_8)) {
                JavacTask task = (JavacTask) compiler.getTask(
                        null, files, messages, null, null, files.getJavaFileObjects(new File(path)));
                CompilationUnitTree unit = task.parse().iterator().next();
                for (Diagnostic<?> message : messages.getDiagnostics()) {
                    if (message.getKind() == Diagnostic.Kind.ERROR) {
                        System.err.println(path + ":" + message.getLineNumber() + " " + message.getMessage(null));
                        System.exit(1);
                    }
                }
                String source = new String(Files.readAllBytes(Paths.get(path)), StandardCharsets.UTF_8);
                Scanner scanner = new Scanner(unit, Trees.instance(task).getSourcePositions(), source);
                scanner.scan(unit, null);
                for (Map.Entry<Long, String> entry : scanner.found.entrySet()) {
                    output.println(path + "\t" + unit.getLineMap().getLineNumber(entry.getKey())
                            + "\t" + entry.getValue());
                }
            }
        }
    }

    private static final class Scanner extends TreeScanner<Void, Void> {

        private final CompilationUnitTree unit;
        private final SourcePositions positions;
        private final String source;
        /** 起始位置 -> 名稱與程式內容。 */
        private final Map<Long, String> found = new TreeMap<>();
        private String name = "";
        private boolean returnsBoolean;
        /** 目前所在的敘述，以及它的標頭結束位置。 */
        private Tree owner;
        private long ownerEnd;

        Scanner(CompilationUnitTree unit, SourcePositions positions, String source) {
            this.unit = unit;
            this.positions = positions;
            this.source = source;
        }

        @Override
        public Void scan(Tree tree, Void unused) {
            if (tree instanceof BlockTree) {
                return within(null, 0, () -> super.scan(tree, unused));
            }
            // `case A -> 5;` 的 5 在語法樹裡也是敘述，要和 case 算同一項。
            if (!(tree instanceof StatementTree) || tree instanceof ClassTree || owner instanceof CaseTree) {
                return super.scan(tree, unused);
            }
            return within(tree, end(tree), () -> super.scan(tree, unused));
        }

        private Void within(Tree tree, long end, Runnable action) {
            Tree outer = owner;
            long outerEnd = ownerEnd;
            owner = tree;
            ownerEnd = end;
            action.run();
            owner = outer;
            ownerEnd = outerEnd;
            return null;
        }

        @Override
        public Void visitClass(ClassTree tree, Void unused) {
            String outer = name;
            for (Tree member : tree.getMembers()) {
                name = tree.getSimpleName().toString();
                if (member instanceof VariableTree) {
                    name = ((VariableTree) member).getName().toString();
                }
                scan(member, null);
            }
            name = outer;
            return null;
        }

        @Override
        public Void visitMethod(MethodTree tree, Void unused) {
            if (IGNORED_METHODS.contains(tree.getName().toString())) {
                return null;
            }
            String outer = name;
            boolean outerBoolean = returnsBoolean;
            if (!tree.getName().contentEquals("<init>")) {
                name = tree.getName().toString();
            }
            Tree type = tree.getReturnType();
            returnsBoolean = type instanceof PrimitiveTypeTree
                    && ((PrimitiveTypeTree) type).getPrimitiveTypeKind() == TypeKind.BOOLEAN
                    || type != null && type.toString().equals("Boolean");
            // 標註裡的數值，例如 @Scheduled(fixedRate = 5000)。
            long header = tree.getBody() == null ? end(tree) : start(tree.getBody());
            within(tree, header, () -> super.visitMethod(tree, null));
            name = outer;
            returnsBoolean = outerBoolean;
            return null;
        }

        @Override
        public Void visitVariable(VariableTree tree, Void unused) {
            return tree.getName().contentEquals("serialVersionUID") ? null : super.visitVariable(tree, null);
        }

        @Override
        public Void visitIf(IfTree tree, Void unused) {
            StatementTree then = tree.getThenStatement();
            // 只有「null 就拋出例外」不算決定：少了它，通常也是稍後拋出例外。
            if (!(onlyStatement(then) instanceof ThrowTree && onlyNullChecks(tree.getCondition()))) {
                String text = text(tree, start(tree), end(tree.getCondition()));
                add(tree, exits(then) ? text + " " + text(then, start(onlyStatement(then)), end(onlyStatement(then))) : text);
                scan(tree.getCondition(), null);
                scanBody(tree, then);
            }
            scan(tree.getElseStatement(), null);
            return null;
        }

        private static boolean exits(StatementTree body) {
            StatementTree only = onlyStatement(body);
            return only instanceof ThrowTree || only instanceof ReturnTree;
        }

        /** 本體只有一個 throw 或 return 時已併入上層的決定，不再另外列出。 */
        private void scanBody(Tree decision, StatementTree body) {
            if (!exits(body)) {
                scan(body, null);
                return;
            }
            StatementTree only = onlyStatement(body);
            ExpressionTree value = only instanceof ThrowTree
                    ? ((ThrowTree) only).getExpression()
                    : ((ReturnTree) only).getExpression();
            within(decision, end(only), () -> super.scan(value, null));
        }

        @Override
        public Void visitCase(CaseTree tree, Void unused) {
            List<? extends StatementTree> statements = tree.getStatements();
            if (statements == null) {
                add(tree, text(tree, start(tree), end(tree)));
                return within(tree, end(tree), () -> super.visitCase(tree, null));
            }
            if (statements.isEmpty()) {
                add(tree, text(tree, start(tree), end(tree)));
                return null;
            }
            StatementTree first = statements.get(0);
            add(tree, text(tree, start(tree), exits(first) ? end(first) : start(first)));
            scanBody(tree, first);
            scan(statements.subList(1, statements.size()), null);
            return null;
        }

        @Override
        public Void visitCatch(CatchTree tree, Void unused) {
            BlockTree body = tree.getBlock();
            StatementTree only = onlyStatement(body);
            String handling = only != null ? text(body, start(only), end(only))
                    : body.getStatements().isEmpty() ? "{}" : "{…}";
            add(tree, text(tree, start(tree), start(body)) + " " + handling);
            scanBody(tree, body);
            return null;
        }

        // 迴圈的條件通常只是走訪；寫了數值才算決定，例如最多重試 3 次。
        @Override
        public Void visitForLoop(ForLoopTree tree, Void unused) {
            return loop(tree, tree.getStatement(), () -> super.visitForLoop(tree, null));
        }

        @Override
        public Void visitWhileLoop(WhileLoopTree tree, Void unused) {
            return loop(tree, tree.getStatement(), () -> super.visitWhileLoop(tree, null));
        }

        @Override
        public Void visitEnhancedForLoop(EnhancedForLoopTree tree, Void unused) {
            return loop(tree, tree.getStatement(), () -> super.visitEnhancedForLoop(tree, null));
        }

        @Override
        public Void visitDoWhileLoop(DoWhileLoopTree tree, Void unused) {
            scan(tree.getStatement(), null);
            return within(tree.getCondition(), end(tree.getCondition()), () -> scan(tree.getCondition(), null));
        }

        private Void loop(Tree tree, StatementTree body, Runnable action) {
            return within(tree, start(body), action);
        }

        @Override
        public Void visitThrow(ThrowTree tree, Void unused) {
            add();
            return super.visitThrow(tree, null);
        }

        @Override
        public Void visitReturn(ReturnTree tree, Void unused) {
            ExpressionTree value = tree.getExpression();
            if (returnsBoolean && !(value instanceof LiteralTree || value instanceof IdentifierTree
                    || value instanceof MemberSelectTree)) {
                add();
            }
            return super.visitReturn(tree, null);
        }

        @Override
        public Void visitConditionalExpression(ConditionalExpressionTree tree, Void unused) {
            add();
            return super.visitConditionalExpression(tree, null);
        }

        @Override
        public Void visitBinary(BinaryTree tree, Void unused) {
            switch (tree.getKind()) {
                case LESS_THAN:
                case LESS_THAN_EQUAL:
                case GREATER_THAN:
                case GREATER_THAN_EQUAL:
                case EQUAL_TO:
                case NOT_EQUAL_TO:
                case CONDITIONAL_AND:
                case CONDITIONAL_OR:
                    if (!isLoop(owner)) {
                        add();
                    }
                    break;
                default:
                    break;
            }
            return super.visitBinary(tree, null);
        }

        @Override
        public Void visitLiteral(LiteralTree tree, Void unused) {
            Object value = tree.getValue();
            if (value instanceof Number) {
                number(((Number) value).doubleValue());
            }
            return null;
        }

        private void number(double value) {
            if (value != 0 && value != 1) {
                add();
            }
        }

        @Override
        public Void visitAnnotation(AnnotationTree tree, Void unused) {
            numberText(tree.getArguments());
            return super.visitAnnotation(tree, null);
        }

        @Override
        public Void visitNewClass(NewClassTree tree, Void unused) {
            numberText(tree.getArguments());
            return super.visitNewClass(tree, null);
        }

        @Override
        public Void visitMethodInvocation(MethodInvocationTree tree, Void unused) {
            ExpressionTree select = tree.getMethodSelect();
            if (select instanceof MemberSelectTree) {
                String called = ((MemberSelectTree) select).getIdentifier().toString();
                if (DEFAULTS.contains(called) || FILTERS.contains(called)) {
                    add();
                }
            }
            numberText(tree.getArguments());
            return super.visitMethodInvocation(tree, null);
        }

        /** 例如 {@code new BigDecimal("0.9")}。 */
        private void numberText(List<? extends ExpressionTree> arguments) {
            for (ExpressionTree argument : arguments) {
                if (argument instanceof AssignmentTree) {
                    argument = ((AssignmentTree) argument).getExpression();
                }
                Object value = argument instanceof LiteralTree ? ((LiteralTree) argument).getValue() : null;
                if (value instanceof String && NUMBER_TEXT.matcher((String) value).matches()) {
                    number(Double.parseDouble((String) value));
                }
            }
        }

        @Override
        public Void visitMemberSelect(MemberSelectTree tree, Void unused) {
            if (tree.getExpression().toString().endsWith("RoundingMode")) {
                add();
            }
            return super.visitMemberSelect(tree, null);
        }

        private static boolean isLoop(Tree tree) {
            return tree instanceof ForLoopTree || tree instanceof WhileLoopTree
                    || tree instanceof EnhancedForLoopTree;
        }

        private static StatementTree onlyStatement(StatementTree body) {
            if (!(body instanceof BlockTree)) {
                return body;
            }
            List<? extends StatementTree> statements = ((BlockTree) body).getStatements();
            return statements.size() == 1 ? statements.get(0) : null;
        }

        private static boolean onlyNullChecks(ExpressionTree condition) {
            if (condition instanceof ParenthesizedTree) {
                return onlyNullChecks(((ParenthesizedTree) condition).getExpression());
            }
            if (!(condition instanceof BinaryTree)) {
                return false;
            }
            BinaryTree binary = (BinaryTree) condition;
            if (binary.getKind() == Tree.Kind.CONDITIONAL_OR) {
                return onlyNullChecks(binary.getLeftOperand()) && onlyNullChecks(binary.getRightOperand());
            }
            return binary.getKind() == Tree.Kind.EQUAL_TO
                    && (binary.getLeftOperand().getKind() == Tree.Kind.NULL_LITERAL
                    || binary.getRightOperand().getKind() == Tree.Kind.NULL_LITERAL);
        }

        private long start(Tree tree) {
            return positions.getStartPosition(unit, tree);
        }

        private long end(Tree tree) {
            long end = positions.getEndPosition(unit, tree);
            return end >= 0 ? end : endOfParameter((int) start(tree));
        }

        /** 編譯器不記錄 record 欄位的結束位置，改從原始碼找到下一個欄位或右括號。 */
        private long endOfParameter(int start) {
            Matcher matcher = Pattern.compile(STRING_OR_COMMENT.pattern() + "|[(){}\\[\\]<>,;]", Pattern.DOTALL)
                    .matcher(source).region(start, source.length());
            int depth = 0;
            while (matcher.find()) {
                String part = matcher.group();
                if (part.length() > 1) {
                    continue;
                }
                if (depth == 0 && ",;)}".contains(part)) {
                    return matcher.start();
                }
                depth += "([{<".contains(part) ? 1 : ")]}>".contains(part) ? -1 : 0;
            }
            return source.length();
        }

        private void add() {
            if (owner != null) {
                add(owner, text(owner, start(owner), ownerEnd));
            }
        }

        private void add(Tree tree, String text) {
            found.putIfAbsent(start(tree), name + "\t" + text);
        }

        /** 去掉註解，壓成一行；裡面的程式區塊只留 {…}，區塊中的敘述會各自列出。 */
        private String text(Tree tree, long start, long end) {
            Map<Long, Long> bodies = new TreeMap<>();
            new TreeScanner<Void, Void>() {
                @Override
                public Void scan(Tree part, Void unused) {
                    boolean body = part instanceof BlockTree || part instanceof ClassTree;
                    if (body && part != tree && start(part) >= start && end(part) <= end) {
                        bodies.put((long) source.indexOf('{', (int) start(part)), end(part));
                        return null;
                    }
                    return super.scan(part, unused);
                }
            }.scan(tree, null);
            StringBuilder kept = new StringBuilder();
            long last = start;
            for (Map.Entry<Long, Long> body : bodies.entrySet()) {
                kept.append(source, (int) last, body.getKey().intValue()).append("{…}");
                last = body.getValue();
            }
            kept.append(source, (int) last, (int) end);
            Matcher matcher = STRING_OR_COMMENT.matcher(kept);
            StringBuffer plain = new StringBuffer();
            while (matcher.find()) {
                String replacement = matcher.group().startsWith("/") ? " " : matcher.group();
                matcher.appendReplacement(plain, Matcher.quoteReplacement(replacement));
            }
            matcher.appendTail(plain);
            return plain.toString().replaceAll("\\s+", " ").replace('`', '\'').trim();
        }
    }
}
