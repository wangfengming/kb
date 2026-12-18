package cn.kb.documents;

import cn.kb.common.HttpError;
import java.io.IOException;
import java.nio.file.Path;
import java.util.List;
import org.apache.pdfbox.Loader;
import org.apache.poi.xslf.usermodel.XMLSlideShow;
import org.springframework.stereotype.Component;

@Component
public class DocumentParser {
    private final PdfParser pdf;

    DocumentParser(PdfParser pdf) {
        this.pdf = pdf;
    }

    record Block(String kind, String text, Integer page, int level, boolean ocr) {
        Block(String kind, String text) { this(kind, text, null, 0); }
        Block(String kind, String text, Integer page, int level) { this(kind, text, page, level, false); }
    }

    record Parsed(List<Block> blocks, Integer pages, int ocrPages) {
        Parsed(List<Block> blocks, Integer pages) { this(blocks, pages, 0); }

        String markdown() {
            return String.join("\n\n", blocks.stream().filter(block -> !block.text().isBlank()).map(block -> {
                String text = block.text().strip();
                return switch (block.kind()) {
                    case "heading" -> "#".repeat(Math.max(1, Math.min(block.level(), 4))) + " " + text;
                    case "list" -> "- " + text;
                    case "table" -> text;
                    default -> text.replace("\n", "  \n");
                };
            }).toList());
        }
    }

    void checkPages(Path path, String suffix) {
        Integer pages = pageCount(path, suffix);
        if (pages != null && pages > 300) throw new HttpError(413, "超过 300 页");
    }

    private Integer pageCount(Path path, String suffix) {
        try {
            if (".pdf".equals(suffix)) {
                try (var pdf = Loader.loadPDF(path.toFile())) { return pdf.getNumberOfPages(); }
            }
            if (".pptx".equals(suffix)) {
                try (var input = java.nio.file.Files.newInputStream(path); var slides = new XMLSlideShow(input)) {
                    return slides.getSlides().size();
                }
            }
        } catch (IOException | RuntimeException error) {
            // 坏文件由后台解析记录失败，上传登记接口仍返回 202。
            return null;
        }
        return null;
    }

    Parsed parse(Path path, String name) throws IOException {
        String suffix = DocumentStorage.extension(name);
        Parsed parsed = switch (suffix) {
            case ".pdf" -> pdf.parse(path);
            case ".docx" -> OfficeParser.word(path);
            case ".pptx" -> OfficeParser.slides(path);
            case ".xlsx", ".xlsm" -> OfficeParser.workbook(path);
            default -> new Parsed(TextParser.parse(path, suffix), null);
        };
        if (parsed.blocks().isEmpty()) {
            throw new ParseFailure(".pptx".equals(suffix) ? "PPT 没有解析出文字" : "没有解析出任何文本");
        }
        return parsed;
    }

    static final class ParseFailure extends RuntimeException {
        ParseFailure(String message) { super(message); }
    }
}
