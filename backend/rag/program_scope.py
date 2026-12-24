"""Bind each planned major to the user's cohort before any course or semantic search."""
from dataclasses import dataclass
import re

from sqlalchemy.orm import Session

from rag.major_catalog import MajorCatalog, MajorEvidence, major_key
from rag.program_evidence import ProgramRecord, read_program_records
from rag.query_contract import MAX_MAJOR_QUERIES, MajorQuery
from rag.source_metadata import RetrievalFilters


_SCOPE = re.compile(
    r"(?<!\w)(?:(?:(?:khóa|khoá|cohort)\s*[:：]?\s*k?|k)\s*(\d{2,3})"
    r"|(?<!kỳ )(?:(?:năm )?(?:tuyển sinh|nhập học)(?: năm)?|intake(?: year)?)\s*[:：]?\s*(20\d\d))(?!\w)", re.I,
)


def _qualifier(match: re.Match) -> str:
    return "k" + match[1] if match[1] else match[2]


def _scopes(text: str) -> set[str]:
    return {_qualifier(m) for m in _SCOPE.finditer(text)}


def without_scopes(text: str) -> str:
    return _SCOPE.sub(" ", text)


def cohort_series(catalog: MajorCatalog, question: str) -> tuple[str, ...]:
    """Resolve an ordered list of distinct cohorts for one explicitly named program."""
    text = major_key(question)
    mentions = catalog.mentions(text)
    matches = list(_SCOPE.finditer(text))
    if len({name for _, _, name in mentions}) != 1 or not 2 <= len(matches) <= MAX_MAJOR_QUERIES:
        return ()
    labels = tuple(map(_qualifier, matches))
    if len(set(labels)) != len(labels) or len({x.startswith("k") for x in labels}) != 1:
        return ()
    # Do not infer that an intervening, unrecognised major refers to this one.
    for a, b in zip(matches, matches[1:]):
        between = text[a.end():b.start()]
        for start, stop, _ in reversed(mentions):
            if a.end() <= start and stop <= b.start():
                between = between[:start-a.end()] + between[stop-a.end():]
        # Allow ordering and outcome qualifiers, never an unknown program name.
        if not re.fullmatch(
            r"[\s,;/()–-]*(?:(?:elo|plo|pi)\s+)?"
            r"(?:(?:và|với|so với|sang|tới|đến|and|to|vs\.?|versus|"
            r"(?:được )?xếp (?:sớm|muộn)(?: hay (?:sớm|muộn))? hơn)\s*)?(?:ngành\s*)?", between):
            return ()
    return labels


def series_queries(catalog: MajorCatalog, parts: tuple[MajorQuery, ...], question: str) -> tuple[MajorQuery, ...]:
    labels = cohort_series(catalog, question)
    if not labels:
        return ()
    name, = catalog.named_in(question)
    if any(major_key(_canonical(catalog, part.major)) != major_key(name) for part in parts):
        return ()
    # Prefer the user's order, even if the planner reordered or merged the cohorts.
    by_label = {label: p for p in parts for label in labels if _scopes(p.question) == {label}}
    result = []
    for label in labels:
        part = by_label.get(label)
        if part:
            # A search rewrite may have lost the qualifier or picked another version.
            result.append(part.model_copy(update={"major": name, "search_question": None}))
        else:
            qualifier = label.upper() if label.startswith("k") else f"tuyển sinh năm {label}"
            result.append(MajorQuery(major=name, question=f"{name} {qualifier}"))
    return tuple(result)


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
    series = cohort_series(catalog, question) if len(parts) > 1 and len({p.major for p in parts}) == 1 else ()
    if series and (len(series) != len(parts) or any(
            _scopes(p.question) != {label} for p, label in zip(parts, series))):
        return None
    if not series and len(scopes) > 1 and (any(len(pairs.get(major_key(p.major), set())) != 1 for p in parts)
                            or set().union(*pairs.values()) != scopes):
        return None
    headers = {h for part in parts if (entry := catalog.majors.get(major_key(part.major)))
               for h in entry.header_ids}
    records = read_program_records(session, filters, headers=headers, collect=collect)
    view = MajorCatalog()
    groups = {}
    bound = []
    for i, part in enumerate(parts):
        key = major_key(part.major)
        scope = series[i] if series else next(iter(pairs.get(key, scopes)), None)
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
