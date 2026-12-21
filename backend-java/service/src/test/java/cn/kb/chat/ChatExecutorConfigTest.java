package cn.kb.chat;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.springframework.core.task.AsyncTaskExecutor;
import org.springframework.core.task.TaskRejectedException;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.web.servlet.config.annotation.AsyncSupportConfigurer;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ChatExecutorConfigTest {
    private final ChatExecutorConfig config = new ChatExecutorConfig();

    @Test
    void backgroundExecutorDropsWhenFull() throws InterruptedException {
        var executor = config.chatBackgroundExecutor(4, 8, 100);
        executor.initialize();
        var release = new CountDownLatch(1);
        var running = new CountDownLatch(4);
        try {
            for (int i = 0; i < 4; i++) executor.execute(() -> block(release, running));
            assertTrue(running.await(5, TimeUnit.SECONDS));
            for (int i = 0; i < 100; i++) executor.execute(() -> {});
            assertEquals(100, executor.getThreadPoolExecutor().getQueue().size());
            assertDoesNotThrow(() -> executor.execute(() -> {}));
        } finally {
            release.countDown();
            executor.shutdown();
        }
    }

    @Test
    void streamExecutorRejectsWhenFull() throws InterruptedException {
        var executor = config.chatStreamExecutor(8, 32, 0);
        executor.initialize();
        var release = new CountDownLatch(1);
        var running = new CountDownLatch(32);
        try {
            for (int i = 0; i < 32; i++) executor.execute(() -> block(release, running));
            assertTrue(running.await(5, TimeUnit.SECONDS));
            assertThrows(TaskRejectedException.class, () -> executor.execute(() -> {}));
        } finally {
            release.countDown();
            executor.shutdown();
        }
    }

    @Test
    void mvcAsyncUsesStreamExecutor() {
        AsyncTaskExecutor executor = config.chatStreamExecutor(8, 32, 0);
        var configurer = new AsyncSupportConfigurer() {
            AsyncTaskExecutor taskExecutor() {
                return getTaskExecutor();
            }
        };
        config.chatAsyncSupportConfigurer(executor).configureAsyncSupport(configurer);
        assertSame(executor, configurer.taskExecutor());
    }

    private static void block(CountDownLatch release, CountDownLatch running) {
        running.countDown();
        try {
            release.await();
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
        }
    }
}
