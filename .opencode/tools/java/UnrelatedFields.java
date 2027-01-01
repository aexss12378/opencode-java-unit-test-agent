import java.io.File;
import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.math.BigDecimal;
import java.net.URL;
import java.net.URLClassLoader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.time.Instant;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collection;
import java.util.Collections;
import java.util.Comparator;
import java.util.Date;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Random;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.stream.Collectors;

/**
 * 產生測試：把方法用不到的欄位逐一換掉，結果應該不變。用來抓「多加了不該有的條件」。
 *
 * <p>先用 {@link StateReads} 找出方法讀不到的欄位，再實際執行目前的程式，找出能得到各種結果的最少設定。
 * 產生的程式只有固定的值，沒有亂數；換了時區與語系會變的結果不產生。
 * 只處理能用無參數建構子與 setter 建立的物件。只能使用 Java 8 的語法與 API。
 *
 * <p>參數依序為：受測類別、測試 classpath、暫存目錄、{@code CandidateTestRunner.java} 的路徑、
 * JUnit 版本（4 或 5）、要處理的方法名稱（逗號分隔）、結果檔。
 */
public final class UnrelatedFields {

    /** 找不同結果時隨機組合的次數；種子固定，每次產生的測試都一樣。 */
    private static final int TRIES = 2_000;
    private static final String TEST_CLASS = "OpencodeUnrelatedFieldsTest";
    /** 距今很遠，和現在時間比較的結果不會隨執行日期改變。 */
    private static final int[] YEARS = {1900, 1901, 2900};

    /** 一個值與寫出它的 Java 程式。物件每次都重新建立，測試之間才不會互相影響。 */
    private static final class Value {
        private final String code;
        private final Creator creator;

        Value(String code, Creator creator) {
            this.code = code;
            this.creator = creator;
        }
    }

    private interface Creator {
        Object create() throws ReflectiveOperationException;
    }

    /** 用 setter 改得到的欄位。 */
    private static final class Property {
        private final Method setter;
        private final Field field;
        private final List<Value> values;

        Property(Method setter, Field field, List<Value> values) {
            this.setter = setter;
            this.field = field;
            this.values = values;
        }
    }

    /** 受測物件或一個參數。{@code values} 是參數可用的簡單值，{@code null} 代表要用 setter 組出來的物件。 */
    private static final class Subject {
        private final String name;
        private final Class<?> type;
        private final List<Value> values;
        private final List<Property> properties = new ArrayList<>();
        private final Set<Property> related = new HashSet<>();

        Subject(String name, Class<?> type, List<Value> values) {
            this.name = name;
            this.type = type;
            this.values = values;
        }
    }

    /** 一項設定；{@code property} 為 {@code null} 代表直接指定參數的值。 */
    private static final class Setting {
        private final Subject subject;
        private final Property property;
        private final Value value;

        Setting(Subject subject, Property property, Value value) {
            this.subject = subject;
            this.property = property;
            this.value = value;
        }

    }

    private static final class Result {
        private final Object value;

        Result(Object value) {
            this.value = value;
        }
    }

    private final Class<?> target;
    private final StateReads reads;
    private final boolean junit4;
    /** 每種物件共用一個列出所有改法的方法，各個測試只寫要排除哪些欄位。 */
    private final Map<Class<?>, String> helpers = new LinkedHashMap<>();

    private UnrelatedFields(Class<?> target, StateReads reads, boolean junit4) {
        this.target = target;
        this.reads = reads;
        this.junit4 = junit4;
    }

    public static void main(String[] arguments) throws Exception {
        String className = arguments[0];
        String classpath = arguments[1];
        Path work = Paths.get(arguments[2]);
        Path runnerSource = Paths.get(arguments[3]);
        boolean junit4 = arguments[4].equals("4");
        Set<String> names = new HashSet<>(Arrays.asList(arguments[5].split(",")));
        Path output = Paths.get(arguments[6]);

        List<URL> urls = new ArrayList<>();
        for (String entry : classpath.split(File.pathSeparator)) {
            urls.add(new File(entry).toURI().toURL());
        }
        ClassLoader loader = new URLClassLoader(urls.toArray(new URL[0]), UnrelatedFields.class.getClassLoader());
        Thread.currentThread().setContextClassLoader(loader);
        Class<?> target = Class.forName(className, false, loader);
        String packageName = packageOf(target);
        String project = CombinationChecker.projectPackage(packageName);
        List<String[]> tests = new ArrayList<>();
        String helpers = "";
        if (project != null) {
            UnrelatedFields generator = new UnrelatedFields(target, new StateReads(classpath, project), junit4);
            // 反射回傳的順序不固定。
            List<Method> methods = Arrays.stream(target.getDeclaredMethods())
                    .filter(method -> names.contains(method.getName()))
                    .sorted(Comparator.comparing(Method::getName).thenComparing(Method::toGenericString))
                    .collect(Collectors.toList());
            Map<String, Integer> used = new TreeMap<>();
            for (Method method : methods) {
                tests.addAll(generator.generate(method, used));
            }
            helpers = generator.helpers.keySet().stream().map(generator::helper).collect(Collectors.joining("\n"));
        }
        tests = verified(tests, helpers, packageName, classpath, work, runnerSource);
        List<String> items = tests.stream().map(test -> "{\"method\":" + CombinationChecker.quote(test[0])
                + ",\"fields\":[" + Arrays.stream(test[1].split(",")).map(CombinationChecker::quote)
                .collect(Collectors.joining(",")) + "],\"source\":" + CombinationChecker.quote(test[2]) + "}")
                .collect(Collectors.toList());
        Files.write(output, ("{\"helpers\":" + CombinationChecker.quote(helpers)
                + ",\"tests\":[" + String.join(",", items) + "]}").getBytes(StandardCharsets.UTF_8));
        // 受測程式可能留下非 daemon 執行緒，因此不等待它們結束。
        Runtime.getRuntime().halt(0);
    }

    /** 只留下能編譯，而且換了時區與語系也通過的測試。 */
    private static List<String[]> verified(
            List<String[]> tests, String helpers, String packageName, String classpath, Path work, Path runnerSource
    ) throws Exception {
        if (tests.isEmpty()) {
            return tests;
        }
        Path runner = Files.createDirectories(work.resolve("runner"));
        String error = CombinationChecker.compile(
                runnerSource, CombinationChecker.read(runnerSource), classpath, runner);
        if (error != null) {
            throw new IllegalStateException(error);
        }
        if (passes(tests, helpers, packageName, classpath, work.resolve("all"), runner)) {
            return tests;
        }
        List<String[]> passed = new ArrayList<>();
        for (String[] test : tests) {
            List<String[]> single = Collections.singletonList(test);
            if (passes(single, helpers, packageName, classpath, work.resolve("test" + passed.size() + test[0]), runner)) {
                passed.add(test);
            }
        }
        return passed;
    }

    private static boolean passes(
            List<String[]> tests, String helpers, String packageName, String classpath, Path directory, Path runner
    ) throws Exception {
        Path classes = Files.createDirectories(directory);
        String source = "package " + packageName + ";\n\npublic class " + TEST_CLASS + " {\n"
                + tests.stream().map(test -> test[2]).collect(Collectors.joining("\n")) + "\n" + helpers + "}\n";
        if (CombinationChecker.compile(classes.resolve(TEST_CLASS + ".java"), source, classpath, classes) != null) {
            return false;
        }
        // 兩個時區相差 25 小時，日期與星期都不同；土耳其文的大小寫轉換和其他語言不同。
        String[][] environments = {
            {"-Duser.timezone=Pacific/Kiritimati", "-Duser.language=tr"},
            {"-Duser.timezone=Pacific/Pago_Pago", "-Duser.language=en"},
        };
        for (String[] environment : environments) {
            if (!CombinationChecker.passes(
                    packageName + "." + TEST_CLASS, classpath, runner, classes, environment)) {
                return false;
            }
        }
        return true;
    }

    /** 一個方法的測試；每項依序為：方法名稱、換掉的欄位、程式。 */
    private List<String[]> generate(Method method, Map<String, Integer> used) {
        boolean isStatic = Modifier.isStatic(method.getModifiers());
        if (method.isSynthetic() || Modifier.isPrivate(method.getModifiers())
                || !isResult(method.getReturnType()) || isObjectMethod(method)) {
            return Collections.emptyList();
        }
        List<Subject> subjects = new ArrayList<>();
        if (!isStatic) {
            if (constructor(target) == null) {
                return Collections.emptyList();
            }
            subjects.add(new Subject("subject", target, null));
        }
        for (Class<?> type : method.getParameterTypes()) {
            List<Value> values = simpleValues(type);
            if (values.isEmpty() && (constructor(type) == null || type.getName().startsWith("java"))) {
                return Collections.emptyList();
            }
            subjects.add(new Subject("argument" + subjects.size(), type, values.isEmpty() ? null : values));
        }
        for (Subject subject : subjects) {
            if (subject.values == null) {
                for (Property property : properties(subject.type)) {
                    subject.properties.add(property);
                    if (reads.canRead(target.getName(), method.getName(), subject.type.getName(),
                            property.field.getDeclaringClass().getName(), property.field.getName())) {
                        subject.related.add(property);
                    }
                }
            }
        }
        if (method.getParameterCount() == 0 && !isStatic && isGetter(method, subjects.get(0))) {
            return Collections.emptyList();
        }
        method.setAccessible(true);
        List<List<Setting>> states = states(method, subjects);
        List<String[]> tests = new ArrayList<>();
        for (Subject subject : subjects) {
            // 位元組碼看不出反射；setter 也可能順便改了別的欄位。實際執行會影響結果的就不算無關。
            Set<String> excluded = subject.properties.stream()
                    .filter(property -> subject.related.contains(property) || property.values.stream()
                            .map(value -> new Setting(subject, property, value))
                            .anyMatch(change -> states.stream().anyMatch(state -> !same(
                                    run(method, subjects, state, null), run(method, subjects, state, change)))))
                    .map(property -> property.setter.getName()).collect(Collectors.toCollection(TreeSet::new));
            String fields = subject.properties.stream()
                    .filter(property -> !excluded.contains(property.setter.getName()))
                    .map(property -> property.field.getName()).distinct().collect(Collectors.joining(","));
            if (!fields.isEmpty() && !states.isEmpty()) {
                String name = "unrelatedFieldsDoNotAffect" + capitalize(method.getName());
                int number = used.merge(name, 1, Integer::sum);
                tests.add(new String[] {method.getName(), fields,
                        render(number == 1 ? name : name + number, method, subjects, subject, states, excluded)});
            }
        }
        return tests;
    }

    /** 每種結果各找出最少的設定；靠不同欄位得到同一種結果的都留下。 */
    private List<List<Setting>> states(Method method, List<Subject> subjects) {
        Map<String, List<Setting>> found = new LinkedHashMap<>();
        Random random = new Random(1);
        for (int attempt = 0; attempt < TRIES; attempt++) {
            List<Setting> state = new ArrayList<>();
            for (Subject subject : subjects) {
                if (subject.values != null) {
                    state.add(new Setting(subject, null, pick(subject.values, random)));
                }
                for (Property property : subject.properties) {
                    if (!subject.related.contains(property)) {
                        continue;
                    }
                    // 第一次全部不設，之後大約設一半。
                    if (attempt > 0 && random.nextBoolean()) {
                        state.add(new Setting(subject, property, pick(property.values, random)));
                    }
                }
            }
            Result result = run(method, subjects, state, null);
            if (result == null || !same(result, run(method, subjects, state, null))) {
                continue;
            }
            List<Setting> order = state.stream().filter(setting -> setting.property != null)
                    .collect(Collectors.toList());
            Collections.shuffle(order, random);
            for (Setting setting : order) {
                List<Setting> fewer = new ArrayList<>(state);
                fewer.remove(setting);
                if (same(result, run(method, subjects, fewer, null))) {
                    state = fewer;
                }
            }
            if (stable(result.value, state)) {
                String key = kind(result.value) + state.stream().filter(setting -> setting.property != null)
                        .map(setting -> setting.subject.name + "." + setting.property.field.getName())
                        .collect(Collectors.toList());
                found.putIfAbsent(key, state);
            }
        }
        return new ArrayList<>(found.values());
    }

    private static Value pick(List<Value> values, Random random) {
        return values.get(random.nextInt(values.size()));
    }

    /** 由日期算出的數字與文字可能是到今天為止的天數，明天就不同。 */
    private static boolean stable(Object value, List<Setting> state) {
        if (value instanceof Number || value instanceof String || value instanceof Character) {
            return literal(value) != null && state.stream().noneMatch(setting -> isDate(
                    setting.property == null ? setting.subject.type : setting.property.field.getType()));
        }
        return value == null || literal(value) != null;
    }

    /** 結果屬於哪一種；數字與文字只分有沒有內容，否則每個數字都是一種。 */
    private static String kind(Object value) {
        if (value instanceof Number) {
            return ((Number) value).doubleValue() == 0 ? "zero" : "number";
        }
        if (value instanceof String) {
            return ((String) value).isEmpty() ? "empty" : "text";
        }
        return value == null || value instanceof Boolean || value instanceof Enum ? String.valueOf(value) : "value";
    }

    private static boolean same(Result first, Result second) {
        return first != null && second != null && Objects.equals(first.value, second.value);
    }

    /** 丟出例外時回傳 {@code null}。 */
    private Result run(Method method, List<Subject> subjects, List<Setting> state, Setting change) {
        try {
            Map<Subject, Object> objects = new LinkedHashMap<>();
            for (Subject subject : subjects) {
                if (subject.values == null) {
                    objects.put(subject, constructor(subject.type).newInstance());
                }
            }
            for (Setting setting : state) {
                apply(setting, objects);
            }
            if (change != null) {
                apply(change, objects);
            }
            List<Object> values = subjects.stream().map(objects::get).collect(Collectors.toList());
            Object receiver = Modifier.isStatic(method.getModifiers()) ? null : values.remove(0);
            return new Result(method.invoke(receiver, values.toArray()));
        } catch (InvocationTargetException | ExceptionInInitializerError | NoClassDefFoundError exception) {
            return null;
        } catch (ReflectiveOperationException exception) {
            throw new IllegalStateException(exception);
        }
    }

    private static void apply(Setting setting, Map<Subject, Object> objects) throws ReflectiveOperationException {
        Object value = setting.value.creator.create();
        if (setting.property == null) {
            objects.put(setting.subject, value);
        } else {
            setting.property.setter.invoke(objects.get(setting.subject), value);
        }
    }

    private String render(
            String name, Method method, List<Subject> subjects, Subject changed,
            List<List<Setting>> states, Set<String> excluded
    ) {
        StringBuilder code = new StringBuilder();
        code.append("    @org.junit.").append(junit4 ? "" : "jupiter.api.").append("Test\n")
                .append("    public void ").append(name).append("() throws Exception {\n")
                .append("        for (java.util.Map.Entry<String, ").append(consumer(changed.type)).append("> change\n")
                .append("                : ").append(helperName(changed.type)).append("(")
                .append(excluded.stream().map(CombinationChecker::quote).collect(Collectors.joining(", ")))
                .append(").entrySet()) {\n");
        int number = 0;
        for (List<Setting> state : states) {
            number++;
            String suffix = states.size() == 1 ? "" : "_" + number;
            List<String> passed = new ArrayList<>();
            for (Subject subject : subjects) {
                if (subject.values == null) {
                    String variable = subject.name + suffix;
                    String typeName = name(subject.type);
                    code.append("            ").append(typeName).append(' ').append(variable)
                            .append(" = new ").append(typeName).append("();\n");
                    for (Setting setting : state) {
                        if (setting.subject == subject) {
                            code.append("            ").append(variable).append('.')
                                    .append(call(setting.property, setting.value)).append(";\n");
                        }
                    }
                    passed.add(variable);
                } else {
                    state.stream().filter(setting -> setting.subject == subject)
                            .forEach(setting -> passed.add(setting.value.code));
                }
            }
            code.append("            change.getValue().accept(").append(changed.name).append(suffix).append(");\n");
            String receiver = Modifier.isStatic(method.getModifiers())
                    ? name(target) : passed.remove(0);
            Object expected = run(method, subjects, state, null).value;
            String actual = receiver + "." + method.getName() + "(" + String.join(", ", passed) + ")";
            // 數字轉成 Object，才不會選到 JUnit 4 比較小數的舊方法，或分不清要用哪一個。
            String written = expected instanceof Number ? "(Object) (" + literal(expected) + ")" : literal(expected);
            String checked = expected == null ? actual : written + ", " + actual;
            code.append("            org.junit.").append(junit4 ? "Assert" : "jupiter.api.Assertions")
                    .append(expected == null ? ".assertNull(" : ".assertEquals(")
                    .append(junit4 ? "change.getKey(), " + checked : checked + ", change.getKey()").append(");\n");
        }
        return code.append("        }\n    }\n").toString();
    }

    /** 列出一種物件所有的改法，呼叫時排除指定的 setter。 */
    private String helper(Class<?> type) {
        StringBuilder code = new StringBuilder();
        String map = "java.util.Map<String, " + consumer(type) + ">";
        code.append("    private static ").append(map).append(' ').append(helperName(type))
                .append("(String... setters) {\n        ").append(map)
                .append(" changes = new java.util.LinkedHashMap<>();\n");
        for (Property property : properties(type)) {
            for (Value value : property.values) {
                String call = call(property, value);
                code.append("        changes.put(").append(CombinationChecker.quote(call))
                        .append(", changed -> changed.").append(call).append(");\n");
            }
        }
        return code.append("        for (String setter : setters) {\n")
                .append("            changes.keySet().removeIf(change -> change.startsWith(setter + \"(\"));\n")
                .append("        }\n        return changes;\n    }\n").toString();
    }

    private String helperName(Class<?> type) {
        String name = "changesTo" + type.getSimpleName() + "Except";
        return helpers.computeIfAbsent(type, key -> helpers.containsValue(name) ? name + helpers.size() : name);
    }

    private String consumer(Class<?> type) {
        return "java.util.function.Consumer<" + name(type) + ">";
    }

    /** 測試檔一定寫得到受測類別的簡短名稱；其他型別寫完整名稱，不必改 import。 */
    private String name(Class<?> type) {
        return type == target ? type.getSimpleName() : type.getCanonicalName();
    }

    private static String call(Property property, Value value) {
        return property.setter.getName() + "(" + value.code + ")";
    }

    private List<Property> properties(Class<?> type) {
        Map<String, Property> found = new TreeMap<>();
        Set<String> seen = new HashSet<>();
        for (Class<?> owner = type; owner != null && owner != Object.class; owner = owner.getSuperclass()) {
            for (Method setter : owner.getDeclaredMethods()) {
                if (!setter.getName().matches("set[A-Z].*") || setter.getParameterCount() != 1 || setter.isSynthetic()
                        || setter.isVarArgs() || Modifier.isStatic(setter.getModifiers()) || !visible(setter.getModifiers(), owner)
                        || Arrays.stream(setter.getExceptionTypes()).anyMatch(
                                thrown -> !RuntimeException.class.isAssignableFrom(thrown))) {
                    continue;
                }
                Class<?> parameter = setter.getParameterTypes()[0];
                Field field = field(owner, setter.getName().substring(3));
                // 子類別覆寫過的 setter 只算一次。
                if (field == null || !seen.add(setter.getName() + parameter.getName())) {
                    continue;
                }
                List<Value> values = values(parameter);
                if (!values.isEmpty()) {
                    setter.setAccessible(true);
                    found.put(setter.getName() + " " + parameter.getName(), new Property(setter, field, values));
                }
            }
        }
        return new ArrayList<>(found.values());
    }

    private static Field field(Class<?> type, String name) {
        List<String> names = Arrays.asList(
                Character.toLowerCase(name.charAt(0)) + name.substring(1), "is" + name, name);
        for (Class<?> owner = type; owner != null; owner = owner.getSuperclass()) {
            for (Field field : owner.getDeclaredFields()) {
                if (names.contains(field.getName()) && !Modifier.isStatic(field.getModifiers())) {
                    return field;
                }
            }
        }
        return null;
    }

    /** setter 可以收的值：簡單的值、空集合，或剛建立的物件。 */
    private List<Value> values(Class<?> type) {
        List<Value> values = new ArrayList<>(simpleValues(type));
        if (values.isEmpty()) {
            if (type.isAssignableFrom(ArrayList.class) && Collection.class.isAssignableFrom(type)) {
                values.add(new Value("new java.util.ArrayList<>()", ArrayList::new));
            } else if (type == Set.class) {
                values.add(new Value("new java.util.HashSet<>()", HashSet::new));
            } else if (type == Map.class) {
                values.add(new Value("new java.util.HashMap<>()", java.util.HashMap::new));
            } else {
                Constructor<?> constructor = type.getName().startsWith("java") ? null : constructor(type);
                if (constructor == null) {
                    return values;
                }
                values.add(new Value("new " + type.getCanonicalName() + "()", constructor::newInstance));
            }
            values.add(new Value("(" + type.getCanonicalName() + ") null", () -> null));
        }
        return values;
    }

    private List<Value> simpleValues(Class<?> type) {
        List<Object> found = new ArrayList<>();
        Class<?> boxed = box(type);
        if (boxed == Boolean.class) {
            found.addAll(Arrays.asList(true, false));
        } else if (boxed == Character.class) {
            found.addAll(Arrays.asList('A', 'b'));
        } else if (type == String.class) {
            found.addAll(Arrays.asList("", "A", "abc"));
        } else if (type == BigDecimal.class) {
            found.addAll(Arrays.asList(new BigDecimal("0"), new BigDecimal("1"), new BigDecimal("-1")));
        } else if (Number.class.isAssignableFrom(boxed) && boxed.getName().startsWith("java.lang.")
                && boxed != Number.class) {
            for (int number : new int[] {0, 1, -1}) {
                found.add(number(boxed, number));
            }
        } else if (isDate(type)) {
            for (int year : YEARS) {
                found.add(date(type, year));
            }
        } else if (type.isEnum() && accessible(type)) {
            found.addAll(Arrays.asList(type.getEnumConstants()));
        } else {
            return Collections.emptyList();
        }
        List<Value> values = found.stream()
                .map(value -> new Value(literal(value), () -> value instanceof Date ? ((Date) value).clone() : value))
                .collect(Collectors.toList());
        if (!type.isPrimitive()) {
            values.add(new Value("(" + type.getCanonicalName() + ") null", () -> null));
        }
        return values;
    }

    private static Object number(Class<?> type, int value) {
        return type == Integer.class ? (Object) value
                : type == Long.class ? (Object) (long) value
                : type == Short.class ? (Object) (short) value
                : type == Byte.class ? (Object) (byte) value
                : type == Double.class ? (Object) (double) value : (Object) (float) value;
    }

    private static boolean isDate(Class<?> type) {
        return type == Date.class || type == LocalDate.class || type == LocalDateTime.class || type == Instant.class;
    }

    private static Object date(Class<?> type, int year) {
        String day = year + "-01-01";
        return type == LocalDate.class ? LocalDate.parse(day)
                : type == LocalDateTime.class ? LocalDateTime.parse(day + "T00:00")
                : type == Instant.class ? Instant.parse(day + "T00:00:00Z")
                : Date.from(Instant.parse(day + "T00:00:00Z"));
    }

    private static boolean isResult(Class<?> type) {
        return type != void.class && (type.isPrimitive() || type.isEnum() || type == String.class
                || type == BigDecimal.class || isDate(type) || box(type) != type
                || type == Boolean.class || type == Character.class
                || Number.class.isAssignableFrom(type) && type.getName().startsWith("java.lang."));
    }

    /** 寫出這個值的 Java 程式；沒有固定寫法時為 {@code null}。 */
    private static String literal(Object value) {
        if (value instanceof String) {
            return CombinationChecker.quote((String) value);
        }
        if (value instanceof Character) {
            return String.format("(char) %d", (int) (Character) value);
        }
        if (value instanceof Enum) {
            Class<?> type = ((Enum<?>) value).getDeclaringClass();
            return type.getCanonicalName() + "." + ((Enum<?>) value).name();
        }
        if (value instanceof BigDecimal) {
            return "new java.math.BigDecimal(\"" + value + "\")";
        }
        if (value instanceof Double || value instanceof Float) {
            double number = ((Number) value).doubleValue();
            return Double.isNaN(number) || Double.isInfinite(number) ? null
                    : value + (value instanceof Double ? "d" : "f");
        }
        if (value instanceof Long) {
            return value + "L";
        }
        if (value instanceof Short || value instanceof Byte) {
            return "(" + (value instanceof Short ? "short" : "byte") + ") " + "(" + value + ")";
        }
        if (value instanceof Integer || value instanceof Boolean) {
            return value.toString();
        }
        // 算出來的日期可能和執行時間有關，只接受原本就放進去的。
        for (int year : YEARS) {
            if (value != null && isDate(value.getClass()) && value.equals(date(value.getClass(), year))) {
                return value instanceof Date ? "new java.util.Date(" + ((Date) value).getTime() + "L)"
                        : value.getClass().getName() + ".parse(\"" + value + "\")";
            }
        }
        return null;
    }

    private static Class<?> box(Class<?> type) {
        return type.isPrimitive() && type != void.class
                ? java.lang.reflect.Array.get(java.lang.reflect.Array.newInstance(type, 1), 0).getClass() : type;
    }

    /** 只回傳同名欄位的方法，沒有規則可以測。 */
    private static boolean isGetter(Method method, Subject subject) {
        String name = method.getName().replaceFirst("^(get|is)", "");
        return !name.isEmpty() && field(subject.type, capitalize(name)) != null && subject.related.stream().allMatch(
                property -> property.setter.getName().equals("set" + capitalize(name)));
    }

    private static boolean isObjectMethod(Method method) {
        return Arrays.asList("equals", "hashCode", "toString", "compareTo").contains(method.getName());
    }

    private Constructor<?> constructor(Class<?> type) {
        if (type.isInterface() || type.isEnum() || type.isArray() || type.isPrimitive()
                || Modifier.isAbstract(type.getModifiers()) || !accessible(type)
                || type.isMemberClass() && !Modifier.isStatic(type.getModifiers())) {
            return null;
        }
        for (Constructor<?> constructor : type.getDeclaredConstructors()) {
            if (constructor.getParameterCount() == 0 && visible(constructor.getModifiers(), type)
                    && Arrays.stream(constructor.getExceptionTypes()).allMatch(RuntimeException.class::isAssignableFrom)) {
                constructor.setAccessible(true);
                return constructor;
            }
        }
        return null;
    }

    /** 測試和受測類別在同一個套件，寫得出這個型別的名稱。 */
    private boolean accessible(Class<?> type) {
        return type.getCanonicalName() != null && visible(type.getModifiers(), type)
                && (type.getEnclosingClass() == null || accessible(type.getEnclosingClass()));
    }

    private boolean visible(int modifiers, Class<?> owner) {
        return Modifier.isPublic(modifiers)
                || !Modifier.isPrivate(modifiers) && packageOf(owner).equals(packageOf(target));
    }

    private static String packageOf(Class<?> type) {
        int end = type.getName().lastIndexOf('.');
        return end < 0 ? "" : type.getName().substring(0, end);
    }

    private static String capitalize(String name) {
        return Character.toUpperCase(name.charAt(0)) + name.substring(1);
    }
}
