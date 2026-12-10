"""Extract and validate numbered source references from a generated answer."""

from __future__ import annotations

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
