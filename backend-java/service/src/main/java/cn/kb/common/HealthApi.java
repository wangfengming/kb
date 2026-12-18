package cn.kb.common;

import java.util.Map;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class HealthApi {
    private final HealthMapper db;
    private final StringRedisTemplate redis;
    private final Settings settings;

    public HealthApi(HealthMapper db, StringRedisTemplate redis, Settings settings) {
        this.db = db;
        this.redis = redis;
        this.settings = settings;
    }

    @GetMapping("/api/health")
    Map<String, Object> check() {
        db.checkDatabase();
        String ping = redis.execute((org.springframework.data.redis.core.RedisCallback<String>)
            connection -> connection.ping());
        return Map.of("ok", "PONG".equals(ping), "embedding_provider", settings.embeddingProvider(),
            "rerank_provider", settings.rerankProvider(), "llm_provider", settings.llmProvider(),
            "web_search_enabled", settings.webSearchEnabled(),
            "kb_web_search_enabled", settings.kbWebSearchEnabled());
    }
}
