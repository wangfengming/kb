package cn.kb.chat;

import cn.kb.common.Payload;
import cn.kb.common.Settings;
import cn.kb.common.SingleFlight;
import cn.kb.common.TtlCache;
import cn.kb.documents.DocumentRepository;
import cn.kb.retrieval.RetrievalService;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.net.URI;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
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
    private final int toolMaxChars;
    private final int toolHitChars;
    private final int toolDocumentChars;
    private final boolean webCacheEnabled;
    private final SingleFlight<String, List<WebHit>> searchFlight;

    ChatTools(RetrievalService retrieval, ChatModel model, ObjectMapper json, DocumentRepository documents,
              HistoryLookup history, Settings settings, PublicWebClient webClient,
              @Value("${WEB_SEARCH_ALLOWED_DOMAINS:}") String allowedDomains,
              @Value("${WEB_CACHE_TTL_S:900}") double webCacheTtlSeconds,
              @Value("${TOOL_MAX_CHARS:6000}") int toolMaxChars,
              @Value("${TOOL_HIT_CHARS:1000}") int toolHitChars,
              @Value("${TOOL_DOCUMENT_CHARS:6000}") int toolDocumentChars) {
        this.retrieval = retrieval;
        this.model = model;
        this.json = json;
        this.documents = documents;
        this.history = history;
        this.settings = settings;
        this.webClient = webClient;
        this.toolMaxChars = toolMaxChars;
        this.toolHitChars = toolHitChars;
        this.toolDocumentChars = toolDocumentChars;
        this.webCacheEnabled = webCacheTtlSeconds > 0;
        this.searchFlight = new SingleFlight<>(new TtlCache<>(webCacheTtlSeconds, 128));
        domains = java.util.Arrays.stream(allowedDomains.toLowerCase(Locale.ROOT).split(","))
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

    /** 同一轮内的检索复用与去重表：同查询只取一次证据，同一段正文只发一次。 */
    static final class Memo {
        final Map<String, Integer> results = new HashMap<>();
        final Set<Long> shownHits = new HashSet<>();
    }

    private record WebHit(String title, String url, String snippet) {}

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

    record Context(UUID conversation, List<UUID> scope, List<Map<String, Object>> sources, long summaryUpto,
                   Memo memo) {}

    Result run(ChatModel.Call call, Context context) {
        int sourcesBefore = context.sources().size();
        var shownBefore = context.memo() == null ? null : new HashSet<>(context.memo().shownHits);
        var queriesBefore = context.memo() == null ? null : new HashSet<>(context.memo().results.keySet());
        try {
            JsonNode args = json.readTree(call.arguments());
            String query = Prompts.clip(args.path("query").asText().strip(), 200);
            return switch (call.name()) {
                case "search_knowledge" -> searchKnowledge(query, context,
                    Math.max(1, Math.min(6, args.path("top_k").asInt(6))));
                case "read_document" -> read(args, context);
                case "search_history" -> history.search(query, args.path("scope").asText("session"),
                    args.path("top_k").asInt(5), context);
                case "web_search" -> web(query, context.sources(),
                    Math.max(1, Math.min(10, args.path("count").asInt(5))));
                case "read_url" -> url(args.path("url").asText(), context.sources());
                default -> new Result("工具不可用", "", false);
            };
        } catch (ChatModel.Failure error) {
            restore(context, sourcesBefore, shownBefore, queriesBefore);
            return new Result(error.getMessage(), "", false);
        } catch (Exception error) {
            restore(context, sourcesBefore, shownBefore, queriesBefore);
            return new Result("工具暂时不可用", "", false);
        }
    }

    /** 工具失败时回滚未完整交付的引用与去重表，后续工具仍可取回同一批证据。 */
    private static void restore(Context context, int sourcesBefore, Set<Long> shownBefore,
                                Set<String> queriesBefore) {
        if (context.sources() != null && context.sources().size() > sourcesBefore) {
            context.sources().subList(sourcesBefore, context.sources().size()).clear();
        }
        if (context.memo() == null) return;
        context.memo().shownHits.retainAll(shownBefore);
        context.memo().results.keySet().removeIf(key -> !queriesBefore.contains(key));
    }

    private Result reuse(int hits) {
        String previous = hits > 0 ? "沿用前面已给出的证据" : "上次没有可用证据";
        return new Result("重复调用，上次命中 " + hits + " 段",
            "同一查询已执行，" + previous + "。需要补查时请换检索词或文档。", false);
    }

    private Result searchKnowledge(String query, Context context, int limit) {
        String normalized = query.strip();
        String key = "knowledge\n" + normalized + "\n" + limit;
        Integer cached = context.memo() == null ? null : context.memo().results.get(key);
        if (cached != null) return reuse(cached);
        var result = retrieval.searchForChat(normalized, context.scope(), limit);
        var outcome = formatSearch(normalized, limit, false, result, context);
        remember(context, key, result);
        return outcome;
    }

    private Result formatSearch(String query, Integer limit, boolean documentRead,
                                RetrievalService.Result result, Context context) {
        var fact = new EvidenceChecks.Fact(query, result.hits().size(), documentRead, result.status(), limit);
        if (result.hits().isEmpty()) return new Result(result.summary(), empty(result), false, fact);
        int before = context.memo() == null ? 0 : context.memo().shownHits.size();
        StringBuilder evidence = new StringBuilder(retrieval.quality(result));
        int used = 0;
        int skipped = 0;
        int duplicates = 0;
        boolean any = false;
        for (var item : result.hits()) {
            var hit = item.hit();
            if (context.memo() != null && context.memo().shownHits.contains(hit.id())) {
                duplicates++;
                continue;
            }
            String body = Prompts.clip(hit.text(), toolHitChars);
            int sourcesBefore = context.sources().size();
            int index = cite(context.sources(), hitSource(hit, item.score()));
            int cost = labelLength(hit) + body.codePointCount(0, body.length()) + 10 + (any ? 2 : 0);
            if (any && used + cost > toolMaxChars) {
                context.sources().subList(sourcesBefore, context.sources().size()).clear();
                skipped++;
                continue;
            }
            if (context.memo() != null) context.memo().shownHits.add(hit.id());
            if (any) evidence.append("\n\n");
            evidence.append("[").append(index).append("] ").append(hitLabel(hit))
                .append("\n").append(body);
            used += cost;
            any = true;
        }
        if (!any && duplicates > 0) {
            evidence = new StringBuilder("这次命中的切片都在前面展示过，不重复发送；直接使用已有证据作答。");
        } else {
            if (skipped > 0) evidence.append("\n\n（另有 ").append(skipped)
                .append(" 条命中因长度未展示，需要更多证据时请缩小检索词后重查）");
            if (duplicates > 0) evidence.append("\n\n（另有 ").append(duplicates).append(" 段与前文重复，已省略）");
        }
        int added = context.memo() == null ? result.hits().size() : context.memo().shownHits.size() - before;
        String summary = added == result.hits().size() ? result.summary() : result.summary() + "；本次新增 " + added + " 段";
        return new Result(summary, evidence.toString(), false, fact);
    }

    /** 评测与无状态调用：按当前结果渲染证据，不做本轮去重与复用；无命中与 Python 一样返回空串。 */
    String formatEvidence(RetrievalService.Result result, List<Map<String, Object>> sources) {
        if (result.hits().isEmpty()) return "";
        return formatSearch("", null, true, result, new Context(null, null, sources, 0, null)).evidence();
    }

    private void remember(Context context, String key, RetrievalService.Result result) {
        if (context.memo() == null) return;
        if (!result.hits().isEmpty() || !Set.of("degraded", "unavailable").contains(result.status())) {
            context.memo().results.putIfAbsent(key, result.hits().size());
        }
    }

    private static int labelLength(cn.kb.retrieval.RetrievalRepository.Hit hit) {
        String label = hitLabel(hit);
        return label.codePointCount(0, label.length());
    }

    private static String hitLabel(cn.kb.retrieval.RetrievalRepository.Hit hit) {
        String label = "《" + hit.docName() + "》";
        if (hit.heading() != null && !hit.heading().isBlank()) label += " > " + hit.heading();
        if (hit.page() != null && hit.page() > 0) label += "（第 " + hit.page() + " 页）";
        return label;
    }

    private static Map<String, Object> hitSource(cn.kb.retrieval.RetrievalRepository.Hit hit, double score) {
        var source = Payload.of("source_type", "document", "doc_id", hit.docId(), "doc_name", hit.docName(),
            "page", hit.page(), "heading_path", hit.heading(), "snippet", hit.text());
        if (score > 0) source.put("score", new java.math.BigDecimal(score).setScale(4, java.math.RoundingMode.HALF_EVEN));
        return source;
    }

    private String empty(RetrievalService.Result result) {
        return switch (result.status()) {
            case "degraded", "unavailable" -> "本次检索未完整执行：" + result.summary() + "。暂无法确认库内是否有相关资料。";
            case "weak" -> "本次找到了候选片段，但相关性不足，无法用作回答依据。";
            default -> "没有命中任何切片";
        };
    }

    private Result read(JsonNode args, Context context) {
        String rawName = args.path("name").asText("").strip().replaceAll("^[《]+|[》]+$", "");
        if (rawName.isBlank()) return new Result("缺少文档名称", "", false);
        var row = documents.findReadable(rawName, context.scope()).orElse(null);
        if (row == null) return missingDocument(rawName, context.scope());
        UUID id = row.id();
        String query = args.path("query").asText().strip();
        if (!query.isEmpty()) {
            String key = "document\n" + id + "\n" + query;
            Integer cached = context.memo() == null ? null : context.memo().results.get(key);
            if (cached != null) return reuse(cached);
            var scoped = new Context(context.conversation(), List.of(id), context.sources(),
                context.summaryUpto(), context.memo());
            var result = retrieval.searchForChat(query, scoped.scope(), 6);
            var outcome = formatSearch(query, 6, true, result, scoped);
            remember(scoped, key, result);
            return outcome;
        }
        String text = row.markdown();
        if (text == null) return new Result("文档没有正文", "", false);
        return whole(row, text, context.sources());
    }

    private Result missingDocument(String name, List<UUID> scope) {
        var names = documents.readyNames(scope);
        String hint = names.isEmpty() ? "" : "；可用文档：" + names.stream().map(item -> "《" + item + "》")
            .collect(java.util.stream.Collectors.joining("、"));
        return new Result("没有匹配文档", "没有找到文档「" + name + "」" + hint, false);
    }

    private Result whole(DocumentRepository.Readable row, String text, List<Map<String, Object>> sources) {
        int index = cite(sources, Payload.of("source_type", "document", "doc_id", row.id(),
            "doc_name", row.name(), "page", null, "heading_path", "",
            "snippet", Prompts.clip(text, 300), "score", 1.0));
        String title = "《" + row.name() + "》";
        int length = text.codePointCount(0, text.length());
        int limit = Math.max(200, toolDocumentChars - 200);
        String body = Prompts.clip(text, limit);
        String note = body.length() < text.length()
            ? "，以下为前 " + limit + " 字；文档较长，建议带 query 读取相关段落，不要据此断言全文" : "";
        return new Result(title + "（" + length + " 字）", "[" + index + "] " + title + "（共 "
            + length + " 字" + note + "）\n" + body, false, new EvidenceChecks.Fact("", 1, true, "ok", null));
    }

    Result url(String url, List<Map<String, Object>> sources) {
        var page = webClient.fetch(url);
        if (page.text().isBlank()) return new Result("网页没有可提取的正文", "", false);
        int index = cite(sources, Map.of("source_type", "web", "title", page.title(), "url", url,
            "snippet", Prompts.clip(page.text(), 300)));
        String body = Prompts.clip(page.text(), Math.max(200, toolMaxChars - 200));
        return new Result("已读取网页", "[" + index + "] " + page.title() + "\n" + body, true);
    }

    private Result web(String query, List<Map<String, Object>> sources, int count) {
        String key = "search:" + query + "\u0000" + count;
        List<WebHit> results = webCacheEnabled ? searchFlight.run(key, () -> fetchWeb(query, count))
            : fetchWeb(query, count);
        if (results.isEmpty()) return new Result("没有结果", "搜索没有返回可用结果", true);
        var evidence = new ArrayList<String>();
        int used = 0;
        int shown = 0;
        for (WebHit item : results) {
            String detail = "[" + (sources.size() + 1) + "] " + item.title() + "\n" + item.snippet()
                + "\n" + item.url();
            int size = detail.codePointCount(0, detail.length()) + (evidence.isEmpty() ? 0 : 2);
            if (!evidence.isEmpty() && used + size > toolMaxChars) break;
            int index = cite(sources, Map.of("source_type", "web", "title", item.title(), "url", item.url(),
                "snippet", item.snippet()));
            evidence.add("[" + index + "] " + item.title() + "\n" + item.snippet() + "\n" + item.url());
            used += size;
            shown++;
        }
        String summary = "展示 " + shown + "/" + results.size() + " 条结果";
        if (evidence.isEmpty()) return new Result(summary, "工具正文预算不足，未展示搜索结果", true);
        return new Result(summary, String.join("\n\n", evidence), true);
    }

    private List<WebHit> fetchWeb(String query, int count) {
        JsonNode response = model.post("/v1/tools/search", Map.of("query", query, "count", count, "need_content", true), 15);
        JsonNode results = response.hasNonNull("results") ? response.path("results") : response.path("data");
        var hits = new ArrayList<WebHit>();
        for (JsonNode item : results) {
            String url = firstText(item, "url", "link");
            if (!allowed(url)) continue;
            hits.add(new WebHit(firstText(item, "title", "name"), url, snippet(item)));
        }
        return hits;
    }

    private static String firstText(JsonNode item, String first, String fallback) {
        JsonNode value = item.path(first);
        if (value.isTextual() && !value.asText().isBlank()) return value.asText();
        JsonNode other = item.path(fallback);
        return other.isTextual() ? other.asText() : "";
    }

    private static String snippet(JsonNode item) {
        for (String key : List.of("content", "summary", "snippet")) {
            JsonNode value = item.path(key);
            if (value.isTextual() && !value.asText().isBlank()) return Prompts.clip(value.asText(), 1200);
        }
        return "";
    }

    private boolean allowed(String url) {
        try {
            URI uri = URI.create(url);
            if (uri.getHost() == null || !List.of("https", "http").contains(uri.getScheme())) return false;
            String host = uri.getHost().toLowerCase(Locale.ROOT);
            return domains.isEmpty() || domains.stream().anyMatch(domain -> host.equals(domain) || host.endsWith("." + domain));
        } catch (IllegalArgumentException error) {
            return false;
        }
    }

    private int cite(List<Map<String, Object>> sources, Map<String, Object> source) {
        for (int i = 0; i < sources.size(); i++) {
            var previous = sources.get(i);
            if (source.get("source_type").equals("web") && "web".equals(previous.get("source_type"))) {
                if (java.util.Objects.equals(webKey(source), webKey(previous))) return i + 1;
            } else if ("document".equals(source.get("source_type")) && "document".equals(previous.get("source_type"))) {
                if (java.util.Objects.equals(source.get("doc_id"), previous.get("doc_id"))
                    && prefix(source.get("snippet")).equals(prefix(previous.get("snippet")))) {
                    return i + 1;
                }
            }
        }
        source = new java.util.LinkedHashMap<>(source);
        source.put("index", sources.size() + 1);
        sources.add(source);
        return sources.size();
    }

    private static Object webKey(Map<String, Object> source) {
        Object url = source.get("url");
        if (url != null && !url.toString().isEmpty()) return url;
        return source.get("title");
    }

    private static String prefix(Object value) {
        String text = value == null ? "" : value.toString();
        int count = text.codePointCount(0, text.length());
        return count <= 120 ? text : text.substring(0, text.offsetByCodePoints(0, 120));
    }
}
