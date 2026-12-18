package cn.kb.documents;

import cn.kb.documents.DocumentParser.Block;
import cn.kb.documents.DocumentParser.ParseFailure;
import java.io.IOException;
import java.io.StringReader;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.regex.Pattern;
import org.apache.commons.csv.CSVFormat;
import org.jsoup.Jsoup;
import org.jsoup.parser.Parser;

final class TextParser {
    private TextParser() {}

    static List<Block> parse(Path path, String suffix) throws IOException {
        if (Files.size(path) > 4 * 1024 * 1024) throw new ParseFailure("文本文件超过 4 MB");
        String raw = decode(Files.readAllBytes(path));
        String text = switch (suffix) {
            case ".html", ".htm" -> html(raw);
            case ".md", ".markdown" -> stripComments(raw);
            default -> raw;
        };
        if (text.codePointCount(0, text.length()) > 1_000_000) throw new ParseFailure("文本超过 1000000 字符");
        return switch (suffix) {
            case ".txt" -> Arrays.stream(text.split("(?U)\\n\\s*\\n")).map(String::strip)
                .filter(part -> !part.isEmpty()).map(part -> new Block("text", part)).toList();
            case ".csv" -> csv(text, path);
            default -> markdown(text);
        };
    }

    private static String decode(byte[] bytes) {
        if (bytes.length >= 2 && ((bytes[0] == -1 && bytes[1] == -2) || (bytes[0] == -2 && bytes[1] == -1))) {
            return new String(bytes, StandardCharsets.UTF_16);
        }
        for (Charset encoding : List.of(StandardCharsets.UTF_8, Charset.forName("GB18030"))) {
            try {
                return encoding.newDecoder().decode(ByteBuffer.wrap(bytes)).toString().replaceFirst("^\\uFEFF", "");
            } catch (CharacterCodingException error) {
                // 尝试后续编码，最后保留可解码部分。
            }
        }
        return new String(bytes, StandardCharsets.UTF_8);
    }

    private static String stripComments(String raw) {
        StringBuilder cleaned = new StringBuilder();
        boolean inComment = false;
        String fence = null;
        for (String line : raw.split("(?<=\\n)", -1)) {
            if (fence != null) {
                cleaned.append(line);
                if (line.stripLeading().startsWith(fence)) fence = null;
                continue;
            }
            var result = removeComment(line, inComment);
            cleaned.append(result.text());
            inComment = result.inComment();
            if (!inComment) fence = fence(result.text());
        }
        return cleaned.toString();
    }

    private static CommentLine removeComment(String line, boolean inComment) {
        StringBuilder kept = new StringBuilder();
        int cursor = 0;
        while (cursor < line.length()) {
            int marker = line.indexOf(inComment ? "-->" : "<!--", cursor);
            if (marker < 0) {
                kept.append(inComment ? line.substring(cursor).replaceAll("[^\\r\\n]", "") : line.substring(cursor));
                break;
            }
            if (!inComment) kept.append(line, cursor, marker);
            cursor = marker + (inComment ? 3 : 4);
            inComment = !inComment;
        }
        return new CommentLine(kept.toString(), inComment);
    }

    private record CommentLine(String text, boolean inComment) {}

    private static String fence(String line) {
        String text = line.stripLeading();
        if (text.startsWith("```")) return "```";
        if (text.startsWith("~~~")) return "~~~";
        return null;
    }

    private static List<Block> markdown(String text) {
        Markdown state = new Markdown();
        text.lines().forEach(state::add);
        state.flush();
        return state.blocks;
    }

    private static final class Markdown {
        private static final Pattern HEADING = Pattern.compile("^(#{1,6})\\s+(.+)$");
        private static final Pattern ITEM = Pattern.compile("^\\s*(?:[-*+]|\\d+[.)])\\s+(.+)$");
        private final List<Block> blocks = new ArrayList<>();
        private final List<String> lines = new ArrayList<>();
        private String kind;
        private String delimiter;

        void add(String line) {
            if (delimiter != null) {
                if (line.strip().startsWith(delimiter)) {
                    flush();
                    delimiter = null;
                } else {
                    append("text", line);
                }
                return;
            }
            if ((delimiter = fence(line)) != null || line.isBlank()) {
                flush();
                return;
            }
            var heading = HEADING.matcher(line);
            var item = ITEM.matcher(line);
            if (heading.matches()) {
                flush();
                blocks.add(new Block("heading", cleanInline(heading.group(2)), null, heading.group(1).length()));
            } else if (line.stripLeading().startsWith("|")) {
                append("table", line.strip());
            } else if (item.matches()) {
                flush();
                blocks.add(new Block("list", cleanInline(item.group(1))));
            } else {
                append("text", cleanInline(line));
            }
        }

        void append(String type, String line) {
            if (!type.equals(kind)) flush();
            kind = type;
            lines.add(line);
        }

        void flush() {
            if (!lines.isEmpty()) blocks.add(new Block(kind, String.join("\n", lines)));
            lines.clear();
        }
    }

    private static String cleanInline(String text) {
        return text.replaceAll("!?\\[([^\\]]*)\\]\\([^)]+\\)", "$1").strip();
    }

    private static String html(String raw) {
        var document = Jsoup.parse(raw);
        document.select("script,style,noscript,svg,iframe").remove();
        document.outputSettings().prettyPrint(false);
        String text = document.body().html();
        text = Pattern.compile("(?is)<h([1-6])[^>]*>(.*?)</h\\1>").matcher(text).replaceAll(match ->
            java.util.regex.Matcher.quoteReplacement("\n\n" + "#".repeat(Integer.parseInt(match.group(1))) +
                " " + stripTags(match.group(2)) + "\n\n"));
        text = Pattern.compile("(?is)<tr[^>]*>(.*?)</tr>").matcher(text).replaceAll(match ->
            java.util.regex.Matcher.quoteReplacement("\n| " + htmlCells(match.group(1)) + " |\n"));
        text = text.replaceAll("(?i)</?(p|div|br|li|tr|section|article|header|footer|table|ul|ol)[^>]*>", "\n\n");
        text = stripTags(text).replaceAll("[ \\t\\u00a0]+", " ").replaceAll("\n{3,}", "\n\n");
        String title = document.title();
        return title.isBlank() || text.contains("# " + title) ? text : "# " + title + "\n\n" + text;
    }

    private static String htmlCells(String row) {
        return Pattern.compile("(?is)<t[dh][^>]*>(.*?)</t[dh]>").matcher(row).results()
            .map(cell -> stripTags(cell.group(1))).collect(java.util.stream.Collectors.joining(" | "));
    }

    private static String stripTags(String value) {
        return Parser.unescapeEntities(value.replaceAll("<[^>]+>", ""), false).strip();
    }

    private static List<Block> csv(String text, Path path) throws IOException {
        String filename = path.getFileName().toString();
        List<String> lines = new ArrayList<>(List.of(filename.substring(0, 64)));
        List<String> header = null;
        int count = 0;
        try (var parser = CSVFormat.DEFAULT.parse(new StringReader(text))) {
            for (var row : parser) {
                List<String> cells = row.toList().stream().map(String::strip).toList();
                if (cells.stream().allMatch(String::isEmpty)) continue;
                if (header == null) {
                    header = headers(cells);
                    continue;
                }
                if (++count > 50_000) throw new ParseFailure("CSV 超过 50000 行");
                String line = formatRow(header, cells);
                if (!line.isEmpty()) lines.add(line);
            }
        }
        if (lines.size() < 2) throw new ParseFailure("CSV 没有数据行");
        return List.of(new Block("table", String.join("\n", lines)));
    }

    static List<String> headers(List<String> cells) {
        return java.util.stream.IntStream.range(0, cells.size()).mapToObj(i ->
            cells.get(i).isEmpty() ? "列" + (i + 1) : cells.get(i)).toList();
    }

    static String formatRow(List<String> header, List<String> cells) {
        List<String> fields = new ArrayList<>();
        for (int i = 0; i < Math.min(header.size(), cells.size()); i++) {
            if (!cells.get(i).isEmpty()) fields.add(header.get(i) + ": " + cells.get(i));
        }
        return String.join("; ", fields);
    }
}
