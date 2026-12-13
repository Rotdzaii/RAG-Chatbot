"""Read facts from curriculum tables. Values must have a column/row label and a source."""
from dataclasses import dataclass, field
import re

from rag.major_catalog import major_display_name, major_key
from rag.program_evidence import ProgramRecord
from rag.program_scope import ProgramScope
from rag.question_outcomes import Outcome, Resolution, combine_resolutions
from rag.retrieval import RetrievedChunk


_CREDITS = re.compile(r"\b(?:tín chỉ|credits?)\b", re.I)
_TERM = re.compile(r"\b(?:học k[ỳì]|k[ỳì] (?:mấy|nào)|semesters?)\b", re.I)
_OTHER = re.compile(
    r"\b(?:nội dung|mô tả|tiên quyết|điều kiện|tổng số|tổng cộng|phân tích|học phí|mục tiêu|"
    r"prerequisites?|description|content|requirements?|tuition|total|objectives?)\b", re.I,
)
_TERM_HEADING = re.compile(r"^(?:học k[ỳì]|semester)\s*(\d{1,2})\s*[:：]?$", re.I)
_ROW = re.compile(r"^(?:(?:[A-Z]?\d+[.]?\d*)[ |]+)?([A-Z]{2,10}\d{3,10})[ |]+([^|]+)")
_LIST = re.compile(r"\b(?:học phần|chuyên đề|course|subject)\b", re.I)
_COLUMN = re.compile(r"(?:(?:số )?(?:TC|tín chỉ)|credits?)", re.I)
_TABLE_CREDITS = re.compile(r"\b(?:số tín chỉ|số tc|credits?)\b", re.I)
_NUMBER = re.compile(r"[1-9]\d?")
_JOIN = re.compile(r"(?:\s*(?:,|;|&)\s*|\s+(?:và|với|and)\s+)(?:học phần |môn học |môn )?", re.I)


def wants_course_facts(text: str) -> bool:
    return bool(_CREDITS.search(text) or _TERM.search(text))


def _key(value: str) -> str:
    return major_key(value).replace("khoá", "khóa").strip(" .:;“”\"")


@dataclass
class Course:
    title: str
    credits: dict[int, RetrievedChunk] = field(default_factory=dict)
    terms: dict[int, RetrievedChunk] = field(default_factory=dict)
    codes: set[str] = field(default_factory=set)


def course_table(record: ProgramRecord) -> dict[str, Course]:
    """Support vertical two-column lists, delimited course rows and semester blocks."""
    result: dict[str, Course] = {}

    def add(title, value, source, *, term=False, code=None):
        title = " ".join(title.strip(" .:;").split())
        if not (3 <= len(title) <= 110 and title[0].isalpha()) or re.search(r"[\[\]|]", title):
            return
        item = result.setdefault(_key(title), Course(title))
        if code:
            item.codes.add(code.casefold())
        if value:
            (item.terms if term else item.credits)[int(value)] = source

    previous = None
    mode = None
    for source in record.passages or ():
        if not source.page_start or previous != source.page_start:
            mode = None
        previous = source.page_start
        lines = [line.strip() for line in source.content.splitlines() if line.strip()]
        semester = None
        columns = {}
        credit_header = False
        for i, line in enumerate(lines):
            following = lines[i + 1] if i + 1 < len(lines) else ""
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) >= 2:
                labels = [_key(c) for c in cells]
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
            if _TABLE_CREDITS.search(line):
                credit_header = True
            if _LIST.fullmatch(line) and _COLUMN.fullmatch(following):
                mode = "credits"
            elif re.fullmatch(r"học k[ỳì]|semester", line, re.I) and _LIST.search(following):
                mode = "schedule"
            elif heading := _TERM_HEADING.fullmatch(line):
                mode, semester, credit_header, columns = "block", heading[1], False, {}
            elif re.match(r"^(?:nguồn|source)\s*:", line, re.I):
                mode, semester, credit_header, columns = None, None, False, {}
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
    return result


def _requested(text: str, tables: list[dict[str, Course]]) -> list[str]:
    """Match longest titles first. Preserve conjunctions inside known course names."""
    text = _key(text)
    # Bound candidate matching by question length, not the number of indexed courses.
    titles = {key: key for table in tables for key in table if key in text}
    for table in tables:
        for key, item in table.items():
            for code in item.codes:
                if code in text:
                    titles.setdefault(code, key)
    if not titles:
        return []
    pattern = "|".join(re.escape(name) for name in sorted(titles, key=len, reverse=True))
    matches = list(re.finditer(rf"(?<!\w)(?:{pattern})(?!\w)", text))
    if not matches:
        return []
    span = re.search(
        r"(?:học phần|môn học|môn|courses?) (.+?) (?=(?:thuộc|của|ở|trong) (?:hai )?ngành|có (?:bao nhiêu|mấy)|được (?:bố trí|dạy|xếp))",
        text,
    )
    if span:
        # Keep an explicitly requested but absent course instead of silently
        # dropping it. Shield matched titles before splitting the list.
        protected = []

        def marker(match):
            protected.append(titles[match[0]])
            return f"\x00{len(protected) - 1}\x00"

        parts = _JOIN.split(re.sub(rf"(?<!\w)(?:{pattern})(?!\w)", marker, span[1].replace("\x00", " ")))
        if protected:
            requested = []
            for name in parts:
                if match := re.fullmatch(r"\x00(\d+)\x00", name.strip(" .“”\"")):
                    requested.append(protected[int(match[1])])
                elif re.fullmatch(r"[\w ()/-]{2,100}", name):
                    requested.append(name)
                else:
                    return []
            return list(dict.fromkeys(requested))
    if any(re.match(r"\s+\d+\b", text[m.end():]) for m in matches):
        return []  # A numbered variant is not the unnumbered course.
    return list(dict.fromkeys(titles[m[0]] for m in matches))


def answer_courses(scope: ProgramScope, question: str, language: str | None, budget: int):
    if language not in (None, "vi", "en") or not wants_course_facts(question):
        return None
    tables = {name: [course_table(record) for record in records] for name, records in scope.records.items()}
    all_tables = [table for group in tables.values() for table in group]
    titles = _requested(question, all_tables)
    if not titles or len(titles) > 12:
        return None
    # A title may itself contain a task verb. Remove recognized titles before
    # checking whether a table-only response would ignore a second intent.
    remaining = _key(question)
    for key in sorted(titles, key=len, reverse=True):
        if any(key in table for table in all_tables):
            remaining = re.sub(rf"(?<!\w){re.escape(key)}(?!\w)", " ", remaining)
    if _OTHER.search(remaining):
        return None
    en = language == "en"
    missing = "not verified" if en else "chưa xác minh"
    fields = []
    if _CREDITS.search(question):
        fields.append(("credits", "credits" if en else "tín chỉ"))
    if _TERM.search(question):
        fields.append(("terms", "semester" if en else "học kỳ"))
    sources, numbers, sections, outcomes = [], {}, [], []
    for pos, part in enumerate(scope.parts):
        # Reserve a citation for each remaining program that has a matching row.
        reserve = sum(any(key in table for table in tables[major_key(p.major)] for key in titles)
                      for p in scope.parts[pos + 1:])
        group = tables[major_key(part.major)]
        lines = []
        for key in titles:
            entries = [table[key] for table in group if key in table]
            title = next((table[key].title for table in all_tables if key in table), key)
            # Never join a credit value in one file to a term in another.
            best = max(entries, key=lambda e: sum(bool(getattr(e, f)) for f, _ in fields), default=None)
            facts = []
            for attr, label in fields:
                values = {v for entry in entries for v in getattr(entry, attr)}
                data = getattr(best, attr) if best and len(values) == 1 else {}
                source = next(iter(data.values()), None)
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
            if en:
                title = f"“{title}”"
            lines.append(f"- {title} — " + ", ".join(facts) + ".")
        sections.append(f"**{major_display_name(part.major, language)}**\n\n" + "\n".join(lines))
    return "\n\n".join(sections), sources, combine_resolutions(outcomes)
