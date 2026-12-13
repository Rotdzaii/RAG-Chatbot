from datetime import date, datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import Response
from google.genai.errors import APIError
from langchain_google_genai._common import GoogleGenerativeAIError
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from auth import require_admin
from database import SessionLocal
from rag.file_identity import DuplicateFile
from rag.ingestion import SourceEmbeddingError, ingest_document, ingestion_error_detail
from rag.source_health import index_health, openrouter_budget
from rag.ocr import OCRFailed, OCRUnavailable
from rag.knowledge_sources import get_knowledge_source, list_knowledge_sources
from rag.models import Document, SourceFileVersion
from rag.source_file_router import source_file_response
from rag.source_metadata import MetadataFilter, SourceMetadata, SourceMetadataPatch
from rag.source_lifecycle import (
    SourceChanged,
    SourceNotFound,
    SourceTypeMismatch,
    delete_source,
    reindex_paused_source,
    replace_source,
)
from rag.url_sources import (
    SourceFetchError,
    SourceTooLarge,
    SourceURLValidationError,
    UnsupportedSourceType,
    fetch_source,
    normalize_source_url,
)


router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)


@router.get("/rag-health")
def get_index_health(response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        with SessionLocal() as session:
            return index_health(session)
    except SQLAlchemyError as error:
        raise HTTPException(status_code=503, detail="Database unavailable") from error


@router.get("/openrouter-budget")
def get_openrouter_budget(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return openrouter_budget()


class KnowledgeSourceItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: str
    mime_type: str
    source_type: str
    source_url: str | None
    category: str | None
    audience: str | None
    content_hash: str | None
    published_at: datetime | None
    last_checked_at: datetime | None
    effective_from: date | None
    effective_to: date | None
    created_at: datetime
    updated_at: datetime
    chunk_count: int
    is_active: bool
    openrouter_reindex_required: bool = False


class KnowledgeSourceResponse(BaseModel):
    items: list[KnowledgeSourceItem]
    total: int
    limit: int
    offset: int


class URLSourceRequest(SourceMetadata):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=2048)


class SourceMutationResponse(BaseModel):
    document_id: UUID
    filename: str
    chunk_count: int
    status: Literal["updated", "unchanged"]


MAX_FILE_SIZE = 10 * 1024 * 1024
ALLOWED_FILE_MIME_TYPES = {"application/pdf", "text/plain"}


def _replacement_response(result: object) -> SourceMutationResponse:
    return SourceMutationResponse.model_validate(result, from_attributes=True)


def _mutation_error(error: Exception) -> HTTPException:
    if isinstance(error, (OCRUnavailable, OCRFailed)):
        return HTTPException(status_code=503, detail=str(error))
    if isinstance(error, SourceNotFound):
        return HTTPException(status_code=404, detail="Knowledge source not found")
    if isinstance(error, SourceTypeMismatch):
        return HTTPException(status_code=409, detail="Source is not a file")
    if isinstance(error, SourceChanged):
        return HTTPException(status_code=409, detail="Source changed during re-index; retry")
    if isinstance(error, ValueError):
        return HTTPException(status_code=422, detail=str(error))
    if isinstance(error, SQLAlchemyError):
        return HTTPException(status_code=503, detail="Database unavailable")
    return HTTPException(
        status_code=503, detail=ingestion_error_detail(error) or "Source update is unavailable",
    )


@router.post("/knowledge-sources/url", status_code=status.HTTP_201_CREATED)
def upload_url_source(request: URLSourceRequest) -> dict[str, str | int]:
    try:
        normalized = normalize_source_url(request.url)
    except SourceURLValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    # Avoid spending embedding quota on a URL already in the database. The
    # unique source_url constraint still handles concurrent uploads.
    session = SessionLocal()
    try:
        existing = session.scalar(
            select(Document.id).where(Document.source_url == normalized)
        )
        if existing is not None:
            raise HTTPException(status_code=409, detail="Source URL already exists")
    except SQLAlchemyError as error:
        raise HTTPException(status_code=503, detail="Database unavailable") from error
    finally:
        session.close()

    try:
        fetched = fetch_source(normalized)
    except UnsupportedSourceType as error:
        raise HTTPException(status_code=415, detail=str(error)) from error
    except SourceTooLarge as error:
        raise HTTPException(status_code=413, detail=str(error)) from error
    except SourceFetchError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error

    session = SessionLocal()
    try:
        document = ingest_document(
            session,
            fetched.filename,
            fetched.mime_type,
            fetched.content,
            source_url=fetched.url,
            **request.model_dump(include={"category", "audience"}, exclude_none=True),
        )
        return {
            "document_id": str(document.id),
            "filename": document.filename,
            "chunk_count": len(document.chunks),
        }
    except (OCRUnavailable, OCRFailed) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except IntegrityError as error:
        raise HTTPException(status_code=409, detail="Source URL already exists") from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except SQLAlchemyError as error:
        raise HTTPException(status_code=503, detail="Database unavailable") from error
    except (APIError, GoogleGenerativeAIError, RuntimeError) as error:
        raise HTTPException(
            status_code=503, detail=ingestion_error_detail(error) or "Ingestion is unavailable",
        ) from error
    finally:
        session.close()


@router.get("/knowledge-sources/{source_id}/file", response_class=Response)
def download_file_source(source_id: UUID) -> Response:
    session = SessionLocal()
    try:
        # Choose a stored copy matching the document's current bytes and filename.
        row = session.execute(
            select(SourceFileVersion, Document.filename)
            .join(SourceFileVersion.document)
            .where(
                Document.id == source_id,
                Document.source_type == "file",
                Document.content_hash == SourceFileVersion.content_hash,
                Document.mime_type == SourceFileVersion.mime_type,
            )
            .order_by(SourceFileVersion.created_at.desc(), SourceFileVersion.id.desc())
            .limit(1)
        ).one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="Source file not found")
        version, filename = row
        return source_file_response(version, download_filename=filename)
    except SQLAlchemyError as error:
        raise HTTPException(status_code=503, detail="Source file is unavailable") from error
    finally:
        session.close()


@router.put("/knowledge-sources/{source_id}/file", response_model=SourceMutationResponse)
def replace_file_source(
    source_id: UUID,
    file: UploadFile | None = File(default=None),
) -> SourceMutationResponse:
    if file is None or not file.filename or not file.filename.strip():
        raise HTTPException(status_code=400, detail="Filename is required")
    if file.content_type not in ALLOWED_FILE_MIME_TYPES:
        raise HTTPException(status_code=415, detail="Unsupported MIME type")
    content = file.file.read(MAX_FILE_SIZE + 1)
    if not content:
        raise HTTPException(status_code=400, detail="File must not be empty")
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(status_code=413, detail="File exceeds 10 MiB")

    session = SessionLocal()
    try:
        result = replace_source(
            session, source_id, filename=file.filename,
            mime_type=file.content_type, content=content,
        )
        return _replacement_response(result)
    except DuplicateFile as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (SourceNotFound, SourceTypeMismatch, SourceChanged, ValueError,
            SQLAlchemyError, APIError, GoogleGenerativeAIError, RuntimeError, OSError) as error:
        raise _mutation_error(error) from error
    finally:
        session.close()


@router.delete("/knowledge-sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_knowledge_source(source_id: UUID, paused_only: bool = False) -> None:
    session = SessionLocal()
    try:
        if not delete_source(session, source_id, paused_only=paused_only):
            raise HTTPException(status_code=404, detail="Knowledge source not found")
    except SourceChanged as error:
        raise HTTPException(status_code=409, detail="Source is active. Refresh the list.") from error
    except SQLAlchemyError as error:
        raise HTTPException(status_code=503, detail="Database unavailable") from error
    finally:
        session.close()


@router.get("/knowledge-sources", response_model=KnowledgeSourceResponse)
def get_knowledge_sources(
    source_type: Literal["file", "url"] | None = Query(default=None),
    category: Annotated[MetadataFilter, Query()] = None,
    audience: Annotated[MetadataFilter, Query()] = None,
    is_active: bool | None = Query(default=None),
    filename: str | None = Query(default=None, max_length=255),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> KnowledgeSourceResponse:
    session = SessionLocal()
    try:
        page = list_knowledge_sources(
            session,
            source_type=source_type,
            category=category,
            audience=audience,
            is_active=is_active,
            filename=filename,
            limit=limit,
            offset=offset,
        )
        return KnowledgeSourceResponse(
            items=[KnowledgeSourceItem.model_validate(item) for item in page.items],
            total=page.total,
            limit=page.limit,
            offset=page.offset,
        )
    except SQLAlchemyError as error:
        raise HTTPException(
            status_code=503, detail="Knowledge sources are unavailable"
        ) from error
    finally:
        session.close()


@router.get("/knowledge-sources/{source_id}", response_model=KnowledgeSourceItem)
def get_knowledge_source_detail(source_id: UUID) -> KnowledgeSourceItem:
    session = SessionLocal()
    try:
        source = get_knowledge_source(session, source_id)
        if source is None:
            raise HTTPException(status_code=404, detail="Knowledge source not found")
        return KnowledgeSourceItem.model_validate(source)
    except SQLAlchemyError as error:
        raise HTTPException(
            status_code=503, detail="Knowledge sources are unavailable"
        ) from error
    finally:
        session.close()


class SourceStatusPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    is_active: StrictBool
    reindex_openrouter: StrictBool = False


class SourceStatusResponse(BaseModel):
    id: UUID
    is_active: bool
    updated_at: datetime


@router.patch("/knowledge-sources/{source_id}/status", response_model=SourceStatusResponse)
def patch_source_status(source_id: UUID, request: SourceStatusPatch) -> SourceStatusResponse:
    session = SessionLocal()
    try:
        source = session.scalar(select(Document).where(Document.id == source_id).with_for_update())
        if source is None:
            raise HTTPException(status_code=404, detail="Knowledge source not found")
        if source.is_active != request.is_active:
            # Recheck the same prerequisites displayed to the admin under the document lock.
            paused = get_knowledge_source(session, source_id) if request.is_active else None
            if paused and paused.openrouter_reindex_required:
                if not request.reindex_openrouter:
                    raise HTTPException(status_code=409, detail="OpenRouter reindex required")
                source = reindex_paused_source(session, source)
            source.is_active = request.is_active
            source.updated_at = datetime.now(timezone.utc)
        response = SourceStatusResponse(id=source.id, is_active=source.is_active, updated_at=source.updated_at)
        session.commit()
        return response
    except SourceChanged as error:
        session.rollback()
        raise HTTPException(status_code=409, detail="Source changed or has no indexed text") from error
    except SourceEmbeddingError as error:
        session.rollback()
        raise HTTPException(status_code=503, detail=ingestion_error_detail(error)) from error
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(status_code=503, detail="Source status update is unavailable") from error
    finally:
        session.close()


class SourceMetadataResponse(BaseModel):
    id: UUID
    category: str | None
    audience: str | None
    updated_at: datetime


@router.patch("/knowledge-sources/{source_id}/metadata", response_model=SourceMetadataResponse)
def patch_source_metadata(source_id: UUID, request: SourceMetadataPatch) -> SourceMetadataResponse:
    session = SessionLocal()
    try:
        source = session.scalar(select(Document).where(Document.id == source_id).with_for_update())
        if source is None:
            raise HTTPException(status_code=404, detail="Knowledge source not found")
        for key, value in request.model_dump(exclude_unset=True).items():
            setattr(source, key, value)
        source.updated_at = datetime.now(timezone.utc)
        response = SourceMetadataResponse(
            id=source.id, category=source.category, audience=source.audience,
            updated_at=source.updated_at,
        )
        session.commit()
        return response
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(status_code=503, detail="Source metadata update is unavailable") from error
    finally:
        session.close()
