package cn.kb.documents;

import cn.kb.providers.VectorModels;
import cn.kb.common.trace.LangfuseTrace;
import java.util.Map;
import cn.kb.retrieval.ChunkIndex;
import java.io.IOException;
import java.util.List;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.web.client.ResourceAccessException;
import org.springframework.web.client.RestClientResponseException;

@Component
@org.springframework.context.annotation.Profile("!eval")
public class IngestWorker {
    private static final Logger LOG = LoggerFactory.getLogger(IngestWorker.class);
    private final IngestRepository jobs;
    private final DocumentRepository documents;
    private final DocumentStorage files;
    private final DocumentParser parser;
    private final VectorModels vectors;
    private final ChunkIndex index;
    private final LangfuseTrace trace;

    public IngestWorker(IngestRepository jobs, DocumentRepository documents, DocumentStorage files,
                        DocumentParser parser, VectorModels vectors, ChunkIndex index, LangfuseTrace trace) {
        this.jobs = jobs;
        this.documents = documents;
        this.files = files;
        this.parser = parser;
        this.vectors = vectors;
        this.index = index;
        this.trace = trace;
    }

    @Scheduled(fixedDelay = 350)
    public void poll() {
        jobs.claim().ifPresent(this::process);
    }

    private void process(IngestRepository.Job job) {
        try (var observation = trace.span("ingest.document")) {
            observation.input(Map.of("doc_id", job.id(), "attempt", job.attempt()));
            runJob(job, observation);
        }
    }

    private void runJob(IngestRepository.Job job, LangfuseTrace.Observation observation) {
        try {
            if (job.attempt() > 3) {
                jobs.finish(job, "解析任务超时");
                return;
            }
            if (ingest(job)) jobs.finish(job, null);
        } catch (DocumentParser.ParseFailure error) {
            observation.failure(error.getMessage());
            jobs.finish(job, error.getMessage());
        } catch (IOException | RuntimeException error) {
            observation.failure(error.getClass().getSimpleName());
            LOG.warn("文档入库失败 id={} 次数={} 类型={}", job.id(), job.attempt(), error.getClass().getSimpleName());
            if (job.attempt() < 3 && retryable(error)) jobs.retry(job);
            else jobs.finish(job, "入库失败：" + error.getClass().getSimpleName());
        }
    }

    private boolean ingest(IngestRepository.Job job) throws IOException {
        var document = documents.find(job.id());
        if (document.isEmpty() || !jobs.status(job, "parsing", 10)) return false;
        String name = (String) document.get().payload().get("name");
        var parsed = parse(files.path(document.get().key()), name);
        List<Chunker.Chunk> chunks = Chunker.build(parsed.blocks(), name);
        if (chunks.isEmpty()) throw new DocumentParser.ParseFailure("没有解析出可索引的内容");
        if (!jobs.status(job, "embedding", 35)) return false;
        var embedded = vectors.embed(chunks.stream().map(Chunker.Chunk::text).toList(), "document");
        List<ChunkIndex.Entry> entries = jobs.write(job, parsed, chunks, embedded);
        if (entries.isEmpty()) return false;
        try {
            index.replace(job.id(), job.version(), entries);
        } catch (RuntimeException error) {
            // 回表只读取 ready 切片，索引故障时向量召回仍然可用。
            LOG.warn("切片索引写入失败 id={} 类型={}", job.id(), error.getClass().getSimpleName());
        }
        return true;
    }

    private DocumentParser.Parsed parse(java.nio.file.Path file, String name) throws IOException {
        try (var observation = trace.span("ingest.parse")) {
            var parsed = parser.parse(file, name);
            observation.output(Map.of("blocks", parsed.blocks().size(), "ocr_pages", parsed.ocrPages()));
            return parsed;
        }
    }

    private boolean retryable(Exception error) {
        if (error instanceof ResourceAccessException) return true;
        if (error instanceof RestClientResponseException response) {
            return response.getStatusCode().is5xxServerError() || response.getStatusCode().value() == 429;
        }
        return false;
    }
}
