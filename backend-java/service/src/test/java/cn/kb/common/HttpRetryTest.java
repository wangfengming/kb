package cn.kb.common;

import java.net.SocketTimeoutException;
import java.util.concurrent.TimeoutException;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

class HttpRetryTest {
    @Test
    void parsesRetryAfterSeconds() {
        assertEquals(3000L, HttpRetry.retryAfterMs(" 3 "));
        assertNull(HttpRetry.retryAfterMs("Wed, 21 Oct 2015 07:28:00 GMT"));
        assertNull(HttpRetry.retryAfterMs(null));
        assertNull(HttpRetry.retryAfterMs(""));
    }

    @Test
    void retriesOnlyRateLimitAndServerErrors() {
        assertTrue(HttpRetry.retryableStatus(429));
        assertTrue(HttpRetry.retryableStatus(500));
        assertTrue(HttpRetry.retryableStatus(503));
        assertFalse(HttpRetry.retryableStatus(400));
        assertFalse(HttpRetry.retryableStatus(401));
    }

    @Test
    void usesProviderDelayWhenPresentAndCapsIt() {
        var retry = new HttpRetry(3, 500, 10_000, 800, millis -> {});
        // 第 1 次失败退避 500ms，第 2 次 1000ms。
        assertEquals(500, retry.delayMs(1, null));
        assertEquals(1000, retry.delayMs(2, null));
        assertEquals(3000, retry.delayMs(1, 3000L));
        assertEquals(10_000, retry.delayMs(1, 60_000L));
    }

    @Test
    void detectsTimeoutInCauseChain() {
        assertTrue(HttpRetry.isTimeout(new RuntimeException(new SocketTimeoutException("slow"))));
        assertTrue(HttpRetry.isTimeout(new TimeoutException("slow")));
        assertFalse(HttpRetry.isTimeout(new IllegalStateException("boom")));
    }
}
