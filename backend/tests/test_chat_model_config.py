"""Offline Settings precedence and model selection through the real chat flow."""

import json
import os
from functools import partial
from pathlib import Path
import runpy
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
from ollama import Client, ResponseError
from langchain_core.messages import AIMessage
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from answer_fixture import GroundedModelStub
from pydantic import ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

fake_config = ModuleType("config")
fake_config.settings = SimpleNamespace(
    database_url="postgresql+psycopg://offline:offline@localhost/offline"
)
sys.modules.setdefault("config", fake_config)

from rag.embeddings import embed_documents, embed_query  # noqa: E402
from rag.qa import answer_question  # noqa: E402
from rag.langchain_pipeline import grounded_answer_chain, grounded_comparison_chain  # noqa: E402
from rag.query_contract import QueryDecision  # noqa: E402
from rag.query_processing import QueryProcessingError, process_query  # noqa: E402
from rag.retrieval import RetrievedChunk  # noqa: E402


STAGING = {
    "RAG_RUNTIME": "staging",
    "RAG_STAGING_DATABASE_URL": "postgresql://offline:offline@db.example.test/rag_staging?sslmode=require",
    "RAG_EMBEDDING_PROVIDER": "ollama",
    "OLLAMA_BASE_URL": "https://gpu.example.test",
    "OLLAMA_ACCESS_CLIENT_ID": "fixture-id",
    "OLLAMA_ACCESS_CLIENT_SECRET": "fixture-secret",
    "RAG_SOURCE_FILE_STORAGE": "supabase",
    "RAG_SOURCE_FILE_BUCKET": "rag-staging-test",
    "SUPABASE_URL": "https://staging.supabase.co",
    "SUPABASE_STORAGE_SECRET_KEY": "sb_secret_fixture",
}

RENDER = {
    "RAG_RUNTIME": "render",
    "DATABASE_URL": "postgresql://app.projectref:fixture@aws-0-region.pooler.supabase.com:5432/postgres?connect_timeout=5",
    "RAG_CHAT_PROVIDER": "openrouter",
    "RAG_EMBEDDING_PROVIDER": "gemini",
    "OPENROUTER_API_KEY": "test-token",
    "GEMINI_API_KEY": "gemini-fixture",
    "RAG_SOURCE_FILE_STORAGE": "supabase",
    "SUPABASE_URL": "https://projectref.supabase.co",
    "SUPABASE_STORAGE_SECRET_KEY": "sb_secret_fixture",
}


def load_settings(*, dotenv=None, environment=None):
    """Load the actual config without reading a deployment .env or API key."""
    config_path = Path(__file__).resolve().parents[1] / "config.py"
    previous_cwd = Path.cwd()
    with tempfile.TemporaryDirectory() as directory:
        (Path(directory) / ".env").write_text(
            "\n".join(f"{key}={value}" for key, value in (dotenv or {}).items()),
            encoding="utf-8",
        )
        with patch.dict(os.environ, {
            "DATABASE_URL": "postgresql+psycopg://offline:offline@localhost/offline",
            **(environment or {}),
        }, clear=True):
            try:
                os.chdir(directory)
                return runpy.run_path(str(config_path))["settings"]
            finally:
                os.chdir(previous_cwd)


class ChatModelConfigTests(unittest.TestCase):
    def test_render_reuses_database_and_bucket_with_tls(self):
        original = make_url(RENDER["DATABASE_URL"])
        settings = load_settings(environment={**RENDER, "RAG_STAGING_DATABASE_URL": STAGING["RAG_STAGING_DATABASE_URL"]})
        self.assertEqual(make_url(settings.database_url), original.set(drivername="postgresql+psycopg").update_query_dict({
            "sslmode": "require", "gssencmode": "disable",
        }))
        self.assertEqual(settings.rag_source_file_bucket, "rag-source-files")
        stronger_dsn = original.update_query_dict({"sslmode": "verify-full", "sslrootcert": "/etc/supabase.pem"})
        settings = load_settings(environment={
            **RENDER, "DATABASE_URL": stronger_dsn.render_as_string(hide_password=False),
            "RAG_SOURCE_FILE_BUCKET": "existing-private-bucket",
        })
        self.assertEqual(make_url(settings.database_url).query["sslmode"], "verify-full")
        self.assertEqual(make_url(settings.database_url).query["sslrootcert"], "/etc/supabase.pem")
        self.assertEqual(settings.rag_source_file_bucket, "existing-private-bucket")

    def test_render_rejects_unsecured_connections_or_missing_provider_configuration(self):
        for override, message in (
            ({"DATABASE_URL": "postgresql://app@127.0.0.1/db"}, "Render requires remote PostgreSQL"),
            ({"DATABASE_URL": RENDER["DATABASE_URL"] + "&sslmode=prefer"}, "Render DATABASE_URL requires sslmode"),
            ({"DATABASE_URL": RENDER["DATABASE_URL"] + "&sslmode=require&sslmode=disable"}, "Render DATABASE_URL requires sslmode"),
            ({"DATABASE_URL": RENDER["DATABASE_URL"] + "&host=127.0.0.1"}, "single explicit PostgreSQL host"),
            ({"DATABASE_URL": RENDER["DATABASE_URL"] + "&dbname=another_db"}, "single explicit PostgreSQL host"),
            ({"RAG_SOURCE_FILE_STORAGE": "local"}, "Render requires Supabase Storage"),
            ({"SUPABASE_URL": "http://projectref.supabase.co"}, "Render requires an HTTPS Supabase project"),
            ({"GEMINI_API_KEY": ""}, "GEMINI_API_KEY"),
            ({"OPENROUTER_API_KEY": ""}, "OPENROUTER_API_KEY"),
            ({"RAG_CHAT_PROVIDER": "ollama"}, "Render requires OpenRouter chat"),
        ):
            with self.subTest(override=override), self.assertRaisesRegex(ValidationError, message):
                load_settings(environment={**RENDER, **override})

    def test_render_uses_openrouter_chat_and_keeps_the_gemini_index_usable(self):
        from rag.chat_models import chat_model
        from rag.index_provenance import BASELINE_EMBEDDING_PROFILE, OPENROUTER_EMBEDDING_PROFILE, current_embedding_profile
        from rag.retrieval import configured_max_cosine_distance

        settings = load_settings(environment=RENDER)
        self.assertEqual(settings.rag_query_model, "openai/gpt-4.1-mini")
        self.assertEqual(settings.rag_generation_model, "openai/gpt-4.1-mini")
        with (
            patch.dict(sys.modules, {"config": SimpleNamespace(settings=settings)}),
            patch("rag.embeddings._get_embeddings") as gemini,
            patch("rag.openrouter_models.ChatOpenAI") as openrouter,
        ):
            gemini.return_value.embed_query.return_value = [2.0] + [0.0] * 767
            self.assertEqual(embed_query("Offline question"), [1.0] + [0.0] * 767)
            self.assertEqual(current_embedding_profile(), BASELINE_EMBEDDING_PROFILE)
            self.assertEqual(configured_max_cosine_distance(), 0.3)
            chat_model(settings.rag_generation_model)
            self.assertEqual(openrouter.call_args.kwargs["model"], "openai/gpt-4.1-mini")

        settings = load_settings(environment={**RENDER, "RAG_EMBEDDING_PROVIDER": "openrouter", "GEMINI_API_KEY": ""})
        with patch.dict(sys.modules, {"config": SimpleNamespace(settings=settings)}):
            self.assertEqual(current_embedding_profile(), OPENROUTER_EMBEDDING_PROFILE)

    def test_staging_rejects_aliases_of_the_same_supabase_database(self):
        with self.assertRaisesRegex(ValidationError, "database separate from DATABASE_URL"):
            load_settings(environment={
                **STAGING,
                "DATABASE_URL": RENDER["DATABASE_URL"],
                "RAG_STAGING_DATABASE_URL": "postgresql://postgres@db.projectref.supabase.co:5432/postgres?sslmode=require",
            })

    def test_openrouter_staging_does_not_need_the_gpu_gateway(self):
        environment = {
            key: value for key, value in STAGING.items() if not key.startswith("OLLAMA_")
        }
        environment.update(
            RAG_CHAT_PROVIDER="openrouter", RAG_EMBEDDING_PROVIDER="openrouter", OPENROUTER_API_KEY="test-token",
        )
        settings = load_settings(environment=environment)
        self.assertIn("/rag_staging", settings.database_url)
        self.assertEqual(settings.rag_query_model, "openai/gpt-4.1-mini")
        self.assertEqual(settings.rag_generation_model, "openai/gpt-4.1-mini")
        self.assertNotIn("test-token", repr(settings))
        for override, message in (
            ({"OPENROUTER_API_KEY": ""}, "OPENROUTER_API_KEY"),
            ({"RAG_EMBEDDING_PROVIDER": "ollama"}, "OpenRouter chat and embeddings"),
        ):
            with self.assertRaisesRegex(ValidationError, message):
                load_settings(environment={**environment, **override})

    def test_openrouter_uses_both_endpoints_and_its_own_index(self):
        from rag.index_provenance import OPENROUTER_EMBEDDING_PROFILE, current_embedding_profile

        settings = load_settings(environment={
            "RAG_CHAT_PROVIDER": "openrouter",
            "RAG_EMBEDDING_PROVIDER": "openrouter",
            "OPENROUTER_API_KEY": "test-token",
        })
        calls = []

        def respond(request):
            self.assertEqual(request.url.host, "openrouter.ai")
            self.assertEqual(request.headers["Authorization"], "Bearer test-token")
            self.assertNotIn("CF-Access-Client-Secret", request.headers)
            body = json.loads(request.content)
            calls.append((request.url.path, body))
            if request.url.path == "/api/v1/embeddings":
                self.assertEqual(body["dimensions"], 768)
                return httpx.Response(200, json={
                    "object": "list", "model": body["model"],
                    "data": [{"object": "embedding", "index": index, "embedding": [2.0] + [0.0] * 767}
                             for index, _ in enumerate(body["input"])],
                })
            schema = body["response_format"]["json_schema"]["name"]
            self.assertEqual(body["provider"], {"require_parameters": True})
            self.assertEqual(body["max_tokens"], 1024)
            answer = (
                {"action": "search", "standalone_query": "Học kỳ nào?"} if schema == "QueryDecision"
                else {"answer": "Học kỳ 6 [1].", "outcome": "answered"}
            )
            return httpx.Response(200, json={
                "id": "chatcmpl-fixture", "object": "chat.completion", "created": 1, "model": body["model"],
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": json.dumps(answer)}}],
            })

        chunk = RetrievedChunk(
            chunk_id=uuid4(), document_id=uuid4(), filename="fixture.pdf",
            chunk_index=0, content="Học kỳ 6", cosine_distance=0.2, page_start=1,
        )
        with (
            httpx.Client(transport=httpx.MockTransport(respond)) as client,
            patch.dict(sys.modules, {"config": SimpleNamespace(settings=settings)}),
            patch("rag.openrouter_models.ChatOpenAI", new=partial(ChatOpenAI, http_client=client)),
            patch("rag.openrouter_models.OpenAIEmbeddings", new=partial(OpenAIEmbeddings, http_client=client)),
            patch("rag.langchain_retriever.retrieve_chunks", return_value=[chunk]),
        ):
            self.assertEqual(current_embedding_profile(), OPENROUTER_EMBEDDING_PROFILE)
            self.assertEqual(embed_documents(["PDF text"])[0], [1.0] + [0.0] * 767)
            self.assertEqual(embed_query("Query text"), [1.0] + [0.0] * 767)
            for temperature, diverse_answers in ((0, False), (0.2, False), (0.4, False), (0.4, True)):
                settings = load_settings(dotenv={
                    "RAG_CHAT_PROVIDER": "openrouter", "RAG_EMBEDDING_PROVIDER": "openrouter",
                    "OPENROUTER_API_KEY": "test-token", "RAG_GENERATION_TEMPERATURE": str(temperature),
                })
                sys.modules["config"].settings = settings
                result = answer_question(Mock(spec=Session), "Học kỳ nào?", diverse_answers=diverse_answers)
                self.assertEqual(result.answer, "Học kỳ 6 [1].")
                self.assertEqual(result.sources[0].chunk_id, chunk.chunk_id)
        self.assertEqual([path for path, _ in calls],
                         ["/api/v1/embeddings"]*2 + ["/api/v1/chat/completions"]*8)
        self.assertEqual([body["model"] for _, body in calls],
                         ["openai/text-embedding-3-small"]*2 + ["openai/gpt-4.1-mini"]*8)
        self.assertEqual([body["temperature"] for _, body in calls[2:]], [0, 0, 0, 0.2, 0, 0.4, 0, 0.5])

    def test_invalid_generation_temperature_reports_setting(self):
        for value in ("invalid", "-0.1", "2", "0.5"):
            with self.subTest(value=value), self.assertRaisesRegex(ValidationError, "(?i)rag_generation_temperature"):
                load_settings(dotenv={"RAG_GENERATION_TEMPERATURE": value})

    def assert_chat_uses(self, settings, query_model, generation_model):
        config = ModuleType("config")
        config.settings = settings
        query_provider = Mock()
        query_provider.with_structured_output.return_value.invoke.return_value = (
            QueryDecision(action="search", standalone_query="Offline question")
        )
        generation_provider = GroundedModelStub(lambda _: AIMessage(content="Offline answer [1]"))
        chunk = RetrievedChunk(
            chunk_id=uuid4(), document_id=uuid4(), filename="offline.txt",
            chunk_index=0, content="Offline context", cosine_distance=0.1,
        )
        with (
            patch.dict(sys.modules, {"config": config}),
            patch("rag.ollama_models.ChatOllama", side_effect=[query_provider, generation_provider]) as model,
            patch("rag.langchain_retriever.retrieve_chunks", return_value=[chunk]),
        ):
            result = answer_question(Mock(spec=Session), "Offline question")

        self.assertEqual(result.answer, "Offline answer [1]")
        self.assertEqual(result.sources[0].chunk_id, chunk.chunk_id)
        self.assertEqual([call.kwargs["model"] for call in model.call_args_list], [query_model, generation_model])
        for call in model.call_args_list:
            self.assertEqual(call.kwargs["base_url"], settings.ollama_base_url)
            self.assertFalse(call.kwargs["reasoning"])
            self.assertFalse(call.kwargs["client_kwargs"]["trust_env"])

    def test_default_uses_qwen_4b_for_query_and_generation(self):
        settings = load_settings()
        self.assertEqual(settings.rag_query_model, "qwen3.5:4b")
        self.assertEqual(settings.rag_generation_model, "qwen3.5:4b")
        self.assert_chat_uses(settings, "qwen3.5:4b", "qwen3.5:4b")

    def test_dotenv_overrides_models_for_query_and_generation(self):
        settings = load_settings(dotenv={
            "RAG_QUERY_MODEL": "qwen3:4b",
            "RAG_GENERATION_MODEL": "qwen3:4b",
        })
        self.assert_chat_uses(settings, "qwen3:4b", "qwen3:4b")

    def test_environment_override_takes_precedence_over_dotenv(self):
        settings = load_settings(
            dotenv={"RAG_QUERY_MODEL": "qwen3.5:4b", "RAG_GENERATION_MODEL": "qwen3.5:4b"},
            environment={"RAG_QUERY_MODEL": "qwen3:4b", "RAG_GENERATION_MODEL": "qwen3:4b"},
        )
        self.assert_chat_uses(settings, "qwen3:4b", "qwen3:4b")

    def test_query_override_does_not_change_generation_default(self):
        settings = load_settings(environment={"RAG_QUERY_MODEL": "qwen3:4b"})
        self.assert_chat_uses(settings, "qwen3:4b", "qwen3.5:4b")

    def test_invalid_model_is_rejected_for_either_step(self):
        for variable in ("RAG_QUERY_MODEL", "RAG_GENERATION_MODEL"):
            with self.subTest(variable=variable), self.assertRaises(ValidationError):
                load_settings(environment={variable: "qwen3.5:cloud"})

    def test_experiment_rejects_remote_database_storage_and_model_endpoint(self):
        for variable, value in (
            ("DATABASE_URL", "postgresql+psycopg://test@shared.example/test"),
            ("DATABASE_URL", "postgresql+psycopg://test@127.0.0.1/test?host=shared.example"),
            ("RAG_SOURCE_FILE_STORAGE", "supabase"),
            ("OLLAMA_BASE_URL", "https://ollama.example"),
        ):
            with self.subTest(variable=variable, value=value), self.assertRaises(ValidationError):
                load_settings(environment={variable: value})

    def test_staging_selects_its_database_and_requires_https_access_and_its_bucket(self):
        settings = load_settings(environment=STAGING)
        self.assertEqual(settings.database_url,
                         "postgresql+psycopg://offline:offline@db.example.test/rag_staging?sslmode=require")
        self.assertFalse(settings.rag_staging_storage_write_enabled)
        self.assertNotIn("offline:offline@", repr(settings))
        for key, value in (
            ("RAG_STAGING_DATABASE_URL", ""),
            ("RAG_STAGING_DATABASE_URL", "postgresql://user:secret@db.example.test/rag_staging"),
            ("RAG_STAGING_DATABASE_URL", STAGING["RAG_STAGING_DATABASE_URL"] + "&hostaddr=127.0.0.1"),
            ("DATABASE_URL", STAGING["RAG_STAGING_DATABASE_URL"]),
            ("OLLAMA_BASE_URL", "http://gpu.example.test"),
            ("OLLAMA_BASE_URL", "https://user:secret@gpu.example.test"),
            ("OLLAMA_BASE_URL", "https://gpu.example.test/api"),
            ("OLLAMA_BASE_URL", "https://127.0.0.1"),
            ("OLLAMA_ACCESS_CLIENT_ID", ""),
            ("OLLAMA_ACCESS_CLIENT_SECRET", "do-not-log\n"),
            ("RAG_EMBEDDING_PROVIDER", "gemini"),
            ("RAG_SOURCE_FILE_STORAGE", "local"),
            ("SUPABASE_URL", "http://staging.supabase.co"),
            ("SUPABASE_STORAGE_SECRET_KEY", "missing-prefix"),
        ):
            with self.subTest(key=key):
                with self.assertRaises(ValidationError) as raised:
                    load_settings(environment={**STAGING, key: value})
                self.assertNotIn("do-not-log", str(raised.exception))
                self.assertNotIn("user:secret@", str(raised.exception))
        with self.assertRaisesRegex(ValidationError, "explicit bucket"):
            load_settings(environment={key: value for key, value in STAGING.items() if key != "RAG_SOURCE_FILE_BUCKET"})

    def test_staging_access_headers_reach_chat_and_both_embedding_calls(self):
        config = ModuleType("config")
        config.settings = load_settings(environment=STAGING)
        accepted_paths = []

        def respond(request):
            self.assertEqual((request.url.scheme, request.url.host), ("https", "gpu.example.test"))
            if (request.headers.get("CF-Access-Client-Id"), request.headers.get("CF-Access-Client-Secret")) != (
                STAGING["OLLAMA_ACCESS_CLIENT_ID"], STAGING["OLLAMA_ACCESS_CLIENT_SECRET"],
            ):
                return httpx.Response(403, text="Forbidden")
            accepted_paths.append(request.url.path)
            self.assertNotIn("Authorization", request.headers)
            body = json.loads(request.content)
            if request.url.path == "/api/embed":
                self.assertEqual(body["model"], "embeddinggemma:latest")
                return httpx.Response(200, json={"embeddings": [[1.0] + [0.0] * 767] * len(body["input"])})
            self.assertEqual(request.url.path, "/api/chat")
            self.assertEqual(body["model"], "qwen3.5:4b")
            decision = {"action": "search", "standalone_query": "Offline question"}
            return httpx.Response(200, json={
                "model": body["model"], "done": True, "done_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(decision)},
            })

        transport = httpx.MockTransport(respond)
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.dict(sys.modules, {"config": config}),
            patch("rag.ollama_models.ChatOllama", new=partial(ChatOllama, sync_client_kwargs={"transport": transport})),
            patch("rag.embeddings.Client", new=partial(Client, transport=transport)),
        ):
            self.assertEqual(process_query("Offline question").standalone_query, "Offline question")
            self.assertEqual(len(embed_query("Offline question")), 768)
            self.assertEqual(len(embed_documents(["Offline evidence"])[0]), 768)
            with self.assertRaises(ResponseError) as rejected:
                Client(host=STAGING["OLLAMA_BASE_URL"], transport=transport, trust_env=False).embed(
                    model="embeddinggemma:latest", input="offline",
                )
            self.assertEqual(rejected.exception.status_code, 403)
        self.assertEqual(accepted_paths, ["/api/chat", "/api/embed", "/api/embed"])

    def test_ollama_wire_sends_schema_and_validates_structured_output(self):
        config = ModuleType("config")
        config.settings = load_settings()
        replies = iter([
            ("QueryDecision", {"action": "search", "standalone_query": "Offline question"}),
            ("GroundedAnswer", {"outcome": "partial", "answer": "Offline answer [1]"}),
            ("ComparisonColumn", {"cells": [{"outcome": "insufficient_evidence", "answer": ""}]}),
            ("QueryDecision", {"action": "search", "standalone_query": None}),
        ])

        def respond(request):
            self.assertEqual((request.url.host, request.url.path), ("127.0.0.1", "/api/chat"))
            body = json.loads(request.content)
            title, payload = next(replies)
            self.assertEqual(body["model"], "qwen3.5:4b")
            self.assertIs(body["think"], False)
            self.assertEqual(body["format"]["title"], title)
            self.assertEqual(body["format"]["type"], "object")
            return httpx.Response(200, json={
                "model": body["model"], "done": True, "done_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(payload)},
            })

        factory = partial(ChatOllama, sync_client_kwargs={"transport": httpx.MockTransport(respond)})
        with (
            patch.dict(sys.modules, {"config": config}),
            patch("rag.ollama_models.ChatOllama", new=factory),
        ):
            self.assertEqual(process_query("Offline question").standalone_query, "Offline question")
            state = {"context": "[1] Context", "question": "Offline question"}
            self.assertEqual(grounded_answer_chain().invoke(state).outcome, "partial")
            self.assertEqual(grounded_comparison_chain().invoke(state).cells[0].outcome,
                             "insufficient_evidence")
            with self.assertRaises(QueryProcessingError) as captured:
                process_query("Offline question")
        self.assertEqual(captured.exception.category, "schema_validation")

    def test_embedding_is_unchanged_and_llm_metadata_defaults_to_ollama(self):
        from rag.embeddings import MODEL as embedding_model, OUTPUT_DIMENSIONALITY
        from rag.langchain_pipeline import MODEL as benchmark_generation_model
        from rag.query_contract import QUERY_PROCESSING_MODEL, query_processing_config

        self.assertEqual((embedding_model, OUTPUT_DIMENSIONALITY), ("gemini-embedding-001", 768))
        self.assertEqual(benchmark_generation_model, "qwen3.5:4b")
        self.assertEqual(QUERY_PROCESSING_MODEL, "qwen3.5:4b")
        self.assertEqual(query_processing_config()["model"], "qwen3.5:4b")
        self.assertEqual(query_processing_config()["provider"], "ollama")


if __name__ == "__main__":
    unittest.main()
