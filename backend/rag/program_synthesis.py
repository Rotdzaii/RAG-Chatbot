"""Select complementary evidence per program and validate the final synthesis."""
from collections import defaultdict
from dataclasses import dataclass
import re

from rag.citations import cited_source_indices
from rag.langchain_pipeline import grounded_comparison_chain, no_context_message, review_claims
from rag.major_answers import (
    MAX_CHUNK_CHARACTERS, _checked_cell, _LINE_REQUEST, _SOURCE_QUOTE, _with_original_excerpts,
)
from rag.major_catalog import major_display_name, major_key
from rag.program_scope import ProgramScope
from rag.provider_errors import ProviderCallError
from rag.qa_diagnostics import observe_search
from rag.question_drafts import live_draft
from rag.question_outcomes import Outcome, Resolution, combine_resolutions
from rag.retrieval import RetrievedChunk, adjacent_chunks, retrieve_chunks


_JOINT = re.compile(
    r"\b(?:cùng nhau|hợp tác|phân chia công việc|phân công|bổ trợ|bổ sung cho nhau|phối hợp|"
    r"đóng góp|kết hợp|collaborat\w*|contribut\w*|complement\w*|jointly|work together|divide the work)\b", re.I,
)
_OBJECTIVE = re.compile(r"\b(?:mục tiêu(?: đào tạo| chung)?|(?:program |training )?objectives?)\b", re.I)
_OUTCOME = re.compile(r"\b(?:chuẩn đầu ra|learning outcomes?|[ep]lo\s*\d+)\b", re.I)
_COURSES = re.compile(r"\b(?:học phần|môn học|courses?|coursework|subjects?)\b", re.I)
_ROWS = re.compile(
    r"(?:học phần|chuyên đề|course|subject)\s+(?:tc|credits?|tín chỉ)\b"
    r"|\b(?:[0-9]{2})?[a-z]{2,10}\d{3,10}[ |]+[^\n]{4,90}(?:\||\d\s*tc\b)", re.I,
)
_LOCATOR = re.compile(r"\b(?:trang|dòng|pages?|lines?)\s*[:#]?\s*\d+", re.I)


def wants_joint(text: str) -> bool:
    return bool(_JOINT.search(text))


@dataclass
class _Passage:
    group: int
    source: RetrievedChunk
    facets: set[str]
    score: int
    explicit_outcome: bool = False


def _phrases(text, length):
    words = re.findall(r"\w+", text.casefold())
    return set(zip(*(words[i:] for i in range(length))))


def _rank(records, group, question, neighbors):
    # Exact phrases complement semantic rank for specific terms in dense course lists.
    phrases = {n: _phrases(question, n) for n in (3, 4)}
    for record in records:
        previous_objective_page = None
        for source in record.passages or ():
            if source.chunk_id not in neighbors:
                previous_objective_page = None
                continue
            text = source.content[:MAX_CHUNK_CHARACTERS]
            facets = set()
            if _OBJECTIVE.search(text) or (source.page_start and source.page_start == previous_objective_page):
                facets.add("objectives")
            if _OUTCOME.search(text):
                facets.add("outcomes")
            # A combined heading may precede the actual learning outcomes in the
            # next window. Only carry the objective through the adjacent overlap.
            previous_objective_page = source.page_start if _OBJECTIVE.search(text) else None
            if _ROWS.search(text):
                facets.add("courses")
            rank = neighbors.get(source.chunk_id, 0)
            matches = sum(n * len(phrases[n] & _phrases(text, n)) for n in phrases)
            if rank or facets or matches:
                yield _Passage(group, source, facets, matches + rank,
                               bool(re.search(r"\b[ep]lo\s*\d+", text, re.I)))


def _select(pool, wanted, budget):
    """Reserve a place per program, then cover the remaining requested facets."""
    selected = []
    counts = defaultdict(int)
    covered = defaultdict(set)
    while pool and len(selected) < budget:
        def priority(p):
            missing = wanted - covered[p.group]
            return (not counts[p.group], len(missing & p.facets), -counts[p.group],
                    "outcomes" in missing and p.explicit_outcome, p.score)

        best = max(pool, key=priority)
        if counts[best.group] and wanted and not (best.facets & (wanted - covered[best.group])):
            break
        selected.append(best)
        pool.remove(best)
        counts[best.group] += 1
        covered[best.group].update(best.facets)
    return sorted(selected, key=lambda p: (p.group, p.source.chunk_index))


def _validated_sections(cells, groups, texts, missing, wanted, selected, config):
    """Check each section against its own references. Never publish a failed section."""
    if len(cells) != len(groups) + 1:
        return {}, "Unexpected synthesis size"
    candidates = {}
    for i, cell in enumerate(cells):
        if _LOCATOR.search(cell.answer) or re.search(r'[“"«].{16,}?[”"»]', cell.answer):
            continue
        allowed = groups[i] if i < len(groups) else set(texts)
        try:
            checked = _checked_cell(cell.answer, cell.resolution, allowed, texts, len(texts), missing,
                                    chunks={n: p.source for n, p in enumerate(selected, 1)})
            refs = set(cited_source_indices(checked[0], len(texts)))
        except ValueError:
            continue
        if not refs or checked[1].outcome not in (Outcome.ANSWERED, Outcome.PARTIAL):
            continue
        if i == len(groups):
            if not all(refs & group for group in groups):
                continue
        elif wanted:
            available = wanted & set().union(*(selected[n - 1].facets for n in allowed))
            supported = set().union(*(selected[n - 1].facets for n in refs))
            if available - supported and checked[1].outcome == Outcome.ANSWERED:
                continue
        candidates[i] = checked
    valid = {}
    if candidates:
        verdicts = review_claims([text for text, _ in candidates.values()], texts, config)
        if len(verdicts) == len(candidates):
            valid = {i: candidates[i] for i, ok in zip(candidates, verdicts) if ok}
    failed = [str(i + 1) for i in range(len(cells)) if i not in valid]
    partial = [str(i + 1) for i, (_, result) in valid.items() if result.outcome == Outcome.PARTIAL]
    feedback = []
    if failed:
        feedback.append("Unsupported statements in cells " + ", ".join(failed))
    if partial:
        feedback.append("Incomplete evidence coverage in cells " + ", ".join(partial))
    return valid, ". ".join(feedback)


def _document_label(source, en):
    filename = re.sub(r"[\x60\[\]\r\n]", " ", source.filename)
    page = "unverified page" if en else "chưa xác minh trang"
    if source.page_start:
        page = ("page " if en else "trang ") + str(source.page_start)
        if source.page_end and source.page_end != source.page_start:
            page += f"–{source.page_end}"
    return f"\x60{filename}\x60 · {page}"


def answer_joint(session, scope: ProgramScope, question, language, budget, filters, config,
                 diverse_answers, diagnostics):
    """Use separate program answers only when there is no evidence for a joint request."""
    if language not in (None, "vi", "en") or not all(scope.records.values()):
        return None
    wanted = {name for name, pattern in (("objectives", _OBJECTIVE), ("outcomes", _OUTCOME), ("courses", _COURSES))
              if pattern.search(question)}
    pool, observations = [], []
    for group, part in enumerate(scope.parts):
        key = major_key(part.major)
        entry = scope.catalog.majors[key]
        query = part.search_question or part.question
        with observe_search(diagnostics, part.major, "synthesis", part.question, query,
                            candidate_limit=10, context_budget=budget) as observation:
            hits = retrieve_chunks(session, query, 10, subject_headers=tuple(entry.header_ids), filters=filters)
            observations.append(observation)
        neighbors = {h.chunk_id: len(hits) - i for i, h in enumerate(hits)}
        for passage in adjacent_chunks(session, hits, min(budget - 1, 4), filters):
            neighbors.setdefault(passage.chunk_id, 0)
        pool.extend(_rank(scope.records[key], group, question, neighbors))
    selected = _select(pool, wanted, budget)
    groups = [{n for n, p in enumerate(selected, 1) if p.group == i} for i in range(len(scope.parts))]
    if not all(groups):
        return None
    sources = [item.source for item in selected]
    numbers = {str(s.chunk_id): i for i, s in enumerate(sources, 1)}
    for obs in observations:
        if obs:
            obs.record_selection(numbers, expanded=True)
    if draft := live_draft():
        draft.found_chunks(sources)
    texts = {n: s.content[:MAX_CHUNK_CHARACTERS] for n, s in enumerate(sources, 1)}
    names = [major_display_name(p.major, language) for p in scope.parts]
    instructions = []
    for i, (name, refs) in enumerate(zip(names, groups), 1):
        allowed = " ".join(f"[{n}]" for n in sorted(refs))
        requirements = []
        for facet in sorted(wanted):
            choices = [f"[{n}]" for n in sorted(refs) if facet in selected[n - 1].facets]
            if choices:
                requirements.append(f"{facet} from " + " or ".join(choices))
        instructions.append(f"{i}. {name} — only use {allowed}. " + ". ".join(requirements))
    # File/page metadata and verbatim excerpts are rendered from validated sources, never generated.
    task = re.split(r"(?<=[.?!])\s+(?=(?:Với mỗi nhận định|Hãy trích|For each claim|Cite )\b)", question, flags=re.I)[0]
    prompt = {
        "context": "\n\n".join(f"[{n}] {names[p.group]}\n{texts[n]}" for n, p in enumerate(selected, 1)),
        "question": (
            f"{task}\nReturn exactly {len(groups) + 1} cells in order. Each program cell should explain its "
            "specific contribution, grounding skills in the requested objectives, outcomes and named courses "
            "when available. Give one short, independently supported statement for each requested facet. "
            "For each claim put its source block numbers in evidence. Keep text free of [n] markers. "
            "Use one or two relevant course names as written in the source, avoiding long lists. "
            "A course title alone establishes only the subject taught. "
            "Assess coverage per cell only. Locations and quotations are handled separately. "
            "Describe project tasks explicitly as proposals based on those subjects or skills. "
            "No quotes, headings, line numbers or page numbers. "
            "The application adds verified excerpts separately. Keep each cell under 100 words.\n"
            + "\n".join(instructions) + f"\n{len(groups) + 1}. Explain the requested relationship as an "
            "inference. Propose a division of work if requested. Cite at least one block per program. "
            "Describe each task as a suggestion tied to a documented skill. Avoid predictions of success. "
            "Each claim combining programs must have "
            "evidence for all participating programs. Provide up to four concise claims per cell."
        ),
        "answer_language": language or "vi",
    }
    generate = grounded_comparison_chain(
        diverse_answers=diverse_answers, answer_language=language, public=False, joint=True,
    )
    # Never expand the search or change reference numbers during repair.
    quote = bool(_SOURCE_QUOTE.search(question))
    missing_facets = any(wanted - set().union(*(selected[n - 1].facets for n in refs)) for refs in groups)
    verified = {}
    original_task = prompt["question"]
    for attempt in range(3):
        try:
            cells = generate.invoke(prompt, config=config).cells
            valid, feedback = _validated_sections(
                cells, groups, texts, no_context_message(language), wanted, selected, config,
            )
        except (ProviderCallError, ValueError):
            if not verified:
                raise
            break
        # A supported but incomplete section is a fallback, not a reason to
        # stop early or replace an already complete section on a later attempt.
        for i, section in valid.items():
            if i not in verified or verified[i][1].outcome != Outcome.ANSWERED:
                verified[i] = section
        pending = [str(i + 1) for i in range(len(groups) + 1)
                   if i not in verified or verified[i][1].outcome != Outcome.ANSWERED]
        if not pending or attempt == 2:
            break
        if attempt == 0:
            instruction = f"Evidence check failed: {feedback}. Regenerate all cells."
        else:
            # One focused repair only for complex excerpt requests with the
            # requested facets present. A missing document cannot be repaired.
            if not (quote and len(wanted) > 1 and verified and not missing_facets):
                break
            instruction = (
                f"Repair only cells {', '.join(pending)}. Keep the same order and cell count. "
                "Use empty claims and insufficient_evidence as placeholders for all other cells. "
                "Use close paraphrases of the referenced sentences and exact course titles. "
                "For a proposal, suggest one task per program linked to one specific skill."
            )
        prompt = {**prompt, "question": original_task + (
            f"\n{instruction} Fill missing facets only where evidence exists. Use shorter claims, "
            "one specific example per facet and no predictions. Keep each proposed application "
            "distinct from the facts. Cite each requested facet, and every program in the last cell."
        )}
    en = language == "en"
    names.append("Proposed collaboration" if en else "Đề xuất phối hợp")
    if len(verified) != len(names) and not quote:
        return no_context_message(language), [], Resolution(Outcome.INSUFFICIENT, ("unverified_answer",))
    results = []
    for i, name in enumerate(names):
        if i in verified:
            results.append(verified[i])
            continue
        # If synthesis fails, distinguish a rejected inference from missing documents.
        # Show the actual passages requested, with no model-generated claims.
        if i < len(groups):
            note = ("Only the following document excerpts could be verified." if en
                    else "Chỉ xác minh được các đoạn tài liệu dưới đây.")
            note += " " + "".join(f"[{n}]" for n in sorted(groups[i]))
        else:
            note = ("The proposed collaboration could not be verified." if en
                    else "Chưa đủ căn cứ để xác minh phương án phối hợp.")
        results.append((note, Resolution(Outcome.PARTIAL, ("unverified_answer",))))
    answer = "\n\n".join(f"**{name}**\n\n{text}" for name, (text, _) in zip(names, results))
    labels = {n: _document_label(source, en) for n, source in enumerate(sources, 1)} if quote else {}
    answer = _with_original_excerpts(answer, texts, question, labels=labels)
    if _LINE_REQUEST.search(question):
        answer += ("\n\nVerified line numbers are unavailable. See citations for page locations." if language == "en"
                   else "\n\nSố dòng chưa được xác minh. Xem tên tài liệu và số trang trong trích dẫn nếu có.")
    resolutions = [r for _, r in results]
    if missing_facets:
        resolutions.append(Resolution(Outcome.INSUFFICIENT, ("missing_evidence",)))
    return answer, sources, combine_resolutions(resolutions)
