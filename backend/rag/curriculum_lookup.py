"""Extract bounded, single-program curriculum lists and class-hour tables."""
from dataclasses import dataclass
import re
from typing import Sequence

from rag.claim_checks import claims_supported
from rag.curriculum_credits import CreditRequest, answer_credits, credit_request
from rag.curriculum_hours import answer_hours
from rag.curriculum_sections import NEXT_SECTION, OUTCOMES, outcome_total, read_section
from rag.langchain_pipeline import no_context_message
from rag.major_catalog import MajorCatalog
from rag.qa_diagnostics import observe_search
from rag.program_evidence import ProgramRecord, read_program_records
from rag.program_fields import major_key
from rag.query_contract import HistoryMessage
from rag.question_outcomes import Outcome, Resolution
from rag.retrieval import RetrievedChunk, adjacent_chunks, retrieve_chunks


# Features describe the requested evidence, not a complete question template.
_COHORT = re.compile(r"\b(?:(?:khóa|khoá)\s*k?|k)\s*(\d{2,3})\b")
_OUTCOME = re.compile(r"\b(?:chuẩn đầu ra|cđr|[ep]lo[s]?|learning outcomes?)\b")
_NUMBER = re.compile(r"\b(?:bao nhiêu|mấy|số(?: lượng)?|đếm|how many|number of)\b")
_JOINT = re.compile(r"\b(?:so sánh|so với|khác nhau|giải thích|phân tích|ví dụ|mục tiêu|học phí|"
                    r"tín chỉ|học kỳ|trả lời bằng tiếng|điều kiện|học trước|tiên quyết|mức lương)\b")
_CHOICE = "Bạn muốn hỏi về ngành "
_CODE = r"\d{2}[A-Z]{2,8}\d{3,8}"


@dataclass(frozen=True)
class CurriculumRequest:
    topic: str
    name: str
    cohort: str
    followup: bool = False
    label: str | None = None
    credits: CreditRequest | None = None
    unit: str = "tiết"


def _topic(text: str) -> str | None:
    if _JOINT.search(text) or re.search(r"[?!]\s+\w|[;]|\b(?:và|hoặc|hay)\b", text):
        return None
    if _OUTCOME.search(text) and _NUMBER.search(text):
        if re.search(r"\b(?:(?:chuẩn đầu ra|cđr|[ep]lo)\s*(?:(?:số|thứ)\s*)?\d+|kiến thức|kỹ năng|tự chủ|trách nhiệm|liệt kê|nội dung|gồm những)\b", text):
            return None
        return "outcome_count"
    if re.search(r"\b(?:tiết|giờ) lên lớp\b", text) and _NUMBER.search(text):
        for key, label in (("general", "đại cương"), ("professional", "chuyên nghiệp")):
            if label in text:
                return key
    if _NUMBER.search(text):
        return None
    if "chương trình khác" in text and "khóa học" in text:
        return "programs"
    if re.search(r"\b(?:vị trí (?:việc làm|làm việc)|công việc)\b", text) and re.search(
        r"\b(?:tốt nghiệp|ra trường)\b", text
    ):
        return "jobs"
    if re.search(r"\b(?:môn|học phần)\b", text) and "cơ sở" in text:
        if "khối ngành" in text:
            return "foundation"
        if "cơ sở ngành" in text:
            return "major_foundation"
    return None


def needs_curriculum_catalog(question: str, history: Sequence[HistoryMessage]) -> bool:
    return bool(_COHORT.search(major_key(question)) or (
        len(history) >= 2 and history[-1].role == "assistant" and history[-1].content.startswith(_CHOICE)
    ))


def curriculum_request(question: str, history: Sequence[HistoryMessage],
                       catalog: MajorCatalog | None = None) -> CurriculumRequest | None:
    text = major_key(question).rstrip(" ?!.")
    if len(text) > 500:
        return None
    if (len(history) >= 2 and history[-1].role == "assistant" and history[-2].role == "user"
            and history[-1].content.startswith(_CHOICE) and history[-1].content.endswith("?")):
        prior = curriculum_request(history[-2].content, (), catalog)
        if prior and prior.topic == "foundation":
            for option in history[-1].content[len(_CHOICE):-1].split(" hay "):
                name = major_key(option).removesuffix(" " + prior.cohort)
                if text.removeprefix("ngành ") in (name, name + " " + prior.cohort):
                    return CurriculumRequest(prior.topic, name, prior.cohort, True)
    cohorts = _COHORT.findall(text)
    if len(cohorts) != 1:
        return None
    mentions = catalog.mentions(text) if catalog else []
    if len(mentions) > 1:
        return None
    if mentions:
        start, stop, display = mentions[0]
        name = major_key(display)
        intent = text[:start] + " " + text[stop:]
        # Bind arithmetic to the exact catalog mention, never to a rewritten major.
        scope_free = _COHORT.sub(" ", text[:start].removesuffix("ngành ") + " " + text[stop:])
        if credits := credit_request(scope_free):
            return CurriculumRequest("credits", name, "k" + cohorts[0], credits=credits)
    else:
        # An unknown name may suggest an ambiguity, never select a similar major.
        intent = text
        name = text[:_COHORT.search(text).start()].rsplit("ngành ", 1)[-1].strip()
    topic = _topic(intent)
    if not topic:
        return None
    labels = re.findall(r"\b([ep]lo)s?\b", intent)
    if len(set(labels)) > 1:
        return None
    return CurriculumRequest(topic, name, "k" + cohorts[0], label=labels[0].upper() if labels else None,
                             unit="giờ" if "giờ lên lớp" in intent else "tiết")


def _foundation(content: str, group: bool) -> list[str]:
    # Two layouts: the grouped diagram and a credit-labelled course list.
    block = re.search(r"\bcác môn cơ sở thuộc khối ngành\s+(.+?)\s+các môn thuộc ngành\b",
                      " ".join(content.split()), re.I)
    if group and block:
        parts = re.split(rf"\b{_CODE}\s*:\s*", block[1])
        if len(parts) - 1 != len(re.findall(r"\b\d+\s*TC\b", block[1], re.I)):
            return []
        names = []
        for item in parts[1:]:
            title = re.fullmatch(r"(.+?),\s*\d+\s*TC", item.strip())
            if not title:
                return []
            names.append(title[1])
        return names
    label = "cơ sở khối ngành" if group else "cơ sở ngành"
    vertical = re.search(rf"(?ims)^[\d.]+[ \t]+{label} \((\d+) tín chỉ\)\s+Học phần\s+Tín chỉ\s+"
                         r"(.+?)\n[\d.]+[ \t]+[^\W\d_]", content)
    if vertical:
        lines = [s.strip() for s in vertical[2].splitlines() if s.strip()]
        if (len(lines) % 2 == 0 and all(re.fullmatch(r"\d{1,2}", v) for v in lines[1::2])
                and sum(map(int, lines[1::2])) == int(vertical[1])):
            return lines[::2]
        return []
    if group:
        return []
    table = re.search(r"(?ims)^cơ sở ngành\s*/\s*(\d+) tín chỉ\s*\n[ \t]*Mã học phần [|] Tên học phần [|] "
                      r"Tín chỉ[^\n]*\n(.+?)\nkiến thức ngành\s*/", content)
    if not table:
        return []
    rows = [[v.strip() for v in line.split("|")] for line in table[2].splitlines()]
    if (all(len(row) >= 3 and re.fullmatch(_CODE, row[0]) and re.fullmatch(r"\d{1,2}", row[2]) for row in rows)
            and sum(int(row[2]) for row in rows) == int(table[1])):
        return [row[1] for row in rows]
    return []


_JOBS = re.compile(r"(?im)^\d+\.[ \t]+vị trí (?:việc làm|làm việc)(?: sau (?:khi )?tốt nghiệp)?$")
_JOB_END = re.compile(r"(?im)^(?:\d+\.[ \t]+[^\W\d_]|nguồn: pdf gốc, trang \d+)")
_EXTRAS = re.compile(r"(?im)^phần [a-zđ]:[ \t]*chương trình khác trong khóa học$")
_NEXT_PART = re.compile(r"(?im)^phần [a-zđ]:")
_NEXT_BLOCK = re.compile(r"(?im)^[IVX]+\.\d+[ \t]+kiến thức\b")


def _items(topic: str, content: str) -> list[str]:
    # read_section includes the two headings to establish completeness.
    lines = content.splitlines()[1:-1]
    if topic == "jobs":
        if lines and lines[0].endswith(":"):
            lines = lines[1:]
        if not lines:
            return []
        if all(line.startswith(("- ", "• ")) for line in lines):
            return [line[2:].strip() for line in lines]
        # Keep the paragraph verbatim. Splitting on commas invents job titles.
        if any(line.startswith(("- ", "• ")) for line in lines) or not lines[-1].endswith("."):
            return []
        return [" ".join(" ".join(lines).split())]
    if topic in ("foundation", "major_foundation"):
        credits = re.search(r"(\d+) tín chỉ$", content.splitlines()[0], re.I)
        rows = [[v.strip() for v in line.split("|")] for line in lines
                if "|" in line and not line.casefold().startswith("mã học phần")]
        if (credits and rows and all(len(r) >= 3 and re.fullmatch(_CODE, r[0])
                                     and re.fullmatch(r"\d{1,2}", r[2]) for r in rows)
                and len({r[0] for r in rows}) == len(rows)
                and sum(int(r[2]) for r in rows) == int(credits[1])):
            return [r[1] for r in rows]
        return []
    entries = re.findall(r"(?m)^(\d+)\.[ \t]+([^\n]+)", "\n".join(lines))
    if any(n != str(i) or not name.casefold().startswith("chương trình ")
           for i, (n, name) in enumerate(entries, 1)):
        return []
    return [name.strip() for _, name in entries]


def _list(record: ProgramRecord, topic: str, top_k: int) -> tuple[str, list[RetrievedChunk]] | None:
    group = topic == "foundation"
    if topic == "jobs":
        section = read_section(record.passages, _JOBS, _JOB_END, top_k)
    elif topic == "programs":
        section = read_section(record.passages, _EXTRAS, _NEXT_PART, top_k)
    else:
        label = "cơ sở khối ngành" if group else "cơ sở ngành"
        start = re.compile(rf"(?im)^[IVX]+\.\d+[ \t]+kiến thức {label} \d+ tín chỉ$")
        section = read_section(record.passages, start, _NEXT_BLOCK, top_k)
    if section:
        items, sources = _items(topic, section.text), section.sources
    elif topic in ("foundation", "major_foundation"):
        found = [(c, items) for c in record.passages if (items := _foundation(c.content, group))]
        if not found or any(items != found[0][1] for _, items in found):
            return None
        chunk, items = found[0]
        sources = [chunk]
    else:
        return None
    if not items or len(set(items)) != len(items):
        return None
    evidence = {i: chunk.content for i, chunk in enumerate(sources, 1)}
    lines = []
    for item in items:
        ref = next((i for i, body in evidence.items() if item in " ".join(body.split())), None)
        if not ref or not re.fullmatch(r"[\w][\w ,().;/&–-]{0,349}", item):
            return None
        lines.append(f"- “{item}” [{ref}]")
    answer = "\n".join(lines)
    if claims_supported(answer, evidence):
        return answer, sources
    return None


def _pairs(name: str) -> set[tuple[str, str]]:
    words = name.split()
    return set(zip(words, words[1:]))


def _count_outcomes(record: ProgramRecord, top_k: int, label: str | None) -> tuple[str, list[RetrievedChunk]] | None:
    section = read_section(record.passages, OUTCOMES, NEXT_SECTION, top_k)
    if not section or not (result := outcome_total(section.text)):
        return None
    kind, count = result
    if label and label != kind:
        return None
    refs = "".join(f"[{i}]" for i in range(1, len(section.sources) + 1))
    span = f"{kind} 1" if count == 1 else f"từ {kind} 1 đến {kind} {count}"
    return f"Có **{count} chuẩn đầu ra**, {span} {refs}.", section.sources


# A heading can improve ranking, but only a real retrieved passage can
# authorize an expansion. No valid hit means no answer.
_HINTS = {
    "outcome_count": r"(^|\n)([0-9]+[.]? +)?chuẩn đầu ra( chương trình đào tạo| ctđt)?[ \t]*([(][ep]los?[)])?[ :\t]*(\n|$)",
    "jobs": r"vị trí (việc làm|làm việc)",
    "programs": r"chương trình khác trong khóa học",
    "foundation": r"cơ sở[ \r\n]+(thuộc[ \r\n]+)?khối",
    "major_foundation": r"cơ sở ngành",
    "credits": r"cấu trúc chương trình|cơ cấu tín chỉ|bắt buộc */ *(lựa chọn|tự chọn)|chuyên nghiệp gồm",
}
_HOURS_HINTS = (r"cấu trúc theo khối kiến thức", r"khối lượng kiến thức toàn khóa", r"lt: lý thuyết")


def curriculum_evidence(session, request, catalog, filters, top_k, query, diagnostics):
    candidates = {request.name} if request.name in catalog.majors else set()
    if not candidates and request.topic == "foundation" and " và " not in request.name:
        candidates = {name for name in catalog.majors if _pairs(name) & _pairs(request.name)}
    headers = {header for name in candidates for header in catalog.majors[name].header_ids}
    records = [r for r in read_program_records(session, filters, headers=headers, collect=bool(request.credits))
               if r.name and r.cover and not (r.mixed_versions or r.ambiguous or r.gaps)
               and set(r.cohorts) == {request.cohort}]
    exact = [r for r in records if major_key(r.name) == request.name]
    if not exact and request.topic == "foundation":
        choices = sorted({f"{r.name} {request.cohort.upper()}" for r in records
                          if _pairs(major_key(r.name)) & _pairs(request.name)})
        if len(choices) == 2:
            return _CHOICE + " hay ".join(choices) + "?", [], Resolution(Outcome.CLARIFY, ("missing_input",))
    if len(exact) == 1:
        record = exact[0]
        hours = request.topic in ("professional", "general")
        hints = _HOURS_HINTS if hours else (_HINTS[request.topic],)
        if hours:
            label = "đại cương" if request.topic == "general" else "chuyên nghiệp"
            hints += (rf"kiến thức (giáo dục )?{label} [0-9]",)
        if request.topic == "outcome_count":
            hints += (r"(^|\n)[ep]lo[ \t]*0?1([^0-9]|$)",)
        with observe_search(diagnostics, record.name, request.topic, query, query,
                            candidate_limit=max(10, top_k), context_budget=top_k) as obs:
            hits = retrieve_chunks(session, query, top_k=max(10, top_k), filters=filters,
                                   subject_headers=(record.cover.chunk_id,), evidence_patterns=hints)
            inventory = record.passages or ()
            record.passages = adjacent_chunks(session, hits, 20 if hours else top_k - 1, filters)
            result = None
            if record.passages:
                if request.topic == "outcome_count":
                    result = _count_outcomes(record, top_k, request.label)
                elif request.credits:
                    result = answer_credits(record, request.credits, top_k, inventory=inventory)
                elif hours:
                    result = answer_hours(session, record, request.topic, top_k, filters, unit=request.unit)
                else:
                    result = _list(record, request.topic, top_k)
            if result and any(c.cosine_distance is not None for c in result[1]):
                if obs:
                    obs.record_selection({str(c.chunk_id): i for i, c in enumerate(result[1], 1)},
                                         expanded=True)
                return result[0], result[1], Resolution(Outcome.ANSWERED)
    return no_context_message("vi"), [], Resolution(Outcome.INSUFFICIENT, ("missing_evidence",))
