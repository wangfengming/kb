package cn.kb.chat;

import cn.kb.common.Payload;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

final class ChatSse {
    private final OutputStream output;
    private final ObjectMapper json;

    ChatSse(OutputStream output, ObjectMapper json) {
        this.output = output;
        this.json = json;
    }

    void send(String event, Object payload) throws IOException {
        byte[] bytes = ("event: " + event + "\ndata: " + json.writeValueAsString(payload) + "\n\n")
            .getBytes(StandardCharsets.UTF_8);
        output.write(bytes);
        output.flush();
    }

    static final class Trace {
        private final List<Map<String, Object>> steps = new ArrayList<>();

        Map<String, Object> add(String kind, String title, String detail, boolean running, String name) {
            var step = Payload.of("kind", kind, "title", title, "detail", detail, "duration_ms", null,
                "running", running, "name", name);
            steps.add(step);
            return step;
        }

        void restore(List<Map<String, Object>> previous) {
            previous.forEach(step -> {
                step.put("running", false);
                step.put("name", null);
                steps.add(step);
            });
        }

        void settle() {
            steps.forEach(step -> step.put("running", false));
        }

        Map<String, Object> payload() {
            long elapsed = steps.stream().map(step -> step.get("duration_ms"))
                .filter(Number.class::isInstance).mapToLong(value -> ((Number) value).longValue()).sum();
            return Map.of("steps", steps, "total_ms", elapsed);
        }

        boolean any() {
            return !steps.isEmpty();
        }

        static void finish(Map<String, Object> step, String detail, int elapsed) {
            step.put("detail", detail);
            step.put("duration_ms", elapsed);
            step.put("running", false);
        }
    }
}
