import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import org.pitest.mutationtest.engine.gregor.MethodInfo;
import org.pitest.mutationtest.engine.gregor.MethodMutatorFactory;
import org.pitest.mutationtest.engine.gregor.MutationContext;
import org.pitest.mutationtest.engine.gregor.config.MutatorGroup;
import org.pitest.reloc.asm.MethodVisitor;
import org.pitest.reloc.asm.Opcodes;
import org.pitest.reloc.asm.Type;

/**
 * 補上 PIT 沒有的規則：呼叫其他類別時傳錯參數。測試替身用 any() 接受任何值時，只有這條規則抓得到。
 * 只能使用 Java 8 的語法與 API。
 */
public final class ArgumentMutator implements MethodMutatorFactory {
    /** PIT 把同一個指令、同一條規則視為同一個改法，因此每個參數位置各用一條規則。JVM 最多允許 255 個參數。 */
    public static final class Group implements MutatorGroup {
        @Override
        public void register(Map<String, List<MethodMutatorFactory>> mutators) {
            List<MethodMutatorFactory> positions = new ArrayList<>();
            for (int index = 0; index < 255; index++) {
                positions.add(new ArgumentMutator(index));
            }
            mutators.put("ARGUMENT", positions);
        }
    }

    /** 暫存其他參數用的區域變數位置，必須超過受測方法用到的數量；最大堆疊與框架由 PIT 重新計算。 */
    private static final int FIRST_TEMPORARY = 1_000;

    private final int index;

    private ArgumentMutator(int index) {
        this.index = index;
    }

    @Override
    public MethodVisitor create(MutationContext context, MethodInfo method, MethodVisitor next) {
        String target = method.getOwningClass().getName().replace('.', '/');
        return new MethodVisitor(Opcodes.ASM9, next) {
            @Override
            public void visitMethodInsn(int opcode, String owner, String name, String descriptor, boolean itf) {
                if (isBusinessCall(target, owner)) {
                    Type[] types = Type.getArgumentTypes(descriptor);
                    if (index < types.length && context.shouldMutate(context.registerMutation(ArgumentMutator.this,
                            "changed argument " + (index + 1) + " of call to " + owner + "::" + name
                                    + " " + effect(types[index])))) {
                        changeArgument(mv, types, index);
                    }
                }
                super.visitMethodInsn(opcode, owner, name, descriptor, itf);
            }
        };
    }

    /** 類別自己的方法會在內部各自檢查；匿名類別的參數由編譯器產生；JDK 方法與例外訊息的參數不是業務行為。 */
    private static boolean isBusinessCall(String target, String owner) {
        return !owner.equals(target)
                && !owner.startsWith("java/")
                && !owner.startsWith("[")
                && !owner.matches(".*\\$\\d+")
                && !owner.endsWith("Exception")
                && !owner.endsWith("Error");
    }

    /** 參數都在堆疊上，因此先把後面的參數移到區域變數，改完再放回去。 */
    private static void changeArgument(MethodVisitor visitor, Type[] types, int index) {
        int local = FIRST_TEMPORARY;
        for (int later = types.length - 1; later > index; later--) {
            visitor.visitVarInsn(types[later].getOpcode(Opcodes.ISTORE), local);
            local += types[later].getSize();
        }
        change(visitor, types[index]);
        for (int later = index + 1; later < types.length; later++) {
            local -= types[later].getSize();
            visitor.visitVarInsn(types[later].getOpcode(Opcodes.ILOAD), local);
        }
    }

    /** 寫出參數被改成什麼，才知道要補哪種輸入；內容必須和 {@link #change} 一致。 */
    private static String effect(Type type) {
        switch (type.getSort()) {
            case Type.BOOLEAN:
                return "by negating it";
            case Type.ARRAY:
            case Type.OBJECT:
                return type.getInternalName().equals("java/lang/String")
                        ? "by appending # (null becomes null#)" : "to null";
            default:
                return "by adding 1";
        }
    }

    private static void change(MethodVisitor visitor, Type type) {
        switch (type.getSort()) {
            case Type.BOOLEAN:
                visitor.visitInsn(Opcodes.ICONST_1);
                visitor.visitInsn(Opcodes.IXOR);
                break;
            case Type.LONG:
                visitor.visitInsn(Opcodes.LCONST_1);
                visitor.visitInsn(Opcodes.LADD);
                break;
            case Type.FLOAT:
                visitor.visitInsn(Opcodes.FCONST_1);
                visitor.visitInsn(Opcodes.FADD);
                break;
            case Type.DOUBLE:
                visitor.visitInsn(Opcodes.DCONST_1);
                visitor.visitInsn(Opcodes.DADD);
                break;
            case Type.ARRAY:
            case Type.OBJECT:
                changeObject(visitor, type.getInternalName());
                break;
            default:
                visitor.visitInsn(Opcodes.ICONST_1);
                visitor.visitInsn(Opcodes.IADD);
        }
    }

    private static void changeObject(MethodVisitor visitor, String name) {
        if (name.equals("java/lang/String")) {
            // 測試替身常以 anyString() 接受任何非 null 字串，因此不能只改成 null。
            visitor.visitMethodInsn(Opcodes.INVOKESTATIC, name, "valueOf",
                    "(Ljava/lang/Object;)Ljava/lang/String;", false);
            visitor.visitLdcInsn("#");
            visitor.visitMethodInsn(Opcodes.INVOKEVIRTUAL, name, "concat",
                    "(Ljava/lang/String;)Ljava/lang/String;", false);
        } else {
            visitor.visitInsn(Opcodes.POP);
            visitor.visitInsn(Opcodes.ACONST_NULL);
        }
    }

    @Override
    public String getGloballyUniqueId() {
        return "ArgumentMutator_" + index;
    }

    @Override
    public String getName() {
        return "ARGUMENT";
    }
}
