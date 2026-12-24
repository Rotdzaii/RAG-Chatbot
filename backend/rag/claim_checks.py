"""Validate generated claims against their own citations before publication."""
from dataclasses import dataclass
import re
import unicodedata

from rag.citations import citation_clauses, monetary_claims_supported
from rag.curriculum_sections import outcome_claims_supported
from rag.course_requests import COURSE_ID, course_key
from rag.course_tables import read_course_rows
from rag.retrieval import HYPHENATED_COURSE_ID

_PROGRAM_ID = re.compile(r"(?<!\w)\d{7}(?!\w)")
_LABELS = {
    "credits": re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*-?\s*(?:tín chỉ|tc|credits?)\b", re.I),
    "terms": re.compile(r"\b(?:học k[ỳì]|hk|semester)\s*(?:thứ\s*)?[:#]?\s*(\d{1,2})\b", re.I),
    "years": re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*-?\s*(?:năm|years?)\b", re.I),
}
_QUOTE = re.compile(r'“([^”\n]{18,})”|"([^"\n]{18,})"|«([^»\n]{18,})»')
_NAMED = re.compile(r"\b(?:môn(?: học)?|học phần|course)\s+([\w -]{2,80}?)\s+(?:có|là|học|được|has|is|carries)\b", re.I)


@dataclass
class _Excerpt:
    content: str
    page_start: int = 1


def _plain(text):
    return unicodedata.normalize("NFC", text).casefold().replace("**", "").replace("\x60", "")


def _facts(text):
    facts = {(kind, m[1].replace(",", ".")) for kind, pattern in _LABELS.items() for m in pattern.finditer(text)}
    # A range does not imply that unrelated numbers in the row are semesters.
    for match in re.finditer(r"\b(?:học k[ỳì]|semesters?)\s+(\d{1,2}(?:(?:\s*[,–-]\s*|\s+(?:và|đến|to|and)\s+)\d{1,2})+)\b", text, re.I):
        facts.update(("terms", n) for n in re.findall(r"\d+", match[1]))
    # Only inherit the unit from an explicit total above the percentage rows.
    if re.search(r"khối lượng kiến thức toàn khóa\s*:\s*\d+\s*tín chỉ", text, re.I):
        for value in re.findall(r"kiến thức [^:\n]{2,70}:\s*\((\d+),\s*chiếm tỷ lệ", text, re.I):
            facts.add(("credits", value))
    return facts


def _contains(text, term):
    return re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text) is not None


def _course_ids(text):
    return set(COURSE_ID.findall(text)) | set(HYPHENATED_COURSE_ID.findall(text))


# Only restore a wrap inside an explicit affirmative course statement. A bare
# semester heading, a second course or a table row must not supply the number.
_COURSE_PREDICATE = re.compile(
    r"(?:thuộc (?:chương trình|ngành) (?P<program>[^\W\d_]+(?: [^\W\d_]+){0,11}) và )?"
    r"(?:(?:được (?:bố trí|xếp|dạy|giảng dạy)|học)(?: ở| vào| trong)? học k[ỳì] (?:thứ )?\d{1,2}"
    r"|is (?:offered |scheduled |taught )?in semester \d{1,2}"
    r"|(?:có|has|carries) \d{1,2} (?:tín chỉ|tc|credits?))[.!?]?"
)


def _wrapped_course_facts(source, subject, labels):
    """Check a bounded prose sentence within one excerpt, leaving table parsing untouched."""
    prefix = re.compile(rf"(?:học phần |môn (?:học )?|course )?{re.escape(subject)} ")
    lines = source.replace("\r\n", "\n").split("\n")
    for i, line in enumerate(lines):
        candidate = line.strip(" ")
        for continuation in lines[i + 1:i + 3]:
            tail = continuation.strip(" ")
            if not candidate or not tail or len(candidate) + len(tail) > 300:
                break
            candidate += " " + tail
            start = prefix.match(candidate)
            if not start:
                continue
            match = _COURSE_PREDICATE.fullmatch(candidate, start.end())
            if not match or re.search(r"\b(?:môn|học phần|course|không|chưa)\b", match["program"] or ""):
                continue
            if all(_contains(course_key(candidate), label) for label in labels):
                yield from _facts(match[0])


def _supported_numbers(clause, excerpts, chunks=None):
    """A term is not a credit count, and a different course's value is not evidence."""
    if not outcome_claims_supported(clause, excerpts, chunks):
        return False
    identifiers = _course_ids(clause)
    if not identifiers.issubset(set().union(*(_course_ids(source) for source in excerpts))):
        return False
    for code in set(_PROGRAM_ID.findall(clause)):
        if not any(_contains(source, code) for source in excerpts):
            return False
    requested = _facts(clause)
    if not requested:
        return True
    labels = [course_key(m[1]) for m in _NAMED.finditer(clause)]
    rows = [row for source in excerpts for row in read_course_rows([_Excerpt(source)])]
    named = [row for row in rows if _contains(course_key(clause), course_key(row.title))]
    if identifiers:
        named = [row for row in (named or rows) if row.code in identifiers]
    evidence = set()
    for row in named or ([] if identifiers or labels else rows):
        for field in ("credits", "terms"):
            evidence.update((field, str(value)) for value in getattr(row, field))
    for source in excerpts:
        for sentence in re.split(r"(?<=[.!?;])\s+|[\r\n\f]", source):
            facts = _facts(sentence)
            if not facts:
                continue
            evidence.update(fact for fact in facts if fact[0] == "years")
            if identifiers and identifiers.isdisjoint(_course_ids(sentence)):
                continue
            if labels and not any(_contains(course_key(sentence), label) for label in labels):
                continue
            if not named:
                evidence.update(facts)
        if not (named or labels or identifiers):
            evidence.update(_facts(source))
    subjects = identifiers or set(labels)
    if not named and len(subjects) == 1 and not requested <= evidence:
        subject, = subjects
        for source in excerpts:
            evidence.update(_wrapped_course_facts(source, subject, labels))
    return requested <= evidence


def claims_supported(answer: str, sources: dict[int, str], *, chunks=None) -> bool:
    """Run deterministic checks even for providers without a semantic reviewer."""
    if not monetary_claims_supported(answer, sources):
        return False
    for clause, refs in citation_clauses(_plain(answer)):
        excerpts = [_plain(sources[ref]) for ref in refs if ref in sources]
        pointers = None
        if chunks is not None:
            if any(i not in chunks or chunks[i].content != sources.get(i) for i in refs):
                return False
            pointers = [chunks[i] for i in dict.fromkeys(refs)]
        if len(excerpts) != len(refs) or not _supported_numbers(clause, excerpts, pointers):
            return False
        for match in _QUOTE.finditer(clause):
            quote = " ".join(match[match.lastindex].strip(" …").split())
            if not any(quote in " ".join(text.split()) for text in excerpts):
                return False
    return True
