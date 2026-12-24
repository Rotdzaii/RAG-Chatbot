"""Read skill pairings from complete, numbered learning outcomes in bound programs."""
import re

from rag.curriculum_facts import _one_version, _outcome_list
from rag.question_outcomes import Outcome, Resolution

# Vocabulary only. Labels, pairings, discipline qualifiers and citations come
# from the matched row, not from the model's paraphrase or a comparison table.
_SKILLS = {
    "tư duy phản biện": "critical thinking",
    "tư duy sáng tạo": "creative thinking",
    "tư duy logic": "logical thinking",
    "tư duy hệ thống": "systems thinking",
    "giải quyết vấn đề": "problem solving",
    "làm việc nhóm": "teamwork",
    "giao tiếp": "communication",
    "phân tích dữ liệu": "data analysis",
    "ra quyết định": "decision making",
    "quản lý dự án": "project management",
}
_DOMAINS = {
    "thiết kế sản phẩm": "product design",
    "thiết kế công nghiệp": "industrial design",
    "phát triển phần mềm": "software development",
    "kỹ thuật phần mềm": "software engineering",
    "quản trị kinh doanh": "business administration",
}


def _read_pair(row, requested, lang):
    # Require complete known phrases. Do not drop an unfamiliar qualifier.
    text = re.sub(r"^(?:vận dụng|thể hiện|áp dụng|sử dụng|phát triển)\s+", "", row)
    text = re.sub(r"^(?:kỹ năng|khả năng)\s+", "", text)
    fields = re.split(r"\s+và\s+", text)
    if len(fields) != 2:
        return None
    terms, phrases = [], []
    for phrase in fields:
        parts = re.split(r"\s+trong (?:lĩnh vực )?", phrase, maxsplit=1)
        term = parts[0]
        if term not in _SKILLS or (len(parts) == 2 and parts[1] not in _DOMAINS):
            return None
        terms.append(term)
        translation = _SKILLS[term]
        if len(parts) == 2:
            translation += " in " + _DOMAINS[parts[1]]
        phrases.append(translation if lang == "en" else phrase)
    if requested not in terms or len(set(terms)) != 2:
        return None
    pos = terms.index(requested)
    return phrases[pos], phrases[1-pos]


def _matched_outcome(record, requested, lang):
    if not _one_version(record.passages):
        return None
    bounded = _outcome_list(record.passages)
    if not bounded:
        return None
    (prefix, count), sources = bounded
    matches = {}
    for source in sources:
        lines = [line.strip() for line in source.content.splitlines() if line.strip()]
        for i, line in enumerate(lines):
            m = re.fullmatch(rf"{prefix}\s*(\d+)(?::\s*|\s+)(.+)", line, re.I)
            if not m or not 1 <= int(m[1]) <= count:
                continue
            row = " ".join(m[2].casefold().split())
            if not re.search(r"\b" + re.escape(requested) + r"\b", row):
                continue
            # A wrapped or cut row must be handled by the general pipeline.
            if not row.endswith(".") and (i+1 == len(lines) or not re.match(
                    rf"(?:{prefix}\s*\d+|kiến thức|kỹ năng|năng lực|\d+\.)", lines[i+1], re.I)):
                return None
            pair = _read_pair(row.rstrip("."), requested, lang)
            if not pair:
                return None
            matches.setdefault((prefix + m[1], *pair), source)
    return next(iter(matches.items())) if len(matches) == 1 else None


def compare_outcome_pairs(question, records, labels, lang, budget):
    """Only resolve an unambiguous pair in each requested intake."""
    if (lang not in ("vi", "en") or not 2 <= len(records) == len(labels) <= budget
            or len({item.id for item in records}) != len(records)):
        return None
    q = " ".join(question.casefold().replace("-", " ").split())
    if (not re.search(r"\b(?:elo|plo|chuẩn đầu ra|learning outcomes?)\b", q)
            or not re.search(r"\b(?:paired|alongside|together with|đi kèm|kết hợp|cùng với)\b", q)
            or re.search(r"\b(?:pi|credit|credits|tín chỉ|bao nhiêu|how many|explain|why|môn học|course)\b", q)):
        return None
    requested = [vi for vi, en in _SKILLS.items() if vi in q or en in q]
    if len(requested) != 1:
        return None
    sources, lines = [], []
    for record, label in zip(records, labels):
        match = _matched_outcome(record, requested[0], lang)
        if not match:
            return None
        (code, skill, other), source = match
        expected = re.search(rf"\b{re.escape(label.casefold())}\s+([ep]lo)\b", q)
        if expected and not code.casefold().startswith(expected[1]):
            return None
        sources.append(source)
        clause = (f"{code} pairs {skill} with {other}" if lang == "en"
                  else f"{code} kết hợp {skill} với {other}")
        lines.append(f"{label.upper()} — {clause} [{len(sources)}].")
    return "\n\n".join(lines), sources, Resolution(Outcome.ANSWERED)
