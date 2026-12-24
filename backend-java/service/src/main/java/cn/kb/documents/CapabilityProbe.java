package cn.kb.documents;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.context.event.EventListener;
import org.springframework.stereotype.Component;

/** 启动时探测可选依赖，把「降级」放进启动日志而不是第一次遇到才暴露。 */
@Component
final class CapabilityProbe {
    private static final Logger LOG = LoggerFactory.getLogger(CapabilityProbe.class);

    record Capability(String name, String status, boolean degraded) {}

    private final boolean ocrEnabled;
    private final String ocrEngine;
    private final String pdfParser;
    private final Path doclingPython;

    CapabilityProbe(@Value("${OCR_ENABLED:true}") boolean ocrEnabled,
                    @Value("${OCR_ENGINE:auto}") String ocrEngine,
                    @Value("${PDF_PARSER:pdfbox}") String pdfParser,
                    @Value("${DOCLING_PYTHON:../backend/.venv/bin/python}") String doclingPython) {
        this.ocrEnabled = ocrEnabled;
        this.ocrEngine = ocrEngine;
        this.pdfParser = pdfParser;
        this.doclingPython = Path.of(doclingPython).toAbsolutePath().normalize();
    }

    @EventListener(ApplicationReadyEvent.class)
    void report() {
        List<Capability> capabilities = inspect();
        String line = capabilities.stream().map(item -> item.name() + " " + item.status())
            .collect(java.util.stream.Collectors.joining("；"));
        if (capabilities.stream().anyMatch(Capability::degraded)) {
            LOG.warn("可选依赖：{}。补装见 docs/并行后端/技术选型", line);
        } else {
            LOG.info("可选依赖：{}", line);
        }
    }

    List<Capability> inspect() {
        return List.of(ocrCapability(), doclingCapability());
    }

    private Capability ocrCapability() {
        if (!ocrEnabled) return new Capability("OCR", "已关闭", false);
        String engine = resolveEngine();
        boolean available = "vision".equals(engine) ? Files.isExecutable(Path.of("/usr/bin/swift")) : hasCommand("tesseract");
        return new Capability("OCR", (available ? engine + " 可用" : engine + " 未安装"), !available);
    }

    private Capability doclingCapability() {
        if (!"docling".equalsIgnoreCase(pdfParser)) return new Capability("Docling", "未启用", false);
        boolean available = Files.isExecutable(doclingPython);
        return new Capability("Docling", available ? "可用" : "缺少解释器 " + doclingPython, !available);
    }

    private String resolveEngine() {
        String mode = ocrEngine == null ? "auto" : ocrEngine.strip().toLowerCase(Locale.ROOT);
        if ("auto".equals(mode)) {
            return System.getProperty("os.name", "").toLowerCase(Locale.ROOT).contains("mac") ? "vision" : "tesseract";
        }
        return mode;
    }

    private static boolean hasCommand(String name) {
        String path = System.getenv("PATH");
        if (path == null) return false;
        List<Path> directories = new ArrayList<>();
        for (String part : path.split(java.io.File.pathSeparator)) if (!part.isBlank()) directories.add(Path.of(part));
        return directories.stream().anyMatch(directory -> Files.isExecutable(directory.resolve(name)));
    }
}
