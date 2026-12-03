"""General-knowledge answers for the local LLM experiment."""

from typing import Literal

from pydantic import BaseModel

from rag.citations import cited_source_indices
from rag.chat_models import chat_model, generation_temperature
from rag.ollama_models import DEFAULT_LLM_MODEL
from rag.progress import notify
from rag.provider_errors import MODEL_CALL_ERRORS, log_provider_failure
from rag.question_outcomes import Outcome, Resolution, mark_executed


GENERAL_UNAVAILABLE = "Hiện chưa thể trả lời phần kiến thức chung. Bạn có thể thử lại sau."
WEB_UNAVAILABLE = "Hiện chưa thể xác minh thông tin cập nhật từ web. Bạn có thể thử lại sau."
_GENERAL_INSTRUCTION = (
    "Answer in the question's language using general knowledge. Do not claim to know "
    "VLU policy or internal documents. Do not give current information or add source references. "
    "Report whether all, some, or none of the requested items were answered. Use clarification "
    "when more user input is needed."
)


class WebSource(BaseModel):
    title: str
    url: str


class GroundedResult(BaseModel):
    """Retain the legacy HTTP/SSE response shape for persisted conversation compatibility."""

    text: str
    sources: list[WebSource]
    search_suggestions_html: str


class GeneralAnswer(BaseModel):
    outcome: Literal["answered", "partial", "clarification", "unavailable"]
    answer: str


def general_answer(question: str, *, diverse_answers: bool = False) -> tuple[str, Resolution]:
    from config import settings

    notify("generation")
    try:
        model = chat_model(
            getattr(settings, "rag_generation_model", DEFAULT_LLM_MODEL),
            temperature=generation_temperature(diverse_answers),
        )
        structured = model.with_structured_output(GeneralAnswer, method="json_schema")
        mark_executed("general")
        result = structured.invoke([("system", _GENERAL_INSTRUCTION), ("human", question)])
        if result.outcome == "unavailable":
            return GENERAL_UNAVAILABLE, Resolution(Outcome.UNAVAILABLE, ("general_unavailable",))
        answer = result.answer.strip()
        if not answer:
            raise ValueError("Empty general answer")
        cited_source_indices(answer, 0)
        reason = {"partial": ("unanswered_items",), "clarification": ("missing_input",)}
        return answer, Resolution(Outcome(result.outcome), reason.get(result.outcome, ()))
    except (*MODEL_CALL_ERRORS, RuntimeError) as error:
        log_provider_failure("general", error)
        return GENERAL_UNAVAILABLE, Resolution(Outcome.ERROR, ("provider_error",))
    except ValueError as error:
        log_provider_failure("general", error)
        return GENERAL_UNAVAILABLE, Resolution(Outcome.ERROR, ("invalid_generation",))


def web_answer(_question: str) -> tuple[GroundedResult | None, Resolution]:
    return None, Resolution(Outcome.UNAVAILABLE, ("search_disabled",))
