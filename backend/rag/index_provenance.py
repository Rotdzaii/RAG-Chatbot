"""Internal IDs for the ingestion configuration that produced a vector.

The IDs describe our configuration, not an immutable provider-side model revision.
Changing extraction/chunking/normalization requires reviewing and bumping the
corresponding ID before ingesting new documents.
"""

from rag.embeddings import (
    MODEL, OLLAMA_EMBEDDING_MODEL, OUTPUT_DIMENSIONALITY, uses_ollama_embeddings, uses_openrouter_embeddings,
)
from rag.openrouter_models import OPENROUTER_EMBEDDING_MODEL


BASELINE_EMBEDDING_PROFILE = "gemini-embedding-001:768:l2:v1"
OLLAMA_EMBEDDING_PROFILE = f"ollama:{OLLAMA_EMBEDDING_MODEL}:{OUTPUT_DIMENSIONALITY}:l2:retrieval-prompts:v1"
OPENROUTER_EMBEDDING_PROFILE = f"openrouter:{OPENROUTER_EMBEDDING_MODEL}:{OUTPUT_DIMENSIONALITY}:l2:v1"
CHUNKING_PROFILE = "fixed-character-window:1000:150:v2:pdf-ocr-vie-eng"
OLLAMA_PDF_CHUNKING_PROFILE = "fixed-character-window:1000:150:v2:pdf-ocr-vie-eng:page-local"


def current_embedding_profile() -> str:
    if uses_openrouter_embeddings():
        return OPENROUTER_EMBEDDING_PROFILE
    if uses_ollama_embeddings():
        return OLLAMA_EMBEDDING_PROFILE
    return f"{MODEL}:{OUTPUT_DIMENSIONALITY}:l2:v1"


def current_chunking_profile(mime_type: str) -> str:
    if mime_type == "application/pdf" and (uses_ollama_embeddings() or uses_openrouter_embeddings()):
        return OLLAMA_PDF_CHUNKING_PROFILE
    return CHUNKING_PROFILE
