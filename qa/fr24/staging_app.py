"""FR-24 test service with its own disposable database and HTTPS fixture."""

import logging
import os
import re
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from secrets import compare_digest
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy import text

from auth import require_admin
from config import settings
from database import Base, SessionLocal, engine
from rag import admin_router, ingestion, retrieval, url_sources
from rag.admin_router import router as source_router

host = os.environ["RENDER_EXTERNAL_HOSTNAME"]
test_key = os.environ["FR24_TEST_KEY"]
database_url = urlsplit(settings.database_url)
if (
    os.getenv("IN_CONTAINER_FR24") != "1"
    or os.environ.get("RENDER_SERVICE_NAME") != "rag-chatbot-fr24-staging"
    or not re.fullmatch(r"rag-chatbot-fr24-staging(?:-[a-z0-9]+)?\.onrender\.com", host)
    or database_url.hostname != "127.0.0.1"
    or database_url.port != 15432
    or database_url.username != "fr24_qa"
    or len(test_key) < 24
):
    raise RuntimeError("FR-24 runner requires the isolated test service")

fixture_url = "https://raw.githubusercontent.com/Rotdzaii/RAG-Chatbot/refs/heads/codex/fr24-fixture/qa/fr24.txt"
no_store = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}
url_sources.ALLOWED_HOSTS = frozenset({"raw.githubusercontent.com"})
normalize_source_url = url_sources.normalize_source_url


def normalize_fixture_url(value: str) -> str:
    normalized = normalize_source_url(value)
    if normalized != fixture_url:
        raise url_sources.SourceURLValidationError("Only the FR-24 fixture URL is available")
    return normalized


url_sources.normalize_source_url = normalize_fixture_url
admin_router.normalize_source_url = normalize_fixture_url
fetch_source = admin_router.fetch_source


def fetch_test_source(value: str):
    try:
        return fetch_source(value)
    except url_sources.SourceFetchError as error:
        logging.getLogger("uvicorn.error").warning(
            "FR-24 HTTPS fixture fetch: %s. Cause: %s", error, error.__cause__,
        )
        raise


admin_router.fetch_source = fetch_test_source


def fixture_vector(value: str) -> list[float]:
    """Make repeatable vectors for the synthetic fixture without a provider key."""
    vector = [0.0] * 768
    for term in re.findall(r"[a-z0-9]+", value.lower()):
        index = int.from_bytes(sha256(term.encode()).digest()[:4], "big") % len(vector)
        vector[index] += 1
    return vector


ingestion.embed_documents = lambda values: list(map(fixture_vector, values))
retrieval.embed_query = fixture_vector


@asynccontextmanager
async def lifespan(_app: FastAPI):
    with engine.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        Base.metadata.create_all(connection)
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
console = Path(__file__).with_name("console.html")
query = "FR 24 fixture official training reference code test"


def require_test_key(authorization: str = Header(default="")) -> None:
    if not compare_digest(authorization, f"Bearer {test_key}"):
        raise HTTPException(401, "Staging test key required")


app.dependency_overrides[require_admin] = require_test_key
allowed_routes = {
    "/admin/knowledge-sources",
    "/admin/knowledge-sources/url",
    "/admin/knowledge-sources/{source_id}/refresh",
}
staging_source_router = APIRouter()
staging_source_router.routes.extend(route for route in source_router.routes if route.path in allowed_routes)
app.include_router(staging_source_router)


@app.get("/health")
def health():
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    return {"status": "ok", "fixture_url": fixture_url}


@app.get("/", response_class=HTMLResponse)
def test_console():
    return HTMLResponse(console.read_text(encoding="utf-8"), headers=no_store)


@app.get("/qa/retrieve", dependencies=[Depends(require_test_key)])
def read_index():
    with SessionLocal() as session:
        hits = retrieval.retrieve_chunks(session, query)
    return {"hits": [
        {"id": hit.chunk_id, "source_id": hit.document_id, "url": hit.source_url,
         "content": hit.content, "distance": hit.cosine_distance}
        for hit in hits
    ]}
