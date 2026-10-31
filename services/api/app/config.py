from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "知识加工台 API"
    app_env: str = "development"
    api_prefix: str = "/api/v1"
    database_url: str = "sqlite:///./data/app.db"
    data_dir: Path = Path("./data")
    cors_origins: str = "http://localhost:5173"
    max_upload_mb: int = 100

    weknora_base_url: str = ""
    weknora_api_key: str = ""
    weknora_default_kb_id: str = ""
    weknora_mock_mode: bool = True

    # OpenAI 兼容的大模型接口。不配置时处理管线自动退回确定性规则，功能仍完整可用。
    llm_enabled: bool = False
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_seconds: float = 60.0
    # 单次请求带多少个片段：太少浪费调用，太多模型容易漏项。
    llm_units_per_call: int = 6
    # 单批次最多交给模型处理的片段数，防止误传大目录烧掉额度。
    llm_max_units: int = 120
    llm_temperature: float = 0.2

    # 后台任务队列。默认异步：POST /process 立即返回，由进程内 worker 取任务执行，
    # 网页关掉、请求断开都不影响处理继续跑完。
    # JOB_INLINE=true 时退化为同步执行（测试和小脚本用，行为等同改造前）。
    job_inline: bool = False
    # worker 线程数。大模型调用是主要耗时，默认 1 个避免把额度打满。
    job_workers: int = 1
    job_max_attempts: int = 3
    job_retry_backoff_seconds: float = 5.0
    # worker 崩溃后，running 状态超过这个时长就认为租约失效，任务放回队列。
    job_lock_timeout_seconds: int = 600
    job_poll_seconds: float = 1.0

    # 图片与扫描件识别。PaddleOCR 装在可选依赖 [ocr] 里，没装时如实报告「未安装」，
    # 不会把图片伪造成「已处理」。开关只是允许关掉，实现能力仍取决于依赖是否安装。
    ocr_enabled: bool = True
    ocr_lang: str = "ch"
    # 低于这个置信度的识别行直接丢弃：错字比没有更危险，会污染交付给 Agent 的正文。
    ocr_min_confidence: float = 0.5
    # 扫描件渲染精度。200 DPI 对小字号教材正文足够，再高只是变慢。
    ocr_pdf_dpi: int = 200
    # 单份 PDF 最多 OCR 多少页，防止几百页扫描件把队列钉死。
    ocr_max_pages: int = 40

    session_cookie_name: str = "kh_session"
    session_ttl_hours: int = 24 * 7
    cookie_secure: bool = False
    demo_login_enabled: bool = True
    bootstrap_workspace_name: str = "示范工作区"
    bootstrap_email: str = "admin@zhishi.local"
    bootstrap_password: str = "zhishi-2026"
    bootstrap_user_name: str = "管理员"

    model_config = SettingsConfigDict(
        env_file=(".env", "../../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
