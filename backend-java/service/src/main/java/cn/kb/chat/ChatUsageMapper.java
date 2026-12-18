package cn.kb.chat;

import java.util.Optional;
import java.util.UUID;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;

@Mapper
interface ChatUsageMapper {
    Optional<ChatUsage.Tokens> find(@Param("id") UUID id);
    void accumulate(@Param("id") UUID id, @Param("tokens") ChatUsage.Tokens tokens);
}
