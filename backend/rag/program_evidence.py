"""Collect program facts with their exact source chunks, scoped to one current file version."""

from dataclasses import dataclass, field
import re
import unicodedata
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from rag.program_fields import extract_fields, major_key
from rag.models import Chunk, Document
from rag.question_drafts import cancellable_search
from rag.retrieval import RetrievedChunk, active_document_scope
from rag.source_metadata import RetrievalFilters


_PROGRAM_HEADING = re.compile(
    r"^[ \t]*(?:lưu đồ )?chương trình (?:môn học|đào tạo) ngành[ \t]+"
    r"(?P<name>[^\n]{1,120}?)[ \t]*[-–—][ \t]*K(?P<number>[0-9]{2,3})[ \t]*$", re.I | re.M,
)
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
    recognition: str = "unrecognized_declaration"
    _candidate: str | None = None
    _declaration: RetrievedChunk | None = None
    _has_heading: bool = False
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
        first = source.chunk_index == 0
        if first:
            self.cover = source
            self.curriculum = bool(_CURRICULUM.search(text) or re.search(
                r"(?:\bctđt\b|\bctdt\b|chương trình đào tạo|[-_ ]K\d{2,3}\b)", self.filename, re.I))
        elif not self.cover or source.source_file_version_id != self.cover.source_file_version_id:
            self.mixed_versions = True
            self.recognition = "mixed_versions"
            return
        elif source.source_file_version_id is None:
            # Never combine chunks whose file version cannot be verified.
            return

        if self.passages is not None:
            self.passages.append(source)
        fields = extract_fields(text, opening=first)
        # A later PDF field needs explicit program context or a corroborating
        # program code. A filename or an isolated mention is insufficient.
        opening = first or source.mime_type == "application/pdf"
        if opening:
            self._has_heading |= fields.curriculum
            self.curriculum |= fields.curriculum
        for key, value in fields.names.items():
            if self._candidate and major_key(self._candidate) != key:
                self.ambiguous = True
                self.recognition = "multiple_declarations"
            elif opening and not self._candidate:
                self._candidate = value
                self._declaration = source
        for code in fields.codes:
            self.codes.setdefault(code, source)
        for number in fields.cohorts:
            self.cohorts.setdefault(number, source)
        for year in fields.intakes:
            self.intakes.setdefault(year, source)
        if opening and self._candidate and (fields.direct or self._has_heading or self.codes):
            self.name = self._candidate
            self.cover = self._declaration
            self.curriculum = True
            if not self.ambiguous:
                self.recognition = "overview_definition" if fields.overview else "subject_header"
        if not self.name:
            return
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
        if (not self.cover or not self.name or self.ambiguous or self.mixed_versions or set(fields) != {qualifier}
                or len(self.codes) != 1):
            return ()
        # The cover attributes the fields to a program. Preserve only distinct references.
        sources = (self.cover, next(iter(self.codes.values())), fields[qualifier])
        return tuple({source.chunk_id: source for source in sources}.values())


def read_program_records(
    session: Session, filters: RetrievalFilters | None = None, *, headers: set[UUID] | None = None,
    collect: bool = False, opening_only: bool = False,
) -> list[ProgramRecord]:
    join = Chunk.document_id == Document.id
    if opening_only:
        join = and_(join, Chunk.chunk_index == 0)
    statement = (
        select(Document.id, Document.filename, Document.embedding_profile, Document.content_hash,
               Document.mime_type, Document.source_url, Chunk.id.label("chunk_id"), Chunk.chunk_index,
               Chunk.source_file_version_id, Chunk.content, Chunk.page_start, Chunk.page_end,
               Chunk.embedding.is_not(None).label("has_vector"))
        .outerjoin(Chunk, join)
        .where(*active_document_scope(filters))
        .order_by(Document.id, Chunk.chunk_index)
        .execution_options(yield_per=128)
    )
    if headers is not None:
        if not headers:
            return []
        # The identifying declaration can follow front matter. After replacement,
        # the old declaration's chunk ID must no longer resolve to a document.
        current = select(Chunk.document_id).where(Chunk.id.in_(headers))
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
