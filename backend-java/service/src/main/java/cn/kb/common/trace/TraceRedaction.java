package cn.kb.common.trace;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.Arrays;
import java.util.List;
import java.util.regex.Pattern;

final class TraceRedaction {
    private record Mask(Pattern pattern, String label) {
        Mask(String pattern, String label) {
            this(Pattern.compile(pattern), label);
        }
    }

    private static final List<Mask> MASKS = List.of(
        new Mask("(?<!\\d)\\d{17}[\\dXx](?!\\d)", "[身份证]"),
        new Mask("(?<!\\d)(?:\\+?86[- ]?)?1[3-9]\\d[- ]?\\d{4}[- ]?\\d{4}(?!\\d)", "[手机号]"),
        new Mask("(?<!\\d)0\\d{2,3}[- ]?\\d{7,8}(?!\\d)", "[电话]"),
        new Mask("(?<![A-Za-z0-9])(?:[EeGg]\\d{8}|[Pp]\\d{7})(?![A-Za-z0-9])", "[护照]"),
        new Mask("(?<!\\d)\\d{16,19}(?!\\d)", "[银行卡]"),
        new Mask("[A-Za-z0-9._%+\\-]+@[A-Za-z0-9.\\-]+\\.[A-Za-z]{2,}", "[邮箱]"),
        new Mask("\\b(?:\\d{1,3}\\.){3}\\d{1,3}\\b", "[IP]"));
    private final ObjectMapper json;
    private final List<String> terms;
    private final int limit;

    TraceRedaction(ObjectMapper json, TraceSettings settings) {
        this.json = json;
        this.limit = settings.maxChars();
        this.terms = Arrays.stream(settings.extraTerms().split("[,，]")).map(String::strip)
            .filter(term -> term.length() >= 2 && !term.chars().allMatch(Character::isDigit)).toList();
    }

    String text(String value) {
        String masked = value;
        for (String term : terms) masked = masked.replace(term, "[敏感词]");
        for (Mask mask : MASKS) masked = mask.pattern().matcher(masked).replaceAll(mask.label());
        int count = masked.codePointCount(0, masked.length());
        return limit <= 0 || count <= limit ? masked : masked.substring(0, masked.offsetByCodePoints(0, limit)) + "…";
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
