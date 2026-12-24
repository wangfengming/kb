package cn.kb.common;

import java.util.Arrays;
import java.util.List;
import java.util.regex.Pattern;

/** 日志、观测与评测共用的结构化 PII 脱敏；不改回答正文。 */
public final class PiiRedaction {
    private record Mask(Pattern pattern, String label) {
        Mask(String pattern, String label) {
            this(Pattern.compile(pattern), label);
        }
    }

    // 身份证、手机号先换掉，后面的长数字规则不会把占位符再切一次。
    private static final List<Mask> MASKS = List.of(
        new Mask("(?<!\\d)\\d{17}[\\dXx](?!\\d)", "[身份证]"),
        new Mask("(?<!\\d)(?:\\+?86[- ]?)?1[3-9]\\d[- ]?\\d{4}[- ]?\\d{4}(?!\\d)", "[手机号]"),
        new Mask("(?<!\\d)0\\d{2,3}[- ]?\\d{7,8}(?!\\d)", "[电话]"),
        new Mask("(?<![A-Za-z0-9])(?:[EeGg]\\d{8}|[Pp]\\d{7})(?![A-Za-z0-9])", "[护照]"),
        new Mask("(?<!\\d)\\d{16,19}(?!\\d)", "[银行卡]"),
        new Mask("[A-Za-z0-9._%+\\-]+@[A-Za-z0-9.\\-]+\\.[A-Za-z]{2,}", "[邮箱]"),
        new Mask("\\b(?:\\d{1,3}\\.){3}\\d{1,3}\\b", "[IP]"));

    private final List<String> terms;

    public PiiRedaction(String extraTerms) {
        this.terms = extraTerms == null ? List.of() : Arrays.stream(extraTerms.split("[,，]")).map(String::strip)
            .filter(term -> term.length() >= 2 && !term.chars().allMatch(Character::isDigit)).toList();
    }

    /** 日志与观测默认使用的脱敏器：额外敏感词来自环境变量。 */
    public static PiiRedaction defaults() {
        String extra = System.getenv("PII_EXTRA_TERMS");
        if (extra == null) extra = System.getProperty("PII_EXTRA_TERMS", "");
        return new PiiRedaction(extra);
    }

    public String text(String value) {
        if (value == null || value.isEmpty()) return value;
        String masked = value;
        for (String term : terms) masked = masked.replace(term, "[敏感词]");
        for (Mask mask : MASKS) masked = mask.pattern().matcher(masked).replaceAll(mask.label());
        return masked;
    }

    /** 截断到 code point 上限；limit <= 0 表示不截断。 */
    public static String clip(String value, int limit) {
        if (value == null || limit <= 0) return value;
        int count = value.codePointCount(0, value.length());
        return count <= limit ? value : value.substring(0, value.offsetByCodePoints(0, limit)) + "…";
    }
}
