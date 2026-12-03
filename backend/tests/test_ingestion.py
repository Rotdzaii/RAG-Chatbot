from hashlib import sha256
from pathlib import Path
import sys
import tempfile
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch


fake_config = ModuleType("config")
fake_config.settings = SimpleNamespace(
    database_url="postgresql+psycopg://user:password@localhost/test"
)
sys.modules.setdefault("config", fake_config)

from rag.chunking import TextChunk
from rag.extraction import ExtractedContent
from rag.ingestion import MAX_URL_CHUNKS, SourceEmbeddingError, ingest_document
from rag.index_provenance import CHUNKING_PROFILE, current_embedding_profile


class IngestDocumentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.storage = tempfile.TemporaryDirectory()
        self.addCleanup(self.storage.cleanup)
        storage_patch = patch("rag.source_files.source_file_directory", return_value=Path(self.storage.name))
        storage_patch.start()
        self.addCleanup(storage_patch.stop)

    def test_persists_document_with_ordered_chunks(self) -> None:
        session = Mock()

        with (
            patch(
                "rag.ingestion.extract_content",
                return_value=ExtractedContent("first second"),
            ),
            patch(
                "rag.ingestion.chunk_text_with_offsets",
                return_value=[
                    TextChunk("first", 0, 5),
                    TextChunk("second", 6, 12),
                ],
            ),
            patch(
                "rag.ingestion.embed_documents",
                return_value=[[0.1, 0.2], [0.3, 0.4]],
            ),
        ):
            document = ingest_document(
                session, "notes.txt", "text/plain", b"source content"
            )

        self.assertEqual(document.filename, "notes.txt")
        self.assertEqual(document.mime_type, "text/plain")
        self.assertEqual(
            document.content_hash, sha256(b"source content").hexdigest()
        )
        self.assertEqual(document.embedding_profile, current_embedding_profile())
        self.assertEqual(document.chunking_profile, CHUNKING_PROFILE)
        self.assertEqual([chunk.chunk_index for chunk in document.chunks], [0, 1])
        self.assertEqual([chunk.content for chunk in document.chunks], ["first", "second"])
        self.assertEqual(
            [(chunk.page_start, chunk.page_end) for chunk in document.chunks],
            [(None, None), (None, None)],
        )
        self.assertEqual(
            [chunk.embedding for chunk in document.chunks], [[0.1, 0.2], [0.3, 0.4]]
        )
        session.add.assert_called_once_with(document)
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()

    def test_preprocessing_failure_does_not_mutate_session(self) -> None:
        session = Mock()

        with patch(
            "rag.ingestion.extract_content", side_effect=ValueError("invalid")
        ):
            with self.assertRaisesRegex(ValueError, "invalid"):
                ingest_document(session, "notes.txt", "text/plain", b"source")

        session.add.assert_not_called()
        session.commit.assert_not_called()
        session.rollback.assert_not_called()

    def test_rejects_embedding_count_mismatch_without_mutating_session(self) -> None:
        session = Mock()

        with (
            patch(
                "rag.ingestion.extract_content",
                return_value=ExtractedContent("first second"),
            ),
            patch(
                "rag.ingestion.chunk_text_with_offsets",
                return_value=[
                    TextChunk("first", 0, 5),
                    TextChunk("second", 6, 12),
                ],
            ),
            patch("rag.ingestion.embed_documents", return_value=[[0.1, 0.2]]),
        ):
            with self.assertRaises(SourceEmbeddingError) as failure:
                ingest_document(session, "notes.txt", "text/plain", b"source")
            self.assertIn("counts must match", str(failure.exception.__cause__))

        session.add.assert_not_called()
        session.commit.assert_not_called()
        session.rollback.assert_not_called()

    def test_rolls_back_when_commit_fails(self) -> None:
        session = Mock()
        session.commit.side_effect = RuntimeError("database error")

        with (
            patch(
                "rag.ingestion.extract_content",
                return_value=ExtractedContent("chunk"),
            ),
            patch(
                "rag.ingestion.chunk_text_with_offsets",
                return_value=[TextChunk("chunk", 0, 5)],
            ),
            patch("rag.ingestion.embed_documents", return_value=[[0.1, 0.2]]),
        ):
            with self.assertRaisesRegex(RuntimeError, "database error"):
                ingest_document(session, "notes.txt", "text/plain", b"source")

        session.add.assert_called_once()
        session.commit.assert_called_once_with()
        session.rollback.assert_called_once_with()
        self.assertEqual(list(Path(self.storage.name).iterdir()), [])

    def test_pdf_chunks_keep_page_ranges_across_a_page_boundary(self) -> None:
        session = Mock()
        first_page = "A" * 600
        second_page = "B" * 600
        loader_pages = [
            SimpleNamespace(page_content=first_page),
            SimpleNamespace(page_content=second_page),
        ]

        with (
            patch("rag.extraction.PyPDFLoader.load", return_value=loader_pages),
            patch(
                "rag.ingestion.embed_documents",
                return_value=[[0.1], [0.2]],
            ) as embed,
        ):
            document = ingest_document(
                session, "handbook.pdf", "application/pdf", b"pdf bytes"
            )

        embed.assert_called_once_with(
            [first_page + "\n\n" + second_page[:398], second_page[248:]]
        )
        self.assertEqual(
            [(chunk.page_start, chunk.page_end) for chunk in document.chunks],
            [(1, 2), (2, 2)],
        )
        self.assertEqual(document.content_hash, sha256(b"pdf bytes").hexdigest())
        self.assertEqual(len(document.file_versions), 1)
        self.assertEqual(document.chunks[0].source_file_version_id, document.file_versions[0].id)
        self.assertEqual(
            (Path(self.storage.name) / f"{document.file_versions[0].id.hex}.pdf").read_bytes(),
            b"pdf bytes",
        )
        session.add.assert_called_once_with(document)
        session.commit.assert_called_once_with()

    def test_pdf_extraction_error_never_embeds_or_mutates_session(self) -> None:
        session = Mock()

        with (
            patch(
                "rag.extraction.PyPDFLoader.load",
                side_effect=ValueError("loader failed"),
            ),
            patch("rag.ingestion.embed_documents") as embed,
        ):
            with self.assertRaisesRegex(ValueError, "loader failed"):
                ingest_document(
                    session, "broken.pdf", "application/pdf", b"broken"
                )

        embed.assert_not_called()
        session.add.assert_not_called()
        session.commit.assert_not_called()
        session.rollback.assert_not_called()

    def test_txt_chunks_have_no_page_range(self) -> None:
        session = Mock()

        with patch(
            "rag.ingestion.embed_documents", return_value=[[0.1, 0.2]]
        ):
            document = ingest_document(
                session,
                "notes.txt",
                "text/plain",
                b"plain text without pages",
            )

        self.assertEqual(len(document.chunks), 1)
        self.assertIsNone(document.chunks[0].page_start)
        self.assertIsNone(document.chunks[0].page_end)
        self.assertEqual(
            document.content_hash,
            sha256(b"plain text without pages").hexdigest(),
        )
        self.assertEqual(document.chunks[0].source_file_version_id, document.file_versions[0].id)

    def test_uploaded_filename_never_becomes_storage_path(self) -> None:
        session = Mock()
        with patch("rag.ingestion.embed_documents", return_value=[[0.1, 0.2]]):
            document = ingest_document(session, "../outside.txt", "text/plain", b"safe")
        self.assertEqual(
            [path.name for path in Path(self.storage.name).iterdir()],
            [f"{document.file_versions[0].id.hex}.txt"],
        )

    def test_url_html_uses_extracted_text_and_records_source(self) -> None:
        session = Mock()
        raw_html = b"<nav>Navigation</nav><h1>Marketing at VLU</h1>"
        with patch("rag.ingestion.embed_documents", return_value=[[0.1, 0.2]]) as embed:
            document = ingest_document(
                session,
                "marketing.html",
                "text/html",
                raw_html,
                source_url="https://www.vlu.edu.vn/academics/marketing",
            )

        self.assertEqual(document.source_type, "url")
        self.assertEqual(document.source_url, "https://www.vlu.edu.vn/academics/marketing")
        self.assertEqual(document.mime_type, "text/html")
        self.assertEqual(document.content_hash, sha256(raw_html).hexdigest())
        self.assertEqual(document.file_versions, [])
        self.assertEqual([chunk.content for chunk in document.chunks], ["Marketing at VLU"])
        embed.assert_called_once_with(["Marketing at VLU"])

    def test_url_chunk_limit_prevents_embedding_and_database_work(self) -> None:
        session = Mock()
        content = b"a " * (MAX_URL_CHUNKS * 500)
        with patch("rag.ingestion.embed_documents") as embed:
            with self.assertRaisesRegex(ValueError, "exceeds 50 chunks"):
                ingest_document(
                    session,
                    "long.txt",
                    "text/plain",
                    content,
                    source_url="https://www.vlu.edu.vn/long",
                )
        embed.assert_not_called()
        session.add.assert_not_called()
        session.commit.assert_not_called()

    def test_rejects_blank_filename_without_mutating_session(self) -> None:
        session = Mock()

        with self.assertRaisesRegex(ValueError, "Filename must not be blank"):
            ingest_document(session, " \t", "text/plain", b"source")

        session.add.assert_not_called()
        session.commit.assert_not_called()
        session.rollback.assert_not_called()


if __name__ == "__main__":
    unittest.main()
