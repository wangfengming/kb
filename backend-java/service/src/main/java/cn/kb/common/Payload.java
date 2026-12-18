package cn.kb.common;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.UUID;

public final class Payload {
    private Payload() {}

    public static Map<String, Object> of(Object... pairs) {
        Map<String, Object> result = new LinkedHashMap<>();
        for (int i = 0; i < pairs.length; i += 2) {
            result.put((String) pairs[i], pairs[i + 1]);
        }
        return result;
    }

    public static UUID uuid(String id) {
        try {
            return UUID.fromString(id);
        } catch (IllegalArgumentException error) {
            return null;
        }
    }

    public static String time(OffsetDateTime date, boolean isDocument) {
        if (date == null) return null;
        OffsetDateTime utc = date.withOffsetSameInstant(ZoneOffset.UTC);
        String pattern = utc.getNano() == 0 ? "uuuu-MM-dd'T'HH:mm:ss" : "uuuu-MM-dd'T'HH:mm:ss.SSSSSS";
        return utc.format(DateTimeFormatter.ofPattern(pattern)) + (isDocument ? "Z" : "+00:00");
    }
}
