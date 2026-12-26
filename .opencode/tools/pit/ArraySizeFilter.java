import java.util.ArrayList;
import java.util.Collection;
import java.util.List;
import org.pitest.bytecode.analysis.ClassTree;
import org.pitest.bytecode.analysis.MethodTree;
import org.pitest.mutationtest.build.InterceptorParameters;
import org.pitest.mutationtest.build.InterceptorType;
import org.pitest.mutationtest.build.MutationInterceptor;
import org.pitest.mutationtest.build.MutationInterceptorFactory;
import org.pitest.mutationtest.engine.Mutater;
import org.pitest.mutationtest.engine.MutationDetails;
import org.pitest.plugin.Feature;

/**
 * 不改編譯器算出的陣列大小：可變參數與 {@code {a, b}} 的大小由元素數量決定，原始碼沒有這個數字。
 * 只能使用 Java 8 的語法與 API；不同版本的 PIT 使用不同套件的 ASM，因此不能寫出 ASM 的型別。
 */
public final class ArraySizeFilter implements MutationInterceptorFactory {
    private static final int DUP = 89;
    private static final int NEWARRAY = 188;
    private static final int ANEWARRAY = 189;

    @Override
    public MutationInterceptor createInterceptor(InterceptorParameters parameters) {
        return new Filter();
    }

    @Override
    public Feature provides() {
        return Feature.named("GENERATEDARRAYSIZE").withOnByDefault(true).withDescription(description());
    }

    @Override
    public String description() {
        return "Filters sizes of arrays created with their elements";
    }

    private static final class Filter implements MutationInterceptor {
        private ClassTree current;

        @Override
        public InterceptorType type() {
            return InterceptorType.FILTER;
        }

        @Override
        public void begin(ClassTree tree) {
            current = tree;
        }

        @Override
        public Collection<MutationDetails> intercept(Collection<MutationDetails> mutations, Mutater mutater) {
            List<MutationDetails> kept = new ArrayList<>();
            for (MutationDetails mutation : mutations) {
                if (!mutation.getMutator().contains("InlineConstantMutator") || !isGeneratedSize(mutation)) {
                    kept.add(mutation);
                }
            }
            return kept;
        }

        private boolean isGeneratedSize(MutationDetails mutation) {
            MethodTree method = current.method(mutation.getId().getLocation())
                    .orElseThrow(IllegalStateException::new);
            // 只看真正的指令；標籤與行號的代碼是負數。放入元素前一定會先複製陣列的參考。
            List<Integer> following = new ArrayList<>();
            for (int index = mutation.getInstructionIndex() + 1;
                    index < method.instructions().size() && following.size() < 2;
                    index++) {
                int opcode = method.instructions().get(index).getOpcode();
                if (opcode >= 0) {
                    following.add(opcode);
                }
            }
            return following.size() == 2
                    && (following.get(0) == ANEWARRAY || following.get(0) == NEWARRAY)
                    && following.get(1) == DUP;
        }

        @Override
        public void end() {
            current = null;
        }
    }
}
