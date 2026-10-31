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
