import unittest
from unittest.mock import patch
from uuid import uuid4

import test_source_activation as fixture
from rag.qa import QuestionAnswer
from rag.question_outcomes import Outcome, Resolution


class ConversationReadStateTests(unittest.TestCase):
    def setUp(self):
        app = fixture.SourceActivationTests()
        app.setUp()
        self.addCleanup(app.doCleanups)
        app.seed()
        app.as_user(uuid4())
        self.app = app
        self.client = app.client
        created = self.client.post("/conversations", json={"title": "Lịch sử"})
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(self.read_state(created.json()), ("read", 0))
        self.url = f"/conversations/{created.json()['id']}"

    @staticmethod
    def read_state(payload):
        return payload["read_status"], payload["read_version"]

    def mark(self, action, version=None):
        data = {"action": action}
        if version is not None:
            data["version"] = version
        response = self.client.patch(f"{self.url}/read-state", json=data)
        self.assertEqual(response.status_code, 200, response.text)
        return self.read_state(response.json())

    def ask(self, request_id):
        response = self.client.post("/questions", json={
            "question": "What is in the reference?",
            "conversation_id": self.url.rsplit("/", 1)[1],
            "request_id": str(request_id),
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_completed_reply_and_explicit_unread_survive_replay_and_old_receipts(self):
        request_id = uuid4()
        first = self.ask(request_id)
        self.assertEqual(self.read_state(first["read_state"]), ("reply", 1))
        self.assertEqual(self.read_state(self.client.get("/conversations").json()[0]), ("reply", 1))
        messages = self.client.get(f"{self.url}/messages")
        self.assertEqual(messages.headers["X-Conversation-Read-Version"], "1")
        self.assertEqual(len(messages.json()), 2)
        self.assertEqual(self.mark("visible_reply", 1), ("read", 2))
        self.assertEqual(self.mark("unread"), ("manual", 3))
        self.assertEqual(self.ask(request_id), first)
        self.assertEqual(self.mark("visible_reply", 3), ("manual", 3))

        second = self.ask(uuid4())
        self.assertEqual(self.read_state(second["read_state"]), ("manual", 4))
        self.assertEqual(self.mark("opened", 3), ("manual", 4))
        self.assertEqual(self.mark("opened", 4), ("read", 5))

    def test_question_error_and_other_users_cannot_change_the_marker(self):
        with patch("rag.router.answer_question", return_value=QuestionAnswer(
            "The model is unavailable.", [], resolution=Resolution(Outcome.ERROR),
        )):
            result = self.ask(uuid4())
        self.assertNotIn("read_state", result)
        self.assertEqual(self.read_state(self.client.get("/conversations").json()[0]), ("read", 0))

        self.app.as_user(uuid4())
        self.assertEqual(self.client.patch(f"{self.url}/read-state", json={"action": "unread"}).status_code, 404)
