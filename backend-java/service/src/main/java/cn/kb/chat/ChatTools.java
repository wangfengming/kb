package cn.kb.chat;

import cn.kb.common.Payload;
import cn.kb.common.Settings;
import cn.kb.documents.DocumentRepository;
import cn.kb.retrieval.RetrievalService;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.net.URI;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
final class ChatTools {
    private final RetrievalService retrieval;
    private final ChatModel model;
    private final ObjectMapper json;
    private final DocumentRepository documents;
    private final HistoryLookup history;
    private final Settings settings;
    private final PublicWebClient webClient;
    private final List<String> domains;

    ChatTools(RetrievalService retrieval, ChatModel model, ObjectMapper json, DocumentRepository documents,
              HistoryLookup history, Settings settings, PublicWebClient webClient,
              @Value("${WEB_SEARCH_ALLOWED_DOMAINS:}") String allowedDomains) {
        this.retrieval = retrieval;
        this.model = model;
        this.json = json;
        this.documents = documents;
        this.history = history;
        this.settings = settings;
        this.webClient = webClient;
        domains = java.util.Arrays.stream(allowedDomains.toLowerCase(java.util.Locale.ROOT).split(","))
            .map(String::strip).filter(domain -> !domain.isEmpty()).toList();
    }

    private record Tool(String name, String title, String description, Map<String, ?> properties, List<String> required) {
        Map<String, Object> schema() {
            return Map.of("type", "function", "function", Map.of("name", name, "description", description,
                "parameters", Map.of("type", "object", "properties", properties, "required", required)));
        }
    }

    record Result(String summary, String evidence, boolean usedWeb, EvidenceChecks.Fact fact) {
        Result(String summary, String evidence, boolean usedWeb) { this(summary, evidence, usedWeb, null); }
    }
    private static final Map<String, String> TEXT = Map.of("type", "string");
    private static final Tool SEARCH = new Tool("search_knowledge", "检索知识库", "按关键词查找知识库切片",
        Map.of("query", TEXT, "top_k", Map.of("type", "integer", "minimum", 1, "maximum", 12)), List.of("query"));
    private static final Tool READ = new Tool("read_document", "阅读文档", "按文档 ID 或名称读取原文，可用 query 定位片段",
        Map.of("name", TEXT, "query", TEXT), List.of("name"));
    private static final Tool HISTORY = new Tool("search_history", "检索历史", "搜索历史对话原文。用户提到上次、之前或我们说过时使用。按关键词命中，不能替代知识库证据",
        Map.of("query", TEXT, "scope", Map.of("type", "string", "enum", List.of("session", "all"), "default", "session"),
            "top_k", Map.of("type", "integer", "minimum", 1, "maximum", 10, "default", 5)), List.of("query"));
    private static final Tool WEB = new Tool("web_search", "联网搜索", "查找公开网页资料并返回可引用链接",
        Map.of("query", TEXT, "count", Map.of("type", "integer", "minimum", 1, "maximum", 10)), List.of("query"));

    private static final Tool URL = new Tool("read_url", "读取链接", "读取用户提供的公开网页链接",
        Map.of("url", TEXT), List.of("url"));

    List<Map<String, Object>> available(String route, boolean web, boolean history) {
        List<Tool> tools = new ArrayList<>();
        if (history && !"web".equals(route)) tools.add(HISTORY);
        if ("kb".equals(route)) tools.addAll(List.of(SEARCH, READ));
        if (web && ("web".equals(route) || ("kb".equals(route) && settings.kbWebSearchEnabled()))) tools.add(WEB);
        if (web && "web".equals(route)) tools.add(URL);
        return tools.stream().map(Tool::schema).toList();
    }

    String title(String name) {
        return List.of(SEARCH, READ, HISTORY, WEB, URL).stream().filter(tool -> tool.name().equals(name))
            .findFirst().map(Tool::title).orElse(name);
    }

    record Context(UUID conversation, List<UUID> scope, List<Map<String, Object>> sources, long summaryUpto) {}

    Result run(ChatModel.Call call, Context context) {
        try {
            JsonNode args = json.readTree(call.arguments());
            String query = Prompts.clip(args.path("query").asText().strip(), 200);
            return switch (call.name()) {
                case "search_knowledge" -> search(query, context, Math.max(1, Math.min(6, args.path("top_k").asInt(6))), false);
                case "read_document" -> read(args, context);
                case "search_history" -> history.search(query, args.path("scope").asText("session"),
                    args.path("top_k").asInt(5), context);
                case "web_search" -> web(query, context.sources(), Math.max(1, Math.min(10, args.path("count").asInt(5))));
                case "read_url" -> url(args.path("url").asText(), context.sources());
                default -> new Result("工具不可用", "", false);
            };
        } catch (ChatModel.Failure error) {
            return new Result(error.getMessage(), "", false);
        } catch (Exception error) {
            return new Result("工具暂时不可用", "", false);
        }
    }

    private Result search(String query, Context context, int limit, boolean isDocumentRead) {
        var result = retrieval.searchForChat(query, context.scope(), limit);
        var fact = new EvidenceChecks.Fact(query, result.hits().size(), isDocumentRead, result.status(), limit);
        if (result.hits().isEmpty()) return new Result(result.summary(), empty(result), false, fact);
        return new Result(result.summary(), formatEvidence(result, context.sources()), false, fact);
    }

    String formatEvidence(RetrievalService.Result result, List<Map<String, Object>> sources) {
        StringBuilder evidence = new StringBuilder(retrieval.quality(result));
        for (var item : result.hits()) append(evidence, item.hit(), item.score(), sources);
        return evidence.toString();
    }

    private String empty(RetrievalService.Result result) {
        return switch (result.status()) {
            case "degraded", "unavailable" -> "本次检索未完整执行：" + result.summary() + "。暂无法确认库内是否有相关资料。";
            case "weak" -> "本次找到了候选片段，但相关性不足，无法用作回答依据。";
            default -> "没有命中任何切片";
        };
    }

    private void append(StringBuilder evidence, cn.kb.retrieval.RetrievalRepository.Hit hit, double score,
                        List<Map<String, Object>> sources) {
        var source = Payload.of("source_type", "document", "doc_id", hit.docId(), "doc_name", hit.docName(),
            "page", hit.page(), "heading_path", hit.heading(), "snippet", hit.text());
        if (score > 0) source.put("score", new java.math.BigDecimal(score).setScale(4, java.math.RoundingMode.HALF_EVEN));
        String snippet = "[" + (sources.size() + 1) + "] 《" + hit.docName() + "》\n" + Prompts.clip(hit.text(), 1000);
        if (evidence.length() + snippet.length() + 2 > 6000) return;
        int index = cite(sources, source);
        evidence.append("\n\n[").append(index).append("] 《").append(hit.docName()).append("》\n")
            .append(Prompts.clip(hit.text(), 1000));
    }

    private Result read(JsonNode args, Context context) {
        String rawName = args.path("name").asText("").strip().replaceAll("^[《]+|[》]+$", "");
        if (rawName.isBlank()) return new Result("缺少文档名称", "", false);
        var row = documents.findReadable(rawName, context.scope()).orElse(null);
        if (row == null) return new Result("未找到文档或名称不唯一", "", false);
        UUID id = row.id();
        String query = args.path("query").asText().strip();
        if (!query.isEmpty()) {
            return search(query, new Context(context.conversation(), List.of(id), context.sources(),
                context.summaryUpto()), 6, true);
        }
        String text = row.markdown();
        if (text == null) return new Result("文档没有正文", "", false);
        return whole(row, text, context.sources());
    }

    private Result whole(DocumentRepository.Readable row, String text, List<Map<String, Object>> sources) {
        int index = cite(sources, Payload.of("source_type", "document", "doc_id", row.id(),
            "doc_name", row.name(), "page", null, "heading_path", "",
            "snippet", Prompts.clip(text, 300), "score", 1.0));
        String title = "《" + row.name() + "》";
        int length = text.codePointCount(0, text.length());
        String body = Prompts.clip(text, 5800);
        String note = body.length() < text.length()
            ? "，以下为前 5800 字；文档较长，建议带 query 读取相关段落，不要据此断言全文" : "";
        return new Result(title + "（" + length + " 字）", "[" + index + "] " + title + "（共 "
            + length + " 字" + note + "）\n" + body, false, new EvidenceChecks.Fact("", 1, true, "ok", null));
    }

    Result url(String url, List<Map<String, Object>> sources) {
        var page = webClient.fetch(url);
        if (page.text().isBlank()) return new Result("网页没有可提取的正文", "", false);
        int index = cite(sources, Map.of("source_type", "web", "title", page.title(), "url", url,
            "snippet", Prompts.clip(page.text(), 300)));
        return new Result("已读取网页", "[" + index + "] " + page.title() + "\n" + page.text(), true);
    }

    private Result web(String query, List<Map<String, Object>> sources, int count) {
        JsonNode response = model.post("/v1/tools/search", Map.of("query", query, "count", count, "need_content", true), 15);
        JsonNode results = response.hasNonNull("results") ? response.path("results") : response.path("data");
        var evidence = new ArrayList<String>();
        int used = 0;
        for (JsonNode item : results) {
            String url = item.path("url").asText(item.path("link").asText());
            if (!allowed(url)) continue;
            String title = item.path("title").asText(item.path("name").asText());
            String snippet = Prompts.clip(item.path("content").asText(
                item.path("summary").asText(item.path("snippet").asText())), 1200);
            String detail = title + "\n" + snippet + "\n" + url;
            int size = detail.codePointCount(0, detail.length()) + ("[" + (sources.size() + 1) + "] ").length() + 2;
            if (used + size > 6000) break;
            int index = cite(sources, Map.of("source_type", "web", "title", title, "url", url, "snippet", snippet));
            evidence.add("[" + index + "] " + detail);
            used += size;
        }
        if (evidence.isEmpty()) return new Result("没有结果", "搜索没有返回可用结果", false);
        String summary = "展示 " + evidence.size() + "/" + results.size() + " 条结果";
        return new Result(summary, String.join("\n\n", evidence), true);
    }

    private boolean allowed(String url) {
        try {
            URI uri = URI.create(url);
            if (uri.getHost() == null || !List.of("https", "http").contains(uri.getScheme())) return false;
            String host = uri.getHost().toLowerCase(java.util.Locale.ROOT);
            return domains.isEmpty() || domains.stream().anyMatch(domain -> host.equals(domain) || host.endsWith("." + domain));
        } catch (IllegalArgumentException error) {
            return false;
        }
    }

    private int cite(List<Map<String, Object>> sources, Map<String, Object> source) {
        for (int i = 0; i < sources.size(); i++) {
            var previous = sources.get(i);
            if (source.containsKey("url") ? source.get("url").equals(previous.get("url"))
                : source.get("doc_id").equals(previous.get("doc_id")) && source.get("snippet").equals(previous.get("snippet"))) {
                return i + 1;
            }
        }
        source = new java.util.LinkedHashMap<>(source);
        source.put("index", sources.size() + 1);
        sources.add(source);
        return sources.size();
    }
}
