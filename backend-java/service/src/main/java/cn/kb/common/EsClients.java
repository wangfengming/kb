package cn.kb.common;

import java.io.IOException;
import java.time.Duration;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.HttpRequest;
import org.springframework.http.client.ClientHttpRequestExecution;
import org.springframework.http.client.ClientHttpRequestInterceptor;
import org.springframework.http.client.ClientHttpResponse;
import org.springframework.http.client.JdkClientHttpRequestFactory;
import org.springframework.web.client.RestClient;

/** ES 客户端构造：按读写场景配置超时，连接层异常换连接重试一次（超时不重试）。 */
public final class EsClients {
    private static final Logger LOG = LoggerFactory.getLogger(EsClients.class);

    private EsClients() {}

    public static RestClient build(String baseUrl, double timeoutSeconds) {
        var factory = new JdkClientHttpRequestFactory();
        factory.setReadTimeout(Duration.ofMillis(Math.max(1, Math.round(timeoutSeconds * 1000))));
        return RestClient.builder().baseUrl(baseUrl).requestFactory(factory)
            .requestInterceptor(new RetryOnce()).build();
    }

    private static final class RetryOnce implements ClientHttpRequestInterceptor {
        @Override
        public ClientHttpResponse intercept(HttpRequest request, byte[] body, ClientHttpRequestExecution execution)
                throws IOException {
            try {
                return execution.execute(request, body);
            } catch (IOException first) {
                if (HttpRetry.isTimeout(first)) throw first;
                LOG.warn("ES {} {} 连接异常，换一条连接重试：{}", request.getMethod(),
                    request.getURI().getPath(), first.toString());
                return execution.execute(request, body);
            }
        }
    }
}
