"""Version pinning through real upload/chat/replacement, with temporary DB/files."""
from datetime import datetime, timezone
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import runpy
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import quote
from uuid import UUID, uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from answer_fixture import GroundedModelStub
from httpx import Client, MockTransport, Response
from pgvector.sqlalchemy import VECTOR
from pydantic import SecretStr
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.sql.elements import BinaryExpression

fake_config = ModuleType("config")
fake_config.settings = SimpleNamespace(database_url="postgresql+psycopg://offline:offline@localhost/offline")
sys.modules.setdefault("config", fake_config)

from auth import AuthenticatedUser, get_authenticated_user, require_admin  # noqa: E402
from database import Base  # noqa: E402
from main import app  # noqa: E402
from rag.models import Chunk, Conversation, Document, Message, SourceFileVersion  # noqa: E402
from rag.query_contract import QueryProcessingResult  # noqa: E402
from rag.retrieval import RetrievedChunk  # noqa: E402
from rag.source_files import store_version  # noqa: E402
from rag.supabase_source_storage import get_supabase_source_storage  # noqa: E402
from test_extraction import create_two_page_pdf  # noqa: E402


@compiles(JSONB, "sqlite")
def sqlite_json(_type, compiler, **kw):
    return "JSON"


@compiles(VECTOR, "sqlite")
def sqlite_vector(_type, compiler, **kw):
    return "TEXT"


@compiles(BinaryExpression, "sqlite")
def sqlite_containment(expression, compiler, **kw):
    # Test-only equivalent for PostgreSQL JSONB containment. Ownership, role and
    # conversation joins still execute the production query against real rows.
    if getattr(expression.operator, "opstring", None) == "@>":
        return f"json_contains({compiler.process(expression.left, **kw)}, {compiler.process(expression.right, **kw)})"
    return compiler.visit_binary(expression, **kw)


class SourceFileVersionsIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.storage = Path(temporary.name) / "originals"
        self.storage.mkdir()
        self.engine = create_engine(f"sqlite:///{Path(temporary.name) / 'isolated.db'}", connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)

        @event.listens_for(self.engine, "connect")
        def functions(connection, _record):
            connection.create_function("gen_random_uuid", 0, lambda: uuid4().hex)
            connection.create_function("now", 0, lambda: datetime.now(timezone.utc).isoformat())
            connection.execute("PRAGMA foreign_keys=ON")

            def contains(document, requested):
                values = json.loads(document or "null") or []
                return int(all(any(all(item.get(key) == value for key, value in subset.items()) for item in values) for subset in json.loads(requested)))

            connection.create_function("json_contains", 2, contains)

        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.user_id, self.admin_id = uuid4(), uuid4()
        self.active_document = None
        previous = app.dependency_overrides.copy()
        self.addCleanup(lambda: (app.dependency_overrides.clear(), app.dependency_overrides.update(previous)))
        app.dependency_overrides[require_admin] = lambda: AuthenticatedUser(self.admin_id)
        app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(self.user_id)
        self.client = TestClient(app)

        def patched(target, **kwargs):
            p = patch(target, **kwargs); result = p.start(); self.addCleanup(p.stop); return result

        for module in ("router", "admin_router", "source_file_router", "conversation_router"):
            patched(f"rag.{module}.SessionLocal", new=self.sessions)
        patched("rag.source_files.source_file_directory", return_value=self.storage)
        p = patch.object(sys.modules["config"].settings, "admin_user_id", self.admin_id, create=True)
        p.start(); self.addCleanup(p.stop)
        patched("rag.ingestion.embed_documents", side_effect=lambda texts: [[0.1] * 768 for _ in texts])
        patched("rag.qa.process_query", return_value=QueryProcessingResult("search", "Question", None, False, 1))
        patched("rag.langchain_pipeline._get_chat_model", return_value=GroundedModelStub(lambda _: "Answer [1]."))

        def retrieve(session, _query, top_k=5):
            rows = session.execute(select(Chunk, Document).join(Document).where(Document.id == self.active_document)).all()
            return [RetrievedChunk(
                chunk_id=chunk.id, document_id=document.id, filename=document.filename,
                chunk_index=chunk.chunk_index, content=chunk.content, cosine_distance=.1,
                page_start=chunk.page_start, page_end=chunk.page_end,
                source_file_version_id=chunk.source_file_version_id, mime_type=document.mime_type,
                source_url=document.source_url,
            ) for chunk, document in rows][:top_k]

        patched("rag.langchain_retriever.retrieve_chunks", side_effect=retrieve)

    def upload(self, content=b"old source", mime="text/plain", name="source.txt"):
        response = self.client.post("/documents", files={"file": (name, content, mime)})
        self.assertEqual(response.status_code, 201, response.text)
        self.active_document = UUID(response.json()["document_id"])
        return self.active_document

    def ask(self, conversation_id=None):
        response = self.client.post("/questions", json={"question": "Question", **({"conversation_id": conversation_id} if conversation_id else {})})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def mock_supabase(self, *, public=False):
        objects = {}
        requests = []

        def handle(request):
            requests.append((request.method, request.url.path))
            self.assertEqual(request.headers["apikey"], "sb_secret_offline")
            self.assertNotIn("authorization", request.headers)
            path = request.url.path.removeprefix("/storage/v1/")
            if path == "bucket/rag-source-files" and request.method == "GET":
                return Response(200, json={"public": public})
            if path == "object/rag-source-files" and request.method == "DELETE":
                for key in json.loads(request.content)["prefixes"]:
                    objects.pop(key, None)
                return Response(200, json=[])
            prefix = "object/authenticated/rag-source-files/" if request.method == "GET" else "object/rag-source-files/"
            self.assertTrue(path.startswith(prefix), path)
            key = path.removeprefix(prefix)
            if request.method == "GET":
                if key not in objects:
                    return Response(400, json={"statusCode": "404", "error": "NotFound"})
                return Response(200, content=objects[key])
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.headers["x-upsert"], "false")
            self.assertIn(request.headers["content-type"], {"text/plain", "application/pdf"})
            if key in objects:
                return Response(409, json={"error": "KeyAlreadyExists"})
            objects[key] = request.content
            return Response(200, json={"Key": key})

        def client(**options):
            upstream = Client(transport=MockTransport(handle), **options)
            self.addCleanup(upstream.close)
            return upstream

        get_supabase_source_storage.cache_clear()
        self.addCleanup(get_supabase_source_storage.cache_clear)
        self.enterContext(patch("rag.supabase_source_storage.Client", side_effect=client))
        self.enterContext(patch.multiple(
            sys.modules["config"].settings, create=True,
            rag_source_file_storage="supabase", rag_source_file_bucket="rag-source-files",
            supabase_url="https://example.supabase.co", supabase_storage_secret_key=SecretStr("sb_secret_offline"),
        ))
        return objects, requests

    def test_supabase_citations_survive_client_recreation_and_failed_replacement(self):
        objects, requests = self.mock_supabase()
        original = create_two_page_pdf("Original page", "Old last")
        updated = create_two_page_pdf("Replacement page", "New last")
        document_id = self.upload(original, "application/pdf", "source.pdf")
        answer = self.ask()
        old_version = answer["sources"][0]["source_file_version_id"]
        original_key = f"{UUID(old_version).hex}.pdf"
        self.assertEqual(objects, {original_key: original})
        self.assertEqual(list(self.storage.iterdir()), [])

        path = f"/admin/knowledge-sources/{document_id}/file"
        with patch("sqlalchemy.orm.Session.commit", side_effect=SQLAlchemyError("rollback")):
            failed = self.client.put(path, files={"file": ("revised.pdf", updated, "application/pdf")})
        self.assertEqual(failed.status_code, 503)
        self.assertEqual(objects, {original_key: original})
        replaced = self.client.put(path, files={"file": ("revised.pdf", updated, "application/pdf")})
        self.assertEqual(replaced.status_code, 200, replaced.text)
        followup = self.ask(answer["conversation_id"])
        new_version = followup["sources"][0]["source_file_version_id"]
        self.assertNotEqual(old_version, new_version)

        get_supabase_source_storage.cache_clear()
        with TestClient(app) as client:
            self.assertEqual(client.get(f"/source-files/{old_version}").content, original)
            self.assertEqual(client.get(f"/source-files/{new_version}").content, updated)
            outsider = AuthenticatedUser(uuid4())
            app.dependency_overrides[get_authenticated_user] = lambda: outsider
            checked_requests = len(requests)
            self.assertEqual(client.get(f"/source-files/{old_version}").status_code, 404)
            self.assertEqual(len(requests), checked_requests)
        self.assertEqual(requests.count(("GET", "/storage/v1/bucket/rag-source-files")), 2)
        self.assertEqual(self.client.delete(f"/admin/knowledge-sources/{document_id}").status_code, 204)
        self.assertEqual(objects, {})

    def test_staging_supabase_defaults_to_read_only(self):
        objects, requests = self.mock_supabase()
        self.enterContext(patch.multiple(sys.modules["config"].settings, create=True, rag_runtime="staging",
                                         rag_staging_storage_write_enabled=False))
        store = get_supabase_source_storage()
        key = "fixture.pdf"
        content = b"approved PDF bytes"
        objects[key] = content
        self.assertEqual(store.read(key, len(content)), content)
        for method in (lambda: store.store(key, "application/pdf", content), lambda: store.remove(key)):
            with self.assertRaises(PermissionError):
                method()
        self.assertEqual(objects, {key: content})
        self.assertTrue(all(method == "GET" for method, _ in requests))

    def test_supabase_migration_verifies_local_and_remote_bytes_without_overwriting(self):
        objects, _ = self.mock_supabase()
        script = Path(__file__).resolve().parents[2] / "scripts/migrate_source_files.py"
        migrate_version = runpy.run_path(str(script))["migrate_version"]
        content = b"local version"
        version = SourceFileVersion(
            id=uuid4(), mime_type="text/plain", content_hash=sha256(content).hexdigest(),
            byte_size=len(content),
        )
        with self.assertRaises(FileNotFoundError):
            migrate_version(version, apply=True)
        self.assertEqual(objects, {})
        store_version(version.id, version.mime_type, content, storage="local")
        self.assertEqual(migrate_version(version, apply=False), "ready")
        self.assertEqual(objects, {})
        self.assertEqual(migrate_version(version, apply=True), "copied_and_verified")
        self.assertEqual(migrate_version(version, apply=True), "already_verified")
        with self.assertRaises(FileExistsError):
            store_version(version.id, version.mime_type, b"replacement")
        key = f"{version.id.hex}.txt"
        self.assertEqual(objects[key], content)
        objects[key] = b"x" * len(content)
        with self.assertRaisesRegex(OSError, "integrity check"):
            migrate_version(version, apply=True)
        self.assertEqual(objects[key], b"x" * len(content))
        self.assertEqual((self.storage / key).read_bytes(), content)

    def test_supabase_public_bucket_is_rejected_before_upload(self):
        objects, requests = self.mock_supabase(public=True)
        response = self.client.post("/documents", files={"file": ("source.txt", b"private", "text/plain")})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "Ingestion is unavailable"})
        self.assertEqual(objects, {})
        self.assertEqual(requests, [("GET", "/storage/v1/bucket/rag-source-files")])

    def test_pdf_and_txt_old_citation_still_opens_old_bytes_after_replacement(self):
        cases = (
            ("text/plain", "source.txt", b"original text", b"replacement text"),
            ("application/pdf", "source.pdf", create_two_page_pdf("Original page", "Old last"), create_two_page_pdf("Replacement page", "New last")),
        )
        for mime, name, old, new in cases:
            with self.subTest(mime=mime):
                document_id = self.upload(old, mime, name)
                download_path = f"/admin/knowledge-sources/{document_id}/file"
                self.assertEqual(self.client.get(download_path).content, old)
                first = self.ask()
                old_version = first["sources"][0]["source_file_version_id"]
                self.assertIsNotNone(old_version)
                self.assertEqual(self.client.get(f"/source-files/{old_version}").content, old)
                updated_name = "Bản cập nhật " + name
                replaced = self.client.put(download_path, files={"file": (updated_name, new, mime)})
                self.assertEqual(replaced.status_code, 200, replaced.text)
                download = self.client.get(download_path, headers={"Origin": "http://localhost:5173"})
                self.assertEqual(download.status_code, 200)
                self.assertEqual(download.content, new)
                self.assertEqual(download.headers["content-type"].split(";")[0], mime)
                self.assertEqual(download.headers["cache-control"], "no-store")
                self.assertIn("Content-Disposition", download.headers["access-control-expose-headers"])
                self.assertEqual(
                    download.headers["content-disposition"],
                    f"attachment; filename=\"{name}\"; filename*=UTF-8''{quote(updated_name, safe='')}",
                )
                with self.sessions() as session:
                    current = session.scalar(select(Chunk).where(Chunk.document_id == document_id))
                    new_version = str(current.source_file_version_id)
                self.assertNotEqual(old_version, new_version)
                # An uncited new version is not accessible to the ordinary user.
                self.assertEqual(self.client.get(f"/source-files/{new_version}").status_code, 404)
                second = self.ask(first["conversation_id"])
                self.assertEqual(second["sources"][0]["source_file_version_id"], new_version)
                self.assertEqual(self.client.get(f"/source-files/{new_version}").content, new)
                self.assertEqual(self.client.get(f"/source-files/{old_version}").content, old)
                history = self.client.get(f"/conversations/{first['conversation_id']}/messages").json()
                citations = [message["citations"][0] for message in history if message["role"] == "assistant"]
                self.assertEqual([item["source_file_version_id"] for item in citations], [old_version, new_version])
                # Deletion revokes every version while the saved answer remains.
                self.assertEqual(self.client.delete(f"/admin/knowledge-sources/{document_id}").status_code, 204)
                self.assertEqual(self.client.get(download_path).status_code, 404)
                for version in (old_version, new_version):
                    self.assertEqual(self.client.get(f"/source-files/{version}").status_code, 404)
                with self.sessions() as session:
                    self.assertEqual(session.scalar(select(func.count(SourceFileVersion.id)).where(SourceFileVersion.document_id == document_id)), 0)
                    self.assertEqual(session.scalar(select(func.count(Message.id)).where(Message.conversation_id == UUID(first["conversation_id"]))), 4)
                self.assertEqual(list(self.storage.iterdir()), [])

    def test_admin_download_rejects_regular_user_and_missing_original(self):
        document_id = self.upload()
        path = f"/admin/knowledge-sources/{document_id}/file"
        del app.dependency_overrides[require_admin]
        self.assertEqual(self.client.get(path).status_code, 403)

        app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(self.admin_id)
        self.assertEqual(self.client.get(path).content, b"old source")
        next(self.storage.glob("*.txt")).unlink()
        missing = self.client.get(path)
        self.assertEqual(missing.status_code, 503)
        self.assertEqual(missing.json(), {"detail": "Source file is unavailable"})

        del app.dependency_overrides[get_authenticated_user]
        self.assertEqual(self.client.get(path).status_code, 401)

    def test_owner_other_user_admin_and_forged_user_citation_permissions(self):
        self.upload()
        answer = self.ask()
        source = answer["sources"][0]
        path = f"/source-files/{source['source_file_version_id']}"
        outsider = uuid4()
        app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(outsider)
        self.assertEqual(self.client.get(path).status_code, 404)
        with self.sessions() as session:
            conversation = Conversation(id=uuid4(), user_id=outsider, title="Other user", is_pinned=False)
            session.add(conversation)
            session.add(Message(id=uuid4(), conversation_id=conversation.id, role="user", content="Forged citation", citations=[source]))
            session.commit()
        self.assertEqual(self.client.get(path).status_code, 404)
        with self.sessions() as session:
            session.add(Message(id=uuid4(), conversation_id=conversation.id, role="assistant", content="Mismatched document", citations=[{**source, "document_id": str(uuid4())}]))
            session.commit()
        self.assertEqual(self.client.get(path).status_code, 404)
        app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(self.admin_id)
        self.assertEqual(self.client.get(path).status_code, 200)
        del app.dependency_overrides[get_authenticated_user]
        self.assertEqual(self.client.get(path).status_code, 401)

    def test_failed_upload_replace_and_delete_commit_preserve_storage_consistency(self):
        with patch("sqlalchemy.orm.Session.commit", side_effect=SQLAlchemyError("private error")):
            response = self.client.post("/documents", files={"file": ("source.txt", b"new bytes", "text/plain")})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(list(self.storage.iterdir()), [])
        document_id = self.upload()
        answer = self.ask()
        old_version = answer["sources"][0]["source_file_version_id"]
        before = {p.name: p.read_bytes() for p in self.storage.iterdir()}
        with patch("sqlalchemy.orm.Session.commit", side_effect=SQLAlchemyError("private error")):
            response = self.client.put(f"/admin/knowledge-sources/{document_id}/file", files={"file": ("new.txt", b"replacement", "text/plain")})
        self.assertEqual(response.status_code, 503)
        self.assertEqual({p.name: p.read_bytes() for p in self.storage.iterdir()}, before)
        with patch("sqlalchemy.orm.Session.commit", side_effect=SQLAlchemyError("private error")):
            response = self.client.delete(f"/admin/knowledge-sources/{document_id}")
        self.assertEqual(response.status_code, 503)
        self.assertEqual({p.name: p.read_bytes() for p in self.storage.iterdir()}, before)
        self.assertEqual(self.client.get(f"/source-files/{old_version}").content, b"old source")

    def test_migration_keeps_parent_and_generates_postgresql_foreign_key_ddl_offline(self):
        backend = Path(__file__).resolve().parents[1]
        graph = ScriptDirectory(str(backend / "migrations"))
        self.assertEqual(graph.get_revision("c2a1e8d4f6b0").down_revision, "f9d4b2c7e501")
        migration = runpy.run_path(str(backend / "migrations/versions/c2a1e8d4f6b0_add_source_file_versions.py"))
        output = StringIO()
        context = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
        with Operations.context(context):
            migration["upgrade"]()
        ddl = output.getvalue()
        self.assertIn("CREATE TABLE source_file_versions", ddl)
        self.assertIn("fk_chunks_source_file_version_id", ddl)
        self.assertIn("ON DELETE SET NULL", ddl)
        self.assertIn("ON DELETE CASCADE", ddl)


if __name__ == "__main__":
    unittest.main()
