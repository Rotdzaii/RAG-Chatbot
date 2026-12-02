from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from rag.ollama_models import (
    DEFAULT_LLM_MODEL, DEFAULT_OLLAMA_CONTEXT, DEFAULT_OLLAMA_MAX_COSINE_DISTANCE,
    DEFAULT_OLLAMA_TIMEOUT, DEFAULT_OLLAMA_URL,
    LOOPBACK_HOSTS,
)


class Settings(BaseSettings):
    database_url: str
    gemini_api_key: SecretStr | None = None
    rag_embedding_provider: Literal["gemini", "ollama"] = "gemini"
    ollama_max_cosine_distance: float = Field(default=DEFAULT_OLLAMA_MAX_COSINE_DISTANCE, ge=0, le=2)
    rag_trace_enabled: bool = False
    rag_query_model: str = DEFAULT_LLM_MODEL
    rag_generation_model: str = DEFAULT_LLM_MODEL
    ollama_base_url: str = DEFAULT_OLLAMA_URL
    ollama_timeout_seconds: float = Field(default=DEFAULT_OLLAMA_TIMEOUT, gt=0)
    ollama_context_tokens: int = Field(default=DEFAULT_OLLAMA_CONTEXT, ge=2048)
    ollama_think: bool = False
    supabase_url: str | None = None
    supabase_publishable_key: SecretStr | None = None
    supabase_storage_secret_key: SecretStr | None = None
    admin_user_id: UUID | None = None
    rag_source_file_storage: Literal["local"] = "local"
    rag_source_file_bucket: str = Field(
        default="rag-source-files", pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )
    rag_source_file_dir: Path = Path(__file__).resolve().parent.parent / "data" / "source_files"
    rag_tesseract_cmd: str = "tesseract"
    rag_ocr_timeout_seconds: float = Field(default=60, gt=0)

    model_config = SettingsConfigDict(env_file=".env", hide_input_in_errors=True)

    @field_validator("database_url")
    @classmethod
    def local_database(cls, value: str) -> str:
        try:
            url = make_url(value)
        except ArgumentError:
            raise ValueError("Use a PostgreSQL test database on loopback") from None
        if (
            url.drivername not in {"postgresql", "postgresql+psycopg"}
            or url.host not in LOOPBACK_HOSTS
            or {"host", "hostaddr", "service", "servicefile"} & url.query.keys()
        ):
            raise ValueError("Use a PostgreSQL test database on loopback")
        return value

    @field_validator("ollama_base_url")
    @classmethod
    def local_ollama(cls, value: str) -> str:
        url = urlsplit(value)
        if (
            url.scheme not in {"http", "https"} or url.hostname not in LOOPBACK_HOSTS
            or url.username is not None or url.path not in {"", "/"} or url.query or url.fragment
        ):
            raise ValueError("Use an Ollama server on loopback")
        return value.rstrip("/")

    @field_validator("rag_query_model", "rag_generation_model")
    @classmethod
    def local_model(cls, value: str) -> str:
        value = value.strip()
        if not value or value.casefold().endswith(("-cloud", ":cloud")):
            raise ValueError("Use a locally installed Ollama model")
        return value


settings = Settings()
