"""Compare declared program loads. A table subtotal is not a program total."""
import re

from rag.langchain_pipeline import no_context_message
from rag.major_catalog import MajorCatalog
from rag.program_evidence import ProgramRecord
from rag.program_fields import declaration_text, major_key
from rag.program_scope import ProgramScope, without_scopes
from rag.question_outcomes import Outcome, Resolution


_REQUEST = re.compile(
    r"\b(?:tổng (?:số )?(?:tín chỉ|tc)|(?:số )?tín chỉ (?:tích lũy|toàn (?:khoá|khóa))|"
    r"khối lượng (?:kiến thức )?toàn khóa)\b"
)
_MODIFIERS = re.compile(
    r"\b(?:so sánh|so với|đối chiếu|giữa|và|với|của|cho|ngành|khóa|khoá|chương trình(?: đào tạo)?|"
    r"tín chỉ|tc|số|toàn khóa|toàn khoá|tích lũy|tích luỹ|chênh(?: lệch| nhau)?|nhau|khác nhau|"
    r"nhiều hơn|ít hơn|cao hơn|thấp hơn|hơn|kém|nào|là|có|bao nhiêu|mấy|lần lượt|từng|"
    r"hãy|vui lòng|cho biết|giúp|mình|tôi|em|tớ|xin|nhé|ạ)\b|[\s,.?!:;()/–-]"
)


def wants_program_totals(question: str, catalog: MajorCatalog) -> bool:
    """Require the whole request to refer to totals, never modules, fees or a second criterion."""
    text = major_key(question)
    mentions = catalog.mentions(text)
    if not mentions or not _REQUEST.search(text) or without_scopes(text) == text:
        return False
    for start, stop, _ in reversed(mentions):
        text = text[:start] + " " + text[stop:]
    return not _MODIFIERS.sub("", _REQUEST.sub(" ", without_scopes(text)))


# Also used as a lexical hint inside the scoped vector search. Python checks
# entire declarations and their context again before accepting a candidate.
_LABEL = (r"tổng (?:số )?tín chỉ(?: toàn khóa| tích lũy)?|tổng khối lượng(?: kiến thức)?|"
          r"khối lượng(?: kiến thức)? toàn khóa|tổng tích lũy")
TOTAL_FIELD = (rf"(?:^|[\r\n])[ \t]*(?:[0-9]+[.)][ \t]*)?(?:{_LABEL}|khối lượng)"
               r"[ \t]*[:：][ \t\r\n]*[0-9]{1,3}[ \t]+(?:tín chỉ|tc)")
_VALUE = re.compile(
    rf"(?:\d+[.)] )?(?P<label>{_LABEL}|khối lượng) *[:：] *(?P<value>[1-9]\d{{0,2}}) (?:tín chỉ|tc)"
    r"(?P<earned> tích lũy)?(?: và [0-9]+ (?:tín chỉ|tc) [^\d.;]+ không tích lũy)?[.]?"
)
_SUBTOTAL = re.compile(r"^(?:\d+[.)] )?(?:học kỳ|học kì|hk ?\d|năm thứ|khối kiến thức|học phần|môn học)\b")


def _declared_total(record: ProgramRecord):
    cover = record.cover
    if not cover or not cover.source_file_version_id or record.gaps or record.mixed_versions or record.ambiguous:
        return None
    excluded = False
    found = {}
    subtotal = False
    for chunk in record.passages or ():
        if chunk.document_id != record.id or chunk.source_file_version_id != cover.source_file_version_id:
            return None
        clean, excluded = declaration_text(chunk.content, excluded)
        for line in re.sub(r"([:：])[ \t]*\r?\n[ \t]*(?=\d)", r"\1 ", clean).splitlines():
            text = major_key(line).replace("khoá", "khóa").replace("luỹ", "lũy")
            if _SUBTOTAL.match(text):
                subtotal = True
            match = _VALUE.fullmatch(text)
            if not match:
                continue
            # An unqualified load can also describe a module. Require an
            # explicit accumulated value on the program's declaration page.
            label = match["label"]
            if label == "khối lượng" and not (match["earned"] and chunk.chunk_id == cover.chunk_id):
                continue
            if subtotal and "toàn khóa" not in label:
                continue
            if chunk.chunk_id != cover.chunk_id and not (
                    "toàn khóa" in label or "tích lũy" in label or match["earned"]):
                continue
            found.setdefault(int(match["value"]), chunk)
    return next(iter(found.items())) if len(found) == 1 else None


def compare_program_totals(scope: ProgramScope, top_k: int):
    """Produce a candidate only. retrieve_facts and generate_verified still gate delivery."""
    missing = (no_context_message("vi"), [], Resolution(Outcome.INSUFFICIENT, ("missing_evidence",)))
    if not 2 <= len(scope.parts) <= top_k:
        return missing
    rows, sources, values = [], [], []
    for i, part in enumerate(scope.parts, 1):
        records = scope.records.get(major_key(part.major), [])
        if len(records) != 1 or not (fact := _declared_total(records[0])):
            return missing
        value, chunk = fact
        if any(c.document_id == chunk.document_id for c in sources):
            return missing
        rows.append(f"{part.major} có {value} tín chỉ [{i}].")
        sources.append(chunk)
        values.append(value)
    if len(values) == 2:
        gap = abs(values[0] - values[1])
        if gap:
            greater = scope.parts[values.index(max(values))].major
            rows.append(f"{greater} nhiều hơn {gap} tín chỉ [1][2].")
        else:
            rows.append("Hai chương trình có số tín chỉ bằng nhau [1][2].")
    return " ".join(rows), sources, Resolution(Outcome.ANSWERED)
