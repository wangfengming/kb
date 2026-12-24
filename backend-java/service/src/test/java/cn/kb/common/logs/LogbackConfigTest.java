package cn.kb.common.logs;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.LoggerContext;
import ch.qos.logback.classic.joran.JoranConfigurator;
import ch.qos.logback.core.status.Status;
import java.io.ByteArrayOutputStream;
import java.io.PrintStream;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class LogbackConfigTest {
    @Test
    void logbackSpringConfigParsesAndRedactsConsoleOutput() throws Exception {
        URL resource = LogbackConfigTest.class.getClassLoader().getResource("logback-spring.xml");
        assertTrue(resource != null, "缺少 logback-spring.xml");
        var context = new LoggerContext();
        context.setMDCAdapter(new ch.qos.logback.classic.util.LogbackMDCAdapter());
        var configurator = new JoranConfigurator();
        configurator.setContext(context);
        var output = new ByteArrayOutputStream();
        PrintStream original = System.out;
        System.setOut(new PrintStream(output, true, StandardCharsets.UTF_8));
        try {
            configurator.doConfigure(resource);
            var logger = context.getLogger("test");
            logger.setLevel(Level.INFO);
            logger.info("联系 foo@example.com 手机 13812345678");
        } finally {
            System.setOut(original);
        }
        assertTrue(context.getStatusManager().getCopyOfStatusList().stream()
            .noneMatch(item -> item.getLevel() == Status.ERROR));
        String text = output.toString(StandardCharsets.UTF_8);
        assertTrue(text.contains("[邮箱]"), "console pattern 未走 piiMsg 转换器：" + text);
        assertTrue(text.contains("[手机号]"));
        assertFalse(text.contains("foo@example.com"));
        assertFalse(text.contains("13812345678"));
    }
}
