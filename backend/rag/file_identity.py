"""Check current uploaded files, including paused sources, without fetching chunks."""
from hashlib import sha256
import unicodedata
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from rag.models import Document


class DuplicateFile(Exception):
    def __init__(self, kind: str, active: bool, filename: str):
        super().__init__(f"Duplicate file {kind} ({'active' if active else 'paused'}): {filename}")


def filename_key(filename: str) -> str:
    name = unicodedata.normalize("NFKC", filename).replace("\\", "/").rsplit("/", 1)[-1]
    return " ".join(name.split()).casefold()


def check_file(
    session: Session, filename: str, digest: str, *, exclude: UUID | None = None, lock: bool = False,
) -> None:
    key = filename_key(filename)
    if not key or len(filename) > 255:
        raise ValueError("Invalid filename")
    conn = session.connection()
    if lock and conn.dialect.name == "postgresql":
        # Concurrent uploads and replacements must check again in the write
        # transaction. Always take locks in the same order across workers.
        keys = sorted(int.from_bytes(sha256(value.encode()).digest()[:8], "big", signed=True)
                      for value in ("file:name:" + key, "file:sha256:" + digest))
        for value in keys:
            conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": value})

    # Compare Unicode names in Python independent of DB locale. Do not include
    # URL imports, archived versions of a document or the file being replaced.
    stmt = select(Document.filename, Document.is_active, Document.content_hash).where(
        Document.source_type == "file"
    )
    if exclude is not None:
        stmt = stmt.where(Document.id != exclude)
    conflict = None
    with conn.execute(stmt.execution_options(yield_per=256)) as rows:
        for name, active, stored_digest in rows:
            if stored_digest == digest:
                raise DuplicateFile("content", active, name)
            if filename_key(name) == key:
                conflict = DuplicateFile("name", active, name)
    if conflict is not None:
        raise conflict
