package cn.kb.chat;

import cn.kb.common.HttpError;
import cn.kb.common.Settings;
import cn.kb.common.trace.LangfuseTrace;
import io.opentelemetry.context.Context;
import cn.kb.chat.ChatUsage.Tokens;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.io.OutputStream;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.task.AsyncTaskExecutor;
import org.springframework.core.task.TaskRejectedException;
import org.springframework.stereotype.Service;

@Service
final class ChatService {
    private static final Logger LOG = LoggerFactory.getLogger(ChatService.class);
    private static final TypeReference<List<Map<String, Object>>> OBJECTS = new TypeReference<>() {};
    private final ConversationRepository conversations;
    private final MessageRepository messages;
    private final ChatUsage usage;
    private final ChatIntent intent;
    private final ChatModel model;
    private final ChatAgent agent;
    private final ChatMemory memory;
    private final ConversationIndex index;
    private final ChatContext context;
    private final MemoryExtraction extraction;
    private final ObjectMapper json;
    private final Settings settings;
    private final AsyncTaskExecutor executor;
    private final String titleModel;
    private final int titleMaxChars;
    private final double titleTimeoutSeconds;
    private final long titleLateWaitMs;
    private final LangfuseTrace trace;

    ChatService(ConversationRepository conversations, MessageRepository messages, ChatUsage usage, ChatIntent intent,
                ChatModel model, ChatAgent agent, ChatMemory memory, ConversationIndex index, ChatContext context, MemoryExtraction extraction, ObjectMapper json, Settings settings,
                @Qualifier(ChatExecutorConfig.CHAT_BACKGROUND_EXECUTOR) AsyncTaskExecutor executor, LangfuseTrace trace,
                @Value("${TITLE_MODEL:deepseek-flash}") String titleModel,
                @Value("${TITLE_MAX_CHARS:16}") int titleMaxChars,
                @Value("${TITLE_TIMEOUT_S:8}") double titleTimeoutSeconds,
                @Value("${TITLE_LATE_WAIT_S:2}") double titleLateWaitSeconds) {
        this.conversations = conversations;
        this.messages = messages;
        this.usage = usage;
        this.intent = intent;
        this.model = model;
        this.agent = agent;
        this.memory = memory;
        this.index = index;
        this.context = context;
        this.extraction = extraction;
        this.json = json;
        this.settings = settings;
        this.executor = executor;
        this.titleModel = titleModel;
        this.titleMaxChars = titleMaxChars;
        this.titleTimeoutSeconds = titleTimeoutSeconds;
        this.titleLateWaitMs = Math.max(0, Math.round(titleLateWaitSeconds * 1000));
        this.trace = trace;
    }

    void check(ChatInput input) {
        if (input.edit() == null) return;
        if (input.conversationId() == null || input.conversationId().isEmpty()) {
            throw new HttpError(400, "编辑提问需要会话 id");
        }
        if (!messages.lastUser(input.uuid()).filter(input.edit()::equals).isPresent()) {
            throw new HttpError(400, "只能编辑最后一条提问");
        }
    }

    void stream(ChatInput input, OutputStream output) throws IOException {
        ChatSse events = new ChatSse(output, json);
        UUID id = input.uuid() == null ? UUID.randomUUID() : input.uuid();
        String name = input.more() == null ? "chat.turn" : "chat.continue";
        try (var observation = trace.turn(name, id, input.message(), input.webMode())) {
            if (input.more() != null) {
                resume(new ChatTurn(id, input), events);
                return;
            }
            boolean created = input.edit() == null && conversations.ensure(id);
            events.send("session", Map.of("conversation_id", id));
            CompletableFuture<String> title = startTitle(id, input.message(), created);
            render(new ChatTurn(id, input), title, events);
        }
    }

    void evaluate(String question, List<UUID> scope, OutputStream output) throws IOException {
        UUID id = UUID.randomUUID();
        conversations.ensure(id);
        try {
            var input = new ChatInput(question, id.toString(), scope, "off", false, null, null);
            var events = new ChatSse(output, json);
            events.send("session", Map.of("conversation_id", id));
            render(new ChatTurn(id, input, true), CompletableFuture.completedFuture(""), events);
        } finally {
            conversations.delete(id);
        }
    }

    private void render(ChatTurn turn, CompletableFuture<String> title, ChatSse events) throws IOException {
        ChatInput input = turn.input;
        try {
            turn.context = context.compact(turn, events);
            var history = messages.history(turn.id, input.edit());
            Long userId = input.edit() == null ? null : writeUser(turn, events);
            choose(turn, history, events);
            trace.current().route(turn.route);
            String memoryContext = turn.evaluation ? "" : recall(turn);
            if (input.edit() == null) userId = writeUser(turn, events);
            if (userId != null && !turn.decision.question().equals(input.message())) {
                messages.updateRewritten(turn.id, userId, turn.decision.question());
            }
            if (!turn.evaluation) extraction.start(turn, history);
            Long superseded = input.regenerate() ? messages.lastAnswer(turn.id).orElse(null) : null;
            events.send("trace", turn.trace.payload());
            events.send("meta", turn.meta());
            agent.answer(turn, history, memoryContext, events);
            if (turn.text.toString().isBlank()) throw new ChatModel.Failure("模型没有生成有效回答，请重试");
            finish(turn, superseded, events);
            complete(turn, title, events);
        } catch (IOException error) {
            saveStopped(turn);
            throw error;
        } catch (ChatModel.Failure | HttpError error) {
            trace.current().failure(error.getMessage());
            if (!turn.settled) messages.accumulate(turn.id, turn.usage);
            events.send("error", Map.of("message", error.getMessage()));
        }
    }

    private void choose(ChatTurn turn, List<Map<String, Object>> history, ChatSse events) throws IOException {
        var decision = intent.rule(turn.input);
        if (decision != null) {
            turn.choose(decision);
            return;
        }
        long start = System.nanoTime();
        var step = turn.trace.add("thinking", "判断意图", "正在识别问题类型…", true, null);
        events.send("trace", turn.trace.payload());
        turn.choose(intent.classify(turn.input, history, turn.context.summary()));
        turn.intentMs = ChatTurn.elapsed(start);
        String detail = String.format(Locale.ROOT, "判为 %s（%.2f）：%s", turn.route,
            turn.decision.confidence(), turn.decision.reason());
        ChatSse.Trace.finish(step, detail, turn.intentMs);
    }

    private String recall(ChatTurn turn) {
        if (intent.greeting(turn.input.message())) return "";
        long started = System.nanoTime();
        try (var observation = trace.span("memory.recall")) {
            var recalled = memory.touch(turn.id, turn.decision.question());
            observation.output(Map.of("count", recalled.count()));
            if (recalled.count() < 0) return "";
            addRecall(turn, recalled.count() == 0 ? "没有可用的记忆" : "召回 " + recalled.count() + " 条记忆", started);
            return recalled.prompt();
        } catch (RuntimeException error) {
            LOG.warn("长期记忆召回失败 类型={}", error.getClass().getSimpleName());
            addRecall(turn, "召回失败，本轮不使用记忆", started);
            return "";
        }
    }

    private void addRecall(ChatTurn turn, String detail, long start) {
        turn.memoryMs = ChatTurn.elapsed(start);
        var step = turn.trace.add("thinking", "回忆长期记忆", detail, false, null);
        ChatSse.Trace.finish(step, detail, turn.memoryMs);
    }

    private Long writeUser(ChatTurn turn, ChatSse events) throws IOException {
        ChatInput input = turn.input;
        if (input.regenerate()) return messages.lastUser(turn.id).orElse(null);
        long id = input.edit() == null ? messages.addUser(turn.id, input.message())
            : messages.edit(turn.id, input.edit(), input.message());
        if (!turn.evaluation) {
            index.syncMessage(turn.id, id);
            if (input.edit() != null) index.removeRange(turn.id, input.edit(), id);
            index.updateTitle(turn.id);
        }
        events.send("user", Map.of("message_id", id));
        return id;
    }

    private void finish(ChatTurn turn, Long superseded, ChatSse events) throws IOException {
        trace.current().route(turn.route);
        trace.current().output(turn.text.toString());
        var generation = turn.trace.add("thinking", "生成回答", null, false, null);
        ChatSse.Trace.finish(generation, null, turn.llmMs);
        events.send("meta", turn.meta());
        EvidenceChecks.citations(turn, turn.text.toString());
        if (turn.memoryTask != null) turn.trace.add("thinking", "长期记忆",
            turn.memoryTask.getNow("后台整理中，完成后可在记忆页查看"), false, null);
        turn.settled = true;
        long messageId = messages.answer(turn.reply(false), superseded);
        if (!turn.evaluation) index.syncMessage(turn.id, messageId);
        if (superseded != null) index.removeMessage(superseded);
        events.send("trace", turn.trace.payload());
        emitUsage(turn.id, events);
    }

    private void complete(ChatTurn turn, CompletableFuture<String> title, ChatSse events) throws IOException {
        String generated = title.getNow("");
        if (!generated.isEmpty()) sendTitle(turn.id, generated, events);
        events.send("done", Map.of("conversation_id", turn.id, "content", turn.text.toString()));
        if (generated.isEmpty() && !title.isDone()) {
            try {
                generated = title.get(titleLateWaitMs, TimeUnit.MILLISECONDS);
                if (!generated.isEmpty()) sendTitle(turn.id, generated, events);
            } catch (java.util.concurrent.TimeoutException | java.util.concurrent.ExecutionException ignored) {
                // 标题任务可以继续落库，客户端下次刷新即可读取。
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
            }
        }
    }

    private void saveStopped(ChatTurn turn) {
        if (turn.settled) return;
        if (turn.text.toString().isBlank()) {
            messages.accumulate(turn.id, turn.usage);
            return;
        }
        long messageId = messages.answer(turn.reply(true), null);
        index.syncMessage(turn.id, messageId);
    }

    private void resume(ChatTurn turn, ChatSse events) throws IOException {
        events.send("session", Map.of("conversation_id", turn.id));
        var partial = messages.partial(turn.id, turn.input.more()).orElse(null);
        if (partial == null) {
            events.send("error", Map.of("message", "这条回答不能继续：它已经不是最后一条，或已被继续过"));
            return;
        }
        turn.context = context.load(turn.id);
        turn.choose(new ChatIntent.Decision(partial.route(), "继续上一条回答", 1, partial.question(), List.of(), false, Tokens.EMPTY));
        if (partial.sources() != null) turn.sources.addAll(json.convertValue(partial.sources(), OBJECTS));
        if (partial.trace() != null && partial.trace().path("steps").isArray()) {
            turn.trace.restore(json.convertValue(partial.trace().path("steps"), OBJECTS));
        }
        resumeStream(turn, partial, events);
    }

    private void resumeStream(ChatTurn turn, MessageRepository.Partial partial, ChatSse events) throws IOException {
        try {
            events.send("meta", turn.meta());
            trace.current().route(turn.route);
            agent.continueReply(turn, messages.history(turn.id, partial.questionId()), partial, events);
            if (turn.text.toString().isBlank()) throw new ChatModel.Failure("没有生成新内容，请重试");
            var step = turn.trace.add("thinking", "续写回答", null, false, null);
            ChatSse.Trace.finish(step, null, turn.llmMs);
            EvidenceChecks.citations(turn, partial.text() + turn.text);
            turn.settled = true;
            if (!append(turn, partial, true)) throw new ChatModel.Failure("这条回答已经被继续过，请刷新后查看");
            events.send("meta", turn.meta());
            events.send("trace", turn.trace.payload());
            emitUsage(turn.id, events);
            trace.current().output(partial.text() + turn.text);
            events.send("done", Map.of("conversation_id", turn.id, "content", partial.text() + turn.text,
                "message_id", partial.id()));
        } catch (IOException error) {
            if (!turn.settled && !turn.text.toString().isBlank()) append(turn, partial, false);
            throw error;
        } catch (ChatModel.Failure error) {
            trace.current().failure(error.getMessage());
            messages.accumulate(turn.id, turn.usage);
            events.send("error", Map.of("message", error.getMessage()));
        }
    }

    private boolean append(ChatTurn turn, MessageRepository.Partial partial, boolean done) {
        turn.trace.settle();
        boolean updated = messages.append(turn.id, partial, new MessageRepository.Continuation(turn.text.toString(),
            turn.trace.payload(), turn.usage, turn.elapsed(), done));
        if (updated) index.syncMessage(turn.id, partial.id());
        return updated;
    }

    private CompletableFuture<String> startTitle(UUID id, String first, boolean created) {
        if (model.stub() || settings.deepseekApiKey().isBlank()) return CompletableFuture.completedFuture("");
        Context parent = Context.current();
        try {
            return CompletableFuture.supplyAsync(() -> {
                try (var scope = parent.makeCurrent(); var observation = trace.span("chat.title")) {
                    String question = created ? first : conversations.firstQuestionIfUntitled(id).orElse("");
                    String result = question.isBlank() ? "" : writeTitle(id, question);
                    observation.output(result);
                    return result;
                }
            }, executor).exceptionally(error -> {
                LOG.warn("加载会话首问失败 类型={}", error.getClass().getSimpleName());
                return "";
            });
        } catch (TaskRejectedException error) {
            LOG.warn("会话起名未调度 id={}", id);
            return CompletableFuture.completedFuture("");
        }
    }

    private String writeTitle(UUID id, String first) {
        try {
            String prompt = Prompts.get("title").replace("{max_chars}", String.valueOf(titleMaxChars))
                .replace("{message}", Prompts.clip(first, 500));
            var reply = model.complete(List.of(ChatIntent.message("user", prompt)), 64, titleModel, false,
                Math.max(1, (int) Math.ceil(titleTimeoutSeconds)));
            messages.accumulate(id, reply.usage());
            String title = reply.content().lines().map(String::strip).filter(line -> !line.isEmpty()).findFirst().orElse("");
            title = title.replaceFirst("^(标题|会话标题)[:：]\\s*", "").replaceAll("^[#*「“\"]+|[」”\"。！!？?]+$", "");
            title = Prompts.clip(title.strip(), titleMaxChars);
            if (title.length() < 2 || !conversations.rename(id, title, true)) return "";
            index.updateTitle(id);
            return title;
        } catch (RuntimeException error) {
            LOG.warn("会话起名失败 原因={}", error instanceof ChatModel.Failure ? error.getMessage() : error.getClass().getSimpleName());
            return "";
        }
    }

    private void emitUsage(UUID id, ChatSse events) throws IOException {
        try {
            events.send("usage", usage.snapshot(id));
        } catch (RuntimeException error) {
            LOG.warn("会话用量读取失败 类型={}", error.getClass().getSimpleName());
        }
    }

    private void sendTitle(UUID id, String title, ChatSse events) throws IOException {
        events.send("title", Map.of("conversation_id", id, "title", title));
    }
}
