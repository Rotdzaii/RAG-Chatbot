import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException, UploadFile


fake_config = ModuleType("config")
fake_config.settings = SimpleNamespace(
    database_url="postgresql+psycopg://user:password@localhost/test"
)
sys.modules.setdefault("config", fake_config)

from auth import require_admin  # noqa: E402
from rag.admin_router import (  # noqa: E402
    delete_knowledge_source, replace_file_source, router,
)
from rag.source_lifecycle import SourceChanged  # noqa: E402


class SourceLifecycleAPITests(unittest.TestCase):
    def test_file_and_mutation_routes_require_admin(self):
        for path, method in (
            ("/admin/knowledge-sources/{source_id}/status", "PATCH"),
            ("/admin/knowledge-sources/{source_id}/file", "GET"),
            ("/admin/knowledge-sources/{source_id}/file", "PUT"),
            ("/admin/knowledge-sources/{source_id}", "DELETE"),
        ):
            route = next(route for route in router.routes if route.path == path and method in route.methods)
            self.assertIn(require_admin, [dependency.call for dependency in route.dependant.dependencies])

    def test_file_replacement_limits_and_conflict(self):
        from io import BytesIO

        source_id = uuid4()
        file = UploadFile(file=BytesIO(b"new"), filename="new.txt", headers={
            "content-type": "text/plain"
        })
        session = Mock()
        with (
            patch("rag.admin_router.SessionLocal", return_value=session),
            patch("rag.admin_router.replace_source", side_effect=SourceChanged()) as replace,
        ):
            with self.assertRaises(HTTPException) as raised:
                replace_file_source(source_id, file)
        self.assertEqual(raised.exception.status_code, 409)
        replace.assert_called_once_with(
            session, source_id, filename="new.txt",
            mime_type="text/plain", content=b"new",
        )
        session.close.assert_called_once()

        empty = UploadFile(file=BytesIO(b""), filename="empty.txt", headers={
            "content-type": "text/plain"
        })
        with patch("rag.admin_router.SessionLocal") as sessions:
            with self.assertRaises(HTTPException) as raised:
                replace_file_source(source_id, empty)
        self.assertEqual(raised.exception.status_code, 400)
        sessions.assert_not_called()

    def test_delete_reports_missing_and_closes_session(self):
        source_id = uuid4()
        session = Mock()
        with (
            patch("rag.admin_router.SessionLocal", return_value=session),
            patch("rag.admin_router.delete_source", return_value=False),
        ):
            with self.assertRaises(HTTPException) as raised:
                delete_knowledge_source(source_id)
        self.assertEqual(raised.exception.status_code, 404)
        session.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
