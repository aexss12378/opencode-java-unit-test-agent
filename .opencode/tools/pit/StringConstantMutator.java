import org.pitest.mutationtest.engine.gregor.MethodInfo;
import org.pitest.mutationtest.engine.gregor.MethodMutatorFactory;
import org.pitest.mutationtest.engine.gregor.MutationContext;
import org.pitest.reloc.asm.Handle;
import org.pitest.reloc.asm.MethodVisitor;
import org.pitest.reloc.asm.Opcodes;

/**
 * 補上 PIT 沒有的規則：改掉寫死的文字，例如錯誤訊息。只在找多餘的測試時使用：
 * 兩個測試可能只差在有沒有驗證訊息。只能使用 Java 8 的語法與 API。
 */
public final class StringConstantMutator implements MethodMutatorFactory {
    @Override
    public MethodVisitor create(MutationContext context, MethodInfo method, MethodVisitor next) {
        return new MethodVisitor(Opcodes.ASM9, next) {
            @Override
            public void visitLdcInsn(Object value) {
                super.visitLdcInsn(value instanceof String && shouldMutate() ? value + "#" : value);
            }

            /** Java 9 以上把字串串接編成 makeConcatWithConstants，寫死的文字在第一個參數。 */
            @Override
            public void visitInvokeDynamicInsn(String name, String descriptor, Handle bootstrap, Object... arguments) {
                Object[] changed = arguments;
                if (name.equals("makeConcatWithConstants") && shouldMutate()) {
                    changed = arguments.clone();
                    changed[0] = arguments[0] + "#";
                }
                super.visitInvokeDynamicInsn(name, descriptor, bootstrap, changed);
            }

            private boolean shouldMutate() {
                return context.shouldMutate(
                        context.registerMutation(StringConstantMutator.this, "changed text by appending #"));
            }
        };
    }

    @Override
    public String getGloballyUniqueId() {
        return getClass().getName();
    }

    @Override
    public String getName() {
        return "STRING_CONSTANT";
    }
}
