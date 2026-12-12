"""Grade real RAG responses in a read-only staging DB and optionally report a PR status."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
import unicodedata
from urllib.parse import urlsplit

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
    cited = [result.sources[index - 1] for index in (result.cited_source_indices or ())]
    if answer_language != case["language"]:
        failures.append("language_plan")
    if actual_language != case["language"]:
        failures.append("language_answer")
    if outcome not in case["outcomes"]:
        failures.append("outcome")
    if case.get("uncited"):
        if cited:
            failures.append("unexpected_citation")
    elif not cited or any(sources_by_id.get(str(source.document_id)) != case["source"] for source in cited):
        failures.append("wrong_or_missing_citation")

    for criterion in case["criteria"]:
        label = criterion["id"]
        if not matches(criterion["answer"], prose):
            failures.append(f"answer:{label}")
        if "pages" in criterion and not any(
            sources_by_id.get(str(source.document_id)) == case["source"]
            and source.page_start is not None
            and any(source.page_start <= page <= (source.page_end or source.page_start)
                    for page in criterion["pages"])
            and matches(criterion["evidence"], normal(source.content))
            for source in cited
        ):
            failures.append(f"citation:{label}")

    if case.get("require_quote"):
        quotes = re.findall(r"""“([^”]+)”|"([^"]+)"|«([^»]+)»|(?m:^[ \t]*>[ \t]*([^\n]+))""", result.answer)
        if not any(
            len(quote := normal("".join(groups)).rstrip(".…").rstrip()) >= 18
            and any(quote.casefold() in normal(source.content).casefold() for source in cited)
            for groups in quotes
        ):
            failures.append("missing_verbatim_quote")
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


def evaluate(rubric, report):
    sys.path.insert(0, str(ROOT / "backend"))
    from sqlalchemy import select, text
    from config import settings
    from database import SessionLocal
    from rag.answer_language import detect_language
    from rag.index_provenance import current_embedding_profile
    from rag.models import Document
    from rag.qa import answer_question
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
        for case in rubric["cases"]:
            diagnostics = QuestionDiagnostics()
            try:
                with session.begin_nested():
                    result = answer_question(session, case["question"], diagnostics=diagnostics)
                graded = grade(case, result, diagnostics.plan.get("answer_language"), source_by_id, detect_language)
            except Exception as exc:
                graded = {"id": case["id"], "failure_reasons": [type(exc).__name__]}
            report["cases"].append(graded)
            print(f"{case['id']}: {', '.join(graded['failure_reasons']) or 'passed'}", flush=True)
    return bool(report["cases"]) and all(not case["failure_reasons"] for case in report["cases"])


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
            publish(args.publish_pr, commits, succeeded, len(report["cases"]), len(rubric["cases"]))
        except (ValueError, subprocess.CalledProcessError):
            print("GitHub staging status could not be published", file=sys.stderr)
            return 1
    if "error_type" in report:
        print(f"Staging failed to start: {report['error_type']}", file=sys.stderr)
    if "missing_documents" in report:
        print(f"Missing active staging sources: {', '.join(report['missing_documents'])}", file=sys.stderr)
    return 0 if succeeded else 1


if __name__ == "__main__":
    raise SystemExit(main())
