"""Grade real RAG responses in a read-only staging DB and optionally report a PR status."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
import unicodedata
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy.engine import make_url

from rag_baseline import write_run_output


ROOT = Path(__file__).resolve().parents[1]
RUBRIC = ROOT / "evals" / "smoke" / "rag-regression.json"
REPO = "Rotdzaii/RAG-Chatbot"
CONTEXT = "RAG live staging"


def normal(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).split())


def matches(pattern: str, value: str) -> bool:
    return re.search(pattern, value, re.I) is not None


def grade(case, result, answer_language, sources_by_id, detect_language):
    failures = []
    prose = normal(result.answer)
    actual_language = detect_language(prose)
    outcome = result.resolution.outcome.value if result.resolution else None
    references = {index: result.sources[index - 1] for index in (result.cited_source_indices or ())}
    cited = list(references.values())
    if answer_language != case["language"]:
        failures.append("language_plan")
    if actual_language != case["language"]:
        failures.append("language_answer")
    if outcome not in case["outcomes"]:
        failures.append("outcome")
    required_sources = {criterion.get("source", case.get("source")) for criterion in case["criteria"]}
    if case.get("uncited"):
        if cited:
            failures.append("unexpected_citation")
    elif not cited or None in required_sources or {
        sources_by_id.get(str(source.document_id)) for source in cited
    } != required_sources:
        failures.append("wrong_or_missing_citation")

    matches_in_answer = list(re.finditer(r"(?m)^>\s*“([^”\n]+)”\s*\[(\d+)\]", result.answer))
    excerpts = {int(m[2]): normal(m[1]) for m in matches_in_answer}
    for criterion in case["criteria"]:
        label = criterion["id"]
        if not matches(criterion["answer"], prose):
            failures.append(f"answer:{label}")
        if "pages" in criterion and not any(
            sources_by_id.get(str(source.document_id)) == criterion.get("source", case.get("source"))
            and ("citation" not in criterion or position == ref == criterion["citation"])
            and source.page_start is not None
            and any(source.page_start <= page <= (source.page_end or source.page_start)
                    for page in criterion["pages"])
            and matches(criterion["evidence"], normal(source.content))
            and ("quote_evidence" not in criterion or matches(criterion["quote_evidence"], excerpts.get(ref, "")))
            for position, (ref, source) in enumerate(references.items(), 1)
        ):
            failures.append(f"citation:{label}")

    if case.get("require_quote"):
        quotes = ["".join(groups) for groups in re.findall(r"""“([^”]+)”|"([^"]+)"|«([^»]+)»""", result.answer)]
        quotes.extend(re.findall(r"(?m)^[ \t]*>[ \t]*([^\n]+)", result.answer))
        if not any(
            len(quote := normal(raw_quote).rstrip(".…").rstrip()) >= 18
            and any(quote.casefold() in normal(source.content).casefold() for source in cited)
            for raw_quote in quotes
        ):
            failures.append("missing_verbatim_quote")
    if case.get("require_source_quotes"):
        quoted = set()
        detailed_refs = set()
        for match in matches_in_answer:
            quote, ref = match.groups()
            number = int(ref)
            if number not in references:
                failures.append("unknown_quote_reference")
                continue
            source = references[number]
            if len(normal(quote)) < 18 or normal(quote) not in normal(source.content):
                failures.append("quote_source_mismatch")
            else:
                quoted.add(sources_by_id.get(str(source.document_id)))
                if case.get("require_source_details"):
                    filename = getattr(source, "filename", None) or source.document.filename
                    expected = f"\x60{filename}\x60 · trang {source.page_start}"
                    if source.page_start and result.answer[:match.start()].rstrip().endswith(expected):
                        detailed_refs.add(number)
        if case.get("require_source_details") and detailed_refs != set(references):
            failures.append("missing_or_wrong_quote_location")
        if quoted != required_sources:
            failures.append("missing_program_quote")
    if case.get("forbid") and matches(case["forbid"], prose):
        failures.append("forbidden_claim")

    return {
        "id": case["id"],
        "outcome": outcome,
        "language": actual_language,
        "failure_reasons": failures,
        "citations": [{"source": sources_by_id.get(str(source.document_id)),
                       "page_start": source.page_start, "page_end": source.page_end} for source in cited],
    }


def grade_claim_probes(case, result):
    """Test the reviewer on deliberately altered claims using the actual retrieved evidence."""
    from rag.claim_checks import claims_supported
    from rag.langchain_pipeline import review_claims

    sources = {i: result.sources[i - 1].content for i in result.cited_source_indices}
    probes = case["claim_probes"]
    claims = [item["claim"] for item in probes]
    reviewed = review_claims(claims, sources, None)
    return [f"claim_probe:{i}" for i, item in enumerate(probes)
            if (claims_supported(item["claim"], sources) and reviewed[i]) != item["expect"]]


def check_reuse(case, previous, current, result):
    """Require identical persisted evidence, even for two chunks on the same page."""
    if "reuse" not in case:
        return
    expected = [previous[n] for n in case["reuse"]]
    if list(current) != list(range(1, len(expected) + 1)) or list(current.values()) != expected:
        result["failure_reasons"].append("changed_previous_evidence")


def evaluate(rubric, report):
    sys.path.insert(0, str(ROOT / "backend"))
    from sqlalchemy import select, text
    from config import settings
    from database import SessionLocal
    from rag.answer_language import detect_language
    from rag.index_provenance import current_embedding_profile
    from rag.models import Document
    from rag.source_health import index_health
    from rag.qa import answer_question
    from rag.query_contract import HistoryMessage, PreviousAnswer, SourcePointer
    from rag.qa_diagnostics import QuestionDiagnostics

    target = make_url(settings.database_url)
    runtime = settings.rag_runtime
    local_staging = (
        runtime == "local" and target.host in {"127.0.0.1", "localhost", "::1"}
        and target.database == "rag_regression_staging"
    )
    if runtime != "staging" and not local_staging:
        raise ValueError("A separate staging database is required")
    profile = current_embedding_profile()
    report.update(environment="local-staging" if local_staging else "staging",
                  models={"query": settings.rag_query_model, "generation": settings.rag_generation_model,
                          "embedding_profile": profile})

    with SessionLocal() as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        hashes = {value: name for name, value in rubric["sources"].items()}
        documents = session.execute(
            select(Document.id, Document.content_hash).where(
                Document.is_active.is_(True), Document.mime_type == "application/pdf",
                Document.content_hash.in_(hashes), Document.embedding_profile == profile,
            )
        )
        source_by_id = {str(row.id): hashes[row.content_hash] for row in documents}
        if set(source_by_id.values()) != set(hashes.values()):
            absent = set(hashes.values()) - set(source_by_id.values())
            report["missing_documents"] = sorted(absent)
            return False
        # Limit the live run to the approved, complete corpus before any model call.
        health = index_health(session)
        if health["active"] != len(hashes) or health["warnings"]:
            report["index_issues"] = sorted({issue for item in health["warnings"] for issue in item["issues"]})
            if health["active"] != len(hashes):
                report["index_issues"].append("unexpected_documents")
            return False
        turns = {}
        for case in rubric["cases"]:
            diagnostics = QuestionDiagnostics()
            try:
                history, previous = turns[case["after"]] if case.get("after") else ([], None)
                with session.begin_nested():
                    result = answer_question(session, case["question"], diagnostics=diagnostics,
                                             history=history, previous=previous)
                graded = grade(case, result, diagnostics.plan.get("answer_language"), source_by_id, detect_language)
                pointers = {n: SourcePointer(citation=n, chunk_id=c.chunk_id, document_id=c.document_id,
                                             source_file_version_id=c.source_file_version_id)
                            for n in result.cited_source_indices or () for c in [result.sources[n - 1]]}
                if case.get("after"):
                    before = {p.citation: p.model_dump(exclude={"citation"}) for p in previous.sources}
                    check_reuse(case, before, {n: p.model_dump(exclude={"citation"}) for n, p in pointers.items()}, graded)
                turns[case["id"]] = (
                    [*history, HistoryMessage("user", case["question"]), HistoryMessage("assistant", result.answer)],
                    PreviousAnswer(result.answer, tuple(pointers.values())),
                )
                if case.get("claim_probes") and not graded["failure_reasons"]:
                    graded["failure_reasons"].extend(grade_claim_probes(case, result))
                    graded["claim_probes"] = len(case["claim_probes"])
            except Exception as exc:
                graded = {"id": case["id"], "failure_reasons": [type(exc).__name__]}
            report["cases"].append(graded)
            print(f"{case['id']}: {', '.join(graded['failure_reasons']) or 'passed'}", flush=True)
    report["sse_cases"] = evaluate_sse([case for case in rubric["cases"] if case.get("sse")],
                                       source_by_id, detect_language)
    return all(not case["failure_reasons"] for case in (*report["cases"], *report["sse_cases"]))


def evaluate_sse(cases, source_by_id, detect_language):
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from sqlalchemy import delete, select
    from auth import AuthenticatedUser, get_authenticated_user
    from config import settings
    from database import SessionLocal
    from main import app
    from rag.models import Chunk, Conversation, QuestionDraft, QuestionTurn

    user = AuthenticatedUser(uuid4())
    turns = {}
    results = []
    try:
        with patch.dict(app.dependency_overrides, {get_authenticated_user: lambda: user}), (
            patch.object(settings, "admin_user_id", settings.admin_user_id or uuid4())
        ), TestClient(app) as client:
            for case in cases:
                request_id = uuid4()
                result = {"id": case["id"], "failure_reasons": ["missing_sse_result"]}
                try:
                    request = {"question": case["question"], "request_id": str(request_id)}
                    parent = case.get("after") or case.get("sse_after")
                    if parent:
                        request["conversation_id"], previous = turns.pop(parent)
                    response = client.post("/questions/stream", json=request)
                    frames = [json.loads(line[6:]) for line in response.text.splitlines()
                              if line.startswith("data: ")]
                    final = next((frame["response"] for frame in reversed(frames) if "response" in frame), None)
                    if response.status_code == 200 and final:
                        if parent and request["conversation_id"] != final["conversation_id"]:
                            raise ValueError("Follow-up switched conversations")
                        current = {item["citation"]: (item["document_id"], item["chunk_id"],
                                                      item.get("source_file_version_id"))
                                   for item in final["sources"]}
                        turns[case["id"]] = final["conversation_id"], current
                        with SessionLocal() as session:
                            outcome = session.scalar(select(QuestionTurn.outcome).where(
                                QuestionTurn.user_id == user.id, QuestionTurn.request_id == request_id,
                            ))
                            chunks = [session.get(Chunk, UUID(item["chunk_id"])) for item in final["sources"]]
                            if any(chunk is None for chunk in chunks):
                                raise ValueError("Cited chunk is missing")
                            # The stream omits uncited sources but retains their original block numbers.
                            refs = tuple(item["citation"] for item in final["sources"])
                            if len(set(refs)) != len(refs) or any(n < 1 or n > 20 for n in refs):
                                raise ValueError("Invalid stream citation numbers")
                            numbered = [None] * max(refs, default=0)
                            for n, chunk in zip(refs, chunks):
                                numbered[n - 1] = chunk
                            answer = SimpleNamespace(
                                answer=final["answer"],
                                resolution=SimpleNamespace(outcome=SimpleNamespace(value=outcome)),
                                sources=numbered, cited_source_indices=refs,
                            )
                            result = grade(case, answer, case["language"], source_by_id, detect_language)
                            if parent:
                                check_reuse(case, previous, current, result)
                        if any(
                            detect_language(snapshot.get("answer", "")) not in (None, case["language"])
                            for frame in frames for snapshot in (frame.get("snapshot", frame),)
                            if not frame.get("response")
                        ):
                            result["failure_reasons"].append("sse_draft_language")
                except Exception as exc:
                    result = {"id": case["id"], "failure_reasons": [type(exc).__name__]}
                results.append(result)
                print(f"SSE {case['id']}: {', '.join(result['failure_reasons']) or 'passed'}", flush=True)
    finally:
        with SessionLocal.begin() as session:
            for model in (QuestionDraft, QuestionTurn, Conversation):
                session.execute(delete(model).where(model.user_id == user.id))
    return results


def command(*args) -> str:
    return subprocess.check_output(args, cwd=ROOT, text=True, encoding="utf-8").strip()


def pr_commits(pr):
    origin = command("git", "remote", "get-url", "origin")
    if urlsplit(origin).hostname != "github.com" or urlsplit(origin).path.removesuffix(".git").strip("/") != REPO:
        raise ValueError("Expected the RAG-Chatbot GitHub origin")
    if command("git", "status", "--porcelain"):
        raise ValueError("Commit these changes before publishing a staging result")
    pull = json.loads(command("gh", "api", f"repos/{REPO}/pulls/{pr}"))
    head = command("git", "rev-parse", "HEAD")
    if (pull["state"] != "open" or pull["base"]["ref"] != "develop"
            or pull["head"]["sha"] != head or pull["head"]["repo"]["full_name"] != REPO):
        raise ValueError("Check out the current head of an open PR in this repo targeting develop")
    command("git", "fetch", "--no-tags", "origin", f"refs/pull/{pr}/merge")
    candidate = command("git", "rev-parse", "FETCH_HEAD")
    if command("git", "rev-parse", f"{candidate}^2") != head or (
        command("git", "rev-parse", f"{candidate}^1") != pull["base"]["sha"]
        or command("git", "rev-parse", f"{candidate}^{{tree}}") != command("git", "rev-parse", "HEAD^{tree}")
    ):
        raise ValueError("Update the PR from develop and rerun against the current merge candidate")
    return head, candidate


def publish(pr, commits, succeeded, case_count, total):
    state = "success" if succeeded else "failure"
    description = f"RAG staging passed {total}/{total}" if succeeded else f"RAG staging failed ({case_count}/{total} attempted)"
    for sha in commits:
        command("gh", "api", "--method", "POST", f"repos/{REPO}/statuses/{sha}",
                "-f", f"state={state}", "-f", f"context={CONTEXT}", "-f", f"description={description}",
                "-f", f"target_url=https://github.com/{REPO}/pull/{pr}", "--jq", ".state")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--publish-pr", type=int)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Output already exists")
    rubric_bytes = RUBRIC.read_bytes()
    rubric = json.loads(rubric_bytes)
    if not rubric["cases"]:
        parser.error("No mandatory cases")
    try:
        commits = pr_commits(args.publish_pr) if args.publish_pr else ()
    except (ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc) if isinstance(exc, ValueError) else "Could not verify the GitHub PR candidate")
    report = {"commit": command("git", "rev-parse", "HEAD"),
              "rubric_sha256": sha256(rubric_bytes).hexdigest(), "cases": []}
    try:
        succeeded = evaluate(rubric, report)
    except Exception as exc:
        report["error_type"] = type(exc).__name__
        succeeded = False
    report["passed"] = succeeded
    write_run_output(report, args.output)
    if args.publish_pr:
        try:
            if commits != pr_commits(args.publish_pr):
                raise ValueError("PR candidate changed during the run")
            total = sum(1 + bool(case.get("sse")) for case in rubric["cases"])
            attempted = len(report["cases"]) + len(report.get("sse_cases", ()))
            publish(args.publish_pr, commits, succeeded, attempted, total)
        except (ValueError, subprocess.CalledProcessError):
            print("GitHub staging status could not be published", file=sys.stderr)
            return 1
    if "error_type" in report:
        print(f"Staging failed to start: {report['error_type']}", file=sys.stderr)
    if "missing_documents" in report:
        print(f"Missing active staging sources: {', '.join(report['missing_documents'])}", file=sys.stderr)
    if "index_issues" in report:
        print(f"Staging index failed checks: {', '.join(report['index_issues'])}", file=sys.stderr)
    return 0 if succeeded else 1


if __name__ == "__main__":
    raise SystemExit(main())
