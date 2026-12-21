package cn.kb.chat;

import java.util.concurrent.RejectedExecutionException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.task.AsyncTaskExecutor;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.web.servlet.config.annotation.AsyncSupportConfigurer;
import org.springframework.web.servlet.config.annotation.WebMvcConfigurer;

/**
 * 会话线程池：流式响应与后台任务分开，避免长连接占满线程后挤掉起名、记忆提取。
 * 两个池都设上限，拒绝时不退化成在请求线程里同步执行。
 */
@Configuration
public class ChatExecutorConfig {
    public static final String CHAT_BACKGROUND_EXECUTOR = "chatBackgroundExecutor";
    public static final String CHAT_STREAM_EXECUTOR = "chatStreamExecutor";
    private static final Logger LOG = LoggerFactory.getLogger(ChatExecutorConfig.class);

    @Bean(name = CHAT_BACKGROUND_EXECUTOR)
    ThreadPoolTaskExecutor chatBackgroundExecutor(
            @Value("${CHAT_BG_CORE:4}") int coreSize,
            @Value("${CHAT_BG_MAX:8}") int maxSize,
            @Value("${CHAT_BG_QUEUE:100}") int queueCapacity) {
        var executor = new ThreadPoolTaskExecutor();
        executor.setCorePoolSize(coreSize);
        executor.setMaxPoolSize(maxSize);
        executor.setQueueCapacity(queueCapacity);
        executor.setThreadNamePrefix("chat-bg-");
        executor.setRejectedExecutionHandler((task, pool) ->
            LOG.warn("chat 后台任务队列已满，丢弃 线程数={} 队列长度={}", pool.getPoolSize(), pool.getQueue().size()));
        return executor;
    }

    @Bean(name = CHAT_STREAM_EXECUTOR)
    ThreadPoolTaskExecutor chatStreamExecutor(
            @Value("${CHAT_STREAM_CORE:8}") int coreSize,
            @Value("${CHAT_STREAM_MAX:32}") int maxSize,
            @Value("${CHAT_STREAM_QUEUE:0}") int queueCapacity) {
        var executor = new ThreadPoolTaskExecutor();
        executor.setCorePoolSize(coreSize);
        executor.setMaxPoolSize(maxSize);
        executor.setQueueCapacity(queueCapacity);
        executor.setThreadNamePrefix("chat-stream-");
        executor.setRejectedExecutionHandler((task, pool) -> {
            LOG.warn("chat 流式并发已满，拒绝 线程数={}", pool.getPoolSize());
            throw new RejectedExecutionException("chat 流式并发已满");
        });
        return executor;
    }

    @Bean
    WebMvcConfigurer chatAsyncSupportConfigurer(@Qualifier(CHAT_STREAM_EXECUTOR) AsyncTaskExecutor executor) {
        return new WebMvcConfigurer() {
            @Override
            public void configureAsyncSupport(AsyncSupportConfigurer configurer) {
                configurer.setTaskExecutor(executor);
            }
        };
    }
}
