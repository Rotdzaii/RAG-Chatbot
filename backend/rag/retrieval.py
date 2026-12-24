from dataclasses import dataclass
import re
from uuid import UUID

from sqlalchemy import String, and_, case, cast, column, func, or_, select, table
from sqlalchemy.orm import Session, aliased

from rag.embeddings import embed_query, uses_ollama_embeddings, uses_openrouter_embeddings
from rag.index_provenance import (
    BASELINE_EMBEDDING_PROFILE, OLLAMA_EMBEDDING_PROFILE, OPENROUTER_EMBEDDING_PROFILE, current_embedding_profile,
)
from rag.models import Chunk, Document, SourceFileVersion
from rag.ollama_models import DEFAULT_OLLAMA_MAX_COSINE_DISTANCE
from rag.qa_diagnostics import current_search
from rag.question_drafts import cancellable_search
from rag.source_metadata import RetrievalFilters


MAX_COSINE_DISTANCE = 0.30
_CURRICULUM_CODE = r"[0-9]{2}[a-z]{2,8}[0-9]{3,8}"
_COURSE_NAME = re.compile(
    r"\bhọc phần\s+(?:mã\s+)?(?P<name>[\w /–-]{3,85}?)"
    r"\s+(?=thuộc ngành\b|của ngành\b|có (?:mấy|bao nhiêu)\b|được (?:dạy|giảng dạy|xếp)\b)",
    re.I,
)
HYPHENATED_COURSE_ID = re.compile(r"(?<![\w-])[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d{2,}(?![\w-])", re.I)
_ROOM_ID = re.compile(r"\b(?:phòng(?:\s+(?:học|lab|thực hành))?|room)\s+([A-Z]{1,4}\d{2,5}[A-Z]?)(?![\w-])", re.I)
_ROOM_COURSE_QUESTION = re.compile(r"\b(?:(?:học phần|môn(?: học)?)\s+(?:nào|gì)|(?:which|what) course)\b", re.I)
_SEMESTER_QUESTION = re.compile(r"\b(?:học k[ỳì]|k[ỳì]\s+(?:mấy|nào)|semester)\b", re.I)
_SEMESTER_FACT = r"(?:học\s+k[ỳì]|semester)\s+[0-9]{1,2}(?=$|[^\w-])"
_PREREQUISITE_QUESTION = re.compile(
    r"\b(?:tiên quyết|prerequisites?|(?:học|qua|hoàn thành)\s+(?:(?:học phần|môn(?: học)?)\s+)?"
    r"(?:gì|nào)\s+trước|(?:môn|học phần)\s+(?:nào|gì)\s+(?:cần|phải)\s+(?:học|hoàn thành)\s+trước)\b",
    re.I,
)
_PREREQUISITE_FACT = (
    r"(?:môn|học\s+phần)\s+(?:tiên\s+quyết|học\s+trước)|"
    r"(?:phải|cần)\s+(?:hoàn\s+thành|học|qua)\s+(?:môn|học\s+phần)|"
    r"(?:^|[^\w-])prerequisites?(?=$|[^\w-])"
)


def configured_max_cosine_distance() -> float:
    if uses_openrouter_embeddings():
        from config import settings

        return settings.openrouter_max_cosine_distance
    if uses_ollama_embeddings():
        from config import settings

        return getattr(settings, "ollama_max_cosine_distance", DEFAULT_OLLAMA_MAX_COSINE_DISTANCE)
    return MAX_COSINE_DISTANCE


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    chunk_id: UUID
    document_id: UUID
    filename: str
    chunk_index: int
    content: str
    cosine_distance: float | None
    page_start: int | None = None
    page_end: int | None = None
    source_url: str | None = None
    source_file_version_id: UUID | None = None
    mime_type: str | None = None
    title: str | None = None
    # Verified rows on the cited PDF page, for generation only. Never persisted as source text.
    table_rows: tuple[str, ...] = ()


def retrieve_chunks(
    session: Session, query: str, top_k: int = 5, *, filters: RetrievalFilters | None = None,
    subject_headers: tuple[UUID, ...] | None = None, declared_field_pattern: str | None = None,
    course: str | None = None, evidence_patterns: tuple[str, ...] = (), related_heading: str | None = None,
) -> list[RetrievedChunk]:
    return _retrieve(session, query, top_k=top_k, max_distance=configured_max_cosine_distance(),
                     filters=filters, subject_headers=subject_headers, declared_field_pattern=declared_field_pattern,
                     course=course, evidence_patterns=evidence_patterns, related_heading=related_heading)


def retrieve_candidates(
    session: Session, query: str, top_k: int = 20, *, filters: RetrievalFilters | None = None,
) -> list[RetrievedChunk]:
    """Read the nearest candidates for evaluation without a distance cutoff.

    Uses the same embedding and document profile policy as production retrieval.
    This does not change the production retrieval threshold.
    """
    return _retrieve(session, query, top_k=top_k, max_distance=None,
                     **({"filters": filters} if filters is not None else {}))


def active_document_scope(filters: RetrievalFilters | None):
    """Scope all QA reads to chunks of the current uploaded file, before ranking."""
    from config import settings

    version = SourceFileVersion
    # A partial index can hide conflicting evidence. Exclude the entire file
    # when any of its chunks points to a different (or missing) version.
    sibling = aliased(Chunk)
    mixed_versions = select(sibling.id).where(
        sibling.document_id == Document.id,
        sibling.source_file_version_id.is_distinct_from(version.id),
    ).correlate(Document, version).exists()
    stored = select(version.id).where(
        ~mixed_versions,
        version.document_id == Document.id,
        version.content_hash == Document.content_hash,
        version.mime_type == Document.mime_type,
    ).correlate(Document)
    if getattr(settings, "rag_source_file_storage", "local") == "supabase":
        # Render uses the same Supabase project for PostgreSQL and Storage.
        # Read only object metadata. Older uploads used the bare UUID filename.
        objects = table("objects", column("bucket_id"), column("name"), schema="storage")
        suffix = case((version.mime_type == "application/pdf", ".pdf"), else_=".txt")
        legacy_key = func.replace(cast(version.id, String), "-", "") + suffix
        # A named object must belong to this exact version, never another upload.
        stored = stored.where(or_(
            version.storage_object_key.is_(None),
            version.storage_object_key.endswith("--" + legacy_key),
        ))
        stored = stored.join(objects, and_(
            objects.c.bucket_id == settings.rag_source_file_bucket,
            objects.c.name == func.coalesce(version.storage_object_key, legacy_key),
        ))
    predicates = [
        Document.is_active.is_(True), Document.source_type == "file", Document.source_url.is_(None),
        Document.mime_type.in_(("application/pdf", "text/plain")), stored.exists(),
    ]
    if filters:
        predicates.extend(getattr(Document, key) == value
                          for key, value in filters.model_dump(exclude_none=True).items())
    return predicates


def _exact_identifier_pattern(code: str) -> str:
    return rf"(?:^|[^\w-]){re.escape(code.lower())}(?=$|[^\w-])"


def curriculum_course(question: str) -> str | None:
    if codes := re.findall(rf"\b{_CURRICULUM_CODE}\b", question, re.I):
        return codes[0] if len({code.casefold() for code in codes}) == 1 else None
    match = _COURSE_NAME.search(question)
    return match["name"].strip() if match else None


def _curriculum_course_patterns(course: str) -> tuple[str, tuple[str, str]]:
    # The schedule puts the semester before the code; course descriptions end
    # their heading in TC. Keep those two records ahead of semantic neighbors.
    name = r"[ \t]+".join(re.escape(token) for token in course.casefold().split())
    identifier = rf"(?:^|[^\w-]){name}(?=$|[^\w-])"
    number = r"(?:^|[\r\n])[ \t]*[0-9]{1,3}[ \t]+"
    code_first = bool(re.fullmatch(_CURRICULUM_CODE, course, re.I))
    head = name if code_first else rf"{_CURRICULUM_CODE}[ \t]+{name}"
    schedule = rf"{number}[0-9]{{1,2}}[ \t]+{head}(?=$|[^\w-])"
    description = rf"{number}{head}[ \t]+[^\r\n]*[0-9]+[ \t]*tc(?=$|[^\w-])"
    return identifier, (schedule, description)


def _room_identifier_pattern(query: str) -> str | None:
    room = _ROOM_ID.search(query)
    if room and _ROOM_COURSE_QUESTION.search(query):
        return _exact_identifier_pattern(room[1])
    return None


def _semester_identifier_patterns(query: str, top_k: int, *, include_single_course: bool) -> tuple[str, ...]:
    codes = tuple(dict.fromkeys(match.upper() for match in HYPHENATED_COURSE_ID.findall(query)))
    minimum_courses = 1 if include_single_course else 2
    if not minimum_courses <= len(codes) <= top_k or not _SEMESTER_QUESTION.search(query):
        return ()
    # A mention of the course without a semester value is not evidence for this lookup.
    return tuple(f"{_exact_identifier_pattern(code)}[^.!?;]{{0,100}}{_SEMESTER_FACT}" for code in codes)


def _prerequisite_identifier_pattern(query: str) -> str | None:
    codes = {match.upper() for match in HYPHENATED_COURSE_ID.findall(query)}
    if len(codes) != 1 or not _PREREQUISITE_QUESTION.search(query):
        return None
    code = _exact_identifier_pattern(codes.pop())
    return rf"(?:{code}).{{0,180}}(?:{_PREREQUISITE_FACT})|(?:{_PREREQUISITE_FACT}).{{0,180}}(?:{code})"


def _rank_with_identifiers(
    scoped, patterns: tuple[str, ...], max_distance: float, top_k: int, *, prerequisite: str | None,
    related_heading: str | None = None,
):
    content = func.lower(Chunk.content)
    distance = scoped.selected_columns.cosine_distance
    matches = [content.regexp_match(pattern) for pattern in patterns]
    if related_heading:
        adjacent = aliased(Chunk)
        matches.insert(1, select(adjacent.id).where(
            adjacent.document_id == Chunk.document_id, adjacent.page_start == Chunk.page_start,
            adjacent.source_file_version_id == Chunk.source_file_version_id,
            adjacent.chunk_index == Chunk.chunk_index + 1,
            func.lower(adjacent.content).regexp_match(related_heading),
        ).exists())
    if prerequisite is not None:
        matches.append(and_(distance <= max_distance, content.regexp_match(prerequisite)))
    vector_only = len(matches)
    eligible = scoped.add_columns(
        case(*[(match, index) for index, match in enumerate(matches)], else_=vector_only).label("match_group")
    ).where(or_(distance <= max_distance, *matches)).subquery()
    columns = eligible.c
    ranked = select(eligible, func.row_number().over(
        partition_by=columns.match_group, order_by=(columns.cosine_distance, columns.chunk_id),
    ).label("match_rank")).subquery()
    columns = ranked.c
    reserved = and_(columns.match_group < vector_only, columns.match_rank == 1)
    return select(ranked).where(or_(reserved, columns.cosine_distance <= max_distance)).order_by(
        case((reserved, columns.match_group), else_=vector_only), columns.cosine_distance, columns.chunk_id,
    ).limit(top_k)


def compatible_embedding(profile: str):
    compatible_profile = Document.embedding_profile == profile
    if profile == BASELINE_EMBEDDING_PROFILE:
        # Pre-migration documents have unknown provenance. Keep the existing
        # baseline usable, but stop including them if the embedding config changes.
        compatible_profile = or_(
            compatible_profile, Document.embedding_profile.is_(None)
        )
    return compatible_profile


def adjacent_chunks(session: Session, hits: list[RetrievedChunk], radius: int,
                    filters: RetrievalFilters | None = None) -> list[RetrievedChunk]:
    """Expand only real search hits. Never bridge gaps, versions or inactive files."""
    if not hits:
        return []
    if not 0 <= radius <= 20:
        raise ValueError("Invalid evidence radius")
    keys = {(h.document_id, h.source_file_version_id, h.chunk_index): h for h in hits
            if h.source_file_version_id}
    if not keys:
        return []
    windows = [and_(Chunk.document_id == doc, Chunk.source_file_version_id == version,
                    Chunk.chunk_index.between(i - radius, i + radius)) for doc, version, i in keys]
    statement = (select(Chunk.id, Chunk.document_id, Chunk.source_file_version_id, Chunk.chunk_index,
                        Chunk.content, Chunk.page_start, Chunk.page_end, Document.filename, Document.mime_type)
                 .join(Document, Document.id == Chunk.document_id)
                 .where(*active_document_scope(filters), compatible_embedding(current_embedding_profile()),
                        Chunk.embedding.is_not(None), or_(*windows)))
    with cancellable_search(session):
        rows = {(r.document_id, r.source_file_version_id, r.chunk_index): r for r in session.execute(statement)}
    result = {}
    for (doc, version, index), hit in keys.items():
        center = rows.get((doc, version, index))
        if not center or center.id != hit.chunk_id:
            continue
        for step in (-1, 1):
            for offset in range(radius + 1):
                key = (doc, version, index + step * offset)
                row = rows.get(key)
                if row is None:
                    break
                result[key] = RetrievedChunk(
                    row.id, doc, row.filename, row.chunk_index, row.content,
                    keys[key].cosine_distance if key in keys else None, row.page_start, row.page_end,
                    source_file_version_id=version, mime_type=row.mime_type,
                )
    return [result[key] for key in sorted(result)]


def _retrieve(
    session: Session, query: str, *, top_k: int, max_distance: float | None,
    filters: RetrievalFilters | None = None,
    subject_headers: tuple[UUID, ...] | None = None,
    declared_field_pattern: str | None = None,
    course: str | None = None, evidence_patterns: tuple[str, ...] = (), related_heading: str | None = None,
) -> list[RetrievedChunk]:
    if not query.strip():
        raise ValueError("Query must not be blank")
    if not 1 <= top_k <= 20:
        raise ValueError("top_k must be between 1 and 20")

    from rag.qa_audit import record
    record("embedding")
    query_vector = embed_query(query)
    record("vector_query")
    profile = current_embedding_profile()
    compatible_profile = compatible_embedding(profile)
    cosine_distance = Chunk.embedding.cosine_distance(query_vector)
    statement = (
        select(
            Chunk.id.label("chunk_id"),
            Chunk.document_id.label("document_id"),
            Document.filename.label("filename"),
            Document.mime_type.label("mime_type"),
            Document.source_url.label("source_url"),
            Chunk.source_file_version_id.label("source_file_version_id"),
            Chunk.chunk_index.label("chunk_index"),
            Chunk.page_start.label("page_start"),
            Chunk.page_end.label("page_end"),
            Chunk.content.label("content"),
            cosine_distance.label("cosine_distance"),
        )
        .join(Document, Chunk.document_id == Document.id)
        .where(Chunk.embedding.is_not(None))
        .where(*active_document_scope(filters))
        .where(compatible_profile)
    )
    if subject_headers is not None:
        # A replacement gets new chunk IDs. Never attribute its contents to a
        # major identified from a previously read version of the document.
        subject_docs = select(Chunk.document_id).where(Chunk.id.in_(subject_headers))
        statement = statement.where(Document.id.in_(subject_docs))
    room_pattern = None
    patterns = ()
    if subject_headers is not None:
        patterns = ((declared_field_pattern,) if declared_field_pattern else ()) + evidence_patterns
        if course:
            identifier, course_patterns = _curriculum_course_patterns(course)
            statement = statement.where(func.lower(Chunk.content).regexp_match(identifier))
            patterns = (*course_patterns, *patterns)
    scoped = statement
    prerequisite = None
    if max_distance is not None and subject_headers is None:
        prerequisite = _prerequisite_identifier_pattern(query)
        if profile in (OLLAMA_EMBEDDING_PROFILE, OPENROUTER_EMBEDDING_PROFILE):
            room_pattern = _room_identifier_pattern(query)
            if room_pattern is None:
                patterns = _semester_identifier_patterns(
                    query, top_k, include_single_course=profile == OPENROUTER_EMBEDDING_PROFILE,
                )
    if room_pattern is not None:
        statement = scoped.where(func.lower(Chunk.content).regexp_match(room_pattern))
        statement = statement.order_by(cosine_distance, Chunk.id).limit(top_k)
    elif (patterns or prerequisite is not None) and max_distance is not None:
        statement = _rank_with_identifiers(
            scoped, patterns, max_distance, top_k, prerequisite=prerequisite,
            related_heading=related_heading,
        )
    else:
        if max_distance is not None:
            statement = statement.where(cosine_distance <= max_distance)
        statement = statement.order_by(cosine_distance).limit(top_k)

    with cancellable_search(session):
        rows = list(session.execute(statement).mappings())
    chunks = [
        RetrievedChunk(
            chunk_id=row["chunk_id"],
            document_id=row["document_id"],
            filename=row["filename"],
            mime_type=row.get("mime_type"),
            source_url=row.get("source_url"),
            source_file_version_id=row.get("source_file_version_id"),
            chunk_index=row["chunk_index"],
            page_start=row["page_start"],
            page_end=row["page_end"],
            content=row["content"],
            cosine_distance=float(row["cosine_distance"]),
        )
        for row in rows
    ]
    observation = current_search.get()
    if observation is not None:
        # Run the normal SELECT first. Examine distances outside both cutoffs
        # with its exact vector, scope and transaction; never feed these rows to QA.
        audit = scoped.with_only_columns(
            Chunk.id.label("chunk_id"), Chunk.document_id, Document.filename,
            Chunk.chunk_index, cosine_distance.label("cosine_distance"),
        ).order_by(cosine_distance, Chunk.id)
        observation.record_candidates(session.execute(audit).mappings(), chunks, max_distance)
    return chunks
