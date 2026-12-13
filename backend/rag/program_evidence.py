"""Collect program facts with their exact source chunks, scoped to one current file version."""

from dataclasses import dataclass, field
import re
import unicodedata
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from rag.major_catalog import PROGRAM_CODE_FIELD, major_key, opening_fields, subject_name
from rag.models import Chunk, Document
from rag.question_drafts import cancellable_search
from rag.retrieval import RetrievedChunk, active_document_scope
from rag.source_metadata import RetrievalFilters


_COHORT = re.compile(
    r"^[ \t]*(?:khóa|khoá|cohort)(?: đào tạo)?[ \t]*[:：]?[ \t]*K?([0-9]{2,3})[ \t]*[.;]?[ \t]*$",
    re.I | re.M,
)
_INTAKE = re.compile(
    r"(?:^|[•;])[ \t]*(?:(?:năm )?(?:tuyển sinh|nhập học)(?: năm)?|intake(?: year)?)"
    r"[ \t]*[:：]?[ \t]*(20[0-9]{2})[ \t]*[.;]?[ \t]*$", re.I | re.M,
)
_PROGRAM_HEADING = re.compile(
    r"^[ \t]*(?:lưu đồ )?chương trình (?:môn học|đào tạo) ngành[ \t]+"
    r"(?P<name>[^\n]{1,120}?)[ \t]*[-–—][ \t]*K(?P<number>[0-9]{2,3})[ \t]*$", re.I | re.M,
)
_OTHER_DECLARATION = re.compile(r"^[ \t]*(?:(?:tên )?ngành(?: đào tạo)?|major|program(?:me)? name)[ \t]*[:：]", re.I | re.M)
_CURRICULUM = re.compile(r"chương trình đào tạo|curriculum|(?:^|\n)(?:tên )?ngành(?: đào tạo)?\s*[:：]", re.I)


@dataclass
class ProgramRecord:
    id: UUID
    filename: str
    profile: str | None
    digest: str | None
    passages: list[RetrievedChunk] | None = None
    chunks: int = 0
    gaps: bool = False
    vectors: int = 0
    cover: RetrievedChunk | None = None
    name: str | None = None
    curriculum: bool = False
    mixed_versions: bool = False
    ambiguous: bool = False
    codes: dict[str, RetrievedChunk] = field(default_factory=dict)
    cohorts: dict[str, RetrievedChunk] = field(default_factory=dict)
    intakes: dict[str, RetrievedChunk] = field(default_factory=dict)

    def observe(self, source: RetrievedChunk, has_vector: bool) -> None:
        self.gaps |= source.chunk_index != self.chunks
        self.chunks += 1
        self.vectors += int(has_vector)
        text = unicodedata.normalize("NFC", source.content).replace("\r\n", "\n")
        if source.chunk_index == 0:
            self.cover = source
            self.name = subject_name(text)
            self.curriculum = bool(self.name or _CURRICULUM.search(text) or re.search(
                r"(?:\bctđt\b|\bctdt\b|chương trình đào tạo|[-_ ]K\d{2,3}\b)", self.filename, re.I))
            code, cohorts = opening_fields(text)
            if code:
                self.codes[code] = source
            for cohort in cohorts:
                self.cohorts[cohort] = source
        elif not self.cover or source.source_file_version_id != self.cover.source_file_version_id:
            self.mixed_versions = True
            return
        elif source.source_file_version_id is None:
            # Legacy text with no verifiable file version can only support single-chunk facts.
            return
        elif _OTHER_DECLARATION.search(text):
            self.ambiguous = True
            return
        if not self.name:
            return
        if self.passages is not None:
            self.passages.append(source)
        for code in re.findall(PROGRAM_CODE_FIELD, text, re.I):
            self.codes.setdefault(code, source)
        for number in _COHORT.findall(text):
            self.cohorts.setdefault("k" + number, source)
        for year in _INTAKE.findall(text):
            self.intakes.setdefault(year, source)
        name = major_key(self.name)
        initials = "".join(word[0] for word in re.findall(r"[^\W\d_]+", name))
        for heading in _PROGRAM_HEADING.finditer(text):
            subject = major_key(heading["name"])
            if subject == name or (len(initials) >= 3 and subject == initials):
                self.cohorts.setdefault("k" + heading["number"], source)
            else:
                self.ambiguous = True

    def evidence(self, qualifier: str) -> tuple[RetrievedChunk, ...]:
        fields = self.cohorts if qualifier.startswith("k") else self.intakes
        if (not self.cover or self.ambiguous or self.mixed_versions or set(fields) != {qualifier}
                or len(self.codes) != 1):
            return ()
        # The cover attributes the fields to a program. Preserve only distinct references.
        sources = (self.cover, next(iter(self.codes.values())), fields[qualifier])
        return tuple({source.chunk_id: source for source in sources}.values())


def read_program_records(
    session: Session, filters: RetrievalFilters | None = None, *, headers: set[UUID] | None = None,
    collect: bool = False,
) -> list[ProgramRecord]:
    statement = (
        select(Document.id, Document.filename, Document.embedding_profile, Document.content_hash,
               Document.mime_type, Document.source_url, Chunk.id.label("chunk_id"), Chunk.chunk_index,
               Chunk.source_file_version_id, Chunk.content, Chunk.page_start, Chunk.page_end,
               Chunk.embedding.is_not(None).label("has_vector"))
        .outerjoin(Chunk, Document.id == Chunk.document_id)
        .where(*active_document_scope(filters))
        .order_by(Document.id, Chunk.chunk_index)
        .execution_options(yield_per=128)
    )
    if headers is not None:
        if not headers:
            return []
        current = select(Chunk.document_id).where(Chunk.id.in_(headers), Chunk.chunk_index == 0)
        statement = statement.where(Document.id.in_(current))
    records = []
    with cancellable_search(session):
        for row in session.execute(statement):
            if not records or records[-1].id != row.id:
                records.append(ProgramRecord(row.id, row.filename, row.embedding_profile, row.content_hash,
                                             passages=[] if collect else None))
            if row.chunk_id is not None:
                records[-1].observe(RetrievedChunk(
                    chunk_id=row.chunk_id, document_id=row.id, filename=row.filename, chunk_index=row.chunk_index,
                    content=row.content, page_start=row.page_start, page_end=row.page_end, cosine_distance=None,
                    source_file_version_id=row.source_file_version_id, mime_type=row.mime_type, source_url=row.source_url,
                ), row.has_vector)
    return records
