package cn.kb.chat;

import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.ConcurrentHashMap;
import org.springframework.core.io.ClassPathResource;

final class Prompts {
    private static final ConcurrentHashMap<String, String> TEXTS = new ConcurrentHashMap<>();

    private Prompts() {}

    static String get(String name) {
        return TEXTS.computeIfAbsent(name, key -> load(key + ".txt"));
    }

    static String load(String file) {
        try (var stream = new ClassPathResource("prompts/" + file).getInputStream()) {
            return new String(stream.readAllBytes(), StandardCharsets.UTF_8);
        } catch (IOException error) {
            throw new UncheckedIOException("提示词资源读取失败", error);
        }
    }

    static String clip(String text, int limit) {
        return text.substring(0, text.offsetByCodePoints(0, Math.min(limit, text.codePointCount(0, text.length()))));
    }
}
