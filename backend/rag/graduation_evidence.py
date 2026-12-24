"""Ground curriculum limits in the relevant study plan or graduation clause."""
import re

from rag.course_tables import course_table
from rag.curriculum_facts import _one_version
from rag.question_outcomes import Outcome, Resolution


def thesis_weight(question, record, lang):
    """When only a schedule is available, cite the row, never invent a grade weight."""
    q = " ".join(question.casefold().split())
    if not (re.search(r"\b(?:thesis|dissertation|khóa luận)\b", q)
            and re.search(r"\b(?:oral defen[cs]e|viva|bảo vệ)\b", q)
            and re.search(r"weight|percentage|percent|tỷ (?:lệ|trọng)|trọng số|phần trăm|%", q)):
        return None
    if not _one_version(record.passages):
        return None
    # Never shortcut a rubric that could actually supply the requested value.
    for part in record.passages:
        s = " ".join(part.content.casefold().split())
        if re.search(r"oral defen[cs]e|\bviva\b|bảo vệ (?:khóa luận|tốt nghiệp|đồ án)|"
                     r"trọng số|điểm bảo vệ|rubric|weighting|defen[cs]e grade|phản biện khóa luận", s):
            return None
        if re.search(r"thesis|khóa luận|bảo vệ", s) and re.search(r"%|phần trăm|hệ số", s):
            return None
    rows = [r for r in course_table(record)
            if r.title.casefold() in {"khóa luận tốt nghiệp", "graduation thesis", "final thesis", "thesis"}]
    if len(rows) != 1 or len(rows[0].terms) != 1 or len(rows[0].credits) != 1:
        return None
    term, source = next(iter(rows[0].terms.items()))
    credits, credit_source = next(iter(rows[0].credits.items()))
    if source.chunk_id != credit_source.chunk_id:
        return None
    if lang == "en":
        answer = (f"The study plan lists the thesis as a {credits}-credit course in semester {term} [1]. "
                  "I cannot verify the oral defense percentage from the plan. "
                  "Check the thesis assessment rubric for the grading breakdown.")
    else:
        answer = (f"Kế hoạch học tập ghi khóa luận tốt nghiệp có {credits} tín chỉ ở học kỳ {term} [1]. "
                  "Chưa đủ căn cứ xác định tỷ trọng điểm bảo vệ. Hãy xem bảng tiêu chí chấm khóa luận.")
    return answer, [source], Resolution(Outcome.INSUFFICIENT, ("missing_evidence",))


_GPA = re.compile(r"điểm trung bình tích lũy (?:từ|tối thiểu|ít nhất) (\d(?:[,.]\d+)?)\s*/\s*(\d{1,2})\b")
_HEADING = re.compile(r"(?im)^[ \t]*(?:\d+(?:\.\d+)*\.?\s+)?điều kiện (?:xét )?tốt nghiệp[ \t]*:?[ \t]*$")
_NEXT = re.compile(r"(?m)^\s*(?:\d+(?:\.\d+)*\.\s+\D|nguồn đối chiếu\b)")


def _graduation_clause(record):
    """Read only an explicit graduation section, never the question or a nearby comparison."""
    if not _one_version(record.passages):
        return None
    facts = {}
    for part in record.passages:
        raw = part.content.casefold().replace("\r", "")
        for heading in _HEADING.finditer(raw):
            body = " ".join(_NEXT.split(raw[heading.end():], maxsplit=1)[0].split())
            if re.search(r"ví dụ|đối sánh|so sánh với", body):
                continue
            values = set(_GPA.findall(body))
            if len(values) > 1:
                return None
            if values:
                facts[next(iter(values))] = part
            elif "quy chế" in body and "sổ tay sinh viên" in body and not re.search(r"điểm trung bình|\bgpa\b", body):
                facts[None] = part
    return next(iter(facts.items())) if len(facts) == 1 else None


def graduation_comparison(question, named_records, lang, budget):
    """Compare a numeric GPA rule with a referral, retaining one source per program."""
    if len(named_records) != 2 or budget < 2:
        return None
    if not re.search(r"điểm trung bình tích lũy|\bgpa\b", question, re.I) or not re.search(
            r"tốt nghiệp|graduat", question, re.I):
        return None
    if re.search(r"học bổng|scholarship|tín chỉ|credit|ngoại ngữ|xếp loại|cảnh báo", question, re.I):
        return None
    if named_records[0][1].id == named_records[1][1].id:
        return None
    clauses = [_graduation_clause(item) for _, item in named_records]
    if not all(clauses) or sum(v is None for v, _ in clauses) != 1:
        return None
    sources, lines = [], []
    for (name, _), (value, source) in zip(named_records, clauses):
        sources.append(source)
        ref = f"[{len(sources)}]"
        if value is None:
            if lang == "en":
                lines.append(f"{name} refers students to the academic regulations and student handbook {ref}. "
                             "This section does not specify a minimum cumulative GPA.")
            else:
                lines.append(f"Mục điều kiện tốt nghiệp của {name} dẫn đến quy chế đào tạo và sổ tay sinh viên {ref}. "
                             "Mục này không nêu mức điểm trung bình tích lũy tối thiểu.")
        else:
            score, scale = value
            lines.append((f"{name} requires a cumulative GPA of at least {score.replace(',', '.')}/{scale} {ref}."
                          if lang == "en" else
                          f"{name} yêu cầu điểm trung bình tích lũy từ {score}/{scale} {ref}."))
    lines.append("Check the regulations for the relevant program and intake before applying the same threshold."
                 if lang == "en" else
                 "Chưa đủ căn cứ để áp dụng cùng ngưỡng điểm cho hai ngành. Hãy tra quy chế của đúng ngành và khóa.")
    return "\n\n".join(lines), sources, Resolution(Outcome.PARTIAL, ("missing_evidence",))
