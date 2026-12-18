package cn.kb.retrieval;

import cn.kb.common.SearchSettings;
import cn.kb.common.Payload;
import cn.kb.common.trace.LangfuseTrace;
import cn.kb.providers.VectorModels;
import cn.kb.retrieval.RetrievalRepository.Hit;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeSet;
import java.util.UUID;
import java.util.function.Supplier;
import java.util.stream.IntStream;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;

@Service
public class RetrievalService {
    private static final Logger LOG = LoggerFactory.getLogger(RetrievalService.class);
    private final VectorModels providers;
    private final RetrievalRepository repository;
    private final ChunkIndex index;
    private final SearchSettings settings;
    private final LangfuseTrace trace;
    private static final java.util.regex.Pattern ENDING = java.util.regex.Pattern.compile(
        "最后|最後|结局|結局|最终|最終|收场|收場|后来|後來|之后|之後|以后|以後|后续|後續|下文|下场|下場|结果|結果");

    public RetrievalService(VectorModels providers, RetrievalRepository repository, ChunkIndex index, SearchSettings settings, LangfuseTrace trace) {
        this.providers = providers;
        this.repository = repository;
        this.index = index;
        this.settings = settings;
        this.trace = trace;
    }

    public record Ranked(Hit hit, double score) {
        Map<String, Object> api() {
            return Payload.of("chunk_id", hit.id(), "doc_id", hit.docId(), "doc_name", hit.docName(),
                "page", hit.page(), "heading_path", hit.heading(), "text", hit.text(),
                "score", score, "similarity", hit.similarity());
        }
    }

    public record Result(List<Ranked> hits, String summary, boolean reranked, String status) {}
    private record Recall(List<Hit> keyword, List<Hit> vector, String note) {}

    public Map<String, Object> display(String query, int limit) {
        Result result = search(query, null, limit);
        return Map.of("query", query, "terms", index.terms(query), "summary", result.summary(),
            "reranked", result.reranked(), "hits", result.hits().stream().map(Ranked::api).toList());
    }

    public Result search(String query, List<UUID> scope, int limit) {
        try (var observation = trace.span("retrieval.search")) {
            observation.input(Payload.of("query", query, "doc_ids", scope, "limit", limit));
            var result = searchCore(query, scope, limit);
            if (observation.recording()) {
                observation.output(Map.of("hits", result.hits().size(), "summary", result.summary(),
                    "sources", result.hits().stream().map(hit -> Map.of("doc_name", hit.hit().docName(),
                        "score", hit.score(), "similarity", hit.hit().similarity())).toList()));
            }
            return result;
        }
    }

    private Result searchCore(String query, List<UUID> scope, int limit) {
        if (scope != null && scope.isEmpty()) return new Result(List.of(), "没有命中", false, "no_match");
        Recall recall = recall(query, scope);
        List<Ranked> candidates = fusion(recall.keyword(), recall.vector());
        if (candidates.isEmpty()) return empty(recall, !recall.vector().isEmpty());
        if (candidates.size() >= settings.rerankMinCandidates()) return rerank(query, limit, recall, candidates);
        return result(candidates.subList(0, Math.min(limit, candidates.size())), recall.note(), false);
    }

    public Result searchForChat(String query, List<UUID> scope, Integer count) {
        int limit = count == null ? settings.contextK() : count;
        Result result = search(query, scope, limit);
        if (!ENDING.matcher(query).find() || result.hits().isEmpty()
            || result.hits().stream().map(item -> item.hit().docId()).distinct().count() > 2) return result;
        return supplement(result, limit);
    }

    private Result supplement(Result result, int limit) {
        var windows = new LinkedHashMap<UUID, List<Integer>>();
        result.hits().stream().limit(3).map(Ranked::hit).filter(hit -> hit.ord() > 0).forEach(hit ->
            windows.computeIfAbsent(hit.docId(), key -> new ArrayList<>()).add(hit.ord()));
        var existing = result.hits().stream().map(item -> item.hit().id()).collect(java.util.stream.Collectors.toSet());
        List<Ranked> expanded = new ArrayList<>(result.hits());
        int budget = Math.min(Math.max(1, limit + 1 - expanded.size()), 2);
        for (var entry : windows.entrySet()) {
            if (expanded.size() - result.hits().size() >= budget) break;
            append(entry.getKey(), entry.getValue(), existing, expanded);
        }
        int added = expanded.size() - result.hits().size();
        if (added == 0) return result;
        int end = result.summary().indexOf('）');
        String summary = "命中 " + expanded.size() + " 段（" + (result.reranked() ? "rerank" : "本地融合")
            + "，补读后文 " + added + " 段" + result.summary().substring(end);
        return new Result(expanded, summary, result.reranked(), result.status());
    }

    private void append(UUID doc, List<Integer> anchors, java.util.Set<Long> existing, List<Ranked> expanded) {
        int lower = java.util.Collections.min(anchors);
        int upper = java.util.Collections.max(anchors) + settings.followUpSpan();
        List<Hit> hits = attempt(() -> repository.followUp(doc, lower, upper), "后文");
        if (hits == null) return;
        hits.stream().filter(hit -> !existing.contains(hit.id()) && anchors.stream().anyMatch(anchor ->
            anchor < hit.ord() && hit.ord() <= anchor + settings.followUpSpan())).findFirst()
            .ifPresent(hit -> expanded.add(new Ranked(hit, 0)));
    }

    public String quality(Result result) {
        double top = result.hits().stream().mapToDouble(Ranked::score).max().orElse(0);
        if (top <= 0) return "";
        if (!result.reranked() || top < settings.rerankScoreFloor()) {
            return "相关度：本次未重排或重排不可用，按关键词与向量融合排序，可能包含弱相关切片。";
        }
        String note = String.format(java.util.Locale.ROOT, "相关度：最高 %.2f/1.00", top);
        return top >= settings.rerankWeakScore() ? note + "。" : note
            + String.format(java.util.Locale.ROOT, "，仅略高于门槛 %.2f，证据偏弱。", settings.rerankScoreFloor());
    }

    private Recall recall(String query, List<UUID> scope) {
        List<Hit> keyword = attempt(() -> repository.hydrate(index.search(query, scope)), "关键词");
        List<Hit> vector = attempt(() -> repository.vector(providers.embed(List.of(query.strip()), "query").get(0),
            scope), "向量");
        String note = keyword == null
            ? (vector == null ? "关键词和向量召回均不可用" : "关键词不可用")
            : (vector == null ? "向量不可用，已降级为关键词" : "");
        return new Recall(keyword == null ? List.of() : keyword, vector == null ? List.of() : vector, note);
    }

    private static List<Hit> attempt(Supplier<List<Hit>> read, String route) {
        try {
            return read.get();
        } catch (RuntimeException error) {
            LOG.warn("{}召回失败 类型={}", route, error.getClass().getSimpleName());
            return null;
        }
    }

    private Result rerank(String query, int limit, Recall recall, List<Ranked> candidates) {
        List<Ranked> pool = candidates.subList(0, Math.min(settings.rerankTopN(), candidates.size()));
        try {
            List<Ranked> ranked = providers.rerank(query, pool.stream().map(item -> item.hit().text()).toList())
                .stream().filter(rank -> rank.score() >= settings.rerankScoreFloor())
                .map(rank -> new Ranked(pool.get(rank.index()).hit(), rank.score())).toList();
            return ranked.isEmpty() ? empty(recall, true) : result(diversify(ranked, limit), recall.note(), true);
        } catch (RuntimeException error) {
            LOG.warn("重排失败 类型={}", error.getClass().getSimpleName());
            String note = joinNote(recall.note(), "rerank 超时或失败，已回退 RRF");
            return result(candidates.subList(0, Math.min(limit, candidates.size())), note, false);
        }
    }

    private List<Ranked> fusion(List<Hit> keywords, List<Hit> vectors) {
        Map<Long, Hit> hits = new HashMap<>();
        Map<Long, Double> scores = new LinkedHashMap<>();
        merge(keywords, hits, scores);
        merge(vectors.stream().filter(hit -> hit.similarity() >= settings.minSimilarity()).toList(), hits, scores);
        List<Long> ordered = scores.keySet().stream().sorted(Comparator.comparingDouble(scores::get).reversed()).toList();
        return IntStream.range(0, ordered.size()).mapToObj(i -> new Ranked(hits.get(ordered.get(i)), 1.0 / (settings.rrfK() + i))).toList();
    }

    private void merge(List<Hit> source, Map<Long, Hit> hits, Map<Long, Double> scores) {
        for (int i = 0; i < source.size(); i++) {
            Hit hit = source.get(i);
            hits.put(hit.id(), hit);
            scores.merge(hit.id(), 1.0 / (settings.rrfK() + i), Double::sum);
        }
    }

    private List<Ranked> diversify(List<Ranked> ranked, int limit) {
        var selected = new TreeSet<Integer>();
        var counts = new HashMap<UUID, Integer>();
        for (int i = 0; i < ranked.size() && selected.size() < limit; i++) {
            if (counts.merge(ranked.get(i).hit().docId(), 1, Integer::sum) <= settings.maxPerDoc()) selected.add(i);
        }
        for (int i = 0; i < ranked.size() && selected.size() < limit; i++) selected.add(i);
        return selected.stream().map(ranked::get).toList();
    }

    private Result empty(Recall recall, boolean weak) {
        String message = "关键词和向量召回均不可用".equals(recall.note()) ? recall.note()
            : joinNote(recall.note(), weak ? "证据相关性不足" : "没有命中");
        String status = "关键词和向量召回均不可用".equals(recall.note()) ? "unavailable"
            : !recall.note().isEmpty() ? "degraded" : weak ? "weak" : "no_match";
        return new Result(List.of(), message, false, status);
    }

    private Result result(List<Ranked> hits, String note, boolean reranked) {
        String summary = "命中 " + hits.size() + " 段（" + (reranked ? "rerank" : "本地融合") + "）";
        String status = !note.isEmpty() ? "degraded"
            : reranked && hits.stream().noneMatch(item -> item.score() >= settings.rerankWeakScore()) ? "weak" : "ok";
        return new Result(new ArrayList<>(hits), joinNote(summary, note), reranked, status);
    }

    private static String joinNote(String first, String next) {
        return first.isEmpty() ? next : next.isEmpty() ? first : first + "；" + next;
    }
}
