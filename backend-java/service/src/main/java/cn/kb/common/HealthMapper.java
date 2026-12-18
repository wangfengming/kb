package cn.kb.common;

import org.apache.ibatis.annotations.Mapper;

@Mapper
interface HealthMapper {
    int checkDatabase();
}
