import com.sun.source.tree.ClassTree;
import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.MethodTree;
import com.sun.source.tree.Tree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.TreeScanner;
import com.sun.source.util.Trees;
import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import javax.tools.JavaCompiler;
import javax.tools.StandardJavaFileManager;
import javax.tools.ToolProvider;

/**
 * 找出每個案例編號標在哪個方法旁，逐行輸出「編號、Tab、方法名稱」。
 *
 * <p>方法的範圍從前一個成員結束處開始，到方法本體結束為止，因此包含上方註解、
 * 標註（例如 {@code @DisplayName}）與方法內的註解。
 */
public final class TestCaseLocator {

    private static final Pattern CASE_ID = Pattern.compile("(?<!\\w)UT-\\d{3,}(?!\\d)");

    private TestCaseLocator() {
    }

    public static void main(String[] arguments) throws IOException {
        String path = arguments[0];
        String source = new String(Files.readAllBytes(Paths.get(path)), StandardCharsets.UTF_8);
        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        try (StandardJavaFileManager files =
                     compiler.getStandardFileManager(null, null, StandardCharsets.UTF_8)) {
            JavacTask task = (JavacTask) compiler.getTask(
                    null, files, null, null, null, files.getJavaFileObjects(new File(path)));
            CompilationUnitTree unit = task.parse().iterator().next();
            SourcePositions positions = Trees.instance(task).getSourcePositions();
            new TreeScanner<Void, Void>() {
                @Override
                public Void visitClass(ClassTree tree, Void unused) {
                    int regionStart = (int) positions.getStartPosition(unit, tree);
                    for (Tree member : tree.getMembers()) {
                        int end = (int) positions.getEndPosition(unit, member);
                        if (end < 0) {
                            continue;
                        }
                        if (member instanceof MethodTree) {
                            Matcher matcher = CASE_ID.matcher(source.substring(regionStart, end));
                            while (matcher.find()) {
                                System.out.println(matcher.group() + "\t" + ((MethodTree) member).getName());
                            }
                        }
                        regionStart = end;
                    }
                    return super.visitClass(tree, unused);
                }
            }.scan(unit, null);
        }
    }
}
