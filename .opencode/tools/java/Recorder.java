package opencodecombinations;

import java.io.IOException;
import java.io.UncheckedIOException;
import java.lang.reflect.Field;
import java.lang.reflect.Modifier;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.nio.file.StandardOpenOption;
import java.util.HashSet;
import java.util.Set;

/**
 * 由 {@code CombinationChecker} 插入受測類別的呼叫，把實際收到的值寫到檔案。
 *
 * <p>只能使用 Java 8 的語法與 API，因為它會以受測專案的 JDK 編譯與執行。
 */
public final class Recorder {

    /** 物件往內看幾層；例如書本裡的書籍資料是第二層。 */
    private static final int MAXIMUM_DEPTH = 3;
    private static final String FILE = System.getProperty("opencodecombinations");
    /** 只看這個套件底下的物件；沒有設定就不看物件的狀態。 */
    private static final String PROJECT = System.getProperty("opencodecombinations.project");
    private static final Set<String> SEEN = new HashSet<>();
    /** 讀取狀態時會呼叫專案的方法，那些呼叫不是測試做的，不能記錄。 */
    private static final ThreadLocal<Boolean> READING = new ThreadLocal<>();

    private Recorder() {
    }

    /** 記錄方法同時收到的 enum 與 boolean 參數。 */
    public static void record(int method, Object... values) {
        if (READING.get() != null) {
            return;
        }
        StringBuilder line = new StringBuilder("values\t").append(method);
        for (Object value : values) {
            if (value == null) {
                return;
            }
            line.append('\t').append(text(value));
        }
        write(line.toString());
    }

    /** 記錄物件的狀態：自己與內部物件的 enum、boolean 欄位，以及 {@code isXxx()}、{@code hasXxx()}。 */
    public static void state(int method, String name, Object value) {
        if (PROJECT == null || READING.get() != null) {
            return;
        }
        READING.set(true);
        try {
            read("state\t" + method + "\t" + name + "\t", "", value, 1);
        } finally {
            READING.remove();
        }
    }

    private static void read(String prefix, String path, Object value, int depth) {
        if (value == null) {
            return;
        }
        if (value instanceof Boolean) {
            write(prefix + path + "\t" + value + "\tfalse\ttrue");
            return;
        }
        if (!value.getClass().getName().startsWith(PROJECT)) {
            return;
        }
        if (value instanceof Enum) {
            StringBuilder line = new StringBuilder(prefix + path + "\t" + text(value));
            for (Object constant : ((Enum<?>) value).getDeclaringClass().getEnumConstants()) {
                line.append('\t').append(text(constant));
            }
            write(line.toString());
            return;
        }
        if (depth > MAXIMUM_DEPTH || isMock(value)) {
            return;
        }
        String inner = path.isEmpty() ? "" : path + ".";
        for (Class<?> type = value.getClass();
                type != null && type.getName().startsWith(PROJECT);
                type = type.getSuperclass()) {
            for (Field field : type.getDeclaredFields()) {
                if (Modifier.isStatic(field.getModifiers()) || field.isSynthetic()) {
                    continue;
                }
                try {
                    field.setAccessible(true);
                    read(prefix, inner + field.getName(), field.get(value), depth + 1);
                } catch (IllegalAccessException | RuntimeException exception) {
                    // 讀不到的欄位就不核對。
                    continue;
                }
            }
            for (java.lang.reflect.Method method : type.getDeclaredMethods()) {
                if (Modifier.isStatic(method.getModifiers())
                        || method.isSynthetic()
                        || method.getParameterCount() > 0
                        || method.getReturnType() != boolean.class
                        || !method.getName().matches("(is|has)[A-Z].*")) {
                    continue;
                }
                try {
                    method.setAccessible(true);
                    read(prefix, inner + method.getName() + "()", method.invoke(value), depth + 1);
                } catch (ReflectiveOperationException | RuntimeException exception) {
                    // 目前的狀態不能呼叫這個方法，就不核對。
                    continue;
                }
            }
        }
    }

    /** 替身的欄位都是預設值，不代表測試給的狀態。 */
    private static boolean isMock(Object value) {
        try {
            Object details = Class.forName("org.mockito.Mockito")
                    .getMethod("mockingDetails", Object.class)
                    .invoke(null, value);
            return (Boolean) Class.forName("org.mockito.MockingDetails").getMethod("isMock").invoke(details);
        } catch (ReflectiveOperationException | LinkageError exception) {
            return false;
        }
    }

    private static String text(Object value) {
        return value instanceof Enum ? ((Enum<?>) value).name() : value.toString();
    }

    private static synchronized void write(String line) {
        if (!SEEN.add(line)) {
            return;
        }
        try {
            // 測試執行程式會直接結束 JVM，因此每筆都立即寫入。
            Files.write(Paths.get(FILE), (line + "\n").getBytes("UTF-8"),
                    StandardOpenOption.CREATE, StandardOpenOption.APPEND);
        } catch (IOException exception) {
            throw new UncheckedIOException(exception);
        }
    }
}
