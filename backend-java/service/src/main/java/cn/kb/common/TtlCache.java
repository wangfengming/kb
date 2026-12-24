package cn.kb.common;

import java.util.LinkedHashMap;
import java.util.function.LongSupplier;

/** 进程内 TTL 缓存：按条目上限做 LRU 淘汰，ttlSeconds <= 0 时停用。 */
public final class TtlCache<K, V> {
    private record Entry<V>(V value, long expiresAtNanos) {}

    private final long ttlNanos;
    private final int maxItems;
    private final LongSupplier clock;
    private final LinkedHashMap<K, Entry<V>> entries = new LinkedHashMap<>(16, 0.75f, true);

    public TtlCache(double ttlSeconds, int maxItems) {
        this(ttlSeconds, maxItems, System::nanoTime);
    }

    public TtlCache(double ttlSeconds, int maxItems, LongSupplier clock) {
        this.ttlNanos = Math.max(0, Math.round(ttlSeconds * 1_000_000_000L));
        this.maxItems = Math.max(1, maxItems);
        this.clock = clock;
    }

    public synchronized V get(K key) {
        if (ttlNanos <= 0) return null;
        Entry<V> entry = entries.get(key);
        if (entry == null) return null;
        if (entry.expiresAtNanos() <= clock.getAsLong()) {
            entries.remove(key);
            return null;
        }
        return entry.value();
    }

    public synchronized void put(K key, V value) {
        if (ttlNanos <= 0 || value == null) return;
        entries.put(key, new Entry<>(value, clock.getAsLong() + ttlNanos));
        while (entries.size() > maxItems) {
            var oldest = entries.entrySet().iterator();
            oldest.next();
            oldest.remove();
        }
    }

    public synchronized void clear() {
        entries.clear();
    }

    public synchronized int size() {
        return entries.size();
    }
}
