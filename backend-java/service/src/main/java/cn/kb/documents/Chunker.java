package cn.kb.documents;

import cn.kb.documents.DocumentParser.Block;
import java.util.ArrayList;
import java.util.List;
import java.util.stream.Collectors;

final class Chunker {
    record Chunk(int ord, String heading, Integer page, String text, String parent, boolean ocr) {}

    private Chunker() {}

    static List<Chunk> build(List<Block> blocks, String name) {
        var headings = new ArrayList<Block>();
        var section = new ArrayList<Block>();
        var chunks = new ArrayList<Chunk>();
        for (Block block : blocks) {
            if (!"heading".equals(block.kind())) {
                section.add(block);
                continue;
            }
            append(chunks, name, headings, section);
            section.clear();
            int level = Math.max(1, block.level());
            headings.removeIf(heading -> heading.level() >= level);
            headings.add(new Block(block.kind(), block.text(), block.page(), level, block.ocr()));
        }
        append(chunks, name, headings, section);
        return chunks;
    }

    private static void append(List<Chunk> chunks, String name, List<Block> headings, List<Block> section) {
        String heading = headings.stream().map(block -> block.text().strip()).collect(Collectors.joining(" > "));
        String prefix = "《" + name + "》" + (heading.isEmpty() ? "" : " > " + heading) + "\n";
        List<Block> prose = section.stream().filter(block -> !"table".equals(block.kind())).toList();
        if (!prose.isEmpty()) {
            String text = prose.stream().map(Block::text).collect(Collectors.joining("\n"));
            Integer page = prose.stream().map(Block::page).filter(java.util.Objects::nonNull).findFirst().orElse(null);
            String parent = (prefix + text).codePoints().limit(3000)
                .collect(StringBuilder::new, StringBuilder::appendCodePoint, StringBuilder::append).toString();
            boolean ocr = prose.stream().anyMatch(Block::ocr);
            split(text).forEach(piece -> chunks.add(new Chunk(chunks.size(), heading, page, prefix + piece, parent, ocr)));
        }
        section.stream().filter(block -> "table".equals(block.kind())).forEach(block ->
            splitTable(block.text()).forEach(piece ->
                chunks.add(new Chunk(chunks.size(), heading, block.page(), prefix + piece, null, block.ocr()))));
    }

    private static List<String> split(String value) {
        int[] points = value.strip().codePoints().toArray();
        List<String> pieces = new ArrayList<>();
        int start = 0;
        while (start < points.length) {
            int end = Math.min(start + 800, points.length);
            if (end < points.length) {
                int cut = end - 1;
                while (cut > start + 800 / 3 && "。！？；!?;\n".indexOf(points[cut]) < 0) cut--;
                if (cut > start + 800 / 3) end = cut + 1;
            }
            String part = new String(points, start, end - start).strip();
            if (!part.isEmpty()) pieces.add(part);
            if (end == points.length) break;
            start = end - 80;
        }
        return pieces;
    }

    private static List<String> splitTable(String value) {
        List<String> rows = value.lines().filter(line -> !line.isBlank()).toList();
        if (rows.isEmpty()) return List.of();
        int start = rows.size() > 1 && rows.get(1).replace("|", "").strip().matches("[-: ]*") ? 2 : 1;
        String header = String.join("\n", rows.subList(0, start));
        StringBuilder buffer = new StringBuilder(header);
        List<String> pieces = new ArrayList<>();
        for (String row : rows.subList(start, rows.size())) {
            if (buffer.length() > header.length() && buffer.length() + row.length() > 900) {
                pieces.add(buffer.toString());
                buffer = new StringBuilder(header);
            }
            buffer.append('\n').append(row);
        }
        pieces.add(buffer.toString());
        return pieces;
    }
}
