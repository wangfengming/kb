package cn.kb.chat;

import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;

@Mapper
interface MessageMapper {
    record Row(long id, String role, String content, String route, String sources, String trace, String latencyMs,
               OffsetDateTime createdAt, boolean stopped) {}
    record Partial(long id, String content, String route, String sources, String trace, long questionId, String question) {}
    record Answer(MessageRepository.StoredReply reply, String sources, String trace, String timing, String usage) {}
    record IndexMessage(String role, String content) {}
    record IndexedMessage(long id, UUID conversationId, String role, String content) {}
    record HistoryMessage(long id, String title, String role, String content, OffsetDateTime createdAt) {}

    List<Row> page(@Param("id") UUID id, @Param("count") int count, @Param("before") long before);
    List<Map<String, Object>> history(@Param("id") UUID id, @Param("before") long before);
    List<ChatContext.Message> retained(@Param("id") UUID id, @Param("upto") long upto, @Param("before") long before,
                                       @Param("limit") int limit);
    List<String> retainedContent(@Param("id") UUID id, @Param("upto") long upto);
    List<HistoryMessage> findHistory(@Param("ids") List<Long> ids);
    long countForIndex();
    List<IndexedMessage> scanIndexMessages(@Param("after") long after, @Param("limit") int limit);
    Optional<IndexMessage> indexMessage(@Param("id") UUID id, @Param("message") long message);
    long insertUser(@Param("id") UUID id, @Param("text") String text);
    long insertAnswer(Answer answer);
    void updateRewritten(@Param("id") UUID id, @Param("message") long message, @Param("question") String question);
    Optional<Long> lastUser(@Param("id") UUID id);
    Optional<Long> lastAnswer(@Param("id") UUID id);
    void deleteFrom(@Param("id") UUID id, @Param("target") long target);
    void deleteMessage(@Param("id") UUID id, @Param("message") long message);
    Optional<Partial> partial(@Param("id") UUID id, @Param("message") long message);
    int append(@Param("id") UUID id, @Param("original") MessageRepository.Partial original,
               @Param("continuation") MessageRepository.Continuation continuation, @Param("trace") String trace);
}
