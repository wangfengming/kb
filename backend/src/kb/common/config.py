from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """全部运行参数；本地开发直接读 .env。"""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://postgres@127.0.0.1:5432/kb"
    redis_url: str = "redis://127.0.0.1:6379/0"
    data_dir: Path = Path("var")

    # 检索参数
    embed_top_k: int = 50
    keyword_top_k: int = 50
    rerank_top_n: int = 30
    context_top_k: int = 6
    tau_high: float = 0.6  # 探测命中阈值，必须用真实语料标定（见文档 §3.6）
    # agent loop 的步数上限；最后一步不带工具，强制收敛出答案
    agent_max_steps: int = 4

    # 长期记忆：跨会话保留用户画像/偏好/关注点，按问题向量召回注入提示词
    memory_enabled: bool = True
    memory_top_k: int = 6
    memory_max_items: int = 200
    memory_extract_max_tokens: int = 400

    # 上传限制（见文档 §10.2）
    max_file_bytes: int = 100 * 1024 * 1024
    max_pdf_pages: int = 300
    max_pptx_slides: int = 300
    max_excel_rows: int = 50_000
    max_excel_sheets: int = 20
    max_docx_blocks: int = 10_000
    max_queued_tasks: int = 50
    upload_chunk_bytes: int = 1024 * 1024

    # 模型接入
    embedding_provider: str = "stub"
    embedding_model: str = "text-embedding-v4"
    embedding_dim: int = 1024
    rerank_provider: str = "stub"
    rerank_model: str = "qwen3-rerank"
    dashscope_api_key: str = ""
    dashscope_base_url: str = "https://dashscope.aliyuncs.com"

    llm_provider: str = "stub"
    llm_model: str = "deepseek-chat"
    llm_classifier_model: str = "deepseek-chat"
    # 理解调用要一次输出意图 + 补全后的问句，比纯分类需要更多输出预算
    llm_understand_max_tokens: int = 300
    llm_base_url: str = "https://api.deepseek.com"
    deepseek_api_key: str = ""

    web_search_enabled: bool = False
    # 逗号分隔的域名白名单；留空表示不限制
    web_search_allowed_domains: str = ""
    # pdf_parser: pypdf（默认，无模型依赖）| docling（版面/表格/OCR，需安装 heavy 依赖）
    pdf_parser: str = "pypdf"
    ocr_enabled: bool = True


settings = Settings()
