import java.io.DataInputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Deque;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import java.util.stream.Stream;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;

/**
 * 從類別檔找出一個方法連同它呼叫的專案程式會讀哪些欄位。
 * 整個受測類別都讀不到的狀態和它的規則無關，所以不必要求測試。
 *
 * <p>分不清楚會呼叫哪一個實作時全部算進去，寧可多列。看不到的有兩種：反射，以及第三方套件自己讀物件的欄位。
 * 只能使用 Java 8 的語法與 API。
 */
final class StateReads {

    private static final Pattern TYPE = Pattern.compile("L([\\w$/]+)");
    /** 這些第三方方法與集合會呼叫元素的 {@code compareTo} 或比較器。 */
    private static final Pattern SORTS = Pattern.compile("sort.*|min|max|natural.*|reverse.*|comparing.*|thenComparing.*|compareTo");
    private static final Pattern SORTED_TYPES = Pattern.compile("java/util/(.*/)?(Tree|Priority|ConcurrentSkip).*");
    /** 只收、只回傳基本型別與字串的靜態方法，例如讀設定；拿不到受測的物件，讀到的都是別的物件。 */
    private static final Pattern PLAIN = Pattern.compile(
            "[^(]+\\((\\[*([BCDFIJSZ]|Ljava/lang/(String|Boolean|Character|Number|Byte|Short|Integer|Long|Float|Double);))*\\)"
            + "\\[*([BCDFIJSZV]|Ljava/lang/(String|Boolean|Character|Number|Byte|Short|Integer|Long|Float|Double);)");
    private static final String COMPARE_TO = "compareTo(Ljava/lang/Object;)I";
    private static final String COMPARE = "compare(Ljava/lang/Object;Ljava/lang/Object;)I";
    private static final Set<String> OBJECT_METHODS = new HashSet<>(Arrays.asList(
            "equals(Ljava/lang/Object;)Z", "hashCode()I", "toString()Ljava/lang/String;"));

    private static final class Type {
        private final List<String> parents = new ArrayList<>();
        private final Map<String, String> fields = new HashMap<>();
        private final Map<String, Code> methods = new HashMap<>();
    }

    private static final class Code {
        private String signature = "";
        private boolean isStatic;
        /** 每項依序為：種類（read、call、direct）、類別、名稱加描述、是否直接對 {@code this}。 */
        private final List<String[]> references = new ArrayList<>();
    }

    private static final class Reads {
        /** 欄位或方法，對應到程式讀它時的物件類別。 */
        private final Map<String, Set<String>> fields = new HashMap<>();
        private final Map<String, Set<String>> methods = new HashMap<>();
    }

    /** lambda 本體與方法參照。 */
    private static final class Handle {
        private final int kind;
        private final int member;

        Handle(int kind, int member) {
            this.kind = kind;
            this.member = member;
        }
    }

    /** 先建立、之後才執行的程式：存在欄位的 lambda，或實作 {@code Predicate} 這類介面的類別。 */
    private static final class Stored {
        private final String contract;
        private final String owner;
        private final String method;
        private final String subjects;

        /** @param contract 實作的介面；{@code subjects} 是參數與回傳值的型別 */
        Stored(String contract, String owner, String method, String subjects) {
            this.contract = contract;
            this.owner = owner;
            this.method = method;
            this.subjects = subjects;
        }
    }

    private final List<Stored> stored = new ArrayList<>();
    private final String prefix;
    private final Map<String, Type> types = new HashMap<>();
    private final Map<String, List<String>> declaring = new HashMap<>();
    private final Map<String, Set<String>> ancestors = new HashMap<>();
    private final Map<String, Reads> cache = new HashMap<>();

    /** @param project 專案自己的套件開頭，例如 {@code com.example.} */
    StateReads(String classpath, String project) throws IOException {
        prefix = project.replace('.', '/');
        for (String entry : classpath.split(File.pathSeparator)) {
            File file = new File(entry);
            if (file.isDirectory() && new File(file, prefix).isDirectory()) {
                try (Stream<Path> paths = Files.walk(new File(file, prefix).toPath())) {
                    for (Path path : paths.filter(path -> path.toString().endsWith(".class"))
                            .collect(Collectors.toList())) {
                        try (InputStream input = Files.newInputStream(path)) {
                            parse(input);
                        }
                    }
                }
            } else if (file.isFile() && entry.endsWith(".jar")) {
                try (ZipFile jar = new ZipFile(file)) {
                    for (ZipEntry item : Collections.list(jar.entries())) {
                        if (item.getName().startsWith(prefix) && item.getName().endsWith(".class")) {
                            try (InputStream input = jar.getInputStream(item)) {
                                parse(input);
                            }
                        }
                    }
                }
            }
        }
        // String::isEmpty 這種方法參照指向專案以外的程式，沒有類別檔可以追。
        stored.removeIf(item -> !types.containsKey(item.owner));
        types.forEach((name, type) -> type.methods.keySet().forEach(
                method -> declaring.computeIfAbsent(method, key -> new ArrayList<>()).add(name)));
        types.forEach((name, type) -> ancestors(name).stream()
                .filter(parent -> parent.startsWith("java/util/function/"))
                .forEach(parent -> type.methods.keySet().stream().filter(method -> !method.startsWith("<"))
                        .forEach(method -> stored.add(new Stored(
                                parent, name, method, method + String.join("", type.methods.keySet()))))));
    }

    /**
     * 指定的方法會不會讀這個狀態。
     *
     * @param target 受測方法所在的類別；{@code method} 是方法名稱，{@code null} 代表整個類別
     * @param object 物件的類別；{@code owner} 是宣告這個狀態的類別，可能是它的上層
     * @param member 欄位名稱，或 {@code isOpen()} 這種方法
     */
    boolean canRead(String target, String method, String object, String owner, String member) {
        String start = target.replace('.', '/');
        String type = object.replace('.', '/');
        String declared = owner.replace('.', '/');
        if (!types.containsKey(start) || !types.containsKey(type) || !types.containsKey(declared)) {
            return true;
        }
        Reads reads = reads(start, start, method);
        if (!member.endsWith("()")) {
            return reached(reads.fields, type, declared + "." + member);
        }
        if (reached(reads.methods, type, declared + "." + member + "Z")) {
            return true;
        }
        // 沒有呼叫 isOpen()，但直接讀了它用到的欄位，也算會讀這個狀態。
        return reads(type, declared, member.substring(0, member.length() - 2)).fields.entrySet().stream()
                .filter(field -> field.getValue().stream().anyMatch(receiver -> subtype(type, receiver)))
                .anyMatch(field -> reached(reads.fields, type, field.getKey()));
    }

    /** 同一個上層欄位會被很多類別共用，例如 {@code deleted}；只有讀的是這種物件才算。 */
    private boolean reached(Map<String, Set<String>> reads, String object, String member) {
        return reads.getOrDefault(member, Collections.emptySet()).stream()
                .anyMatch(receiver -> subtype(object, receiver));
    }

    private Reads reads(String receiver, String owner, String method) {
        String key = receiver + "#" + owner + "#" + method;
        Reads found = cache.get(key);
        if (found == null) {
            found = trace(receiver, owner, method);
            cache.put(key, found);
        }
        return found;
    }

    private Reads trace(String receiver, String start, String method) {
        Reads reads = new Reads();
        // 每項依序為：執行時的物件類別、宣告方法的類別、方法。
        Deque<String[]> pending = new ArrayDeque<>();
        for (String signature : types.get(start).methods.keySet()) {
            String name = signature.substring(0, signature.indexOf('('));
            // toString 這類方法常把整個物件印出來，不代表類別的規則在意那些狀態。
            if (method == null ? !OBJECT_METHODS.contains(signature) : name.equals(method)) {
                pending.add(new String[] {receiver, start, signature});
            }
        }
        Set<String> known = new HashSet<>();
        Set<String> mentioned = new HashSet<>();
        Set<String> callbacks = new HashSet<>();
        boolean added = true;
        while (added) {
            while (!pending.isEmpty()) {
                String[] next = pending.remove();
                if (!add(reads.methods, next[1] + "." + next[2], next[0])) {
                    continue;
                }
                Code code = types.get(next[1]).methods.get(next[2]);
                // 建立例外只是組錯誤訊息，不影響規則；有些專案會因此讀到設定與資料庫，牽連整個專案。
                if (isException(next[1]) && next[2].startsWith("<")
                        || code.isStatic && !next[1].equals(start) && PLAIN.matcher(next[2]).matches()) {
                    continue;
                }
                mention(known, next[2] + code.signature);
                mentionAll(mentioned, next[2] + code.signature);
                for (String[] reference : code.references) {
                    String owner = reference[1];
                    String member = reference[2];
                    mentioned.add(owner);
                    // 直接對 this 做的事，對象就是目前的物件；其他的只知道程式上宣告的類別。
                    String object = reference[3].equals("this") && related(owner, next[0]) ? next[0] : owner;
                    if (reference[0].equals("read")) {
                        String found = declaringField(owner, member);
                        if (found != null) {
                            add(reads.fields, found + "." + member, object);
                            mention(known, types.get(found).fields.get(member));
                            mentionAll(mentioned, types.get(found).fields.get(member));
                        }
                    } else if (types.containsKey(owner)) {
                        known.add(owner);
                        called(object, member, reference[0].equals("call"), pending);
                    } else if (SORTED_TYPES.matcher(owner).matches() && member.startsWith("<")) {
                        callbacks.add(sorting(member));
                    } else if (!OBJECT_METHODS.contains(member) && !member.startsWith("<")) {
                        String name = member.substring(0, member.indexOf('('));
                        if (SORTS.matcher(name).matches()) {
                            callbacks.add(sorting(member));
                        }
                        if (owner.startsWith("java/util/function/") || !owner.startsWith("java/")) {
                            // 經由第三方介面呼叫，例如 Predicate.test；看不出是哪一個實作，全部算進去。
                            for (String candidate : declaring.getOrDefault(member, Collections.emptyList())) {
                                pending.add(new String[] {candidate, candidate, member});
                            }
                        } else if (declaring.containsKey(member)) {
                            callbacks.add(owner + " " + member);
                        }
                    }
                }
            }
            added = false;
            for (Stored item : stored) {
                if (mentioned.contains(item.contract) && !reads.methods.containsKey(item.owner + "." + item.method)
                        && types.get(item.owner).methods.containsKey(item.method)) {
                    Set<String> subjects = new HashSet<>();
                    mention(subjects, item.subjects);
                    if (touches(known, subjects)) {
                        pending.add(new String[] {item.owner, item.owner, item.method});
                        added = true;
                    }
                }
            }
            for (String entry : callbacks) {
                String library = entry.substring(0, entry.indexOf(' '));
                String callback = entry.substring(entry.indexOf(' ') + 1);
                for (String candidate : declaring.getOrDefault(callback, Collections.emptyList())) {
                    // Java 內建的型別太通用，只算這段程式碰得到的類別，否則會把全專案的集合與排序都算進來。
                    if (!reads.methods.containsKey(candidate + "." + callback)
                            && touches(known, candidate, callback, library)) {
                        pending.add(new String[] {candidate, candidate, callback});
                        added = true;
                    }
                }
            }
        }
        return reads;
    }

    private static String sorting(String method) {
        return method.contains("Ljava/util/Comparator;")
                ? "java/util/Comparator " + COMPARE : "java/lang/Comparable " + COMPARE_TO;
    }

    /**
     * 這段程式碰得到的類別，會不會用到某個類別實作的內建方法，例如 {@code compareTo}。
     *
     * @param library 宣告這個方法的內建型別；比較器則看它比較的類別
     */
    private boolean touches(Set<String> known, String owner, String method, String library) {
        if (!method.equals(COMPARE)) {
            return known.stream().anyMatch(type ->
                    subtype(type, owner) || subtype(owner, type) && subtype(type, library));
        }
        Set<String> subjects = new HashSet<>();
        types.get(owner).methods.keySet().stream()
                .filter(name -> name.startsWith("compare(")).forEach(name -> mention(subjects, name));
        return touches(known, subjects);
    }

    private boolean touches(Set<String> known, Set<String> subjects) {
        return subjects.isEmpty()
                || known.stream().anyMatch(type -> subjects.stream().anyMatch(subject -> subtype(type, subject)));
    }

    private static void mentionAll(Set<String> found, String text) {
        Matcher matcher = TYPE.matcher(text);
        while (matcher.find()) {
            found.add(matcher.group(1));
        }
    }

    private static boolean add(Map<String, Set<String>> reads, String member, String receiver) {
        return reads.computeIfAbsent(member, key -> new HashSet<>()).add(receiver);
    }

    /** 找出呼叫實際會執行的方法：自己或上層宣告的，加上全部子類別覆寫的。 */
    private void called(
            String object, String method, boolean overridable, Deque<String[]> pending) {
        for (String candidate : declaring.getOrDefault(method, Collections.emptyList())) {
            if (subtype(object, candidate)) {
                pending.add(new String[] {object, candidate, method});
            } else if (overridable && subtype(candidate, object)) {
                pending.add(new String[] {candidate, candidate, method});
            } else if (overridable) {
                // 方法可能由不相干的上層類別實作，例如 A extends Base implements Api，而 Base 沒有實作 Api。
                for (String type : types.keySet()) {
                    if (subtype(type, candidate) && subtype(type, object)) {
                        pending.add(new String[] {type, candidate, method});
                    }
                }
            }
        }
    }

    private void mention(Set<String> known, String text) {
        Matcher matcher = TYPE.matcher(text);
        while (matcher.find()) {
            if (types.containsKey(matcher.group(1))) {
                known.add(matcher.group(1));
            }
        }
    }

    private String declaringField(String owner, String field) {
        Type type = types.get(owner);
        if (type == null) {
            return null;
        }
        if (type.fields.containsKey(field)) {
            return owner;
        }
        for (String parent : type.parents) {
            String found = declaringField(parent, field);
            if (found != null) {
                return found;
            }
        }
        return null;
    }

    private boolean related(String first, String second) {
        return subtype(first, second) || subtype(second, first);
    }

    private Set<String> ancestors(String type) {
        Set<String> found = ancestors.get(type);
        if (found == null) {
            found = new HashSet<>();
            found.add(type);
            if (types.containsKey(type)) {
                for (String parent : types.get(type).parents) {
                    found.addAll(ancestors(parent));
                }
            }
            ancestors.put(type, found);
        }
        return found;
    }

    private boolean isException(String type) {
        return ancestors(type).stream().anyMatch(name -> name.matches("java/.*(Exception|Error|Throwable)"));
    }

    private boolean subtype(String type, String ancestor) {
        return ancestors(type).contains(ancestor);
    }

    /** 類別檔格式見 Java 虛擬機器規格第 4 章。 */
    private void parse(InputStream stream) throws IOException {
        DataInputStream input = new DataInputStream(new java.io.BufferedInputStream(stream));
        input.readInt();
        input.readInt();
        Object[] pool = new Object[input.readUnsignedShort()];
        for (int index = 1; index < pool.length; index++) {
            int tag = input.readUnsignedByte();
            switch (tag) {
                case 1:
                    pool[index] = input.readUTF();
                    break;
                case 3:
                case 4:
                    input.readInt();
                    break;
                case 5:
                case 6:
                    input.readLong();
                    index++;
                    break;
                case 15:
                    pool[index] = new Handle(input.readUnsignedByte(), input.readUnsignedShort());
                    break;
                case 9:
                case 10:
                case 11:
                case 12:
                case 17:
                case 18:
                    pool[index] = new int[] {input.readUnsignedShort(), input.readUnsignedShort()};
                    break;
                case 7:
                case 8:
                case 16:
                case 19:
                case 20:
                    pool[index] = input.readUnsignedShort();
                    break;
                default:
                    throw new IOException("不認得的類別檔內容：" + tag);
            }
        }
        input.readUnsignedShort();
        String name = name(pool, input.readUnsignedShort());
        Type type = new Type();
        int parent = input.readUnsignedShort();
        if (parent != 0) {
            type.parents.add(name(pool, parent));
        }
        for (int count = input.readUnsignedShort(); count > 0; count--) {
            type.parents.add(name(pool, input.readUnsignedShort()));
        }
        for (int count = input.readUnsignedShort(); count > 0; count--) {
            input.readUnsignedShort();
            String field = (String) pool[input.readUnsignedShort()];
            type.fields.put(field, pool[input.readUnsignedShort()] + attributes(input, pool, null, null));
        }
        List<Object[]> dynamic = new ArrayList<>();
        for (int count = input.readUnsignedShort(); count > 0; count--) {
            int access = input.readUnsignedShort();
            String method = (String) pool[input.readUnsignedShort()] + pool[input.readUnsignedShort()];
            Code code = new Code();
            code.isStatic = (access & 8) != 0;
            code.signature = attributes(input, pool, code, dynamic);
            if ((access & 0x400) == 0) {
                type.methods.put(method, code);
            }
        }
        int[][] bootstraps = new int[0][];
        for (int count = input.readUnsignedShort(); count > 0; count--) {
            String attribute = (String) pool[input.readUnsignedShort()];
            int length = input.readInt();
            if (!attribute.equals("BootstrapMethods")) {
                input.readFully(new byte[length]);
                continue;
            }
            bootstraps = new int[input.readUnsignedShort()][];
            for (int index = 0; index < bootstraps.length; index++) {
                int handle = input.readUnsignedShort();
                int[] values = new int[input.readUnsignedShort() + 1];
                values[0] = handle;
                for (int position = 1; position < values.length; position++) {
                    values[position] = input.readUnsignedShort();
                }
                bootstraps[index] = values;
            }
        }
        for (Object[] item : dynamic) {
            int[] bootstrap = bootstraps[(Integer) item[1]];
            String factory = member(pool, ((Handle) pool[bootstrap[0]]).member)[0];
            if (factory.equals("java/lang/runtime/ObjectMethods")) {
                // record 自動產生的 equals、hashCode 與 toString。
                continue;
            }
            for (int position = 1; position < bootstrap.length; position++) {
                if (pool[bootstrap[position]] instanceof Handle) {
                    Handle handle = (Handle) pool[bootstrap[position]];
                    String[] member = member(pool, handle.member);
                    boolean field = handle.kind <= 4;
                    ((Code) item[0]).references.add(new String[] {
                        field ? "read" : handle.kind == 5 || handle.kind == 9 ? "call" : "direct",
                        member[0], field ? member[1] : member[1] + member[2], ""});
                    String created = (String) item[2];
                    if (!field && created.contains(")L")) {
                        // 描述的回傳型別就是 lambda 實作的介面。
                        stored.add(new Stored(created.substring(created.indexOf(")L") + 2, created.length() - 1),
                                member[0], member[1] + member[2], member[2]));
                    }
                }
            }
        }
        types.put(name, type);
    }

    private static String name(Object[] pool, int index) {
        return (String) pool[(Integer) pool[index]];
    }

    private static String[] member(Object[] pool, int index) {
        int[] reference = (int[]) pool[index];
        int[] description = (int[]) pool[reference[1]];
        return new String[] {name(pool, reference[0]), (String) pool[description[0]], (String) pool[description[1]]};
    }

    /** 讀完一個欄位或方法的附加資料，回傳泛型宣告。 */
    private static String attributes(
            DataInputStream input, Object[] pool, Code code, List<Object[]> dynamic) throws IOException {
        String signature = "";
        for (int count = input.readUnsignedShort(); count > 0; count--) {
            String attribute = (String) pool[input.readUnsignedShort()];
            int length = input.readInt();
            if (attribute.equals("Signature")) {
                signature = (String) pool[input.readUnsignedShort()];
            } else if (attribute.equals("Code") && code != null) {
                input.readInt();
                byte[] instructions = new byte[input.readInt()];
                input.readFully(instructions);
                input.readFully(new byte[length - 8 - instructions.length]);
                instructions(instructions, pool, code, dynamic);
            } else {
                input.readFully(new byte[length]);
            }
        }
        return signature;
    }

    private static void instructions(
            byte[] code, Object[] pool, Code result, List<Object[]> dynamic) {
        boolean isStatic = result.isStatic;
        int position = 0;
        int previous = 0;
        while (position < code.length) {
            int operation = code[position] & 0xff;
            int index = position + 2 < code.length ? (code[position + 1] & 0xff) << 8 | code[position + 2] & 0xff : 0;
            if (operation == 178 || operation == 180) {
                String[] member = member(pool, index);
                result.references.add(new String[] {"read", member[0], member[1],
                    operation == 180 && previous == 42 && !isStatic ? "this" : ""});
            } else if (operation >= 182 && operation <= 185) {
                String[] member = member(pool, index);
                result.references.add(new String[] {
                    operation == 182 || operation == 185 ? "call" : "direct", member[0], member[1] + member[2],
                    previous == 42 && !isStatic && member[2].startsWith("()") ? "this" : ""});
            } else if (operation == 186) {
                int[] call = (int[]) pool[index];
                dynamic.add(new Object[] {result, call[0], pool[((int[]) pool[call[1]])[1]]});
            }
            previous = operation;
            position += length(code, position, operation);
        }
    }

    private static int length(byte[] code, int position, int operation) {
        if (operation == 170 || operation == 171) {
            int aligned = (position + 4) / 4 * 4;
            return operation == 170
                    ? aligned - position + 12 + 4 * (integer(code, aligned + 8) - integer(code, aligned + 4) + 1)
                    : aligned - position + 8 + 8 * integer(code, aligned + 4);
        }
        if (operation == 196) {
            return (code[position + 1] & 0xff) == 132 ? 6 : 4;
        }
        if (operation == 185 || operation == 186 || operation == 200 || operation == 201) {
            return 5;
        }
        if (operation == 197) {
            return 4;
        }
        if (operation == 17 || operation == 19 || operation == 20 || operation == 132
                || operation >= 153 && operation <= 168 || operation >= 178 && operation <= 184
                || operation == 187 || operation == 189 || operation == 192 || operation == 193
                || operation == 198 || operation == 199) {
            return 3;
        }
        if (operation == 16 || operation == 18 || operation >= 21 && operation <= 25
                || operation >= 54 && operation <= 58 || operation == 169 || operation == 188) {
            return 2;
        }
        return 1;
    }

    private static int integer(byte[] code, int position) {
        return (code[position] & 0xff) << 24 | (code[position + 1] & 0xff) << 16
                | (code[position + 2] & 0xff) << 8 | code[position + 3] & 0xff;
    }
}
