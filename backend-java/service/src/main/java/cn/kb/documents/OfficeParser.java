package cn.kb.documents;

import cn.kb.documents.DocumentParser.Block;
import cn.kb.documents.DocumentParser.ParseFailure;
import cn.kb.documents.DocumentParser.Parsed;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.stream.IntStream;
import org.apache.poi.sl.usermodel.Placeholder;
import org.apache.poi.ss.usermodel.DataFormatter;
import org.apache.poi.ss.usermodel.Row;
import org.apache.poi.ss.usermodel.WorkbookFactory;
import org.apache.poi.xslf.usermodel.*;
import org.apache.poi.xwpf.usermodel.*;

final class OfficeParser {
    private OfficeParser() {}

    static Parsed word(Path path) throws IOException {
        List<Block> blocks = new ArrayList<>();
        try (var input = Files.newInputStream(path); var doc = new XWPFDocument(input)) {
            for (IBodyElement element : doc.getBodyElements()) {
                if (element instanceof XWPFParagraph paragraph && !paragraph.getText().isBlank()) {
                    blocks.add(wordParagraph(paragraph, doc));
                } else if (element instanceof XWPFTable table && !table.getRows().isEmpty()) {
                    blocks.add(table(table.getRows().stream().map(row -> row.getTableCells().stream()
                        .map(cell -> cell.getText().strip()).toList()).toList(), null));
                }
                if (blocks.size() > 10_000) throw new ParseFailure("超过 10000 个内容块");
            }
        }
        return new Parsed(blocks, null);
    }

    private static Block wordParagraph(XWPFParagraph paragraph, XWPFDocument doc) {
        String id = paragraph.getStyleID();
        XWPFStyle style = doc.getStyles() == null || id == null ? null : doc.getStyles().getStyle(id);
        String name = style == null || style.getName() == null ? "" : style.getName().toLowerCase(Locale.ROOT);
        String level = name.replaceAll("[^0-9]", "");
        String text = paragraph.getText().strip();
        if (name.startsWith("heading") || name.equals("title")) {
            return new Block("heading", text, null, level.isEmpty() ? 1 : Integer.parseInt(level));
        }
        return new Block("text", text);
    }

    static Parsed slides(Path path) throws IOException {
        List<Block> blocks = new ArrayList<>();
        try (var input = Files.newInputStream(path); var doc = new XMLSlideShow(input)) {
            int page = 0;
            for (XSLFSlide slide : doc.getSlides()) appendSlide(blocks, slide, ++page);
            return new Parsed(blocks, page);
        }
    }

    private static void appendSlide(List<Block> blocks, XSLFSlide slide, int page) {
        String title = slide.getTitle();
        if (title != null && !title.isBlank()) blocks.add(new Block("heading", title.strip(), page, 1));
        for (XSLFShape shape : slide.getShapes()) {
            if (shape instanceof XSLFTable table && !table.getRows().isEmpty()) {
                blocks.add(table(table.getRows().stream().map(row -> row.getCells().stream()
                    .map(cell -> cell.getText().strip()).toList()).toList(), page));
            } else if (shape instanceof XSLFTextShape text && text.getTextType() != Placeholder.TITLE
                && text.getTextType() != Placeholder.CENTERED_TITLE) {
                text.getTextParagraphs().stream().map(XSLFTextParagraph::getText).map(String::strip)
                    .filter(line -> !line.isEmpty()).forEach(line -> blocks.add(new Block("text", line, page, 0)));
            }
        }
    }

    private static Block table(List<List<String>> cells, Integer page) {
        List<String> rows = new ArrayList<>();
        for (List<String> row : cells) rows.add("| " + String.join(" | ", row) + " |");
        long columns = rows.get(0).chars().filter(ch -> ch == '|').count() - 1;
        rows.add(1, "|" + "---|".repeat((int) columns));
        return new Block("table", String.join("\n", rows), page, 0);
    }

    static Parsed workbook(Path path) throws IOException {
        try (var book = WorkbookFactory.create(path.toFile(), null, true)) {
            int sheets = book.getNumberOfSheets();
            if (sheets > 20) throw new ParseFailure("超过 20 个 sheet");
            List<Block> blocks = new ArrayList<>();
            for (var sheet : book) {
                List<String> lines = sheetLines(sheet);
                if (lines.size() > 1) blocks.add(new Block("table", String.join("\n", lines)));
            }
            return new Parsed(blocks, sheets);
        }
    }

    private static List<String> sheetLines(org.apache.poi.ss.usermodel.Sheet sheet) {
        List<String> lines = new ArrayList<>(List.of(sheet.getSheetName()));
        Row first = sheet.getRow(0);
        if (first == null || first.getLastCellNum() < 0) return lines;
        DataFormatter format = new DataFormatter(Locale.ROOT);
        format.setUseCachedValuesForFormulaCells(true);
        int width = first.getLastCellNum();
        List<String> headers = TextParser.headers(cells(first, format, width).stream().map(String::strip).toList());
        int count = 0;
        for (Row row : sheet) {
            if (row.getRowNum() == 0 || row.getPhysicalNumberOfCells() == 0) continue;
            if (++count > 50_000) throw new ParseFailure("sheet「" + sheet.getSheetName() + "」超过 50000 行");
            String line = TextParser.formatRow(headers, cells(row, format, width));
            if (!line.isEmpty()) lines.add(line);
        }
        return lines;
    }

    private static List<String> cells(Row row, DataFormatter format, int width) {
        return IntStream.range(0, width).mapToObj(i -> format.formatCellValue(row.getCell(i))).toList();
    }
}
