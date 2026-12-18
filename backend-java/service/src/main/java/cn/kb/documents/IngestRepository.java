package cn.kb.documents;

import cn.kb.retrieval.ChunkIndex;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.annotation.Transactional;

@Repository
public class IngestRepository {
    private final IngestMapper ingest;

    public IngestRepository(IngestMapper ingest) {
        this.ingest = ingest;
    }

    record Job(UUID id, int version, int attempt, UUID lease) {}

    Optional<Job> claim() {
        return ingest.claim(UUID.randomUUID());
    }

    boolean status(Job job, String status, int progress) {
        return ingest.advance(job, status, progress) > 0;
    }

    @Transactional
    public List<ChunkIndex.Entry> write(Job job, DocumentParser.Parsed parsed, List<Chunker.Chunk> chunks,
                                        List<String> vectors) {
        if (!status(job, "embedding", 95)) return List.of();
        ingest.deleteChunks(job.id());
        var entries = new ArrayList<ChunkIndex.Entry>();
        for (int i = 0; i < chunks.size(); i++) {
            Chunker.Chunk chunk = chunks.get(i);
            int tokens = chunk.text().codePointCount(0, chunk.text().length()) / 2;
            long id = ingest.insertChunk(job.id(), chunk, tokens, vectors.get(i));
            entries.add(new ChunkIndex.Entry(id, chunk.text()));
        }
        ingest.markReady(job.id(), parsed.markdown(), parsed.pages(), parsed.ocrPages());
        return entries;
    }

    @Transactional
    public void finish(Job job, String failure) {
        if (failure != null) ingest.markFailed(job, failure);
        ingest.deleteJob(job);
    }

    void retry(Job job) {
        ingest.retry(job, 2 * job.attempt());
    }
}
