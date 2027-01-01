import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.lang.reflect.Field;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.Arrays;

/**
 * 印出編譯器替 enum 的 switch 產生的對照表：第一行是原本的類別，之後每行是一個改壞的版本。
 * 只能使用 Java 8 的語法與 API。
 */
public final class SwitchMapReader {
    public static void main(String[] arguments) throws Exception {
        System.out.println(tables(Class.forName(arguments[0])));
        for (String file : Arrays.asList(arguments).subList(1, arguments.length)) {
            String line;
            try {
                line = tables(Class.forName(arguments[0], true, new Changed(arguments[0], file)));
            } catch (LinkageError | RuntimeException error) {
                line = "failed";
            }
            System.out.println(line);
        }
    }

    private static String tables(Class<?> type) throws IllegalAccessException {
        StringBuilder text = new StringBuilder();
        for (Field field : type.getDeclaredFields()) {
            if (field.getType() == int[].class) {
                field.setAccessible(true);
                text.append(field.getName()).append('=')
                        .append(Arrays.toString((int[]) field.get(null)).replaceAll("[\\[\\] ]", "")).append(' ');
            }
        }
        return text.toString().trim();
    }

    /** 指定的類別改用檔案內容；同套件的類別要一起重新載入，才能互相存取非 public 的 enum。 */
    private static final class Changed extends ClassLoader {
        private final String name;
        private final String file;
        private final String prefix;

        Changed(String name, String file) {
            super(SwitchMapReader.class.getClassLoader());
            this.name = name;
            this.file = file;
            this.prefix = name.substring(0, name.lastIndexOf('.') + 1);
        }

        @Override
        protected Class<?> loadClass(String requested, boolean resolve) throws ClassNotFoundException {
            if (requested.lastIndexOf('.') + 1 != prefix.length() || !requested.startsWith(prefix)) {
                return super.loadClass(requested, resolve);
            }
            Class<?> loaded = findLoadedClass(requested);
            if (loaded != null) {
                return loaded;
            }
            try {
                byte[] content = requested.equals(name) ? Files.readAllBytes(Paths.get(file)) : original(requested);
                return defineClass(requested, content, 0, content.length);
            } catch (IOException error) {
                throw new ClassNotFoundException(requested, error);
            }
        }

        private byte[] original(String requested) throws IOException, ClassNotFoundException {
            try (InputStream input = getResourceAsStream(requested.replace('.', '/') + ".class")) {
                if (input == null) {
                    throw new ClassNotFoundException(requested);
                }
                ByteArrayOutputStream content = new ByteArrayOutputStream();
                byte[] buffer = new byte[8192];
                for (int count = input.read(buffer); count >= 0; count = input.read(buffer)) {
                    content.write(buffer, 0, count);
                }
                return content.toByteArray();
            }
        }
    }
}
