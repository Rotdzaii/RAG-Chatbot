"""Private, immutable storage for newly uploaded PDF/TXT source versions."""

from hashlib import sha256
import logging
import os
from pathlib import Path
import re
import tempfile
from typing import Literal
from unicodedata import combining, normalize
from uuid import UUID

from config import settings
from rag.supabase_source_storage import get_supabase_source_storage, supabase_source_writes_allowed


_SUFFIXES = {"application/pdf": ".pdf", "text/plain": ".txt"}
_MAX_FILE_BYTES = 10 * 1024 * 1024
_MAX_SLUG_LENGTH = 100
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_Storage = Literal["local", "supabase"]
logger = logging.getLogger(__name__)


class SourceFileWriteError(OSError):
    pass


class SourceFileWritesDisabled(SourceFileWriteError):
    pass


def _uses_supabase(storage: _Storage | None = None) -> bool:
    return (storage or getattr(settings, "rag_source_file_storage", "local")) == "supabase"


def check_source_file_write() -> None:
    if not _uses_supabase():
        return
    if not supabase_source_writes_allowed():
        raise SourceFileWritesDisabled
    try:
        get_supabase_source_storage()
    except OSError as error:
        raise SourceFileWriteError from error


def store_source_file(
    version_id: UUID, mime_type: str, content: bytes, *, object_key: str | None = None,
) -> None:
    try:
        store_version(version_id, mime_type, content, object_key=object_key)
    except OSError as error:
        raise SourceFileWriteError from error


def _file_key(version_id: UUID, mime_type: str) -> str:
    return f"{version_id.hex}{_SUFFIXES[mime_type]}"


def make_supabase_object_key(filename: str, version_id: UUID, mime_type: str) -> str:
    basename = filename.replace("\\", "/").rsplit("/", 1)[-1]
    stem = basename.rsplit(".", 1)[0]
    folded = normalize("NFKD", stem.casefold().replace("đ", "d"))
    without_accents = "".join(char for char in folded if not combining(char))
    slug = re.sub(r"[^a-z0-9]+", "-", without_accents).strip("-")
    slug = slug[:_MAX_SLUG_LENGTH].rstrip("-") or "tai-lieu"
    return f"{slug}--{_file_key(version_id, mime_type)}"


def _supabase_object_key(version_id: UUID, mime_type: str, object_key: str | None) -> str:
    uuid_key = _file_key(version_id, mime_type)
    if object_key is None:
        return uuid_key
    slug, _, suffix = object_key.partition("--")
    if suffix != uuid_key or len(slug) > _MAX_SLUG_LENGTH or not _SLUG.fullmatch(slug):
        raise OSError("Invalid object key for source file version")
    return object_key


def source_file_directory() -> Path:
    configured = getattr(
        settings, "rag_source_file_dir",
        Path(__file__).resolve().parents[2] / "data" / "source_files",
    )
    return Path(configured).resolve()


def version_path(version_id: UUID, mime_type: str) -> Path:
    return source_file_directory() / _file_key(version_id, mime_type)


def store_version(
    version_id: UUID, mime_type: str, content: bytes,
    *, storage: _Storage | None = None, object_key: str | None = None,
) -> None:
    if _uses_supabase(storage):
        key = _supabase_object_key(version_id, mime_type, object_key)
        get_supabase_source_storage().store(key, mime_type, content)
        return

    destination = version_path(version_id, mime_type)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=destination.parent, prefix=".incoming-", delete=False
        ) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        # Link is atomic and fails if the immutable destination already exists.
        os.link(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def remove_version(version_id: UUID, mime_type: str, *, object_key: str | None = None) -> None:
    if _uses_supabase():
        key = _supabase_object_key(version_id, mime_type, object_key)
        get_supabase_source_storage().remove(key)
        return
    version_path(version_id, mime_type).unlink(missing_ok=True)


def cleanup_version(version_id: UUID, mime_type: str, *, object_key: str | None = None) -> None:
    """Try to remove bytes without masking a database error or outcome."""
    try:
        remove_version(version_id, mime_type, object_key=object_key)
    except OSError:
        logger.warning("Could not remove source file version %s", version_id)


def read_version(
    version_id: UUID, mime_type: str, content_hash: str, byte_size: int,
    *, storage: _Storage | None = None, object_key: str | None = None,
) -> bytes:
    if not 0 < byte_size <= _MAX_FILE_BYTES:
        raise OSError("Stored source file has invalid size")
    if _uses_supabase(storage):
        key = _supabase_object_key(version_id, mime_type, object_key)
        content = get_supabase_source_storage().read(key, byte_size)
    else:
        with version_path(version_id, mime_type).open("rb") as handle:
            content = handle.read(byte_size + 1)
    if len(content) != byte_size or sha256(content).hexdigest() != content_hash:
        raise OSError("Stored source file failed integrity check")
    return content
