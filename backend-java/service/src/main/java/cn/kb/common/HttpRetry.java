package cn.kb.common;

import java.net.SocketTimeoutException;
import java.net.http.HttpTimeoutException;
import java.util.concurrent.TimeoutException;

/** 外部 HTTP 调用的重试与慢请求阈值，语义与 Python providers/http.py 对齐。 */
public final class HttpRetry {
    public static final int DEFAULT_ATTEMPTS = 3;
    public static final long DEFAULT_BASE_DELAY_MS = 500;
    public static final long DEFAULT_MAX_RETRY_AFTER_MS = 10_000;
    public static final long DEFAULT_SLOW_MS = 800;

    @FunctionalInterface
    public interface Pause {
        void pause(long millis);
    }

    private final int attempts;
    private final long baseDelayMs;
    private final long maxRetryAfterMs;
    private final long slowMs;
    private final Pause pause;

    public HttpRetry(int attempts, long baseDelayMs, long maxRetryAfterMs, long slowMs, Pause pause) {
        this.attempts = Math.max(1, attempts);
        this.baseDelayMs = Math.max(0, baseDelayMs);
        this.maxRetryAfterMs = Math.max(0, maxRetryAfterMs);
        this.slowMs = Math.max(0, slowMs);
        this.pause = pause == null ? HttpRetry::sleep : pause;
    }

    /** 生产默认：最多 3 次、退避 0.5s、Retry-After 上限 10s、慢请求 800ms。 */
    public static HttpRetry defaults() {
        return new HttpRetry(DEFAULT_ATTEMPTS, DEFAULT_BASE_DELAY_MS, DEFAULT_MAX_RETRY_AFTER_MS,
            DEFAULT_SLOW_MS, HttpRetry::sleep);
    }

    /** 测试用：不等待、不记录慢请求。 */
    public static HttpRetry immediate() {
        return new HttpRetry(DEFAULT_ATTEMPTS, 0, DEFAULT_MAX_RETRY_AFTER_MS, Long.MAX_VALUE, millis -> {});
    }

    public int attempts() {
        return attempts;
    }

    public boolean isSlow(long elapsedMs) {
        return elapsedMs >= slowMs;
    }

    /** 第 failedAttempt 次失败后的等待毫秒数；429 优先用供应商给的 Retry-After。 */
    public long delayMs(int failedAttempt, Long retryAfterMs) {
        if (retryAfterMs != null && retryAfterMs >= 0) return Math.min(retryAfterMs, maxRetryAfterMs);
        return baseDelayMs * failedAttempt;
    }

    public void waitBeforeRetry(long millis) {
        if (millis <= 0) return;
        pause.pause(millis);
    }

    public static boolean retryableStatus(int status) {
        return status == 429 || status >= 500;
    }

    /** Retry-After 头按秒解析；缺失或非数字返回 null。 */
    public static Long retryAfterMs(String header) {
        if (header == null) return null;
        String value = header.strip();
        if (value.isEmpty() || !value.chars().allMatch(Character::isDigit)) return null;
        try {
            return Long.parseLong(value) * 1000L;
        } catch (NumberFormatException error) {
            return null;
        }
    }

    /** 读超时不重试：超时属于延迟预算，重试会把等待放大。 */
    public static boolean isTimeout(Throwable error) {
        for (Throwable current = error; current != null; current = current.getCause()) {
            if (current instanceof HttpTimeoutException || current instanceof SocketTimeoutException
                || current instanceof TimeoutException) {
                return true;
            }
        }
        return false;
    }

    private static void sleep(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("请求重试被中断", error);
        }
    }
}
