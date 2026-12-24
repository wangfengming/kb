package cn.kb.documents;

import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class CapabilityProbeTest {
    @Test
    void disabledOcrIsNotDegraded() {
        var probe = new CapabilityProbe(false, "tesseract", "pdfbox", "/nonexistent/python");
        var ocr = probe.inspect().get(0);
        assertFalse(ocr.degraded());
        assertEquals("已关闭", ocr.status());
    }

    @Test
    void missingTesseractIsDegraded() {
        var probe = new CapabilityProbe(true, "tesseract", "pdfbox", "/nonexistent/python");
        var ocr = probe.inspect().get(0);
        assertEquals(ocr.degraded(), ocr.status().contains("未安装"));
    }

    @Test
    void doclingReportsMissingInterpreter() {
        var probe = new CapabilityProbe(false, "tesseract", "docling", "/nonexistent/python");
        var docling = probe.inspect().get(1);
        assertTrue(docling.degraded());
        assertTrue(docling.status().contains("缺少解释器"));
    }

    @Test
    void doclingReportsExecutableInterpreter() throws Exception {
        Path executable = Files.createTempFile("python-stub", ".sh");
        Files.setPosixFilePermissions(executable, java.nio.file.attribute.PosixFilePermissions.fromString("rwxr-xr-x"));
        try {
            var probe = new CapabilityProbe(false, "tesseract", "docling", executable.toString());
            var docling = probe.inspect().get(1);
            assertFalse(docling.degraded());
            assertEquals("可用", docling.status());
        } finally {
            Files.deleteIfExists(executable);
        }
    }
}
