from dataclasses import dataclass, replace
import re
from time import perf_counter
from typing import Literal, Sequence

from sqlalchemy.orm import Session

from rag.answer_language import AnswerLanguageError, explicit_answer_language, language_error_message
from rag.citations import cited_source_indices, strip_unverified_citation_locations
from rag.embeddings import uses_ollama_embeddings, uses_openrouter_embeddings
from rag.external_answers import WEB_UNAVAILABLE, GroundedResult, WebAnswer, web_answer
from rag.langchain_pipeline import build_rag_pipeline, no_context_message
from rag.course_tables import answer_courses, wants_course_facts
from rag.curriculum_lookup import curriculum_evidence, curriculum_request, needs_curriculum_catalog
from rag.verified_generation import generate_verified, retrieve_facts
from rag.langchain_retriever import as_sources
from rag.major_answers import answer_by_major, answer_cohort_codes
from rag.program_fields import PROGRAM_CODE_FIELD
from rag.program_scope import bind_programs, followup_context, normalize_parts, series_queries
from rag.program_totals import TOTAL_FIELD, compare_program_totals, wants_program_totals
from rag.program_synthesis import answer_joint, wants_joint
from rag.major_catalog import MajorCatalog, major_key, read_major_catalog
from rag.qa_diagnostics import QuestionDiagnostics, observe_search
from rag.query_contract import (
    WEB_ANSWER_LABEL, ExternalPart, HistoryMessage, MajorQuery, PreviousAnswer, QueryProcessingResult,
)
from rag.query_processing import process_query
from rag.retrieval import RetrievedChunk, curriculum_course
from rag.source_followup import answer_sources, source_language
from rag.tracing import LangChainTraceHandler
from rag.progress import notify, check_connected
from rag.question_drafts import live_draft
from rag.question_outcomes import Outcome, Resolution, combine_resolutions, current_execution, mark_executed
from rag.source_metadata import RetrievalFilters

_PREVIOUS_USER_MESSAGE_QUESTION = re.compile(
    r"(?:(?:tớ|mình|tôi|em) (?:vừa|mới) (?:chat|nhắn|gửi) (?:cái gì|gì)"
    r"|tin nhắn trước (?:câu này|đó) (?:tớ|mình|tôi|em) gửi là gì"
    r"|(?P<en>what (?:did i (?:just |last )?(?:send|say|ask|write)|was my (?:last|previous) message)))"
)
_INTERNAL_REFERENCE = re.compile(
    r"\b(?:vlu|(?:đại học )?văn lang|van lang university|trường (?:mình|ta|em|tôi)|"
    r"(?:kho|tài liệu) (?:nội bộ|đã tải lên|của tôi)|(?:tài liệu|ngành) (?:này|đó|ấy|trên)|"
    r"(?:internal|uploaded) (?:documents?|files?))\b", re.I,
)
_EXTERNAL_CLARIFICATION = "Bạn có thể nêu riêng câu hỏi ngoài kho và cho biết rõ đối tượng cần tra cứu không?"
_COURSE_CODE = re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+-\d{2,}\b")
_SHORT_COURSE_CODE = re.compile(r"(?<![\w-])[A-Z][A-Z0-9]*-\d{2,}(?![\w-])")
_COURSE_CONTEXT = re.compile(
    r"\b(?:môn|học phần|học kỳ|lộ trình|tiên quyết|đăng ký|lab|thực hành|lịch phòng|"
    r"giảng dạy|cuối kỳ|chung nhóm|học phí|nhật ký đo|nộp (?:bài|sản phẩm)|course|semester|prerequisite)\b", re.I,
)
_PROGRAM_CONTEXT = re.compile(r"\b(?:ngành|major|degree program)\b", re.I)
_PROGRAM_FACT_REQUEST = re.compile(
    r"\b(?:mã (?:số )?ngành|(?:major|program) codes?|(?:training|program) duration|thời gian đào tạo)\b", re.I,
)
_QUESTION_CONNECTOR = re.compile(r"^(?:và|còn|ngoài ra|thêm nữa|and|also)\b", re.I)
_SEPARATE_WEB_QUESTION = re.compile(
    r"^(?P<internal>[^?]+\?)\s*(?:ngoài ra|đồng thời|also|in addition)[,:]?\s+(?P<public>.+)$",
    re.I | re.S,
)
_PUBLIC_WEATHER = re.compile(r"\b(?:thời tiết|weather forecast|weather)\b", re.I)
_COURSE_FOLLOWUP = re.compile(r"\b(?:học phần|môn) (?:vừa hỏi|này|đó|ấy|kia)\b", re.I)
_LAB_CONTEXT = re.compile(r"\b(?:lab|thực hành|lịch phòng)\b", re.I)
_LAB_EQUIPMENT_FOLLOWUP = re.compile(
    r"^(?:nếu|khi) (?:dụng cụ|thiết bị)(?: thực hành)? (?:bị lỗi|gặp (?:sự cố|trục trặc))\b", re.I,
)


@dataclass(frozen=True, slots=True)
class QuestionAnswer:
    answer: str
    sources: list[RetrievedChunk]
    history_used: bool = False
    query_processing_action: Literal["search", "clarify"] = "search"
    query_processing_elapsed_ms: float = 0.0
    rewritten_query: str | None = None
    # None keeps compatibility with callers constructing QuestionAnswer directly.
    # Production answers set this to the references actually present in the text.
    cited_source_indices: tuple[int, ...] | None = None
    grounding: GroundedResult | None = None
    resolution: Resolution | None = None
    web_answer: WebAnswer | None = None
    pending_web_question: str | None = None


def _no_information(resolution: Resolution | None) -> bool:
    """Keep partial answers and real service errors distinct from a lack of evidence."""
    if resolution is None:
        return False
    return (
        resolution.outcome in (Outcome.INSUFFICIENT, Outcome.UNAVAILABLE)
        or (resolution.outcome == Outcome.ERROR and "unverified_answer" in resolution.reasons)
    )


def _clarification(
    result: QueryProcessingResult, text: str, *, pending_web_question: str | None = None,
) -> QuestionAnswer:
    return QuestionAnswer(
        answer=text, sources=[], history_used=result.history_used,
        query_processing_action="clarify", query_processing_elapsed_ms=result.elapsed_ms,
        cited_source_indices=(),
        resolution=Resolution(Outcome.CLARIFY, ("missing_input",)),
        pending_web_question=pending_web_question,
    )


def _document_clarification(
    plan: QueryProcessingResult, question: str, history: Sequence[HistoryMessage],
) -> str | None:
    """A planner may identify missing input, but cannot publish an uncited answer."""
    if plan.external_parts or not plan.include_internal:
        return None
    internal = (plan.major_queries or _INTERNAL_REFERENCE.search(question)
                or _course_codes(question) or _PROGRAM_CONTEXT.search(question) or _COURSE_CONTEXT.search(question))
    if not internal:
        return None
    text = plan.clarification or ""
    if not text.endswith("?"):
        return None
    if history and (_COURSE_FOLLOWUP.search(question) or _LAB_EQUIPMENT_FOLLOWUP.search(question)):
        prior = next((m.content for m in reversed(history) if m.role == "user"), "")
        codes = _course_codes(prior)
        if len(codes) > 1:
            return f"Bạn đang hỏi về học phần nào ({', '.join(codes)})?"
    # Use fixed questions for a missing document selector. Never echo arbitrary
    # model prose (including public claims phrased as a question) into the chat.
    english = plan.answer_language == "en"
    for pattern, vi, en in (
        (r"\b(?:khóa|khoá|cohort)\b", "Bạn muốn tra khóa nào?", "Which cohort do you mean?"),
        (r"\b(?:năm|year)\b", "Bạn muốn xét năm nào?", "Which year do you mean?"),
        (r"\b(?:môn|học phần|course)\b", "Bạn muốn hỏi học phần nào?", "Which course do you mean?"),
        (r"\b(?:ngành|major|program)\b", "Bạn đang hỏi về ngành nào?", "Which major do you mean?"),
        (r"\b(?:tài liệu|document)\b", "Bạn đang hỏi về tài liệu nào?", "Which document do you mean?"),
    ):
        if re.search(pattern, text, re.I):
            return en if english else vi
    return None


def _resolve_major_followup(
    catalog: MajorCatalog, question: str, history: Sequence[HistoryMessage], planned: MajorQuery,
) -> MajorQuery | None:
    current = catalog.named_in(question)
    if not current and re.search(r"\bngành (đó|này|ấy)\b", question, re.I):
        previous = next((m.content for m in reversed(history) if m.role == "user"), "")
        names = catalog.named_in(previous)
        if len(names) > 1 or (names and major_key(names[0]) != major_key(planned.major)):
            return None
    if len(current) == 1 and major_key(current[0]) != major_key(planned.major):
        name = current[0]
        switch = rf"^(?:còn|chuyển sang) ngành {re.escape(major_key(name))}(?!\w)"
        match = re.match(switch, major_key(question))
        if match:
            # Keep the facet from the elliptical question, but search the explicitly named program.
            if major_key(question)[match.end():].strip(" ?.!,") and len(question) <= 2000:
                revised = question
            else:
                revised = re.sub(re.escape(planned.major), lambda _: name, planned.question, flags=re.I)
            return MajorQuery(major=name, question=revised)
    return planned


def _course_codes(text: str) -> tuple[str, ...]:
    matches = _COURSE_CODE.findall(text.upper())
    if _COURSE_CONTEXT.search(text):
        matches.extend(_SHORT_COURSE_CODE.findall(text.upper()))
    return tuple(dict.fromkeys(matches))


def _normalize_question_fragment(text: str) -> str:
    return " ".join(text.casefold().split()).rstrip(" ?.!").removesuffix(" ạ")


def _qualifies_course_code(question: str, fragment: str, codes: tuple[str, ...]) -> bool:
    # The original wording still attaches the clause to its course when the plan paraphrases it.
    if not _COURSE_CONTEXT.search(fragment) or _QUESTION_CONNECTOR.match(fragment):
        return False
    return any(
        re.search(rf"(?<![\w-]){re.escape(code)}\s+{re.escape(fragment)}(?!\w)", question, re.I)
        for code in codes
    )


def _keep_local_course_context(
    plan: QueryProcessingResult, question: str, history: Sequence[HistoryMessage],
) -> QueryProcessingResult:
    """Keep a course ID and an unambiguous reference to it within local evidence."""
    codes = _course_codes(question)
    followup = _COURSE_FOLLOWUP.search(question)
    grounded_question = question if codes else None
    prior_codes = ()
    if not codes and (followup or _LAB_EQUIPMENT_FOLLOWUP.search(question)):
        previous = next((message.content for message in reversed(history) if message.role == "user"), "")
        prior_codes = _course_codes(previous) if followup or _LAB_CONTEXT.search(previous) else ()
        if len(prior_codes) == 1:
            code = prior_codes[0]
            if followup:
                grounded_question = _COURSE_FOLLOWUP.sub(f"học phần {code}", question)
            else:
                grounded_question = f"Trong buổi thực hành của {code}, {question[0].lower()}{question[1:]}"

    internal_text = _normalize_question_fragment(plan.standalone_query or "")
    external = tuple(
        part for part in plan.external_parts
        if not (plan.include_internal and _normalize_question_fragment(part.question) in internal_text)
        and not ((grounded_question is not None or prior_codes) and (
            part.question == question or _course_codes(part.question) or _COURSE_FOLLOWUP.search(part.question)
            or _qualifies_course_code(question, part.question, codes)
        ))
    )
    if len(prior_codes) > 1 and not external:
        return replace(plan, action="clarify", standalone_query=None, search_query=None, scope="answer",
                       clarification=f"Bạn đang hỏi về học phần nào ({', '.join(prior_codes)})?",
                       include_internal=True, major_queries=(), comparison_criteria=(), external_parts=())
    if external and (plan.action == "clarify" or not plan.include_internal):
        direct, delimiter, remaining = question.partition("?")
        if delimiter and codes and codes == _course_codes(direct) and all(
            part.question.casefold() in remaining.casefold() for part in external
        ):
            return replace(plan, action="search", standalone_query=direct + delimiter, search_query=None,
                           clarification=None, include_internal=True, scope="answer", major_queries=(),
                           comparison_criteria=(), external_parts=external)
    if grounded_question is not None and not external and (
        grounded_question != question or not plan.include_internal or plan.action == "clarify"
        or not set(codes).issubset(_course_codes(plan.standalone_query or ""))
    ):
        return replace(plan, action="search", standalone_query=grounded_question, search_query=None,
                       clarification=None, include_internal=True, scope="answer", major_queries=(),
                       comparison_criteria=(), external_parts=())
    if codes and plan.major_queries and not _PROGRAM_CONTEXT.search(question):
        return replace(plan, scope="answer", major_queries=(), comparison_criteria=(), external_parts=external)
    return replace(plan, external_parts=external)


def _recover_mixed_question(plan: QueryProcessingResult, question: str) -> QueryProcessingResult:
    match = _SEPARATE_WEB_QUESTION.fullmatch(question.strip())
    if match is None or not _course_codes(match["internal"]):
        return plan
    public = match["public"].strip()
    if (plan.action == "search" and plan.include_internal and plan.standalone_query
            and set(_course_codes(match["internal"])).issubset(_course_codes(plan.standalone_query))
            and any(part.route == "web" and part.question.casefold() in public.casefold()
                    for part in plan.external_parts)):
        return plan
    if (not 1 <= len(public) <= 1000 or not _PUBLIC_WEATHER.search(public)
            or _INTERNAL_REFERENCE.search(public) or _course_codes(public)):
        return plan
    return replace(plan, action="search", scope="answer", standalone_query=match["internal"],
                   clarification=None, search_query=None, include_internal=True,
                   major_queries=(), comparison_criteria=(), external_parts=(ExternalPart(route="web", question=public),))


def answer_question(
    session: Session,
    question: str,
    top_k: int = 5,
    *,
    history: Sequence[HistoryMessage] = (),
    previous: PreviousAnswer | None = None,
    filters: RetrievalFilters | None = None,
    diagnostics: QuestionDiagnostics | None = None,
    diverse_answers: bool = False,
    web_search_enabled: bool = False,
) -> QuestionAnswer:
    from config import settings

    notify("query")
    # Apply both switches before planning, including requests for more details.
    web_search_enabled = web_search_enabled and getattr(settings, "rag_web_search_enabled", False)
    # Chat history resolves references; it is never evidence for an answer.
    if recall := _PREVIOUS_USER_MESSAGE_QUESTION.fullmatch(" ".join(question.casefold().split()).rstrip(" ?!.")):
        notify("validation")
        return QuestionAnswer(
            no_context_message("en" if recall["en"] else "vi"), [], cited_source_indices=(),
            resolution=Resolution(Outcome.INSUFFICIENT, ("missing_evidence",)),
        )
    started = perf_counter()
    catalog = None
    if _PROGRAM_FACT_REQUEST.search(question) and re.search(r"\b(?:k?\d{2,3}|20\d{2})\b", question, re.I):
        catalog = read_major_catalog(session, filters)
    if language := source_language(question):
        query_result = QueryProcessingResult(
            action="search", standalone_query=question, clarification=None, history_used=bool(history or previous),
            elapsed_ms=(perf_counter() - started) * 1000, answer_language=language, use_previous_sources=True,
        )
    elif catalog and catalog.code_requests(question):
        language = explicit_answer_language(question) or (
            "en" if re.match(r"\s*(?:what|major|program)\b", question, re.I) else "vi"
        )
        query_result = QueryProcessingResult(
            action="search", standalone_query=question, clarification=None, history_used=False,
            elapsed_ms=(perf_counter() - started) * 1000, answer_language=language,
        )
    else:
        plan = (process_query(question, history, web_search_enabled=True) if web_search_enabled
                else process_query(question, history))
        query_result = _recover_mixed_question(plan, question)
        if query_result.use_previous_sources:
            language = source_language(question, planned=True, default=query_result.answer_language)
            reuse = bool((history or previous) and language and not query_result.external_parts
                         and query_result.include_internal
                         and query_result.scope == "answer" and query_result.action == "search")
            query_result = replace(query_result, use_previous_sources=reuse,
                                   answer_language=language if reuse else query_result.answer_language)
    # Parse scope only after normal question processing. A label found in
    # a model rewrite is never authorization to read a different program.
    request = None
    if (not history and not web_search_enabled and not query_result.external_parts
            and not query_result.use_previous_sources and query_result.scope in ("answer", "compare")
            and query_result.answer_language in (None, "vi", "en")
            and needs_curriculum_catalog(question, ())):
        catalog = catalog or read_major_catalog(session, filters)
    if (not query_result.external_parts and not query_result.use_previous_sources
            and query_result.answer_language in (None, "vi")
            and needs_curriculum_catalog(question, history)):
        catalog = catalog or read_major_catalog(session, filters)
        request = curriculum_request(question, history, catalog)
        if request:
            query_result = replace(query_result, action="search", include_internal=True, scope="answer",
                                   clarification=None, standalone_query=question if not request.followup else
                                   f"{history[-2].content} — {request.name} {request.cohort}",
                                   answer_language="vi", history_used=request.followup, major_queries=())
    targeted_local_question = _PROGRAM_FACT_REQUEST.search(question) or (
        _PROGRAM_CONTEXT.search(question) and (
            curriculum_course(question) or wants_course_facts(question) or wants_joint(question) or (
                re.search(r"mục tiêu đào tạo", question, re.I) and re.search(r"chuẩn đầu ra", question, re.I)
            )
        )
    )
    if query_result.action == "clarify" and targeted_local_question:
        catalog = catalog or read_major_catalog(session, filters)
        names = catalog.named_in(question)
        if (len(names) == 1 or catalog.code_requests(question)
                or len(names) > 1 and (wants_course_facts(question) or wants_joint(question))):
            query_result = replace(query_result, action="search", scope="answer", standalone_query=question,
                                   clarification=None, include_internal=True,
                                   major_queries=tuple(MajorQuery(major=name, question=question) for name in names))
    if uses_ollama_embeddings() or uses_openrouter_embeddings():
        query_result = _keep_local_course_context(query_result, question, history)
    execution = current_execution.get()
    if execution is not None and query_result.action == "search":
        if query_result.include_internal:
            execution.planned.add("internal")
        if query_result.external_parts:
            execution.planned.add("web")
    if diagnostics is not None:
        diagnostics.plan = {
            "top_k": top_k, "filters": filters.model_dump(exclude_none=True) if filters else {},
            "action": query_result.action, "scope": query_result.scope,
            "standalone_query": query_result.standalone_query,
            "search_query": query_result.search_query,
            "answer_language": query_result.answer_language,
            "major_queries": [part.model_dump() for part in query_result.major_queries],
            "comparison_criteria": list(query_result.comparison_criteria),
            "include_internal": query_result.include_internal,
            "use_previous_sources": query_result.use_previous_sources,
            "external_parts": [part.model_dump() for part in query_result.external_parts],
        }
    try:
        scoped = None
        if (catalog and not history and not web_search_enabled and not request
                and not query_result.external_parts and not query_result.use_previous_sources
                and query_result.scope in ("answer", "compare") and len(question) <= 2000):
            from rag.curriculum_review import scoped_answer
            scoped = scoped_answer(session, question, query_result, catalog, filters,
                                   top_k, diagnostics, diverse_answers)
        if scoped is not None:
            if execution is not None:
                execution.planned.add("internal")
            answer, sources, resolution = scoped
            citations = cited_source_indices(answer, len(sources))
            if draft := live_draft():
                draft.checked_answer(answer, sources, citations)
            result = QuestionAnswer(
                answer, sources, cited_source_indices=citations, resolution=resolution,
                rewritten_query=query_result.standalone_query, query_processing_elapsed_ms=query_result.elapsed_ms,
            )
        elif query_result.use_previous_sources:
            notify("retrieval")
            mark_executed("internal")
            answer, sources, resolution = answer_sources(
                session, question, previous, query_result.answer_language, filters, top_k,
            )
            citations = cited_source_indices(answer, len(sources))
            if draft := live_draft():
                draft.checked_answer(answer, sources, citations)
            result = QuestionAnswer(
                answer, sources, history_used=query_result.history_used,
                query_processing_action="clarify" if resolution.outcome == Outcome.CLARIFY else "search",
                query_processing_elapsed_ms=query_result.elapsed_ms, cited_source_indices=citations,
                resolution=resolution,
            )
        elif query_result.action == "clarify":
            if query_result.clarification is None:
                raise ValueError("Clarification result is missing clarification text")
            clarification = (query_result.clarification if web_search_enabled
                             else _document_clarification(query_result, question, history))
            if clarification is None:
                result = QuestionAnswer(
                    no_context_message(query_result.answer_language), [], history_used=query_result.history_used,
                    query_processing_elapsed_ms=query_result.elapsed_ms, cited_source_indices=(),
                    resolution=Resolution(Outcome.UNAVAILABLE, ("search_disabled",)),
                )
            else:
                result = _clarification(query_result, clarification)
        elif query_result.external_parts:
            result = _answer_routed(
                session, question, query_result, top_k, history, filters, diagnostics, diverse_answers,
                web_search_enabled=web_search_enabled,
            )
        else:
            result = _answer_internal(
                session, question, query_result, top_k, history, filters, diagnostics, diverse_answers,
                catalog=catalog, curriculum=request,
            )
    except AnswerLanguageError:
        result = QuestionAnswer(
            language_error_message(query_result.answer_language), [],
            history_used=query_result.history_used, query_processing_elapsed_ms=query_result.elapsed_ms,
            rewritten_query=query_result.standalone_query, cited_source_indices=(),
            resolution=Resolution(Outcome.ERROR, ("answer_language_mismatch",)),
        )
    if (not web_search_enabled and catalog and result.resolution
            and result.resolution.outcome == Outcome.INSUFFICIENT and not result.cited_source_indices
            and query_result.answer_language in ("vi", "en")
            and result.answer == no_context_message(query_result.answer_language)):
        from rag.curriculum_review import _limit
        result = replace(result, answer=_limit(question, query_result.answer_language))
    if (scoped is None and not web_search_enabled and not history and catalog and result.resolution
            and result.resolution.outcome == Outcome.PARTIAL and len(catalog.named_in(question)) > 1
            and query_result.answer_language in ("vi", "en")
            and re.search(r"điểm trung bình tích lũy|graduation gpa", question, re.I)
            and re.search(r"tốt nghiệp|graduat", question, re.I)):
        from rag.curriculum_review import _limit
        caution = _limit(question, query_result.answer_language)
        if caution not in result.answer:
            result = replace(result, answer=result.answer + "\n\n" + caution)
    notify("validation")
    return result


def _answer_routed(
    session: Session, question: str, plan: QueryProcessingResult, top_k: int,
    history: Sequence[HistoryMessage], filters: RetrievalFilters | None,
    diagnostics: QuestionDiagnostics | None,
    diverse_answers: bool, *, web_search_enabled: bool,
) -> QuestionAnswer:
    # Public routing is only allowed for verbatim excerpts of the current turn.
    # An internal reference in a purportedly public-only turn stays inside RAG.
    if not plan.include_internal and (
        _INTERNAL_REFERENCE.search(question) or plan.major_queries or plan.scope != "answer"
    ):
        return _answer_internal(session, question, replace(plan, standalone_query=question, search_query=None),
                                top_k, history, filters, diagnostics, diverse_answers)

    internal = None
    sections = []
    outcomes = []
    if plan.include_internal:
        internal = _answer_internal(session, question, plan, top_k, history, filters, diagnostics, diverse_answers)
        if not _no_information(internal.resolution):
            sections.append(f"**Tài liệu nội bộ VLU**\n\n{internal.answer}")
        if internal.resolution is not None:
            outcomes.append(internal.resolution)
    base = internal or QuestionAnswer("", [], history_used=plan.history_used,
                                      query_processing_elapsed_ms=plan.elapsed_ms, cited_source_indices=())
    public_answer = None
    pending_web_question = None
    for part in plan.external_parts:
        check_connected()
        # Check permission before matching the excerpt or requesting a location.
        if not web_search_enabled or part.route != "web":
            outcomes.append(Resolution(Outcome.UNAVAILABLE, ("search_disabled",)))
            continue
        if draft := live_draft():
            draft.keep_sections(sections)
        match = re.search(re.escape(part.question), question, re.I)
        excerpt = match.group() if match else None
        search_question = excerpt
        if excerpt and part.use_web_context:
            last = history[-1] if history else None
            pending = last.pending_web_question if last and last.role == "assistant" else None
            search_question = f"{pending}\nChi tiết người dùng vừa xác nhận: {excerpt}" if pending else None
        if search_question is not None and (
            _INTERNAL_REFERENCE.search(search_question) or _course_codes(search_question) or len(search_question) > 2000
        ):
            search_question = None
        if part.clarification or search_question is None:
            answer = part.clarification if search_question is not None else _EXTERNAL_CLARIFICATION
            try:
                cited_source_indices(answer, 0)
            except ValueError:
                answer = _EXTERNAL_CLARIFICATION
            if internal is None:
                return _clarification(plan, answer, pending_web_question=search_question)
            pending_web_question = search_question
            label = "Cần làm rõ"
            resolution = Resolution(Outcome.CLARIFY, ("missing_input",))
        else:
            public_answer, resolution = web_answer(
                search_question, diverse_answers=diverse_answers, answer_language=plan.answer_language,
            )
            if public_answer is not None:
                if draft:
                    draft.update(answer="\n\n".join(sections), web_answer=public_answer.model_dump())
                outcomes.append(resolution)
                continue
            label, answer = WEB_ANSWER_LABEL, WEB_UNAVAILABLE
        if not _no_information(resolution):
            sections.append(f"**{label}**\n\n{answer}")
        outcomes.append(resolution)
    if not sections and public_answer is None:
        sections.append(no_context_message(plan.answer_language))
    merged = combine_resolutions(outcomes) if internal is None or internal.resolution is not None else None
    return replace(
        base, answer="\n\n".join(sections), resolution=merged,
        web_answer=public_answer, pending_web_question=pending_web_question,
    )


def _answer_internal(
    session: Session, question: str, query_result: QueryProcessingResult, top_k: int,
    history: Sequence[HistoryMessage], filters: RetrievalFilters | None,
    diagnostics: QuestionDiagnostics | None,
    diverse_answers: bool, *, catalog: MajorCatalog | None = None, curriculum=None,
) -> QuestionAnswer:
    from config import settings

    standalone = query_result.standalone_query
    if standalone is None:
        raise ValueError("Search result is missing a standalone query")

    config = {"callbacks": [LangChainTraceHandler()]} if getattr(settings, "rag_trace_enabled", False) else None
    parts = query_result.major_queries
    codes = []
    series = ()
    totals = False
    field_pattern = None
    if (len(question) <= 2000 and not curriculum and not query_result.external_parts and catalog and
            query_result.scope in ("answer", "compare")):
        totals = (query_result.answer_language in (None, "vi") and wants_program_totals(question, catalog))
        if totals or (query_result.scope == "compare" and len(parts) >= 2):
            series = series_queries(catalog, parts, question)
        if series:
            parts = series
        elif totals and len(names := catalog.named_in(question)) >= 2:
            parts = tuple(MajorQuery(major=name, question=question) for name in names)
    if query_result.scope in ("answer", "compare") and (
        parts or (_PROGRAM_CONTEXT.search(question) and (
            curriculum_course(question) or curriculum_course(standalone)
            or wants_course_facts(question) or wants_joint(question)))
        or _PROGRAM_FACT_REQUEST.search(question)
    ):
        catalog = catalog or read_major_catalog(session, filters)
        if query_result.answer_language in (None, "vi", "en", "ja"):
            codes = catalog.code_requests(question)
        if codes:
            # Preserve the order and cohorts even if the planner merged or
            # reordered the two subjects, or included Kxx in a major name.
            parts = tuple(MajorQuery(major=name, question=f"Mã ngành {name} {cohort.upper()}?")
                          for name, cohort in codes)
        elif not parts:
            names = catalog.named_in(question) or catalog.named_in(query_result.search_query or standalone)
            if ((len(names) == 1 and query_result.scope == "answer")
                    or wants_course_facts(question) or wants_joint(question)):
                parts = tuple(MajorQuery(major=name, question=standalone, search_question=query_result.search_query)
                              for name in names)
        elif len(parts) == 1 and major_key(parts[0].major) not in catalog.majors:
            part = parts[0]
            names = catalog.named_in(question) or catalog.named_in(
                f"{part.major} {part.search_question or ''} {part.question} {standalone}"
            )
            if len(names) == 1:
                parts = (part.model_copy(update={"major": names[0]}),)
        if not codes:
            parts = normalize_parts(catalog, parts, question)
        if diagnostics is not None:
            diagnostics.plan["major_queries"] = [part.model_dump() for part in parts]
    structured = False
    if curriculum:
        notify("retrieval")
        mark_executed("internal")
        if diagnostics is not None:
            diagnostics.plan["curriculum_topic"] = curriculum.topic
        answer, sources, resolution = curriculum_evidence(
            session, curriculum, catalog, filters, top_k, query_result.search_query or standalone, diagnostics,
        )
        if resolution.outcome == Outcome.CLARIFY:
            return _clarification(query_result, answer)
        structured = True
    elif query_result.scope == "inventory" or parts:
        if len(parts) > top_k:
            return _clarification(query_result, f"Bạn muốn ưu tiên tối đa {top_k} ngành nào trong lượt này?")
        if not series and len(set(codes) if codes else {major_key(part.major) for part in parts}) != len(parts):
            return _clarification(query_result, "Which programs do you mean?" if query_result.answer_language == "en"
                                  else "Bạn muốn hỏi về những ngành nào?")
        notify("retrieval")
        mark_executed("internal")
        inventory = diagnostics.inventory if diagnostics is not None and query_result.scope == "inventory" else None
        catalog = catalog or read_major_catalog(session, filters, inventory=inventory)
        if query_result.scope == "inventory":
            structured = True
            answer, sources = catalog.inventory_answer()
            if catalog.incomplete:
                resolution = Resolution(Outcome.PARTIAL if catalog.majors else Outcome.INSUFFICIENT,
                                        ("unidentified_document",))
            elif not catalog.majors:
                resolution = Resolution(Outcome.INSUFFICIENT, ("no_active_documents",))
            else:
                resolution = Resolution(Outcome.ANSWERED)
        elif codes:
            structured = True
            field_pattern = PROGRAM_CODE_FIELD
            answer, sources, resolution = answer_cohort_codes(
                session, catalog, codes, query_result.answer_language, filters, top_k,
            )
        else:
            if history and len(parts) == 1:
                focus = _resolve_major_followup(catalog, question, history, parts[0])
                if focus is None:
                    return _clarification(query_result, "Bạn muốn hỏi về ngành nào trong các ngành vừa nêu?")
                if focus != parts[0]:
                    parts = (focus,)
                    standalone = f"{focus.major} — {focus.question}"
            joint = len(parts) > 1 and wants_joint(question)
            language = query_result.answer_language
            scope_question = followup_context(catalog, parts, question, history)
            compare_totals = totals and len(parts) > 1
            scope = bind_programs(session, catalog, parts, scope_question, filters,
                                  collect=compare_totals or joint or wants_course_facts(question))
            if scope is None:
                return _clarification(query_result, "Which cohort belongs to each major?" if language == "en"
                                      else "Bạn muốn tra khóa nào cho từng ngành?")
            if diagnostics is not None:
                diagnostics.plan["major_queries"] = [part.model_dump() for part in scope.parts]
            if compare_totals:
                direct = compare_program_totals(scope, top_k)
                field_pattern = TOTAL_FIELD
            else:
                direct = answer_courses(scope, catalog, question, language, top_k)
            structured = direct is not None
            if direct and direct[2].outcome == Outcome.CLARIFY:
                return _clarification(query_result, direct[0])
            if joint and direct is None:
                direct = answer_joint(session, scope, question, language, top_k, filters, config,
                                      diverse_answers, diagnostics)
            if direct is not None:
                answer, sources, resolution = direct
            else:
                criteria = query_result.comparison_criteria or ("Thông tin theo yêu cầu",)
                answer, documents, resolution = answer_by_major(
                    session, scope.catalog, scope.parts, criteria=criteria if query_result.scope == "compare" else (),
                    top_k=top_k, filters=filters, config=config, diagnostics=diagnostics,
                    answer_language=language, diverse_answers=diverse_answers, original_question=question,
                )
                sources = as_sources(documents)
    else:
        mark_executed("internal")
        pipeline = build_rag_pipeline(
            session, top_k=top_k, **({"filters": filters} if filters is not None else {})
        )
        search_query = query_result.search_query or standalone
        pipeline_input = {"question": standalone}
        if diverse_answers:
            pipeline_input["diverse_answers"] = True
        if query_result.search_query:
            pipeline_input["search_query"] = search_query
        if query_result.answer_language is not None:
            pipeline_input["answer_language"] = query_result.answer_language
        with observe_search(diagnostics, None, None, standalone, search_query,
                            candidate_limit=top_k, context_budget=top_k) as observation:
            result = pipeline.invoke(pipeline_input, **({"config": config} if config else {}))
            if observation is not None:
                observation.record_selection({doc.metadata["chunk_id"]: i for i, doc in enumerate(result["documents"], 1)})
        answer = result["answer"]
        sources = as_sources(result["documents"])
        resolution = result.get("resolution")
    if structured and sources and not _no_information(resolution):
        # An LLM rewrite may cover just one of several explicitly requested
        # subjects. Keep the full turn for the structured facts it selected.
        fact_question = standalone if query_result.history_used or query_result.external_parts else question
        if curriculum is None:
            sources = retrieve_facts(session, fact_question, sources, filters,
                                     top_k, diagnostics, field_pattern=field_pattern)
        answer, resolution = generate_verified(
            fact_question, answer, sources, resolution, query_result.answer_language, diverse_answers, config,
        )
    if _no_information(resolution):
        answer = no_context_message(query_result.answer_language)
    answer = strip_unverified_citation_locations(answer)
    citations = cited_source_indices(answer, len(sources))
    if not citations:
        answer = no_context_message(query_result.answer_language)
        if resolution and resolution.outcome in (Outcome.ANSWERED, Outcome.PARTIAL):
            # The generation claimed coverage but failed the evidence contract.
            resolution = Resolution(Outcome.ERROR, ("unverified_answer",))
    if draft := live_draft():
        draft.checked_answer(answer, sources, citations)
    return QuestionAnswer(
        answer=answer, sources=sources, history_used=query_result.history_used,
        query_processing_elapsed_ms=query_result.elapsed_ms, rewritten_query=standalone,
        cited_source_indices=citations,
        resolution=resolution,
    )
