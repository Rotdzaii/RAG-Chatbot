"""Exercise native reader lifetime and memory-only diagnostics without a provider."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest
from unittest.mock import patch

from rag.extraction import ExtractedContent, extract_content
from rag.pdf_memory import log_pdf_memory


class PDFMemoryTests(unittest.TestCase):
    def test_linux_memory_counters_and_unavailable_cgroup(self):
        status = "Name: uvicorn\nVmHWM: 230400 kB\nVmRSS: 204800 kB\n"
        for value, expected in (("314572800", "307200"), (FileNotFoundError(), "None")):
            with self.subTest(value=value), patch("rag.pdf_memory.Path.read_text", side_effect=[status, value]):
                with self.assertLogs("uvicorn.error", level="INFO") as logs:
                    log_pdf_memory("parse")
                self.assertIn("stage=parse", logs.output[0])
                self.assertIn("rss_kib=204800 process_peak_kib=230400 container_kib=" + expected, logs.output[0])

    def test_unavailable_metrics_do_not_break_uploads(self):
        with patch("rag.pdf_memory.Path.read_text", side_effect=OSError("unavailable")):
            log_pdf_memory("parse")

    def test_one_pdf_parse_at_a_time_and_lock_released_after_error(self):
        entered, release, waiting, second = Event(), Event(), Event(), Event()

        def parse(data):
            if data == b"first":
                entered.set()
                self.assertTrue(release.wait(5))
                raise ValueError("bad page")
            second.set()
            return ExtractedContent("valid text")

        def next_upload():
            waiting.set()
            return extract_content(b"next", "application/pdf")

        with patch("rag.extraction._extract_pdf_content", side_effect=parse), ThreadPoolExecutor(2) as pool:
            first = pool.submit(extract_content, b"first", "application/pdf")
            try:
                self.assertTrue(entered.wait(5))
                following = pool.submit(next_upload)
                self.assertTrue(waiting.wait(5))
                self.assertFalse(second.wait(0.1))
                self.assertEqual(extract_content(b"txt", "text/plain").text, "txt")
            finally:
                release.set()
            with self.assertRaisesRegex(ValueError, "bad page"):
                first.result(timeout=5)
            self.assertEqual(following.result(timeout=5).text, "valid text")
