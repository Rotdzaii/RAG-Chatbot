"""Admin-only file replacement and source deletion within database transactions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from typing import Literal
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from rag.file_identity import check_file
from rag.index_provenance import current_chunking_profile, current_embedding_profile
from rag.ingestion import _build_chunk, _prepare_chunks, create_source_file_version, embed_chunk_texts
from rag.models import Chunk, Document, SourceFileVersion
from rag.pdf_memory import log_pdf_memory
from rag.source_files import check_source_file_write, cleanup_version, store_source_file


class SourceNotFound(Exception):
    pass


class SourceTypeMismatch(Exception):
    pass


class SourceChanged(Exception):
    """Another writer changed the source during embedding; retry from fresh data."""


@dataclass(frozen=True, slots=True)
class ReplacementResult:
    document_id: UUID
    filename: str
    chunk_count: int
    status: Literal["unchanged", "updated"]


def _chunk_count(session: Session, source_id: UUID) -> int:
    return int(session.scalar(select(func.count(Chunk.id)).where(Chunk.document_id == source_id)) or 0)


def _is_current(document: Document, *, digest: str, mime_type: str, profile: str) -> bool:
    return (
        document.content_hash == digest
        and document.mime_type == mime_type
        and document.embedding_profile == profile
        and document.chunking_profile == current_chunking_profile(document.mime_type)
    )


def reindex_paused_source(session: Session, source: Document) -> Document:
    """Re-embed stored text without changing chunk IDs, pages or source versions."""
    source_id = source.id
    before = (source.updated_at, source.content_hash, source.embedding_profile)
    rows = select(Chunk.id, Chunk.content).where(Chunk.document_id == source_id).order_by(Chunk.chunk_index)
    snapshot = session.execute(rows).all()
    if not snapshot:
        raise SourceChanged()
    session.rollback()  # release the source lock during provider calls
    vectors = []
    for start in range(0, len(snapshot), 32):
        vectors.extend(embed_chunk_texts([row.content for row in snapshot[start:start + 32]]))

    current = session.scalar(select(Document).where(Document.id == source_id).with_for_update())
    if (current is None or current.is_active
            or (current.updated_at, current.content_hash, current.embedding_profile) != before
            or session.execute(rows.with_for_update()).all() != snapshot):
        raise SourceChanged()
    session.execute(update(Chunk), [
        {"id": row.id, "embedding": vector} for row, vector in zip(snapshot, vectors, strict=True)
    ])
    current.embedding_profile = current_embedding_profile()
    return current


def replace_source(
    session: Session,
    source_id: UUID,
    *,
    filename: str,
    mime_type: str,
    content: bytes,
) -> ReplacementResult:
    """Preserve the file's document ID and atomically replace its chunks.

    A short initial transaction avoids embeddings when the stored bytes and
    indexing profiles already match. Embedding runs outside a row lock. A
    second locked read rejects concurrent changes rather than overwriting them.
    """
    if not filename.strip() or len(filename) > 255:
        raise ValueError("Invalid filename")
    digest = sha256(content).hexdigest()
    profile = current_embedding_profile()
    stored_version: SourceFileVersion | None = None
    stored = False

    try:
        document = session.scalar(select(Document).where(Document.id == source_id).with_for_update())
        if document is None:
            raise SourceNotFound()
        if document.source_type != "file":
            raise SourceTypeMismatch()
        current = _is_current(document, digest=digest, mime_type=mime_type, profile=profile)
        check_file(session, filename, digest, exclude=source_id, lock=current)
        initial_state = (
            document.content_hash,
            document.mime_type,
            document.embedding_profile,
            document.chunking_profile,
        )
        if current:
            count = _chunk_count(session, source_id)
            if count:
                version_added = False
                if session.scalar(
                    select(Chunk.id)
                    .where(Chunk.document_id == source_id)
                    .where(Chunk.source_file_version_id.is_(None))
                    .limit(1)
                ) is not None:
                    # An unchanged legacy file can acquire its original bytes
                    # without re-embedding or replacing its existing chunks.
                    stored_version = create_source_file_version(
                        filename, mime_type, digest, len(content), document_id=source_id,
                    )
                    check_source_file_write()
                    store_source_file(
                        stored_version.id, mime_type, content, object_key=stored_version.storage_object_key,
                    )
                    stored = True
                    session.add(stored_version)
                    session.execute(
                        update(Chunk).where(Chunk.document_id == source_id)
                        .values(source_file_version_id=stored_version.id)
                    )
                    version_added = True
                filename_changed = document.filename != filename
                if filename_changed:
                    document.filename = filename
                    document.updated_at = datetime.now(timezone.utc)
                result = ReplacementResult(
                    document_id=source_id,
                    filename=filename,
                    chunk_count=count,
                    status="updated" if filename_changed or version_added else "unchanged",
                )
                session.commit()
                return result

        # Do not hold a database row lock while extraction or embedding runs.
        session.rollback()
        check_source_file_write()
        chunks, page_spans, embeddings = _prepare_chunks(content, mime_type, is_url=False)

        document = session.scalar(select(Document).where(Document.id == source_id).with_for_update())
        if document is None:
            raise SourceNotFound()
        if document.source_type != "file":
            raise SourceTypeMismatch()
        if _is_current(document, digest=digest, mime_type=mime_type, profile=profile):
            # Another request finished the same update while we were embedding.
            count = _chunk_count(session, source_id)
            if count:
                session.commit()
                return ReplacementResult(source_id, document.filename, count, "unchanged")
        if (
            document.content_hash,
            document.mime_type,
            document.embedding_profile,
            document.chunking_profile,
        ) != initial_state:
            raise SourceChanged()

        check_file(session, filename, digest, exclude=source_id, lock=True)
        stored_version = create_source_file_version(
            filename, mime_type, digest, len(content), document_id=source_id,
        )
        if mime_type == "application/pdf":
            log_pdf_memory("storage")
        store_source_file(
            stored_version.id, mime_type, content, object_key=stored_version.storage_object_key,
        )
        stored = True
        session.add(stored_version)

        # The DELETE is executed before INSERTs in the *same* transaction so
        # the (document_id, chunk_index) uniqueness constraint cannot collide.
        session.execute(delete(Chunk).where(Chunk.document_id == source_id))
        new_chunks = [
            _build_chunk(index, chunk, embedding, page_spans)
            for index, (chunk, embedding) in enumerate(zip(chunks, embeddings))
        ]
        for chunk in new_chunks:
            chunk.document_id = source_id
            chunk.source_file_version_id = stored_version.id
            chunk.source_file_version = stored_version
        session.add_all(new_chunks)
        document.filename = filename
        document.mime_type = mime_type
        document.content_hash = digest
        document.embedding_profile = profile
        document.chunking_profile = current_chunking_profile(mime_type)
        document.updated_at = datetime.now(timezone.utc)
        if mime_type == "application/pdf":
            log_pdf_memory("commit")
        session.commit()
    except Exception:
        session.rollback()
        if stored and stored_version is not None:
            cleanup_version(stored_version.id, mime_type, object_key=stored_version.storage_object_key)
        raise

    if mime_type == "application/pdf":
        log_pdf_memory("replaced")
    return ReplacementResult(source_id, filename, len(new_chunks), "updated")


def delete_source(session: Session, source_id: UUID, *, paused_only: bool = False) -> bool:
    """Delete a document and its chunks in one transaction."""
    try:
        document = session.scalar(select(Document).where(Document.id == source_id).with_for_update())
        if document is None:
            session.rollback()
            return False
        if paused_only and document.is_active:
            raise SourceChanged()
        file_versions = [
            (version.id, version.mime_type, version.storage_object_key)
            for version in document.file_versions
        ]
        session.delete(document)
        session.commit()
        for version_id, mime_type, object_key in file_versions:
            cleanup_version(version_id, mime_type, object_key=object_key)
        return True
    except Exception:
        session.rollback()
        raise
