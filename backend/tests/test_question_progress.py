"""Real QA/persistence against isolated SQLite; no provider/network calls."""
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
from threading import Event
from threading import Thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

fake_config = ModuleType("config")
fake_config.settings = SimpleNamespace(database_url="postgresql+psycopg://u:p@localhost/test")
sys.modules.setdefault("config", fake_config)

from fastapi.testclient import TestClient
from answer_fixture import GroundedModelStub, index_test_uploads
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from auth import AuthenticatedUser, get_authenticated_user
from database import Base
from main import app
from rag.langchain_pipeline import NO_CONTEXT_MESSAGE
from rag.models import Chunk, Document, Message
from rag.progress_router import ProgressQuestionRequest, stream_question
from rag.query_contract import ExternalPart, QueryProcessingResult
from rag.retrieval import RetrievedChunk


@compiles(JSONB, "sqlite")
def sqlite_json(_type, compiler, **kw):
    return "JSON"


class QuestionProgressTests(unittest.TestCase):
    def setUp(self):
        from config import settings

        self.enterContext(patch.object(settings, "admin_user_id", uuid4(), create=True))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.engine = create_engine(f"sqlite:///{Path(temp.name) / 'isolated.db'}", connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        @event.listens_for(self.engine, "connect")
        def functions(connection, _record):
            connection.create_function("gen_random_uuid", 0, lambda: uuid4().hex)
            connection.create_function("now", 0, lambda: datetime.now(timezone.utc).isoformat())
            connection.execute("PRAGMA foreign_keys=ON")
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        event.listen(self.sessions, "before_flush", index_test_uploads)
        self.user = uuid4()
        previous = app.dependency_overrides.copy()
        self.addCleanup(lambda: (app.dependency_overrides.clear(), app.dependency_overrides.update(previous)))
        app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(self.user)
        self.client = TestClient(app)
        def patched(target, **kwargs):
            patcher = patch(target, **kwargs)
            result = patcher.start(); self.addCleanup(patcher.stop)
            return result
        patched("rag.router.SessionLocal", new=self.sessions)
        self.query = patched("rag.qa.process_query", return_value=QueryProcessingResult("search", "Question", None, False, 1))
        self.chunk = RetrievedChunk(uuid4(), uuid4(), "fixture.txt", 0, "Evidence", .1)
        with self.sessions.begin() as session:
            session.add(Document(
                id=self.chunk.document_id, filename=self.chunk.filename, mime_type="text/plain",
                chunks=[Chunk(id=self.chunk.chunk_id, chunk_index=0, content=self.chunk.content)],
            ))
        self.retrieval = patched("rag.langchain_retriever.retrieve_chunks", return_value=[self.chunk])
        self.answers = iter(["Validated answer [1]."])
        self.model = patched("rag.langchain_pipeline._get_chat_model", return_value=GroundedModelStub(lambda _prompt: next(self.answers)))

    def payload(self, **changes):
        return {"question": "Question", "request_id": str(uuid4()), **changes}

    def stream(self, payload):
        response = self.client.post("/questions/stream", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        frames = []
        for frame in response.text.split("\n\n"):
            lines = frame.splitlines()
            if lines and lines[0].startswith("event:"):
                frames.append((lines[0].split(": ", 1)[1], json.loads(lines[1][6:])))
        self.assertTrue(all(data["request_id"] == payload["request_id"] for _, data in frames))
        return frames

    def count(self):
        with self.sessions() as session:
            return session.scalar(select(func.count(Message.id)))

    def test_success_real_stage_order_and_replay_without_duplicate_messages(self):
        payload = self.payload()
        frames = self.stream(payload)
        self.assertEqual([data["stage"] for name, data in frames if name == "progress"], ["query", "retrieval", "generation", "validation"])
        self.assertEqual(frames[-1][0], "result")
        self.assertEqual(frames[-1][1]["response"]["sources"][0]["chunk_id"], str(self.chunk.chunk_id))
        self.assertEqual(self.count(), 2)
        replay = self.stream(payload)
        self.assertEqual(replay[-1], frames[-1])
        self.assertEqual(self.count(), 2)
        self.query.assert_called_once()
        self.assertEqual(self.stream({**payload, "question": "Different"})[-1][1]["status"], 409)
        self.assertEqual(self.count(), 2)

    def test_request_validation_happens_before_qa_and_stream_has_proxy_headers(self):
        for payload in (
            {"question": "Question"},
            self.payload(request_id="invalid"),
            self.payload(question=" "),
            self.payload(top_k=0),
        ):
            with self.subTest(payload=payload):
                response = self.client.post("/questions/stream", json=payload)
                self.assertEqual(response.status_code, 422)
        self.query.assert_not_called()
        self.assertEqual(self.count(), 0)
        response = self.client.post("/questions/stream", json=self.payload())
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/event-stream", response.headers["content-type"])
        self.assertEqual(response.headers["cache-control"], "no-store, no-cache, no-transform")
        self.assertEqual(response.headers["x-accel-buffering"], "no")
        self.assertEqual(self.count(), 2)

    def test_clarify_and_no_context_skip_unperformed_stages(self):
        self.query.return_value = QueryProcessingResult("clarify", None, "Which subject?", False, 1)
        frames = self.stream(self.payload())
        self.assertEqual([data["stage"] for name, data in frames if name == "progress"], ["query", "validation"])
        self.retrieval.assert_not_called(); self.model.assert_not_called()
        self.query.return_value = QueryProcessingResult("search", "Question", None, False, 1)
        self.retrieval.return_value = []
        frames = self.stream(self.payload())
        self.assertEqual([data["stage"] for name, data in frames if name == "progress"], ["query", "retrieval", "validation"])
        self.model.assert_not_called()
        self.assertEqual(self.count(), 4)

    def test_invalid_citations_provider_and_commit_failures_rollback_with_safe_error(self):
        for failure in ("citation", "provider", "commit"):
            with self.subTest(failure=failure):
                self.answers = iter(["Unverified [9]." if failure == "citation" else "Valid [1]."])
                if failure == "provider":
                    self.model.side_effect = RuntimeError("private secret")
                if failure == "commit":
                    with patch("sqlalchemy.orm.Session.commit", side_effect=RuntimeError("private secret")):
                        frames = self.stream(self.payload())
                else:
                    frames = self.stream(self.payload())
                self.model.side_effect = None
                self.assertEqual(frames[-1][0], "error")
                self.assertNotIn("private secret", json.dumps(frames))
                self.assertFalse(any(name == "result" for name, _ in frames))
                self.assertEqual(self.count(), 0)

    def test_auth_ownership_and_existing_conversation_persistence(self):
        payload = self.payload(conversation_id=str(uuid4()))
        self.assertEqual(self.stream(payload)[-1][1]["status"], 404)
        self.query.assert_not_called()
        first = self.stream(self.payload())[-1][1]["response"]
        self.answers = iter(["Follow-up [1]."])
        frames = self.stream(self.payload(conversation_id=first["conversation_id"]))
        self.assertEqual(frames[-1][1]["response"]["conversation_id"], first["conversation_id"])
        self.assertEqual(len(self.query.call_args.args[1]), 2)
        self.assertEqual(self.count(), 4)
        other = self.user
        app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(uuid4())
        self.assertEqual(self.stream(self.payload(conversation_id=first["conversation_id"]))[-1][1]["status"], 404)
        del app.dependency_overrides[get_authenticated_user]
        self.assertEqual(self.client.post("/questions/stream", json=self.payload()).status_code, 401)
        self.assertIsNotNone(other)

    def test_connection_close_during_provider_rolls_back_and_retry_reuses_request(self):
        entered, release, finished = Event(), Event(), Event()
        original_factory = self.sessions
        def factory():
            session = original_factory()
            close = session.close
            def tracked_close():
                close(); finished.set()
            session.close = tracked_close
            return session
        def model(_prompt):
            entered.set()
            release.wait(3)
            return "Answer [1]."
        self.model.return_value = GroundedModelStub(model)
        payload = self.payload()
        async def run():
            response = await stream_question(ProgressQuestionRequest(**payload), AuthenticatedUser(self.user))
            iterator = response.body_iterator
            await iterator.__anext__()
            try:
                # A progress frame may arrive before the worker enters the model.
                self.assertTrue(await asyncio.to_thread(entered.wait, 3))
            finally:
                await iterator.aclose()
                release.set()
            self.assertTrue(await asyncio.to_thread(finished.wait, 3))
        with patch("rag.router.SessionLocal", side_effect=factory):
            asyncio.run(run())
        self.assertEqual(self.count(), 0)
        self.model.return_value = GroundedModelStub(lambda _: "Recovered [1].")
        self.assertEqual(self.stream(payload)[-1][0], "result")
        self.assertEqual(self.count(), 2)

    def test_concurrent_reconnects_serialize_and_commit_only_one_pair(self):
        from concurrent.futures import ThreadPoolExecutor
        entered, release = Event(), Event()
        def model(_prompt):
            entered.set()
            release.wait(3)
            return "One answer [1]."
        self.model.return_value = GroundedModelStub(model)
        payload = self.payload()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.stream, payload)
            self.assertTrue(entered.wait(3))
            second = pool.submit(self.stream, payload)
            release.set()
            self.assertEqual(first.result(timeout=5)[-1], second.result(timeout=5)[-1])
        self.query.assert_called_once()
        self.assertEqual(self.count(), 2)

    def test_concurrent_new_questions_keep_distinct_owned_histories(self):
        from concurrent.futures import ThreadPoolExecutor
        from rag.router import answer_question

        entered, release = Event(), Event()
        first_payload = self.payload(question="Câu hỏi A")
        second_payload = self.payload(question="Câu hỏi B")

        def delay_first(session, question, **options):
            if question == first_payload["question"]:
                entered.set()
                self.assertTrue(release.wait(10))
            return answer_question(session, question, **options)

        self.model.return_value = GroundedModelStub(lambda _: "Validated answer [1].")
        with (
            patch("rag.router.answer_question", side_effect=delay_first),
            patch("rag.conversation_router.SessionLocal", self.sessions),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first = pool.submit(self.stream, first_payload)
            try:
                self.assertTrue(entered.wait(5))
                second = pool.submit(self.stream, second_payload).result(timeout=8)[-1]
                self.assertEqual(second[0], "result")
                self.assertFalse(first.done())
            finally:
                release.set()
            first_result = first.result(timeout=8)[-1]
            self.assertEqual(first_result[0], "result")
            results = (first_result[1]["response"], second[1]["response"])
            listing = self.client.get("/conversations")
            self.assertEqual(listing.status_code, 200)
            self.assertEqual({item["id"] for item in listing.json()}, {result["conversation_id"] for result in results})
            self.assertNotEqual(results[0]["conversation_id"], results[1]["conversation_id"])
            for payload, result in zip((first_payload, second_payload), results, strict=True):
                history = self.client.get(f"/conversations/{result['conversation_id']}/messages")
                self.assertEqual(history.status_code, 200)
                self.assertEqual([(item["role"], item["content"]) for item in history.json()], [
                    ("user", payload["question"]), ("assistant", result["answer"]),
                ])
        self.assertEqual(self.count(), 4)

    def test_stop_before_first_token_replays_and_other_user_cannot_stop(self):
        from concurrent.futures import ThreadPoolExecutor
        from rag.router import stop_question
        from fastapi import HTTPException
        from uuid import UUID

        entered, release = Event(), Event()
        def retrieve(*args, **kwargs):
            entered.set()
            release.wait(5)
            return [self.chunk]
        self.retrieval.side_effect = retrieve
        payload = self.payload(question="xin chào?")
        path = f"/questions/{payload['request_id']}/stop"
        with ThreadPoolExecutor() as pool:
            streaming = pool.submit(self.stream, payload)
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaises(HTTPException) as denied:
                    stop_question(UUID(payload["request_id"]), AuthenticatedUser(uuid4()))
                self.assertEqual(denied.exception.status_code, 404)
                stopped = self.client.post(path).json()
                self.assertEqual((stopped["status"], stopped["answer"], stopped["progress_stage"]),
                                 ("stopped", "", "retrieval"))
                self.assertEqual(self.client.post(path).json(), stopped)
            finally:
                release.set()
            self.assertEqual(streaming.result(timeout=5)[-1][1]["response"], stopped)
        self.model.assert_not_called()
        self.assertEqual(self.stream(payload)[-1][1]["response"], stopped)
        self.assertEqual(self.count(), 2)
        with patch("rag.conversation_router.SessionLocal", new=self.sessions):
            history = self.client.get(f"/conversations/{stopped['conversation_id']}/messages").json()
        self.assertEqual((history[-2]["role"], history[-2]["content"]), ("user", "xin chào?"))
        self.assertEqual(history[-1]["status"], "stopped")
        with patch("rag.qa.process_query", side_effect=AssertionError("Chat history is not evidence")):
            recall = self.stream(self.payload(
                question="Tớ vừa chat cái gì?", conversation_id=stopped["conversation_id"],
            ))
        self.assertEqual(recall[-1][0], "result")
        self.assertEqual(recall[-1][1]["response"]["answer"], NO_CONTEXT_MESSAGE)
        following = self.stream(self.payload(conversation_id=stopped["conversation_id"]))
        self.assertEqual(following[-1][0], "result")
        completed = self.client.post(f"/questions/{following[-1][1]['request_id']}/stop").json()
        self.assertEqual(completed, following[-1][1]["response"])
        self.assertEqual(self.count(), 6)

    def test_chat_messages_cannot_be_used_as_evidence(self):
        previous = "Xin chào?\n" + "Nội dung có  hai khoảng trắng. " * 210 + "Hết!"
        self.answers = iter(["Validated answer [1]."] * 3)
        first = self.stream(self.payload(question="Tin nhắn cũ"))[-1][1]["response"]
        conversation_id = first["conversation_id"]
        self.stream(self.payload(question=previous, conversation_id=conversation_id))
        self.stream(self.payload(question="Tin nhắn mới hơn ở cuộc trò chuyện khác"))
        with patch("rag.qa.process_query", side_effect=AssertionError("Chat history is not evidence")):
            result = self.client.post("/questions", json=self.payload(
                question="Tin nhắn trước câu này tớ gửi là gì?", conversation_id=conversation_id,
            ))
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["answer"], NO_CONTEXT_MESSAGE)
        self.assertEqual(result.json()["sources"], [])

    def test_recall_as_first_message_returns_the_document_refusal(self):
        with patch("rag.qa.process_query", side_effect=AssertionError("Chat history is not evidence")):
            for question in ("Tớ vừa chat cái gì?", "Tin nhắn trước câu này tớ gửi là gì?"):
                with self.subTest(question=question):
                    event, frame = self.stream(self.payload(question=question))[-1]
                    self.assertEqual(event, "result", frame)
                    self.assertEqual(frame["response"]["answer"],
                                     NO_CONTEXT_MESSAGE)

    def test_stop_closes_socket_and_retains_only_public_text_for_rag_and_web(self):
        from config import settings
        from langchain_openai import ChatOpenAI
        from pydantic import SecretStr

        for route in ("rag", "web"):
            with self.subTest(route=route):
                closed = Event()
                sent = Event()
                requests = []
                class Provider(BaseHTTPRequestHandler):
                    def log_message(self, *args):
                        pass

                    def do_POST(self):
                        requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.end_headers()
                        if route == "rag":
                            events = [{"choices": [{"delta": {"content": '{"outcome":"answered","answer":"Draft',
                                                             "reasoning": "private-thinking"}}]}]
                        else:
                            events = [{"type": "response.output_text.annotation.added", "annotation": {
                                          "type": "url_citation", "url": "https://example.org/a", "title": "Found"}},
                                      {"type": "response.output_text.delta", "delta": "Draft"}]
                        for frame in events:
                            self.wfile.write(f"data: {json.dumps(frame)}\n\n".encode())
                        self.wfile.flush()
                        sent.set()
                        self.connection.settimeout(5)
                        if not self.connection.recv(1):
                            closed.set()

                with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
                    thread = Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    base = f"http://127.0.0.1:{server.server_port}"
                    payload = self.payload(web_search_enabled=True)
                    self.model.return_value = ChatOpenAI(model="fixture", api_key="local", base_url=base)
                    if route == "web":
                        self.query.return_value = QueryProcessingResult("search", None, None, False, 0,
                            include_internal=False, external_parts=(ExternalPart(route="web", question="Question"),))

                    async def run():
                        response = await stream_question(ProgressQuestionRequest(**payload), AuthenticatedUser(self.user))
                        frames = []

                        async def stop_after_delta():
                            self.assertTrue(await asyncio.to_thread(sent.wait, 4))
                            stopped = await asyncio.to_thread(self.client.post, f"/questions/{payload['request_id']}/stop")
                            self.assertEqual(stopped.status_code, 200, stopped.text)

                        task = asyncio.create_task(stop_after_delta()) if route == "rag" else None
                        async for frame in response.body_iterator:
                            frames.append(frame)
                            data = json.loads(frame.split("data: ", 1)[1])
                            if route == "web" and frame.startswith("event: partial") and data["answer"] == "Draft":
                                await stop_after_delta()
                        if task:
                            await task
                            self.assertNotIn("Draft", "".join(frames))
                        self.assertNotIn("private-thinking", "".join(frames))
                        return json.loads(frames[-1].split("data: ", 1)[1])["response"]

                    try:
                        with patch("rag.openrouter_streaming.OPENROUTER_API_BASE", base), patch.multiple(settings,
                            create=True, rag_web_search_enabled=True, rag_chat_provider="openrouter",
                            rag_generation_model="fixture", openrouter_api_key=SecretStr("offline"), openrouter_timeout_seconds=5):
                            result = asyncio.run(asyncio.wait_for(run(), timeout=10))
                    finally:
                        server.shutdown()
                        thread.join(timeout=2)
                self.assertTrue(closed.wait(1), "the upstream TCP connection remained open")
                self.assertTrue(requests[0]["stream"])
                self.assertEqual((result["status"], result["answer"], result["sources"]),
                                 ("stopped", "" if route == "rag" else "Draft", []))
                if route == "rag":
                    self.assertEqual(result["retrieved_sources"][0]["chunk_id"], str(self.chunk.chunk_id))
                else:
                    self.assertEqual(result["retrieved_web_sources"][0]["title"], "Found")
                self.assertEqual(self.stream(payload)[-1][1]["response"], result)


if __name__ == "__main__":
    unittest.main()
