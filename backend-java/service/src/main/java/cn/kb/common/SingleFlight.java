package cn.kb.common;

import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.function.Supplier;

/** 同键并发未命中合并为一次请求；成功后写缓存，失败不写。 */
public final class SingleFlight<K, V> {
    private final TtlCache<K, V> cache;
    private final Map<K, CompletableFuture<V>> inflight = new HashMap<>();
    // clear 之后旧任务仍可能完成；用代次拦住它们的回写。
    private long generation;

    public SingleFlight(TtlCache<K, V> cache) {
        this.cache = cache;
    }

    public V run(K key, Supplier<V> fetch) {
        V cached = cache.get(key);
        if (cached != null) return cached;
        var mine = new CompletableFuture<V>();
        CompletableFuture<V> existing;
        long startedGeneration;
        synchronized (this) {
            cached = cache.get(key);
            if (cached != null) return cached;
            existing = inflight.putIfAbsent(key, mine);
            startedGeneration = generation;
        }
        if (existing != null) return await(existing);
        try {
            V value = fetch.get();
            synchronized (this) {
                if (startedGeneration == generation) cache.put(key, value);
                inflight.remove(key, mine);
            }
            mine.complete(value);
            return value;
        } catch (RuntimeException | Error error) {
            synchronized (this) {
                inflight.remove(key, mine);
            }
            mine.completeExceptionally(error);
            throw error;
        }
    }

    private static <V> V await(CompletableFuture<V> future) {
        try {
            return future.join();
        } catch (java.util.concurrent.CompletionException error) {
            Throwable cause = error.getCause();
            if (cause instanceof RuntimeException runtime) throw runtime;
            if (cause instanceof Error fatal) throw fatal;
            throw error;
        }
    }

    /** 清空缓存与在途表；已经发出的请求返回给等待者，但不再写回缓存。 */
    public synchronized void clear() {
        generation++;
        cache.clear();
        inflight.clear();
    }

    public synchronized int inflight() {
        return inflight.size();
    }
}
