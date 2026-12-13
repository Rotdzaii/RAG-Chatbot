"""Bind each planned major to the user's cohort before any course or semantic search."""
from dataclasses import dataclass
import re

from sqlalchemy.orm import Session

from rag.major_catalog import MajorCatalog, MajorEvidence, major_key
from rag.program_evidence import ProgramRecord, read_program_records
from rag.query_contract import MajorQuery
from rag.source_metadata import RetrievalFilters


_SCOPE = re.compile(
    r"(?<!\w)(?:(?:(?:khóa|khoá|cohort)\s*[:：]?\s*k?|k)\s*(\d{2,3})"
    r"|(?<!kỳ )(?:(?:năm )?(?:tuyển sinh|nhập học)(?: năm)?|intake(?: year)?)\s*[:：]?\s*(20\d\d))(?!\w)", re.I,
)


def _qualifier(match: re.Match) -> str:
    return "k" + match[1] if match[1] else match[2]


def _scopes(text: str) -> set[str]:
    return {_qualifier(m) for m in _SCOPE.finditer(text)}


def _canonical(catalog: MajorCatalog, name: str) -> str:
    base = re.sub(r"^(?:ngành|major)\s+", "", major_key(name))
    base = _SCOPE.sub("", base).strip(" ()-–—,")
    matches = catalog.mentions(base)
    if len(matches) == 1 and matches[0][:2] == (0, len(base)):
        return matches[0][2]
    return _SCOPE.sub("", name).strip(" ()-–—,") or name


def normalize_parts(
    catalog: MajorCatalog, parts: tuple[MajorQuery, ...], question: str,
) -> tuple[MajorQuery, ...]:
    """Recover dropped and reordered subjects for explicitly scoped multi-program requests."""
    normalized = tuple(p.model_copy(update={"major": _canonical(catalog, p.major)}) for p in parts)
    names = catalog.named_in(question)
    text = major_key(question)
    marked = list(dict.fromkeys(name for start, end, name in catalog.mentions(text)
                                if re.search(r"\b(?:ngành|major|program)\s+$", text[:start])
                                or _SCOPE.match(text[end:].lstrip(" (,–—-"))))
    if len(marked) >= 2 and all(p.major in marked for p in normalized):
        names = marked
    if len(names) < 2 or not (_scopes(question) or re.search(r"\b(?:ngành|majors?)\b", question, re.I)):
        return normalized
    indexed = {major_key(p.major): p for p in normalized}
    if any(key not in catalog.majors for key in indexed):
        return normalized  # keep unrecognized subjects visible
    if not _scopes(question) and len(names) <= len(indexed):
        return normalized
    return tuple(indexed.get(major_key(name)) or MajorQuery(major=name, question=question[:2000]) for name in names)


@dataclass
class ProgramScope:
    catalog: MajorCatalog
    parts: tuple[MajorQuery, ...]
    records: dict[str, list[ProgramRecord]]


def followup_context(catalog, parts, question, history):
    """Only reuse a user's explicit scope for an unambiguous reference back."""
    if not history or _scopes(question) or catalog.named_in(question):
        return question
    if not re.search(r"\b(?:ngành|học phần|môn|khóa|program|course)(?: học)? (?:trên|này|đó|ấy|vừa hỏi)\b", question, re.I):
        return question
    previous = next((m.content for m in reversed(history) if m.role == "user"), "")
    if {major_key(n) for n in catalog.named_in(previous)} != {major_key(p.major) for p in parts}:
        return question
    return f"{question}\n{previous}" if _scopes(previous) else question


def bind_programs(
    session: Session, catalog: MajorCatalog, parts: tuple[MajorQuery, ...], question: str,
    filters: RetrievalFilters | None, *, collect: bool,
) -> ProgramScope | None:
    """Return None for ambiguous pairings. Never search another cohort as a fallback."""
    text = major_key(question)
    scopes = _scopes(text)
    if not scopes and not collect:
        return ProgramScope(catalog, parts, {})
    pairs: dict[str, set[str]] = {}
    for _, end, name in catalog.mentions(text):
        after = text[end:].lstrip(" (,–—-")
        match = _SCOPE.match(after)
        if match:
            pairs.setdefault(major_key(name), set()).add(_qualifier(match))
    if len(scopes) > 1 and (any(len(pairs.get(major_key(p.major), set())) != 1 for p in parts)
                            or set().union(*pairs.values()) != scopes):
        return None
    headers = {h for part in parts if (entry := catalog.majors.get(major_key(part.major)))
               for h in entry.header_ids}
    records = read_program_records(session, filters, headers=headers, collect=collect)
    view = MajorCatalog()
    groups = {}
    bound = []
    for part in parts:
        key = major_key(part.major)
        scope = next(iter(pairs.get(key, scopes)), None)
        suffix = (scope.upper() if scope.startswith("k") else f"tuyển sinh năm {scope}") if scope else ""
        label = f"{part.major} {suffix}".strip()
        bound.append(part.model_copy(update={"major": label}))
        selected = []
        for record in records:
            if not record.cover or not record.name or major_key(record.name) != key:
                continue
            if record.mixed_versions or record.ambiguous:
                continue
            if scope:
                declared = record.cohorts if scope.startswith("k") else record.intakes
                filtered = filters and filters.audience and major_key(filters.audience) == scope
                if set(declared) != {scope} and not (not declared and filtered):
                    continue
            selected.append(record)
        groups[major_key(label)] = selected
        if selected:
            view.majors[major_key(label)] = MajorEvidence(
                label, selected[0].cover, [record.cover.chunk_id for record in selected],
            )
    return ProgramScope(view, tuple(bound), groups)
