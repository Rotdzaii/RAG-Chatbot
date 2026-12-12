from __future__ import annotations

import logging

import httpx
from langchain_google_genai.chat_models import GoogleRateLimitError
from ollama import ResponseError
from openai import APIError, APITimeoutError


OLLAMA_CALL_ERRORS = (ResponseError, httpx.HTTPError, ConnectionError, TimeoutError)
MODEL_CALL_ERRORS = (*OLLAMA_CALL_ERRORS, APIError)
LOGGER = logging.getLogger("uvicorn.error")


def exception_chain(error: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        chain.append(current)
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return chain


def provider_error_kind(error: BaseException) -> str | None:
    if isinstance(error, ProviderCallError):
        return error.provider_error_kind
    chain = exception_chain(error)
    if provider_status_code(error) == 429 or any(isinstance(item, GoogleRateLimitError) for item in chain):
        return "rate_limit"
    if any(isinstance(item, (httpx.TimeoutException, TimeoutError, APITimeoutError)) for item in chain):
        return "timeout"
    return None


def provider_status_code(error: BaseException) -> int | None:
    if isinstance(error, ProviderCallError):
        return error.provider_status_code
    for item in exception_chain(error):
        if isinstance(item, httpx.HTTPStatusError):
            return item.response.status_code
        for attribute in ("provider_status_code", "status_code", "code"):
            try:
                value = getattr(item, attribute, None)
            except Exception:  # pragma: no cover - defensive for provider properties
                continue
            if (
                isinstance(value, int)
                and not isinstance(value, bool)
                and 100 <= value <= 599
            ):
                return value
    return None


def provider_failure(error: BaseException) -> str | None:
    """Map provider errors to public, non-sensitive categories only."""
    status = provider_status_code(error)
    reason = {401: "credentials", 402: "budget", 403: "forbidden", 408: "timeout",
              429: "rate_limit", 504: "timeout"}.get(status)
    if reason:
        return reason
    if getattr(error, "provider_error_kind", None) == "timeout" or provider_error_kind(error) == "timeout":
        return "timeout"
    return None


def question_error_detail(error: BaseException, fallback: str) -> str:
    reason = provider_failure(error)
    return f"AI service {reason}" if reason else fallback


class ProviderCallError(RuntimeError):
    """Provider failure carrying only diagnostics safe for logs and eval output."""

    def __init__(
        self,
        *,
        error_stage: str,
        cause_type: str,
        provider_error_kind: str | None,
        provider_status_code: int | None,
        elapsed_ms: float,
    ) -> None:
        super().__init__("Provider call failed")
        self.error_stage = error_stage
        self.cause_type = cause_type
        self.category = "provider"
        self.provider_error_kind = provider_error_kind
        self.provider_status_code = provider_status_code
        self.elapsed_ms = elapsed_ms


def log_provider_failure(stage: str, error: BaseException) -> None:
    LOGGER.info("[RAG] %s error exception=%s provider_error_kind=%s provider_status_code=%s",
                stage, type(error).__name__, provider_error_kind(error), provider_status_code(error))


def wrap_provider_error(
    error: BaseException,
    *,
    error_stage: str,
    elapsed_ms: float,
) -> ProviderCallError:
    return ProviderCallError(
        error_stage=error_stage,
        cause_type=type(error).__name__,
        provider_error_kind=provider_error_kind(error),
        provider_status_code=provider_status_code(error),
        elapsed_ms=elapsed_ms,
    )
