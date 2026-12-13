"""Locate evidence from the immediately preceding answer without another vector search."""
import re
from unicodedata import combining, normalize

from sqlalchemy import select
from sqlalchemy.orm import Session

from rag.answer_language import explicit_answer_language
from rag.citations import citation_clauses
from rag.models import Chunk, Document
from rag.query_contract import PreviousAnswer, SourcePointer
from rag.question_drafts import cancellable_search
from rag.question_outcomes import Outcome, Resolution
from rag.retrieval import RetrievedChunk, active_document_scope
from rag.source_metadata import RetrievalFilters


# Fast path for source-only questions. Leave additional subject matter to
# the planner, which can also recognize less literal requests for provenance.
_VI = re.compile(
    r"\b(?:nguồn|trích dẫn|nguyên văn|căn cứ|dẫn chứng|bằng chứng|dựa vào đâu|"
    r"(?:đoạn|trang|dòng|tài liệu) (?:nào|mấy)|(?:ở|từ) đâu)\b"
)
_EN = re.compile(r"\b(?:sources?|citations?|references?|evidence|passages?|quotes?|pages?|where|cite)\b")
_CONTEXT = re.compile(
    r"\b(?:vừa rồi|vừa nêu|vừa nói|vừa trả lời|vừa trích|như vậy|như thế|"
    r"(?:thông tin|nội dung|nhận định|kết luận|câu trả lời|con số|đoạn) (?:trên|trước|này|đó|ấy)|"
    r"(?:this|that|those|these) (?:claims?|information|numbers?|facts?)|"
    r"(?:previous|last|above) (?:answers?|responses?|replies|reply)|where did you get (?:this|that))\b"
)
_SHORT = re.compile(
    r"(?:(?:cho (?:tớ|mình|tôi|em) xem|hãy|bạn hãy|please|show me|(?:can|could) you(?: show me)?) )?"
    r"(?:trích (?:dẫn |lại )?(?:nguyên văn )?|xem |quote |show |which |what |on |ở )?"
    r"(?:các |the )?(?:ref|nguồn|trích dẫn|nguyên văn|đoạn|trang|dòng|tài liệu|căn cứ|"
    r"sources?|pages?|citations?|references?|evidence|passages?)"
    r"(?: nào| mấy| đâu| ở đâu| gốc)?(?: ref)*(?: ạ| nhé| please)?"
)
_NUMBERED = re.compile(
    r"\b(?:nguồn|tài liệu|trích dẫn|sources?|references?|citations?)\s*"
    r"(?:(?:số|thứ|number|no\.?)\s*)?#?\s*(\d+(?:\s*(?:[,;]|và|and|&)\s*\d+)*)\b"
)
_BRACKETS = re.compile(r"\[(\d+(?:\s*[,;]\s*\d+)*)\](?!\()")
_LINES = re.compile(r"\b(?:dòng|lines?)\b", re.I)
_NEW = re.compile(
    r"\b(?:(?<!mã )ngành|học phần|môn học|bao nhiêu|mã số|tra cứu|tìm thêm|trên mạng|trang web|"
    r"thời tiết|học phí|major|course|how many|look up|online|internet|web|search|k\d{2,3})\b"
)


def _normalize(question: str) -> str:
    text = normalize("NFC", " ".join(question.casefold().split())).strip(" .,?!:")
    for n, (vi, en) in enumerate(zip(("nhất", "hai", "ba", "tư", "năm"),
                                    ("first", "second", "third", "fourth", "fifth")), 1):
        text = re.sub(rf"\b(nguồn|tài liệu|trích dẫn) thứ {vi}\b", rf"\1 {n}", text)
        text = re.sub(rf"\b{en} (source|reference|citation)\b", rf"\1 {n}", text)
    return text


def _numbers(question: str) -> list[int]:
    matches = [*_NUMBERED.finditer(question), *_BRACKETS.finditer(question)]
    numbers = [n for m in sorted(matches, key=lambda m: m.start()) for n in re.findall(r"\d+", m[1])]
    if any(len(n) > 6 for n in numbers):
        return [0]  # invalid selector, never silently expand it to all references
    return list(dict.fromkeys(map(int, numbers)))


def source_language(question: str, *, planned: bool = False, default: str | None = None) -> str | None:
    """Return the response language only for a request to revisit cited evidence."""
    text = _normalize(question)
    language = explicit_answer_language(question)
    if language:
        text = re.sub(r"[.,?! ]+(?:hãy |please )?(?:trả lời bằng|answer in|respond in) [\w ]+$", "", text)
    short = _NUMBERED.sub("ref", _BRACKETS.sub("ref", text))
    short = re.sub(r"\b(?:nguồn|source|citation|reference) ref\b", "ref", short)
    short = re.sub(r"(?<=ref)(?:,? (?:và |and )?|,)(?=ref)", " ", short)
    clauses = [c.strip() for c in re.split(r"[?;!]\s+", text)]
    if _NEW.search(text) or (len(clauses) > 1 and any(not (_VI.search(c) or _EN.search(c)) for c in clauses)):
        return None
    if planned and not (_VI.search(text) or _EN.search(text) or _CONTEXT.search(text)
                        or re.search(r"\b(?:cơ sở|văn bản|chứng minh|support|basis|proof|verbatim)\b", text)):
        return None
    if not planned and not _SHORT.fullmatch(short):
        if not (_CONTEXT.search(text) and (_VI.search(text) or _EN.search(text))):
            return None
        # A new fact with a citation requirement is not a source-only turn.
        if re.search(r"\b(?:là gì|thế nào|tại sao|vì sao|giải thích|phân tích|why|explain|compare)\b", text):
            return None
    if not language:
        language = "en" if _EN.search(text) else "vi" if _VI.search(text) else default or "vi"
    return language if language in ("vi", "en") else None


def _tokens(text: str) -> set[str]:
    # Fold accents only for ranking, never for the returned original text.
    return set(re.findall(r"\w+", "".join(c for c in normalize("NFD", text.casefold())
                                            if not combining(c))))


def _excerpt(content: str, hints: list[str]) -> str:
    """Pick a contiguous passage, allowing values on the next extracted table line."""
    normalized = " ".join(content.split())
    # Repeated source requests must not rank the page or citation number
    # from our own previous heading as part of the supporting claim.
    for hint in hints:
        quote = re.search(r'^> “(.+)”\s*$', hint, re.M)
        if quote and quote[1] in normalized and not re.search(r"[\[\]]", quote[1]):
            return quote[1]
    # Headings help locate a section (e.g. a cohort on a separate page),
    # but their identifiers need not appear in every individual table row.
    claims = " ".join(re.sub(r"(?m)^\*\*[^*\n]+\*\*\s*\n", "", hint) for hint in hints)
    terms = _tokens(claims)
    document_terms = _tokens(content)
    identifiers = {word for word in terms & document_terms if any(c.isdigit() for c in word)}
    if not identifiers and len(terms & document_terms) < 2:
        terms = _tokens(" ".join(hints))
        identifiers = {word for word in terms & document_terms if any(c.isdigit() for c in word)}
    rows = [row.strip() for row in re.split(r"\n|(?<=[.!?])\s+(?=[A-ZÀ-Ỹ])", content) if row.strip()]

    def rank(span):
        words = _tokens(span)
        common = terms & words
        # Prefer the smallest matching window that includes the claim's values.
        score = len(common) + sum(any(c.isdigit() for c in word) for word in common)
        return score / max(1, len(terms) + len(words)), -len(span)

    # Never turn a document's own reference or Markdown link into a chat citation.
    spans = (" ".join(" ".join(rows[i:j]).split()) for i in range(len(rows))
             for j in range(i + 1, min(len(rows), i + 3) + 1))
    best = max((s for s in spans if not re.search(r"[\[\]]", s) and len(s.split()) >= 2),
               key=rank, default="")
    common = terms & _tokens(best)
    if (len(common) >= 2 or identifiers) and identifiers <= common:
        return best
    # Keep the full chunk for cross-language claims without sufficient overlap
    # or when the answer cites disjoint values in the same chunk.
    return normalized if not re.search(r"[\[\]]", normalized) else ""


def _read_chunks(session: Session, pointers: list[SourcePointer], filters: RetrievalFilters | None):
    statement = (
        select(Chunk.id.label("chunk_id"), Chunk.document_id, Chunk.chunk_index,
               Chunk.source_file_version_id, Chunk.content, Chunk.page_start, Chunk.page_end,
               Document.filename, Document.mime_type, Document.source_url)
        .join(Chunk.document)
        .where(Chunk.id.in_([p.chunk_id for p in pointers]), *active_document_scope(filters))
    )
    with cancellable_search(session):
        return {(row.chunk_id, row.document_id, row.source_file_version_id):
                RetrievedChunk(**row, cosine_distance=None) for row in session.execute(statement).mappings()}


def answer_sources(session: Session, question: str, previous: PreviousAnswer | None,
                   language: str, filters: RetrievalFilters | None, top_k: int) -> tuple[str, list[RetrievedChunk], Resolution]:
    en = language == "en"
    available = {p.citation: p for p in previous.sources} if previous else {}
    requested = _numbers(_normalize(question)) or list(available)
    if not available or not any(n in available for n in requested):
        text = ("I couldn't find that citation in the previous reply. Which document or claim do you mean?"
                if en else "Tớ không thấy nguồn này ở câu trả lời ngay trước. Cậu muốn kiểm tra tài liệu hoặc thông tin nào?")
        return text, [], Resolution(Outcome.CLARIFY, ("missing_input",))
    if len(requested) > top_k:
        text = ("Which source numbers should I show first?" if en
                else "Cậu muốn xem những nguồn số mấy trước?")
        return text, [], Resolution(Outcome.CLARIFY, ("context_budget",))
    chunks = _read_chunks(session, [available[n] for n in requested if n in available], filters)
    hints = {}
    for claim, refs in citation_clauses(previous.content):
        for ref in refs:
            hints.setdefault(ref, []).append(claim)
    sections, sources = [], []
    for n in requested:
        p = available.get(n)
        chunk = chunks.get((p.chunk_id, p.document_id, p.source_file_version_id)) if p else None
        label = f"Source {n} from the previous reply" if en else f"Nguồn số {n} trong câu trả lời trước"
        if not chunk or not (excerpt := _excerpt(chunk.content, hints.get(n, []))):
            sections.append(label + (" is unavailable in the current scope." if en
                                     else " hiện không thể trích dẫn trong phạm vi này."))
            continue
        sources.append(chunk)
        filename = re.sub(r"[`\[\]\r\n]", " ", chunk.filename)
        location = ("page unverified" if en else "chưa xác minh trang")
        if chunk.page_start:
            location = ("page " if en else "trang ") + str(chunk.page_start)
            if chunk.page_end and chunk.page_end != chunk.page_start:
                location += f"–{chunk.page_end}"
        sections.append(f"**{label}** · `{filename}` · {location}\n\n> “{excerpt}” [{len(sources)}]")
    if sources and _LINES.search(question):
        sections.append("Line numbers could not be verified." if en else "Số dòng chưa được xác minh.")
    resolution = Resolution(Outcome.ANSWERED)
    if len(sources) != len(requested):
        resolution = Resolution(Outcome.PARTIAL if sources else Outcome.INSUFFICIENT, ("missing_evidence",))
    return "\n\n".join(sections), sources, resolution
