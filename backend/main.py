import logging
import os
import re
from typing import Annotated
from urllib.parse import unquote

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from auth import AuthenticatedUser, get_account_role, get_authenticated_user
from database import engine
from rag.admin_accounts import router as admin_accounts_router
from rag.admin_router import router as admin_router
from rag.admin_statistics import router as admin_statistics_router
from rag.conversation_router import READ_VERSION_HEADER, router as conversation_router
from rag.router import router as documents_router
from rag.progress_router import router as progress_router
from rag.source_file_router import router as source_file_router


service_router = APIRouter()


@service_router.get("/auth/session")
def session_access(
    response: Response,
    user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    return {"role": "user" if get_account_role(user) == "user" else "admin"}


@service_router.get("/health")
def health(response: Response = None) -> dict[str, str]:
    revision = os.getenv("RENDER_GIT_COMMIT", "")
    if response is not None and re.fullmatch(r"[0-9a-f]{40}", revision):
        response.headers["X-App-Revision"] = revision[:12]
        response.headers["Cache-Control"] = "no-store"
    return {"status": "ok"}


@service_router.get("/health/db")
def database_health() -> dict[str, str]:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as error:
        raise HTTPException(status_code=503, detail="Database unavailable") from error

    return {"status": "ok"}


def create_app() -> FastAPI:
    app = FastAPI(title="RAG Chatbot API")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "https://vlu-assistant.onrender.com"],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "Authorization"],
        expose_headers=["Content-Disposition", READ_VERSION_HEADER],
    )
    app.include_router(documents_router)
    app.include_router(progress_router)
    app.include_router(source_file_router)
    app.include_router(conversation_router)
    app.include_router(admin_router)
    app.include_router(admin_accounts_router)
    app.include_router(admin_statistics_router)
    app.include_router(service_router)
    return app


def omit_account_search_query(record: logging.LogRecord) -> bool:
    # Uvicorn supplies the request target as the third access-log argument.
    args = record.args
    if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
        path, has_query, _ = args[2].partition("?")
        if has_query and unquote(path).rstrip("/") == "/admin/accounts":
            record.args = (*args[:2], path, *args[3:])
    return True


logging.getLogger("uvicorn.access").addFilter(omit_account_search_query)
app = create_app()
