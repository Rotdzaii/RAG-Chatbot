from __future__ import annotations

import logging
import re
import time
import unicodedata
from typing import Sequence

from langchain_core.exceptions import OutputParserException
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import ValidationError

from rag.answer_language import detect_language, explicit_answer_language
from rag.chat_models import chat_model
from rag.openrouter_streaming import structured_output
from rag.query_contract import (
    QUERY_PROCESSING_MODEL,
    QUERY_PROCESSING_SYSTEM_INSTRUCTION,
    HistoryMessage,
    QueryDecision,
    QueryProcessingResult,
)
from rag.provider_errors import (
    MODEL_CALL_ERRORS,
    exception_chain,
    provider_error_kind,
    provider_status_code,
)
from rag.tracing import LangChainTraceHandler


LOGGER = logging.getLogger("uvicorn.error")
# A fully specified corpus inventory needs neither a rewrite nor vector search.
# Use a whole-question match so year, faculty and other qualifiers still reach
# the resolver; a substring match would silently discard them.
_VLU_INVENTORY = re.compile(
    r"(?:vlu|(?:trường )?đại học văn lang) (?:hiện(?: nay)? )?"
    r"(?:có|đào tạo) (?:bao nhiêu|những|các) ngành(?: đào tạo)?(?: nào)?[?.!]*",
    re.I,
)
_ASSISTANT_INVENTORY = re.compile(
    r"(?:cho (?:tôi|tớ|mình|em) biết )?"
    r"(?:tổng số ngành bạn có thể trả lời|"
    r"bạn có thể trả lời (?:về )?(?:bao nhiêu ngành|những ngành nào))[?.!]*",
    re.I,
)
# A recognizably English turn keeps its language even if the planner's output
# follows the language of the Vietnamese retrieval query.
_ENGLISH_QUESTION = re.compile(
    r"^(?:please\s+)?(?:(?:in|for)\s+)?"
    r"(?:what|which|when|where|who|how|why|can you|could you|does|is there)\b",
    re.I,
)
QUERY_PROCESSING_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            QUERY_PROCESSING_SYSTEM_INSTRUCTION + "\nWeb search enabled for this turn: {web_enabled}.",
        ),
        (
            "human",
            "Conversation history (may be empty):\n{history}\n\n"
            "Current question:\n{question}",
        ),
    ]
)


class QueryProcessingError(RuntimeError):
    """Raised with safe diagnostics when query processing cannot complete."""

    def __init__(
        self,
        message: str = "Query processing failed",
        *,
        cause_type: str = "unknown",
        category: str = "unknown",
        provider_error_kind: str | None = None,
        provider_status_code: int | None = None,
        elapsed_ms: float | None = None,
    ) -> None:
        super().__init__(message)
        self.error_stage = "query_processing"
        self.cause_type = cause_type
        self.category = category
        self.provider_error_kind = provider_error_kind
        self.provider_status_code = provider_status_code
        self.elapsed_ms = elapsed_ms


def _error_category(error: BaseException) -> str:
    chain = exception_chain(error)
    if provider_error_kind(error) == "timeout":
        return "timeout"
    if any(isinstance(item, (ValidationError, OutputParserException)) for item in chain):
        return "schema_validation"
    if any(isinstance(item, MODEL_CALL_ERRORS) for item in chain):
        return "provider"
    return "unknown"


def _get_query_model() -> BaseChatModel:
    from config import settings

    return chat_model(getattr(settings, "rag_query_model", QUERY_PROCESSING_MODEL))


def _format_history(history: Sequence[HistoryMessage]) -> str:
    if not history:
        return "(empty)"
    formatted = "\n".join(f"{message.role}: {message.content}" for message in history)
    if history[-1].role == "assistant" and history[-1].pending_web_question:
        formatted += f"\nImmediately preceding pending public web question: {history[-1].pending_web_question}"
    return formatted


def _document_only_plan(error: Exception, question: str) -> QueryDecision | None:
    """Recover only a standalone search with no route. Never trust a rewritten query here."""
    for cause in exception_chain(error):
        if not isinstance(cause, ValidationError) or cause.error_count() != 1:
            continue
        issue = cause.errors(include_url=False)[0]
        data = issue.get("input")
        if issue["type"] != "missing_search_route" or not isinstance(data, dict):
            continue
        if (data.get("scope", "answer") != "answer" or data.get("major_queries")
                or data.get("comparison_criteria") or data.get("use_previous_sources")):
            continue
        standalone = " ".join((data.get("standalone_query") or "").split())
        if standalone and unicodedata.normalize("NFC", standalone) == question:
            return QueryDecision(action="search", standalone_query=question)
    return None


def process_query(
    question: str,
    history: Sequence[HistoryMessage] = (),
    *, web_search_enabled: bool = False,
) -> QueryProcessingResult:
    from config import settings

    started_at = time.perf_counter()
    normalized = unicodedata.normalize("NFC", " ".join(question.split()))
    if _VLU_INVENTORY.fullmatch(normalized) or _ASSISTANT_INVENTORY.fullmatch(normalized):
        return QueryProcessingResult(
            action="search", standalone_query=question, clarification=None, history_used=False,
            elapsed_ms=(time.perf_counter() - started_at) * 1000, scope="inventory",
        )
    history_used = bool(history)
    try:
        structured_model = structured_output(_get_query_model(), QueryDecision)
        prompt = QUERY_PROCESSING_PROMPT.invoke(
            {"history": _format_history(history), "question": question, "web_enabled": web_search_enabled}
        )
        config = {"callbacks": [LangChainTraceHandler("query")]} if getattr(settings, "rag_trace_enabled", False) else None
        try:
            raw_decision = structured_model.invoke(prompt, **({"config": config} if config else {}))
            decision = QueryDecision.model_validate(raw_decision)
        except (ValidationError, OutputParserException) as error:
            decision = None if web_search_enabled or history else _document_only_plan(error, normalized)
            if decision is None:
                raise
            LOGGER.info("[RAG] restored standalone document search after missing route")
    except (*MODEL_CALL_ERRORS, RuntimeError, ValueError) as error:
        elapsed_ms = (time.perf_counter() - started_at) * 1000
        category = _error_category(error)
        error_kind = provider_error_kind(error)
        status_code = provider_status_code(error)
        LOGGER.info(
            "[RAG] query processing error history_used=%s history_messages=%d "
            "elapsed_ms=%.2f exception=%s category=%s provider_error_kind=%s "
            "provider_status_code=%s",
            history_used,
            len(history),
            elapsed_ms,
            type(error).__name__,
            category,
            error_kind,
            status_code,
        )
        raise QueryProcessingError(
            cause_type=type(error).__name__,
            category=category,
            provider_error_kind=error_kind,
            provider_status_code=status_code,
            elapsed_ms=elapsed_ms,
        ) from None

    elapsed_ms = (time.perf_counter() - started_at) * 1000
    LOGGER.info(
        "[RAG] query processing complete action=%s history_used=%s "
        "history_messages=%d elapsed_ms=%.2f",
        decision.action,
        history_used,
        len(history),
        elapsed_ms,
    )
    language = explicit_answer_language(question)
    if language is None:
        # The planner can mistake translated search text or earlier turns for a
        # language request. Determine the default from this user's turn first.
        current_turn = re.sub(r"^(?:(?:\d+[.)]|[-*>])\s+)+", "", normalized).strip(' “…”"')
        detected = "en" if _ENGLISH_QUESTION.match(current_turn) else detect_language(current_turn)
        # A statistical guess outside VI/EN must not become a language
        # instruction. Preserve the existing literal kana-script path.
        if detected == "ja" and decision.answer_language == "ja" and re.search(r"[\u3041-\u30fa]", current_turn):
            language = detected
        elif detected in ("vi", "en"):
            language = detected
        elif re.search(r"[ăđơư\u1ea0-\u1ef9]", current_turn, re.I):
            language = "vi"
        else:
            language = decision.answer_language if decision.answer_language in ("vi", "en") else None
    return QueryProcessingResult(
        action=decision.action,
        standalone_query=decision.standalone_query,
        clarification=decision.clarification,
        history_used=history_used,
        elapsed_ms=elapsed_ms,
        scope=decision.scope,
        major_queries=tuple(decision.major_queries),
        comparison_criteria=tuple(decision.comparison_criteria),
        include_internal=decision.include_internal,
        external_parts=tuple(decision.external_parts),
        search_query=decision.search_query,
        use_previous_sources=decision.use_previous_sources,
        answer_language=language,
    )
