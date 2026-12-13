"""Extract and validate numbered source references from a generated answer."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
import re


# Keep the same citation syntax as the chat UI. Exclude Markdown link labels.
_CITATION_GROUP = re.compile(r"\[(\d+(?:\s*[,;]\s*\d+)*)\](?!\()")
_SEPARATOR = re.compile(r"\s*[,;]\s*")


_LOCATION_NUMBER = r"\d+(?:\s*(?:[-–—]|đến|to)\s*\d+)?"
_PAGE_LOCATION = rf"(?:trang|pages?|pp?\.)\s*{_LOCATION_NUMBER}"
_LINE_LOCATION = rf"(?:dòng|lines?)\s+{_LOCATION_NUMBER}"
_LOCATION = rf"(?:{_PAGE_LOCATION}(?:,\s*{_LINE_LOCATION})?|{_LINE_LOCATION})"
# Only remove locator suffixes immediately attached to a source reference.
_UNVERIFIED_CITATION_LOCATION = re.compile(
    rf"(?:,\s*{_LOCATION}|\s*\(\s*{_LOCATION}\s*\))(?=\s*{_CITATION_GROUP.pattern})",
    re.IGNORECASE,
)


def strip_unverified_citation_locations(answer: str) -> str:
    """Leave verified source locations to the citation card and keep the reference number."""
    return _UNVERIFIED_CITATION_LOCATION.sub("", answer)


def cited_source_indices(answer: str, source_count: int) -> tuple[int, ...]:
    indices: list[int] = []
    seen: set[int] = set()
    for match in _CITATION_GROUP.finditer(answer):
        for part in _SEPARATOR.split(match.group(1)):
            index = int(part)
            if index < 1 or index > source_count:
                raise ValueError("Generated answer references an invalid citation")
            if index not in seen:
                indices.append(index)
                seen.add(index)
    return tuple(indices)


# Match explicit VND amounts, including usual compact Vietnamese units.
_VND_AMOUNT = re.compile(
    r"(?<![\w.,])(?P<number>\d+(?:[.,]\d+)*|\d{1,3}(?:[ \u00a0]\d{3})+)"
    r"\s*(?:(?P<scale>nghìn|ngàn|triệu|tỷ|tỉ)(?:\s*(?:đồng|vnđ|vnd|₫)"
    r"|(?=\s*(?:$|[\[\],.;:()!?/]|mỗi\b)))|đồng|vnđ|vnd|₫)(?!\w)",
    re.I,
)
_VND_SCALE = {"nghìn": 1000, "ngàn": 1000, "triệu": 1000000, "tỷ": 1000000000, "tỉ": 1000000000}
_ADJACENT_CITATIONS = re.compile(rf"{_CITATION_GROUP.pattern}(?:[ \t]*{_CITATION_GROUP.pattern})*")


_DRAFT_MONEY = re.compile(r"\b(?:học phí|lệ phí|tuition)\b[^.\n]{0,80}\d", re.I)


def citation_safe_draft(answer: str) -> str:
    """Wait for grounded-answer validation before publishing monetary claims."""
    answer = strip_unverified_citation_locations(answer)
    return "" if _VND_AMOUNT.search(answer) or _DRAFT_MONEY.search(answer) else answer


def _vnd_amounts(text: str) -> set[Decimal | str]:
    amounts = set()
    for match in _VND_AMOUNT.finditer(text):
        number = re.sub(r"\s", "", match["number"])
        scale = match["scale"]
        if scale is None or number.count(".") + number.count(",") > 1:
            # Whole đồng is normally written with groups of three digits.
            if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", number):
                number = re.sub(r"[.,]", "", number)
        if number.count(".") + number.count(",") > 1:
            # Keep ambiguous punctuation literal so the same written amount
            # can be quoted, while unrelated numbers cannot support it.
            amounts.add(match[0].strip().casefold())
        else:
            amounts.add(Decimal(number.replace(",", ".")) * _VND_SCALE.get((scale or "").casefold(), 1))
    return amounts


def citation_clauses(answer: str):
    """Yield each group of adjacent references with the text leading up to it."""
    start = 0
    for group in _ADJACENT_CITATIONS.finditer(answer):
        refs = tuple(int(i) for m in _CITATION_GROUP.finditer(group[0]) for i in _SEPARATOR.split(m[1]))
        yield answer[start:group.start()].strip(), refs
        start = group.end()
    if tail := answer[start:].strip():
        yield tail, ()


def monetary_claims_supported(answer: str, sources: Mapping[int, str]) -> bool:
    """Require each stated VND amount to occur in a source cited for that clause."""
    if not _VND_AMOUNT.search(answer):
        return True
    for clause, refs in citation_clauses(answer):
        amounts = _vnd_amounts(clause)
        if amounts:
            evidence = set().union(*(_vnd_amounts(sources.get(ref, "")) for ref in refs))
            if not amounts.issubset(evidence):
                return False
    return True
