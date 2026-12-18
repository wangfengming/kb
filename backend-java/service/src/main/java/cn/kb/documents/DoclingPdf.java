package cn.kb.documents;

import cn.kb.documents.DocumentParser.Block;
import cn.kb.documents.DocumentParser.ParseFailure;
import cn.kb.documents.DocumentParser.Parsed;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.concurrent.TimeUnit;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
final class DoclingPdf {
    private final Path python;
    private final ObjectMapper json;
    private final boolean ocr;

    DoclingPdf(ObjectMapper json,
               @Value("${DOCLING_PYTHON:../backend/.venv/bin/python}") String python,
               @Value("${OCR_ENABLED:true}") boolean ocr) {
        this.python = Path.of(python).toAbsolutePath().normalize();
        this.json = json;
        this.ocr = ocr;
    }

    Parsed parse(Path path, int pages) throws IOException {
        if (!Files.isExecutable(python)) throw new ParseFailure("缺少 Docling 环境，请在 backend 执行 uv sync --extra heavy");
        Path output = Files.createTempFile("kb-docling-", ".json");
        try {
            convert(path, output, PdfParser.parseSeconds(pages));
            if (Files.size(output) == 0) throw new ParseFailure("Docling 未返回解析结果，请检查依赖与模型文件");
            var parsed = json.readValue(output.toFile(), Result.class);
            if (parsed.error() != null) throw new ParseFailure(parsed.error());
            return new Parsed(parsed.blocks(), parsed.pageCount(), parsed.ocrPages());
        } finally {
            Files.deleteIfExists(output);
        }
    }

    private void convert(Path path, Path output, long seconds) throws IOException {
        var builder = new ProcessBuilder(python.toString(), "-m", "kb.common.utils.docling_bridge",
            path.toAbsolutePath().toString(), output.toAbsolutePath().toString())
            .directory(output.toAbsolutePath().getParent().toFile())
            .redirectOutput(ProcessBuilder.Redirect.DISCARD).redirectError(ProcessBuilder.Redirect.DISCARD);
        // 子进程只需要本地解析依赖，不读取 Web 服务工作目录里的配置。
        var environment = builder.environment();
        environment.put("PDF_PARSER", "docling");
        environment.put("OCR_ENABLED", Boolean.toString(ocr));
        environment.keySet().removeIf(name -> name.equals("DEEPSEEK_API_KEY") || name.equals("DASHSCOPE_API_KEY")
            || name.equals("LANGFUSE_PUBLIC_KEY") || name.equals("LANGFUSE_SECRET_KEY"));
        Process process = builder.start();
        try {
            if (!process.waitFor(seconds, TimeUnit.SECONDS)) throw new ParseFailure("Docling 解析超时");
            if (process.exitValue() != 0) throw new ParseFailure("Docling 解析进程退出，请检查依赖与模型文件");
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new IOException("Docling 解析已中断", interrupted);
        } finally {
            if (process.isAlive()) {
                process.descendants().forEach(ProcessHandle::destroyForcibly);
                process.destroyForcibly();
            }
        }
    }

    private record Result(List<Block> blocks, Integer pageCount, int ocrPages, String error) {}
}
