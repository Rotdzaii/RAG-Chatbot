import math
from time import perf_counter

from langchain_google_genai import GoogleGenerativeAIEmbeddings
from ollama import Client

from rag.ollama_models import DEFAULT_OLLAMA_URL, ollama_client_kwargs
from rag.question_drafts import live_draft
from rag.openrouter_streaming import cancellable
from rag.openrouter_models import openrouter_embedding_model
from rag.provider_errors import MODEL_CALL_ERRORS, OLLAMA_CALL_ERRORS, log_provider_failure, wrap_provider_error
from rag.tracing import OLLAMA_DURATION_FIELDS, log_ollama_timing


MODEL = "gemini-embedding-001"
OLLAMA_EMBEDDING_MODEL = "embeddinggemma:latest"
OUTPUT_DIMENSIONALITY = 768
_DOCUMENT_PREFIX = "title: none | text: "
_QUERY_PREFIX = "task: search result | query: "


def uses_ollama_embeddings() -> bool:
    from config import settings

    return getattr(settings, "rag_embedding_provider", "gemini") == "ollama"


def uses_openrouter_embeddings() -> bool:
    from config import settings

    return getattr(settings, "rag_embedding_provider", "gemini") == "openrouter"


def _openrouter_embed(texts: list[str]) -> list[list[float]]:
    started = perf_counter()
    try:
        if live_draft():
            from config import settings
            import httpx
            from rag.openrouter_models import OPENROUTER_API_BASE, OPENROUTER_EMBEDDING_MODEL

            async def embed():
                headers = {"Authorization": f"Bearer {settings.openrouter_api_key.get_secret_value()}"}
                async with httpx.AsyncClient(timeout=settings.openrouter_timeout_seconds) as client:
                    response = await client.post(f"{OPENROUTER_API_BASE}/embeddings", headers=headers,
                        json={"model": OPENROUTER_EMBEDDING_MODEL, "input": texts,
                              "dimensions": OUTPUT_DIMENSIONALITY, "encoding_format": "float"})
                    response.raise_for_status()
                    rows = sorted(response.json()["data"], key=lambda row: row["index"])
                    return [row["embedding"] for row in rows]
            return cancellable(embed)
        return openrouter_embedding_model(OUTPUT_DIMENSIONALITY).embed_documents(texts)
    except MODEL_CALL_ERRORS as error:
        log_provider_failure("embedding", error)
        raise wrap_provider_error(
            error, error_stage="embedding", elapsed_ms=(perf_counter() - started) * 1000,
        ) from None


def _ollama_embed(texts: list[str], prefix: str) -> list[list[float]]:
    from config import settings

    started = perf_counter()
    try:
        response = Client(
            host=getattr(settings, "ollama_base_url", DEFAULT_OLLAMA_URL),
            **ollama_client_kwargs(settings),
        ).embed(model=OLLAMA_EMBEDDING_MODEL, input=[prefix + text for text in texts], truncate=False)
    except OLLAMA_CALL_ERRORS as error:
        log_provider_failure("embedding", error)
        raise wrap_provider_error(
            error, error_stage="embedding", elapsed_ms=(perf_counter() - started) * 1000,
        ) from None
    if getattr(settings, "rag_trace_enabled", False):
        log_ollama_timing("embedding_query" if prefix == _QUERY_PREFIX else "embedding_documents",
                          (perf_counter() - started) * 1000,
                          response.model_dump(include=set(OLLAMA_DURATION_FIELDS)))
    return response.embeddings


def _get_embeddings() -> GoogleGenerativeAIEmbeddings:
    from config import settings

    if settings.gemini_api_key is None:
        raise RuntimeError("GEMINI_API_KEY is required for embeddings")

    api_key = settings.gemini_api_key.get_secret_value()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is required for embeddings")

    return GoogleGenerativeAIEmbeddings(
        model=MODEL,
        api_key=api_key,
        output_dimensionality=OUTPUT_DIMENSIONALITY,
    )


def _normalize_vectors(
    embeddings: list[list[float]] | None, expected_count: int
) -> list[list[float]]:
    if embeddings is None or len(embeddings) != expected_count:
        raise ValueError("Embedding response count mismatch")

    normalized_vectors: list[list[float]] = []
    for values in embeddings:
        vector = [float(value) for value in values]
        if len(vector) != OUTPUT_DIMENSIONALITY:
            raise ValueError(
                f"Embedding vector must have {OUTPUT_DIMENSIONALITY} dimensions"
            )

        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0:
            raise ValueError("Embedding vector must not be zero")
        if not math.isfinite(norm):
            raise ValueError("Embedding vector must be finite")

        normalized_vectors.append([value / norm for value in vector])

    return normalized_vectors


def embed_documents(texts: list[str]) -> list[list[float]]:
    if not texts or any(not text.strip() for text in texts):
        raise ValueError("Document texts must not be blank")

    if uses_openrouter_embeddings():
        embeddings = _openrouter_embed(texts)
    elif uses_ollama_embeddings():
        embeddings = _ollama_embed(texts, _DOCUMENT_PREFIX)
    else:
        embeddings = _get_embeddings().embed_documents(texts)
    return _normalize_vectors(embeddings, len(texts))


def embed_query(text: str) -> list[float]:
    if not text.strip():
        raise ValueError("Query text must not be blank")

    if uses_openrouter_embeddings():
        embeddings = _openrouter_embed([text])
    elif uses_ollama_embeddings():
        embeddings = _ollama_embed([text], _QUERY_PREFIX)
    else:
        embeddings = [_get_embeddings().embed_query(text)]
    return _normalize_vectors(embeddings, 1)[0]
