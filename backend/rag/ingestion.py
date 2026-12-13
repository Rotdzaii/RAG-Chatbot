import logging
from hashlib import sha256
from uuid import UUID, uuid4

from google.genai.errors import APIError
from langchain_google_genai._common import GoogleGenerativeAIError
from sqlalchemy.orm import Session

from rag.chunking import TextChunk, chunk_pdf_page, chunk_text_with_offsets
from rag.embeddings import embed_documents
from rag.extraction import PageSpan, extract_content
from rag.file_identity import check_file
from rag.index_provenance import current_chunking_profile, current_embedding_profile
from rag.models import Chunk, Document, SourceFileVersion
from rag.pdf_memory import log_pdf_memory
from rag.provider_errors import MODEL_CALL_ERRORS, ProviderCallError, provider_error_kind, provider_failure, provider_status_code
from rag.source_files import (
    SourceFileWriteError, SourceFileWritesDisabled, check_source_file_write, cleanup_version,
    make_supabase_object_key, store_source_file,
)
from rag.source_metadata import normalize_metadata


MAX_URL_CHUNKS = 50
# Bound the transient provider JSON and normalized vector copies per request.
EMBEDDING_BATCH_SIZE = 64
logger = logging.getLogger("uvicorn.error")


class SourceEmbeddingError(RuntimeError):
    pass


def ingestion_error_detail(error: Exception) -> str | None:
    cause = error.__cause__ or error
    if isinstance(error, (SourceEmbeddingError, ProviderCallError, APIError, GoogleGenerativeAIError)):
        kind = provider_error_kind(cause)
        logger.warning("[RAG] ingestion stage=embedding exception=%s kind=%s status=%s",
                       type(cause).__name__, kind, provider_status_code(cause))
        if kind == "rate_limit":
            return "Embedding rate limited"
        reason = provider_failure(cause)
        return f"Embedding {reason}" if reason else "Embedding unavailable"
    if isinstance(error, SourceFileWritesDisabled):
        logger.warning("[RAG] ingestion stage=storage reason=writes_disabled")
        return "Source file storage is read-only"
    if isinstance(error, SourceFileWriteError):
        logger.warning("[RAG] ingestion stage=storage exception=%s", type(cause).__name__)
        return "Source file storage write failed"
    return None


def _chunk_page_range(
    chunk: TextChunk, page_spans: tuple[PageSpan, ...]
) -> tuple[int | None, int | None]:
    pages = [
        span.page_number
        for span in page_spans
        if chunk.start_offset < span.end_offset
        and chunk.end_offset > span.start_offset
    ]
    if not pages:
        return None, None
    return pages[0], pages[-1]


def _build_chunk(
    index: int,
    chunk: TextChunk,
    embedding: list[float],
    page_spans: tuple[PageSpan, ...],
) -> Chunk:
    page_start, page_end = _chunk_page_range(chunk, page_spans)
    return Chunk(
        chunk_index=index,
        content=chunk.content,
        embedding=embedding,
        page_start=page_start,
        page_end=page_end,
    )


def _prepare_chunks(
    content: bytes, mime_type: str, *, is_url: bool
) -> tuple[list[TextChunk], tuple[PageSpan, ...], list[list[float]]]:
    extracted = extract_content(content, mime_type)
    if extracted.page_spans:
        chunks = [
            TextChunk(chunk.content, span.start_offset + chunk.start_offset, span.start_offset + chunk.end_offset)
            for span in extracted.page_spans
            for chunk in chunk_pdf_page(extracted.text[span.start_offset:span.end_offset])
        ]
    else:
        chunks = chunk_text_with_offsets(extracted.text)
    if is_url and len(chunks) > MAX_URL_CHUNKS:
        raise ValueError("URL source exceeds 50 chunks")
    spans = extracted.page_spans
    del extracted
    if mime_type == "application/pdf":
        log_pdf_memory("embedding")
    embeddings = embed_chunk_texts([chunk.content for chunk in chunks])
    if mime_type == "application/pdf":
        log_pdf_memory("embedded")
    return chunks, spans, embeddings


def embed_chunk_texts(texts: list[str]) -> list[list[float]]:
    try:
        embeddings = []
        for start in range(0, len(texts), EMBEDDING_BATCH_SIZE):
            batch = texts[start:start + EMBEDDING_BATCH_SIZE]
            vectors = embed_documents(batch)
            if len(vectors) != len(batch):
                raise ValueError("Chunk and embedding counts must match")
            embeddings.extend(vectors)
    except (*MODEL_CALL_ERRORS, APIError, GoogleGenerativeAIError, RuntimeError, ValueError) as error:
        raise SourceEmbeddingError("Could not create the document embeddings") from error
    return embeddings


def create_source_file_version(
    filename: str, mime_type: str, content_hash: str, byte_size: int,
    *, document_id: UUID | None = None,
) -> SourceFileVersion:
    version_id = uuid4()
    return SourceFileVersion(
        id=version_id,
        document_id=document_id,
        mime_type=mime_type,
        content_hash=content_hash,
        byte_size=byte_size,
        storage_object_key=make_supabase_object_key(filename, version_id, mime_type),
    )


def ingest_document(
    session: Session,
    filename: str,
    mime_type: str,
    content: bytes,
    *,
    source_url: str | None = None,
    category: str | None = None,
    audience: str | None = None,
) -> Document:
    if not filename.strip():
        raise ValueError("Filename must not be blank")

    category = normalize_metadata(category)
    audience = normalize_metadata(audience)
    digest = sha256(content).hexdigest()
    if source_url is None:
        check_source_file_write()
        # Finish the read before OCR and any external embedding calls.
        if session.in_transaction():
            check_file(session, filename, digest)
        else:
            with session.begin():
                check_file(session, filename, digest)
    chunks, page_spans, embeddings = _prepare_chunks(
        content, mime_type, is_url=source_url is not None
    )

    file_version = (
        create_source_file_version(filename, mime_type, digest, len(content))
        if source_url is None else None
    )
    document = Document(
        filename=filename,
        mime_type=mime_type,
        content_hash=digest,
        source_type="url" if source_url is not None else "file",
        source_url=source_url,
        category=category,
        audience=audience,
        embedding_profile=current_embedding_profile(),
        chunking_profile=current_chunking_profile(mime_type),
        file_versions=[file_version] if file_version is not None else [],
        chunks=[
            _build_chunk(
                index,
                chunk,
                embedding,
                page_spans,
            )
            for index, (chunk, embedding) in enumerate(zip(chunks, embeddings))
        ],
    )
    if file_version is not None:
        for chunk in document.chunks:
            chunk.source_file_version_id = file_version.id
            chunk.source_file_version = file_version

    stored = False
    try:
        if file_version is not None:
            check_file(session, filename, digest, lock=True)
            if mime_type == "application/pdf":
                log_pdf_memory("storage")
            store_source_file(file_version.id, mime_type, content, object_key=file_version.storage_object_key)
            stored = True
        session.add(document)
        if mime_type == "application/pdf":
            log_pdf_memory("commit")
        session.commit()
    except Exception:
        session.rollback()
        if stored and file_version is not None:
            cleanup_version(file_version.id, mime_type, object_key=file_version.storage_object_key)
        raise

    if mime_type == "application/pdf":
        log_pdf_memory("uploaded")
    return document
