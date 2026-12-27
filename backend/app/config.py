from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
MIB = 1024 * 1024


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", extra="ignore")

    data_dir: Path = Path("~/.multimodal_rag")
    max_upload_mb: int = Field(default=500, gt=0)
    max_unpacked_mb: int = Field(default=2048, gt=0)
    max_archive_entries: int = Field(default=10_000, gt=0)
    # Model names have no defaults on purpose: they always come from .env.
    embedding_model: str
    reranker_model: str
    llm_model: str
    llm_rewrite_model: str
    llm_sql_model: str
    llm_router_model: str
    vlm_model: str
    whisper_model: str
    groq_api_key: SecretStr | None = None

    # Addresses the web interface is opened at.
    web_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    qdrant_url: str = "http://127.0.0.1:6333"
    qdrant_collection: str = "chunks"

    max_pages: int = Field(default=500, gt=0)
    max_figures: int = Field(default=10, ge=0)
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    max_media_minutes: int = Field(default=120, gt=0)
    media_timeout_seconds: float = Field(default=1800.0, gt=0)
    max_keyframes: int = Field(default=12, ge=0)
    parse_timeout_seconds: float = Field(default=900.0, gt=0)
    chunk_max_tokens: int = Field(default=512, gt=0)
    search_candidates: int = Field(default=30, gt=0)
    answer_passages: int = Field(default=6, gt=0)
    answer_images: int = Field(default=2, ge=0, le=3)
    sql_tables: int = Field(default=4, gt=0)
    sql_timeout_seconds: float = Field(default=10.0, gt=0)
    sql_memory_mb: int = Field(default=1024, gt=0)
    sql_max_rows: int = Field(default=50, gt=0)

    worker_poll_seconds: float = Field(default=1.0, gt=0)
    worker_lease_seconds: float = Field(default=30.0, gt=0)
    worker_max_attempts: int = Field(default=3, gt=0)

    @field_validator("data_dir", mode="after")
    @classmethod
    def _absolute(cls, value: Path) -> Path:
        return value.expanduser().resolve()

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.sqlite3"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * MIB

    @property
    def max_unpacked_bytes(self) -> int:
        return self.max_unpacked_mb * MIB
