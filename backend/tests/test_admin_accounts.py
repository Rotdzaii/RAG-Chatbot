from contextlib import nullcontext
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auth import ACCOUNT_ROLE_KEY, AuthenticatedUser, get_authenticated_user, require_admin
from fastapi import Depends
from rag.admin_accounts import router


class AdminAccountsTests(unittest.TestCase):
    def setUp(self):
        self.admin_id = uuid4()
        self.app = FastAPI()
        self.app.include_router(router)
        self.client = TestClient(self.app)
        config = SimpleNamespace(settings=SimpleNamespace(
            admin_user_id=self.admin_id, rag_runtime="local",
            supabase_auth_invite_redirect_url="http://127.0.0.1:5173/accept-invite",
        ))
        self.enterContext(patch.dict(sys.modules, {"config": config}))
        self.settings = config.settings
        self.enterContext(patch("rag.admin_accounts._account_lock", side_effect=lambda _: nullcontext()))
        self.app.add_api_route("/admin/check", lambda: {"ok": True}, dependencies=[Depends(require_admin)])

    def sign_in(self, user_id):
        self.app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(id=user_id)

    def mock_provider(self, handler):
        self.enterContext(patch("rag.admin_accounts._admin_client", side_effect=lambda: httpx.Client(
            base_url="https://project.example/auth/v1/", transport=httpx.MockTransport(handler))))

    def test_direct_access_requires_authenticated_admin(self):
        with patch("rag.admin_accounts._admin_client") as provider:
            self.assertEqual(self.client.get("/admin/accounts").status_code, 401)
            self.sign_in(uuid4())
            self.assertEqual(self.client.get("/admin/accounts").status_code, 403)
            provider.assert_not_called()

    def test_directory_prioritizes_access_and_roles_before_pagination(self):
        self.sign_in(self.admin_id)
        users = [
            {"id": str(uuid4()), "email": "locked-admin@example.test", "banned_until": "2100-01-01T00:00:00Z",
             "app_metadata": {ACCOUNT_ROLE_KEY: "admin"}},
            {"id": str(uuid4()), "email": "deleted@example.test", "deleted_at": "2021-04-01T08:30:00Z"},
            {"id": str(uuid4()), "email": "active@example.test", "email_confirmed_at": "2020-05-12T00:00:00Z",
             "banned_until": "2020-08-10T00:00:00Z", "user_metadata": {"name": "private"}},
        ]
        users.extend({"id": str(uuid4()), "email": f"member{index}@example.test"} for index in range(97))
        users.extend([
            {"id": str(uuid4()), "email": "admin@example.test", "app_metadata": {ACCOUNT_ROLE_KEY: "admin"}},
            {"id": str(self.admin_id), "email": "owner@example.test", "email_confirmed_at": "2020-05-12T00:00:00Z"},
            {"id": str(uuid4()), "email": "unverified@example.test"},
        ])

        def respond(request):
            self.assertEqual(request.url.path, "/auth/v1/admin/users")
            self.assertEqual(request.url.params["per_page"], "100")
            start = (int(request.url.params["page"]) - 1) * 100
            return httpx.Response(200, headers={"x-total-count": str(len(users))},
                                  json={"users": users[start:start + 100]})

        self.mock_provider(respond)
        response = self.client.get("/admin/accounts?per_page=3")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        first = response.json()
        self.assertTrue(first["has_next"])
        self.assertEqual([u["role"] for u in first["items"]], ["system_admin", "admin", "user"])
        self.assertEqual([u["email"] for u in first["items"]], ["owner@example.test", "admin@example.test",
                                                                    "active@example.test"])
        self.assertEqual([u["email_verified"] for u in first["items"]], [True, False, True])
        self.assertEqual(set(first["items"][-1]), {"email", "id", "status", "role", "email_verified"})
        self.assertEqual(first["viewer_role"], "system_admin")

        last_active = self.client.get("/admin/accounts?page=51&per_page=2").json()
        self.assertTrue(last_active["has_next"])
        self.assertEqual([u["email"] for u in last_active["items"]], ["unverified@example.test",
                                                                          "locked-admin@example.test"])
        self.assertEqual([u["status"] for u in last_active["items"]], ["active", "banned"])
        last = self.client.get("/admin/accounts?page=52&per_page=2").json()
        self.assertFalse(last["has_next"])
        self.assertEqual([u["status"] for u in last["items"]], ["deleted"])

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

    def test_access_role_and_verification_filters_apply_before_paging(self):
        self.sign_in(self.admin_id)
        entries = [{"id": str(uuid4()), "email": f"other{n}@example.test"} for n in range(100)]
        entries.append({"id": str(uuid4()), "email": "pending@example.test", "banned_until": "2100-01-01T00:00:00Z",
                        "app_metadata": {ACCOUNT_ROLE_KEY: "admin"}})
        def respond(request):
            page = int(request.url.params["page"])
            return httpx.Response(200, headers={"x-total-count": str(len(entries))},
                                  json={"users": entries[(page - 1) * 100:page * 100]})
        self.mock_provider(respond)
        result = self.client.get("/admin/accounts?role=admin&email_verified=false&access=banned&per_page=1")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual([row["email"] for row in result.json()["items"]], ["pending@example.test"])
        self.assertFalse(result.json()["has_next"])

    def test_provider_credential_failure_is_sanitized(self):
        self.sign_in(self.admin_id)
        self.mock_provider(lambda _: httpx.Response(403, text="sensitive provider detail"))
        result = self.client.get("/admin/accounts")
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json(), {"detail": "Account directory is unavailable"})

    def test_invite_sends_server_configured_redirect_and_handles_duplicate_and_mail_failure(self):
        self.sign_in(self.admin_id)
        statuses = iter([201, 422, 500])
        def respond(request):
            if request.url.path.endswith("/admin/users"):
                return httpx.Response(200, headers={"x-total-count": "0"}, json={"users": []})
            self.assertEqual(request.url.path, "/auth/v1/invite")
            self.assertEqual(request.url.params["redirect_to"], self.settings.supabase_auth_invite_redirect_url)
            self.assertEqual(json.loads(request.content), {"email": "new@example.test"})
            code = next(statuses)
            return httpx.Response(code, json={"error_code": "user_already_exists"} if code == 422 else {})
        self.mock_provider(respond)
        for status in (201, 409, 503):
            with self.subTest(status=status):
                result = self.client.post("/admin/accounts/invitations", json={"email": "New@Example.Test"})
                self.assertEqual(result.status_code, status, result.text)
        self.settings.supabase_auth_invite_redirect_url = "https://other.example.test/accept-invite"
        redirected = self.client.post("/admin/accounts/invitations", json={"email": "new@example.test"})
        self.assertEqual(redirected.status_code, 503)

    def test_invite_stops_before_sending_to_an_existing_email(self):
        self.sign_in(self.admin_id)
        def respond(request):
            self.assertEqual(request.method, "GET")
            return httpx.Response(200, headers={"x-total-count": "1"}, json={
                "users": [{"id": str(uuid4()), "email": "new@example.test"}],
            })
        self.mock_provider(respond)
        self.assertEqual(self.client.post("/admin/accounts/invitations", json={"email": "new@example.test"}).status_code, 409)

    def test_live_account_record_governs_existing_tokens_permissions_and_delete(self):
        delegated, member = uuid4(), uuid4()
        records = {
            str(self.admin_id): {"id": str(self.admin_id)},
            str(delegated): {"id": str(delegated), "app_metadata": {ACCOUNT_ROLE_KEY: "admin"}},
            str(member): {"id": str(member), "email": "member@example.test", "user_metadata": {ACCOUNT_ROLE_KEY: "admin"}},
        }
        auth = Mock()
        auth.auth.get_user.side_effect = lambda token: SimpleNamespace(user=records[token])
        self.enterContext(patch("auth._get_supabase_client", return_value=auth))
        writes = []
        def respond(request):
            key = request.url.path.split("/")[-1]
            item = records[key]
            if request.method == "PUT":
                values = json.loads(request.content)
                writes.append(values)
                if "ban_duration" in values:
                    item["banned_until"] = None if values["ban_duration"] == "none" else "2100-01-01T00:00:00Z"
                if "app_metadata" in values:
                    item["app_metadata"] = values["app_metadata"]
            if request.method == "DELETE":
                values = json.loads(request.content)
                writes.append(values)
                item["deleted_at"] = "2021-01-01T00:00:00Z"
            return httpx.Response(200, json=item)
        self.mock_provider(respond)
        system_headers = {"Authorization": f"Bearer {self.admin_id}"}
        admin_headers = {"Authorization": f"Bearer {delegated}"}
        user_headers = {"Authorization": f"Bearer {member}"}
        base = f"/admin/accounts/{member}"
        email = {"email": "member@example.test"}
        self.assertEqual(self.client.get("/admin/check", headers=admin_headers).status_code, 200)
        self.assertEqual(self.client.get("/admin/check", headers=user_headers).status_code, 403)
        self.assertEqual(self.client.post("/admin/accounts/invitations", headers=user_headers, json=email).status_code, 403)
        self.assertEqual(self.client.patch(base + "/role", headers=admin_headers, json={"role":"admin"}).status_code, 403)
        self.assertEqual(self.client.request("DELETE", base, headers=admin_headers, json=email).status_code, 403)
        self.assertEqual(self.client.patch(f"/admin/accounts/{delegated}/access", headers=system_headers,
                                           json={"banned":True}).status_code, 403)
        owner = f"/admin/accounts/{self.admin_id}"
        self.assertEqual(self.client.patch(owner + "/role", headers=system_headers, json={"role":"user"}).status_code, 403)
        self.assertEqual(self.client.request("DELETE", owner, headers=system_headers, json=email).status_code, 403)
        self.assertEqual(writes, [])

        self.assertEqual(self.client.patch(base + "/access", headers=admin_headers, json={"banned":True}).status_code, 204)
        self.assertEqual(self.client.get("/admin/check", headers=user_headers).status_code, 401)
        self.assertEqual(self.client.patch(base + "/access", headers=admin_headers, json={"banned":False}).status_code, 204)
        self.assertEqual(self.client.get("/admin/check", headers=user_headers).status_code, 403)
        self.assertEqual(self.client.patch(base + "/role", headers=system_headers, json={"role":"admin"}).status_code, 204)
        self.assertEqual(self.client.get("/admin/check", headers=user_headers).status_code, 200)
        self.assertEqual(self.client.patch(base + "/role", headers=system_headers, json={"role":"user"}).status_code, 204)
        self.assertEqual(self.client.get("/admin/check", headers=user_headers).status_code, 403)
        self.assertEqual(self.client.request("DELETE", base, headers=system_headers,
                                             json={"email":"wrong@example.test"}).status_code, 409)
        self.assertEqual(self.client.request("DELETE", base, headers=system_headers, json=email).status_code, 204)
        self.assertEqual(writes[-1], {"should_soft_delete": True})
        self.assertEqual(self.client.get("/admin/check", headers=user_headers).status_code, 401)
