package cn.kb.retrieval;

import java.util.List;
import java.util.UUID;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;

@Mapper
interface RetrievalMapper {
    List<RetrievalRepository.Hit> hydrate(@Param("ids") List<Long> ids, @Param("minChars") int minChars);
    List<ChunkIndex.StoredEntry> indexBatch(@Param("after") long after, @Param("limit") int limit);
    long readyChunksCount();
    boolean hasReadyVersion(@Param("id") UUID id, @Param("version") int version);
    void enableIterativeScan();
    List<RetrievalRepository.Hit> vector(@Param("vector") String vector, @Param("scope") List<UUID> scope,
                                         @Param("minChars") int minChars, @Param("limit") int limit);
    List<RetrievalRepository.Hit> followUp(@Param("id") UUID id, @Param("lower") int lower,
                                           @Param("upper") int upper, @Param("minChars") int minChars);
}
