import static org.junit.platform.engine.discovery.DiscoverySelectors.selectClass;

import org.junit.platform.launcher.core.LauncherDiscoveryRequestBuilder;
import org.junit.platform.launcher.core.LauncherFactory;
import org.junit.platform.launcher.listeners.SummaryGeneratingListener;
import org.junit.platform.launcher.listeners.TestExecutionSummary;

/** 在獨立 JVM 執行單一測試類別；結束碼 0 代表全部通過，1 代表至少一個失敗，2 代表沒有測試。只能使用 Java 8 的語法與 API。 */
public final class CandidateTestRunner {

    private CandidateTestRunner() {
    }

    public static void main(String[] arguments) {
        SummaryGeneratingListener listener = new SummaryGeneratingListener();
        LauncherFactory.create().execute(
                LauncherDiscoveryRequestBuilder.request().selectors(selectClass(arguments[0])).build(),
                listener
        );
        TestExecutionSummary summary = listener.getSummary();
        int exitCode = summary.getTotalFailureCount() > 0 ? 1 : summary.getTestsFoundCount() == 0 ? 2 : 0;
        // 受測程式可能留下非 daemon 執行緒，因此不等待它們結束。
        Runtime.getRuntime().halt(exitCode);
    }
}
