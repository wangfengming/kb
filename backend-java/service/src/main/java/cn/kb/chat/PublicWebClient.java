package cn.kb.chat;

import cn.kb.common.SingleFlight;
import cn.kb.common.TtlCache;
import jakarta.annotation.PreDestroy;
import java.io.IOException;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.URI;
import java.net.UnknownHostException;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.regex.Pattern;
import org.apache.hc.client5.http.DnsResolver;
import org.apache.hc.client5.http.classic.methods.HttpGet;
import org.apache.hc.client5.http.config.ConnectionConfig;
import org.apache.hc.client5.http.config.RequestConfig;
import org.apache.hc.client5.http.impl.classic.CloseableHttpClient;
import org.apache.hc.client5.http.impl.classic.HttpClients;
import org.apache.hc.client5.http.impl.io.PoolingHttpClientConnectionManagerBuilder;
import org.apache.hc.core5.http.ContentType;
import org.apache.hc.core5.util.Timeout;
import org.jsoup.Jsoup;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
final class PublicWebClient {
    private static final int MAX_BYTES = 2 * 1024 * 1024;
    private static final Pattern URL = Pattern.compile("https?://[^\\s<>\"'「」《》]+", Pattern.CASE_INSENSITIVE);

    @FunctionalInterface
    interface PageFetcher {
        Page fetchRaw(String url);
    }

    private final CloseableHttpClient http;
    private final PageFetcher fetcher;
    private final boolean cacheEnabled;
    private final SingleFlight<String, Page> pageFlight;

    @Autowired
    PublicWebClient(@Value("${WEB_CACHE_TTL_S:900}") double cacheTtlSeconds) {
        this(defaultHttp(), null, cacheTtlSeconds);
    }

    /** 测试用：注入页面加载器并独立控制缓存 TTL。 */
    PublicWebClient(PageFetcher fetcher, double cacheTtlSeconds) {
        this(null, fetcher, cacheTtlSeconds);
    }

    private PublicWebClient(CloseableHttpClient http, PageFetcher fetcher, double cacheTtlSeconds) {
        this.http = http;
        this.fetcher = fetcher != null ? fetcher : this::fetchUncached;
        this.cacheEnabled = cacheTtlSeconds > 0;
        this.pageFlight = new SingleFlight<>(new TtlCache<>(cacheTtlSeconds, 64));
    }

    private static CloseableHttpClient defaultHttp() {
        // 连接管理器直接使用已校验的地址，避免预检与实际连接之间重新解析。
        var connections = PoolingHttpClientConnectionManagerBuilder.create().setDnsResolver(new PublicDns())
            .setDefaultConnectionConfig(ConnectionConfig.custom().setConnectTimeout(Timeout.ofSeconds(8))
                .setSocketTimeout(Timeout.ofSeconds(8)).build()).build();
        return HttpClients.custom().setConnectionManager(connections).disableRedirectHandling().disableAutomaticRetries()
            .setDefaultRequestConfig(RequestConfig.custom().setResponseTimeout(Timeout.ofSeconds(8)).build()).build();
    }

    @PreDestroy
    void shutdown() throws IOException {
        if (http != null) http.close();
    }

    static String extract(String input) {
        var matches = URL.matcher(input);
        if (!matches.find()) return null;
        String value = matches.group();
        while (!value.isEmpty() && trailing(value)) value = value.substring(0, value.length() - 1);
        return value.isEmpty() ? null : value;
    }

    private static boolean trailing(String value) {
        int last = value.charAt(value.length() - 1);
        if (".,;，。；".indexOf(last) >= 0) return true;
        int start = switch (last) {
            case ')' -> '(';
            case '）' -> '（';
            case ']' -> '[';
            default -> 0;
        };
        return start != 0 && value.chars().filter(ch -> ch == start).count() < value.chars().filter(ch -> ch == last).count();
    }

    record Page(String title, String text) {}
    private record Hop(String location, Page page) {}

    /** 读取网页正文；同 URL 在本进程内走 TTL 缓存并合并并发请求。 */
    Page fetch(String url) {
        if (!cacheEnabled) return fetcher.fetchRaw(url);
        return pageFlight.run("page:" + url, () -> fetcher.fetchRaw(url));
    }

    private Page fetchUncached(String url) {
        try {
            URI current = URI.create(url);
            long deadline = System.nanoTime() + java.util.concurrent.TimeUnit.SECONDS.toNanos(20);
            for (int redirects = 0; redirects <= 4; redirects++) {
                if (System.nanoTime() >= deadline) throw new ChatModel.Failure("网页读取超时");
                validate(current);
                URI target = current;
                var request = new HttpGet(target);
                request.setHeader("User-Agent", "Mozilla/5.0 (compatible; kb-reader/1.0)");
                request.setHeader("Accept", "text/html,application/xhtml+xml");
                Hop hop = http.execute(request, reply -> decode(target, reply));
                if (hop.location() == null) return hop.page();
                current = current.resolve(hop.location());
            }
            throw new ChatModel.Failure("重定向次数过多");
        } catch (UnknownHostException error) {
            throw new ChatModel.Failure("域名无法解析或未指向公网地址");
        } catch (IllegalArgumentException error) {
            throw new ChatModel.Failure("链接格式不合法");
        } catch (IOException error) {
            throw new ChatModel.Failure("网页读取失败");
        }
    }

    private static void validate(URI uri) throws UnknownHostException {
        String host = uri.getHost();
        String scheme = uri.getScheme();
        if (host == null || scheme == null || !("http".equalsIgnoreCase(scheme) || "https".equalsIgnoreCase(scheme))) {
            throw new ChatModel.Failure("只支持 http/https 链接");
        }
        if (uri.getRawUserInfo() != null) throw new ChatModel.Failure("链接不能包含用户名或密码");
        int port = uri.getPort();
        if (port != -1 && port != 80 && port != 443) throw new ChatModel.Failure("只支持 80/443 端口");
        new PublicDns().resolve(host);
    }

    private Hop decode(URI target, org.apache.hc.core5.http.ClassicHttpResponse reply) throws IOException {
        int status = reply.getCode();
        if (status >= 300 && status < 400) {
            var location = reply.getFirstHeader("Location");
            if (location == null) throw new ChatModel.Failure("重定向缺少 Location");
            return new Hop(location.getValue(), null);
        }
        if (status >= 400) throw new ChatModel.Failure("网页返回 " + status);
        var entity = reply.getEntity();
        if (entity == null) return new Hop(null, new Page(target.toString(), ""));
        try (var input = entity.getContent()) {
            byte[] bytes = input.readNBytes(MAX_BYTES + 1);
            if (bytes.length > MAX_BYTES) throw new ChatModel.Failure("网页内容超过 2MB，暂不支持");
            var type = ContentType.parseLenient(entity.getContentType());
            String text = new String(bytes, type == null || type.getCharset() == null ? StandardCharsets.UTF_8 : type.getCharset());
            return new Hop(null, page(target, type, text));
        }
    }

    private Page page(URI target, ContentType type, String text) {
        if (type != null && (type.getMimeType().contains("html") || type.getMimeType().contains("xml"))) {
            var doc = Jsoup.parse(text);
            doc.select("script,style,noscript,svg,iframe").remove();
            String title = doc.title().isEmpty() ? target.toString() : Prompts.clip(doc.title(), 200);
            return new Page(title, Prompts.clip(doc.body().wholeText().strip(), 6000));
        }
        return new Page(target.toString(), Prompts.clip(text, 6000));
    }

    private static final class PublicDns implements DnsResolver {
        @Override
        public InetAddress[] resolve(String host) throws UnknownHostException {
            InetAddress[] addresses = InetAddress.getAllByName(host);
            if (addresses.length == 0) throw new UnknownHostException(host);
            if (Arrays.stream(addresses).anyMatch(address -> !global(address))) {
                throw new ChatModel.Failure("出于安全考虑，不能读取内网地址");
            }
            return addresses;
        }

        @Override
        public String resolveCanonicalHostname(String host) {
            return host;
        }
    }

    static boolean global(InetAddress address) {
        byte[] bytes = address.getAddress();
        int a = bytes[0] & 255;
        int b = bytes[1] & 255;
        int c = bytes[2] & 255;
        if (address instanceof Inet4Address) {
            return a != 0 && a != 10 && a != 127 && a < 224 && !(a == 100 && b >= 64 && b < 128)
                && !(a == 169 && b == 254) && !(a == 172 && b >= 16 && b < 32)
                && !(a == 192 && (b == 168 || (b == 0 && (c == 0 || c == 2)) || (b == 88 && c == 99)))
                && !(a == 198 && (b == 18 || b == 19 || (b == 51 && c == 100))) && !(a == 203 && b == 0 && c == 113);
        }
        int d = bytes[3] & 255;
        return (a & 0xe0) == 0x20 && !(a == 0x20 && b == 0x01 && ((c == 0x0d && d == 0xb8) || c <= 1))
            && !(a == 0x20 && b == 0x02) && !(a == 0x3f && b == 0xff);
    }
}
