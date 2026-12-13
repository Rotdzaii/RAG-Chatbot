"""Layout-sensitive PDF regression tests using generated rows and real page-local offsets."""
import os
from types import SimpleNamespace
import unittest

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://localhost/offline")

from rag.chunking import chunk_pdf_page, chunk_text_with_offsets
from rag.course_tables import read_course_rows


def source(index, text, page=8, document=1, version=1):
    return SimpleNamespace(content=text, chunk_index=index, page_start=page, page_end=page,
                           document_id=document, source_file_version_id=version)


class TableBoundaryTests(unittest.TestCase):
    def test_long_table_preserves_all_rows_and_labels_on_new_and_existing_indexes(self):
        rows = [f"KT{i:04} | Phân tích tài chính doanh nghiệp {i} | {1+i%4}" for i in range(37)]
        text = "Học kỳ 3:\nMã HP | Tên học phần | Số TC\n" + "\n".join(rows)
        for split in (chunk_text_with_offsets, chunk_pdf_page):
            with self.subTest(split=split.__name__):
                chunks = split(text)
                self.assertGreater(len(chunks), 1)
                self.assertTrue(all(c.content == text[c.start_offset:c.end_offset] and len(c.content) <= 1000
                                    for c in chunks))
                if split == chunk_pdf_page:
                    self.assertTrue(all(row in [l for c in chunks for l in c.content.splitlines()] for row in rows))
                courses = read_course_rows([source(i, chunk.content) for i, chunk in enumerate(chunks)])
                self.assertEqual(len(courses), len(rows))
                for course in courses:
                    i = int(course.code[2:])
                    self.assertEqual(set(course.credits), {1 + i % 4})
                    self.assertEqual(set(course.terms), {3})
                    self.assertIn(rows[i], course.terms[3].content)

    def test_no_label_inheritance_across_boundaries_or_unversioned_text(self):
        header = "Học kỳ 5:\nMã HP | Tên học phần | Số TC\nAB1111 | Nghiên cứu | 3"
        row = "AB2222 | Trắc địa | 4"
        for changed in (source(1, row, page=9), source(1, row, document=2), source(1, row, version=2),
                        source(2, row), source(1, row, version=None), source(1, "Ghi chú: kết thúc\n"+row)):
            with self.subTest(changed=changed):
                courses = read_course_rows([source(0, header), changed])
                self.assertTrue(all(c.code != "ab2222" or not (c.credits or c.terms) for c in courses))

    def test_complete_rows_near_boundary_and_reordered_headers(self):
        table = "Học kỳ 6:\nMã HP | Tên học phần | Số TC\n" + "\n".join(
            f"XY{i:04} | Đồ án số {i} | 3" for i in range(7))
        page = "Lời giới thiệu.\n" * 55 + table
        chunks = chunk_pdf_page(page)
        self.assertTrue(any(table in c.content for c in chunks))
        first = source(0, table)
        next_table = source(1, "Học kỳ 8:\nSố TC | Mã HP | Tên học phần\n5 | XY4001 | Kỹ năng")
        courses = read_course_rows([first, next_table])
        final = next(c for c in courses if c.code == "xy4001")
        self.assertEqual((set(final.credits), set(final.terms)), ({5}, {8}))

    def test_giant_line_bounded_offsets_no_gaps_and_plain_text_unchanged(self):
        text = "Mã HP | Tên học phần | Số TC\n" + "x" * 3120 + "\nKT1234 | Phân tích | 3"
        chunks = chunk_pdf_page(text)
        self.assertLess(len(chunks), 10)
        self.assertIn("KT1234 | Phân tích | 3", chunks[-1].content)
        covered = set()
        for c in chunks:
            self.assertEqual(text[c.start_offset:c.end_offset], c.content)
            self.assertLessEqual(len(c.content), 1000)
            covered.update(range(c.start_offset, c.end_offset))
        self.assertFalse(any(i not in covered for i, ch in enumerate(text) if not ch.isspace()))
        prose = "Đoạn văn thông thường. " * 95
        self.assertEqual(chunk_pdf_page(prose), chunk_text_with_offsets(prose))
