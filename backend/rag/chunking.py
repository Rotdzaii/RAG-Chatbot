from bisect import bisect_left, bisect_right
from dataclasses import dataclass
import re


@dataclass(frozen=True, slots=True)
class TextChunk:
    content: str
    start_offset: int
    end_offset: int


def _end_at_word_boundary(
    text: str, start: int, limit: int, chunk_size: int, overlap: int
) -> int:
    """Avoid cutting a word when whitespace is close to the character limit."""
    if limit == len(text) or not (text[limit - 1].isalnum() and text[limit].isalnum()):
        return limit

    search_window = min(80, chunk_size // 10)
    lower = max(start + overlap, limit - search_window)
    for position in range(limit - 1, lower - 1, -1):
        if text[position].isspace():
            return position + 1
    return limit


def _start_at_word_boundary(
    text: str, target: int, previous_start: int, end: int, overlap: int
) -> int:
    """Keep roughly the same overlap while starting at a nearby word boundary."""
    if target == 0 or not (text[target - 1].isalnum() and text[target].isalnum()):
        return target

    radius = min(40, overlap // 2)
    lower = max(previous_start + 1, target - radius)
    upper = min(end - 1, target + radius)
    candidates = [
        position
        for position in range(lower, upper + 1)
        if text[position - 1].isspace()
    ]
    if not candidates:
        return target
    return min(candidates, key=lambda position: (abs(position - target), position))


def chunk_text_with_offsets(
    text: str,
    chunk_size: int = 1000,
    overlap: int = 150,
    *,
    align_to_words: bool = False,
) -> list[TextChunk]:
    """Return source-offset chunks; word alignment is an opt-in offline candidate.

    Plain text and unstructured PDF pages retain this fixed-window policy.
    """
    if not text.strip():
        raise ValueError("Text must not be empty")
    if chunk_size <= 0:
        raise ValueError("chunk_size must be greater than 0")
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must be at least 0 and less than chunk_size")

    chunks: list[TextChunk] = []
    start = 0
    while start < len(text):
        end = min(start + chunk_size, len(text))
        if align_to_words:
            end = _end_at_word_boundary(text, start, end, chunk_size, overlap)
        raw_chunk = text[start:end]
        content = raw_chunk.strip()
        if content:
            leading_whitespace = len(raw_chunk) - len(raw_chunk.lstrip())
            chunks.append(
                TextChunk(
                    content=content,
                    start_offset=start + leading_whitespace,
                    end_offset=start + len(raw_chunk.rstrip()),
                )
            )

        if end >= len(text):
            break
        next_start = end - overlap
        if align_to_words:
            next_start = _start_at_word_boundary(text, next_start, start, end, overlap)
        start = next_start if next_start > start else end

    return chunks


def chunk_text(text: str, chunk_size: int = 1000, overlap: int = 150) -> list[str]:
    return [
        chunk.content
        for chunk in chunk_text_with_offsets(text, chunk_size, overlap)
    ]


# Structure hints operate only on one extracted page. Never synthesize
# repeated headings in the quoted text or change source offsets.
_SECTION = re.compile(
    r"^(?:(?:học k[ỳì]|semester)\s*\d{1,2}\s*[:：]?$|"
    r"(?:học phần|chuyên đề|course|subject|học k[ỳì]|semester)$|"
    r"(?:[0-9.]+\s+)?(?:mục tiêu|chuẩn đầu ra|danh mục học phần|learning outcomes?)\b)", re.I,
)
_COLUMN = re.compile(
    r"\b(?:mã (?:môn học|học phần|mh|hp)|tên (?:môn học|học phần|mh|hp)|"
    r"số (?:tín chỉ|tc)|course (?:code|name)|credits?|semester)\b", re.I,
)
_ROW = re.compile(r"^(?:\d{1,3}\.?\s*(?:\||\s+\d+\s+\w+)|[A-Z]{2,10}\d{3,10}\b|[EP]LO\s*\d+)", re.I)


def chunk_pdf_page(text: str, chunk_size: int = 1000, overlap: int = 150) -> list[TextChunk]:
    """Pack complete rows, preferring splits before a table or semester heading."""
    if len(text) <= chunk_size or not text.strip() or not 0 <= overlap < chunk_size:
        return chunk_text_with_offsets(text, chunk_size, overlap)
    starts, sections, rows = [], [], []
    offset = 0
    previous = ""
    for raw in text.splitlines(keepends=True):
        line = raw.strip()
        if line:
            starts.append(offset)
            if _SECTION.search(line) or ("|" in line and _COLUMN.search(line)):
                # Keep adjacent column labels with the semester above them.
                if not sections or offset - sections[-1] > 140:
                    sections.append(offset)
            if (_ROW.match(line) or "|" in line or
                    (previous.isdigit() and not line.isdigit()) or line.isdigit()):
                rows.append(offset)
            previous = line
        offset += len(raw)
    if not sections and not rows:
        return chunk_text_with_offsets(text, chunk_size, overlap)
    starts.append(len(text))
    chunks = []
    start = 0
    while start < len(text):
        limit = min(start + chunk_size, len(text))
        end = limit
        if limit < len(text):
            # A complete section which fits in the next window beats cutting
            # through its header. Otherwise advance by whole records or lines.
            for boundaries, minimum in ((sections, start + chunk_size // 2),
                                        (rows, limit - overlap), (starts, start + 1)):
                pos = bisect_right(boundaries, limit) - 1
                if pos >= 0 and boundaries[pos] >= minimum and boundaries[pos] > start:
                    end = boundaries[pos]
                    break
        raw = text[start:end]
        if raw.strip():
            chunks.append(TextChunk(raw.strip(), start + len(raw) - len(raw.lstrip()), start + len(raw.rstrip())))
        if end >= len(text):
            break
        # Overlap using complete lines so a wrapped value can travel with its
        # course name. A single oversized line falls back to a bounded window.
        next_start = starts[bisect_left(starts, max(start + 1, end - overlap))]
        if next_start > end:
            next_start = max(start + 1, end - overlap)
        start = next_start
    return chunks
