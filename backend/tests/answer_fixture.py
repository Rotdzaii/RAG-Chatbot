"""Deterministic chat model stub for the grounded-answer schema."""

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda


def index_test_uploads(session, _context, _instances):
    """Give synthetic file fixtures the version link normally created on upload."""
    from hashlib import sha256
    from rag.models import Document, SourceFileVersion

    for document in list(session.new):
        if (not isinstance(document, Document) or document.source_type == "url" or document.source_url
                or document.content_hash or document.file_versions or not document.chunks):
            continue
        content = "\n".join(chunk.content for chunk in document.chunks).encode()
        document.content_hash = sha256(content).hexdigest()
        version = SourceFileVersion(
            content_hash=document.content_hash, byte_size=len(content), mime_type=document.mime_type,
        )
        document.file_versions.append(version)
        for chunk in document.chunks:
            chunk.source_file_version = version


def comparison_column(cells):
    from rag.langchain_pipeline import ComparisonColumn, GroundedAnswer

    return ComparisonColumn(cells=[
        cell if isinstance(cell, GroundedAnswer) else GroundedAnswer(
            outcome="answered" if cell is not None else "insufficient_evidence", answer=cell or ""
        )
        for cell in cells
    ])


class GroundedModelStub(RunnableLambda):
    def with_structured_output(self, schema, *, method):
        from rag.langchain_pipeline import GroundedAnswer, EvidenceReview

        if schema is EvidenceReview and method == "json_schema":
            import json

            def review(prompt):
                payload = json.loads(prompt.to_messages()[-1].content)
                return EvidenceReview(verdicts=[
                    {"id": item["id"], "supported": any(
                        item["claim"].casefold() in payload["sources"][str(n)].casefold() for n in item["evidence"]
                    )} for item in payload["claims"]
                ])
            return RunnableLambda(review)

        if schema is not GroundedAnswer or method != "json_schema":
            raise AssertionError("Unexpected test model schema")

        def respond(prompt):
            result = self.func(prompt)
            if isinstance(result, GroundedAnswer):
                return result
            answer = result.content if isinstance(result, AIMessage) else result
            return GroundedAnswer(outcome="answered", answer=answer)

        return RunnableLambda(respond)


def render_fields(prompt):
    """Offline LLM double. Decode the actual prompt, never a test question or document ID."""
    import json
    fields = json.loads(prompt.to_messages()[-1].content.rsplit("Verified fields (JSON):\n", 1)[1].split("\n", 1)[0])
    if isinstance(fields, dict):
        kind, n = fields["kind"], fields["total"]
        refs = "".join(f"[{i}]" for i in fields["references"])
        span = f"từ {kind} 1 đến {kind} {n}" if n > 1 else f"{kind} 1"
        return f"Có **{n} chuẩn đầu ra**, {span} {refs}."
    if isinstance(fields[0], dict):
        return "\n".join(f'- “{v["value"]}” [{v["reference"]}]' for v in fields)
    return "\n\n".join(fields).replace("]\n\n- ", "]\n- ")
