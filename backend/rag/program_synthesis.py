"""Select complementary evidence per program and validate the final synthesis."""
from collections import defaultdict
from dataclasses import dataclass
import re

from rag.citations import cited_source_indices
from rag.langchain_pipeline import grounded_comparison_chain, no_context_message, review_claims
from rag.major_answers import (
    MAX_CHUNK_CHARACTERS, _checked_cell, _LINE_REQUEST, _with_original_excerpts,
)
from rag.major_catalog import major_display_name, major_key
from rag.program_scope import ProgramScope
from rag.qa_diagnostics import observe_search
from rag.question_drafts import live_draft
from rag.question_outcomes import Outcome, Resolution, combine_resolutions
from rag.retrieval import RetrievedChunk, retrieve_chunks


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


def _phrases(text, length):
    words = re.findall(r"\w+", text.casefold())
    return set(zip(*(words[i:] for i in range(length))))


def _rank(records, group, question, neighbors):
    # Exact phrases complement semantic rank for specific terms in dense course lists.
    phrases = {n: _phrases(question, n) for n in (3, 4)}
    for record in records:
        previous_objective_page = None
        for source in record.passages or ():
            text = source.content[:MAX_CHUNK_CHARACTERS]
            facets = set()
            if _OBJECTIVE.search(text) or (source.page_start and source.page_start == previous_objective_page):
                facets.add("objectives")
            if _OUTCOME.search(text):
                facets.add("outcomes")
            previous_objective_page = source.page_start if facets == {"objectives"} else None
            if _ROWS.search(text):
                facets.add("courses")
            rank = neighbors.get(source.chunk_id, 0)
            matches = sum(n * len(phrases[n] & _phrases(text, n)) for n in phrases)
            if rank or facets or matches:
                yield _Passage(group, source, facets, matches + rank)


def _select(pool, wanted, budget):
    """Reserve a place per program, then cover the remaining requested facets."""
    selected = []
    counts = defaultdict(int)
    covered = defaultdict(set)
    while pool and len(selected) < budget:
        def priority(p):
            missing = wanted - covered[p.group]
            return (not counts[p.group], len(missing & p.facets), -counts[p.group], p.score)

        best = max(pool, key=priority)
        if counts[best.group] and wanted and not (best.facets & (wanted - covered[best.group])):
            break
        selected.append(best)
        pool.remove(best)
        counts[best.group] += 1
        covered[best.group].update(best.facets)
    return sorted(selected, key=lambda p: (p.group, p.source.chunk_index))


def _validate(cells, groups, texts, missing, wanted, selected):
    if len(cells) != len(groups) + 1:
        raise ValueError("Unexpected synthesis size")
    results = []
    for i, cell in enumerate(cells):
        if _LOCATOR.search(cell.answer) or re.search(r'[“"«].{16,}?[”"»]', cell.answer):
            raise ValueError("Unverified location or quotation")
        allowed = groups[i] if i < len(groups) else set(texts)
        checked = _checked_cell(cell.answer, cell.resolution, allowed, texts, len(texts), missing)
        refs = set(cited_source_indices(checked[0], len(texts)))
        if (checked[1].outcome == Outcome.ERROR or (i < len(groups) and not refs)
                or (i == len(groups) and not all(refs & g for g in groups))):
            raise ValueError("Missing citation for a participating program")
        if i < len(groups) and wanted:
            available = wanted & set().union(*(selected[n - 1].facets for n in allowed))
            supported = set().union(*(selected[n - 1].facets for n in refs))
            if available - supported and checked[1].outcome == Outcome.ANSWERED:
                raise ValueError("Uncited requested facet")
        results.append(checked)
    return results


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
        pool.extend(_rank(scope.records[key], group, question, neighbors))
    selected = _select(pool, wanted, budget)
    groups = [{n for n, p in enumerate(selected, 1) if p.group == i} for i in range(len(scope.parts))]
    if not all(groups):
        return None
    sources = [item.source for item in selected]
    numbers = {str(s.chunk_id): i for i, s in enumerate(sources, 1)}
    for obs in observations:
        if obs:
            obs.record_selection(numbers)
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
            "Cite each claim immediately with [n]. A course title establishes a subject, not mastery of a skill. "
            "Describe project tasks explicitly as proposals based on those subjects or skills. "
            "No quotes, headings, line numbers or page numbers. "
            "The application adds verified excerpts separately. Keep each cell under 100 words.\n"
            + "\n".join(instructions) + f"\n{len(groups) + 1}. Explain the requested relationship as an "
            "inference. Propose a division of work if requested. Cite at least one block per program. "
            "A sentence combining several programs must cite the supporting blocks for all of them together."
        ),
        "answer_language": language or "vi",
    }
    generate = grounded_comparison_chain(diverse_answers=diverse_answers, answer_language=language, public=False)
    for _ in range(2):
        cells = generate.invoke(prompt, config=config).cells
        try:
            results = _validate(cells, groups, texts, no_context_message(language), wanted, selected)
        except ValueError as error:
            # Only send validator labels, never unverified model text or document instructions.
            feedback = str(error) if str(error) in {
                "Unexpected synthesis size", "Unverified location or quotation",
                "Missing citation for a participating program", "Uncited requested facet",
            } else "Invalid citation"
        else:
            supported = review_claims([text for text, _ in results], texts, config)
            if len(supported) == len(results) and all(supported):
                break
            failed = [str(i) for i in range(1, len(results) + 1)
                      if i > len(supported) or not supported[i - 1]]
            feedback = "Unsupported statements in cells " + ", ".join(failed)
        prompt = {**prompt, "question": prompt["question"] + (
            f"\nEvidence check failed: {feedback}. Regenerate all cells. "
            "Use only directly supported facts and remove speculation. Keep each proposed application "
            "distinct from the facts. Cite each requested facet, and every program in the last cell."
        )}
    else:
        return no_context_message(language), [], Resolution(Outcome.INSUFFICIENT, ("unverified_answer",))
    names.append("Proposed collaboration" if language == "en" else "Đề xuất phối hợp")
    answer = "\n\n".join(f"**{name}**\n\n{text}" for name, (text, _) in zip(names, results))
    answer = _with_original_excerpts(answer, texts, question)
    if _LINE_REQUEST.search(question):
        answer += ("\n\nVerified line numbers are unavailable. See citations for page locations." if language == "en"
                   else "\n\nSố dòng chưa được xác minh. Xem tên tài liệu và số trang trong trích dẫn nếu có.")
    resolutions = [r for _, r in results]
    if any(wanted - set().union(*(p.facets for p in selected if p.group == i)) for i in range(len(groups))):
        resolutions.append(Resolution(Outcome.INSUFFICIENT, ("missing_evidence",)))
    return answer, sources, combine_resolutions(resolutions)
