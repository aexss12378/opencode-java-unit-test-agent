import com.sun.source.tree.AnnotationTree;
import com.sun.source.tree.AssignmentTree;
import com.sun.source.tree.CatchTree;
import com.sun.source.tree.ClassTree;
import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.ExpressionTree;
import com.sun.source.tree.IdentifierTree;
import com.sun.source.tree.LiteralTree;
import com.sun.source.tree.MemberSelectTree;
import com.sun.source.tree.MethodInvocationTree;
import com.sun.source.tree.MethodTree;
import com.sun.source.tree.ThrowTree;
import com.sun.source.tree.Tree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.TreeScanner;
import com.sun.source.util.Trees;
import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;
import javax.tools.JavaCompiler;
import javax.tools.StandardJavaFileManager;
import javax.tools.ToolProvider;

/**
 * 檢查每個方法有沒有真正的斷言，逐行輸出「方法名稱、Tab、行號、Tab、有效斷言數、Tab、問題」。
 *
 * <p>問題為空字串代表沒有發現問題。呼叫同一支檔案內的輔助方法時，輔助方法內的斷言也算數。
 * 只看語法，不判斷斷言的預期值是否正確。
 */
public final class TestAssertionChecker {

    private static final Pattern ASSERTION =
            Pattern.compile("(assert|verify|fail|andExpect|should).*|then|expect\\w*");
    private static final Set<String> DESCRIPTIONS = new HashSet<>(Arrays.asList(
            "as", "describedAs", "withFailMessage", "overridingErrorMessage"));
    private static final Set<String> ASSERTION_ERRORS = new HashSet<>(Arrays.asList(
            "Throwable", "Error", "AssertionError", "AssertionFailedError"));

    private static final class Findings {
        private String name;
        private long line;
        private int real;
        private int constant;
        private int notNullOnly;
        private boolean swallowsFailure;
        private final Set<String> calls = new HashSet<>();
    }

    private TestAssertionChecker() {
    }

    public static void main(String[] arguments) throws IOException {
        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        try (StandardJavaFileManager files =
                     compiler.getStandardFileManager(null, null, StandardCharsets.UTF_8)) {
            JavacTask task = (JavacTask) compiler.getTask(
                    null, files, null, null, null, files.getJavaFileObjects(new File(arguments[0])));
            CompilationUnitTree unit = task.parse().iterator().next();
            SourcePositions positions = Trees.instance(task).getSourcePositions();
            List<Findings> methods = new ArrayList<>();
            new TreeScanner<Void, Void>() {
                @Override
                public Void visitClass(ClassTree tree, Void unused) {
                    for (Tree member : tree.getMembers()) {
                        if (member instanceof MethodTree && ((MethodTree) member).getBody() != null) {
                            Findings findings = inspect((MethodTree) member);
                            findings.line = unit.getLineMap().getLineNumber(
                                    positions.getStartPosition(unit, member));
                            methods.add(findings);
                        }
                    }
                    return super.visitClass(tree, unused);
                }
            }.scan(unit, null);

            Set<String> asserting = assertingMethods(methods);
            for (Findings method : methods) {
                System.out.println(method.name + "\t" + method.line + "\t" + method.real + "\t"
                        + problem(method, asserting));
            }
        }
    }

    private static Set<String> assertingMethods(List<Findings> methods) {
        Set<String> asserting = new HashSet<>();
        boolean changed = true;
        while (changed) {
            changed = false;
            for (Findings method : methods) {
                boolean delegated = method.calls.stream().anyMatch(asserting::contains);
                if ((method.real > 0 || delegated) && asserting.add(method.name)) {
                    changed = true;
                }
            }
        }
        return asserting;
    }

    private static String problem(Findings method, Set<String> asserting) {
        if (method.swallowsFailure) {
            return "swallowed";
        }
        if (asserting.contains(method.name)) {
            return "";
        }
        if (method.notNullOnly > 0) {
            return "not-null-only";
        }
        return method.constant > 0 ? "constant" : "missing";
    }

    private static Findings inspect(MethodTree method) {
        Findings findings = new Findings();
        findings.name = method.getName().toString();
        if (expectsException(method)) {
            findings.real++;
        }
        new TreeScanner<Void, Void>() {
            @Override
            public Void visitMethodInvocation(MethodInvocationTree tree, Void unused) {
                // 從鏈式呼叫的最外層開始看，例如 assertThat(x).as("...").isEqualTo(1)。
                List<MethodInvocationTree> chain = chain(tree);
                classify(chain, findings);
                for (MethodInvocationTree call : chain) {
                    scan(call.getArguments(), null);
                }
                ExpressionTree receiver = receiver(chain.get(0));
                return receiver == null ? null : scan(receiver, null);
            }

            @Override
            public Void visitCatch(CatchTree tree, Void unused) {
                String types = tree.getParameter().getType().toString();
                for (String type : types.split("\\|")) {
                    String simple = type.trim().substring(type.trim().lastIndexOf('.') + 1);
                    if (ASSERTION_ERRORS.contains(simple) && !handlesError(tree)) {
                        findings.swallowsFailure = true;
                    }
                }
                return super.visitCatch(tree, unused);
            }
        }.scan(method.getBody(), null);
        return findings;
    }

    /** JUnit 4 以 {@code @Test(expected = X.class)} 驗證例外，方法內不會有斷言。 */
    private static boolean expectsException(MethodTree method) {
        for (AnnotationTree annotation : method.getModifiers().getAnnotations()) {
            String type = annotation.getAnnotationType().toString();
            if (!type.equals("Test") && !type.equals("org.junit.Test")) {
                continue;
            }
            for (ExpressionTree argument : annotation.getArguments()) {
                if (argument instanceof AssignmentTree
                        && ((AssignmentTree) argument).getVariable().toString().equals("expected")) {
                    return true;
                }
            }
        }
        return false;
    }

    private static boolean handlesError(CatchTree tree) {
        Boolean handled = new TreeScanner<Boolean, Void>() {
            @Override
            public Boolean visitThrow(ThrowTree node, Void unused) {
                return true;
            }

            @Override
            public Boolean visitMethodInvocation(MethodInvocationTree node, Void unused) {
                return ASSERTION.matcher(name(node)).matches() ? Boolean.TRUE
                        : super.visitMethodInvocation(node, unused);
            }

            @Override
            public Boolean reduce(Boolean first, Boolean second) {
                return Boolean.TRUE.equals(first) || Boolean.TRUE.equals(second);
            }
        }.scan(tree.getBlock(), null);
        return Boolean.TRUE.equals(handled);
    }

    private static void classify(List<MethodInvocationTree> chain, Findings findings) {
        int start = 0;
        while (start < chain.size() && !ASSERTION.matcher(name(chain.get(start))).matches()) {
            start++;
        }
        if (start == chain.size()) {
            for (MethodInvocationTree call : chain) {
                if (receiver(call) == null || receiver(call).toString().equals("this")) {
                    findings.calls.add(name(call));
                }
            }
            return;
        }
        MethodInvocationTree assertion = chain.get(start);
        String name = name(assertion);
        List<? extends ExpressionTree> arguments = assertion.getArguments();
        List<MethodInvocationTree> checks = new ArrayList<>();
        for (MethodInvocationTree call : chain.subList(start + 1, chain.size())) {
            if (!DESCRIPTIONS.contains(name(call))) {
                checks.add(call);
            }
        }
        // 自訂的 assertXxx 輔助方法由該方法自己的內容決定，這裡只記錄呼叫。
        if (receiver(assertion) == null) {
            findings.calls.add(name);
        }
        if (name.equals("assertThat") && arguments.size() == 1) {
            ExpressionTree actual = arguments.get(0);
            if (checks.isEmpty() && receiver(assertion) == null) {
                return;
            }
            if (alwaysTrue(actual, checks)) {
                findings.constant++;
            } else if (checks.stream().allMatch(call -> name(call).equals("isNotNull"))) {
                findings.notNullOnly++;
            } else {
                findings.real++;
            }
        } else if (name.equals("assertNotNull")) {
            findings.notNullOnly++;
        } else if (name.startsWith("assert") && !arguments.isEmpty() && constantArguments(arguments)) {
            findings.constant++;
        } else {
            findings.real++;
        }
    }

    private static boolean alwaysTrue(ExpressionTree actual, List<MethodInvocationTree> checks) {
        boolean literals = actual instanceof LiteralTree;
        for (MethodInvocationTree check : checks) {
            for (ExpressionTree argument : check.getArguments()) {
                if (sameValue(actual, argument)) {
                    return true;
                }
                literals &= argument instanceof LiteralTree;
            }
        }
        return literals;
    }

    private static boolean constantArguments(List<? extends ExpressionTree> arguments) {
        return arguments.stream().allMatch(argument -> argument instanceof LiteralTree)
                || arguments.size() >= 2 && sameValue(arguments.get(0), arguments.get(1));
    }

    /** 只有同一個變數才算相同；方法呼叫兩次可能得到不同結果，屬於有效比較。 */
    private static boolean sameValue(ExpressionTree first, ExpressionTree second) {
        return first instanceof IdentifierTree && first.toString().equals(second.toString());
    }

    private static List<MethodInvocationTree> chain(MethodInvocationTree outermost) {
        List<MethodInvocationTree> calls = new ArrayList<>();
        ExpressionTree current = outermost;
        while (current instanceof MethodInvocationTree) {
            calls.add(0, (MethodInvocationTree) current);
            current = receiver((MethodInvocationTree) current);
        }
        return calls;
    }

    private static ExpressionTree receiver(MethodInvocationTree call) {
        ExpressionTree select = call.getMethodSelect();
        return select instanceof MemberSelectTree ? ((MemberSelectTree) select).getExpression() : null;
    }

    private static String name(MethodInvocationTree call) {
        ExpressionTree select = call.getMethodSelect();
        return select instanceof MemberSelectTree
                ? ((MemberSelectTree) select).getIdentifier().toString()
                : select.toString();
    }
}
