package cn.kb.retrieval;

import cn.kb.common.SearchSettings;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.stream.Collectors;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.annotation.Transactional;

@Repository
public class RetrievalRepository {
    private final RetrievalMapper retrieval;
    private final SearchSettings settings;

    public RetrievalRepository(RetrievalMapper retrieval, SearchSettings settings) {
        this.retrieval = retrieval;
        this.settings = settings;
    }

    public record Hit(long id, UUID docId, String docName, Integer page, String heading, String text,
                      String parent, int ord, double similarity) {}

    List<Hit> hydrate(List<Long> ids) {
        if (ids.isEmpty()) return List.of();
        Map<Long, Hit> hits = retrieval.hydrate(ids, settings.minChars()).stream()
            .collect(Collectors.toMap(Hit::id, hit -> hit));
        return ids.stream().filter(hits::containsKey).map(hits::get).toList();
    }

    @Transactional(readOnly = true)
    public List<Hit> vector(String vector, List<UUID> scope) {
        if (scope != null && scope.isEmpty()) return List.of();
        retrieval.enableIterativeScan();
        return retrieval.vector(vector, scope, settings.minChars(), settings.embeddingTopK());
    }

    List<Hit> followUp(UUID id, int lower, int upper) {
        return retrieval.followUp(id, lower, upper, settings.minChars());
    }
}
