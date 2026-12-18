"""Bounded arithmetic over explicitly labelled curriculum credit declarations."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import re

from rag.curriculum_sections import read_section
from rag.program_evidence import ProgramRecord
from rag.program_fields import major_key


# Only sibling blocks can be added. For example, the professional block
# includes the foundation block. Adding them would charge those credits twice.
_LEVELS = (
    {"đại cương", "chuyên nghiệp"},
    {"cơ sở khối ngành", "cơ sở ngành", "kiến thức ngành", "chuyên ngành", "chuyên sâu",
     "tốt nghiệp", "thực tập tốt nghiệp", "khóa luận tốt nghiệp"},
)
_ALIASES = {name: name for level in _LEVELS for name in level}
_ALIASES.update({"ngành": "kiến thức ngành", "giáo dục đại cương": "đại cương",
                 "giáo dục chuyên nghiệp": "chuyên nghiệp"})
_BLOCK = "|".join(sorted(_ALIASES, key=len, reverse=True))
_PART = r"bắt buộc|lựa chọn|tự chọn"
_UNIT = r"(?:tín chỉ|tc)"
_NUMBER = r"(?:0|[1-9]\d{0,2})"
_TITLE = rf"(?:khối )?(?:kiến thức )?({_BLOCK})"
_PARTS = re.compile(rf"\b({_PART})\b")
_QUERY_BLOCK = re.compile(rf"\b{_TITLE}\b")
_CALCULATE = re.compile(r"\b(?:cộng|tổng|chênh lệch|trừ|nhiều hơn|ít hơn|so sánh|phần trăm|tỷ lệ|tỉ lệ)\b|[%+]")
_FILLER = re.compile(
    r"\b(?:tín chỉ|tc|số|của|nếu|chỉ|riêng|phần trăm|phần|cả|thì|được|là|có|gồm|bao nhiêu|mấy|hai|các|"
    r"và|với|cùng|lại|cho|em|mình|tớ|xin|hỏi|tính|giúp|hãy|vui lòng|nhé|ạ|bằng|giữa|trong|"
    r"ghi rõ phép cộng|ghi rõ phép tính|nêu phép tính|chiếm|so với|nào|tổng cộng|tổng|cộng|"
    r"chênh lệch|trừ|nhiều hơn|ít hơn|so sánh|tỷ lệ|tỉ lệ)\b|[\s,.?!:+%]"
)


@dataclass(frozen=True)
class CreditRequest:
    operation: str
    labels: tuple[str, ...]
    per_course: int | None = None


def _part(name: str) -> str:
    return "lựa chọn" if name == "tự chọn" else name


def credit_request(text: str) -> CreditRequest | None:
    """The original user turn selects the operands. Never use LLM-proposed values."""
    text = major_key(text)
    if count := _count_request(text):
        return count
    if not re.search(rf"\b{_UNIT}\b", text) or not _CALCULATE.search(text):
        return None
    matches = list(_QUERY_BLOCK.finditer(text))
    blocks = [_ALIASES[m[1]] for m in matches]
    parts = [_part(m[1]) for m in _PARTS.finditer(text)]
    if not blocks or len(blocks) != len(set(blocks)):
        return None
    if not any(set(blocks) <= level for level in _LEVELS):
        return None
    if "tốt nghiệp" in blocks and {"thực tập tốt nghiệp", "khóa luận tốt nghiệp"} & set(blocks):
        return None
    if parts:
        if len(blocks) != 1 or len(parts) != 2 or len(set(parts)) != 2:
            return None
        labels = [blocks[0] + " " + part for part in parts]
    else:
        labels = blocks
    if not 2 <= len(labels) <= 6:
        return None
    # Additional operands, negations, numbers, units or conditions are unsafe.
    rest = _PARTS.sub(" ", _QUERY_BLOCK.sub(" ", text))
    if _FILLER.sub("", rest) or ("hai" in rest.split() and len(labels) != 2):
        return None
    operations = [op for op, pattern in (
        ("sum", r"\b(?:cộng|tổng)\b|\+"),
        ("difference", r"\bchênh lệch\b"),
        ("subtract", r"\btrừ\b"),
        ("compare", r"\b(?:so sánh|nhiều hơn|ít hơn)\b"),
        ("ratio", r"\b(?:phần trăm|tỷ lệ|tỉ lệ)\b|%"),
    ) if re.search(pattern, rest)]
    if len(operations) != 1 or (operations[0] != "sum" and len(labels) != 2):
        return None
    if operations[0] in ("subtract", "ratio"):
        # Non-commutative operations require an explicit order and denominator.
        operands = list(_PARTS.finditer(text)) if parts else matches
        between = text[operands[0].end():operands[1].start()]
        marker = "trừ" if operations[0] == "subtract" else "so với"
        if not re.search(rf"\b{marker}\b", between):
            return None
    return CreditRequest(operations[0], tuple(labels))


_PREFIX = r"(?:\d+(?:\.\d+)*\.? )?"
_PAIR = re.compile(rf"{_PREFIX}{_TITLE} ({_PART}) */ *({_PART}) *: *({_NUMBER}) */ *({_NUMBER}) {_UNIT}")
_SINGLE = re.compile(rf"{_PREFIX}{_TITLE}(?: ({_PART}))? *(?::|/|gồm|có) *({_NUMBER}) {_UNIT}")
_MEMBER = re.compile(rf"{_TITLE} \(({_NUMBER}) {_UNIT}\)")
_LIST = re.compile(r"(?:khối )?(?:kiến thức )?(?:giáo dục )?chuyên nghiệp gồm (.+)")


def _count_request(text: str) -> CreditRequest | None:
    """A course count needs one block and an optional exact credit filter."""
    groups = list(_QUERY_BLOCK.finditer(text))
    if len(groups) != 1 or not re.search(r"\b(?:mấy|bao nhiêu|đếm)\b", text):
        return None
    remainder = _QUERY_BLOCK.sub(" ", text)
    course = re.search(r"\b(?:môn(?: học)?|học phần)(?: (?:có )?([1-9]\d?) (?:tín chỉ|tc))?\b", remainder)
    if not course:
        return None
    remainder = remainder[:course.start()] + " " + remainder[course.end():]
    if re.sub(r"\b(?:nhóm|số|lượng|trong|riêng|bao nhiêu|mấy|đếm|có|thuộc|của|gồm|là|giúp|mình|em|ạ)\b|[\s,?!.]",
              "", remainder):
        return None
    return CreditRequest("count", (_ALIASES[groups[0][1]],), int(course[1]) if course[1] else None)


def _course_count(passages, request, top_k):
    label, = request.labels
    # Require a closed section, uninterrupted evidence and a credit total
    # matching every row. A prefix retrieved by similarity is not a list.
    start = re.compile(rf"^{_PREFIX}(?:khối )?{label} *(?:/ *|\()(\d+) tín chỉ\)?[ \t]*$", re.I | re.M)
    end = re.compile(r"^(?:\d+(?:\.\d+)*\.? +[^\W\d_]|[^\W\d_][^|\n]* / \d+ tín chỉ)", re.I | re.M)
    section = read_section(passages, start, end, top_k)
    if not section:
        return None
    lines = section.text.splitlines()[:-1]
    if len(lines) < 3:
        return None
    expected = int(start.fullmatch(lines[0])[1])
    header = [major_key(s) for s in lines[1].split("|")]
    rows = []
    if header[:3] == ["mã học phần", "tên học phần", "tín chỉ"]:
        for line in lines[2:]:
            fields = [s.strip() for s in line.split("|")]
            if (len(fields) != len(header) or not re.fullmatch(r"(?=\w*\d)(?=\w*[A-Z])[A-Z0-9]{4,20}", fields[0])
                    or not fields[1] or not re.fullmatch(r"[1-9]\d?", fields[2])):
                return None
            rows.append((fields[0], int(fields[2])))
    elif [major_key(s) for s in lines[1:3]] == ["học phần", "tín chỉ"]:
        if len(lines[3:]) % 2:
            return None
        for title, credits in zip(lines[3::2], lines[4::2]):
            if not re.search(r"[^\W\d_]", title) or not re.fullmatch(r"[1-9]\d?", credits):
                return None
            rows.append((major_key(title), int(credits)))
    if not rows or len(dict(rows)) != len(rows) or sum(n for _, n in rows) != expected:
        return None
    count = sum(1 for _, n in rows if request.per_course is None or n == request.per_course)
    qualifier = f" {request.per_course} tín chỉ" if request.per_course else ""
    refs = "".join(f"[{i + 1}]" for i in range(len(section.sources)))
    return f"Khối {label} có {count} học phần{qualifier} {refs}.", section.sources


def _declarations(content: str):
    # Parse complete declarations only. Do not harvest a number elsewhere on
    # the page, e.g. a semester, an unrelated row or a negated assertion.
    content = re.sub(r"\bvà[ \t]*\r?\n[ \t]*", "và ", content)
    for line in content.splitlines():
        line = major_key(line).removesuffix(".")
        if m := _PAIR.fullmatch(line):
            for part, value in ((m[2], m[4]), (m[3], m[5])):
                yield _ALIASES[m[1]] + " " + _part(part), int(value)
        elif m := _SINGLE.fullmatch(line):
            yield _ALIASES[m[1]] + (" " + _part(m[2]) if m[2] else ""), int(m[3])
        elif m := _LIST.fullmatch(line):
            items = [_MEMBER.fullmatch(s) for s in re.split(r", | và ", m[1])]
            if all(items):
                for item in items:
                    yield _ALIASES[item[1]], int(item[2])


def _calculate(operation: str, values: list[int]) -> str | None:
    if operation == "sum":
        return " + ".join(map(str, values)) + f" = {sum(values)} tín chỉ"
    a, b = values
    if operation == "difference":
        a, b = max(a, b), min(a, b)
    if operation in ("difference", "subtract"):
        return f"{a} − {b} = {a - b} tín chỉ"
    if operation == "compare":
        sign = ">" if a > b else "<" if a < b else "="
        return f"{a} {sign} {b}, chênh lệch {abs(a - b)} tín chỉ"
    if operation == "ratio" and b:
        percent = Decimal(100 * a) / b
        rounded = percent.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        sign = "=" if rounded == percent else "≈"
        return f"{a} / {b} × 100 {sign} {rounded}%".replace(".", ",")
    return None


def answer_credits(record: ProgramRecord, request: CreditRequest, top_k: int, *, inventory=()):
    cover = record.cover
    if not cover or not cover.source_file_version_id or record.mixed_versions or record.gaps or record.ambiguous:
        return None
    passages = record.passages or ()
    if any(c.document_id != record.id or c.source_file_version_id != cover.source_file_version_id
           for c in passages):
        return None
    if request.operation == "count":
        return _course_count(passages, request, top_k)
    evidence = {}
    for chunk in passages:
        for key, value in _declarations(chunk.content):
            if key not in request.labels:
                continue
            prior = evidence.get(key)
            if prior and prior[0] != value:
                return None
            if not prior or (prior[1].cosine_distance is None and chunk.cosine_distance is not None):
                evidence[key] = value, chunk
    if not all(label in evidence for label in request.labels):
        return None
    # Other passages of this same version can veto a conflicting value,
    # but can never supply an operand outside the retrieval window.
    for chunk in inventory:
        for key, value in _declarations(chunk.content):
            if key in evidence and evidence[key][0] != value:
                return None
    values = [evidence[label][0] for label in request.labels]
    calculation = _calculate(request.operation, values)
    if not calculation:
        return None
    sources = []
    fields = []
    for label in request.labels:
        value, chunk = evidence[label]
        if chunk not in sources:
            sources.append(chunk)
        fields.append(f"{label.capitalize()} {value} tín chỉ [{sources.index(chunk) + 1}].")
    if len(sources) > top_k:
        return None
    refs = "".join(f"[{i + 1}]" for i in range(len(sources)))
    return f"{' '.join(fields)} {calculation} {refs}.", sources
