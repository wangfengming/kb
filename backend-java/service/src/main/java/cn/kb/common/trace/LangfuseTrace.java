package cn.kb.common.trace;

import com.fasterxml.jackson.databind.ObjectMapper;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.common.Attributes;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.StatusCode;
import io.opentelemetry.api.trace.Tracer;
import io.opentelemetry.context.Context;
import io.opentelemetry.context.ContextKey;
import io.opentelemetry.context.Scope;
import io.opentelemetry.exporter.otlp.http.trace.OtlpHttpSpanExporter;
import io.opentelemetry.sdk.resources.Resource;
import io.opentelemetry.sdk.trace.SdkTracerProvider;
import io.opentelemetry.sdk.trace.export.BatchSpanProcessor;
import io.opentelemetry.sdk.trace.samplers.Sampler;
import jakarta.annotation.PreDestroy;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.Base64;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.core.env.Environment;
import org.springframework.stereotype.Component;

@Component
public final class LangfuseTrace {
    private static final Logger LOG = LoggerFactory.getLogger(LangfuseTrace.class);
    private static final ContextKey<String> SESSION = ContextKey.named("kb.langfuse.session");
    private final TraceSettings settings;
    private final TraceRedaction redact;
    private final SdkTracerProvider provider;
    private final Tracer tracer;

    public LangfuseTrace(TraceSettings settings, Environment environment, ObjectMapper json) {
        this.settings = settings;
        redact = new TraceRedaction(json, settings);
        provider = configure(settings, environment);
        tracer = provider == null ? null : provider.get("kb-java");
    }

    private static SdkTracerProvider configure(TraceSettings config, Environment environment) {
        if (!config.enabled() || config.publicKey().isBlank() || config.secretKey().isBlank()
            || environment.matchesProfiles("eval", "test")) return null;
        try {
            String keyPair = config.publicKey() + ":" + config.secretKey();
            String credentials = Base64.getEncoder().encodeToString(keyPair.getBytes(StandardCharsets.UTF_8));
            var exporter = OtlpHttpSpanExporter.builder()
                .setEndpoint(config.host().replaceFirst("/+$", "") + "/api/public/otel/v1/traces")
                .addHeader("Authorization", "Basic " + credentials)
                .setTimeout(Duration.ofSeconds(config.timeoutSeconds())).build();
            return SdkTracerProvider.builder()
                .setResource(Resource.getDefault().merge(Resource.create(Attributes.of(
                    AttributeKey.stringKey("service.name"), config.service()))))
                .setSampler(Sampler.parentBased(Sampler.traceIdRatioBased(config.sampleRate())))
                .addSpanProcessor(BatchSpanProcessor.builder(exporter).build()).build();
        } catch (RuntimeException error) {
            LOG.warn("Langfuse 初始化失败 类型={}", error.getClass().getSimpleName());
            return null;
        }
    }

    public Observation turn(String name, UUID session, String question, String webMode) {
        var observation = start(name, "span", Context.current().with(SESSION, session.toString()));
        if (!observation.recording()) return observation;
        String title = question.strip().replaceAll("\\s+", " ");
        title = redact.text(title);
        title = title.substring(0, title.offsetByCodePoints(0, Math.min(80, title.codePointCount(0, title.length()))));
        observation.attribute("langfuse.trace.name", title);
        observation.span.setAttribute(AttributeKey.stringArrayKey("langfuse.trace.tags"), List.of("chat", webMode));
        observation.input(Map.of("message", question));
        return observation;
    }

    public Observation current() {
        Span span = Span.current();
        return tracer == null || !span.isRecording() ? Observation.NOOP : new Observation(span, null, redact);
    }

    public Observation span(String name) { return start(name, "span"); }
    public Observation tool(String name) { return start(name, "tool"); }
    public Observation embedding(String name) { return start(name, "embedding"); }
    public Observation retriever(String name) { return start(name, "retriever"); }

    public Observation generation(String name, String model) {
        var observation = start(name, "generation");
        observation.attribute("langfuse.observation.model.name", model);
        return observation;
    }

    private Observation start(String name, String type) {
        return start(name, type, Context.current());
    }

    private Observation start(String name, String type, Context parent) {
        if (tracer == null) return Observation.NOOP;
        Span span = tracer.spanBuilder(name).setParent(parent).startSpan();
        var observation = new Observation(span, parent.with(span).makeCurrent(), redact);
        observation.attribute("langfuse.observation.type", type);
        String session = parent.get(SESSION);
        if (session != null) observation.attribute("session.id", session);
        observation.attribute("langfuse.environment", settings.environment());
        if (!settings.release().isBlank()) observation.attribute("langfuse.release", settings.release());
        return observation;
    }

    @PreDestroy
    void shutdown() {
        if (provider != null) provider.close();
    }

    public static final class Observation implements AutoCloseable {
        private static final Observation NOOP = new Observation(Span.getInvalid(), null, null);
        private final Span span;
        private final Scope scope;
        private final TraceRedaction redact;

        private Observation(Span span, Scope scope, TraceRedaction redact) {
            this.span = span;
            this.scope = scope;
            this.redact = redact;
        }

        public boolean recording() { return span.isRecording(); }

        private void attribute(String key, String value) {
            if (recording()) span.setAttribute(key, value);
        }

        public void route(String route) {
            attribute("langfuse.observation.metadata.route", route);
            attribute("langfuse.trace.metadata.route", route);
        }

        public void input(Object value) {
            if (recording()) attribute("langfuse.observation.input", redact.payload(value));
        }

        public void output(Object value) {
            if (recording()) attribute("langfuse.observation.output", redact.payload(value));
        }

        public void usage(long input, long output, long hit, long miss) {
            if (recording()) attribute("langfuse.observation.usage_details", redact.payload(Map.of(
                "input", miss, "input_cache_read", hit, "output", output, "total", input + output)));
        }

        public void failure(String reason) {
            if (!recording()) return;
            span.setStatus(StatusCode.ERROR);
            attribute("langfuse.observation.level", "ERROR");
            attribute("langfuse.observation.status_message", redact.text(reason));
        }

        @Override
        public void close() {
            if (scope != null) {
                scope.close();
                span.end();
            }
        }
    }
}
