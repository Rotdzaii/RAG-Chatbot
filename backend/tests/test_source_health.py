"""Isolated checks for admin diagnostics, safe failures and missing evidence."""
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from pydantic import SecretStr

import test_source_activation as fixture
from rag.index_provenance import OPENROUTER_EMBEDDING_PROFILE
from rag.ingestion import SourceEmbeddingError, ingestion_error_detail
from rag.models import Chunk, Document
from rag.provider_errors import provider_status_code, wrap_provider_error
from rag.query_processing import QueryProcessingError
from rag.source_health import key_budget


class SourceHealthTests(unittest.TestCase):
    def setUp(self):
        self.db = fixture.SourceActivationTests()
        self.db.setUp()
        self.addCleanup(self.db.doCleanups)
        config = patch.multiple(fixture.settings, create=True, rag_embedding_provider="openrouter",
                                rag_chat_provider="openrouter", openrouter_api_key=SecretStr("private-value"))
        config.start()
        self.addCleanup(config.stop)

    def test_diagnostics_are_admin_only(self):
        self.db.as_user(uuid4())
        with patch("rag.source_health.httpx.get") as get:
            for url in ("/admin/rag-health", "/admin/openrouter-budget"):
                self.assertEqual(self.db.client.get(url).status_code, 403)
            get.assert_not_called()

    def test_index_checks_only_active_documents_and_keeps_text_private(self):
        with self.db.sessions.begin() as session:
            def insert(filename, text, *, active=True, vector=True, index=0, profile=OPENROUTER_EMBEDDING_PROFILE):
                session.add(Document(
                    filename=filename, mime_type="application/pdf", is_active=active, content_hash="a" * 64,
                    embedding_profile=profile, chunks=[
                        Chunk(chunk_index=index, content=text, embedding=[1.0] * 768 if vector else None)
                    ] if text else [],
                ))
            insert("1.pdf", "Ngành: Thiết kế công nghiệp\nMã ngành: 7210402\nKhóa: K27\nprivate-text")
            insert("2.pdf", "Ngành: Thiết kế công nghiệp\nMã ngành: 7210403\nKhóa: K27", profile=None)
            insert("3.pdf", "Chương trình đào tạo\nNgành: Chưa xác định", vector=False)
            insert("4.pdf", None)
            insert("5.pdf", "abc", index=3)
            insert("paused.pdf", None, active=False)
        response = self.db.client.get("/admin/rag-health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn("private-text", response.text)
        self.assertNotIn("paused", response.text)
        report = response.json()
        self.assertEqual((report["active"], report["chunks"], report["compatible_vectors"]), (5, 4, 2))
        warnings = {w["filename"]: set(w["issues"]) for w in report["warnings"]}
        self.assertEqual(warnings["1.pdf"], {"duplicate", "conflict"})
        self.assertEqual(warnings["2.pdf"], {"duplicate", "conflict", "profile"})
        self.assertEqual(warnings["3.pdf"], {"duplicate", "major", "code", "cohort", "missing_vectors"})
        self.assertIn("empty", warnings["4.pdf"])
        self.assertIn("missing_chunks", warnings["5.pdf"])

    def test_missing_vector_requires_explicit_reindex_even_with_a_matching_profile(self):
        source_id = self.db.seed()
        self.db.status(source_id, False)
        with self.db.sessions.begin() as session:
            doc = session.get(Document, source_id)
            self.assertEqual(doc.embedding_profile, OPENROUTER_EMBEDDING_PROFILE)
            doc.chunks[0].embedding = None
        url = "/admin/knowledge-sources/" + str(source_id)
        self.db.embed.reset_mock()
        self.assertTrue(self.db.client.get(url).json()["openrouter_reindex_required"])
        self.assertEqual(self.db.status(source_id, True).status_code, 409)
        self.db.embed.assert_not_called()
        result = self.db.client.patch(url + "/status", json={"is_active": True, "reindex_openrouter": True})
        self.assertEqual(result.status_code, 200)
        self.db.embed.assert_called_once()
        self.assertEqual(self.db.client.get("/admin/rag-health").json()["compatible_vectors"], 1)

    def test_budget_without_cap_is_not_an_account_balance(self):
        self.assertEqual(key_budget({"limit": None, "limit_remaining": None}), {"status": "uncapped"})
        self.assertEqual(key_budget({"limit": 100, "limit_remaining": 11})["status"], "available")
        self.assertEqual(key_budget({"limit": 5, "limit_remaining": 0})["status"], "exhausted")
        for invalid in (None, float("nan"), -float("inf"), True, "0"):
            self.assertEqual(key_budget({"limit": 5, "limit_remaining": invalid}), {"status": "unavailable"})

    def test_budget_sanitizes_response_and_applies_effective_limit(self):
        request = httpx.Request("GET", "https://openrouter.ai/api/v1/key")
        response = httpx.Response(200, request=request, json={"data": {
            "limit": 25, "limit_remaining": 18, "label": "private-value",
            "effective_budget": {"remaining_usd": 0.1, "limit_usd": 1},
        }})
        with patch("rag.source_health.httpx.get", return_value=response) as get:
            result = self.db.client.get("/admin/openrouter-budget")
            self.assertEqual(result.json(), {"status": "low", "remaining_usd": 0.1})
            self.assertEqual(result.headers["cache-control"], "no-store")
            self.assertEqual(get.call_args.args[0], str(request.url))
            self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "Bearer private-value")
        with (patch.object(fixture.settings, "rag_embedding_provider", "gemini"),
              patch.object(fixture.settings, "rag_chat_provider", "ollama"),
              patch("rag.source_health.httpx.get") as get):
            self.assertEqual(self.db.client.get("/admin/openrouter-budget").json(), {"status": "disabled"})
            get.assert_not_called()

    def test_key_check_handles_denial_timeout_and_malformed_responses(self):
        request = httpx.Request("GET", "https://openrouter.ai/api/v1/key")
        for code, reason in ((401, "credentials"), (402, "budget"), (403, "forbidden"),
                             (429, "rate_limit"), (503, "unavailable"), (200, "unavailable")):
            response = httpx.Response(code, request=request, text="private-provider-detail")
            with patch("rag.source_health.httpx.get", return_value=response):
                self.assertEqual(self.db.client.get("/admin/openrouter-budget").json(), {"status": reason})
        with patch("rag.source_health.httpx.get", side_effect=httpx.ReadTimeout("private-provider-detail")):
            self.assertEqual(self.db.client.get("/admin/openrouter-budget").json(), {"status": "timeout"})

    def test_provider_failures_are_distinct_from_no_evidence_in_http_and_sse(self):
        self.db.as_user(uuid4())
        for code, reason in ((401, "credentials"), (402, "budget"), (403, "forbidden"),
                             (429, "rate_limit"), (504, "timeout")):
            cause = httpx.HTTPStatusError("private-value", request=httpx.Request("GET", "https://example.com"),
                                          response=httpx.Response(code))
            self.assertEqual(provider_status_code(cause), code)
            wrapped = wrap_provider_error(cause, error_stage="embedding", elapsed_ms=1)
            upload = SourceEmbeddingError("private-value")
            upload.__cause__ = wrapped
            self.assertEqual(ingestion_error_detail(upload),
                             "Embedding rate limited" if code == 429 else "Embedding " + reason)
            errors = [wrapped, QueryProcessingError("private-value", category="provider", provider_status_code=code)]
            with patch("rag.router.answer_question", side_effect=errors):
                response = self.db.client.post("/questions", json={"question": "Test"})
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json(), {"detail": "AI service " + reason})
                response = self.db.client.post("/questions/stream", json={"question": "Test", "request_id": str(uuid4())})
                self.assertNotIn("private-value", response.text)
                frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
                self.assertEqual(frames[-1]["detail"], "AI service " + reason)
                self.assertEqual(frames[-1]["status"], 503)
