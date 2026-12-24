package cn.kb.common;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class SingleFlightTest {
    @Test
    void coalescesConcurrentMisses() throws Exception {
        var flight = new SingleFlight<String, String>(new TtlCache<>(60, 8));
        var calls = new AtomicInteger();
        var started = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        var results = new String[2];
        Thread first = new Thread(() -> results[0] = flight.run("q", () -> {
            calls.incrementAndGet();
            started.countDown();
            await(release);
            return "v";
        }));
        first.start();
        assertTrue(started.await(2, TimeUnit.SECONDS));
        Thread second = new Thread(() -> results[1] = flight.run("q", () -> {
            calls.incrementAndGet();
            return "other";
        }));
        second.start();
        waitUntil(() -> flight.inflight() == 1 && second.getState() == Thread.State.WAITING);
        release.countDown();
        first.join(2000);
        second.join(2000);
        assertEquals(1, calls.get());
        assertEquals("v", results[0]);
        assertEquals("v", results[1]);
        assertEquals(0, flight.inflight());
    }

    @Test
    void failureIsNotCached() {
        var flight = new SingleFlight<String, String>(new TtlCache<>(60, 8));
        assertThrows(IllegalStateException.class, () -> flight.run("q", () -> {
            throw new IllegalStateException("boom");
        }));
        assertEquals("ok", flight.run("q", () -> "ok"));
    }

    @Test
    void clearPreventsInflightWriteBack() throws Exception {
        var cache = new TtlCache<String, String>(60, 8);
        var flight = new SingleFlight<>(cache);
        var started = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        Thread old = new Thread(() -> flight.run("q", () -> {
            started.countDown();
            await(release);
            return "stale";
        }));
        old.start();
        assertTrue(started.await(2, TimeUnit.SECONDS));
        flight.clear();
        assertEquals("fresh", flight.run("q", () -> "fresh"));
        release.countDown();
        old.join(2000);
        assertEquals("fresh", cache.get("q"));
        assertEquals(0, flight.inflight());
    }

    private static void await(CountDownLatch latch) {
        try {
            latch.await(5, TimeUnit.SECONDS);
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
        }
    }

    private static void waitUntil(java.util.function.BooleanSupplier condition) throws InterruptedException {
        for (int i = 0; i < 200 && !condition.getAsBoolean(); i++) Thread.sleep(10);
    }
}
