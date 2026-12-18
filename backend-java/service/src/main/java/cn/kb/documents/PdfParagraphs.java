package cn.kb.documents;

import java.util.ArrayList;
import java.util.List;

final class PdfParagraphs {
    private static final String END = "。！？；：.!?;:";
    private static final int SHORT = 12;

    private PdfParagraphs() {}

    static List<String> merge(String raw) {
        List<String> lines = raw.lines().map(line -> line.replaceAll(" {2,}", " ").strip()).toList();
        int longest = lines.stream().mapToInt(PdfParagraphs::length).max().orElse(0);
        var paragraphs = new ArrayList<String>();
        StringBuilder current = new StringBuilder();
        for (String line : lines) {
            append(current, line);
            if (line.isEmpty() || sentenceEnd(line) || length(line) <= SHORT || length(line) < longest * 0.6) {
                flush(paragraphs, current);
            }
        }
        flush(paragraphs, current);
        return groupFields(paragraphs);
    }

    private static void append(StringBuilder current, String line) {
        if (line.isEmpty()) return;
        if (!current.isEmpty() && current.charAt(current.length() - 1) < 128 && line.charAt(0) < 128) {
            current.append(' ');
        }
        current.append(line);
    }

    private static void flush(List<String> paragraphs, StringBuilder current) {
        if (!current.isEmpty()) paragraphs.add(current.toString());
        current.setLength(0);
    }

    private static List<String> groupFields(List<String> paragraphs) {
        List<String> result = new ArrayList<>();
        StringBuilder lines = new StringBuilder();
        for (String part : paragraphs) {
            if (length(part) <= SHORT * 2 && !sentenceEnd(part)) {
                if (!lines.isEmpty()) lines.append('\n');
                lines.append(part);
            } else {
                flush(result, lines);
                result.add(part);
            }
        }
        flush(result, lines);
        return result;
    }

    private static int length(String text) {
        return text.codePointCount(0, text.length());
    }

    private static boolean sentenceEnd(String text) {
        return END.indexOf(text.charAt(text.length() - 1)) >= 0;
    }
}
