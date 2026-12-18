package cn.kb.documents;

import java.util.Optional;
import java.util.UUID;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;

@Mapper
interface IngestMapper {
    Optional<IngestRepository.Job> claim(@Param("lease") UUID lease);
    int advance(@Param("job") IngestRepository.Job job, @Param("status") String status, @Param("progress") int progress);
    void deleteChunks(@Param("id") UUID id);
    long insertChunk(@Param("id") UUID id, @Param("chunk") Chunker.Chunk chunk,
                     @Param("tokens") int tokens, @Param("vector") String vector);
    void markReady(@Param("id") UUID id, @Param("markdown") String markdown, @Param("pages") Integer pages,
                   @Param("ocrPages") int ocrPages);
    void markFailed(@Param("job") IngestRepository.Job job, @Param("error") String error);
    void deleteJob(@Param("job") IngestRepository.Job job);
    void retry(@Param("job") IngestRepository.Job job, @Param("delay") int delay);
}
