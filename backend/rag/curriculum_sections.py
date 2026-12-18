"""Read complete, bounded curriculum sections across adjacent passages."""
from dataclasses import dataclass
import re
from typing import Sequence

from rag.retrieval import RetrievedChunk


OUTCOMES = re.compile(
    r"(?im)^(?:\d+(?:\.\d+)*\.?[ \t]+)?(?:chuẩn đầu ra(?: chương trình đào tạo| ctđt)?"
    r"(?:[ \t]*\([ep]los?\))?|kiến thức \(chuẩn đầu ra\))[ \t]*:?[ \t]*$"
)
NEXT_SECTION = re.compile(r"(?im)^(?:\d+\.[ \t]+(?!(?:kiến thức|kỹ năng|(?:năng lực |mức )?tự chủ|thái độ)\b)[^\W\d_]|phần [a-zđ]:)")
_IDENTIFIER = re.compile(r"(?im)^([ep]lo)[ \t]*(\d{1,3})(?=[ \t:\n]|$)[ \t]*:?[ \t]*")
_COUNT = re.compile(
    r"\b(\d+)[ \t]+(?:chuẩn đầu ra|cđr|[ep]los?|(?:program(?:me)? )?learning outcomes?)\b"
    r"|\b(?:(?:tổng )?số(?: lượng)? (?:chuẩn đầu ra|[ep]los?|cđr))[ \t]*(?:là|:)[ \t]*(\d+)\b", re.I,
)


@dataclass(frozen=True)
class Section:
    text: str
    sources: list[RetrievedChunk]


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def _overlap(left: list[str], right: list[str]) -> int:
    # Only remove an exact suffix/prefix from neighbouring windows. A repeated
    # identifier with a different description is a conflict, not an overlap.
    for n in range(min(len(left), len(right)), 0, -1):
        if left[-n:] == right[:n]:
            return n
    return 0


def read_section(passages: Sequence[RetrievedChunk], start: re.Pattern, end: re.Pattern,
                 budget: int) -> Section | None:
    """Both headings must be present in a single, current, contiguous document."""
    lines = []
    origins = []
    previous = None
    for index, source in enumerate(passages):
        block = _lines(source.content)
        if previous and previous.page_start == source.page_start:
            block = block[_overlap(_lines(previous.content), block):]
        lines.extend(block)
        origins.extend([index] * len(block))
        previous = source
    text = "\n".join(lines)
    headings = list(start.finditer(text))
    if len(headings) != 1:
        return None
    heading = headings[0]
    stop = end.search(text, heading.end())
    if not stop:
        return None
    # A numbered subheading is not proof that an outcome series ended.
    if start is OUTCOMES and _continues(text, stop):
        return None
    first = origins[text.count("\n", 0, heading.start())]
    last = origins[text.count("\n", 0, stop.start())]
    if last - first >= budget:
        return None
    sources = list(passages[first:last + 1])
    for a, b in zip(sources, sources[1:]):
        if (a.document_id != b.document_id or not a.source_file_version_id
                or a.source_file_version_id != b.source_file_version_id or b.chunk_index != a.chunk_index + 1
                or (a.page_end is not None and b.page_start not in (a.page_end, a.page_end + 1))):
            return None
    return Section(text[heading.start():stop.end()], sources)


def _continues(text, end):
    if re.match(r"\d+\.\s+(?:vị trí (?:việc làm|làm việc)|nghề nghiệp|phương thức tuyển sinh)\b",
                text[end.start():], re.I):
        return False
    next_heading = NEXT_SECTION.search(text, end.end())
    tail = text[end.end():next_heading.start() if next_heading else len(text)]
    return bool(_IDENTIFIER.search(tail))


def outcome_definition_patterns(question: str) -> tuple[str, ...]:
    """Reserve retrieval slots for definitions, not numbers in a mapping matrix."""
    codes = dict.fromkeys((label.lower(), int(number)) for label, number in
                          re.findall(r"\b([ep]lo)[ \t-]*([0-9]{1,3})\b(?!\.[0-9])", question, re.I))
    # Shared PostgreSQL/Python syntax. Match an entire identifier followed by
    # definition text, including a label and definition on consecutive lines.
    return tuple(
        rf"(?:^|[\r\n])[ \t]*{label}[ \t-]*0*{number}(?=[ \t:\r\n])"
        r"[ \t]*:?[ \t]*(?:\r?\n[ \t]*)?(?![ep]lo[ \t-]*[0-9])[a-zà-ỹ]"
        for label, number in codes if number
    )


def outcome_total(text: str) -> tuple[str, int] | None:
    """Count a single series of defined outcomes, never a prefix, PI or matrix."""
    headings = list(OUTCOMES.finditer(text))
    if len(headings) != 1:
        return None
    heading = headings[0]
    end = NEXT_SECTION.search(text, heading.end())
    if not end or _continues(text, end):
        return None
    body = text[heading.end():end.start()]
    rows = list(_IDENTIFIER.finditer(body))
    if not rows or len(rows) != len(re.findall(r"(?i)\b[ep]lo(?=\b|\d)", body)):
        return None
    kind = rows[0][1].upper()
    declared = re.search(r"\(([EP]LO)s?\)", heading[0], re.I)
    if declared and declared[1].upper() != kind:
        return None
    for i, row in enumerate(rows, 1):
        stop = rows[i].start() if i < len(rows) else len(body)
        if (row[1].upper() != kind or int(row[2]) != i
                or not re.search(r"[^\W\d_]", body[row.end():stop])):
            return None
    return kind, len(rows)


def outcome_claims_supported(clause: str, excerpts: list[str], chunks=None) -> bool:
    # Never join excerpts without verified document, version and order metadata.
    totals = {int(a or b) for a, b in _COUNT.findall(clause)}
    if not totals:
        # An identifier in a mapping matrix, or a different numbered row, does
        # not establish the definition. Keep the semantic claim check as well.
        return all(any(re.search(pattern, source.lower()) for source in excerpts)
                   for pattern in outcome_definition_patterns(clause))
    if chunks:
        ordered = sorted(chunks, key=lambda c: c.chunk_index)
        if len({(c.document_id, c.source_file_version_id) for c in ordered}) != 1:
            return False
        section = read_section(ordered, OUTCOMES, NEXT_SECTION, len(ordered))
        verified = {outcome_total(section.text)} if section else set()
        verified.discard(None)
    else:
        verified = {result for text in excerpts if (result := outcome_total("\n".join(_lines(text))))}
    if len(verified) != 1:
        return False
    kind, count = verified.pop()
    labels = {s.upper() for s in re.findall(r"\b([ep]lo)s?\b", clause, re.I)}
    identifiers = re.findall(r"\b([ep]lo)\s*(\d+)\b", clause, re.I)
    return (totals == {count} and labels <= {kind}
            and all(label.upper() == kind and 1 <= int(number) <= count for label, number in identifiers))
