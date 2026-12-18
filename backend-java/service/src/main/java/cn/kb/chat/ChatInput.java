package cn.kb.chat;

import cn.kb.common.Inputs;
import cn.kb.common.Payload;
import com.fasterxml.jackson.databind.JsonNode;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;

record ChatInput(String message, String conversationId, List<UUID> scope, String webMode,
                 boolean regenerate, Long edit, Long more) {
    static ChatInput parse(JsonNode body) {
        Inputs.requireObject(body);
        String message = Inputs.text(body, "message", "", 0, 4000);
        String conversation = Inputs.supplied(body, "conversation_id")
            ? Inputs.text(body, "conversation_id", null, 0, Integer.MAX_VALUE) : null;
        String web = body.has("web_mode") ? Inputs.option("body", "web_mode", body.get("web_mode"), "off", "auto", "force") : "off";
        boolean regenerate = Inputs.bool(body, "regenerate", false);
        Long edit = id(body, "edit_message_id");
        Long more = id(body, "continue_message_id");
        check(body, new Mode(message, conversation, regenerate, edit, more));
        return new ChatInput(message, conversation, scope(body), web, regenerate, edit, more);
    }

    private record Mode(String message, String conversation, boolean regenerate, Long edit, Long more) {}

    private static void check(JsonNode body, Mode mode) {
        if (mode.more() == null) {
            if (mode.message().isBlank()) throw invalid(body, "message 不能为空");
            if (mode.regenerate() && mode.edit() != null) throw invalid(body, "重新生成与编辑重发互斥");
            return;
        }
        if (mode.regenerate() || mode.edit() != null) throw invalid(body, "续写不能同时要求重新生成或编辑重发");
        if (mode.conversation() == null || mode.conversation().isEmpty()) throw invalid(body, "续写需要会话 id");
    }

    UUID uuid() {
        return conversationId == null || conversationId.isEmpty() ? null : Payload.uuid(conversationId);
    }

    private static List<UUID> scope(JsonNode body) {
        if (!Inputs.supplied(body, "doc_ids")) return null;
        JsonNode value = body.get("doc_ids");
        if (!value.isArray()) throw Inputs.bad("body", "doc_ids", value, "list_type", "Input should be a valid list");
        var ids = new ArrayList<UUID>();
        for (int i = 0; i < value.size(); i++) {
            JsonNode item = value.get(i);
            if (!item.isTextual()) {
                throw Inputs.bad(List.of("body", "doc_ids", i), item, "string_type", "Input should be a valid string", null);
            }
            UUID id = Payload.uuid(item.asText());
            if (id != null) ids.add(id);
        }
        return ids;
    }

    private static Long id(JsonNode body, String field) {
        return Inputs.supplied(body, field) ? Inputs.number("body", field, body.get(field), Long.MIN_VALUE, Long.MAX_VALUE) : null;
    }

    private static RuntimeException invalid(JsonNode body, String message) {
        return Inputs.bad(List.of("body"), body, "value_error", "Value error, " + message, Map.of("error", Map.of()));
    }
}
