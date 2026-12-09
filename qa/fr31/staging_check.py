"""Exercise the actual account endpoints against disposable Supabase Auth."""

from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import secrets
import socket
import subprocess
import sys
from threading import Thread
import time

import httpx
import jwt
import psycopg
from sqlalchemy.engine import make_url


def unused_loopback_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextmanager
def local_process(args, env):
    process = subprocess.Popen(args, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def wait_ready(process, client, path, name):
    for _ in range(300):
        try:
            if client.get(path).is_success:
                return
        except httpx.RequestError:
            pass
        if process.poll() is not None:
            raise RuntimeError(f"{name} exited while starting")
        time.sleep(0.25)
    raise RuntimeError(f"{name} did not become ready")


@contextmanager
def auth_gateway(upstream):
    class Gateway(BaseHTTPRequestHandler):
        def forward(self):
            if not self.path.startswith("/auth/v1/"):
                self.send_error(404)
                return
            request_headers = {name: value for name, value in self.headers.items()
                               if name.lower() not in {"host", "content-length", "connection"}}
            content = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            with httpx.Client(base_url=upstream, trust_env=False, timeout=10) as client:
                response = client.request(self.command, self.path.removeprefix("/auth/v1"),
                                          headers=request_headers, content=content)
            self.send_response(response.status_code)
            self.send_header("Content-Type", response.headers.get("content-type", "application/json"))
            for name in ("link", "x-total-count"):
                if name in response.headers:
                    self.send_header(name, response.headers[name])
            self.send_header("Content-Length", str(len(response.content)))
            self.end_headers()
            self.wfile.write(response.content)

        do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = forward

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join()


def exercise_accounts(client, auth, system_id, email):
    accounts = "/admin/accounts"
    account = f"{accounts}/{system_id}"
    before = client.get(accounts)
    before.raise_for_status()
    original = before.json()
    assert original["viewer_role"] == "system_admin"
    assert len(original["items"]) == 1
    target = original["items"][0]
    assert (target["id"], target["role"], target["status"], target["email_verified"]) == (
        system_id, "system_admin", "active", True,
    )
    raw_before = auth.get(f"/admin/users/{system_id}")
    raw_before.raise_for_status()

    role = client.patch(account + "/role", json={"role": "user"})
    removal = client.request("DELETE", account, json={"email": email})
    expected_role = "Không thể đổi vai trò của quản trị hệ thống."
    expected_removal = "Chỉ có thể xóa tài khoản người dùng."
    assert (role.status_code, role.json().get("detail")) == (403, expected_role)
    assert (removal.status_code, removal.json().get("detail")) == (403, expected_removal)

    after = client.get(accounts)
    after.raise_for_status()
    assert after.json() == original
    raw_after = auth.get(f"/admin/users/{system_id}")
    raw_after.raise_for_status()
    tracked = ("email", "app_metadata", "deleted_at", "banned_until")
    assert all(raw_after.json().get(key) == raw_before.json().get(key) for key in tracked)
    assert raw_after.json().get("deleted_at") is None
    session_after = client.get("/auth/session")
    session_after.raise_for_status()
    assert session_after.json() == {"role": "admin"}

    return {
        "requirement": "FR-31",
        "result": "passed",
        "started_with": {"directory_http": before.status_code, "role": target["role"],
                         "status": target["status"], "email_verified": target["email_verified"]},
        "change_system_role": {"http": role.status_code, "detail": expected_role},
        "soft_delete_system_account": {"http": removal.status_code, "detail": expected_removal},
        "after": {"directory_http": after.status_code, "account_unchanged": True,
                  "provider_profile_unchanged": True, "deleted_at": None, "session_http": session_after.status_code},
        "checked_at": datetime.now(UTC).isoformat(),
    }


def run_checks():
    database = make_url(os.environ["FR31_TEST_DATABASE_URL"])
    assert database.host == "127.0.0.1" and database.username == "rag_fr31_qa"
    uri = database.set(drivername="postgresql").render_as_string(hide_password=False)
    with psycopg.connect(uri, autocommit=True) as connection:
        connection.execute("CREATE SCHEMA IF NOT EXISTS auth")
        if not connection.execute("SELECT 1 FROM pg_roles WHERE rolname = 'postgres'").fetchone():
            connection.execute("CREATE ROLE postgres NOLOGIN")

    auth_port = unused_loopback_port()
    upstream = f"http://127.0.0.1:{auth_port}"
    signing_key = secrets.token_urlsafe(48)
    password = secrets.token_urlsafe(24)
    now = int(time.time())
    credentials = {role: jwt.encode({"role": role, "iat": now, "exp": now + 900}, signing_key, "HS256")
                   for role in ("anon", "service_role")}
    with auth_gateway(upstream) as auth_url:
        auth_env = {
            **os.environ, "GOTRUE_API_HOST": "127.0.0.1", "GOTRUE_API_PORT": str(auth_port),
            "API_EXTERNAL_URL": auth_url + "/auth/v1", "GOTRUE_SITE_URL": auth_url,
            "GOTRUE_DB_DRIVER": "postgres", "GOTRUE_DB_NAMESPACE": "auth",
            "GOTRUE_DB_DATABASE_URL": database.set(drivername="postgresql").update_query_dict(
                {"sslmode": "disable", "search_path": "auth"}
            ).render_as_string(hide_password=False),
            "GOTRUE_JWT_SECRET": signing_key, "GOTRUE_JWT_ADMIN_ROLES": "service_role",
            "GOTRUE_JWT_AUD": "authenticated", "GOTRUE_JWT_DEFAULT_GROUP_NAME": "authenticated",
            "GOTRUE_JWT_EXP": "900", "GOTRUE_EXTERNAL_EMAIL_ENABLED": "true",
            "GOTRUE_DISABLE_SIGNUP": "true", "GOTRUE_MAILER_AUTOCONFIRM": "false",
        }
        with local_process([os.environ["FR31_AUTH_BINARY"]], auth_env) as gotrue:
            return run_with_auth(gotrue, upstream, auth_url, database, credentials, password)


def run_with_auth(gotrue, upstream, auth_url, database, credentials, password):
    with httpx.Client(base_url=upstream, trust_env=False, timeout=10) as auth:
        wait_ready(gotrue, auth, "/health", "standalone Supabase Auth")
        service_headers = {"Authorization": "Bearer " + credentials["service_role"]}
        email = "fr31-system-admin@example.test"
        created = auth.post("/admin/users", headers=service_headers,
                            json={"email": email, "password": password, "email_confirm": True})
        created.raise_for_status()
        system_id = created.json()["id"]
        login = auth.post("/token", params={"grant_type": "password"},
                          json={"email": email, "password": password})
        login.raise_for_status()
        auth.headers.update(service_headers)
        address = unused_loopback_port()
        app_env = {
            **os.environ, "RAG_RUNTIME": "local", "RAG_SOURCE_FILE_STORAGE": "local",
            "RAG_CHAT_PROVIDER": "ollama", "RAG_EMBEDDING_PROVIDER": "gemini",
            "DATABASE_URL": database.set(drivername="postgresql+psycopg").render_as_string(hide_password=False),
            "SUPABASE_URL": auth_url, "SUPABASE_PUBLISHABLE_KEY": credentials["anon"],
            "SUPABASE_AUTH_ADMIN_SECRET_KEY": credentials["service_role"], "ADMIN_USER_ID": system_id,
        }
        auth_header = {"Authorization": "Bearer " + login.json()["access_token"]}
        command = [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1",
                   "--port", str(address), "--no-access-log"]
        with (
            local_process(command, app_env) as application,
            httpx.Client(base_url=f"http://127.0.0.1:{address}", headers=auth_header,
                         trust_env=False, timeout=12) as client,
        ):
            wait_ready(application, client, "/health/db", "chatbot API")
            return exercise_accounts(client, auth, system_id, email)


def serve_result(result):
    public = {**result, "render_commit": os.environ.get("RENDER_GIT_COMMIT"),
              "auth": "standalone Supabase Auth v2.199.0", "database": "disposable PostgreSQL"}
    body = json.dumps(public, ensure_ascii=False, indent=2).encode("utf-8")
    print(body.decode("utf-8"), flush=True)

    class ResultPage(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in {"/", "/health"}:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Robots-Tag", "noindex")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "10000"))), ResultPage) as server:
        server.serve_forever()


if __name__ == "__main__":
    if os.getenv("RENDER_SERVICE_NAME") != "rag-chatbot-fr31-staging":
        raise SystemExit("Use only the dedicated staging web service.")
    serve_result(run_checks())
