from collections.abc import Iterable
from dataclasses import dataclass
from itertools import combinations, zip_longest
from uuid import UUID
import re

from langchain_core.documents import Document
from langchain_core.runnables.config import RunnableConfig
from sqlalchemy.orm import Session

from rag.citations import citation_clauses, cited_source_indices
from rag.claim_checks import claims_supported
from rag.langchain_pipeline import (
    CITATION_RETRY_PROMPT, format_documents, grounded_answer_chain, grounded_comparison_chain, no_context_message,
    review_claims,
)
from rag.langchain_retriever import SQLAlchemyVectorRetriever, as_sources, evidence_pointers
from rag.major_catalog import MajorCatalog, major_display_name, major_key
from rag.program_fields import PROGRAM_CODE_FIELD, declaration_text, extract_fields
from rag.program_evidence import read_program_records
from rag.qa_diagnostics import QuestionDiagnostics, observe_search
from rag.query_contract import MajorQuery
from rag.retrieval import RetrievedChunk, curriculum_course
from rag.question_outcomes import Outcome, Resolution, combine_resolutions
from rag.curriculum_sections import outcome_definition_patterns
from rag.source_metadata import RetrievalFilters
from rag.verified_generation import generate_verified


_MISSING = "Chưa đủ thông tin trong các tài liệu đang sử dụng."
_BUDGET = "Chưa đủ ngân sách đoạn trích để trả lời tiêu chí này."
MAX_CHUNK_CHARACTERS = 1000  # Also bounds evidence from legacy or externally indexed chunks.
MIN_CANDIDATES_PER_SEARCH = 10
_OBJECTIVE_REQUEST = r"\bmục tiêu đào tạo\b"
_OBJECTIVE_HEADING = r"(?:^|[\r\n])[ \t]*(?:[0-9.]+[ \t]+)?mục tiêu(?:[ \t]+(?:chung|cụ thể))?(?=$|[^\w-])"
_COURSE_CONTENT_REQUEST = r"\bnội dung (?:các )?học phần\b"
_CURRICULUM_FACETS = (
    (_OBJECTIVE_REQUEST, _OBJECTIVE_HEADING),
    (r"\bchuẩn đầu ra\b", r"(?:^|[\r\n])[ \t]*(?:[0-9.]+[ \t]+)?chuẩn đầu ra(?=$|[^\w-])"),
    (_COURSE_CONTENT_REQUEST,
     r"(?:^|[\r\n])[ \t]*[0-9]{1,3}[ \t]+[0-9]{2}[a-z]{2,8}[0-9]{3,8}[ \t]+[^\r\n]+[0-9]+[ \t]*tc(?=$|[^\w-])"),
)

_PROGRAM_FACTS = (
    (r"\b(?:mã (?:số )?ngành|(?:major|program(?:me)?) codes?)\b", PROGRAM_CODE_FIELD),
    (r"\b(?:thời (?:gian|lượng) đào tạo|(?:training|program(?:me)?) duration)\b",
     r"(?:^|[\r\n])[ \t]*(?:thời[ \t]+(?:gian|lượng)[ \t]+đào[ \t\r\n]+tạo|thời[ \t]+gian[ \t]*[\r\n]+"
     r"(?=[0-9]+[ \t]+năm[ \t]+\([0-9]+[ \t]+học[ \t]+kỳ)"
     r"|(?:training|program)[ \t]+duration)[ \t]*[:：]?[ \t\r\n]*"
     r"([0-9]+(?:[,.][0-9]+)?)[ \t]+(?:năm|years?)(?=$|[^\w-])"),
)
_COMBINED_PROGRAM_FACTS = re.compile(
    r"(?:what (?:is|are) the (?:major|program(?:me)?) code and (?:training|program(?:me)?) duration"
    r" (?:for|of) [\w &()–-]+ (?:at|of) (?:van lang university|vlu)"
    r"|mã (?:số )?ngành và thời (?:gian|lượng) đào tạo ngành [\w &()–-]+"
    r"(?: (?:của|tại) (?:đại học văn lang|vlu))?(?: là gì)?)"
    r"[?.!]*(?: (?:please answer in (?:english|vietnamese)|hãy trả lời bằng tiếng (?:anh|việt))[.!]?)?",
    re.I,
)
_LINE_REQUEST = re.compile(r"\b(?:số dòng|line numbers?|line citations?)\b", re.I)
_COURSE_FACT_LOOKUP = re.compile(
    r"(?:theo chương trình đào tạo (?:k\d{2,3} )?ngành [\w ()–-]+, )?"
    r"học phần [\w ()/–-]+ có (?:bao nhiêu|mấy) tín chỉ(?:, | và )"
    r"(?:được (?:giảng dạy|dạy|xếp)(?: vào)? )?học k[ỳì] nào"
    r"(?P<content> và (?:sinh viên được )?học (?:những )?nội dung gì)?[?.!]*",
    re.I,
)
_COURSE_DESCRIPTION_TITLE = re.compile(r"(.+?)[ \t]+([1-9][0-9]?)[ \t]*tc[ \t]*$", re.I)
_COURSE_RECORD = re.compile(
    r"^[ \t]*[0-9]{1,3}[ \t]+(?:([0-9]{1,2})[ \t]+)?"
    r"([0-9]{2}[a-z]{2,8}[0-9]{3,8})[ \t]+([^\r\n]+)",
    re.I | re.M,
)
_SOURCE_QUOTE = re.compile(r'\b(?:nội dung gốc|trích đoạn gốc|trích nguyên văn|verbatim)\b', re.I)
_QUOTED_TEXT = re.compile(r'“([^”]+)”|"([^"]+)"')
_CAREER_TOPIC = re.compile(
    r"\b(?:chuyên viên|kỹ sư|nhà thiết kế)\s+([\w /–-]{4,80}?)(?=\s+(?:sau khi|khi tốt nghiệp|tại)\b)",
    re.I,
)


def _exact_program_facts(
    question: str, sources: dict[int, str], language: str | None,
) -> str | None:
    if language not in (None, "en", "vi") or not _COMBINED_PROGRAM_FACTS.fullmatch(" ".join(question.split())):
        return None
    facts: list[dict[str, int]] = []
    for _, pattern in _PROGRAM_FACTS:
        values = {}
        for index, source in sources.items():
            matches = (extract_fields(source).codes if pattern == PROGRAM_CODE_FIELD
                       else re.findall(pattern, source, re.I))
            for value in matches:
                values.setdefault(value.replace(",", "."), index)
        facts.append(values)
    if any(len(values) != 1 for values in facts):
        return None
    (code, code_index), (duration, duration_index) = (next(iter(values.items())) for values in facts)
    if code_index != duration_index:
        return None
    if language == "en":
        units = "year" if duration == "1" else "years"
        return f"The major code is {code} [{code_index}]. The program lasts {duration} {units} [{duration_index}]."
    return f"Mã ngành là {code} [{code_index}]. Thời gian đào tạo là {duration.replace('.', ',')} năm [{duration_index}]."


def _exact_course_facts(
    question: str, sources: dict[int, str], document_ids: dict[int, str], language: str | None,
) -> str | None:
    lookup = _COURSE_FACT_LOOKUP.fullmatch(" ".join(question.split()))
    if language not in (None, "vi") or lookup is None:
        return None
    # Match the program's tabular row against the same code and title from the
    # descriptive heading. The following table column is the credit count.
    needs_description = lookup["content"] is not None
    descriptions = {}
    for index, source in sources.items():
        heading = _COURSE_RECORD.match(source)
        if heading and heading[1] is None and (label := _COURSE_DESCRIPTION_TITLE.fullmatch(heading[3])):
            paragraphs = " ".join(source[heading.end():].split())
            descriptions.setdefault((heading[2].casefold(), label[1], label[2]), (index, paragraphs))
    if len(descriptions) != 1:
        return None
    (code, title, credits), (description_index, description) = next(iter(descriptions.items()))
    schedules = {}
    for index, source in sources.items():
        row = _COURSE_RECORD.match(source)
        if (
            row and row[1] and row[2].casefold() == code and document_ids[index] == document_ids[description_index]
            and re.match(rf"{re.escape(title)}[ \t]+{credits}(?=[ \t]+[0-9])", row[3], re.I)
        ):
            schedules.setdefault(row[1], index)
    if len(schedules) != 1 or (needs_description and len(description) < 35):
        return None
    semester, schedule_index = next(iter(schedules.items()))
    details = f"{title} có {credits} tín chỉ và được giảng dạy vào học kỳ {semester} [{schedule_index}]."
    if needs_description:
        details += f"\n\nNội dung học phần theo tài liệu [{description_index}]:\n\n> {description}"
    return details


def _course_passages(hits: list[Document], course: str) -> list[Document]:
    title = " ".join(course.casefold().split())
    records = [list(_COURSE_RECORD.finditer(hit.page_content)) for hit in hits]
    codes = {title} if re.fullmatch(r"[0-9]{2}[a-z]{2,8}[0-9]{3,8}", title) else {
        record[2].casefold()
        for rows in records for record in rows
        if re.match(
            rf"{re.escape(title)} [1-9](?:[ ]+[0-9]{{2,3}}\b|[ ]*tc\b)",
            " ".join(record[3].casefold().split()),
        )
    }
    if len(codes) != 1:
        return hits
    code = next(iter(codes))
    passages = []
    for hit, rows in zip(hits, records):
        for index, row in enumerate(rows):
            if row[2].casefold() != code:
                continue
            end = rows[index + 1].start() if index + 1 < len(rows) else len(hit.page_content)
            passages.append(hit.model_copy(update={"page_content": hit.page_content[row.start():end].strip()}))
            break
    return passages or hits


def _with_training_objective_excerpt(
    answer: str, sources: dict[int, str], question: str, language: str | None,
) -> str:
    if not re.search(_OBJECTIVE_REQUEST, question, re.I):
        return answer
    cited = cited_source_indices(answer, max(sources, default=0))
    if not cited:
        return answer
    objective_sources = {
        index: list(re.finditer(_OBJECTIVE_HEADING, source, re.I))
        for index, source in sources.items()
    }
    if any(objective_sources.get(index) for index in cited) and (
        not _SOURCE_QUOTE.search(question) or re.search(_OBJECTIVE_REQUEST, answer, re.I)
    ):
        return answer
    # Keep the heading with its own passage when the user requests original
    # evidence or generation omitted the reference. Prefer already cited sources.
    for index in sorted(objective_sources, key=lambda n: n not in cited):
        headings = objective_sources[index]
        for heading in reversed(headings):
            remainder = sources[index][heading.end():].lstrip(" \t:\r\n")
            paragraph = re.split(r"\r?\n[ \t]*(?:\r?\n|(?:\d+\.)+[ \t])", remainder, maxsplit=1)[0]
            snippet = " ".join(paragraph.split())
            if len(snippet) < 35 or "[" in snippet or "”" in snippet:
                continue
            if len(snippet) > 200:
                snippet = snippet[:200].rsplit(" ", 1)[0] + "…"
            label = {
                "en": "Training objectives in the source", "ja": "資料に記載されている教育目標",
            }.get(language, "Mục tiêu đào tạo trong tài liệu")
            return f"{answer}\n\n{label}:\n\n> “{snippet}” [{index}]"
    return answer


def _joint_excerpt(source: str, answer: str, index: int, question: str = "") -> str:
    """Rank contiguous source sentences or table rows against the claims citing this block."""
    def phrases(text):
        words = re.findall(r"[^\W_]+", text.casefold())
        return {tuple(words[i:i+n]) for n in (1, 2, 3) for i in range(len(words) - n + 1)}

    targets = [phrases(clause) for clause, refs in citation_clauses(answer) if index in refs]
    topic = {p for p in phrases(question) if len(p) == 3}
    lines = [" ".join(line.split()) for line in source.splitlines()]
    candidates = []
    for i, line in enumerate(lines):
        # A vertical course list alternates a name and its credit value.
        # Keep adjacent complete pairs together, never append a synthetic separator.
        if i >= 2 and (lines[i - 1].isdigit() or re.fullmatch(r"TC|tín chỉ|credits?", lines[i - 1], re.I)):
            end = i
            while (end + 1 < len(lines) and end < i + 6 and lines[end] and lines[end][0].isalpha()
                   and "|" not in lines[end] and re.fullmatch(r"[1-9]\d?", lines[end + 1])):
                end += 2
            if end > i:
                row = " ".join(lines[i:end])
                if 18 <= len(row) <= 320 and not re.search(r'[\[\]“”]', row):
                    candidates.append(row)
        # Keep a table row intact. Join wrapped prose only inside the same paragraph.
        start = i
        if "|" not in line and line.endswith((".", "!", "?")):
            while start > 0:
                prev = lines[start - 1]
                outcome = re.search(r"\b[EP]LO\s*\d+\b", prev, re.I)
                if (not prev or ("|" in prev and not outcome) or prev.endswith((".", "!", "?"))
                        or re.match(r"^\d+(?:\.\d+)*\.\s+\D", prev)
                        or len(" ".join(lines[start - 1:i + 1])) > 320):
                    break
                start -= 1
                if outcome or len(prev.split()) <= 3:
                    break
        passage = " ".join(lines[start:i + 1])
        if len(passage) >= 18 and not re.search(r'[\[\]“”]', passage):
            candidates.append(passage)

    def rank(line):
        tokens = phrases(line)
        overlap = max((sum(len(t)**2 for t in target & tokens) for target in targets), default=0)
        # Prefer a relevant full row or sentence over a title split across cells.
        row = bool(re.search(r"\s[1-9]\d?$|\b[a-z]{2,10}\d{3,10}\b", line, re.I))
        complete = row or line.endswith((".", "!", "?"))
        shared = len(tokens & topic)
        return (overlap > 0, complete, overlap + 10 * shared, -len(line))

    best = max(candidates, key=rank, default="")
    return best if len(best) <= 320 else best[:320].rsplit(" ", 1)[0]


def _with_original_excerpts(
    answer: str, sources: dict[int, str], question: str, *, labels: dict[int, str] | None = None,
) -> str:
    if not _SOURCE_QUOTE.search(question):
        return answer
    cited = cited_source_indices(answer, max(sources, default=0))
    used = {index: " ".join(sources[index].split()) for index in cited if index in sources}
    quotes = [" ".join("".join(match).split()).rstrip(".…").casefold()
              for match in _QUOTED_TEXT.findall(answer)]
    excerpts = []
    for index, source in used.items():
        if any(len(quote) >= 18 and quote in source.casefold() for quote in quotes):
            continue
        if labels:
            if snippet := _joint_excerpt(sources[index], answer, index, question):
                excerpts.append(f"{labels[index]}\n\n> “{snippet}” [{index}]")
            continue
        claim = set(re.findall(r"[^\W\d_]+", " ".join(
            line for line in answer.splitlines() if f"[{index}]" in line
        ).casefold()))
        lines = [" ".join(line.split()) for line in sources[index].splitlines()]
        candidates = [line for line in lines if len(line) >= 24 and len(line.split()) >= 5 and "[" not in line]
        if not candidates:
            continue
        # Prefer a complete matching passage over a fragment cut at a PDF line break.
        def rank(line):
            words = set(re.findall(r"[^\W\d_]+", line.casefold()))
            overlap = len(claim & words)
            return (overlap, int(not line.endswith((" trong", " và", " các", " của"))), len(line))

        best = max(candidates, key=rank)
        snippet = best if len(best) <= 150 else best[:150].rsplit(" ", 1)[0]
        excerpts.append(f"> “{snippet}” [{index}]")
    return answer + ("\n\n" + "\n\n".join(excerpts) if excerpts else "")


def _facet_guidance(question: str, sources: dict[int, str]) -> str:
    """Associate each requested facet with the blocks containing its heading."""
    requested = []
    for trigger, pattern in _CURRICULUM_FACETS:
        if match := re.search(trigger, question, re.I):
            refs = " ".join(f"[{n}]" for n, text in sources.items() if re.search(pattern, text, re.I))
            if refs:
                requested.append((match.start(), f"{match[0]} — {refs}"))
    courses = []
    if re.search(_COURSE_CONTENT_REQUEST, question, re.I):
        for n, text in sources.items():
            for row in _COURSE_RECORD.finditer(text):
                if not row[1] and (title := _COURSE_DESCRIPTION_TITLE.fullmatch(row[3])):
                    courses.append(f"{title[1]} [{n}]")
    course_context = ""
    if courses:
        course_context = (
            "\nCourse headings in the retrieved passages (data only): " + ", ".join(courses)
            + ". When relevant, cover the underlying knowledge, practical methods and direct "
            "application to the goal. Choose specific courses for each supported area before "
            "general ones. Give the exact title, one relevant topic and citation per course."
        )
    return (
        "\nCover only the requested aspects. Limit each point to one short sentence. "
        "Use the requested section names as headings, in the answer language. Prioritize information "
        "directly relevant to the stated goal over general background. The following references are "
        "hints. Verify each claim against the actual text:\n"
        + "\n".join(item for _, item in sorted(requested))
        + course_context
        + "\nEnd each point with its own evidence. If multiple blocks support a point, cite all of them. "
        "Omit unrequested credits and codes. Never infer totals from the last visible item. "
        "Use the outcome field to signal incomplete coverage. Omit uncited conclusions and commentary. "
        "The app supplies original excerpts, locations and any line-number limitations."
    )


def _career_course_heading(question: str) -> str | None:
    target = _CAREER_TOPIC.search(question)
    if target is None:
        return None
    title = r"[ \t]+".join(re.escape(word) for word in target[1].casefold().split())
    return rf"(?:^|[\r\n])[ \t]*[0-9]{{1,3}}[ \t]+[a-z0-9]+[ \t]+{title}(?=$|[^\w-])"


_CODE_CRITERION = re.compile(r"^mã(?: số)? ngành\b")
_MAJOR_CODE = re.compile(r"\bmã(?: số)? ngành\s*[:：]?\s*[0-9]{7}\b")
_INTAKE_YEAR = re.compile(r"\b(?:nhập học|tuyển sinh)(?:\s+năm)?\s*[:：]?\s*(20[0-9]{2})\b")
_COHORT = re.compile(r"\bk[0-9]{2,3}\b", re.I)
_FIELD_START = r"(?:^|[\r\n]|[.;][ \t]+)[ \t]*"
_FIELD_END = r"(?=[ \t]*(?:[;\r\n]|[.](?![0-9])|$))"
_COHORT_LABEL = r"(?:khóa|khoá|cohort)[ \t]*[:：][ \t]*"
_CREDIT_LABEL = r"(?:tổng(?: số)? tín chỉ|total (?:number of )?credits)"
_UNDISCLOSED_CREDITS = (
    rf"{_FIELD_START}(?:tài liệu(?: này)? (?:không|chưa) (?:công bố|nêu|ghi) {_CREDIT_LABEL}"
    rf"|(?:the |this )?document does not (?:publish|state|list) (?:the )?{_CREDIT_LABEL}){_FIELD_END}"
)
_FIELD_PATTERNS = (
    (re.compile(rf"\b{_CREDIT_LABEL}\b", re.I),
     rf"{_FIELD_START}{_CREDIT_LABEL}[ \t]*[:：][ \t]*"
     rf"([0-9]+)(?:[ \t]*(?:tín chỉ|credits?))?{_FIELD_END}",
     _UNDISCLOSED_CREDITS, ("tín chỉ", "credits", "単位")),
    (re.compile(r"\b(?:thời gian đào tạo|thời lượng đào tạo|program duration)\b", re.I),
     rf"{_FIELD_START}(?:thời gian đào tạo|thời lượng đào tạo|program duration)[ \t]*[:：][ \t]*"
     rf"([0-9]+(?:[,.][0-9]+)?)[ \t]*(?:năm|years?){_FIELD_END}", None, ("năm", "years", "年")),
)
_DECLARED_COHORT = re.compile(
    rf"{_FIELD_START}{_COHORT_LABEL}(k[0-9]{{2,3}})\b", re.I,
)


@dataclass(frozen=True)
class _DeclaredField:
    search_pattern: str
    value_pattern: re.Pattern
    undisclosed_pattern: re.Pattern | None
    units: tuple[str, str, str]
    cohort: str | None


def _declared_field(criterion: str | None, question: str) -> _DeclaredField | None:
    if criterion is None:
        return None
    scope = f"{question} {criterion}"
    cohorts = {match.casefold() for match in _COHORT.findall(scope)}
    if len(cohorts) > 1 or re.search(r"\b20[0-9]{2}\b", scope):
        return None
    cohort = next(iter(cohorts), None)
    for label, field, undisclosed, units in _FIELD_PATTERNS:
        if label.search(criterion):
            pattern = rf"(?:{field}|{undisclosed})" if undisclosed else field
            if cohort:
                header = rf"{_FIELD_START}{_COHORT_LABEL}{cohort}\b"
                between = r"(?:[^\r\n]|[\r\n])*"
                pattern = rf"(?:{header}{between}{pattern}|{pattern}{between}{header})"
            return _DeclaredField(
                pattern, re.compile(field, re.I), re.compile(undisclosed, re.I) if undisclosed else None, units, cohort,
            )
    return None


def _declared_cell(
    field: _DeclaredField | None, allowed: set[int], sources: dict[int, str], language: str | None,
) -> tuple[str, Resolution] | None:
    if field is None:
        return None
    values = {}
    undisclosed_index = None
    for index in sorted(allowed):
        source = sources[index]
        found_cohorts = {value.casefold() for value in _DECLARED_COHORT.findall(source)}
        if len(found_cohorts) > 1 or (field.cohort and found_cohorts != {field.cohort}):
            continue
        for match in field.value_pattern.finditer(source):
            values.setdefault(match[1].replace(",", "."), index)
        if undisclosed_index is None and field.undisclosed_pattern and field.undisclosed_pattern.search(source):
            undisclosed_index = index
    if not values and undisclosed_index is not None:
        text = {
            "en": "The cited document does not publish the total credits",
            "ja": "引用資料には総単位数の記載がありません",
        }.get(language, "Tài liệu trích dẫn không công bố tổng số tín chỉ")
        return f"{text} [{undisclosed_index}].", Resolution(Outcome.INSUFFICIENT, ("missing_evidence",))
    if len(values) != 1:
        return None
    value, index = next(iter(values.items()))
    unit = field.units[{"en": 1, "ja": 2}.get(language, 0)]
    if language in (None, "vi"):
        value = value.replace(".", ",")
    return f"{value} {unit} [{index}]", Resolution(Outcome.ANSWERED)


def _search_query(name: str, question: str, criterion: str | None) -> str:
    scope = major_key(question)
    subject = rf"(?<!\w){re.escape(major_key(name))}(?!\w)"
    # The resolver can insert "của ngành X" in the middle of a criterion.
    criterion_scope = " ".join(re.sub(rf"\bcủa (?:ngành )?{subject}", "", scope).split())
    missing = []
    if criterion and not re.search(rf"(?<!\w){re.escape(major_key(criterion))}(?!\w)", criterion_scope):
        missing.append(criterion)
    if not re.search(subject, scope):
        missing.append(name)
    return " — ".join([*missing, question])


def _verified_code_hits(session, filters, hits: list[Document]) -> list[Document]:
    """Check code-bearing search hits against the same version and section as direct lookup."""
    candidates = {UUID(str(hit.metadata["chunk_id"])) for hit in hits
                  if hit.metadata.get("source_file_version_id") and re.search(r"\b[0-9]{7}\b", hit.page_content)}
    valid = set()
    if candidates:
        for record in read_program_records(session, filters, headers=candidates):
            if record.name and not (record.ambiguous or record.mixed_versions) and len(record.codes) == 1:
                source = next(iter(record.codes.values()))
                valid.add(source.chunk_id)
    rejected = {str(chunk_id) for chunk_id in candidates - valid}
    result = []
    for hit in hits:
        if str(hit.metadata.get("chunk_id")) in rejected:
            continue
        # Keep the source ID and page but never include illustrative lines
        # in the model's input for an official field.
        clean, _ = declaration_text(hit.page_content)
        if clean.strip():
            result.append(hit if clean == hit.page_content else hit.model_copy(update={"page_content": clean}))
    return result


def _eligible_passages(hits: list[Document], criterion: str | None, question: str) -> list[Document]:
    # Program codes have a verifiable field and format. Keep semantic retrieval for
    # open-ended criteria that cannot be validated from a field.
    if criterion is None or not _CODE_CRITERION.match(major_key(criterion)):
        return hits
    scope = major_key(f"{criterion} {question}")
    intake_years = set(_INTAKE_YEAR.findall(scope))
    # Enforce an intake year only when the question points to a single year.
    # The answer prompt retains all date conditions for more complex requests.
    require_year = len(intake_years) == 1 and intake_years == set(re.findall(r"\b20[0-9]{2}\b", scope))
    eligible = []
    for hit in hits:
        content = major_key(hit.page_content[:MAX_CHUNK_CHARACTERS])
        for code in _MAJOR_CODE.finditer(content):
            # A matching year elsewhere in the chunk could belong to another field.
            nearby = content[max(0, code.start() - 120):code.end() + 120]
            if not require_year or set(_INTAKE_YEAR.findall(nearby)) == intake_years:
                eligible.append(hit)
                break
    return eligible


def _checked_cell(
    answer: str, resolution: Resolution, allowed: set[int], sources: dict[int, str], last: int, missing: str, *, chunks=None,
) -> tuple[str, Resolution]:
    if resolution.outcome == Outcome.INSUFFICIENT:
        return missing, resolution
    cited = cited_source_indices(answer, last)
    if not allowed.issuperset(cited):
        raise ValueError("Generated answer references a citation outside its major or criterion")
    if not cited:
        return missing, Resolution(Outcome.ERROR, ("unverified_answer",))
    if not claims_supported(answer, {index: sources[index] for index in cited}, chunks=chunks):
        return missing, Resolution(Outcome.INSUFFICIENT, ("unverified_answer",))
    return answer.strip(), resolution


def _table_row(cells: Iterable[str]) -> str:
    return "| " + " | ".join(" ".join(cell.split()).replace("|", r"\|") for cell in cells) + " |"


@dataclass
class _Evidence:
    documents: list[Document]
    # For each criterion, the global citation numbers surviving its own search.
    allowed: list[set[int]]
    missing: list[tuple[str, Resolution]]


def _select_evidence(
    ranked: list[list[Document]], quota: int, first: int, missing_message: str, budget_message: str,
) -> _Evidence:
    candidates = [{doc.metadata["chunk_id"]: doc for doc in hits} for hits in ranked]
    passages: dict[str, Document] = {}
    for hits in candidates:
        for key, doc in hits.items():
            if key not in passages or doc.metadata["cosine_distance"] < passages[key].metadata["cosine_distance"]:
                passages[key] = doc
    leaders = dict.fromkeys(next(iter(hits)) for hits in candidates if hits)
    selected = {key: passages[key] for key in leaders}
    if len(leaders) > quota:
        # At most four criteria. This branch has quota <= 3 and at most
        # four times MIN_CANDIDATES_PER_SEARCH candidates.
        # Cover as many criteria as possible, then prefer the best per-query ranks.
        ranks = [{key: rank for rank, key in enumerate(hits)} for hits in candidates]

        def quality(keys: tuple[str, ...]) -> tuple[int, int]:
            best = [min((rank[key] for key in keys if key in rank), default=None) for rank in ranks]
            return best.count(None), sum(value for value in best if value is not None)

        keys = min(combinations(passages, quota), key=quality)
        selected = {key: passages[key] for key in keys}
    for row in zip_longest(*candidates):
        if len(selected) >= quota:
            break
        for key in row:
            if key is not None and len(selected) < quota:
                selected.setdefault(key, passages[key])
    numbers = {key: number for number, key in enumerate(selected, first)}
    allowed = [{numbers[key] for key in hits if key in numbers} for hits in candidates]
    missing = [
        (budget_message, Resolution(Outcome.INSUFFICIENT, ("context_budget",))) if hits and not refs
        else (missing_message, Resolution(Outcome.INSUFFICIENT, ("missing_evidence",)))
        for hits, refs in zip(candidates, allowed)
    ]
    return _Evidence(list(selected.values()), allowed, missing)


def answer_cohort_codes(
    session: Session, catalog: MajorCatalog, pairs: list[tuple[str, str]], language: str | None,
    filters: RetrievalFilters | None, top_k: int,
) -> tuple[str, list[RetrievedChunk], Resolution]:
    wanted = {major_key(name) for name, _ in pairs}
    headers = {header for name in wanted if name in catalog.majors for header in catalog.majors[name].header_ids}
    records = read_program_records(session, filters, headers=headers)
    sections, sources, outcomes = [], [], []
    for name, qualifier in pairs:
        matches = {}
        for record in records:
            if not record.name or major_key(record.name) != major_key(name):
                continue
            if evidence := record.evidence(qualifier):
                matches.setdefault(next(iter(record.codes)), evidence)
        if len(matches) == 1:
            code, evidence = next(iter(matches.items()))
            if len(sources) + len(evidence) > top_k:
                text = {"en": "More excerpts are required.", "ja": "引用数の上限です。"}.get(language, _BUDGET)
                outcomes.append(Resolution(Outcome.INSUFFICIENT, ("context_budget",)))
            else:
                label = {"en": "The major code is", "ja": "専攻コードは"}.get(language, "Mã ngành là")
                citations = "".join(f"[{len(sources) + i}]" for i in range(1, len(evidence) + 1))
                text = f"{label} {code} {citations}."
                sources.extend(evidence)
                outcomes.append(Resolution(Outcome.ANSWERED))
        else:
            text = no_context_message(language) if language in ("en", "ja") else _MISSING
            outcomes.append(Resolution(Outcome.INSUFFICIENT, ("missing_evidence",)))
        scope = qualifier.upper() if qualifier.startswith("k") else {
            "en": f"{qualifier} intake", "ja": f"{qualifier}年度入学",
        }.get(language, f"tuyển sinh năm {qualifier}")
        sections.append(f"**{major_display_name(name, language)} {scope}**\n\n{text}")
    return "\n\n".join(sections), sources, combine_resolutions(outcomes)


def answer_by_major(
    session: Session, catalog: MajorCatalog, parts: tuple[MajorQuery, ...],
    *, criteria: tuple[str, ...], top_k: int, filters: RetrievalFilters | None,
    config: RunnableConfig | None,
    diagnostics: QuestionDiagnostics | None = None,
    answer_language: str | None = None,
    diverse_answers: bool = False, original_question: str = "",
) -> tuple[str, list[Document], Resolution]:
    # Reserve each subject's share before searching. Finish all reads before
    # generation so progress stages stay ordered and the same Session is used serially.
    groups = []
    documents: list[Document] = []
    missing = no_context_message(answer_language) if answer_language in ("en", "ja") else _MISSING
    budget_message = {
        "en": "The available excerpts do not cover this criterion.",
        "ja": "選択された抜粋には、この項目を確認できる情報がありません。",
    }.get(answer_language, _BUDGET)
    quota, extra = divmod(top_k, len(parts))
    for index, part in enumerate(parts):
        entry = catalog.majors.get(major_key(part.major))
        budget = quota + int(index < extra)
        candidate_limit = max(MIN_CANDIDATES_PER_SEARCH, budget)
        name = entry.name if entry else part.major
        ranked = []
        observations = []
        search_question = part.search_question or part.question
        # A multi-program request can mention a different course in each clause.
        scoped_course = curriculum_course(part.question) or curriculum_course(search_question)
        original_course = curriculum_course(original_question)
        course = None if criteria else ((scoped_course or original_course) if len(parts) > 1
                                        else (original_course or scoped_course))
        if course and re.search(r"(?:[,;&]|\s(?:và|and)\s)", course, re.I):
            # The table reader resolves whole titles first. A combined list is not
            # a mandatory literal substring for the semantic fallback.
            course = None
        question_scope = f"{original_question} {part.question}"
        facets = (() if criteria or course else tuple(
            pattern for trigger, pattern in _CURRICULUM_FACETS if re.search(trigger, question_scope, re.I)
        ))
        fact_patterns = tuple(
            pattern for trigger, pattern in _PROGRAM_FACTS
            if not criteria and not course and re.search(trigger, question_scope, re.I)
        )
        definitions = () if course else outcome_definition_patterns(original_question)[:top_k]
        related_heading = _career_course_heading(original_question) if facets else None
        if related_heading:
            facets = (related_heading, *facets)
        fields = [_declared_field(criterion, f"{original_question} {part.question} {search_question}")
                  for criterion in criteria or (None,)]
        for criterion, field in zip(criteria or (None,), fields):
            retriever = SQLAlchemyVectorRetriever(
                session=session, filters=filters, top_k=candidate_limit,
                subject_headers=tuple(entry.header_ids),
                declared_field_pattern=field.search_pattern if field else None,
                course=course, evidence_patterns=(*definitions, *facets, *fact_patterns), related_heading=related_heading,
            ) if entry else None
            query = _search_query(name, search_question, criterion)
            with observe_search(diagnostics, name, criterion, part.question, query,
                                candidate_limit=candidate_limit, context_budget=budget) as observation:
                hits = retriever.invoke(query, config=config) if retriever is not None else []
                if not course and ((criterion and _CODE_CRITERION.match(major_key(criterion)))
                                   or PROGRAM_CODE_FIELD in fact_patterns):
                    hits = _verified_code_hits(session, filters, hits)
                eligible = _eligible_passages(_course_passages(hits, course) if course else hits, criterion, search_question)
                ranked.append(eligible)
                if observation is not None:
                    if retriever is None:
                        observation.status = "no_identified_document"
                    observations.append(observation)
        evidence = _select_evidence(ranked, budget, len(documents) + 1, missing, budget_message)
        if observations:
            numbers = {doc.metadata["chunk_id"]: number for number, doc in
                       enumerate(evidence.documents, len(documents) + 1)}
            for observation, eligible in zip(observations, ranked):
                observation.record_selection(numbers, {doc.metadata["chunk_id"] for doc in eligible})
        groups.append((name, part.question, evidence, fields, course, facets))
        documents.extend(evidence.documents)

    sections: list[str] = []
    columns: list[list[str]] = []
    outcomes = []
    generation = None
    first = 1
    for name, subquestion, evidence, fields, course, facets in groups:
        cells = evidence.missing.copy()
        sources = {index: doc.page_content[:MAX_CHUNK_CHARACTERS]
                   for index, doc in enumerate(evidence.documents, first)}
        covered = []
        exact = None
        if not criteria and len(groups) == 1:
            if course:
                document_ids = {index: doc.metadata["document_id"]
                                for index, doc in enumerate(evidence.documents, first)}
                exact = _exact_course_facts(original_question, sources, document_ids, answer_language)
            elif any(doc.metadata.get("mime_type") == "application/pdf" for doc in evidence.documents):
                exact = _exact_program_facts(original_question, sources, answer_language)
        for i, refs in enumerate(evidence.allowed):
            if exact:
                cells[i] = exact, Resolution(Outcome.ANSWERED)
            elif declared := _declared_cell(fields[i], refs, sources, answer_language):
                cells[i] = declared
            elif refs:
                covered.append(i)
        # Parsed fields still go through grounded generation. The retrieved
        # evidence fixes the content and citation IDs for each criterion.
        for i, cell in enumerate(cells):
            if i not in covered and cell[1].outcome == Outcome.ANSWERED:
                cells[i] = generate_verified(
                    subquestion, cell[0], as_sources(evidence.documents), cell[1],
                    answer_language, diverse_answers, config, first=first,
                )
        if covered:
            if generation is None:
                build_generation = grounded_comparison_chain if criteria else grounded_answer_chain
                generation = build_generation(diverse_answers=diverse_answers, answer_language=answer_language)
            prompt = {
                "question": (
                    f"Chỉ xét ngành {name}. {subquestion}\n"
                    "Chỉ trích dẫn đoạn xác nhận thông tin cho chính ngành đang xét. "
                    "Nếu đoạn chỉ nêu ví dụ về ngành khác hoặc thiếu dữ kiện, "
                    "hãy báo chưa đủ thông tin và để phần đó không có trích dẫn."
                ),
                "context": format_documents(evidence.documents, first, character_limit=MAX_CHUNK_CHARACTERS),
            }
            if course:
                prompt["question"] += (
                    " For this course use its exact identifier or title. Determine its semester and credits "
                    "from the scheduling table's respective columns. Use the course-description excerpt for content."
                )
            if facets:
                prompt["question"] += _facet_guidance(f"{original_question} {subquestion}", sources)
            if answer_language is not None:
                prompt["answer_language"] = answer_language
            if criteria:
                prompt["question"] += "\nTrả lời từng tiêu chí theo đúng thứ tự, chỉ dùng các đoạn tương ứng:\n"
                for i in covered:
                    refs = ", ".join(str(ref) for ref in sorted(evidence.allowed[i]))
                    prompt["question"] += f"{criteria[i]} (đoạn {refs})\n"
                replies = generation.invoke(prompt, config=config).cells
                if len(replies) != len(covered):
                    raise ValueError("Comparison response does not match requested criteria")
            else:
                reply = generation.invoke(prompt, config=config)
                if reply.outcome != "insufficient_evidence" and not cited_source_indices(reply.answer, len(documents)):
                    retry = grounded_answer_chain(
                        prompt=CITATION_RETRY_PROMPT, diverse_answers=diverse_answers, answer_language=answer_language,
                    )
                    reply = retry.invoke(prompt, config=config)
                replies = [reply]
            for i, reply in zip(covered, replies):
                cells[i] = _checked_cell(
                    reply.answer, reply.resolution, evidence.allowed[i], sources, len(documents), missing,
                    chunks=evidence_pointers(evidence.documents, first),
                )
            reviewable = [i for i in covered if cells[i][1].outcome in (Outcome.ANSWERED, Outcome.PARTIAL)]
            decisions = review_claims([cells[i][0] for i in reviewable], sources, config)
            for i, supported in zip(reviewable, decisions):
                if not supported:
                    cells[i] = missing, Resolution(Outcome.INSUFFICIENT, ("unverified_answer",))
            # If a synthesis was rejected, allow one new draft using the same
            # evidence. Apply both checks again, including the semantic reviewer.
            if facets and not criteria and "unverified_answer" in cells[0][1].reasons:
                prompt["question"] += (
                    "\nThe previous draft had unsupported claims. Use short, directly supported "
                    "sentences. Keep each citation next to the exact claim it supports."
                )
                reply = generation.invoke(prompt, config=config)
                text, decision = _checked_cell(
                    reply.answer, reply.resolution, evidence.allowed[0], sources, len(documents), missing,
                    chunks=evidence_pointers(evidence.documents, first),
                )
                if (decision.outcome in (Outcome.ANSWERED, Outcome.PARTIAL)
                        and review_claims([text], sources, config) == [True]):
                    cells[0] = text, decision
        first += len(evidence.documents)
        texts, resolutions = zip(*cells)
        outcomes.extend(resolutions)
        if criteria:
            columns.append(list(texts))
        else:
            question = f"{original_question} {subquestion}"
            text = _with_training_objective_excerpt(texts[0], sources, question, answer_language)
            text = _with_original_excerpts(text, sources, question)
            if _LINE_REQUEST.search(original_question) and cited_source_indices(text, len(documents)):
                limitation = {
                    "en": "Verified line numbers are unavailable. See the citations for page locations when available.",
                    "ja": "引用元のページ番号は確認できますが、行番号は確認できません。",
                }.get(answer_language, "Số dòng chưa được xác minh. Xem vị trí trang trong trích dẫn nếu có.")
                text += f"\n\n{limitation}"
            sections.append(text if len(groups) == 1 and answer_language not in (None, "vi")
                            else f"**{name}**\n\n{text}")

    if criteria:
        label = {"en": "Criterion", "ja": "項目"}.get(answer_language, "Tiêu chí")
        rows = [_table_row([label, *(name for name, _, _, _, _, _ in groups)]),
                _table_row(["---"] * (1 + len(groups)))]
        for index, criterion in enumerate(criteria):
            rows.append(_table_row([criterion, *(column[index] for column in columns)]))
        return "\n".join(rows), documents, combine_resolutions(outcomes)
    return "\n\n".join(sections), documents, combine_resolutions(outcomes)
