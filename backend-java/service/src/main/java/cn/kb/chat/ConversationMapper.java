package cn.kb.chat;

import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;

@Mapper
interface ConversationMapper {
    record IndexTitle(UUID id, String title, String firstMessage) {}
    record Row(UUID id, String title, long messageCount, OffsetDateTime lastActiveAt) {}

    List<Row> list(@Param("limit") int limit, @Param("empty") boolean empty,
                   @Param("content") boolean content, @Param("pattern") String pattern);
    List<Row> findByIds(@Param("ids") List<UUID> ids);
    int ensure(@Param("id") UUID id);
    int rename(@Param("id") UUID id, @Param("title") String title, @Param("onlyUntitled") boolean onlyUntitled);
    int delete(@Param("id") UUID id);
    Optional<UUID> lock(@Param("id") UUID id);
    Optional<ChatContext.Snapshot> snapshot(@Param("id") UUID id);
    int saveSummary(@Param("id") UUID id, @Param("previous") long previous, @Param("summary") String summary,
                    @Param("upto") long upto);
    Optional<String> firstQuestionIfUntitled(@Param("id") UUID id);
    long countForIndex();
    List<IndexTitle> scanIndexTitles(@Param("after") UUID after, @Param("limit") int limit);
    Optional<Map<String, Object>> indexTitle(@Param("id") UUID id);
}
