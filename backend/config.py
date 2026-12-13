import os
from pathlib import Path
import re
from typing import Literal
from urllib.parse import SplitResult, urlsplit
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from rag.ollama_models import (
    DEFAULT_LLM_MODEL, DEFAULT_OLLAMA_CONTEXT, DEFAULT_OLLAMA_MAX_COSINE_DISTANCE,
    DEFAULT_OLLAMA_TIMEOUT, DEFAULT_OLLAMA_URL,
    LOOPBACK_HOSTS,
)
from rag.openrouter_models import DEFAULT_OPENROUTER_CHAT_MODEL


TLS_MODES = {"require", "verify-ca", "verify-full"}


class Settings(BaseSettings):
    rag_runtime: Literal["local", "staging", "render"] = "local"
    rag_chat_provider: Literal["ollama", "openrouter"] = "ollama"
    database_url: str = Field(default="", repr=False)
    rag_staging_database_url: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    rag_embedding_provider: Literal["gemini", "ollama", "openrouter"] = "gemini"
    openrouter_api_key: SecretStr | None = None
    openrouter_timeout_seconds: float = Field(default=60, gt=0)
    openrouter_max_cosine_distance: float = Field(default=0.56, ge=0, le=2)
    ollama_max_cosine_distance: float = Field(default=DEFAULT_OLLAMA_MAX_COSINE_DISTANCE, ge=0, le=2)
    rag_trace_enabled: bool = False
    rag_query_model: str = DEFAULT_LLM_MODEL
    rag_generation_model: str = DEFAULT_LLM_MODEL
    rag_generation_temperature: float = Field(default=0, ge=0, lt=2)
    rag_diverse_generation_temperature: float = Field(default=0.5, gt=0, le=2)
    rag_web_search_enabled: bool = False
    ollama_base_url: str = DEFAULT_OLLAMA_URL
    ollama_access_client_id: SecretStr | None = None
    ollama_access_client_secret: SecretStr | None = None
    ollama_timeout_seconds: float = Field(default=DEFAULT_OLLAMA_TIMEOUT, gt=0)
    ollama_context_tokens: int = Field(default=DEFAULT_OLLAMA_CONTEXT, ge=2048)
    ollama_think: bool = False
    supabase_url: str | None = None
    supabase_publishable_key: SecretStr | None = None
    supabase_storage_secret_key: SecretStr | None = None
    supabase_auth_admin_secret_key: SecretStr | None = None
    supabase_auth_invite_redirect_url: str | None = None
    admin_user_id: UUID | None = None
    rag_source_file_storage: Literal["local", "supabase"] = "local"
    rag_staging_storage_write_enabled: bool = False
    rag_source_file_bucket: str = Field(
        default="rag-source-files", pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )
    rag_source_file_dir: Path = Path(__file__).resolve().parent.parent / "data" / "source_files"
    rag_tesseract_cmd: str = "tesseract"
    rag_ocr_timeout_seconds: float = Field(default=180, gt=0)

    model_config = SettingsConfigDict(env_file=".env", hide_input_in_errors=True)

    @model_validator(mode="after")
    def configure_runtime(self) -> "Settings":
        if self.rag_diverse_generation_temperature <= self.rag_generation_temperature:
            raise ValueError("RAG_DIVERSE_GENERATION_TEMPERATURE must exceed RAG_GENERATION_TEMPERATURE")
        staging = self.rag_runtime == "staging"
        render = self.rag_runtime == "render"
        staging_database = self.rag_staging_database_url
        if staging and not staging_database:
            raise ValueError("Staging requires RAG_STAGING_DATABASE_URL for its separate test database")
        value = staging_database.get_secret_value() if staging and staging_database else self.database_url
        try:
            url = make_url(value)
        except (ArgumentError, ValueError):
            raise ValueError("Use a PostgreSQL connection URL") from None
        if (
            url.drivername not in {"postgres", "postgresql", "postgresql+psycopg"}
            or not url.host or "," in url.host or not url.database
            or {"host", "hostaddr", "port", "dbname", "database", "user", "service", "servicefile"} & url.query.keys()
        ):
            raise ValueError("Use a single explicit PostgreSQL host and database")
        loopback = url.host.rstrip(".").casefold() in LOOPBACK_HOSTS
        if render:
            if loopback:
                raise ValueError("Render requires remote PostgreSQL in DATABASE_URL")
            sslmode = url.query.get("sslmode", "require")
            if sslmode not in TLS_MODES:
                raise ValueError("Render DATABASE_URL requires sslmode=require, verify-ca, or verify-full")
            # libpq can otherwise prefer GSS encryption over TLS on a Kerberos-enabled host.
            url = url.update_query_dict({"sslmode": sslmode, "gssencmode": "disable"})
        elif staging and not loopback:
            if url.query.get("sslmode") not in TLS_MODES:
                raise ValueError("Remote staging PostgreSQL requires TLS")
        elif not staging and not loopback:
            raise ValueError("Local runtime requires PostgreSQL on loopback")
        if staging and self.database_url:
            existing = _database_identity(self.database_url)
            if existing == _database_identity(value):
                raise ValueError("Staging requires a database separate from DATABASE_URL")
        self.database_url = url.set(drivername="postgresql+psycopg").render_as_string(hide_password=False)

        self._configure_models(staging)
        if staging or render:
            if staging and (self.rag_source_file_storage != "supabase"
                            or "rag_source_file_bucket" not in self.model_fields_set):
                raise ValueError("Staging requires Supabase Storage and an explicit bucket")
            if render and self.rag_source_file_storage != "supabase":
                raise ValueError("Render requires Supabase Storage")
            try:
                supabase = urlsplit(self.supabase_url or "")
                valid_supabase = _is_https_origin(supabase)
            except ValueError:
                valid_supabase = False
            key = self.supabase_storage_secret_key
            if not valid_supabase or not key or not key.get_secret_value().strip().startswith("sb_secret_"):
                mode = "Staging" if staging else "Render"
                raise ValueError(f"{mode} requires an HTTPS Supabase project and a backend Storage secret")
        elif self.rag_source_file_storage != "local":
            raise ValueError("Local runtime requires local source file storage")
        return self

    def _configure_models(self, staging: bool) -> None:
        if self.rag_runtime == "render":
            if self.rag_chat_provider != "openrouter" or self.rag_embedding_provider == "ollama":
                raise ValueError("Render requires OpenRouter chat with Gemini or OpenRouter embeddings")
            if self.rag_embedding_provider == "gemini" and not _valid_header_value(self.gemini_api_key):
                raise ValueError("Render with Gemini embeddings requires GEMINI_API_KEY")
        if self.rag_chat_provider == "openrouter" or self.rag_embedding_provider == "openrouter":
            if self.rag_runtime != "render" and (
                self.rag_chat_provider != "openrouter" or self.rag_embedding_provider != "openrouter"
            ):
                raise ValueError("The OpenRouter runtime requires OpenRouter chat and embeddings")
            if not _valid_header_value(self.openrouter_api_key):
                raise ValueError("OpenRouter requires OPENROUTER_API_KEY")
            for field in ("rag_query_model", "rag_generation_model"):
                if field not in self.model_fields_set:
                    setattr(self, field, DEFAULT_OPENROUTER_CHAT_MODEL)
                if "/" not in getattr(self, field):
                    raise ValueError("OpenRouter model IDs must use the provider/model format")
            return

        self.ollama_base_url = _validate_ollama_url(self.ollama_base_url, staging=staging)
        if not staging:
            return
        if self.rag_embedding_provider != "ollama":
            raise ValueError("Staging requires the Ollama embedding profile")
        if not all(_valid_header_value(secret) for secret in (
            self.ollama_access_client_id, self.ollama_access_client_secret,
        )):
            raise ValueError("Staging requires both Cloudflare Access service credentials")
        if os.getenv("OLLAMA_API_KEY"):
            raise ValueError("Unset OLLAMA_API_KEY when using the staging Access service token")

    @field_validator("rag_query_model", "rag_generation_model")
    @classmethod
    def local_model(cls, value: str) -> str:
        value = value.strip()
        if not value or value.casefold().endswith(("-cloud", ":cloud")):
            raise ValueError("Use a locally installed Ollama model")
        return value


def _database_identity(value: str) -> tuple[str | None, int, str | None] | None:
    try:
        url = make_url(value)
    except (ArgumentError, ValueError):
        return None
    host = (url.host or "").rstrip(".").casefold()
    if direct := re.fullmatch(r"db\.([a-z0-9-]+)\.supabase\.co", host):
        return (f"supabase:{direct[1]}", 0, url.database)
    if host.endswith(".pooler.supabase.com") and url.username and "." in url.username:
        return (f"supabase:{url.username.rsplit('.', 1)[1].casefold()}", 0, url.database)
    return ("loopback" if host in LOOPBACK_HOSTS else host, url.port or 5432, url.database)


def _valid_header_value(secret: SecretStr | None) -> bool:
    if not secret:
        return False
    value = secret.get_secret_value()
    return bool(value and all(33 <= ord(char) <= 126 for char in value))


def _is_https_origin(url: SplitResult) -> bool:
    return (
        url.scheme == "https" and bool(url.hostname) and not url.username
        and url.password is None and url.path in {"", "/"} and not url.query and not url.fragment
    )


def _validate_ollama_url(value: str, *, staging: bool) -> str:
    try:
        url = urlsplit(value)
        # Force port validation before the URL reaches either Ollama client.
        port = url.port
        if (
            port == 0 or "\\" in value or any(char.isspace() for char in value)
            or "@" in url.netloc or "?" in value or "#" in value
        ):
            raise ValueError
        if staging and _is_https_origin(url) and url.hostname not in LOOPBACK_HOSTS:
            return value.rstrip("/")
        if not staging and (
            url.scheme in {"http", "https"} and url.hostname in LOOPBACK_HOSTS and url.path in {"", "/"}
        ):
            return value.rstrip("/")
    except ValueError:
        pass
    raise ValueError("Use an HTTPS Ollama Access origin in staging or a loopback Ollama origin locally")


settings = Settings()
