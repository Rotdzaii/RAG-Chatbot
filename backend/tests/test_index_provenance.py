import inspect
import unittest
from unittest.mock import patch

from rag.chunking import chunk_text_with_offsets
from rag.index_provenance import (
    BASELINE_EMBEDDING_PROFILE,
    CHUNKING_PROFILE,
    OLLAMA_EMBEDDING_PROFILE,
    PDF_PAGE_CHUNKING_PROFILE,
    current_chunking_profile,
    current_embedding_profile,
)


class IndexProvenanceTests(unittest.TestCase):
    def test_chunking_profile_describes_ingestion_defaults(self) -> None:
        parameters = inspect.signature(chunk_text_with_offsets).parameters
        self.assertEqual(parameters["chunk_size"].default, 1000)
        self.assertEqual(parameters["overlap"].default, 150)
        if "align_to_words" in parameters:
            self.assertFalse(parameters["align_to_words"].default)
        self.assertEqual(CHUNKING_PROFILE, "fixed-character-window:1000:150:v2:pdf-ocr-vie-eng")
        self.assertIn(":v5:", current_chunking_profile("application/pdf"))

    def test_embedding_model_change_changes_current_profile(self) -> None:
        with patch("rag.index_provenance.uses_ollama_embeddings", return_value=False):
            self.assertEqual(current_embedding_profile(), BASELINE_EMBEDDING_PROFILE)
            with patch("rag.index_provenance.MODEL", "replacement-model"):
                self.assertNotEqual(current_embedding_profile(), BASELINE_EMBEDDING_PROFILE)

    def test_local_vectors_and_page_local_chunks_have_separate_profiles(self) -> None:
        with patch("rag.index_provenance.uses_ollama_embeddings", return_value=True):
            self.assertEqual(current_embedding_profile(), OLLAMA_EMBEDDING_PROFILE)
            self.assertEqual(current_chunking_profile("application/pdf"), PDF_PAGE_CHUNKING_PROFILE)
            self.assertEqual(current_chunking_profile("text/plain"), CHUNKING_PROFILE)

    def test_gemini_pdf_uses_page_local_chunks(self) -> None:
        with (
            patch("rag.index_provenance.uses_ollama_embeddings", return_value=False),
            patch("rag.index_provenance.uses_openrouter_embeddings", return_value=False),
        ):
            self.assertEqual(current_embedding_profile(), BASELINE_EMBEDDING_PROFILE)
            self.assertEqual(current_chunking_profile("application/pdf"), PDF_PAGE_CHUNKING_PROFILE)
            self.assertEqual(current_chunking_profile("text/html"), CHUNKING_PROFILE)


if __name__ == "__main__":
    unittest.main()
