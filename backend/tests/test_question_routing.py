"""Question routing through HTTP/SSE with SQLite and mocked Ollama model calls."""

from datetime import datetime
import json
import math
import unittest
from unittest.mock import Mock, patch
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
from httpx import AsyncClient
from ollama import ResponseError
from pydantic import SecretStr, ValidationError
from answer_fixture import GroundedModelStub
from sqlalchemy import select

import test_source_activation as fixture
from rag.external_answers import WEB_UNAVAILABLE
from rag.index_provenance import BASELINE_EMBEDDING_PROFILE, OLLAMA_EMBEDDING_PROFILE, OPENROUTER_EMBEDDING_PROFILE
from rag.langchain_pipeline import GroundedAnswer, NO_CONTEXT_MESSAGE, no_context_message
from rag.models import Chunk, Document, Message, QuestionTurn
from rag.openrouter_streaming import _answer_fragment
from rag.query_contract import ExternalPart
from rag.query_processing import process_query
from rag.weather_evidence import _STATION_DIRECTORY, requires_current_observation


PUBLIC = "thời tiết hôm nay ở TP.HCM"
WEB_URL = "https://grounding.example.test/weather?z=2&a=1"
WEB_TEXT = "TP.HCM có mưa rào cục bộ."
SUGGESTIONS = '<a href="https://www.google.com/search?q=thoi+tiet" target="_blank">Thời tiết</a>'


class QuestionRoutingTests(unittest.TestCase):
    def setUp(self):
        self.db = fixture.SourceActivationTests()
        self.db.setUp()
        self.addCleanup(self.db.doCleanups)
        self.user = uuid4()
        self.db.as_user(self.user)
        self.enterContext(patch.object(fixture.settings, "rag_web_search_enabled", True, create=True))
        self.query_model = Mock()
        self.plan = self.query_model.with_structured_output.return_value.invoke
        for target, value in (
            ("rag.qa.process_query", process_query),
            ("rag.query_processing._get_query_model", Mock(return_value=self.query_model)),
        ):
            p = patch(target, new=value)
            p.start()
            self.addCleanup(p.stop)

    def choose(self, *, internal=None, routes=(), majors=()):
        self.plan.return_value = {
            "action": "search",
            "standalone_query": internal,
            "include_internal": internal is not None,
            "major_queries": [{"major": major, "question": internal} for major in majors],
            "external_parts": [{"route": route, "question": question} for route, question in routes],
        }

    def seed(self, text):
        with self.db.sessions() as session:
            session.add(Document(
                filename="guide.txt", mime_type="text/plain", is_active=True,
                chunks=[Chunk(chunk_index=0, content=text, embedding=[1.] + [0.] * 767)],
            ))
            session.commit()

    def ask(self, question, **params):
        response = self.db.client.post("/questions", json={"question": question, **params})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def stream(self, payload):
        response = self.db.client.post("/questions/stream", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]

    def web_transport(self, *, status=200, cite=True, stream_citation=None, action_sources=False,
                      response_status="completed", answer=WEB_TEXT):
        calls = []

        def respond(request):
            self.assertEqual(str(request.url), "https://openrouter.ai/api/v1/responses")
            calls.append(json.loads(request.content))
            if status != 200:
                return httpx.Response(status, json={"error": "private detail"})
            annotations = [{"type": "url_citation", "url": WEB_URL, "title": "Nguồn công khai"}] if cite else []
            annotations.append({"type": "url_citation", "url": "http://127.0.0.1/private"})
            item = {
                "type": "message", "role": "assistant",
                "content": [{"type": "output_text", "text": answer, "annotations": annotations}],
            }
            result = {"status": response_status, "output": [item]}
            if response_status == "incomplete":
                result["incomplete_details"] = {"reason": "max_output_tokens"}
            if calls[-1].get("stream"):
                events = []
                if answer == "NO_EVIDENCE":
                    events.extend({"type": "response.output_text.delta", "delta": delta}
                                  for delta in ("NO_", "EVIDENCE"))
                index = int(action_sources)
                if action_sources:
                    tool = {"type": "web_search_call", "action": {"sources": [{"url": "https://tool.example.test"}]}}
                    result["output"].insert(0, tool)
                    events.append({"type": "response.output_item.done", "output_index": 0, "item": tool})
                citation = {"type": "url_citation", "url": WEB_URL, "title": "Nguồn công khai"}
                if stream_citation == "added":
                    events.append({"type": "response.output_text.annotation.added", "output_index": index,
                                   "content_index": 0, "annotation": citation})
                if stream_citation == "done":
                    events.append({"type": "response.output_item.done", "output_index": index, "item": {
                        **item, "content": [{**item["content"][0], "annotations": [citation]}],
                    }})
                events.append({"type": f"response.{response_status}", "response": result})
                return httpx.Response(200, content="".join(f"data: {json.dumps(event)}\n\n" for event in events))
            return httpx.Response(200, json=result)

        client = httpx.Client(transport=httpx.MockTransport(respond))
        self.addCleanup(client.close)
        self.enterContext(patch("rag.external_answers.httpx.post", client.post))
        self.enterContext(patch("rag.openrouter_streaming.httpx.AsyncClient", return_value=AsyncClient(
            transport=httpx.MockTransport(respond))))
        from config import settings

        self.enterContext(patch.multiple(
            settings, create=True,
            rag_web_search_enabled=True, rag_chat_provider="openrouter",
            rag_generation_model="openai/gpt-4.1-mini",
            openrouter_api_key=SecretStr("offline-fixture"), openrouter_timeout_seconds=5,
            rag_generation_temperature=0.15, rag_diverse_generation_temperature=0.8,
        ))
        return calls

    def test_unsupported_external_routes_are_rejected(self):
        for route in ("general", "clarify"):
            with self.subTest(route=route), self.assertRaises(ValidationError):
                ExternalPart(route=route, question="Có bao nhiêu cấp độ gió?")

    def test_legacy_general_text_is_preserved_but_not_passed_to_new_questions(self):
        question = "Có bao nhiêu cấp độ gió?"
        self.choose(internal=question)
        first = self.ask(question)
        conversation = first["conversation_id"]
        legacy = "**Kiến thức chung**\n\nCó 12 cấp gió từ cấp 0 đến cấp 12."
        with self.db.sessions.begin() as session:
            row = session.scalar(select(Message).where(Message.role == "assistant"))
            row.content = legacy
        self.plan.return_value = {"action": "clarify", "clarification": "Có 12 cấp gió, đúng không?"}
        result = self.ask(question, conversation_id=conversation)
        self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
        self.assertNotIn("12 cấp gió", self.plan.call_args.args[0].to_string())
        history = self.db.client.get(f"/conversations/{conversation}/messages").json()
        self.assertEqual(history[1]["content"], legacy)
        self.assertEqual(history[-1]["content"], NO_CONTEXT_MESSAGE)
        self.db.model.assert_not_called()

    def test_unrelated_document_cannot_validate_a_wind_answer_even_with_a_citation(self):
        calls = self.web_transport()
        question = "Có bao nhiêu cấp độ gió?"
        self.choose(internal=question)
        self.seed("Học phần WEB-RAG-01 học kỳ 5.")
        self.db.model.return_value = GroundedModelStub(lambda _: "Có 12 cấp gió [1].")
        frames = self.stream({"question": question, "request_id": str(uuid4())})
        result = frames[-1]["response"]
        self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
        self.assertEqual(result["sources"], [])
        self.assertNotIn("12 cấp gió", str(frames))
        self.assertFalse(calls)

    def test_wind_question_uses_only_document_evidence_until_web_is_enabled(self):
        calls = self.web_transport(answer="Thang Beaufort có 13 cấp.")
        question = "Có bao nhiêu cấp độ gió?"
        self.choose(internal=question)
        first = self.ask(question)
        self.assertIn("Web search enabled for this turn: False", self.plan.call_args.args[0].to_string())
        self.assertEqual(first["answer"], NO_CONTEXT_MESSAGE)
        self.assertEqual(first["sources"], [])
        self.db.model.assert_not_called()
        self.choose(routes=[("web", question)])
        payload = {"question": question, "conversation_id": first["conversation_id"], "request_id": str(uuid4())}
        frames = self.stream(payload)
        self.assertEqual(frames[-1]["response"]["answer"], NO_CONTEXT_MESSAGE)
        self.assertNotIn("Kiến thức chung", str(frames))
        self.assertFalse(calls)
        self.assertNotIn("web_search", [f.get("stage") for f in frames])
        enabled = self.ask(question, web_search_enabled=True)
        self.assertIn("Web search enabled for this turn: True", self.plan.call_args.args[0].to_string())
        self.assertEqual(enabled["web_answer"]["text"], "Thang Beaufort có 13 cấp.")
        self.assertEqual(len(calls), 1)

    def test_wind_question_can_be_answered_from_a_real_upload_without_web(self):
        question = "Có bao nhiêu cấp độ gió?"
        self.choose(internal=question)
        self.db.seed(content="Thang Beaufort có 13 cấp.".encode())
        self.db.model.return_value = GroundedModelStub(lambda _: "Thang Beaufort có 13 cấp [1].")
        result = self.ask(question)
        self.assertEqual(result["answer"], "Thang Beaufort có 13 cấp [1].")
        self.assertTrue(result["sources"][0]["source_file_version_id"])
        self.assertNotIn("web_answer", result)

    def test_weather_without_web_uses_only_the_document_refusal_across_turns(self):
        calls = self.web_transport()
        first = "Thời tiết hôm nay thế nào"
        # The planner may add punctuation, so its excerpt is not verbatim.
        self.choose(routes=[("web", first + "?")])
        self.plan.return_value["external_parts"][0]["clarification"] = "Bạn muốn xem thời tiết ở đâu?"
        result = self.ask(first)
        self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
        self.assertEqual(result["sources"], [])
        conversation = result["conversation_id"]
        second = "Thời tiết ở đồng tháp thời điểm nóng nhất là bao nhiêu độ"
        self.choose(routes=[("web", second)])
        request_id = uuid4()
        payload = {"question": second, "conversation_id": conversation, "request_id": str(request_id)}
        frames = self.stream(payload)
        response = frames[-1]["response"]
        self.assertEqual(response["answer"], NO_CONTEXT_MESSAGE)
        self.assertEqual(response["sources"], [])
        self.assertNotIn("web_answer", response)
        self.assertNotIn("web_search", [f.get("stage") for f in frames])
        self.assertEqual(self.stream(payload)[-1]["response"], response)
        history = self.db.client.get(f"/conversations/{conversation}/messages").json()
        self.assertEqual([m["content"] for m in history if m["role"] == "assistant"], [NO_CONTEXT_MESSAGE] * 2)
        with self.db.sessions() as session:
            turn = session.get(QuestionTurn, (self.user, request_id))
            self.assertEqual(turn.reasons, ["search_disabled"])
            self.assertNotIn("web", turn.executed_routes)
            self.assertIsNone(session.get(Message, turn.assistant_message_id).pending_web_question)
        self.assertFalse(calls)

    def test_missing_information_uses_current_turn_language(self):
        self.web_transport()
        conversation = {}
        for question, expected in (
            ("Thời tiết hôm nay thế nào", NO_CONTEXT_MESSAGE),
            ("What is the weather in Hanoi today?", no_context_message("en")),
            ("Thời tiết ở Đồng Tháp hôm nay thế nào?", NO_CONTEXT_MESSAGE),
        ):
            self.choose(routes=[("web", question)])
            result = self.ask(question, **conversation)
            self.assertEqual(result["answer"], expected)
            conversation = {"conversation_id": result["conversation_id"]}
        self.assertEqual(no_context_message("ja"), NO_CONTEXT_MESSAGE)

    def test_empty_inventory_and_public_question_have_no_extra_heading(self):
        self.assertEqual(self.ask("VLU có bao nhiêu ngành?")["answer"], NO_CONTEXT_MESSAGE)
        question = "Nguồn gốc của thuật ngữ này là gì?"
        self.choose(routes=[("web", question)])
        self.assertEqual(self.ask(question)["answer"], NO_CONTEXT_MESSAGE)

    def test_no_answer_from_documents_and_web_returns_one_refusal(self):
        calls = self.web_transport(answer="NO_EVIDENCE")
        internal = "Quy định nghỉ học VLU"
        self.choose(internal=internal, routes=[("web", PUBLIC)])
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                result = self.ask(f"{internal} và {PUBLIC}", web_search_enabled=enabled)
                self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
                self.assertEqual(result["sources"], [])
                self.assertNotIn("web_answer", result)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["input"][-1]["content"], PUBLIC)

    def test_web_permission_is_owned_persisted_and_independent_of_temperature(self):
        calls = self.web_transport()
        question = "Tìm nguồn công khai giải thích cảm biến nhiệt độ hoạt động thế nào?"
        self.choose(routes=[("web", question)])
        first = self.ask(question)
        conversation = first["conversation_id"]
        self.assertEqual(NO_CONTEXT_MESSAGE, first["answer"])
        self.assertEqual(calls, [])
        self.assertEqual(NO_CONTEXT_MESSAGE, self.ask(
            question, conversation_id=conversation, web_search_enabled=True,
        )["answer"])
        self.assertEqual(calls, [])
        path = f"/conversations/{conversation}"
        self.assertEqual(self.db.client.patch(path, json={"web_search_enabled": None}).status_code, 422)
        patch_response = self.db.client.patch(path, json={"web_search_enabled": True})
        self.assertEqual(patch_response.status_code, 200)
        self.assertTrue(patch_response.json()["web_search_enabled"])
        payload = {"question": question, "conversation_id": conversation, "request_id": str(uuid4())}
        frames = self.stream(payload)
        self.assertEqual([frame["stage"] for frame in frames if "stage" in frame], ["query", "web_search", "validation"])
        result = frames[-1]["response"]
        self.assertEqual(result["web_answer"], {"text": WEB_TEXT, "sources": [{"title": "Nguồn công khai", "url": WEB_URL}]})
        self.assertEqual(calls[0]["input"][-1]["content"], question)
        self.assertEqual(calls[0]["tools"][0]["type"], "openrouter:web_search")
        self.assertEqual(calls[0]["temperature"], 0.15)
        self.assertEqual(self.stream(payload)[-1]["response"], result)
        self.assertEqual(len(calls), 1)
        history = self.db.client.get(f"{path}/messages").json()
        self.assertEqual(history[-1]["web_answer"], result["web_answer"])
        switched = self.ask(question, diverse_answers=True)
        self.assertEqual(NO_CONTEXT_MESSAGE, switched["answer"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.db.client.patch(path, json={"web_search_enabled": False}).status_code, 200)
        self.assertEqual(NO_CONTEXT_MESSAGE, self.ask(question, conversation_id=conversation)["answer"])
        self.assertEqual(len(calls), 1)

    def test_web_clarification_uses_only_saved_public_question_and_new_detail(self):
        calls = self.web_transport()
        question = "Thời tiết hôm nay?"
        self.choose(routes=[("web", question)])
        self.plan.return_value["external_parts"][0]["clarification"] = "Bạn muốn xem thời tiết ở đâu?"
        first = self.ask(question, web_search_enabled=True)
        self.assertEqual(first["answer"], "Bạn muốn xem thời tiết ở đâu?")
        self.assertEqual(calls, [])
        detail = "TP.HCM"
        self.choose(routes=[("web", detail)])
        self.plan.return_value["external_parts"][0]["use_web_context"] = True
        self.assertIn("nêu riêng", self.ask(detail, web_search_enabled=True)["answer"])
        self.assertEqual(calls, [])
        result = self.ask(detail, conversation_id=first["conversation_id"])
        self.assertIn("web_answer", result)
        self.assertEqual(calls[0]["input"][-1]["content"], "Thời tiết hôm nay?\nChi tiết người dùng vừa xác nhận: TP.HCM")

    def test_web_provider_failure_does_not_replace_internal_evidence(self):
        calls = self.web_transport(status=503)
        internal = "Quy định nghỉ học VLU"
        self.seed("Quy định nghỉ học VLU: xin phép trước buổi học.")
        self.db.model.return_value = GroundedModelStub(lambda _: "Xin phép trước buổi học [1].")
        self.choose(internal=internal, routes=[("web", PUBLIC)])
        question = f"{internal} và {PUBLIC}"
        disabled = self.ask(question)
        self.assertIn("Xin phép trước buổi học [1]", disabled["answer"])
        self.assertNotIn("Thông tin cập nhật từ web", disabled["answer"])
        self.assertNotIn(WEB_UNAVAILABLE, disabled["answer"])
        self.assertFalse(calls)

        result = self.ask(question, web_search_enabled=True)
        self.assertIn("Xin phép trước buổi học [1]", result["answer"])
        self.assertIn(WEB_UNAVAILABLE, result["answer"])
        self.assertNotIn("Mở rộng tìm kiếm", result["answer"])
        self.assertEqual(disabled["sources"], result["sources"])
        self.assertNotIn("private detail", result["answer"])
        self.assertEqual(calls[0]["input"][-1]["content"], PUBLIC)
        self.choose(routes=[("web", internal)])
        self.assertIn("[1]", self.ask(internal, web_search_enabled=True)["answer"])
        self.assertEqual(len(calls), 1)

    def test_conflicting_daily_forecast_is_not_published(self):
        weather = "Thời tiết hiện tại ở Hà Nội như thế nào?"
        self.choose(routes=[("web", weather)])
        forecast = (
            "## Thời tiết cho Hà Nội\n"
            "Điều kiện hiện tại: Có mây, 68°F (20°C).\n"
            "* Thứ Sáu, tháng 12 11: Thấp: 63°F (17°C), Cao: 68°F (20°C)\n"
            "* Thứ Bảy, tháng 12 12: Thấp: 67°F (19°C), Cao: 72°F (22°C)\n"
            "Dự báo cho hôm nay, 11 tháng 12 năm 2026:\n"
            "- **Nhiệt độ cao nhất**: 25°C"
        )
        calls = self.web_transport(answer=forecast)
        with patch("rag.weather_evidence._read_bulletin", return_value=None):
            current_responses = [
                self.ask(weather, web_search_enabled=True),
                self.stream({"question": weather, "web_search_enabled": True, "request_id": str(uuid4())})[-1]["response"],
            ]
        for response in current_responses:
            self.assertEqual(NO_CONTEXT_MESSAGE, response["answer"])
            self.assertNotIn("web_answer", response)
            self.assertNotIn("25°C", response["answer"])
        self.assertEqual(len(calls), 2)
        forecast_question = "Dự báo thời tiết Hà Nội hôm nay thế nào?"
        self.choose(routes=[("web", forecast_question)])
        self.web_transport(answer=forecast.replace("25°C", "20°C"))
        self.assertEqual(self.ask(forecast_question, web_search_enabled=True)["web_answer"]["sources"][0]["url"], WEB_URL)

    def test_current_weather_uses_fresh_cited_bulletin_instead_of_provider_summary(self):
        weather = ("Theo Trung tâm Dự báo Khí tượng Thủy văn Quốc gia, "
                   "thời tiết hiện tại ở Hà Nội như thế nào?")
        self.choose(routes=[("web", weather)])
        station = "https://kttv.gov.vn/KttvsiteE/vi-VN/1/tp-ha-noi-w28.html"
        now = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
        bulletin = f"""<h1>Thời tiết Hoàn Kiếm (Tp Hà Nội)</h1>
            <div><a>Thời tiết hiện tại</a><div>Cập nhật: {now.strftime('%Hh%M %d/%m/%Y')}</div>
            <ul><li><div>Nhiệt độ</div><div>: 19°C</div></li>
            <li><div>Thời tiết</div><div>: Có mưa phùn</div></li><li><div>Độ ẩm</div><div>: 81</div></li></ul>
            <h2>Dự báo thời tiết 10 ngày tới</h2><div>Nhiệt độ: 25°C</div></div>""".encode()
        self.assertTrue(requires_current_observation(weather.replace("Thủy", "Thuỷ")))
        directory = (
            '<a href="https://other.example/weather-w3.html">Hoàn Kiếm (Tp Hà Nội)</a>'
            f'<a href="{station}">Hoàn Kiếm (Tp Hà Nội)</a>'
        ).encode()
        with patch("rag.weather_evidence._read_bulletin", side_effect=[directory, bulletin]) as read:
            calls = self.web_transport(status=503)
            frames = self.stream({"question": weather, "web_search_enabled": True, "request_id": str(uuid4())})
            self.assertEqual(frames[-1]["response"]["web_answer"]["sources"][0]["url"], station)
            self.assertIn("19°C, độ ẩm 81%", frames[-1]["response"]["web_answer"]["text"])
            self.assertEqual(calls, [])
            self.assertEqual([call.args[0] for call in read.call_args_list], [_STATION_DIRECTORY, station])

        only_invalid = weather + " Chỉ dùng nguồn weather-data.invalid."
        self.choose(routes=[("web", only_invalid)])
        with patch("rag.weather_evidence._read_bulletin") as read:
            self.web_transport(answer="Hà Nội 20°C.", cite=False)
            self.assertEqual(NO_CONTEXT_MESSAGE, self.ask(only_invalid, web_search_enabled=True)["answer"])
            read.assert_not_called()

        self.choose(routes=[("web", weather)])
        with patch("test_question_routing.WEB_URL", station + "?utm_source=openai"):
            calls = self.web_transport(answer="Hiện tại, ở Hà Nội vừa có mây, 20°C và độ ẩm 71%.")
            with patch("rag.weather_evidence._read_bulletin", return_value=bulletin) as read:
                first = self.ask(weather, web_search_enabled=True)
                streamed = self.stream({"question": weather, "web_search_enabled": True, "request_id": str(uuid4())})
                for result in (first, streamed[-1]["response"]):
                    reported = result["web_answer"]
                    self.assertIn("19°C, độ ẩm 81%", reported["text"])
                    self.assertIn("mưa phùn", reported["text"])
                    self.assertIn(now.strftime("%H:%M, %d/%m/%Y"), reported["text"])
                    self.assertNotIn("71%", reported["text"])
                    self.assertNotIn("25°C", reported["text"])
                    self.assertEqual([s["url"] for s in reported["sources"]], [station])
                self.assertEqual(result["sources"], [])
                self.assertEqual([call.args[0] for call in read.call_args_list], [_STATION_DIRECTORY, station] * 2)
            stale = bulletin.replace(now.strftime("%Hh%M %d/%m/%Y").encode(), b"04h 10/12/2020")
            with patch("rag.weather_evidence._read_bulletin", return_value=stale):
                self.assertEqual(NO_CONTEXT_MESSAGE, self.ask(weather, web_search_enabled=True)["answer"])
            wrong_station = bulletin.replace("Hoàn Kiếm (Tp Hà Nội)".encode(), "Hải Châu (Tp Đà Nẵng)".encode())
            with patch("rag.weather_evidence._read_bulletin", return_value=wrong_station):
                self.assertEqual(NO_CONTEXT_MESSAGE, self.ask(weather, web_search_enabled=True)["answer"])
            self.assertEqual(len(calls), 4)

        forecast = "Theo Trung tâm Dự báo Khí tượng Thủy văn Quốc gia, dự báo thời tiết Hà Nội ngày mai thế nào?"
        self.choose(routes=[("web", forecast)])
        with patch("rag.weather_evidence._read_bulletin") as read:
            self.web_transport(answer="Ngày mai nhiệt độ cao nhất 25°C.")
            self.assertIn("25°C", self.ask(forecast, web_search_enabled=True)["web_answer"]["text"])
            read.assert_not_called()

    def test_mixed_course_and_weather_survives_a_clarify_plan_with_web_disabled(self):
        internal = "Theo CTDT_K28, học phần CS-271 học ở học kỳ nào?"
        public = "hãy tra cứu thời tiết hiện tại ở Hà Nội và dẫn nguồn công khai."
        question = f"{internal} Ngoài ra, {public}"
        self.seed("Theo CTDT_K28, sinh viên học CS-271 vào học kỳ 4.")
        self.db.model.return_value = GroundedModelStub(lambda _: "Học kỳ 4 [1].")
        self.plan.return_value = {"action": "clarify", "clarification": "Bạn muốn tôi trả lời câu nào trước?"}
        calls = self.web_transport(status=503)

        off = self.ask(question)
        self.assertIn("Học kỳ 4 [1]", off["answer"])
        self.assertNotIn("Thông tin cập nhật từ web", off["answer"])
        self.assertEqual(len(off["sources"]), 1)
        self.assertFalse(calls)
        # Exercise the web provider error without an independent live station lookup.
        with patch("rag.external_answers.official_current_observation", return_value=None):
            on = self.ask(question, web_search_enabled=True)
        self.assertIn("Học kỳ 4 [1]", on["answer"])
        self.assertIn(WEB_UNAVAILABLE, on["answer"])
        self.assertEqual(on["sources"], off["sources"])
        self.assertEqual(calls[0]["input"][-1]["content"], public)
        self.assertEqual(len(calls), 1)

    def test_english_course_question_keeps_language_across_vietnamese_search_rewrite(self):
        self.seed("Theo CTDT_K28, học phần Vẽ kỹ thuật được bố trí ở học kỳ 4.")
        received = []
        en = "Which semester is Technical Drawing taught in according to CTDT_K28?"
        vi = "Trong CTDT_K28, học phần Vẽ kỹ thuật được dạy ở học kỳ nào?"
        self.db.model.return_value = GroundedModelStub(
            lambda prompt: received.append(prompt.to_messages()[0].content)
            or ("In CTDT_K28, Technical Drawing is taught in semester 4 [1]." if "entire answer in en." in received[-1]
                else "Theo CTDT_K28, Vẽ kỹ thuật học ở học kỳ 4 [1].")
        )
        self.choose(internal=vi)
        self.plan.return_value.update(search_query=vi, answer_language="vi")
        english = self.ask(en)
        vietnamese = self.ask(vi)
        self.assertIn("is taught in semester 4", english["answer"])
        self.assertIn("học kỳ 4", vietnamese["answer"])
        self.assertEqual(english["sources"], vietnamese["sources"])

    def test_web_answer_without_public_citations_reports_insufficient_evidence(self):
        self.web_transport(cite=False)
        self.choose(routes=[("web", PUBLIC)])
        result = self.ask(PUBLIC, web_search_enabled=True)
        self.assertEqual(NO_CONTEXT_MESSAGE, result["answer"])
        self.assertNotIn("web_answer", result)

    def test_stream_keeps_answer_citations_missing_from_completed_payload(self):
        for event in ("added", "done"):
            with self.subTest(event=event):
                self.web_transport(cite=False, action_sources=True, stream_citation=event)
                self.choose(routes=[("web", PUBLIC)])
                request_id = uuid4()
                frames = self.stream({"request_id": str(request_id), "question": PUBLIC, "web_search_enabled": True})
                result = frames[-1]["response"]
                self.assertEqual([source["url"] for source in result["web_answer"]["sources"]], [WEB_URL])
                with self.db.sessions() as session:
                    self.assertEqual(session.scalar(select(QuestionTurn).where(
                        QuestionTurn.request_id == request_id)).outcome, "answered")

    def test_tool_results_do_not_count_as_citations(self):
        self.web_transport(cite=False, action_sources=True)
        self.choose(routes=[("web", PUBLIC)])
        frames = self.stream({"request_id": str(uuid4()), "question": PUBLIC, "web_search_enabled": True})
        self.assertEqual(NO_CONTEXT_MESSAGE, frames[-1]["response"]["answer"])
        self.assertNotIn("web_answer", frames[-1]["response"])
        self.assertTrue(any(
            frame.get("retrieved_web_sources", [{}])[0].get("url") == "https://tool.example.test"
            for frame in frames if frame.get("retrieved_web_sources")
        ))

    def test_stream_does_not_expose_model_refusals(self):
        for outcome in ("insufficient_evidence", "unavailable"):
            raw = json.dumps({"outcome": outcome, "answer": "An alternative refusal."})
            self.assertEqual(_answer_fragment(raw[:-2]), "")
            self.assertEqual(_answer_fragment(raw), "")
        self.assertEqual(_answer_fragment('{"outcome":"answered","answer":"OK"}'), "OK")

    def test_web_insufficiency_records_specific_reasons(self):
        cases = [
            ({"response_status": "incomplete"}, "web_output_token_limit"),
            ({"answer": ""}, "web_empty_answer"),
            ({"answer": "NO_EVIDENCE"}, "web_model_no_evidence"),
            ({"cite": False}, "web_citations_filtered"),
        ]
        for params, reason in cases:
            with self.subTest(reason=reason):
                self.web_transport(**params)
                self.choose(routes=[("web", PUBLIC)])
                request_id = uuid4()
                frames = self.stream({"request_id": str(request_id), "question": PUBLIC, "web_search_enabled": True})
                self.assertEqual(NO_CONTEXT_MESSAGE, frames[-1]["response"]["answer"])
                self.assertFalse(any("NO_" in frame.get("answer", "") for frame in frames))
                with self.db.sessions() as session:
                    self.assertEqual(session.scalar(select(QuestionTurn).where(
                        QuestionTurn.request_id == request_id)).reasons, [reason])

    def test_deployment_can_disable_web_search_for_all_conversations(self):
        calls = self.web_transport()
        self.choose(routes=[("web", PUBLIC)])
        with patch("config.settings.rag_web_search_enabled", False):
            result = self.ask(PUBLIC, web_search_enabled=True)
        self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
        self.assertEqual(calls, [])

    def test_server_disabled_web_never_requests_more_public_details(self):
        calls = self.web_transport()
        question = "Thời tiết hôm nay?"
        with patch("config.settings.rag_web_search_enabled", False):
            self.choose(routes=[("web", question)])
            self.plan.return_value["external_parts"][0]["clarification"] = "Bạn muốn xem thời tiết ở đâu?"
            result = self.ask(question, web_search_enabled=True)
            self.assertIn("Web search enabled for this turn: False", self.plan.call_args.args[0].to_string())
            self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
            self.plan.return_value = {"action": "clarify", "clarification": "Bạn muốn xem thời tiết ở đâu?"}
            result = self.ask(question, conversation_id=result["conversation_id"])
            self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
        self.assertFalse(calls)

    def test_internal_missing_stays_internal_even_with_freshness_request(self):
        question = "Quy định nghỉ học mới nhất của VLU?"
        self.choose(internal=question)
        result = self.ask(question)
        self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
        self.assertEqual(result["sources"], [])

        self.seed("Quy chế nghỉ học VLU.")
        self.db.model.return_value = GroundedModelStub(lambda _: "Một suy đoán không có trích dẫn.")
        result = self.ask(question)
        self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
        self.assertNotIn("suy đoán", result["answer"])

    def test_internal_then_disabled_web_then_different_internal_major(self):
        self.seed("Ngành: Kiến trúc\nHọc phần: Đồ án")
        self.seed("Ngành: Ngôn ngữ Nhật\nHọc phần: Ngữ âm")
        self.db.model.return_value = GroundedModelStub(
            lambda prompt: "Ngữ âm [1]" if "Ngữ âm" in prompt.to_string() else "Đồ án [1]"
        )
        self.choose(internal="Kiến trúc học gì?", majors=("Kiến trúc",))
        first = self.ask("Kiến trúc học gì?")
        self.assertIn("Đồ án [1]", first["answer"])
        self.assertIn("document_id", first["sources"][0])

        question = "Vì sao bầu trời có màu xanh?"
        self.choose(routes=[("web", question)])
        refused = self.ask(question, conversation_id=first["conversation_id"])
        self.assertEqual(refused["answer"], NO_CONTEXT_MESSAGE)
        self.assertEqual(refused["sources"], [])
        self.assertNotIn("web_answer", refused)

        self.choose(internal="Ngôn ngữ Nhật học gì?", majors=("Ngôn ngữ Nhật",))
        last = self.ask("Còn ngành Ngôn ngữ Nhật?", conversation_id=first["conversation_id"])
        self.assertIn("Ngữ âm [1]", last["answer"])
        self.assertNotEqual(last["sources"][0]["document_id"], first["sources"][0]["document_id"])

    def test_history_and_replay_preserve_legacy_web_answer_and_saved_links(self):
        self.seed("Quy định VLU: xin phép nghỉ học trước buổi học.")
        self.choose(internal="Quy định nghỉ học VLU")
        self.db.model.return_value = GroundedModelStub(lambda _: "Nội bộ nguyên vẹn [1].")
        for operation in ("history", "replay"):
            with self.subTest(operation=operation):
                payload = {"question": "Quy định nghỉ học VLU", "request_id": str(uuid4())}
                result = self.stream(payload)[-1]["response"]
                with self.db.sessions() as session:
                    row = session.scalar(select(Message).where(Message.role == "assistant",
                                                                 Message.conversation_id == UUID(result["conversation_id"])))
                    row_id = row.id
                    row.content += f"\n\n**Thông tin cập nhật từ web**\n\n{WEB_TEXT} [2]"
                    row.citations = [*row.citations, {"kind": "web", "citation": 2, "url": WEB_URL,
                                                    "title": "Nguồn cũ", "search_suggestions_html": SUGGESTIONS}]
                    stored_content, stored_citations = row.content, row.citations
                    session.commit()
                if operation == "history":
                    history = self.db.client.get(f"/conversations/{result['conversation_id']}/messages")
                    self.assertEqual(history.status_code, 200)
                    message = history.json()[-1]
                    self.assertEqual(message["content"], stored_content)
                    self.assertEqual(message["citations"], stored_citations)
                else:
                    message = self.stream(payload)[-1]["response"]
                    self.assertEqual(message["answer"], stored_content)
                    self.assertEqual(message["sources"], result["sources"])
                    self.assertNotIn("grounding", message)
                self.assertEqual(message["web_answer"], {
                    "text": "", "sources": [{"title": "Nguồn cũ", "url": WEB_URL}],
                })
                with self.db.sessions() as session:
                    row = session.get(Message, row_id)
                    self.assertEqual((row.content, row.citations, row.web_answer), (stored_content, stored_citations, None))

    def test_mixed_public_and_partial_clarification_keep_the_internal_section(self):
        self.seed("Quy định VLU: xin phép trước khi nghỉ học.")
        self.db.model.return_value = GroundedModelStub(lambda _: "Hãy xin phép trước [1].")
        internal = "Quy định nghỉ học VLU"
        question = "Vì sao bầu trời xanh?"
        self.choose(internal=internal, routes=[("web", question)])
        result = self.ask(f"{internal} và {question}")
        self.assertEqual(result["answer"], "**Tài liệu nội bộ VLU**\n\nHãy xin phép trước [1].")
        self.assertEqual(len(result["sources"]), 1)
        self.assertNotIn("web_answer", result)

        weather = "Thời tiết hôm nay?"
        self.choose(internal=internal, routes=[("web", weather)])
        self.plan.return_value["external_parts"][0]["clarification"] = "Bạn muốn xem thời tiết ở đâu?"
        ambiguous = self.ask(f"{internal} và {weather}")
        self.assertIn("Hãy xin phép trước [1]", ambiguous["answer"])
        self.assertNotIn("Bạn muốn xem thời tiết ở đâu?", ambiguous["answer"])
        enabled = self.ask(f"{internal} và {weather}", web_search_enabled=True)
        self.assertIn("Bạn muốn xem thời tiết ở đâu?", enabled["answer"])

    def test_clarification_and_excerpts_that_fail_the_public_scope_check(self):
        self.plan.return_value = {"action": "clarify", "clarification": "Bạn muốn xem thời tiết ở đâu?"}
        self.assertEqual(self.ask("Thời tiết hôm nay?")["answer"], NO_CONTEXT_MESSAGE)
        self.assertEqual(self.ask("Thời tiết hôm nay?", web_search_enabled=True)["answer"],
                         "Bạn muốn xem thời tiết ở đâu?")
        self.choose(routes=[("web", "thời tiết ở địa điểm model lấy từ lịch sử")])
        self.assertEqual(self.ask("Thời tiết hôm nay?")["answer"], NO_CONTEXT_MESSAGE)
        self.assertIn("nêu riêng", self.ask("Thời tiết hôm nay?", web_search_enabled=True)["answer"])
        self.plan.return_value = {"action": "clarify", "clarification": "Bạn muốn hỏi học phần nào?"}
        self.assertEqual(self.ask("Môn dự báo thời tiết của VLU?")["answer"], "Bạn muốn hỏi học phần nào?")
        internal = "Lịch nghỉ VLU tuần này"
        self.choose(routes=[("web", internal)])
        self.assertEqual(self.ask(internal)["answer"], NO_CONTEXT_MESSAGE)

    def test_planner_failure_does_not_change_route(self):
        question = "Vì sao trời xanh?"
        self.plan.side_effect = ResponseError("classification provider private", status_code=503)
        result = self.db.client.post("/questions", json={"question": question})
        self.assertEqual(result.status_code, 503)
        self.assertNotIn("provider private", result.text)

    def test_mixed_sse_keeps_internal_evidence_when_web_is_unavailable(self):
        self.seed("Quy định VLU: xin phép nghỉ học trước buổi học.")
        internal = "Quy định nghỉ học VLU"
        self.choose(internal=internal, routes=[("web", PUBLIC)])
        self.db.model.return_value = GroundedModelStub(lambda _: "Cần xin phép trước buổi học [1].")
        request_id = uuid4()
        payload = {"question": f"{internal} và {PUBLIC}", "request_id": str(request_id)}
        frames = self.stream(payload)
        self.assertEqual([f["stage"] for f in frames if "stage" in f],
                         ["query", "retrieval", "generation", "validation"])
        response = frames[-1]["response"]
        self.assertIn("Cần xin phép trước buổi học [1]", response["answer"])
        self.assertNotIn("Thông tin cập nhật từ web", response["answer"])
        self.assertNotIn("grounding", response)
        self.assertEqual(len(response["sources"]), 1)
        with self.db.sessions() as session:
            turn = session.get(QuestionTurn, (self.user, request_id))
            self.assertIn("search_disabled", turn.reasons)
            self.assertNotIn("web", turn.executed_routes)

    def test_local_duplicate_of_internal_clause_is_not_sent_to_web(self):
        question = "WEB-RAG-01 học kỳ mấy và cần hoàn thành môn nào trước?"
        self.seed("WEB-RAG-01 học vào học kỳ 5, sau học phần Cơ sở dữ liệu.")
        self.choose(internal=question, routes=[("web", "cần hoàn thành môn nào trước?")])
        self.db.model.return_value = GroundedModelStub(lambda _: "Học kỳ 5, sau môn Cơ sở dữ liệu [1].")
        with patch("rag.qa.uses_ollama_embeddings", return_value=True):
            result = self.stream({"question": question, "request_id": str(uuid4())})[-1]["response"]
        self.assertEqual(result["answer"], "Học kỳ 5, sau môn Cơ sở dữ liệu [1].")
        self.assertEqual(len(result["sources"]), 1)

    def test_local_course_and_its_followup_stay_in_rag_after_an_incorrect_public_plan(self):
        initial = "WEB-RAG-01 học vào học kỳ mấy và cần hoàn thành môn nào trước?"
        followup = "Theo tài liệu hiện hành, học phần này học vào kỳ mấy?"
        self.seed("WEB-RAG-01 học vào học kỳ 5, sau học phần Cơ sở dữ liệu.")
        self.db.model.return_value = GroundedModelStub(lambda _: "Học kỳ 5 [1].")
        self.choose(routes=[("web", initial)])
        with patch("rag.qa.uses_ollama_embeddings", return_value=True):
            first = self.ask(initial)
            self.choose(internal=initial, routes=[("web", followup)])
            result = self.ask(followup, conversation_id=first["conversation_id"])
        self.assertEqual(first["answer"], "Học kỳ 5 [1].")
        self.assertEqual(result["answer"], "Học kỳ 5 [1].")

    def test_short_course_code_keeps_the_lab_question_in_its_pdf(self):
        question = "NET-214 chạy lab buổi nào, phòng mấy ạ?"
        rewritten = "NET-214 chạy lab buổi nào, phòng mấy?"
        self.seed("Buổi thực hành NET-214 diễn ra tại phòng K320 vào chiều thứ Năm.")
        self.db.model.return_value = GroundedModelStub(lambda _: "Chiều thứ Năm tại K320 [1].")
        with patch("rag.qa.uses_ollama_embeddings", return_value=True):
            for internal in (rewritten, None):
                with self.subTest(internal=internal):
                    self.choose(internal=internal, routes=[("web", question)])
                    result = self.stream({"question": question, "request_id": str(uuid4())})[-1]["response"]
                    self.assertEqual(result["answer"], "Chiều thứ Năm tại K320 [1].")
                    self.assertEqual(len(result["sources"]), 1)

    def test_openrouter_course_misclassified_as_major_searches_course_documents(self):
        question = "Học phí của WEB-RAG-01 là bao nhiêu?"
        self.seed("WEB-RAG-01 học vào học kỳ 5, sau học phần Cơ sở dữ liệu.")
        self.choose(internal=question, majors=("WEB-RAG-01",))
        self.db.model.return_value = GroundedModelStub(
            lambda _: GroundedAnswer(outcome="insufficient_evidence", answer="")
        )
        with patch("rag.qa.uses_openrouter_embeddings", return_value=True):
            result = self.stream({"question": question, "request_id": str(uuid4())})[-1]["response"]
        self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
        self.assertNotIn(question, result["answer"])
        self.assertEqual(result["sources"], [])

    def test_short_public_identifier_does_not_turn_into_a_course(self):
        question = "ISO-9001 là tiêu chuẩn gì?"
        self.choose(routes=[("web", question)])
        with patch("rag.qa.uses_ollama_embeddings", return_value=True):
            result = self.ask(question)
        self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
        self.assertEqual(result["sources"], [])

    def test_course_lab_clause_stays_internal_after_rewriting(self):
        question = "NET-214 chạy lab buổi nào, phòng mấy ạ?"
        self.seed("Buổi thực hành NET-214 diễn ra tại phòng K320 vào chiều thứ Năm.")
        self.db.model.return_value = GroundedModelStub(lambda _: "Chiều thứ Năm tại K320 [1].")
        for rewritten, excerpt in (
            ("NET-214 chạy lab buổi nào, phòng mấy?", "chạy lab buổi nào, phòng mấy ạ?"),
            ("Lịch thực hành và phòng học của NET-214?", "chạy lab buổi nào, phòng mấy ạ?"),
            ("NET-214 chạy lab buổi nào, phòng mấy?", "phòng mấy ạ?"),
        ):
            with self.subTest(rewritten=rewritten, excerpt=excerpt):
                self.choose(internal=rewritten, routes=[("web", excerpt)])
                with patch("rag.qa.uses_ollama_embeddings", return_value=True):
                    result = self.stream({"question": question, "request_id": str(uuid4())})[-1]["response"]
                self.assertEqual(result["answer"], "Chiều thứ Năm tại K320 [1].")
                self.assertEqual([row["citation"] for row in result["sources"]], [1])

    def test_mixed_course_only_sends_public_excerpt_to_opted_in_web(self):
        internal = "NET-214 thực hành ở phòng nào?"
        public = "tại sao bầu trời có màu xanh?"
        question = f"{internal} Ngoài ra, {public}"
        self.seed("Buổi thực hành NET-214 diễn ra tại phòng K320.")
        self.db.model.return_value = GroundedModelStub(lambda _: "Phòng K320 [1].")
        calls = self.web_transport()
        self.choose(internal=internal, routes=[("web", public.capitalize())])
        with patch("rag.qa.uses_ollama_embeddings", return_value=True):
            result = self.stream({"question": question, "request_id": str(uuid4())})[-1]["response"]
        self.assertIn("Phòng K320 [1].", result["answer"])
        self.assertNotIn("web_answer", result)
        self.assertEqual(len(result["sources"]), 1)
        self.assertEqual(calls, [])
        self.ask(question, web_search_enabled=True)
        self.assertEqual(calls[0]["input"][-1], {"role": "user", "content": public})

    def test_mixed_course_omits_unsupported_public_academic_question(self):
        internal = "Cho mình biết lịch thực hành NET-214"
        public = "và một học kỳ ở Mỹ thường dài bao lâu?"
        self.seed("Buổi thực hành NET-214 diễn ra tại phòng K320.")
        self.db.model.return_value = GroundedModelStub(lambda _: "Phòng K320 [1].")
        self.choose(internal=internal, routes=[("web", public)])
        with patch("rag.qa.uses_ollama_embeddings", return_value=True):
            result = self.stream({"question": f"{internal} {public}", "request_id": str(uuid4())})[-1]["response"]
        self.assertIn("Phòng K320 [1].", result["answer"])
        self.assertNotIn("web_answer", result)

    def test_openrouter_recovers_a_clear_mixed_question_from_clarify(self):
        internal = "NET-214 thực hành ở phòng nào?"
        public = "Ngoài ra, tại sao bầu trời có màu xanh?"
        self.seed("Buổi thực hành NET-214 diễn ra tại phòng K320.")
        self.db.model.return_value = GroundedModelStub(lambda _: "Phòng K320 [1].")
        self.plan.return_value = {
            "action": "clarify", "clarification": "Bạn muốn hỏi về phần nào?",
            "external_parts": [{"route": "web", "question": public}],
        }
        with patch("rag.qa.uses_openrouter_embeddings", return_value=True):
            result = self.stream({"question": f"{internal} {public}", "request_id": str(uuid4())})[-1]["response"]
        self.assertIn("Phòng K320 [1].", result["answer"])
        self.assertNotIn("web_answer", result)
        self.assertEqual(len(result["sources"]), 1)

    def seed_ranked_pdf(
        self, filename, text, distance, *, active=True, profile=OLLAMA_EMBEDDING_PROFILE, category="planning",
    ):
        similarity = 1 - distance
        with self.db.sessions() as session:
            session.add(Document(
                filename=filename, mime_type="application/pdf", is_active=active,
                embedding_profile=profile, category=category,
                chunks=[Chunk(
                    chunk_index=0, content=text, page_start=1, page_end=1,
                    embedding=[similarity, math.sqrt(1 - similarity**2)] + [0.] * 766,
                )],
            ))
            session.commit()

    def test_multi_course_semester_lookup_keeps_one_match_per_course(self):
        self.seed_ranked_pdf("CTDT_K28.pdf", "Sinh viên học CS-271 vào học kỳ 6.", 0.54)
        self.seed_ranked_pdf("c-v1.pdf", "NET-214 được bố trí vào học kỳ 3.", 0.53306)
        self.seed_ranked_pdf("CTDT_K28-v1.pdf", "CS-271 học kỳ 4.", 0.01, active=False)
        self.seed_ranked_pdf("legacy.pdf", "NET-214 học kỳ 7.", 0.01, profile=BASELINE_EMBEDDING_PROFILE)
        self.seed_ranked_pdf("other.pdf", "NET-214 học kỳ 9.", 0.01, category="other")
        for index in range(5):
            self.seed_ranked_pdf(f"near-{index}.pdf", "NET-214 và CS-271 có phòng lab.", 0.1 + 0.01 * index)

        question = "Sau đợt cập nhật CTDT_K28, CS-271 và NET-214 lần lượt học vào kỳ mấy?"
        self.choose(internal=question)
        prompts = []
        self.db.model.return_value = GroundedModelStub(
            lambda prompt: prompts.append(prompt.to_string()) or "CS-271 học kỳ 6 [1]. NET-214 học kỳ 3 [2]."
        )
        with (
            patch("rag.retrieval.current_embedding_profile", return_value=OLLAMA_EMBEDDING_PROFILE),
            patch("rag.retrieval.configured_max_cosine_distance", return_value=0.48),
        ):
            result = self.stream({
                "question": question, "request_id": str(uuid4()), "filters": {"category": "planning"},
            })[-1]["response"]
        self.assertEqual([(row["filename"], row["page_start"]) for row in result["sources"]],
                         [("CTDT_K28.pdf", 1), ("c-v1.pdf", 1)])
        self.assertEqual(prompts[0].count("Filename:"), 5)
        for filename in ("CTDT_K28-v1.pdf", "legacy.pdf", "other.pdf"):
            self.assertNotIn(filename, prompts[0])

    def test_room_lookup_uses_the_exact_code_above_the_vector_cutoff(self):
        self.seed_ranked_pdf("CTDT_K28.pdf", "Vẽ kỹ thuật thực hành tại phòng K302.", 0.55)
        self.seed_ranked_pdf("different-room.pdf", "NET-214 thực hành tại phòng K3020.", 0.20)
        question = "Phòng K302 thuộc học phần nào?"
        self.choose(internal=question)
        self.db.model.return_value = GroundedModelStub(lambda _: "Vẽ kỹ thuật [1].")
        with (
            patch("rag.retrieval.current_embedding_profile", return_value=OLLAMA_EMBEDDING_PROFILE),
            patch("rag.retrieval.configured_max_cosine_distance", return_value=0.48),
        ):
            result = self.stream({"question": question, "request_id": str(uuid4())})[-1]["response"]
            self.assertEqual(result["answer"], "Vẽ kỹ thuật [1].")
            self.assertEqual([(row["filename"], row["page_start"]) for row in result["sources"]],
                             [("CTDT_K28.pdf", 1)])
            missing = "Phòng K30 thuộc học phần nào?"
            self.choose(internal=missing)
            result = self.stream({"question": missing, "request_id": str(uuid4())})[-1]["response"]
            self.assertEqual(result["sources"], [])
            self.assertNotIn("Vẽ kỹ thuật", result["answer"])

    def test_openrouter_single_course_semester_survives_the_retrieval_cutoff(self):
        profile = OPENROUTER_EMBEDDING_PROFILE
        self.seed_ranked_pdf("CTDT_K28.pdf", "CS-271 học vào học kỳ 6.", 0.59, profile=profile)
        self.seed_ranked_pdf("retired.pdf", "CS-271 học vào học kỳ 4.", 0.01, profile=profile, active=False)
        self.seed_ranked_pdf("other.pdf", "NET-214 học vào học kỳ 3.", 0.10, profile=profile)
        for index in range(5):
            self.seed_ranked_pdf(f"near-{index}.pdf", "CS-271 có lịch lab.", 0.20, profile=profile)

        question = "Theo CTDT_K28, CS-271 học kỳ mấy, nhóm thực hành giới hạn bao nhiêu người?"
        self.choose(internal=question)
        self.db.model.return_value = GroundedModelStub(lambda _: GroundedAnswer(
            outcome="partial", answer="Học kỳ 6 [1]. Không có đủ thông tin về giới hạn nhóm.",
        ))
        with (
            patch("rag.retrieval.current_embedding_profile", return_value=profile),
            patch("rag.retrieval.configured_max_cosine_distance", return_value=0.48),
        ):
            result = self.stream({"question": question, "request_id": str(uuid4())})[-1]["response"]
        self.assertEqual([(row["filename"], row["page_start"]) for row in result["sources"]], [("CTDT_K28.pdf", 1)])
        self.assertIn("giới hạn nhóm", result["answer"])

    def test_prerequisite_keeps_one_matching_course_source_inside_vector_cutoff(self):
        profile = BASELINE_EMBEDDING_PROFILE
        self.seed_ranked_pdf("prerequisite.pdf", "Môn tiên quyết của CS-271: Lập trình căn bản.", 0.26, profile=profile)
        self.seed_ranked_pdf("retired.pdf", "CS-271 có môn tiên quyết là Mạng máy tính.", 0.02,
                             profile=profile, active=False)
        self.seed_ranked_pdf("different-course.pdf", "Môn tiên quyết của CS-2710: Toán rời rạc.", 0.04, profile=profile)
        self.seed_ranked_pdf("distant.pdf", "CS-271 có môn tiên quyết là Kiến trúc máy tính.", 0.32, profile=profile)
        for index in range(5):
            self.seed_ranked_pdf(f"near-{index}.pdf", "CS-271 có lịch thực hành và lịch thi.",
                                 0.10 + 0.01 * index, profile=profile)

        question = "CS-271 học kỳ mấy và cần hoàn thành môn gì trước?"
        self.choose(internal=question)
        prompts = []
        self.db.model.return_value = GroundedModelStub(
            lambda prompt: prompts.append(prompt.to_string()) or "Cần học Lập trình căn bản [1]."
        )
        with patch("rag.retrieval.current_embedding_profile", return_value=profile):
            result = self.ask(question, top_k=5, filters={"category": "planning"})
        self.assertEqual([row["filename"] for row in result["sources"]], ["prerequisite.pdf"])
        self.assertEqual(prompts[0].count("Filename:"), 5)
        self.assertNotIn("retired.pdf", prompts[0])
        self.assertNotIn("distant.pdf", prompts[0])

    def test_course_followup_uses_latest_user_subject_instead_of_requesting_it_again(self):
        previous = "Thế môn CS-271 trong CTDT_K28 thì sao?"
        followup = "Còn phòng lab của môn vừa hỏi?"
        self.seed("Buổi thực hành CS-271 diễn ra tại phòng K302 vào sáng thứ Ba.")
        prompts = []

        def answer(prompt):
            prompts.append(prompt.to_string())
            return "Phòng K302 [1]."

        self.db.model.return_value = GroundedModelStub(answer)
        with patch("rag.qa.uses_ollama_embeddings", return_value=True):
            self.choose(internal="Điều kiện học NET-214 là gì?")
            first = self.ask("Môn NET-214 học gì trước?")
            self.choose(internal="Điều kiện học CS-271 là gì?")
            self.ask(previous, conversation_id=first["conversation_id"])
            self.plan.return_value = {"action": "clarify", "clarification": "Bạn hỏi môn nào?"}
            result = self.ask(followup, conversation_id=first["conversation_id"])
        self.assertIn("Còn phòng lab của học phần CS-271?", prompts[-1])
        self.assertEqual(result["answer"], "Phòng K302 [1].")

    def test_lab_equipment_followup_keeps_the_prior_course_and_clarifies_two_candidates(self):
        self.seed("Dụng cụ NET-214 hỏng thì ghi vào sổ Trạm đo.")
        prompts = []

        def answer(prompt):
            prompts.append(prompt.to_string())
            return "Ghi vào sổ Trạm đo [1]."

        self.db.model.return_value = GroundedModelStub(answer)
        first_question = "Cho mình biết lịch phòng NET-214."
        with patch("rag.qa.uses_ollama_embeddings", return_value=True):
            self.plan.return_value = {"action": "clarify", "clarification": "Bạn muốn biết lịch nào?"}
            first = self.ask(first_question)
            self.plan.return_value = {"action": "clarify", "clarification": "Dụng cụ nào?"}
            result = self.ask("Nếu dụng cụ bị lỗi thì báo bằng cách nào?", conversation_id=first["conversation_id"])
            self.assertIn("Trong buổi thực hành của NET-214", prompts[-1])
            self.assertEqual(result["answer"], "Ghi vào sổ Trạm đo [1].")

            both = "Theo CTDT_K28, so sánh phòng thực hành của CS-271 và NET-214."
            self.choose(internal=both)
            compared = self.ask(both)
            self.choose(internal="Môn NET-214 cần học gì trước?")
            ambiguous = self.ask("Môn đó cần học gì trước?", conversation_id=compared["conversation_id"])
        self.assertIn("CS-271, NET-214", ambiguous["answer"])
        self.assertEqual(ambiguous["sources"], [])

    def test_missing_citation_retries_once_on_the_same_numbered_evidence(self):
        question = "NET-214 cho tối đa mấy bạn chung nhóm?"
        self.seed("Mỗi nhóm NET-214 có tối đa 18 sinh viên.")
        self.choose(internal=question)
        for recovered in (True, False):
            with self.subTest(recovered=recovered):
                prompts = []

                def answer(prompt):
                    prompts.append(prompt.to_string())
                    return "Tối đa 18 sinh viên [1]." if recovered and len(prompts) == 2 else "Tối đa 18 sinh viên."

                self.db.model.return_value = GroundedModelStub(answer)
                result = self.stream({"question": question, "request_id": str(uuid4())})[-1]["response"]
                self.assertEqual(len(prompts), 2)
                self.assertIn("previous answer omitted citation numbers", prompts[1])
                self.assertTrue(all("[1]\nFilename: guide.txt" in prompt for prompt in prompts))
                if recovered:
                    self.assertEqual(result["answer"], "Tối đa 18 sinh viên [1].")
                    self.assertEqual([row["citation"] for row in result["sources"]], [1])
                else:
                    self.assertEqual(result["sources"], [])
                    self.assertNotIn("18 sinh viên", result["answer"])
