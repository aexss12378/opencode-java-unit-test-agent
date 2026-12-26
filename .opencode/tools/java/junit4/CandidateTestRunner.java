import org.junit.runner.JUnitCore;
import org.junit.runner.Result;

/** JUnit 4 版的 {@code CandidateTestRunner}，結束碼意義相同。只能使用 Java 8 的語法與 API。 */
public final class CandidateTestRunner {

    private CandidateTestRunner() {
    }

    public static void main(String[] arguments) throws ClassNotFoundException {
        Result result = JUnitCore.runClasses(Class.forName(arguments[0]));
        int exitCode = result.getFailureCount() > 0 ? 1 : result.getRunCount() == 0 ? 2 : 0;
        // 受測程式可能留下非 daemon 執行緒，因此不等待它們結束。
        Runtime.getRuntime().halt(exitCode);
    }
}
