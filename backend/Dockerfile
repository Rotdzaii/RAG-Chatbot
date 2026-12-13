FROM python:3.12-slim-bookworm AS dependencies

WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:0.12.13 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

FROM python:3.12-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tesseract-ocr \
        tesseract-ocr-eng \
        tesseract-ocr-vie \
    && rm -rf /var/lib/apt/lists/* \
    && languages="$(/usr/bin/tesseract --list-langs)" \
    && printf '%s\n' "$languages" | grep -qx eng \
    && printf '%s\n' "$languages" | grep -qx vie \
    && useradd --create-home --uid 10001 chatbot

WORKDIR /app
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    OMP_THREAD_LIMIT=1 \
    RAG_TESSERACT_CMD=/usr/bin/tesseract

COPY --from=dependencies /app/.venv /app/.venv
COPY alembic.ini auth.py config.py database.py main.py ./
COPY migrations/ ./migrations/
COPY rag/ ./rag/

USER chatbot
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port \"${PORT:-10000}\""]
