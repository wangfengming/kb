package cn.kb.documents;

import java.awt.image.BufferedImage;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.TimeUnit;
import javax.imageio.ImageIO;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.io.ClassPathResource;
import org.springframework.stereotype.Component;

@Component
final class PdfOcr {
    private enum Engine { VISION, TESSERACT }

    private final boolean enabled;
    private final Engine engine;
    private final String languages;

    PdfOcr(@Value("${OCR_ENABLED:true}") boolean enabled, @Value("${OCR_ENGINE:auto}") String engine,
           @Value("${OCR_LANGUAGES:chi_sim+eng}") String languages) {
        this.enabled = enabled;
        this.engine = switch (engine.strip().toLowerCase(Locale.ROOT)) {
            case "auto" -> System.getProperty("os.name").toLowerCase(Locale.ROOT).contains("mac")
                ? Engine.VISION : Engine.TESSERACT;
            case "vision" -> Engine.VISION;
            case "tesseract" -> Engine.TESSERACT;
            default -> throw new IllegalArgumentException("OCR_ENGINE 需为 auto、vision 或 tesseract");
        };
        this.languages = languages;
    }

    boolean enabled() {
        return enabled;
    }

    String recognize(BufferedImage page, Duration timeout) throws IOException {
        Path directory = Files.createTempDirectory("kb-pdf-ocr-");
        Path image = directory.resolve("page.png");
        Path text = directory.resolve("text.txt");
        Path swift = directory.resolve("recognize.swift");
        try {
            if (!ImageIO.write(page, "png", image.toFile())) {
                throw new IOException("无法写入 OCR 页图像");
            }
            run(command(image, swift), text, timeout);
            return Files.readString(text).strip();
        } finally {
            Files.deleteIfExists(text);
            Files.deleteIfExists(swift);
            Files.deleteIfExists(image);
            Files.deleteIfExists(directory);
        }
    }

    private List<String> command(Path image, Path swift) throws IOException {
        if (engine == Engine.TESSERACT) {
            return List.of("tesseract", image.toString(), "stdout", "-l", languages);
        }
        try (var script = new ClassPathResource("ocr/recognize.swift").getInputStream()) {
            Files.copy(script, swift);
        }
        return List.of("/usr/bin/swift", swift.toString(), image.toString());
    }

    private void run(List<String> command, Path output, Duration timeout) throws IOException {
        Process process;
        try {
            process = new ProcessBuilder(command).redirectOutput(output.toFile())
                .redirectError(ProcessBuilder.Redirect.DISCARD).start();
        } catch (IOException error) {
            throw new IOException("无法启动 OCR 引擎 " + engine.name(), error);
        }
        try {
            if (!process.waitFor(Math.max(1, timeout.toMillis()), TimeUnit.MILLISECONDS)) {
                throw new IOException("单页 OCR 超时");
            }
            if (process.exitValue() != 0) {
                throw new IOException("OCR 引擎 " + engine.name() + " 执行失败");
            }
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
            throw new IOException("OCR 已中止", error);
        } finally {
            if (process.isAlive()) process.destroyForcibly();
        }
    }
}
