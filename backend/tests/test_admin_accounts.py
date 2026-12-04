import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auth import AuthenticatedUser, get_authenticated_user
from rag.admin_accounts import router


class AdminAccountsTests(unittest.TestCase):
    def setUp(self):
        self.admin_id = uuid4()
        self.app = FastAPI()
        self.app.include_router(router)
        self.client = TestClient(self.app)
        config = SimpleNamespace(settings=SimpleNamespace(admin_user_id=self.admin_id))
        self.enterContext(patch.dict(sys.modules, {"config": config}))

    def sign_in(self, user_id):
        self.app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(id=user_id)

    def mock_provider(self, handler):
        client = httpx.Client(base_url="https://project.example/auth/v1/", transport=httpx.MockTransport(handler))
        self.enterContext(patch("rag.admin_accounts._admin_client", return_value=client))

    def test_direct_access_requires_authenticated_admin(self):
        with patch("rag.admin_accounts._admin_client") as provider:
            self.assertEqual(self.client.get("/admin/accounts").status_code, 401)
            self.sign_in(uuid4())
            self.assertEqual(self.client.get("/admin/accounts").status_code, 403)
            provider.assert_not_called()

    def test_directory_exposes_only_public_status_fields_and_paginates(self):
        self.sign_in(self.admin_id)
        users = [
            {"id": str(uuid4()), "email": f"test{index}@example.test", **fields}
            for index, fields in enumerate((
                {"email_confirmed_at": "2020-05-12T00:00:00Z", "banned_until": "2020-08-10T00:00:00Z"},
                {"banned_until": "2100-01-01T00:00:00Z"},
                {"deleted_at": "2021-04-01T08:30:00Z"},
                {"user_metadata": {"name": "private"}},
            ))
        ]

        def respond(request):
            self.assertEqual(request.url.path, "/auth/v1/admin/users")
            self.assertEqual(dict(request.url.params), {"page": "2", "per_page": "4"})
            return httpx.Response(200, headers={"x-total-count": "9"}, json={"users": users})

        self.mock_provider(respond)
        response = self.client.get("/admin/accounts?page=2&per_page=4")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertTrue(response.json()["has_next"])
        self.assertEqual([u["status"] for u in response.json()["items"]], ["active", "banned", "deleted", "unconfirmed"])
        self.assertEqual(set(response.json()["items"][-1]), {"email", "id", "status"})

    def test_email_search_spans_upstream_pages_and_skips_name_only_matches(self):
        self.sign_in(self.admin_id)
        entries = [{"id": str(uuid4()), "email": f"other{n}@example.test"} for n in range(99)]
        entries += [{"id": str(uuid4()), "email": f"a_{n}@example.test"} for n in range(3)]

        def respond(request):
            page = int(request.url.params["page"])
            self.assertEqual(request.url.params["filter"], "a\\_")
            return httpx.Response(200, headers={"x-total-count": str(len(entries))},
                                  json={"users": entries[(page - 1) * 100:page * 100]})

        self.mock_provider(respond)
        result = self.client.get("/admin/accounts", params={"email": " A_ ", "page": 2, "per_page": 1})
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json()["has_next"])
        self.assertEqual([row["email"] for row in result.json()["items"]], ["a_1@example.test"])

    def test_provider_credential_failure_is_sanitized(self):
        self.sign_in(self.admin_id)
        self.mock_provider(lambda _: httpx.Response(403, text="sensitive provider detail"))
        result = self.client.get("/admin/accounts")
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json(), {"detail": "Account directory is unavailable"})
