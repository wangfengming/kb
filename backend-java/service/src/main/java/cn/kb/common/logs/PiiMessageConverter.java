package cn.kb.common.logs;

import ch.qos.logback.classic.pattern.MessageConverter;
import ch.qos.logback.classic.spi.ILoggingEvent;
import cn.kb.common.PiiRedaction;

/** Logback 的 %msg 替代：格式化后的消息先脱敏再输出。 */
public final class PiiMessageConverter extends MessageConverter {
    private static final PiiRedaction REDACTION = PiiRedaction.defaults();

    @Override
    public String convert(ILoggingEvent event) {
        return REDACTION.text(super.convert(event));
    }
}
