from __future__ import annotations

import sys
from dataclasses import replace
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from langchain_core.messages import AIMessage
from answer_fixture import GroundedModelStub
from ollama import ResponseError
from sqlalchemy.orm import Session


fake_config = ModuleType("config")
fake_config.settings = SimpleNamespace(
    database_url="postgresql+psycopg://user:password@localhost/test"
)
sys.modules.setdefault("config", fake_config)

from rag.langchain_pipeline import (  # noqa: E402
    MODEL,
    NO_CONTEXT_MESSAGE,
    _get_chat_model,
    build_rag_pipeline,
)
from rag.provider_errors import ProviderCallError  # noqa: E402
from rag.retrieval import RetrievedChunk  # noqa: E402


def retrieved_chunk(filename: str, index: int, content: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid4(),
        document_id=uuid4(),
        filename=filename,
        chunk_index=index,
        content=content,
        cosine_distance=0.1,
    )


class LangChainPipelineTests(unittest.TestCase):
    def test_retrieves_once_and_generates_from_ordered_context(self) -> None:
        session = Mock(spec=Session)
        chunks = [
            replace(retrieved_chunk("first.pdf", 3, "First context."), page_start=2, page_end=3),
            retrieved_chunk("second.txt", 8, "Second context."),
        ]
        captured_prompts: list[object] = []

        def respond(prompt: object) -> AIMessage:
            captured_prompts.append(prompt)
            return AIMessage(content="  Grounded answer [1] [2]  ")

        model = GroundedModelStub(respond)
        with (
            patch(
                "rag.langchain_retriever.retrieve_chunks", return_value=chunks
            ) as retrieve,
            patch(
                "rag.langchain_pipeline._get_chat_model", return_value=model
            ) as get_model,
        ):
            result = build_rag_pipeline(session, top_k=2).invoke(
                {"question": "What are the requirements?"}
            )

        retrieve.assert_called_once_with(
            session, "What are the requirements?", top_k=2
        )
        get_model.assert_called_once_with(False)
        self.assertEqual(result["answer"], "Grounded answer [1] [2]")
        self.assertEqual(
            [document.page_content for document in result["documents"]],
            ["First context.", "Second context."],
        )

        messages = captured_prompts[0].to_messages()
        rendered_prompt = "\n".join(str(message.content) for message in messages)
        first_position = rendered_prompt.index("[1]\nFilename: first.pdf")
        second_position = rendered_prompt.index("[2]\nFilename: second.txt")
        self.assertLess(first_position, second_position)
        self.assertIn("Chunk index: 3", rendered_prompt)
        self.assertIn("Source pages: 2–3", rendered_prompt)
        self.assertIn("Numeric source line", rendered_prompt)
        self.assertIn("First context.", rendered_prompt)
        self.assertIn("Chunk index: 8", rendered_prompt)
        self.assertIn("Second context.", rendered_prompt)
        self.assertIn("Question:\nWhat are the requirements?", rendered_prompt)

    def test_wrapped_course_fact_must_pass_both_numeric_and_semantic_checks(self) -> None:
        source = "Học phần NET-214 thuộc ngành Kỹ thuật phần\nmềm và được xếp vào học kỳ 4."
        chunk = retrieved_chunk("course.pdf", 0, source)
        correct = "Học phần NET-214 được xếp vào học kỳ 4 [1]."
        for draft, verdict, expected, reviews in (
            (correct, True, correct, 1),
            (correct.replace("kỳ 4", "kỳ 7"), True, NO_CONTEXT_MESSAGE, 0),
            (correct.replace(" [1]", " và được miễn học phí [1]"), False, NO_CONTEXT_MESSAGE, 1),
        ):
            with (
                self.subTest(draft=draft),
                patch("rag.langchain_retriever.retrieve_chunks", return_value=[chunk]),
                patch("rag.langchain_pipeline._get_chat_model", return_value=GroundedModelStub(lambda _: draft)),
                patch("rag.langchain_pipeline.review_claims", return_value=[verdict]) as review,
            ):
                result = build_rag_pipeline(Mock(spec=Session)).invoke({"question": "NET-214 học kỳ nào?"})
                self.assertEqual(result["answer"], expected)
                self.assertEqual(review.call_count, reviews)
                if reviews:
                    self.assertEqual(review.call_args.args[1], {1: source})
                if expected == NO_CONTEXT_MESSAGE:
                    self.assertIn("unverified_answer", result["resolution"].reasons)

    def test_no_context_does_not_construct_or_invoke_model(self) -> None:
        session = Mock(spec=Session)

        with (
            patch(
                "rag.langchain_retriever.retrieve_chunks", return_value=[]
            ) as retrieve,
            patch("rag.langchain_pipeline._get_chat_model") as get_model,
        ):
            result = build_rag_pipeline(session).invoke({"question": "Unknown"})

        self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
        self.assertEqual(result["documents"], [])
        retrieve.assert_called_once_with(session, "Unknown", top_k=5)
        get_model.assert_not_called()

    def test_rejects_empty_model_response(self) -> None:
        session = Mock(spec=Session)
        chunks = [retrieved_chunk("guide.txt", 0, "Context")]
        model = GroundedModelStub(lambda _: AIMessage(content=" \n"))

        with (
            patch(
                "rag.langchain_retriever.retrieve_chunks", return_value=chunks
            ),
            patch("rag.langchain_pipeline._get_chat_model", return_value=model),
        ):
            with self.assertRaisesRegex(ValueError, "empty response"):
                build_rag_pipeline(session).invoke({"question": "Question"})

    def test_local_model_is_created_without_embedding_key(self) -> None:
        missing_key_config = ModuleType("config")
        missing_key_config.settings = SimpleNamespace()

        with patch.dict(sys.modules, {"config": missing_key_config}):
            model = _get_chat_model()
        self.assertEqual(model.model, MODEL)

    def test_configures_chat_model_with_local_url(self) -> None:
        configured = ModuleType("config")
        configured.settings = SimpleNamespace(ollama_base_url="http://127.0.0.1:11439")

        with (
            patch.dict(sys.modules, {"config": configured}),
            patch("rag.ollama_models.ChatOllama") as chat_model,
        ):
            result = _get_chat_model()

        self.assertIs(result, chat_model.return_value)
        self.assertEqual(chat_model.call_args.kwargs["model"], MODEL)
        self.assertEqual(chat_model.call_args.kwargs["base_url"], configured.settings.ollama_base_url)

    def test_retrieval_failure_prevents_generation(self) -> None:
        session = Mock(spec=Session)

        with (
            patch(
                "rag.langchain_retriever.retrieve_chunks",
                side_effect=RuntimeError("retrieval failed"),
            ),
            patch("rag.langchain_pipeline._get_chat_model") as get_model,
        ):
            with self.assertRaisesRegex(RuntimeError, "retrieval failed"):
                build_rag_pipeline(session).invoke({"question": "Question"})

        get_model.assert_not_called()

    def test_generation_failure_propagates(self) -> None:
        session = Mock(spec=Session)
        chunks = [retrieved_chunk("guide.txt", 0, "Context")]

        def fail(_: object) -> AIMessage:
            raise RuntimeError("generation failed")

        model = GroundedModelStub(fail)
        with (
            patch(
                "rag.langchain_retriever.retrieve_chunks", return_value=chunks
            ),
            patch("rag.langchain_pipeline._get_chat_model", return_value=model),
        ):
            with self.assertRaisesRegex(RuntimeError, "generation failed"):
                build_rag_pipeline(session).invoke({"question": "Question"})

    def test_generation_rate_limit_is_wrapped_at_provider_boundary(self) -> None:
        session = Mock(spec=Session)
        chunks = [retrieved_chunk("guide.txt", 0, "Context")]
        provider_error = ResponseError(
            "secret response https://provider.invalid?key=secret", status_code=429
        )

        def fail(_: object) -> AIMessage:
            raise provider_error

        model = GroundedModelStub(fail)
        with (
            patch(
                "rag.langchain_retriever.retrieve_chunks", return_value=chunks
            ),
            patch("rag.langchain_pipeline._get_chat_model", return_value=model),
            patch(
                "rag.langchain_pipeline.time.perf_counter",
                side_effect=[30.0, 30.075],
            ),
        ):
            with self.assertRaises(ProviderCallError) as captured:
                build_rag_pipeline(session).invoke({"question": "Question"})

        error = captured.exception
        self.assertIsNone(error.__cause__)
        self.assertEqual(error.error_stage, "generation")
        self.assertEqual(error.category, "provider")
        self.assertEqual(error.provider_error_kind, "rate_limit")
        self.assertEqual(error.cause_type, "ResponseError")
        self.assertEqual(error.provider_status_code, 429)
        self.assertAlmostEqual(error.elapsed_ms, 75.0)
        self.assertEqual(str(error), "Provider call failed")
        self.assertNotIn("secret response", str(error))
        self.assertNotIn("provider.invalid", str(error))
        self.assertNotIn("key=secret", str(error))


if __name__ == "__main__":
    unittest.main()
