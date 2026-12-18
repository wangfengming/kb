package cn.kb.common;

import java.nio.file.Path;
import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties("kb")
public record Settings(Path dataDir, String elasticsearchUrl, String chunksIndex,
                       String embeddingProvider, String embeddingModel, String rerankProvider,
                       String rerankModel, String dashscopeBaseUrl, String dashscopeApiKey,
                       String llmProvider, String llmModel, String llmBaseUrl, String deepseekApiKey,
                       boolean webSearchEnabled, boolean kbWebSearchEnabled, int contextHighWatermark,
                       int contextHardCeiling, int memoryMaxItems) {
    public static final int EMBEDDING_DIM = 1024;

    public Settings {
        if (!chunksIndex.startsWith("kb_java_") || !chunksIndex.matches("[a-z0-9_-]+")) {
            throw new IllegalArgumentException("Java 索引名必须以 kb_java_ 开头");
        }
    }
}
