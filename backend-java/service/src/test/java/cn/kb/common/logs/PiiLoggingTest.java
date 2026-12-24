package cn.kb.common.logs;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.LoggerContext;
import ch.qos.logback.classic.PatternLayout;
import ch.qos.logback.core.encoder.LayoutWrappingEncoder;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.CoreConstants;
import ch.qos.logback.core.OutputStreamAppender;
import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.Map;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class PiiLoggingTest {
    @Test
    void redactsMessageAndExceptionStack() {
        var context = new LoggerContext();
        context.setMDCAdapter(new ch.qos.logback.classic.util.LogbackMDCAdapter());
        context.putObject(CoreConstants.PATTERN_RULE_REGISTRY, Map.of(
            "piiMsg", PiiMessageConverter.class.getName(),
            "piiEx", PiiThrowableConverter.class.getName()));
        var layout = new PatternLayout();
        layout.setContext(context);
        layout.setPattern("%piiMsg%n%piiEx");
        layout.start();
        var output = new ByteArrayOutputStream();
        var encoder = new LayoutWrappingEncoder<ILoggingEvent>();
        encoder.setContext(context);
        encoder.setLayout(layout);
        var appender = new OutputStreamAppender<ILoggingEvent>();
        appender.setContext(context);
        appender.setOutputStream(output);
        appender.setEncoder(encoder);
        appender.start();
        var logger = context.getLogger("test");
        logger.setLevel(Level.INFO);
        logger.addAppender(appender);
        logger.info("联系 foo@example.com 手机 13812345678");
        logger.warn("失败", new IllegalStateException("异常里也有 13912345678"));
        String text = output.toString(StandardCharsets.UTF_8);
        assertFalse(text.contains("foo@example.com"));
        assertFalse(text.contains("13812345678"));
        assertFalse(text.contains("13912345678"));
        assertTrue(text.contains("[邮箱]"));
        assertTrue(text.contains("[手机号]"));
    }
}
