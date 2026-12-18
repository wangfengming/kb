package cn.kb.chat;

import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.TreeSet;
import java.util.regex.Pattern;

final class EvidenceChecks {
    private static final Pattern CITATION = Pattern.compile("\\[([0-9]+)\\]");
    private static final Set<String> FAILED = Set.of("degraded", "unavailable");

    private EvidenceChecks() {}

    record Fact(String query, int hits, boolean documentRead, String status, Integer limit) {
        boolean isSearch() {
            return !documentRead && !query.isBlank() && (hits > 0 || !FAILED.contains(status));
        }

        String queryKey() {
            return query.strip().toLowerCase(java.util.Locale.ROOT).replaceAll("(?U)\\s+", " ");
        }

        String key() { return queryKey() + ":" + limit; }
    }

    static boolean hasUsableEvidence(List<Fact> facts) {
        return facts.stream().anyMatch(fact -> fact.hits() > 0 && !"weak".equals(fact.status()));
    }

    static String sufficiency(List<Fact> current, List<Fact> earlier, List<String> plan) {
        if (current.isEmpty()) return null;
        if (current.stream().allMatch(fact -> fact.hits() == 0)) {
            if (current.stream().anyMatch(fact -> FAILED.contains(fact.status()))) {
                return "本轮检索未完整执行，暂无法确认知识库是否有相关资料";
            }
            return current.stream().anyMatch(fact -> "weak".equals(fact.status()))
                ? "本轮候选证据的相关性不足" : "本轮没有命中任何切片";
        }
        if (!hasUsableEvidence(current) && !hasUsableEvidence(earlier)) {
            return "本轮仅命中低相关片段，证据不足";
        }
        var seen = new HashSet<String>();
        earlier.stream().filter(Fact::isSearch).forEach(fact -> seen.add(fact.key()));
        if (current.stream().filter(Fact::isSearch).anyMatch(fact -> !seen.add(fact.key()))) return "同一条查询已经查过";
        return coverage(java.util.stream.Stream.concat(earlier.stream(), current.stream()).toList(), plan);
    }

    private static String coverage(List<Fact> facts, List<String> plan) {
        long issued = facts.stream().filter(Fact::isSearch).map(Fact::queryKey).distinct().count()
            + facts.stream().filter(Fact::documentRead).count();
        int hits = facts.stream().mapToInt(Fact::hits).sum();
        if (issued > 0 && issued < plan.size() && hits < plan.size()) {
            return "计划有 " + plan.size() + " 个子问题，目前只发起 " + issued + " 次检索、拿到 " + hits + " 处证据";
        }
        return null;
    }

    static void citations(ChatTurn turn, String text) {
        int total = turn.sources.size();
        if (total == 0) return;
        var matcher = CITATION.matcher(text);
        var unknown = new TreeSet<Long>();
        var oversized = new TreeSet<String>();
        boolean hasValid = false;
        while (matcher.find()) {
            String value = matcher.group(1).replaceFirst("^0+(?!$)", "");
            if (value.length() > 18) {
                oversized.add(value.substring(0, 18) + "…");
                continue;
            }
            long index = Long.parseLong(value);
            if (index < 1 || index > total) unknown.add(index);
            else hasValid = true;
        }
        note(turn, hasValid, unknown, oversized);
    }

    private static void note(ChatTurn turn, boolean hasValid, Set<Long> unknown, Set<String> oversized) {
        if (!unknown.isEmpty() || !oversized.isEmpty()) {
            String labels = java.util.stream.Stream.concat(unknown.stream().map(Object::toString), oversized.stream())
                .map(value -> "[" + value + "]").collect(java.util.stream.Collectors.joining("、"));
            turn.trace.add("thinking", "引用校验", "回答引用了不存在的编号：" + labels, false, null);
        } else if (!hasValid) {
            turn.trace.add("thinking", "引用校验", "本轮有 " + turn.sources.size() + " 段证据，回答没有标注引用", false, null);
        }
    }
}
