package cn.kb.common.trace;

import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties("kb.trace")
public record TraceSettings(boolean enabled, String host, String publicKey, String secretKey,
                            String service, String environment, String release, double sampleRate,
                            long timeoutSeconds, int maxChars, String extraTerms) {}
