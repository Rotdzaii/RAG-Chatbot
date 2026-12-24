"""Read facts from curriculum tables. Values must have a column/row label and a source."""
from dataclasses import dataclass, field
import re

from rag.course_requests import CourseRequest, course_requests, course_key, is_course_code
from rag.major_catalog import MajorCatalog, major_display_name, major_key
from rag.program_evidence import ProgramRecord
from rag.program_scope import ProgramScope
from rag.question_outcomes import Outcome, Resolution, combine_resolutions
from rag.retrieval import RetrievedChunk


_CREDITS = re.compile(r"\b(?:tín chỉ|credits?)\b", re.I)
_TERM = re.compile(r"\b(?:học k[ỳì]|k[ỳì] (?:mấy|nào)|semesters?)\b", re.I)
_OTHER = re.compile(
    r"\b(?:nội dung|mô tả|tiên quyết|điều kiện|tổng số|tổng cộng|phân tích|học phí|mục tiêu|"
    r"trợ cấp|mức hỗ trợ|dùng|ứng dụng vào|làm gì|tác dụng|trực tuyến|số tiết|học trước|"
    r"prerequisites?|description|content|requirements?|tuition|total|objectives?|allowance|stipend)\b", re.I,
)
_TERM_HEADING = re.compile(r"^(?:học k[ỳì]|semester)\s*(\d{1,2})\s*[:：]?$", re.I)
_ROW = re.compile(r"^(?:(?:[A-Z]?\d+[.]?\d*)[ |]+)?([A-Z]{2,10}\d{3,10})[ |]+([^|]+)", re.I)
_LIST = re.compile(r"\b(?:học phần|chuyên đề|course|subject)\b", re.I)
_COLUMN = re.compile(r"(?:(?:số )?(?:TC|tín chỉ)|credits?)", re.I)
_TABLE_CREDITS = re.compile(r"\b(?:số tín chỉ|số tc|credits?)\b", re.I)
_NUMBER = re.compile(r"[1-9]\d?")
_PLAN_ROW = re.compile(
    r"^\d{1,3}\s+([1-9]\d?)\s+(\d{2}[a-z]{2,8}\d{3,8})\s+(.+?)\s+([1-9]\d?)\s+\d+\s+(?:BB|TC)\b", re.I,
)


def wants_course_facts(text: str) -> bool:
    return bool(_CREDITS.search(text) or _TERM.search(text))


@dataclass
class Course:
    title: str
    credits: dict[int, RetrievedChunk] = field(default_factory=dict)
    terms: dict[int, RetrievedChunk] = field(default_factory=dict)
    code: str | None = None
    labelled_terms: dict[int, RetrievedChunk] = field(default_factory=dict)


def course_table(record: ProgramRecord) -> list[Course]:
    return read_course_rows(record.passages or [])


def _same_table_page(left, right):
    """Only an uninterrupted run of chunks of a known page may share labels."""
    return (left is not None and getattr(left, "source_file_version_id", None) is not None
            and left.source_file_version_id == right.source_file_version_id
            and left.document_id == right.document_id and left.chunk_index + 1 == right.chunk_index
            and left.page_start and left.page_start == left.page_end == right.page_start == right.page_end)


def _table_lines(passages):
    """Trim partial edge lines in overlapping legacy windows, never merge unrelated text."""
    parts = list(passages)
    skip_prefix = False
    for idx, source in enumerate(parts):
        lines = source.content.splitlines()
        if skip_prefix:
            lines = lines[1:]
        skip_prefix = False
        if idx + 1 < len(parts) and _same_table_page(source, parts[idx + 1]):
            following = parts[idx + 1].content
            # v2 windows overlap by 150 characters minus trimmed whitespace.
            # v3 aligns both edges to complete rows, which may repeat verbatim.
            for size in range(min(150, len(source.content), len(following)), 119, -1):
                if source.content.endswith(following[:size]):
                    prefix = source.content[:-size]
                    if prefix and not prefix.endswith(("\r", "\n")) and "\n" in following[:size]:
                        skip_prefix = True
                    if (len(following) > size and following[size] not in "\r\n"
                            and "\n" in following[:size] and lines):
                        lines.pop()
                    break
        yield source, [line.strip() for line in lines if line.strip()]


def read_course_rows(passages) -> list[Course]:
    """Support vertical two-column lists, delimited course rows and semester blocks."""
    result: dict[tuple[str, str | None], Course] = {}

    def add(title, value, source, *, term=False, code=None):
        title = " ".join(title.strip(" .:;").split())
        if not (3 <= len(title) <= 110 and title[0].isalpha()) or re.search(r"[\[\]|]", title):
            return
        code = code.casefold() if code and is_course_code(code) else None
        item = result.setdefault((course_key(title), code), Course(title, code=code))
        if value:
            (item.terms if term else item.credits)[int(value)] = source
            if term and _TERM.search(source.content):
                item.labelled_terms[int(value)] = source

    previous = None
    for source, lines in _table_lines(passages):
        if not _same_table_page(previous, source):
            mode, semester, credit_header, columns = None, None, False, {}
        previous = source
        for i, line in enumerate(lines):
            following = lines[i + 1] if i + 1 < len(lines) else ""
            if row := _PLAN_ROW.match(line):
                term, code, title, credits = row.groups()
                add(title, term, source, term=True, code=code)
                add(title, credits, source, code=code)
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) >= 2:
                labels = [course_key(c) for c in cells]
                headers = {name: labels.index(label) for name, pattern in (
                    ("name", r"(?:tên )?(?:học phần|môn học|mh|hp)|course(?: name)?|subject"),
                    ("term", r"học k[ỳì]|hk|semester"),
                    ("credits", _COLUMN),
                    ("code", r"mã (?:mh|hp|học phần)|course code"),
                ) for label in labels if re.fullmatch(pattern, label)}
                if "name" in headers and ("credits" in headers or "term" in headers):
                    columns = headers
                    credit_header = "credits" in columns
                    continue
                if columns and max(columns.values()) < len(cells):
                    title = cells[columns["name"]]
                    code = cells[columns["code"]] if "code" in columns else None
                    for field in ("term", "credits"):
                        value = cells[columns[field]] if field in columns else None
                        if value and _NUMBER.fullmatch(value):
                            add(title, value, source, term=field == "term", code=code)
                    if semester and "term" not in columns:
                        add(title, semester, source, term=True, code=code)
                    continue
            if re.match(r"^(?:ghi chú|nguồn|source|notes?)\s*[:：]", line, re.I):
                mode, semester, credit_header, columns = None, None, False, {}
                continue
            if _TABLE_CREDITS.search(line):
                credit_header = True
            if _LIST.fullmatch(line) and _COLUMN.fullmatch(following):
                mode, semester, credit_header, columns = "credits", None, False, {}
            elif re.fullmatch(r"học k[ỳì]|semester", line, re.I) and _LIST.search(following):
                mode, semester, credit_header, columns = "schedule", None, False, {}
            elif heading := _TERM_HEADING.fullmatch(line):
                mode, semester, credit_header, columns = "block", heading[1], False, {}
            elif mode == "credits" and _NUMBER.fullmatch(following):
                add(line, following, source)
            elif mode == "schedule" and _NUMBER.fullmatch(line):
                # Read continuations within this chunk. The next overlapping chunk
                # can supply a complete row that was cut at a page-local boundary.
                row = []
                for cell in lines[i + 1:]:
                    if _NUMBER.fullmatch(cell) or re.match(r"(?:Nguồn|Source):", cell, re.I):
                        break
                    row.append(cell)
                titles = " ".join(row).split(";")
                for n, title in enumerate(titles):
                    if title.endswith(".") or n < len(titles) - 1:
                        add(title, line, source, term=True)
            elif row := _ROW.match(line):
                code, title = row.groups()
                if mode == "block" and semester:
                    add(title, semester, source, term=True, code=code)
                if credit_header:
                    # Never use an unlabeled trailing number in a semester block as credits.
                    tail = line[row.end():].lstrip(" |").split("|")[0].strip()
                    split = re.fullmatch(r"\d+[ ]*\|[ ]*(\d{1,2})[ ]*\|[ ]*\d{1,2}", following)
                    if _NUMBER.fullmatch(tail) or split:
                        add(title, tail if _NUMBER.fullmatch(tail) else split[1], source, code=code)
            elif credit_header and (match := re.fullmatch(r"(?:[IVX]+\.\d+\.?\s*\|?\s*)([^|]+)\|\s*(\d{1,2})", line)):
                add(match[1], match[2], source)
    # An unlabelled row can complement a coded row only if its name identifies
    # exactly one code inside this file version. Keep homonyms separate.
    by_name: dict[str, list[Course]] = {}
    for (name, code), course in result.items():
        if code:
            by_name.setdefault(name, []).append(course)
    for name, candidates in by_name.items():
        if len(candidates) == 1 and (plain := result.pop((name, None), None)):
            for attr in ("credits", "terms", "labelled_terms"):
                target = getattr(candidates[0], attr)
                for value, source in getattr(plain, attr).items():
                    target.setdefault(value, source)
    return list(result.values())


def _matches(rows: list[Course], request: CourseRequest) -> list[Course]:
    return [c for c in rows if (not request.code or c.code == request.code)
            and (not request.title or course_key(c.title) == request.title)]


def answer_courses(scope: ProgramScope, catalog: MajorCatalog, question: str, language: str | None, budget: int):
    if language not in (None, "vi", "en") or not wants_course_facts(question):
        return None
    groups = [[course for record in scope.records[major_key(part.major)] for course in course_table(record)]
              for part in scope.parts]
    all_courses = [course for group in groups for course in group]
    titles = {course_key(c.title): c.title for c in all_courses}
    codes = {c.code for c in all_courses if c.code}
    requests = course_requests(question, catalog, scope.parts, titles, codes)
    if requests is None:
        return None
    en = language == "en"
    if not requests:
        text = ("Which course belongs to each program?" if en
                else "Bạn muốn tra học phần nào của từng ngành? Hãy ghi mã học phần cạnh tên ngành.")
        return text, [], Resolution(Outcome.CLARIFY, ("missing_input",))
    remaining = course_key(question)
    for title in sorted(titles, key=len, reverse=True):
        if title in remaining:
            remaining = re.sub(rf"(?<!\w){re.escape(title)}(?!\w)", " ", remaining)
    if _OTHER.search(remaining):
        return None
    missing = "not verified" if en else "chưa xác minh"
    # Respect separate attributes when each clause is a complete lookup.
    clauses = [clause.strip() for clause in re.split(
        r"[;?]|\s*,?\s+(?:còn|whereas|while)\s+|\s+(?:và|and)\s+(?=học phần|môn |course )",
        course_key(question), flags=re.I,
    ) if clause.strip()]
    if not all(wants_course_facts(clause) for clause in clauses):
        clauses = []
    sources, numbers, sections, outcomes = [], {}, [], []
    for pos, part in enumerate(scope.parts):
        reserve = sum(any(_matches(group, req) for req in reqs)
                      for group, reqs in zip(groups[pos + 1:], requests[pos + 1:]))
        lines = []
        for req in requests[pos]:
            entries = _matches(groups[pos], req)
            matched = [c for c in clauses if re.search(rf"(?<!\w){re.escape(req.code or req.title)}(?!\w)", c)]
            target = matched[0] if len(matched) == 1 else question
            fields = []
            if _CREDITS.search(target):
                fields.append(("credits", "credits" if en else "tín chỉ"))
            if _TERM.search(target):
                fields.append(("terms", "semester" if en else "học kỳ"))
            name = major_display_name(part.major, language)
            variants = sorted({c.code.upper() for c in entries if c.code})
            if len(variants) > 1 or len({course_key(c.title) for c in entries}) > 1:
                options = ", ".join(variants if len(variants) > 1 else sorted({c.title for c in entries}))
                subject = titles.get(req.title, req.code or "")
                text = (f"{name} — {subject}. Which course do you mean ({options})?" if en else
                        f"{name} — {subject}. Bạn muốn tra học phần nào ({options})?")
                return text, [], Resolution(Outcome.CLARIFY, ("missing_input",))
            title = entries[0].title if entries else titles.get(req.title, req.title)
            if title and en:
                title = f"“{title}”"
            if req.code:
                title = f"{title} ({req.code.upper()})" if title else req.code.upper()
            # Never join a credit value in one file to a term in another.
            best = max(entries, key=lambda e: sum(bool(getattr(e, f)) for f, _ in fields), default=None)
            facts = []
            for attr, label in fields:
                values = {v for entry in entries for v in getattr(entry, attr)}
                data = getattr(best, attr) if best and len(values) == 1 else {}
                source = next(iter(data.values()), None)
                # A single lookup can cite the occurrence with the table label.
                # Lists can share the overlapping passage containing multiple rows.
                if attr == "terms" and data and len(requests[pos]) == 1:
                    source = best.labelled_terms.get(next(iter(data)), source)
                if not source or (source.chunk_id not in numbers and len(sources) >= budget - reserve):
                    facts.append(f"{label} {missing}")
                    reason = "context_budget" if source else "missing_evidence"
                    outcomes.append(Resolution(Outcome.INSUFFICIENT, (reason,)))
                    continue
                if source.chunk_id not in numbers:
                    sources.append(source)
                    numbers[source.chunk_id] = len(sources)
                value = next(iter(data))
                fact = f"{value} {label}" if attr == "credits" else f"{label} {value}"
                facts.append(f"{fact} [{numbers[source.chunk_id]}]")
                outcomes.append(Resolution(Outcome.ANSWERED))
            lines.append(f"- {title} — " + ", ".join(facts) + ".")
        sections.append(f"**{major_display_name(part.major, language)}**\n\n" + "\n".join(lines))
    return "\n\n".join(sections), sources, combine_resolutions(outcomes)
