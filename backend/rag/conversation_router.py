from datetime import datetime, timezone
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator
from sqlalchemy.exc import SQLAlchemyError

from auth import AuthenticatedUser, require_chat_user
from database import SessionLocal
from rag.conversations import (
    ReadAction,
    delete_owned_conversation,
    get_owned_conversation,
    list_owned_conversations,
    list_owned_messages,
    update_owned_conversation,
    update_owned_read_state,
)
from rag.models import Conversation
from rag.external_answers import WebAnswer, legacy_web_answer
from rag.progress import Stage


router = APIRouter(prefix="/conversations", tags=["conversations"])
MAX_TITLE_LENGTH = 200
READ_VERSION_HEADER = "X-Conversation-Read-Version"


def _validate_title(value: str) -> str:
    title = value.strip()
    if not title:
        raise ValueError("Title must not be blank")
    if len(title) > MAX_TITLE_LENGTH:
        raise ValueError(f"Title must not exceed {MAX_TITLE_LENGTH} characters")
    return title


class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str

    _trim_title = field_validator("title")(_validate_title)


class ConversationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    is_pinned: bool | None = None
    diverse_answers: StrictBool | None = None
    web_search_enabled: StrictBool | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("Title must not be null")
        return _validate_title(value)

    @field_validator("is_pinned", "diverse_answers", "web_search_enabled")
    @classmethod
    def validate_flag(cls, value: bool | None) -> bool:
        if value is None:
            raise ValueError("Expected a boolean")
        return value

    @model_validator(mode="after")
    def require_update(self) -> "ConversationUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided")
        return self


class ConversationReadUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: ReadAction
    version: int | None = Field(default=None, ge=0, strict=True)

    @model_validator(mode="after")
    def require_viewed_version(self) -> "ConversationReadUpdate":
        if (self.action in ("opened", "visible_reply")) != (self.version is not None):
            raise ValueError("Only a viewed response requires a read version")
        return self


class ConversationReadState(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    read_status: Literal["read", "reply", "manual"] = "read"
    read_version: int = 0


class ConversationItem(ConversationReadState):
    id: UUID
    title: str
    is_pinned: bool
    diverse_answers: bool = False
    web_search_enabled: bool = False
    created_at: datetime
    updated_at: datetime


class MessageItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    conversation_id: UUID
    role: Literal["user", "assistant"]
    content: str
    citations: list[dict[str, Any]] | None
    web_answer: WebAnswer | None = Field(default=None, exclude_if=lambda value: value is None)
    status: Literal["stopped"] | None = Field(default=None, exclude_if=lambda value: value is None)
    progress_stage: Stage | None = Field(default=None, exclude_if=lambda value: value is None)
    retrieved_sources: list[dict] | None = Field(default=None, exclude_if=lambda value: value is None)
    retrieved_web_sources: list[dict] | None = Field(default=None, exclude_if=lambda value: value is None)
    created_at: datetime


def _unavailable(_error: SQLAlchemyError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Conversation history is unavailable",
    )


@router.get("", response_model=list[ConversationItem])
def get_conversations(
    authenticated_user: Annotated[AuthenticatedUser, Depends(require_chat_user)],
) -> list[ConversationItem]:
    session = SessionLocal()
    try:
        conversations = list_owned_conversations(session, authenticated_user.id)
        return [ConversationItem.model_validate(item) for item in conversations]
    except SQLAlchemyError as error:
        raise _unavailable(error) from error
    finally:
        session.close()


@router.post(
    "",
    response_model=ConversationItem,
    status_code=status.HTTP_201_CREATED,
)
def create_conversation(
    request: ConversationCreate,
    authenticated_user: Annotated[AuthenticatedUser, Depends(require_chat_user)],
) -> ConversationItem:
    session = SessionLocal()
    now = datetime.now(timezone.utc)
    conversation = Conversation(
        id=uuid4(),
        user_id=authenticated_user.id,
        title=request.title,
        is_pinned=False,
        diverse_answers=False,
        web_search_enabled=False,
        read_status="read",
        read_version=0,
        created_at=now,
        updated_at=now,
    )
    try:
        session.add(conversation)
        session.commit()
        return ConversationItem.model_validate(conversation)
    except SQLAlchemyError as error:
        session.rollback()
        raise _unavailable(error) from error
    finally:
        session.close()


@router.patch("/{conversation_id}", response_model=ConversationItem)
def patch_conversation(
    conversation_id: UUID,
    request: ConversationUpdate,
    authenticated_user: Annotated[AuthenticatedUser, Depends(require_chat_user)],
) -> ConversationItem:
    session = SessionLocal()
    try:
        conversation = update_owned_conversation(
            session,
            conversation_id,
            authenticated_user.id,
            title=request.title,
            is_pinned=request.is_pinned,
            diverse_answers=request.diverse_answers,
            web_search_enabled=request.web_search_enabled,
            updated_at=datetime.now(timezone.utc),
        )
        if conversation is None:
            session.rollback()
            raise HTTPException(status_code=404, detail="Conversation not found")
        session.commit()
        return ConversationItem.model_validate(conversation)
    except SQLAlchemyError as error:
        session.rollback()
        raise _unavailable(error) from error
    finally:
        session.close()


@router.patch("/{conversation_id}/read-state", response_model=ConversationReadState)
def patch_conversation_read_state(
    conversation_id: UUID,
    request: ConversationReadUpdate,
    authenticated_user: Annotated[AuthenticatedUser, Depends(require_chat_user)],
) -> ConversationReadState:
    with SessionLocal() as session:
        try:
            conversation = update_owned_read_state(
                session, conversation_id, authenticated_user.id, request.action, request.version,
            )
            if conversation is None:
                raise HTTPException(status_code=404, detail="Conversation not found")
            result = ConversationReadState.model_validate(conversation)
            session.commit()
            return result
        except SQLAlchemyError as error:
            raise _unavailable(error) from error


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_conversation(
    conversation_id: UUID,
    authenticated_user: Annotated[AuthenticatedUser, Depends(require_chat_user)],
) -> Response:
    session = SessionLocal()
    try:
        if not delete_owned_conversation(
            session, conversation_id, authenticated_user.id
        ):
            session.rollback()
            raise HTTPException(status_code=404, detail="Conversation not found")
        session.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except SQLAlchemyError as error:
        session.rollback()
        raise _unavailable(error) from error
    finally:
        session.close()


@router.get("/{conversation_id}/messages", response_model=list[MessageItem])
def get_conversation_messages(
    conversation_id: UUID,
    response: Response,
    authenticated_user: Annotated[AuthenticatedUser, Depends(require_chat_user)],
) -> list[MessageItem]:
    session = SessionLocal()
    try:
        conversation = get_owned_conversation(session, conversation_id, authenticated_user.id)
        if conversation is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        # Capture the version before the history read so an overlapping reply is never cleared prematurely.
        response.headers[READ_VERSION_HEADER] = str(conversation.read_version)
        messages = list_owned_messages(
            session, conversation_id, authenticated_user.id
        )
        if messages is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        result = []
        for message in messages:
            item = MessageItem.model_validate(message)
            if item.role == "assistant" and item.web_answer is None:
                item.web_answer = legacy_web_answer(item.citations)
            result.append(item.model_copy(update=getattr(message, "stop_details", None) or {}))
        return result
    except SQLAlchemyError as error:
        raise _unavailable(error) from error
    finally:
        session.close()
