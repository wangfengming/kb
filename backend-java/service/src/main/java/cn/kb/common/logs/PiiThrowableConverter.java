package cn.kb.common.logs;

import ch.qos.logback.classic.pattern.ThrowableProxyConverter;
import ch.qos.logback.classic.spi.ILoggingEvent;
import cn.kb.common.PiiRedaction;

/** Logback 的 %ex 替代：异常栈文本同样走 PII 脱敏。 */
public final class PiiThrowableConverter extends ThrowableProxyConverter {
    private static final PiiRedaction REDACTION = PiiRedaction.defaults();

    @Override
    public String convert(ILoggingEvent event) {
        return REDACTION.text(super.convert(event));
    }
}
