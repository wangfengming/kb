package cn.kb.chat;

import java.util.List;
import java.util.UUID;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;

@Mapper
interface ChatMemoryMapper {
    record Memory(String kind, String content) {}

    List<UUID> recall(@Param("vector") String vector, @Param("limit") int limit);
    void touch(@Param("ids") List<UUID> ids);
    void remember(@Param("conversation") UUID conversation, @Param("ids") List<UUID> ids);
    List<Memory> list(@Param("conversation") UUID conversation);
}
