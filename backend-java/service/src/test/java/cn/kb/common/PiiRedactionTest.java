package cn.kb.common;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;

class PiiRedactionTest {
    @Test
    void masksCommonPii() {
        var redaction = new PiiRedaction("");
        assertEquals("证件 [身份证] 手机 [手机号] 电话 [电话] 护照 [护照] 卡 [银行卡] 邮箱 [邮箱] IP [IP]",
            redaction.text("证件 110101199003071234 手机 +86 138-1234-5678 电话 010-12345678 "
                + "护照 E12345678 卡 6222021234567890123 邮箱 foo@example.com IP 192.168.1.2"));
    }

    @Test
    void replacesConfiguredTermsAndIgnoresPureDigits() {
        var redaction = new PiiRedaction("云杉项目, 12345");
        assertEquals("项目 [敏感词] 数字 12345", redaction.text("项目 云杉项目 数字 12345"));
    }

    @Test
    void clipsByCodePoint() {
        assertEquals("ab…", PiiRedaction.clip("abcd", 2));
        assertEquals("😀…", PiiRedaction.clip("😀😀", 1));
        assertEquals("abcd", PiiRedaction.clip("abcd", 0));
    }
}
