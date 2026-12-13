from contextlib import suppress
from datetime import datetime
import re
from typing import Literal
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import case, delete, select, update
from sqlalchemy.orm import Session

from rag.models import Chunk, Conversation, Document, Message
from rag.query_contract import (
    HISTORY_MAX_CHARACTERS,
    HISTORY_MAX_MESSAGES,
    HISTORY_MAX_TURNS,
    WEB_ANSWER_LABEL,
    HistoryMessage,
    PreviousAnswer,
    SourcePointer,
)


ReadAction = Literal["unread", "read", "opened", "visible_reply"]

AUTO_TITLE_MAX_LENGTH = 80
GROUNDING_EXPIRED = "Kết quả tra cứu web đã hết hạn khi xem lại cuộc trò chuyện."
_PREVIOUS_USER_MESSAGE_QUESTION = re.compile(
    r"(?:(?:tớ|mình|tôi|em) (?:vừa|mới) (?:chat|nhắn|gửi) (?:cái gì|gì)"
    r"|tin nhắn trước (?:câu này|đó) (?:tớ|mình|tôi|em) gửi là gì)"
)


def create_title_from_question(question: str) -> str:
    normalized = " ".join(question.split())
    if len(normalized) <= AUTO_TITLE_MAX_LENGTH:
        return normalized
    return f"{normalized[: AUTO_TITLE_MAX_LENGTH - 1].rstrip()}…"


def list_owned_conversations(
    session: Session, user_id: UUID
) -> list[Conversation]:
    statement = (
        select(Conversation)
        .where(Conversation.user_id == user_id)
        .order_by(
            Conversation.is_pinned.desc(),
            Conversation.updated_at.desc(),
        )
    )
    return list(session.scalars(statement))


def get_owned_conversation(
    session: Session, conversation_id: UUID, user_id: UUID
) -> Conversation | None:
    statement = select(Conversation).where(
        Conversation.id == conversation_id,
        Conversation.user_id == user_id,
    )
    return session.scalar(statement)


def list_owned_messages(
    session: Session, conversation_id: UUID, user_id: UUID
) -> list[Message] | None:
    if get_owned_conversation(session, conversation_id, user_id) is None:
        return None

    statement = (
        select(Message)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Message.conversation_id == conversation_id)
        .where(Conversation.user_id == user_id)
        .order_by(Message.created_at.asc())
    )
    return list(session.scalars(statement))


def recall_previous_user_message(
    session: Session, question: str, conversation_id: UUID | None, user_id: UUID,
) -> str | None:
    normalized = " ".join(question.casefold().split()).rstrip(" ?!.")
    if not _PREVIOUS_USER_MESSAGE_QUESTION.fullmatch(normalized):
        return None
    if conversation_id is not None:
        # Read the original user text, which can exceed the model history budget.
        previous = session.scalar(
            select(Message.content)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(Message.conversation_id == conversation_id, Conversation.user_id == user_id, Message.role == "user")
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
        )
        if previous is not None:
            return f"Cậu vừa gửi “{previous}”."
    return "Cậu chưa gửi tin nhắn nào trước đó trong cuộc trò chuyện này."


def _cited_chunk_ids(message: Message) -> set[UUID]:
    ids = set()
    for citation in getattr(message, "citations", None) or ():
        chunk_id = citation.get("chunk_id") if isinstance(citation, dict) else None
        if isinstance(chunk_id, str):
            with suppress(ValueError):
                ids.add(UUID(chunk_id))
    return ids


def _previous_answer(message: Message) -> PreviousAnswer | None:
    if message.role != "assistant" or getattr(message, "stop_details", None):
        return None
    sources = []
    for item in getattr(message, "citations", None) or ():
        if not isinstance(item, dict) or item.get("kind") == "web":
            continue
        with suppress(ValidationError):
            sources.append(SourcePointer.model_validate(item))
    if not sources or len({s.citation for s in sources}) != len(sources):
        return None
    return PreviousAnswer(message.content, tuple(sources))


def load_owned_history(
    session: Session,
    conversation_id: UUID,
    user_id: UUID,
    *,
    max_messages: int = HISTORY_MAX_MESSAGES,
    max_characters: int = HISTORY_MAX_CHARACTERS,
) -> tuple[list[HistoryMessage], PreviousAnswer | None]:
    statement = (
        select(Message)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Message.conversation_id == conversation_id)
        .where(Conversation.user_id == user_id)
        .order_by(Message.created_at.desc())
        .limit(max_messages)
    )
    newest_first = list(session.scalars(statement))[:max_messages]
    # Capture just the immediate turn before filtering. Never fall back to
    # older sources if this answer was stopped, uncited or has since expired.
    previous = _previous_answer(newest_first[0]) if newest_first else None
    history_with_sources = []
    for message in reversed(newest_first):
        if message.role not in {"user", "assistant"}:
            continue
        # Incomplete model text stays visible in history but cannot ground a follow-up.
        if getattr(message, "stop_details", None):
            continue
        content = message.content
        if message.role == "assistant":
            # Combined legacy web text remains visible to the owner but is not
            # included in the internal evidence used for a follow-up.
            if any(isinstance(source, dict) and source.get("kind") == "web"
                   for source in getattr(message, "citations", None) or ()):
                prefix, marker, _ = content.partition(f"**{WEB_ANSWER_LABEL}**\n\n")
                content = prefix.rstrip() if marker else ""
            elif content.endswith(GROUNDING_EXPIRED):
                content = content.removesuffix(GROUNDING_EXPIRED).rstrip()
        if content.strip():
            chunk_ids = _cited_chunk_ids(message) if message.role == "assistant" else set()
            history_with_sources.append((HistoryMessage(
                role=message.role, content=content,
                pending_web_question=getattr(message, "pending_web_question", None) if message.role == "assistant" else None,
            ), chunk_ids))

    # Replacing a source gives it new chunk IDs. Keep archived turns for
    # display, but omit outdated assistant claims from query resolution.
    cited_ids = {chunk_id for _, chunk_ids in history_with_sources for chunk_id in chunk_ids}
    active_ids = set()
    if cited_ids:
        active_chunks = select(Chunk.id).join(Chunk.document).where(
            Chunk.id.in_(cited_ids), Document.is_active.is_(True)
        )
        active_ids = set(session.scalars(active_chunks))
    messages = [message for message, chunk_ids in history_with_sources if chunk_ids <= active_ids]

    while len(messages) > 2 and sum(len(item.content) for item in messages) > max_characters:
        remove_count = (
            2
            if messages[0].role == "user" and messages[1].role == "assistant"
            else 1
        )
        del messages[:remove_count]

    if messages and sum(len(item.content) for item in messages) > max_characters:
        remaining = max_characters
        bounded: list[HistoryMessage] = []
        for index, message in enumerate(messages):
            messages_left = len(messages) - index
            allowance = remaining // messages_left
            if allowance <= 0:
                break
            content = message.content[:allowance]
            bounded.append(HistoryMessage(role=message.role, content=content, pending_web_question=message.pending_web_question))
            remaining -= len(content)
        messages = bounded

    return messages, previous


def update_owned_conversation(
    session: Session,
    conversation_id: UUID,
    user_id: UUID,
    *,
    title: str | None = None,
    is_pinned: bool | None = None,
    diverse_answers: bool | None = None,
    web_search_enabled: bool | None = None,
    updated_at: datetime,
    new_reply: bool = False,
) -> Conversation | None:
    values: dict[str, object] = {"updated_at": updated_at}
    if title is not None:
        values["title"] = title
    if is_pinned is not None:
        values["is_pinned"] = is_pinned
    if diverse_answers is not None:
        values["diverse_answers"] = diverse_answers
    if web_search_enabled is not None:
        values["web_search_enabled"] = web_search_enabled
    if new_reply:
        # A deliberate unread marker stays in place until the user opens the conversation.
        values["read_status"] = case((Conversation.read_status == "manual", "manual"), else_="reply")
        values["read_version"] = Conversation.read_version + 1

    statement = (
        update(Conversation)
        .where(
            Conversation.id == conversation_id,
            Conversation.user_id == user_id,
        )
        .values(**values)
        .returning(Conversation)
        .execution_options(populate_existing=True)
    )
    return session.scalar(statement)


def update_owned_read_state(
    session: Session,
    conversation_id: UUID,
    user_id: UUID,
    action: ReadAction,
    version: int | None,
) -> Conversation | None:
    statement = update(Conversation).where(
        Conversation.id == conversation_id, Conversation.user_id == user_id,
    )
    if action in ("opened", "visible_reply"):
        # A stale read acknowledgement cannot clear a new reply or a manual marker.
        statement = statement.where(Conversation.read_version == version)
        if action == "visible_reply":
            statement = statement.where(Conversation.read_status == "reply")
        else:
            statement = statement.where(Conversation.read_status != "read")
    updated = session.scalar(statement.values(
        read_status="manual" if action == "unread" else "read",
        read_version=Conversation.read_version + 1,
    ).returning(Conversation))
    return updated if updated is not None else get_owned_conversation(session, conversation_id, user_id)


def delete_owned_conversation(
    session: Session, conversation_id: UUID, user_id: UUID
) -> bool:
    statement = (
        delete(Conversation)
        .where(
            Conversation.id == conversation_id,
            Conversation.user_id == user_id,
        )
        .returning(Conversation.id)
    )
    return session.scalar(statement) is not None
