from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """全部运行参数；本地开发直接读 .env。"""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    database_url: str = "postgresql://postgres@127.0.0.1:5432/kb"
    redis_url: str = "redis://127.0.0.1:6379/0"
    data_dir: Path = Path("var")

    # Redis 连接池：单条命令读超时、每进程连接上限、空闲连接复用前的探活间隔
    redis_socket_timeout_s: float = 5.0
    redis_max_connections: int = 10
    redis_health_check_interval_s: int = 30

    # 单路长度必须明显大于 rrf_k，否则 2/(rrf_k+L-1) > 1/rrf_k，融合退化成交集优先。
    # 100 是社区常见配置，单路第 1 重新压过低排名的交集项。
    embed_top_k: int = 100
    keyword_top_k: int = 100
    # RRF 常数：单路召回长度必须大于它，否则排名信号会被“交集优先”吃掉
    rrf_k: int = 60
    rerank_top_n: int = 30
    retrieval_context_k: int = 4
    retrieval_max_per_doc: int = 3
    # 收尾类问题（最后/结局/后来）按命中位置补读的窗口：块数越多越可能读到收尾，
    # 也越容易把事件后面无关的章节带进来
    retrieval_follow_up_span: int = 8
    retrieval_min_similarity: float = 0.42
    # 低于这个长度的切片多半是解析残渣（页眉、单个字符），不参与召回
    min_retrieval_chars: int = 20
    # 门槛设得过高会让小库里的查询长期跳过重排。
    rerank_min_candidates: int = 5
    rerank_timeout_s: float = 1.5
    # 0.35 会误杀贴着下限的真切片
    rerank_score_floor: float = 0.30
    # 高于 floor 但不到这里的切片只算弱证据：证据头部会提示模型别当已证实
    rerank_weak_score: float = 0.5
    # 关键词检索走 ES（IK 分词）：PG 只存业务数据与向量，两路在应用层做 RRF
    elasticsearch_url: str = "http://127.0.0.1:9200"
    es_index: str = "kb_chunks"
    # 会话标题单独一个索引：与切片正文的字段和重建节奏都不同
    es_conversation_index: str = "kb_conversations"
    # 会话消息索引：给「搜历史会话」用；只做关键词，命中后一律回 PG 取正文
    es_message_index: str = "kb_messages"
    # 历史检索：候选条数与返回上限。单条不再设固定字数上限：
    # 总长放得下就给全文，放不下时短的优先保留、长的均分剩余预算
    history_search_candidates: int = 20
    history_search_top_k: int = 6
    # 历史重排用于挑选返回上限内的高相关消息；模型不可用时保留 BM25 顺序。
    history_rerank_enabled: bool = True
    history_rerank_min_candidates: int = 6
    # 读超时决定一次问答最多等多久；写超时要覆盖 refresh=wait_for，入库在后台重试，可以给宽
    es_search_timeout_s: float = 5.0
    # 消息索引写在请求路径上（提问/回答落库之后）：给短预算，ES 卡住也不能拖着不回答
    es_index_timeout_s: float = 2.0
    es_write_timeout_s: float = 30.0
    # agentic：最多三轮工具轮次，最后一步强制回答
    agent_max_steps: int = 4
    # 多跳：每个子问题至少要有一轮检索，4 轮工具 + 最后回答
    agent_multi_hop_steps: int = 5
    # 单次工具结果的正文预算：一次检索的默认条数要放得下完整切片（切片长度见 chunking），
    # 否则最后几条会被整体截断，模型只看到残句
    tool_max_chars: int = 6000
    # 单条证据的上限要大于一个切片的常见长度，否则命中段的尾部会被切掉
    tool_hit_chars: int = 1000
    # 整篇读取的预算：聚合/通读类问题需要跨切片，不能只给 4 段
    tool_document_chars: int = 6000
    # 长对话滚动摘要：token 高水位触发，一次压到低水位，最近 raw_tail_turns 轮保留原文。
    # 这一对不是模型窗口（模型窗口 1M），是「每轮愿意付多少 prefill」的成本预算：
    # 触发线高一点、压得狠一点，摘要被重写的次数才少，早期细节衰减才慢。
    context_high_watermark_tokens: int = 128000
    context_low_watermark_tokens: int = 16000
    # 工具循环的 prompt 天花板，只管证据截断（_fit_tool_text），不是模型窗口。
    # 高水位之上还要留出工具结果和生成输出的空间。
    context_hard_ceiling_tokens: int = 192000
    context_target_tokens: int = 3000
    summary_raw_tail_turns: int = 2
    summary_min_new_turns: int = 4
    # 一次要压掉高水位到低水位的差（约 112k token），摘要上限跟着放大到 3000 字，
    # 否则压缩比会被拉到 90:1 以上，摘要必然只剩骨架
    summary_max_chars: int = 3000
    # 单次摘要调用的输入上限（token）：按 token 而不是字符，中英文/代码才可比。
    # 要压掉的差值是 112k（128k-16k），这里留一点余量，让低水位而不是预算成为真正的停止条件；
    # 超出就停在预算处，下次触发再压
    summary_input_tokens: int = 120000

    # 长期记忆：跨会话保留用户画像/偏好/关注点，按问题向量召回注入提示词
    memory_enabled: bool = True
    memory_top_k: int = 6
    memory_max_items: int = 200
    memory_extract_max_tokens: int = 400
    # 抽取在后台任务里跑，不影响回答时延，可以给宽
    memory_extract_timeout_s: float = 30.0

    # 上传限制（见文档 §10.2）
    max_file_bytes: int = 100 * 1024 * 1024
    max_pdf_pages: int = 300
    max_pptx_slides: int = 300
    max_excel_rows: int = 50_000
    max_excel_sheets: int = 20
    max_docx_blocks: int = 10_000
    # 纯文本 / Markdown / HTML 没有页的概念，用字符数兜底；CSV 与 Excel 一样按行限制
    max_text_chars: int = 1_000_000
    # 读文本前先看字节数：100MB 的文本不能整读进内存再判断字符数
    max_text_bytes: int = 4 * 1024 * 1024
    max_csv_rows: int = 50_000
    max_queued_tasks: int = 50
    upload_chunk_bytes: int = 1024 * 1024

    # 入库任务预算：区分「任务本来就重」与「某个阶段卡死」。
    # 解析按页数放大预算（docling 1–2s/页，OCR 3–5s/页），超出才判定为卡住；
    # 总预算比 arq 的硬超时少 2 分钟，让任务自己有机会把失败原因写进 PG。
    # 硬超时同时决定 arq:in-progress 的 TTL（+10s）：进程崩溃后最多这么久才被重拾，
    # 2700s 覆盖「300 页 OCR 最坏 25 min + 向量化」并留出余量。
    ingest_job_timeout_s: int = 2700
    ingest_soft_timeout_s: int = 2580
    ingest_max_tries: int = 3
    # 无页概念的格式（Excel/CSV/DOCX）只吃 base；20 sheet × 5 万行的 xlsx 约 100s
    ingest_parse_timeout_base_s: float = 180.0
    ingest_parse_timeout_per_page_s: float = 5.0
    ingest_parse_timeout_max_s: float = 1800.0
    # 关键词索引是派生数据：给独立预算（软超时 + 它仍早于硬超时），超了就等对账，
    # 不拖到 arq 硬超时重跑整篇
    ingest_index_timeout_s: float = 90.0
    # 对账只看 5 分钟没推进过的中间态，避开「刚登记、还没入队」的窗口
    ingest_stale_after_s: int = 300
    # SIGTERM 后等在跑任务收尾的秒数；0 会立刻取消（uvicorn 热重载时丢半截任务）
    worker_job_completion_wait_s: int = 30

    # 模型接入
    embedding_provider: str = "stub"
    embedding_model: str = "text-embedding-v4"
    embedding_dim: int = 1024
    # query 向量进程内复用；TTL 0 关闭缓存，单飞会一并停用
    embed_cache_ttl_s: float = 300.0
    embed_cache_max_items: int = 256
    rerank_provider: str = "stub"
    rerank_model: str = "qwen3-rerank"
    dashscope_api_key: str = ""
    dashscope_base_url: str = "https://dashscope.aliyuncs.com"

    llm_provider: str = "stub"
    llm_model: str = "deepseek-flash"
    llm_classifier_model: str = "deepseek-flash"
    # 会话标题：建会话时留空，侧栏先显示占位词，首轮起名回来再填
    title_model: str = "deepseek-flash"
    title_max_chars: int = 16
    # 起名是后台任务，超时就放弃，标题保持为空（侧栏显示占位词）
    title_timeout_s: float = 8.0
    # done 之后最多再等这么久把迟到的标题补推给前端；超时留给列表刷新
    title_late_wait_s: float = 2.0
    # 生成用温度；分类/抽取固定 0，不跟随这个值
    llm_temperature: float = 0.2
    # 结构化输出要容纳 standalone_question，给太小会在长问题上截断 JSON
    # 多跳计划最多 3 个子问题，300 容易截断 JSON
    llm_intent_max_tokens: int = 500
    # 意图分类是首字前的同步等待，超时要短；供应商挂起时宁可降级也不卡住 SSE
    llm_intent_timeout_s: float = 15.0
    # 生成与摘要的整次请求超时；流式下也用来兜住长时间无分片
    llm_request_timeout_s: float = 60.0
    llm_base_url: str = "https://api.deepseek.com"
    # 兼容网关可能只支持 Chat Completions。
    llm_deferred_tools: bool | None = None
    deepseek_api_key: str = ""

    web_search_enabled: bool = False
    # KB-first：知识库没命中时允许模型用 web_search 补充；关掉则 kb 完全不联网。
    # 内部资料仍受系统提示约束（只依据知识库回答），联网只用于公开信息补查。
    kb_web_search_enabled: bool = True
    # 逗号分隔的域名白名单；留空表示不限制
    web_search_allowed_domains: str = ""
    # 联网工具结果进程内复用秒数，0 关闭；重跑整轮时不重复打外部服务
    web_cache_ttl_s: float = 900.0

    # ---- 观测（Langfuse 自托管）----
    # 两个 KEY 都配置才上报；未配置时整条链路退化为空操作
    langfuse_host: str = "http://127.0.0.1:3000"
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    # OTel resource 里的 service.name，便于按服务筛选
    langfuse_service_name: str = "kb"
    # 运维开关：不删 KEY 也能临时停掉上报
    langfuse_tracing_enabled: bool = True
    langfuse_environment: str = "local"
    # 与发布版本对齐（可用 git sha），便于按版本对比质量
    langfuse_release: str = ""
    langfuse_sample_rate: float = 1.0
    langfuse_timeout_s: int = 5
    # 单字段上报长度上限；0 表示不截断
    langfuse_max_chars: int = 2000

    # ---- PII 脱敏 ----
    # 逗号分隔的额外敏感词（姓名/项目名）；日志与观测统一替换为 [敏感词]
    pii_extra_terms: str = ""
    # pdf_parser: pypdf（默认，无模型依赖）| docling（版面/表格/OCR，需安装 heavy 依赖）
    pdf_parser: str = "pypdf"
    ocr_enabled: bool = True

    @model_validator(mode="after")
    def _check_settings(self) -> "Settings":
        """启动期挡住会让检索/多跳直接失效的配置。"""
        shortest = min(self.embed_top_k, self.keyword_top_k)
        if shortest <= self.rrf_k + 1:
            raise ValueError("embed_top_k / keyword_top_k 必须大于 rrf_k + 1")
        if self.agent_max_steps < 2:
            raise ValueError("agent_max_steps 至少为 2（一轮工具 + 最后回答）")
        if self.agent_multi_hop_steps < 2:
            raise ValueError("agent_multi_hop_steps 至少为 2（至少执行一次子问题检索）")
        if self.ingest_soft_timeout_s >= self.ingest_job_timeout_s:
            # 软超时不早于硬超时，任务会被 arq 直接取消，状态又停在中间态
            raise ValueError("ingest_soft_timeout_s 必须小于 ingest_job_timeout_s")
        if self.ingest_max_tries < 1:
            raise ValueError("ingest_max_tries 至少为 1")
        if self.rerank_weak_score < self.rerank_score_floor:
            # 弱证据线低于丢弃线时，“证据偏弱”这一档永远不会出现，提示等于静默失效
            raise ValueError("rerank_weak_score 不能低于 rerank_score_floor")
        if not 0 < self.context_low_watermark_tokens < self.context_high_watermark_tokens:
            raise ValueError(
                "上下文水位须满足 0 < context_low_watermark_tokens < context_high_watermark_tokens"
            )
        if (
            self.context_target_tokens <= 0
            or self.context_high_watermark_tokens + self.context_target_tokens
            >= self.context_hard_ceiling_tokens
        ):
            raise ValueError(
                "上下文硬上限必须高于高水位加输出预留，且 context_target_tokens 必须为正"
            )
        return self


settings = Settings()
