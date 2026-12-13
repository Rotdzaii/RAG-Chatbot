"""Offline regression checks for authoritative program fields and PDF layout."""
import unittest
from uuid import uuid4

import test_source_activation  # noqa: F401 - configure the offline database fixture
from rag.program_evidence import ProgramRecord
from rag.retrieval import RetrievedChunk


def record_for(*pages):
    document, version = uuid4(), uuid4()
    record = ProgramRecord(document, "test.pdf", None, None)
    for i, content in enumerate(pages):
        record.observe(RetrievedChunk(
            chunk_id=uuid4(), document_id=document, filename=record.filename,
            chunk_index=i, content=content, cosine_distance=None, page_start=i + 1,
            page_end=i + 1, source_file_version_id=version, mime_type="application/pdf",
        ), True)
    return record


class ProgramDeclarationTests(unittest.TestCase):
    def check_accounting(self, first):
        record = record_for(first, "Học phần cơ bản")
        self.assertEqual(record.name, "Kế toán")
        self.assertEqual(set(record.codes), {"7340301"})
        self.assertEqual([s.page_start for s in record.evidence("k31")], [1])

    def test_rows(self):
        self.check_accounting("Tên ngành: Kế toán\nMã ngành: 7340301\nKhóa: K31")

    def test_wrapped_name(self):
        self.check_accounting("Chương trình đào tạo\nTên ngành: Kế\ntoán\nMã ngành: 7340301\nKhóa: K31")

    def test_flat_columns(self):
        self.check_accounting("CHƯƠNG TRÌNH ĐÀO TẠO\nTên ngành\nMã ngành\nKhóa\nKế toán\n7340301\nK31")

    def test_wrapped_label(self):
        self.check_accounting("CHƯƠNG TRÌNH ĐÀO TẠO\nTên ngành: Kế toán\nMã\nngành: 7340301\nKhóa: K31")

    def test_bilingual(self):
        self.check_accounting("Chương trình đào tạo\nTên ngành / Major: Kế toán\n"
                              "Mã ngành / Major code: 7340301\nKhóa / Cohort: K31")

    def test_reversed_columns(self):
        self.check_accounting("Chương trình đào tạo\nKhóa | Mã ngành | Tên ngành\nK31 | 7340301 | Kế toán")

    def test_example_only(self):
        record = record_for("HƯỚNG DẪN ĐIỀN PHIẾU\nVí dụ minh họa\nHọ tên: Nguyễn Văn A\n"
                            "Tên ngành: Kế toán\nMã ngành: 7340301\nKhóa: K31",
                            "Ví dụ trên chỉ để minh họa, không dùng để tra cứu.")
        self.assertIsNone(record.name)
        self.assertFalse(record.evidence("k31"))

    def test_code_belongs_to_example(self):
        record = record_for("CHƯƠNG TRÌNH ĐÀO TẠO\nNgành: Kế toán\nKhóa: K31",
                            "Phụ lục. Ví dụ minh họa cách điền phiếu ngành khác\n"
                            "Họ tên: Sinh viên A\nMã ngành: 7340101")
        self.assertEqual(record.name, "Kế toán")
        self.assertFalse(record.evidence("k31"))

    def test_conflicting(self):
        record = record_for("Ngành: Kế toán\nKhóa: K31\nMã ngành: 7340301", "Tên ngành: Luật\nMã ngành: 7380101")
        self.assertFalse(record.evidence("k31"))

    def test_missing_cohort(self):
        record = record_for("Ngành: Kế toán\nMã ngành: 7340301", "Năm tuyển sinh: 2025")
        self.assertFalse(record.evidence("k31"))
        self.assertTrue(record.evidence("2025"))

    def test_unseen_programs_all_field_orders_and_three_layouts(self):
        from itertools import permutations
        from unicodedata import normalize

        programs = (
            ("Khoa học môi trường", (("Mã ngành đào tạo", "7440301"), ("Tên ngành", "Khoa học môi trường"),
                                    ("Khoá học", "K41"), ("Năm tuyển sinh", "2035"))),
            ("Data Science", (("Programme code", "7460108"), ("Programme name", "Data Science"),
                              ("Cohort", "K41"), ("Intake year", "2035"))),
        )
        for name, fields in programs:
            for order in permutations(fields):
                labels, values = zip(*order)
                for text in (
                    "\n".join((*labels, *values)),
                    " | ".join(labels) + "\n" + " | ".join(values),
                    "\n".join(f"{k}： {v}" for k, v in order),
                ):
                    with self.subTest(text=text):
                        record = record_for("Mục lục", normalize("NFD", text.replace(" ", "\u00a0")))
                        self.assertEqual(record.name, name)
                        self.assertEqual(set(record.codes), {fields[0][1]})
                        self.assertTrue(record.evidence("k41"))
                        self.assertTrue(record.evidence("2035"))
                        self.assertFalse(record.evidence("k40"))

    def test_non_authoritative_sections_carry_over_until_a_real_program_heading(self):
        for heading in ("Tài liệu tham khảo", "Phụ lục A. Ví dụ minh họa", "Phụ lục B", "SAMPLE FORM",
                        "References", "II. Ví dụ minh họa", "Mục 3.2 – Mẫu phiếu", "Section IV: References"):
            with self.subTest(heading=heading):
                record = record_for("Tên ngành: Luật\nKhóa: K42\n" + heading,
                                    "Mã ngành: 7340101\nKhóa: K22",
                                    "CHƯƠNG TRÌNH ĐÀO TẠO\nMã ngành: 7380101")
                self.assertEqual(set(record.codes), {"7380101"})
                self.assertEqual([s.page_start for s in record.evidence("k42")], [1, 3])

    def test_multiple_flat_rows_and_non_identifying_numbers_are_not_evidence(self):
        rows = "Tên ngành\nMã ngành\nKhóa\nKinh tế\n7310101\nK42\nLuật\n7380101\nK42"
        self.assertFalse(record_for(rows).evidence("k42"))
        self.assertFalse(record_for("Tên ngành\nMã ngành\nKhóa\nLuật\nK42\n7380101").evidence("k42"))

    def test_distinct_labels_and_lowercase_continuations_do_not_swallow_next_field(self):
        record = record_for("Tên ngành đào tạo:\nCông nghệ\nkỹ thuật\nhóa học\nMã số\nngành: 7510401\nKhóa học: 44")
        self.assertEqual(record.name, "Công nghệ kỹ thuật hóa học")
        self.assertTrue(record.evidence("k44"))


class PositionedFieldTests(unittest.TestCase):
    @staticmethod
    def make_table(cells):
        # A real PDF with separately drawn cells in non-reading order.
        from io import BytesIO
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import DecodedStreamObject, NameObject
        from test_extraction import create_two_page_pdf

        pdf = PdfReader(BytesIO(create_two_page_pdf("Contents", "placeholder")))
        writer = PdfWriter()
        writer.append(pdf)
        content = DecodedStreamObject()
        stream = "\n".join(f"BT /F1 11 Tf 1 0 0 1 {x} {y} Tm ({text}) Tj ET" for x, y, text in cells)
        content.set_data(stream.encode("ascii"))
        writer.pages[1][NameObject("/Contents")] = content
        output = BytesIO()
        writer.write(output)
        return output.getvalue()

    def test_positioned_table_keeps_page_and_source_words(self):
        from rag.extraction import extract_content

        for rows in (
            [[(60, 710, "Major"), (250, 710, "Major code"), (410, 710, "Cohort")],
             [(60, 690, "Civil Engineering"), (250, 690, "7580201"), (410, 690, "K39")]],
            [[(60, 710, "Major"), (250, 710, "Civil Engineering")],
             [(60, 690, "Major code"), (250, 690, "7580201")],
             [(60, 670, "Cohort"), (250, 670, "K39")]],
        ):
            with self.subTest(rows=rows):
                cells = [c for row in rows for c in row]
                pdf = self.make_table([cells[i] for i in (3, 2, 5, 1, 4, 0)])
                result = extract_content(pdf, "application/pdf")
                first, second = result.page_spans
                self.assertEqual(second.page_number, 2)
                text = result.text[second.start_offset:second.end_offset]
                self.assertEqual(text, "\n".join("\t".join(c[2] for c in row) for row in rows))
                record = record_for(result.text[first.start_offset:first.end_offset], text)
                self.assertEqual(record.name, "Civil Engineering")
                self.assertEqual(set(record.codes), {"7580201"})
                self.assertEqual([s.page_start for s in record.evidence("k39")], [2])

    def test_limits_rotation_and_intervening_content_preserve_native_text(self):
        from rag.pdf_layout import MAX_CHARACTERS, MAX_FRAGMENTS, PageLayout

        matrix = (1, 0, 0, 1, 0, 0)
        for kind in ("fragments", "text", "rotation", "intervening"):
            layout = PageLayout()
            with self.subTest(kind=kind):
                if kind == "fragments":
                    for i in range(MAX_FRAGMENTS + 1):
                        layout.visit("A", matrix, matrix, None, 11)
                elif kind == "text":
                    layout.visit("a" * (MAX_CHARACTERS + 1), matrix, matrix, None, 11)
                elif kind == "rotation":
                    layout.visit("B", matrix, (0, 1, -1, 0, 0, 0), None, 12)
                else:
                    for x, y, s in [(12, 80, "Major"), (12, 60, "Law"), (50, 200, "Example"),
                                    (180, 80, "Major code"), (180, 60, "7380101")]:
                        layout.visit(s, matrix, (1, 0, 0, 1, x, y), None, 11)
                native = "Major\nLaw\nExample\nMajor code\n7380101"
                self.assertEqual(layout.restore(native), native)
                if kind != "intervening":
                    self.assertTrue(layout.disabled)
                    self.assertEqual(layout.cells, [])
