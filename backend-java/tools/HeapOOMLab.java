import java.util.ArrayDeque;
public final class HeapOomLab {
    private static final int DOCUMENT_COUNT = 1024;
    private static final int PREVIEW_BYTES = 128 * 1024;
    private static final int HISTORY_LIMIT = 16;
    private static final PreviewHistory HISTORY = new PreviewHistory();
    public static void main(String[] args) {
        if (args.length != 1 || !(args[0].equals("leak") || args[0].equals("bounded"))) {
            throw new IllegalArgumentException("运行模式请选择 leak 或 bounded");
        }
        boolean bounded = args[0].equals("bounded");
        for (int document = 0; document < DOCUMENT_COUNT; document++) {
            byte[] preview = renderPreview(document);
            HISTORY.record(preview, bounded);
            try {
                Thread.sleep(100);
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
                System.out.printf("中断");
            }
        }
        System.out.printf("已处理 %d 份文档，历史保留 %d 份预览%n", DOCUMENT_COUNT, HISTORY.previews.size());
    }
    private static byte[] renderPreview(int document) {
        byte[] preview = new byte[PREVIEW_BYTES];
        preview[0] = (byte) document;
        return preview;
    }
    private static final class PreviewHistory {
        private final ArrayDeque<byte[]> previews = new ArrayDeque<>();
        private void record(byte[] preview, boolean bounded) {
            // 业务只需要最近的预览。leak 模式故意跳过淘汰，以便观察旧预览的持有链。
            if (bounded && previews.size() == HISTORY_LIMIT) {
                previews.removeFirst();
            }
            previews.addLast(preview);
        }
    }
}

/**
 # 编译
 javac --release 17 -d "./var/test/classes" backend-java/tools/HeapOomLab.java

 # 运行，指定 32m 堆，输出堆快照
 java -Xms32m -Xmx32m -XX:+UseSerialGC \
     -XX:+HeapDumpOnOutOfMemoryError \
     -XX:HeapDumpPath="./var/test/leak.hprof" \
     -Xlog:gc:file="./var/test/leak-gc.log" \
     -cp "./var/test/classes" HeapOomLab leak

 # 看进程
 jps -l

 # 看 gc 情况
 jstat -gcutil <pid> 1000 # 趋势
 jstat -gc <pid> 1000 # 绝对值

 # intellij idea 「视图>工具窗口>分析器」打开堆快照文件 leak.hprof ，看支配树。
 */
