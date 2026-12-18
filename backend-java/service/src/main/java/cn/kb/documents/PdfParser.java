package cn.kb.documents;

import cn.kb.documents.DocumentParser.Block;
import cn.kb.documents.DocumentParser.ParseFailure;
import cn.kb.documents.DocumentParser.Parsed;
import java.io.IOException;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import org.apache.pdfbox.Loader;
import org.apache.pdfbox.pdmodel.PDDocument;
import org.apache.pdfbox.pdmodel.common.PDRectangle;
import org.apache.pdfbox.pdmodel.encryption.InvalidPasswordException;
import org.apache.pdfbox.rendering.ImageType;
import org.apache.pdfbox.rendering.PDFRenderer;
import org.apache.pdfbox.text.PDFTextStripper;
import org.springframework.beans.factory.annotation.Value;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;

@Component
final class PdfParser {
    private static final Logger LOG = LoggerFactory.getLogger(PdfParser.class);
    private static final int MIN_TEXT = 20;
    private final PdfOcr ocr;
    private final DoclingPdf docling;
    private final boolean useDocling;

    PdfParser(PdfOcr ocr, DoclingPdf docling, @Value("${PDF_PARSER:pdfbox}") String parser) {
        this.ocr = ocr;
        this.docling = docling;
        this.useDocling = "docling".equalsIgnoreCase(parser);
    }

    Parsed parse(Path path) throws IOException {
        try (var pdf = Loader.loadPDF(path.toFile())) {
            if (pdf.isEncrypted()) throw encrypted();
            int pages = pdf.getNumberOfPages();
            if (useDocling) return docling.parse(path, pages);
            var reader = new PDFTextStripper();
            reader.setSortByPosition(true);
            var renderer = new PDFRenderer(pdf);
            long deadline = System.nanoTime() + Duration.ofSeconds(parseSeconds(pages)).toNanos();
            var blocks = new ArrayList<Block>();
            int ocrPages = 0;
            for (int page = 1; page <= pages; page++) {
                var result = page(pdf, reader, renderer, page, deadline);
                if (result.stream().anyMatch(Block::ocr)) ocrPages++;
                blocks.addAll(result);
            }
            if (blocks.isEmpty()) {
                throw new ParseFailure(ocr.enabled() ? "PDF 没有文字层，OCR 未识别出文本" : "PDF 没有文字层，OCR 已关闭");
            }
            return new Parsed(blocks, pages, ocrPages);
        } catch (InvalidPasswordException error) {
            throw encrypted();
        }
    }

    static long parseSeconds(int pages) { return Math.min(1800, 180 + 5L * pages); }

    private List<Block> page(PDDocument pdf, PDFTextStripper reader, PDFRenderer renderer, int page, long deadline) throws IOException {
        reader.setStartPage(page);
        reader.setEndPage(page);
        List<String> text = PdfParagraphs.merge(reader.getText(pdf));
        if (ocr.enabled() && text.stream().mapToInt(line -> line.codePointCount(0, line.length())).sum() < MIN_TEXT) {
            var recognized = recognize(renderer, pdf.getPage(page - 1).getCropBox(), page, deadline);
            if (!recognized.isEmpty()) return blocks(recognized, page, true);
        }
        return blocks(text, page, false);
    }

    private List<String> recognize(PDFRenderer renderer, PDRectangle bounds, int page, long deadline) throws IOException {
        long budget = Math.min(Duration.ofSeconds(45).toNanos(), deadline - System.nanoTime());
        if (budget <= 0) throw new ParseFailure("PDF 的 OCR 处理超时");
        float maxEdge = Math.max(bounds.getWidth(), bounds.getHeight());
        // 限制单页渲染尺寸，防止异常 PDF 的页框耗尽堆内存。
        float scale = Math.min(2f, 3200f / Math.max(1f, maxEdge));
        try {
            var image = renderer.renderImage(page - 1, scale, ImageType.RGB);
            return PdfParagraphs.merge(ocr.recognize(image, Duration.ofNanos(budget)));
        } catch (IOException error) {
            if (Thread.currentThread().isInterrupted()) throw error;
            LOG.warn("PDF 第 {} 页 OCR 失败，原因={}", page, error.getMessage());
            return List.of();
        }
    }

    private List<Block> blocks(List<String> texts, int page, boolean recognized) {
        return texts.stream().map(text -> new Block("text", text, page, 0, recognized)).toList();
    }

    private ParseFailure encrypted() {
        return new ParseFailure("PDF 已加密，请去掉密码后再上传");
    }
}
