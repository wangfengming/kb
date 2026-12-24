package cn.kb.common.trace;

import cn.kb.common.PiiRedaction;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

final class TraceRedaction {
    private final ObjectMapper json;
    private final PiiRedaction redaction;
    private final int limit;

    TraceRedaction(ObjectMapper json, TraceSettings settings) {
        this.json = json;
        this.limit = settings.maxChars();
        this.redaction = new PiiRedaction(settings.extraTerms());
    }

    String text(String value) {
        return PiiRedaction.clip(redaction.text(value), limit);
    }

    String payload(Object value) {
        try {
            return transform(json.valueToTree(value)).toString();
        } catch (RuntimeException error) {
            return "\"[无法序列化]\"";
        }
    }

    private JsonNode transform(JsonNode value) {
        if (value.isTextual()) return json.getNodeFactory().textNode(text(value.asText()));
        if (value.isArray()) {
            var array = json.createArrayNode();
            value.forEach(node -> array.add(transform(node)));
            return array;
        }
        if (value.isObject()) {
            var object = json.createObjectNode();
            value.fields().forEachRemaining(e -> object.set(text(e.getKey()), transform(e.getValue())));
            return object;
        }
        return value;
    }
}
