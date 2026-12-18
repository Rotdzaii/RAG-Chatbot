"""Class time from verified LT / TH / TT tables. Never infer hours from credits."""
from contextlib import closing
from dataclasses import dataclass, replace
import re

import pypdfium2 as pdfium
from sqlalchemy import select
from sqlalchemy.orm import Session

from rag.models import Chunk, Document, SourceFileVersion
from rag.ocr import _PDFIUM_LOCK
from rag.pdf_layout import MAX_CHARACTERS
from rag.program_evidence import ProgramRecord
from rag.program_fields import major_key
from rag.retrieval import RetrievedChunk, active_document_scope
from rag.source_files import read_version
from rag.source_metadata import RetrievalFilters


@dataclass(frozen=True)
class _Row:
    page: int
    credits: int
    lecture: int
    practice: int
    outside: int
    label: str = ""
    unit: str = "tiết"
    transcription: str = ""


_HEADER = re.compile(
    r"\b(?P<index>STT)\s+Mã học phần.{1,150}?Số\s+(?P<credit>tín)\s+chỉ\s+Số tiết\s+"
    r"\(LT/TH/TT\).{1,150}?\b(?P<lt>LT)\s+(?P<th>TH)\s+\(/ĐA\)\s+(?P<tt>TT)\b", re.S | re.I,
)
_SECTION = re.compile(
    r"(?im)^[ \t]*(?P<number>\d+(?:\.\d+)*)\.[ \t]*Kiến thức (?:giáo dục )?"
    r"(?P<group>đại cương|chuyên nghiệp|ngành|tốt nghiệp)\s+(?P<credits>[1-9]\d{0,2})(?: tín chỉ)?[ \t]*\r?$"
)
_FOOT = re.compile(r"(?im)^[ \t-]*LT:\s*lý thuyết\b")



def _require(ok):
    if not ok:
        raise ValueError("Incomplete or ambiguous curriculum table")


def _native_rows(tp, text, header, page):
    # Locate columns from this page's own header. Blank cells in extracted
    # prose otherwise move practice time into the lecture column.
    def center(start, end):
        left, bottom, _, top = tp.get_charbox(start)
        right = tp.get_charbox(end - 1)[2]
        return (left + right) / 2, (bottom + top) / 2

    columns = [center(*header.span(key))[0] for key in ("index", "credit", "lt", "th", "tt")]
    _require(all(b - a > 30 for a, b in zip(columns, columns[1:])))
    foot = _FOOT.search(text, header.end())
    end = foot.start() if foot else len(text)
    headings = list(_SECTION.finditer(text, header.end(), end))
    cells = []
    for number in re.finditer(r"(?<!\S)\S*\d\S*(?!\S)", text[header.end():end]):
        start = header.end() + number.start()
        if any(m.start() <= start < m.end() for m in headings) or re.fullmatch(r"(?:\d+\.){2,}", number[0]):
            continue
        x, y = center(start, start + len(number[0]))
        col = min(range(5), key=lambda i: abs(x - columns[i]))
        if abs(x - columns[col]) <= 12:
            _require(re.fullmatch(r"[1-9]\d{0,2}", number[0]))
            cells.append((start, col, y, int(number[0])))
    indices = [(i, y, n) for i, col, y, n in cells if col == 0]
    _require(indices and len(indices) < 100)
    events = [(m.start(), (m["group"].casefold(), int(m["credits"]))) for m in headings]
    for pos, (start, y, n) in enumerate(indices):
        stop = indices[pos + 1][0] if pos + 1 < len(indices) else end
        row = [(col, val) for _, col, cy, val in cells if abs(cy - y) <= 4]
        _require(len(row) == len(dict(row)))
        data = dict(row)
        label = " ".join(text[start:stop].lower().split())
        _require(re.search(r"\b(?:bb|tc)\b", label))
        events.append((start, (n, _Row(page, *(data.get(i, 0) for i in range(1, 5)), label))))
    # Unassigned numbers or intersecting rows mean the alignment is unsafe.
    _require(all(sum(abs(cy - y) <= 4 for _, y, _ in indices) == 1 for _, _, cy, _ in cells))
    return [event for _, event in sorted(events)]


def _pipe_rows(text, page):
    # Some pages carry a text transcription under a scanned table.
    _require("Thứ tự số tiết: lý thuyết / thực hành hoặc đồ án / thực tập" in text)
    _require("Mã học phần | Tên học phần | Tín chỉ | Học kỳ | BB/TC | Số tiết" in text)
    events = []
    for line in text.splitlines():
        if match := _SECTION.fullmatch(line.strip()):
            events.append((match["group"].casefold(), int(match["credits"])))
        elif "|" in line and not line.strip().startswith("Mã học phần"):
            fields = [v.strip() for v in line.split("|")]
            _require(len(fields) == 6 and re.fullmatch(r"\d{2}[A-Z]{2,8}\d{3,8}", fields[0]))
            _require(fields[4] == "BB" and re.fullmatch(r"[1-9]\d?", fields[2]))
            hours = [v.strip() for v in fields[5].split("/")]
            _require(len(hours) == 3 and all(re.fullmatch(r"\d{1,3}|[-–—]", v) for v in hours))
            events.append((None, _Row(page, int(fields[2]), *(int(v) if v.isdigit() else 0 for v in hours), fields[0])))
    _require(events)
    return events


# Transcribed tables declare the order separately from the individual
# course rows. A missing breakdown can only be resolved when the reported
# total equals the sum of the non-negative components already supplied.
_ORDER = re.compile(r"thứ tự số (giờ|tiết)\s*:\s*([^\r\n.]+)", re.I)
_TABLE = re.compile(r"mã học phần\s*\|\s*tên học phần\s*\|\s*tín chỉ\s*\|\s*học kỳ\s*\|\s*bb/tc\s*\|\s*số (giờ|tiết)", re.I)
_TOP = re.compile(r"(i{1,2}|[12])\.\s*kiến thức (?:giáo dục )?(đại cương|chuyên nghiệp) (\d{1,3}) tín chỉ", re.I)
_SUB = re.compile(r"(i{1,2}|[12])\.(\d{1,2})\.? .+? (\d{1,3}) tín chỉ", re.I)
_COLUMN = {"tổng": "total", "tổng giờ": "total", "tổng tiết": "total",
           "lý thuyết": "lt", "lt": "lt", "thực hành": "th", "th": "th",
           "đồ án": "project", "đa": "project", "thực tập": "tt", "thực tế": "tt", "tt": "tt"}


def _expanded_table(pages):
    events, seen = [], set()
    current = unit = subtotal = None
    subgroup = earned = 0
    for page, text in pages:
        orders = _ORDER.findall(text)
        tables = list(_TABLE.finditer(text))
        _require(len(orders) == len(tables) == 1)
        order_unit, header = orders[0]
        _require(order_unit.lower() == tables[0][1].lower())
        _require(unit in (None, order_unit.lower()))
        unit = order_unit.lower()
        columns = [_COLUMN.get(c.strip().lower()) for c in header.split("/")]
        _require(len(columns) == len(set(columns)) and set(columns) in (
            {"total", "lt", "th", "tt"}, {"total", "lt", "th", "project", "tt"}))
        lines = text[tables[0].end():].splitlines()
        for pos, line in enumerate(lines):
            line = " ".join(line.split())
            if not line or line.lower().startswith(("tiên quyết:", "học trước:", "tên tiếng anh:")):
                continue
            if m := _TOP.fullmatch(line):
                _require(subtotal is None or earned == subtotal)
                name = m[2].lower()
                expected = "đại cương" if not events else "chuyên nghiệp"
                _require(name == expected)
                _require(m[1].upper() in (("1", "I") if not events else ("2", "II")))
                current, subgroup, subtotal = m[1].upper(), 0, None
                events.append((name, int(m[3])))
                continue
            if m := _SUB.fullmatch(line):
                _require(current == m[1].upper() and int(m[2]) == subgroup + 1)
                _require(subtotal is None or earned == subtotal)
                subgroup, subtotal, earned = int(m[2]), int(m[3]), 0
                continue
            if re.match(r"^(?:[-•] )?LT: lý thuyết\b", line, re.I):
                _require(page == pages[-1][0] and not any("|" in tail for tail in lines[pos:]))
                break
            fields = [field.strip() for field in line.split("|")]
            _require(current and len(fields) == 6 and fields[1] and fields[4] == "BB")
            code = fields[0]
            _require(re.fullmatch(r"[A-Z0-9]{4,20}", code) and re.search("[A-Z]", code)
                     and re.search("[0-9]", code) and code not in seen)
            seen.add(code)
            _require(re.fullmatch(r"\d{1,2}", fields[2]))
            values = [item.strip() for item in fields[5].split("/")]
            _require(len(values) == len(columns) and all(re.fullmatch(r"\d{1,4}|[-–—]", n) for n in values))
            hours = {key: int(n) for key, n in zip(columns, values) if n.isdigit()}
            total = hours.pop("total", None)
            if total is None or not hours or total != sum(hours.values()):
                raise ValueError("Unreconciled class time")
            credits = int(fields[2])
            earned += credits
            row = _Row(page, credits, hours.get("lt", 0), hours.get("th", 0) + hours.get("project", 0),
                       hours.get("tt", 0), code, unit, line)
            events.append((None, row))
    _require(subtotal is None or earned == subtotal)
    return events


def _read_table(content, first, last):
    events = []
    hierarchy = {}
    expanded = []
    with _PDFIUM_LOCK, pdfium.PdfDocument(content) as pdf:
        _require(1 <= first <= last <= len(pdf) and last - first < 20)
        for p in range(first, last + 1):
            with closing(pdf[p - 1]) as page, closing(page.get_textpage()) as tp:
                _require(not page.get_rotation() and 0 < tp.count_chars() <= MAX_CHARACTERS)
                text = tp.get_text_range()
                _require(len(text) == tp.count_chars())
                order = _ORDER.search(text)
                if expanded or (order and re.search(r"\btổng\b", order[2], re.I)):
                    _require(not events)
                    expanded.append((p, text))
                    continue
                for section in _SECTION.finditer(text):
                    name = section["group"].casefold()
                    _require(name not in hierarchy)
                    hierarchy[name] = section["number"].split(".")
                header = _HEADER.search(text)
                events.extend(_native_rows(tp, text, header, p) if header else _pipe_rows(text, p))
    if expanded:
        return _expanded_table(expanded)
    # A separate top-level block cannot be included merely because it
    # appears after the professional block. Only add its numbered children.
    _require({"đại cương", "chuyên nghiệp"} <= hierarchy.keys())
    parent = hierarchy["chuyên nghiệp"]
    _require(len(parent) == len(hierarchy["đại cương"]) == 1 and hierarchy["đại cương"] != parent)
    _require(len({tuple(n) for n in hierarchy.values()}) == len(hierarchy))
    _require(all(number[:-1] == parent for key, number in hierarchy.items()
                 if key not in ("đại cương", "chuyên nghiệp")))
    return events


def _validated_groups(events, total):
    groups, credits = {}, {}
    seen = set()
    for key, value in events:
        if isinstance(key, str):
            _require(key not in groups)
            groups[key] = []
            credits[key] = value
            current = key
            continue
        _require(groups)
        rows = groups[current]
        code = re.search(r"\b\d{2}[a-z]{2,8}\d{3,8}\b", value.label, re.I)
        if code:
            # A native table may print the same code on two distinct
            # numbered courses. Bind identity to the title before the
            # aligned numeric columns, never to prerequisites after BB.
            title = ""
            if key is not None:
                cells = " ".join(str(n) for n in (value.credits, value.lecture, value.practice, value.outside) if n)
                title = value.label[code.end():].partition(f" {cells} bb")[0].strip().casefold()
            identity = (code[0].upper(), title)
            _require(identity not in seen)
            seen.add(identity)
        if key is not None and current != "tốt nghiệp":
            _require(key == len(rows) + 1)
        if not value.credits:
            _require(current == "đại cương" and re.search(
                r"giáo dục (?:thể chất|q\. phòng|quốc phòng)|national defense", value.label))
        else:
            _require(value.lecture + value.practice + value.outside > 0)
        rows.append(value)
    _require({"đại cương", "chuyên nghiệp"} <= groups.keys() and sum(credits.values()) == total)
    for name, group in groups.items():
        _require(sum(row.credits for row in group) == credits[name])
    return groups


def _sum(rows, field):
    return sum(getattr(row, field) for row in rows)


def _format(number):
    return f"{number:,}".replace(",", ".")


def _describe(rows, general):
    unit = rows[0].unit
    counted = [row for row in rows if row.credits]
    lecture, practice = _sum(counted, "lecture"), _sum(counted, "practice")
    name = "giáo dục đại cương" if general else "giáo dục chuyên nghiệp"
    text = (f"Khối kiến thức {name} ({_sum(counted, 'credits')} tín chỉ) có **{_format(lecture + practice)} "
            f"{unit} lên lớp**, gồm {_format(lecture)} {unit} lý thuyết và {_format(practice)} {unit} thực hành/đồ án.")
    if outside := _sum(counted, "outside"):
        text += f" Không cộng {_format(outside)} {unit} ở cột TT."
    extra = [row for row in rows if not row.credits]
    additional = _sum(extra, "lecture") + _sum(extra, "practice")
    if additional:
        subjects = {"Giáo dục thể chất" if "thể chất" in r.label else "Giáo dục quốc phòng"
                    for r in extra if r.lecture or r.practice}
        text += (f" Nếu tính thêm {additional} {unit} {' và '.join(sorted(subjects))},"
                 f" các ô có số cộng được {_format(lecture + practice + additional)} {unit}.")
    missing = {"giáo dục thể chất" if "thể chất" in r.label else "giáo dục quốc phòng"
               for r in extra if not (r.lecture or r.practice or r.outside)}
    if missing:
        text += f" Bảng chưa ghi số {unit} của {' và '.join(sorted(missing))} nên chưa thể tính tổng đầy đủ."
    return text


def answer_hours(session: Session, record: ProgramRecord, topic: str,
                 top_k: int, filters: RetrievalFilters | None, *, unit: str = "tiết",
                 ) -> tuple[str, list[RetrievedChunk]] | None:
    cover = record.cover
    if not cover or not record.passages or cover.mime_type != "application/pdf" or not cover.source_file_version_id:
        return None
    pages = {}
    for chunk in record.passages:
        if chunk.page_start and chunk.page_start == chunk.page_end:
            pages.setdefault(chunk.page_start, []).append(chunk)
    texts = {p: " ".join(" ".join(c.content.split()) for c in chunks) for p, chunks in pages.items()}
    starts = [p for p, t in texts.items() if re.search(r"cấu trúc theo khối kiến thức", t, re.I)]
    # The legend may continue on the next page. Never stop early if that
    # page contains additional rows or if either marker is ambiguous.
    ends = [p for p, t in texts.items() if re.search(r"\bLT:\s*lý thuyết", t, re.I)]
    tails = [p for p, t in texts.items() if re.search(r"\bTT:\s*thực tế", t, re.I)]
    if len(ends) != 1 or len(tails) != 1 or tails[0] - ends[0] not in (0, 1):
        return None
    if tails != ends and ("|" in texts[tails[0]] or _HEADER.search(texts[tails[0]])):
        return None
    totals = {int(m[1]) for t in texts.values() if (m := re.search(
        r"khối lượng kiến thức toàn khóa:\s*(\d{2,3}) tín chỉ", t, re.I))}
    if len(starts) != 1 or len(totals) != 1 or set(range(starts[0], tails[0] + 1)) - pages.keys():
        return None
    version = session.get(SourceFileVersion, cover.source_file_version_id)
    if not version or version.content_hash != record.digest or version.document_id != record.id:
        return None
    try:
        content = read_version(version.id, version.mime_type, version.content_hash, version.byte_size,
                               object_key=version.storage_object_key)
        groups = _validated_groups(_read_table(content, starts[0], ends[0]), totals.pop())
    except (ValueError, OSError, pdfium.PdfiumError, IndexError):
        return None
    general = topic == "general"
    rows = [row for name, group in groups.items() if (name == "đại cương") == general for row in group]
    if any(r.unit != unit for r in rows):
        return None
    cited = sorted({r.page for r in rows})
    if not cited or len(cited) > top_k or any(p not in pages for p in cited):
        return None
    # One link per original table page. Prefer the chunk containing the
    # relevant block heading when two blocks share the same page.
    title = "giáo dục đại cương" if general else "giáo dục chuyên nghiệp"
    sources = []
    for p in cited:
        page_rows = []
        for name, group in groups.items():
            if (name == "đại cương") != general:
                continue
            for index, row in enumerate(group, 1):
                if row.page != p:
                    continue
                # Each aligned row must map back to an indexed excerpt of the
                # same page and version. Overlap must not double-count a row.
                code = re.search(r"\b\d{2}[a-z]{2,8}\d{3,8}\b", row.label, re.I)
                matches = [c for c in pages[p] if not code or code[0].casefold() in c.content.casefold()]
                if row.transcription:
                    matches = [c for c in matches if row.transcription in " ".join(c.content.split())]
                if not matches:
                    return None
                item = code[0] if code else f"row {index}"
                page_rows.append(f"{name} / {item}: {row.credits}, {row.lecture}, {row.practice}, {row.outside}")
        anchor = max(pages[p], key=lambda c: (title in major_key(c.content), c.cosine_distance is not None,
                                             len(c.content)))
        sources.append(replace(anchor, table_rows=tuple(page_rows)))
    # The file may have been paused or replaced while we fetched the original.
    ids = {c.chunk_id for c in sources}
    current = select(Chunk.id).join(Document, Document.id == Chunk.document_id).where(
        Document.id == record.id, Chunk.id.in_(ids), Chunk.source_file_version_id == version.id,
        *active_document_scope(filters),
    )
    if set(session.scalars(current)) != ids:
        return None
    citations = "".join(f"[{i}]" for i in range(1, len(sources) + 1))
    return _describe(rows, general) + " " + citations, sources
