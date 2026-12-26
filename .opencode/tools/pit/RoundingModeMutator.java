import org.pitest.reloc.asm.MethodVisitor;
import org.pitest.reloc.asm.Opcodes;
import org.pitest.mutationtest.engine.gregor.MethodInfo;
import org.pitest.mutationtest.engine.gregor.MethodMutatorFactory;
import org.pitest.mutationtest.engine.gregor.MutationContext;

/** 補上 PIT 沒有的規則：改變 {@code RoundingMode}。只能使用 Java 8 的語法與 API。 */
public final class RoundingModeMutator implements MethodMutatorFactory {
    @Override
    public MethodVisitor create(MutationContext context, MethodInfo method, MethodVisitor next) {
        return new MethodVisitor(Opcodes.ASM9, next) {
            @Override
            public void visitFieldInsn(int opcode, String owner, String name, String descriptor) {
                String other = name;
                // UNNECESSARY 代表本來就不需要取位，改成其他方式通常不影響結果。
                if (opcode == Opcodes.GETSTATIC && owner.equals("java/math/RoundingMode") && !name.equals("UNNECESSARY")) {
                    String replacement = name.equals("DOWN") || name.equals("FLOOR") ? "HALF_UP" : "DOWN";
                    if (context.shouldMutate(context.registerMutation(
                            RoundingModeMutator.this, "changed RoundingMode." + name + " to " + replacement))) {
                        other = replacement;
                    }
                }
                super.visitFieldInsn(opcode, owner, other, descriptor);
            }
        };
    }

    @Override
    public String getGloballyUniqueId() {
        return getClass().getName();
    }

    @Override
    public String getName() {
        return "ROUNDING_MODE";
    }
}
