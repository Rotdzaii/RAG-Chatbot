from contextlib import ExitStack, suppress
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from threading import Event
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile, status
from google.genai.errors import APIError
from langchain_google_genai._common import GoogleGenerativeAIError
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy import delete
from sqlalchemy.exc import SQLAlchemyError

from auth import AuthenticatedUser, require_admin, require_chat_user
from database import SessionLocal
from rag.conversation_router import ConversationReadState
from rag.conversations import (
    create_title_from_question,
    get_owned_conversation,
    load_owned_history,
    recall_previous_user_message,
    update_owned_conversation,
)
from rag.external_answers import GroundedResult, WebAnswer, WebSource, legacy_web_answer
from rag.file_identity import DuplicateFile
from rag.ingestion import ingest_document, ingestion_error_detail
from rag.ocr import OCRFailed, OCRUnavailable
from rag.models import Conversation, Message, QuestionDraft
from rag.qa import QuestionAnswer, answer_question
from rag.provider_errors import ProviderCallError, question_error_detail
from rag.query_processing import QueryProcessingError
from rag.question_outcomes import Outcome, QuestionExecution, Resolution, current_execution
from rag.question_tracking import (
    PriorResponseDeleted, RequestFingerprintConflict, begin_turn, complete_turn, finish_rolled_back_turn, stop_turn,
)
from rag.question_drafts import LiveDraft, draft_key
from rag.source_metadata import MetadataValue, RetrievalFilters
from rag.progress import (
    ProgressContext, QuestionCancelled, check_connected, current, message_id, notify, request_guard, Stage, turn_message_id,
)


router = APIRouter()
ALLOWED_MIME_TYPES = {"application/pdf", "text/plain"}
MAX_FILE_SIZE = 10 * 1024 * 1024


class QuestionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str
    top_k: int = Field(default=5, ge=1, le=20)
    conversation_id: UUID | None = None
    filters: RetrievalFilters | None = None
    request_id: UUID | None = None
    diverse_answers: StrictBool | None = None
    web_search_enabled: StrictBool | None = None

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str) -> str:
        question = value.strip()
        if not question:
            raise ValueError("Question must not be blank")
        return question


class QuestionSource(BaseModel):
    citation: int
    chunk_id: UUID
    document_id: UUID
    filename: str
    mime_type: str | None = None
    title: str | None = Field(default=None, exclude_if=lambda value: value is None)
    source_url: str | None = None
    source_file_version_id: UUID | None = None
    chunk_index: int
    page_start: int | None = None
    page_end: int | None = None
    cosine_distance: float | None


class QuestionResponse(BaseModel):
    answer: str
    sources: list[QuestionSource]
    conversation_id: UUID
    grounding: GroundedResult | None = Field(default=None, exclude_if=lambda value: value is None)
    web_answer: WebAnswer | None = Field(default=None, exclude_if=lambda value: value is None)
    read_state: ConversationReadState | None = Field(default=None, exclude_if=lambda value: value is None)

    status: Literal["stopped"] | None = Field(default=None, exclude_if=lambda value: value is None)
    retrieved_sources: list[QuestionSource] | None = Field(default=None, exclude_if=lambda value: value is None)
    retrieved_web_sources: list[WebSource] | None = Field(default=None, exclude_if=lambda value: value is None)
    progress_stage: Stage | None = Field(default=None, exclude_if=lambda value: value is None)


def saved_response(message: Message) -> QuestionResponse:
    citations = message.citations or []
    return QuestionResponse(answer=message.content, sources=[source for source in citations if source.get("kind") != "web"],
                            conversation_id=message.conversation_id,
                            web_answer=getattr(message, "web_answer", None) or legacy_web_answer(citations),
                            read_state=getattr(message, "reply_read_state", None),
                            **(getattr(message, "stop_details", None) or {}))


def question_fingerprint(request: QuestionRequest) -> str:
    # Preserve fingerprints for legacy clients and distinguish an explicit per-turn choice.
    excluded = {"request_id"}
    if request.filters is None or not request.filters.model_dump(exclude_none=True):
        excluded.add("filters")
    if request.diverse_answers is None:
        excluded.add("diverse_answers")
    if request.web_search_enabled is None:
        excluded.add("web_search_enabled")
    return sha256(request.model_dump_json(exclude=excluded).encode()).hexdigest()


@router.post("/questions", response_model=QuestionResponse)
def answer_question_request(
    request: QuestionRequest,
    authenticated_user: Annotated[AuthenticatedUser, Depends(require_chat_user)],
    http_response: Response = None,
) -> QuestionResponse:
    token = None
    if current.get() is None and request.request_id is not None:
        token = current.set(ProgressContext(request.request_id, question_fingerprint(request), Event(), lambda _: None))
    try:
        return _answer_question_request(request, authenticated_user, http_response)
    except HTTPException as error:
        # A slow provider can fail after a different worker has already saved
        # the stop. The terminal event must agree with the committed history.
        progress = current.get()
        if error.status_code >= 500 and progress and progress.partial:
            with suppress(SQLAlchemyError), SessionLocal() as session:
                saved = session.get(Message, message_id(authenticated_user.id, "assistant"))
                if saved is not None and saved.stop_details:
                    return saved_response(saved)
        raise
    finally:
        if token is not None:
            current.reset(token)


def _answer_question_request(
    request: QuestionRequest, authenticated_user: AuthenticatedUser, http_response: Response | None,
) -> QuestionResponse:
    received_at = datetime.now(timezone.utc)
    session = SessionLocal()
    guard = ExitStack()
    execution = QuestionExecution()
    execution_token = current_execution.set(execution)
    attempt = None
    progress = current.get()
    try:
        guard.enter_context(request_guard(session, authenticated_user.id))
        progress = current.get()
        if progress is not None:
            saved = session.get(Message, message_id(authenticated_user.id, "assistant"))
            if saved is not None:
                user_message = session.get(Message, message_id(authenticated_user.id, "user"))
                owned = get_owned_conversation(session, saved.conversation_id, authenticated_user.id)
                expected = [{"request_fingerprint": progress.fingerprint}]
                if owned is None or user_message is None or user_message.citations != expected:
                    raise HTTPException(status_code=409, detail="Question request does not match")
                notify("validation")
                return saved_response(saved)
        conversation = None
        if request.conversation_id is not None:
            conversation = get_owned_conversation(
                session, request.conversation_id, authenticated_user.id
            )
            if conversation is None:
                raise HTTPException(status_code=404, detail="Conversation not found")

        try:
            attempt = begin_turn(
                session, authenticated_user.id, progress.request_id if progress else uuid4(),
                progress.fingerprint if progress else question_fingerprint(request), received_at,
            )
        except RequestFingerprintConflict as error:
            raise HTTPException(status_code=409, detail="Question request does not match") from error
        except PriorResponseDeleted as error:
            raise HTTPException(status_code=410, detail="Question response was deleted") from error

        diverse_answers = request.diverse_answers
        if diverse_answers is None and conversation is not None:
            diverse_answers = getattr(conversation, "diverse_answers", False)
        # Only PATCH changes permission on an existing conversation. The question
        # may supply an initial choice when it creates a conversation.
        web_search_enabled = (
            getattr(conversation, "web_search_enabled", False)
            if conversation is not None else bool(request.web_search_enabled)
        )
        if progress and progress.partial is not None:
            progress.draft = LiveDraft(session, authenticated_user.id, progress.request_id,
                                       request.model_dump(mode="json"), progress.partial)
        recalled = recall_previous_user_message(
            session, request.question, request.conversation_id, authenticated_user.id,
        )
        if recalled is not None:
            notify("query")
            result = QuestionAnswer(recalled, [], cited_source_indices=(), resolution=Resolution(Outcome.ANSWERED))
        else:
            history, previous = (load_owned_history(session, conversation.id, authenticated_user.id)
                                 if conversation is not None else ([], None))
            result = answer_question(
                session,
                request.question,
                top_k=request.top_k,
                **({"history": history} if conversation is not None else {}),
                **({"previous": previous} if previous is not None else {}),
                **({"filters": request.filters} if request.filters is not None else {}),
                **({"diverse_answers": True} if diverse_answers else {}),
                **({"web_search_enabled": True} if web_search_enabled else {}),
            )
        notify("validation")
        sources = [
            QuestionSource(
                citation=citation,
                chunk_id=chunk.chunk_id,
                document_id=chunk.document_id,
                filename=chunk.filename,
                title=chunk.title,
                mime_type=chunk.mime_type,
                source_url=chunk.source_url,
                source_file_version_id=chunk.source_file_version_id,
                chunk_index=chunk.chunk_index,
                page_start=chunk.page_start,
                page_end=chunk.page_end,
                cosine_distance=chunk.cosine_distance,
            )
            for citation, chunk in enumerate(result.sources, start=1)
            if (
                result.cited_source_indices is None
                or citation in result.cited_source_indices
            )
        ]
        if progress and progress.draft is not None:
            progress.draft.claim(session)
        stored_web_answer = result.web_answer
        if stored_web_answer is None and result.grounding:
            stored_web_answer = WebAnswer(text=result.grounding.text, sources=result.grounding.sources)
        new_reply = result.resolution is None or result.resolution.outcome != Outcome.ERROR
        conversation, assistant_id = _save_pair(
            session, authenticated_user.id, request, conversation, diverse_answers, web_search_enabled,
            progress.request_id if progress else None, progress.fingerprint if progress else None,
            content=result.answer,
            citations=[source.model_dump(mode="json") for source in sources],
            web_answer=stored_web_answer.model_dump(mode="json") if stored_web_answer else None,
            pending_web_question=result.pending_web_question,
            new_reply=new_reply,
        )
        response = QuestionResponse(
            answer=result.answer,
            sources=sources,
            conversation_id=conversation.id,
            grounding=result.grounding,
            web_answer=result.web_answer,
            read_state=ConversationReadState.model_validate(conversation) if new_reply else None,
        )
        if http_response is not None and result.grounding:
            http_response.headers["Cache-Control"] = "no-store"
        check_connected()
        complete_turn(session, attempt, execution, assistant_id, result.resolution,
                      citations_validated=result.cited_source_indices is not None)
        check_connected()
        session.commit()
        if progress:
            progress.draft = None
        return response
    except QuestionCancelled:
        session.rollback()
        if progress and not progress.cancelled.is_set():
            saved = session.get(Message, message_id(authenticated_user.id, "assistant"))
            if saved is not None:
                progress.draft = None
                return saved_response(saved)
        finish_rolled_back_turn(session, attempt, execution)
        raise
    except HTTPException:
        if attempt is not None:
            session.rollback()
            finish_rolled_back_turn(session, attempt, execution)
        raise
    except QueryProcessingError as error:
        session.rollback()
        finish_rolled_back_turn(session, attempt, execution, failure_reason=(
            "provider_error" if error.category in {"provider", "timeout"} else "query_processing_error"
        ))
        raise HTTPException(
            status_code=503, detail=question_error_detail(error, "Question processing is unavailable")
        ) from error
    except (
        SQLAlchemyError,
        APIError,
        GoogleGenerativeAIError,
        TimeoutError,
        RuntimeError,
        ValueError,
    ) as error:
        session.rollback()
        reason = "answer_processing_error"
        if isinstance(error, SQLAlchemyError):
            reason = "database_error"
        elif isinstance(error, (APIError, GoogleGenerativeAIError, ProviderCallError, TimeoutError)):
            reason = "provider_error"
        finish_rolled_back_turn(session, attempt, execution, failure_reason=reason)
        raise HTTPException(
            status_code=503, detail=(question_error_detail(error, "Question answering is unavailable")
                                     if reason == "provider_error" else "Question answering is unavailable")
        ) from error
    except Exception:
        session.rollback()
        finish_rolled_back_turn(session, attempt, execution, failure_reason="unexpected_error")
        raise
    finally:
        current_execution.reset(execution_token)
        try:
            session.close()
            if progress and progress.draft is not None:
                progress.draft.discard()
                progress.draft = None
        finally:
            guard.close()


def _save_pair(session, user_id, request, conversation, diverse_answers, web_search_enabled,
               request_id, fingerprint, *, content, citations, web_answer=None,
               pending_web_question=None, stop_details=None, new_reply=False):
    def identifier(role):
        return turn_message_id(user_id, request_id, role) if request_id else uuid4()

    user_message_time = datetime.now(timezone.utc)
    assistant_message_time = user_message_time + timedelta(microseconds=1)
    if conversation is None:
        conversation = Conversation(
            id=identifier("conversation"),
            user_id=user_id,
            title=create_title_from_question(request.question),
            is_pinned=False,
            diverse_answers=bool(diverse_answers),
            web_search_enabled=web_search_enabled,
            created_at=user_message_time,
            updated_at=assistant_message_time,
            read_status="reply" if new_reply else "read",
            read_version=int(new_reply),
        )
        session.add(conversation)
    else:
        conversation = update_owned_conversation(
            session,
            conversation.id,
            user_id,
            updated_at=assistant_message_time,
            new_reply=new_reply,
        )
        if conversation is None:
            session.rollback()
            raise HTTPException(status_code=404, detail="Conversation not found")

    assistant_id = identifier("assistant")
    session.add_all(
        [
            Message(
                id=identifier("user"),
                conversation_id=conversation.id,
                role="user",
                content=request.question,
                citations=[{"request_fingerprint": fingerprint}] if fingerprint else None,
                created_at=user_message_time,
            ),
            Message(
                id=assistant_id,
                conversation_id=conversation.id,
                role="assistant",
                content=content,
                citations=citations,
                web_answer=web_answer,
                stop_details=stop_details,
                pending_web_question=pending_web_question,
                reply_read_state=ConversationReadState.model_validate(conversation).model_dump() if new_reply else None,
                created_at=assistant_message_time,
            ),
        ]
    )
    return conversation, assistant_id


@router.post("/questions/{request_id}/stop", response_model=QuestionResponse)
def stop_question(request_id: UUID, user: Annotated[AuthenticatedUser, Depends(require_chat_user)]):
    with SessionLocal() as session, session.begin():
        # Competing DELETEs serialize across backend processes. Only the winner
        # may create the message pair, and its commit publishes both together.
        draft = session.scalar(delete(QuestionDraft).where(*draft_key(user.id, request_id)).returning(QuestionDraft))
        if draft is None:
            saved = session.get(Message, turn_message_id(user.id, request_id, "assistant"))
            if saved is None or get_owned_conversation(session, saved.conversation_id, user.id) is None:
                raise HTTPException(status_code=404, detail="Question not found")
            return saved_response(saved)
        request = QuestionRequest.model_validate(draft.payload)
        conversation = None
        if request.conversation_id:
            conversation = get_owned_conversation(session, request.conversation_id, user.id)
            if conversation is None:
                raise HTTPException(status_code=404, detail="Conversation not found")
        content = draft.snapshot["answer"]
        details = {key: draft.snapshot[key] for key in ("retrieved_sources", "retrieved_web_sources", "progress_stage")
                   if key in draft.snapshot}
        details["status"] = "stopped"
        citations = draft.snapshot.get("sources", [])
        web_answer = draft.snapshot.get("web_answer")
        conversation, assistant_id = _save_pair(
            session, user.id, request, conversation, request.diverse_answers, bool(request.web_search_enabled),
            request_id, question_fingerprint(request), content=content, citations=citations,
            web_answer=web_answer, stop_details=details,
        )
        session.flush()
        stop_turn(session, user.id, request_id, assistant_id)
        return QuestionResponse(answer=content, sources=citations, conversation_id=conversation.id,
                                web_answer=web_answer, **details)


@router.post(
    "/documents",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin)],
)
def upload_document(
    file: UploadFile | None = File(default=None),
    category: Annotated[MetadataValue, Form()] = None,
    audience: Annotated[MetadataValue, Form()] = None,
) -> dict[str, str | int]:
    if file is None or not file.filename or not file.filename.strip():
        raise HTTPException(status_code=400, detail="Filename is required")
    if file.content_type not in ALLOWED_MIME_TYPES:
        raise HTTPException(status_code=415, detail="Unsupported MIME type")

    content = file.file.read(MAX_FILE_SIZE + 1)
    if not content:
        raise HTTPException(status_code=400, detail="File must not be empty")
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(status_code=413, detail="File exceeds 10 MiB")

    session = SessionLocal()
    try:
        metadata = {key: value for key, value in {"category": category, "audience": audience}.items() if value is not None}
        document = ingest_document(session, file.filename, file.content_type, content, **metadata)
        return {
            "document_id": str(document.id),
            "filename": document.filename,
            "chunk_count": len(document.chunks),
        }
    except DuplicateFile as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (OCRUnavailable, OCRFailed) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except SQLAlchemyError as error:
        raise HTTPException(status_code=503, detail="Database unavailable") from error
    except (APIError, GoogleGenerativeAIError, RuntimeError, OSError) as error:
        raise HTTPException(
            status_code=503, detail=ingestion_error_detail(error) or "Ingestion is unavailable",
        ) from error
    finally:
        session.close()
