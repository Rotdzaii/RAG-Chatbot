"""Compare literal cells in the catalog and teaching plan of the same PDF."""
from dataclasses import dataclass
import re

from rag.course_tables import _same_table_page, _table_lines
from rag.retrieval import RetrievedChunk
from rag.question_outcomes import Outcome, Resolution


@dataclass(frozen=True)
class Entry:
    code: str
    title: str
    credits: str
    semester: str
    source: RetrievedChunk


def named_entries(passages, text):
    """Read a row only under its own header. Never join a note across a page break."""
    columns = previous = section = None
    for source, lines in _table_lines(passages):
        if not _same_table_page(previous, source):
            columns = section = None
        previous = source
        for pos, line in enumerate(lines):
            if re.match(r"^(?:\d+[. ]+)?(danh mục học phần|kế hoạch giảng dạy)\b", line, re.I):
                section = "plan" if "kế hoạch" in line.casefold() else "catalog"
                columns = None
            if not section or "|" not in line:
                continue
            cells = [" ".join(s.split()) for s in line.strip("|").split("|")]
            headings = [s.casefold() for s in cells]
            fields = ("mã học phần", "tên học phần", "tín chỉ", "học kỳ")
            if all(f in headings for f in fields):
                columns = [headings.index(f) for f in fields]
            elif columns and len(cells) > max(columns):
                code, title, credits, term = (cells[k] for k in columns)
                if not (re.fullmatch(r"[\w-]{5,18}", code) and title
                        and re.fullmatch(r"\d{1,2}\*{0,2}", credits) and re.fullmatch(r"[1-9]\d?", term)):
                    continue
                if not any(re.search(r"(?<!\w)" + re.escape(k.casefold()) + r"(?!\w)", text)
                           for k in (title, code)):
                    continue
                note = lines[pos+1] if pos+1 < len(lines) else ""
                yield section, Entry(code.upper(), title, credits, term, source), note


def compare_entries(question, passages, language, budget):
    text = " ".join(question.casefold().split())
    if budget < 2 or not ("danh mục" in text and "kế hoạch" in text and "tín chỉ" in text):
        return None
    if re.search(r"tiên quyết|trợ cấp|học phí|học trước|số giờ|mô tả", text):
        return None
    matches = {"catalog": {}, "plan": {}}
    for role, item, _ in named_entries(passages, text):
        matches[role][item.code, item.title.casefold(), item.credits, item.semester] = item
    if any(len(items) != 1 for items in matches.values()):
        return None
    a, b = [next(iter(items.values())) for items in matches.values()]
    if (a.code != b.code or a.title.casefold() != b.title.casefold()
            or a.source.document_id != b.source.document_id or not a.source.source_file_version_id
            or a.source.source_file_version_id != b.source.source_file_version_id):
        return None
    english = language == "en"
    names = ("Course catalog", "Teaching plan") if english else ("Danh mục học phần", "Kế hoạch giảng dạy")
    lines = []
    for i, (name, entry) in enumerate(zip(names, (a, b)), 1):
        facts = (f"{entry.credits} credits, semester {entry.semester}" if english else
                 f"{entry.credits} tín chỉ, học kỳ {entry.semester}")
        lines.append(f"{name} — {entry.title} ({entry.code}), {facts} [{i}].")
    if (a.credits, a.semester) != (b.credits, b.semester):
        lines.append(("The entries differ. Confirm the applicable rule with the academic office before registration."
                      if english else "Hai bảng có thông tin khác nhau. Hãy xác nhận với đơn vị phụ trách học vụ "
                      "trước khi đăng ký hoặc tính tín chỉ tích lũy.") + " [1][2]")
    return "\n\n".join(lines), [a.source, b.source], Resolution(Outcome.ANSWERED)
