package opencodecombinations;

import java.io.IOException;
import java.io.UncheckedIOException;
import java.lang.reflect.Array;
import java.lang.reflect.Field;
import java.lang.reflect.Modifier;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.nio.file.StandardOpenOption;
import java.time.Duration;
import java.time.Instant;
import java.time.LocalDateTime;
import java.time.OffsetDateTime;
import java.time.ZoneId;
import java.time.ZonedDateTime;
import java.util.ArrayList;
import java.util.Calendar;
import java.util.Collection;
import java.util.Collections;
import java.util.ConcurrentModificationException;
import java.util.Date;
import java.util.HashMap;
import java.util.HashSet;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;
import java.util.NoSuchElementException;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import java.util.regex.Pattern;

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
    /** 候選測試的類別名稱，用來從堆疊找出是哪個測試。 */
    private static final String TEST = System.getProperty("opencodecombinations.test", "");
    /** 只記錄每個測試傳入的內容與結果，用來找重複的測試；看不出內容的物件一律當成不同。 */
    private static final boolean INPUTS = Boolean.getBoolean("opencodecombinations.inputs");
    private static final int DETAIL_DEPTH = 8;
    private static final int MAXIMUM_INPUT_DEPTH = 50;
    /** 這次呼叫出現過的識別碼，依出現順序編號。 */
    private static final ThreadLocal<Map<Object, Integer>> IDENTIFIERS = ThreadLocal.withInitial(HashMap::new);
    /** 只記錄輸入時，這次看過的物件依序編號；重複出現只寫編號，互相參照時才不會走不完。 */
    private static final ThreadLocal<Map<Object, Integer>> VISITED = ThreadLocal.withInitial(IdentityHashMap::new);
    /** 物件太大時不再往內看，當成不同。 */
    private static final int MAXIMUM_OBJECTS = 20_000;
    private static final Pattern UUID_TEXT =
            Pattern.compile("[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}");
    private static final Instant STARTED = Instant.now();
    private static final Set<String> SEEN = new HashSet<>();
    /** 讀取狀態時會呼叫專案的方法，那些呼叫不是測試做的，不能記錄。 */
    private static final ThreadLocal<Boolean> READING = new ThreadLocal<>();

    private Recorder() {
    }

    /** 記錄方法同時收到的 enum 與 boolean 參數。 */
    public static void record(int method, Object... values) {
        if (INPUTS || READING.get() != null) {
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

    /**
     * 記錄物件的狀態：自己與內部物件的 enum、boolean 欄位，以及 {@code isXxx()}、{@code hasXxx()}。
     *
     * @return 這次呼叫看到的狀態，交給 {@link #returned} 或 {@link #thrown} 和結果一起記錄
     */
    public static Object states(int method, String[] names, Object[] values) {
        List<String> lines = new ArrayList<>();
        if (PROJECT == null || READING.get() != null) {
            return "";
        }
        StringBuilder call = new StringBuilder();
        READING.set(true);
        try {
            if (INPUTS) {
                IDENTIFIERS.get().clear();
                VISITED.get().clear();
                for (Object value : values) {
                    call.append('\t').append(summary(value, 0));
                }
                String input = method + "\t" + runningTest() + "\t" + UUID.nameUUIDFromBytes(call.toString().getBytes());
                write("input\t" + input);
                return input;
            }
            for (int index = 0; index < names.length; index++) {
                read(lines, method + "\t" + names[index] + "\t", "", "\t\t", values[index], 1);
            }
            call.append('\t').append(lines.size());
            for (String line : lines) {
                String[] parts = line.split("\t", -1);
                call.append('\t').append(String.join("\t", parts[1], parts[2], parts[3]));
            }
            IDENTIFIERS.get().clear();
            for (int index = 0; index < names.length; index++) {
                details(call, names[index], values[index], 0);
            }
        } finally {
            READING.remove();
        }
        for (String line : lines) {
            write("state\t" + line);
        }
        return lines.isEmpty() ? "" : method + "\t%s" + call;
    }

    /** 記錄回傳的結果，並原封不動交回。 */
    public static <T> T returned(Object states, T value) {
        outcome(states, INPUTS ? content(value) : describe(value));
        return value;
    }

    /** 記錄拋出例外；不分種類，否則每種輸入檢查都會變成一種結果。 */
    public static void thrown(Object states, Throwable thrown) {
        outcome(states, INPUTS ? UUID_TEXT.matcher(thrown.toString()).replaceAll("識別碼") : "拋出例外");
        if (!INPUTS && READING.get() == null) {
            crash(thrown);
        }
    }

    /**
     * 記錄沒有人寫 {@code throw}、卻從受測類別漏出來的例外，例如對 null 呼叫方法。
     *
     * <p>專案自己丟出的例外也會寫進來，由 Python 看原始碼那一行排除；這裡讀不到原始碼。
     */
    private static void crash(Throwable thrown) {
        if (!isCrash(thrown) || TEST.isEmpty()) {
            return;
        }
        // 第 0 到 2 層依序是這個方法、thrown 和接住例外的受測方法。
        StackTraceElement[] callers = new Throwable().getStackTrace();
        String target = topLevel(callers[2].getClassName());
        String test = null;
        for (int index = 3; index < callers.length; index++) {
            if (topLevel(callers[index].getClassName()).equals(target)) {
                return; // 還在受測類別裡，外層可能會處理。
            }
            if (callers[index].getClassName().equals(TEST) || callers[index].getClassName().startsWith(TEST + "$")) {
                test = callers[index].getMethodName();
            }
        }
        String project = PROJECT == null ? target : PROJECT;
        StackTraceElement[] trace = thrown.getStackTrace();
        for (int index = 0; index < trace.length; index++) {
            String name = trace[index].getClassName();
            if (topLevel(name).equals(TEST)) {
                return; // 測試自己寫的替身丟出的。
            }
            if (name.startsWith(project)) {
                boolean checked = index > 0 && (trace[index - 1].getClassName().equals("java.util.Objects")
                        || trace[index - 1].getMethodName().equals("orElseThrow"));
                if (test != null && !checked) {
                    write(String.join("\t", "crash", thrown.getClass().getSimpleName(), topLevel(name),
                            String.valueOf(trace[index].getLineNumber()), index == 0 ? "project" : "jdk", test));
                }
                return;
            }
            if (!name.matches("(java|javax|jdk|sun)\\..*")) {
                return; // 例如 Guava 或 Spring 的參數檢查，是刻意丟出的。
            }
        }
    }

    /** 堆疊最外層屬於測試類別的方法，內部類別寫成 {@code $Inner#method}；不是由測試方法直接執行時是空字串。 */
    private static String runningTest() {
        String test = "";
        for (StackTraceElement caller : new Throwable().getStackTrace()) {
            String name = caller.getClassName();
            if (name.equals(TEST) || name.startsWith(TEST + "$")) {
                // 另開執行緒執行的 lambda 名稱是 lambda$方法$編號。
                test = name.substring(TEST.length()) + "#"
                        + caller.getMethodName().replaceFirst("^lambda\\$(.+)\\$\\d+$", "$1");
            }
        }
        return test;
    }

    /** 結果的完整內容。 */
    private static String content(Object value) {
        if (READING.get() != null) {
            return "";
        }
        READING.set(true);
        IDENTIFIERS.get().clear();
        VISITED.get().clear();
        try {
            return summary(value, 0);
        } finally {
            READING.remove();
        }
    }

    private static boolean isCrash(Throwable thrown) {
        if (thrown instanceof NullPointerException) {
            // Lombok 的 @NonNull 是刻意檢查，但原始碼看不到 throw。
            return !String.valueOf(thrown.getMessage()).endsWith("is marked non-null but is null");
        }
        return thrown instanceof IndexOutOfBoundsException || thrown instanceof ClassCastException
                || thrown instanceof ArithmeticException || thrown instanceof NegativeArraySizeException
                || thrown instanceof ArrayStoreException || thrown instanceof NoSuchElementException
                || thrown instanceof ConcurrentModificationException
                || thrown instanceof UnsupportedOperationException || thrown instanceof StackOverflowError;
    }

    private static String topLevel(String name) {
        int nested = name.indexOf('$');
        return nested < 0 ? name : name.substring(0, nested);
    }

    private static void outcome(Object states, String outcome) {
        // 同一次呼叫的狀態寫在同一行，才知道哪些狀態一起出現過。
        String call = (String) states;
        if (!call.isEmpty() && INPUTS) {
            write("input\t" + call + " " + UUID.nameUUIDFromBytes(outcome.getBytes()));
        } else if (!call.isEmpty()) {
            write("call\t" + call.replace("%s", outcome));
        }
    }

    /** 記錄每個欄位內容的摘要，用來判斷兩次呼叫是不是只差一個狀態。 */
    private static void details(StringBuilder call, String path, Object value, int depth) {
        if (value != null && !(value instanceof Enum) && depth < DETAIL_DEPTH
                && value.getClass().getName().startsWith(PROJECT) && !isMock(value)) {
            for (Class<?> type = value.getClass();
                    type != null && type.getName().startsWith(PROJECT);
                    type = type.getSuperclass()) {
                for (Field field : type.getDeclaredFields()) {
                    if (!Modifier.isStatic(field.getModifiers()) && !field.isSynthetic()) {
                        details(call, path + "." + field.getName(), content(field, value), depth + 1);
                    }
                }
            }
            return;
        }
        call.append('\t').append(path).append('\t')
                .append(Integer.toHexString(summary(value, depth).hashCode()));
    }

    private static Object content(Field field, Object owner) {
        try {
            field.setAccessible(true);
            return field.get(owner);
        } catch (IllegalAccessException | RuntimeException exception) {
            return "讀不到";
        }
    }

    private static String summary(Object value, int depth) {
        if (value == null) {
            return "null";
        }
        if (depth >= (INPUTS ? MAXIMUM_INPUT_DEPTH : DETAIL_DEPTH)) {
            return INPUTS ? unknown(value) : "太深";
        }
        if (value instanceof Collection) {
            List<String> items = new ArrayList<>();
            for (Object item : (Collection<?>) value) {
                items.add(summary(item, depth + 1));
            }
            if (!(value instanceof List)) {
                Collections.sort(items);
            }
            return items.toString();
        }
        if (value instanceof Map) {
            List<String> items = new ArrayList<>();
            for (Map.Entry<?, ?> entry : ((Map<?, ?>) value).entrySet()) {
                items.add(summary(entry.getKey(), depth + 1) + "=" + summary(entry.getValue(), depth + 1));
            }
            Collections.sort(items);
            return items.toString();
        }
        if (value instanceof UUID || value instanceof String && UUID_TEXT.matcher((String) value).matches()) {
            // 測試常用隨機識別碼，有些專案存成字串；只看是不是同一個，不看內容。
            Map<Object, Integer> seen = IDENTIFIERS.get();
            seen.putIfAbsent(value, seen.size());
            return "識別碼 " + seen.get(value);
        }
        Instant time = time(value);
        if (time != null) {
            // 測試和受測方法常用現在時間；差幾毫秒不算不同，否則每次驗證要求的項目會不一樣。
            long seconds = Duration.between(STARTED, time).getSeconds();
            if (INPUTS) {
                // 由現在時間加減天數得到的，和整天只差測試執行的時間；其他是寫死的，差 1 奈秒也可能在測界線。
                long rest = Math.floorMod(seconds, 86_400L);
                boolean relative = Math.abs(seconds) < 86_400 || rest < 120 || rest > 86_280;
                return relative && time.getNano() != 0 ? "時間 " + Math.round(seconds / 60.0) : value.toString();
            }
            return "時間 " + Math.round(seconds / 3600.0);
        }
        if (INPUTS) {
            return exact(value, depth);
        }
        String type = value.getClass().getName();
        if (value instanceof Enum || type.startsWith("java.")) {
            return value.toString();
        }
        if (!type.startsWith(PROJECT) || isMock(value) || value.getClass().isSynthetic()) {
            return type;
        }
        StringBuilder fields = new StringBuilder();
        details(fields, "", value, depth);
        return fields.toString();
    }

    /** 寫出物件的全部內容，包含第三方的容器與 lambda 用到的值。 */
    private static String exact(Object value, int depth) {
        String type = value.getClass().getName();
        if (value instanceof Enum) {
            return type + "." + ((Enum<?>) value).name();
        }
        Map<Object, Integer> visited = VISITED.get();
        List<String> items = new ArrayList<>();
        if (value.getClass().isArray()) {
            for (int index = 0; index < Array.getLength(value); index++) {
                items.add(summary(Array.get(value, index), depth + 1));
            }
            return type + items;
        }
        if (value instanceof Optional) {
            return type + summary(((Optional<?>) value).orElse(null), depth + 1);
        }
        if (type.matches("(java|javax|jdk|sun|com\\.sun)\\..*")) {
            // 沒有改寫 toString 的物件會帶記憶體位址，因此每個都不同。
            return type + " " + value;
        }
        if (visited.containsKey(value)) {
            return "#" + visited.get(value);
        }
        if (visited.size() >= MAXIMUM_OBJECTS) {
            return unknown(value);
        }
        visited.put(value, visited.size());
        if (isMock(value)) {
            return type + stubs(value);
        }
        if (value instanceof Iterable && !type.startsWith(PROJECT)) {
            for (Object item : (Iterable<?>) value) {
                if (items.size() >= MAXIMUM_OBJECTS) {
                    return unknown(value);
                }
                items.add(summary(item, depth + 1));
            }
            if (type.contains("Set") || type.contains("Map")) {
                Collections.sort(items);
            }
            return type + items;
        }
        for (Class<?> owner = value.getClass(); owner != null && owner != Object.class; owner = owner.getSuperclass()) {
            for (Field field : owner.getDeclaredFields()) {
                if (!Modifier.isStatic(field.getModifiers())) {
                    try {
                        field.setAccessible(true);
                        items.add(field.getName() + "=" + summary(field.get(value), depth + 1));
                    } catch (IllegalAccessException | RuntimeException exception) {
                        return unknown(value);
                    }
                }
            }
        }
        return type + items;
    }

    private static String unknown(Object value) {
        return value.getClass().getName() + "@" + System.identityHashCode(value);
    }

    /** 取出由現在時間算出來的值；除了 Instant，整秒的是測試寫死的日期，仍逐字比對。 */
    private static Instant time(Object value) {
        if (value instanceof Instant) {
            return (Instant) value;
        }
        Instant time = null;
        if (value instanceof Date) {
            time = Instant.ofEpochMilli(((Date) value).getTime());
        } else if (value instanceof Calendar) {
            time = ((Calendar) value).toInstant();
        } else if (value instanceof LocalDateTime) {
            time = ((LocalDateTime) value).atZone(ZoneId.systemDefault()).toInstant();
        } else if (value instanceof OffsetDateTime) {
            time = ((OffsetDateTime) value).toInstant();
        } else if (value instanceof ZonedDateTime) {
            time = ((ZonedDateTime) value).toInstant();
        }
        return time == null || time.getNano() == 0 ? null : time;
    }

    /** 只分辨結果的種類，不看內容；否則每個不同的金額都會變成一種結果。 */
    private static String describe(Object value) {
        if (value == null) {
            return "回傳 null";
        }
        if (value instanceof Boolean || value instanceof Enum) {
            return "回傳 " + text(value);
        }
        if (value instanceof Optional) {
            return ((Optional<?>) value).isPresent() ? "回傳有值的 Optional" : "回傳空的 Optional";
        }
        Class<?> type = value.getClass();
        if (type.getName().startsWith("java.") || type.isArray() || type.isSynthetic() || isMock(value)) {
            return "正常回傳";
        }
        return "回傳 " + type.getSimpleName();
    }

    /** @param member 物件的類別、宣告這個狀態的類別、欄位或方法名稱，用來判斷受測方法讀不讀得到 */
    private static void read(
            List<String> lines, String prefix, String path, String member, Object value, int depth) {
        if (value == null) {
            return;
        }
        if (value instanceof Boolean) {
            lines.add(prefix + path + "\t" + value + "\t" + member + "\tfalse\ttrue");
            return;
        }
        if (!value.getClass().getName().startsWith(PROJECT)) {
            return;
        }
        if (value instanceof Enum) {
            StringBuilder line = new StringBuilder(prefix + path + "\t" + text(value) + "\t" + member);
            for (Object constant : ((Enum<?>) value).getDeclaringClass().getEnumConstants()) {
                line.append('\t').append(text(constant));
            }
            lines.add(line.toString());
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
                    read(lines, prefix, inner + field.getName(),
                            value.getClass().getName() + "\t" + type.getName() + "\t" + field.getName(),
                            field.get(value), depth + 1);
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
                    read(lines, prefix, inner + method.getName() + "()",
                            value.getClass().getName() + "\t" + type.getName() + "\t" + method.getName() + "()",
                            method.invoke(value), depth + 1);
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

    /** 替身設定了哪些回應；只有回應不同的兩個測試不算相同。 */
    private static String stubs(Object mock) {
        try {
            Object details = Class.forName("org.mockito.Mockito")
                    .getMethod("mockingDetails", Object.class).invoke(null, mock);
            List<String> stubs = new ArrayList<>();
            for (Object stub : (Collection<?>) Class.forName("org.mockito.MockingDetails")
                    .getMethod("getStubbings").invoke(details)) {
                stubs.add(stub.toString());
            }
            Collections.sort(stubs);
            return stubs.toString();
        } catch (ReflectiveOperationException | LinkageError exception) {
            return unknown(mock);
        }
    }

    private static String text(Object value) {
        return value instanceof Enum ? ((Enum<?>) value).name() : value.toString();
    }

    /** 第一次出現的內容才寫入。 */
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
