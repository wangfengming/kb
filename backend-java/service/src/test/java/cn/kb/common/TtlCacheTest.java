package cn.kb.common;

import java.util.concurrent.atomic.AtomicLong;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;

class TtlCacheTest {
    @Test
    void expiresByClock() {
        var now = new AtomicLong();
        var cache = new TtlCache<String, String>(10, 8, now::get);
        cache.put("a", "1");
        assertEquals("1", cache.get("a"));
        now.set(10_000_000_000L);
        assertNull(cache.get("a"));
    }

    @Test
    void evictsLeastRecentlyUsed() {
        var cache = new TtlCache<String, String>(60, 2);
        cache.put("a", "1");
        cache.put("b", "2");
        assertEquals("1", cache.get("a"));
        cache.put("c", "3");
        assertNull(cache.get("b"));
        assertEquals("1", cache.get("a"));
        assertEquals("3", cache.get("c"));
    }

    @Test
    void disabledWhenTtlIsZero() {
        var cache = new TtlCache<String, String>(0, 8);
        cache.put("a", "1");
        assertNull(cache.get("a"));
    }
}
