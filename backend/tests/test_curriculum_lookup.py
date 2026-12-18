"""Document-only curriculum lookups, using real routing, storage, citations and SSE."""
import json
import re
import unittest
from unittest.mock import patch
from uuid import uuid4

import test_source_activation as fixture
from answer_fixture import GroundedModelStub, render_fields
from rag.curriculum_sections import outcome_definition_patterns
from rag.langchain_pipeline import NO_CONTEXT_MESSAGE
from rag.query_contract import MajorQuery, QueryProcessingResult


QUESTION = "CÁC MÔN CƠ SỞ THUỘC KHỐI NGÀNH thiết kế phần mềm k27 là những môn gì ?"
EXTRAS = "CHƯƠNG TRÌNH KHÁC TRONG KHÓA HỌC của ngành thiết kế công nghiệp k28 là gì?"
JOBS = "Vị trí việc làm sau tốt nghiệp của ngành thiết kế công nghiệp k28 là gì?"
HOURS = "tổng số tiết lên lớp của khối Kiến thức giáo dục chuyên nghiệp ngành thiết kế công nghiệp k27 là bao nhiêu?"
GENERAL = "tổng số tiết lên lớp của Kiến thức giáo dục đại cương ngành thiết kế công nghiệp k27 là bao nhiêu?"
ART = "Ngành: Thiết kế công nghiệp\nKhóa: K27\n"
SECTIONS = """3. Vị trí việc làm sau tốt nghiệp
- Chuyên viên thiết kế sản phẩm
- Chuyên viên tư vấn sáng tạo
4. Phương thức tuyển sinh
- Kết quả thi
PHẦN C: CHƯƠNG TRÌNH KHÁC TRONG KHÓA HỌC
1. Chương trình trải nghiệm
Một đoạn mô tả dài.
2. Chương trình phục vụ cộng đồng
PHẦN D: HƯỚNG DẪN
"""


class CurriculumLookupTests(unittest.TestCase):
    def setUp(self):
        self.db = fixture.SourceActivationTests()
        self.db.setUp()
        self.addCleanup(self.db.doCleanups)
        self.db.as_user(uuid4())
        self.plan = patch("rag.qa.process_query", side_effect=lambda q, *_: QueryProcessingResult(
            "search", q, None, False, 1, answer_language="vi",
        ))
        self.query = self.plan.start()
        self.addCleanup(self.plan.stop)
        self.db.model.return_value = GroundedModelStub(render_fields)

    def ask(self, question, conversation=None, **kwargs):
        payload = dict(question=question, conversation_id=conversation, request_id=str(uuid4()), **kwargs)
        response = self.db.client.post("/questions/stream", json=payload)
        self.assertEqual(response.status_code, 200)
        frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        self.assertIn("response", frames[-1], frames[-1])
        return frames[-1]["response"]

    def missing(self, response):
        self.assertEqual(response["answer"], NO_CONTEXT_MESSAGE)
        self.assertEqual(response["sources"], [])

    def test_numbered_outcomes_prefer_definitions_over_matrices_and_other_codes(self):
        from rag.claim_checks import claims_supported

        first, second = outcome_definition_patterns("So sánh ELO2 và PLO 013 với ELO02")
        self.assertRegex("nội dung\nelo 02: Xây dựng giải pháp".lower(), first)
        self.assertRegex("plo13\nĐánh giá năng lực".lower(), second)
        for other in ("elo20: học", "elo 2.1: học", "plo 2: học", "elo 2 elo 3", "ví dụ elo2: học"):
            self.assertIsNone(re.search(first, other))
        self.assertFalse(outcome_definition_patterns("PLO 2.1"))
        claim = "PLO 3 đề cập đến tự học [1]."
        self.assertTrue(claims_supported(claim, {1: "PLO03\nTự học"}))
        for wrong in ("PLO 30: Tự học", "ELO3: Tự học", "PLO3 PLO4 PLO5", "PLO2: Tự học"):
            self.assertFalse(claims_supported(claim, {1: wrong}))

    def test_cross_cohort_totals_rebind_in_user_order_and_reject_wrong_derived_amount(self):
        for key, value in (("K33", 121), ("K34", 129)):
            self.db.seed(filename=f"{key}.txt", content=(
                f"Ngành: Tài chính\nKhóa: {key}\nKhối lượng: {value} tín chỉ tích lũy "
                "và 9 tín chỉ thể chất không tích lũy.").encode())
        question = "Tổng tín chỉ tích lũy của ngành Tài chính K34 và K33 chênh lệch bao nhiêu?"
        self.query.side_effect = None
        self.query.return_value = QueryProcessingResult(
            "search", question, None, False, 1, scope="compare", answer_language="vi",
            major_queries=tuple(MajorQuery(major="Tài chính", question=f"Tổng tín chỉ {key}?")
                                for key in ("K33", "K34")),
            comparison_criteria=("Tổng tín chỉ",),
        )
        result = self.ask(question)
        self.assertIn("Tài chính K34 có 129 tín chỉ [1]", result["answer"])
        self.assertIn("Tài chính K33 có 121 tín chỉ [2]", result["answer"])
        self.assertIn("Tài chính K34 nhiều hơn 8 tín chỉ [1][2]", result["answer"])
        self.assertEqual([s["filename"] for s in result["sources"]], ["K34.txt", "K33.txt"])
        self.db.model.return_value = GroundedModelStub(lambda p: render_fields(p).replace("hơn 8", "hơn 9"))
        self.missing(self.ask(question))

    def test_program_totals_require_two_verified_declarations_and_vector_results(self):
        self.db.seed(content="Ngành: Mỹ thuật\nKhóa: K31\nTổng khối lượng: 120 tín chỉ".encode())
        self.db.seed(filename="b.txt", content=(
            "Ngành: Kinh tế\nKhóa: K31\n1. Khối lượng kiến thức toàn khóa:\n120 tín chỉ").encode())
        q = "So sánh tổng số tín chỉ toàn khóa của Mỹ thuật K31 và Kinh tế K31."
        result = self.ask(q)
        self.assertIn("bằng nhau", result["answer"])
        self.assertEqual(len(result["sources"]), 2)
        limited = self.ask(q, top_k=1)
        self.assertIn("tối đa 1", limited["answer"])
        self.assertFalse(limited["sources"])
        self.missing(self.ask(q.replace("Kinh tế K31", "Kinh tế K32")))
        with patch("rag.verified_generation.retrieve_chunks", return_value=[]):
            self.missing(self.ask(q))
        self.db.seed(filename="conflict.txt", content=(
            "Ngành: Kinh tế\nKhóa: K31\nTổng số tín chỉ: 150 tín chỉ").encode())
        self.missing(self.ask(q))

    def test_no_totals_from_examples_subtotals_or_contradictory_sources(self):
        self.db.seed(content="Ngành: Mỹ thuật\nKhóa: K31\nTổng khối lượng: 120 tín chỉ".encode())
        for idx, text in enumerate((
                "Ví dụ\nTổng số tín chỉ: 110 tín chỉ",
                "Học kỳ 1\nTổng số tín chỉ: 12 tín chỉ",
                "Tổng tích lũy: 122 tín chỉ\nTổng khối lượng: 140 tín chỉ",
                "Khối lượng: 35 tín chỉ", "Không có tổng số tín chỉ: 120 tín chỉ"), 32):
            with self.subTest(text=text):
                self.db.seed(filename=f"{idx}.txt", content=f"Ngành: Mỹ thuật\nKhóa: K{idx}\n{text}".encode())
                self.missing(self.ask(f"So sánh tổng số tín chỉ ngành Mỹ thuật K31 và K{idx}."))

    def test_ambiguous_major_needs_choice_before_listing(self):
        self.db.seed(content=(ART + "CÁC MÔN CƠ SỞ THUỘC KHỐI NGÀNH\n71MATH20012: Toán, 2TC\n"
                              "CÁC MÔN THUỘC NGÀNH\n").encode())
        self.db.seed(filename="b.txt", content=(
            "Ngành: Kỹ thuật phần mềm\nKhóa: K27\nCÁC MÔN CƠ SỞ THUỘC KHỐI NGÀNH\n"
            "71TEST10013: Lập trình, 3TC\nCÁC MÔN THUỘC NGÀNH\n"
        ).encode())
        first = self.ask(QUESTION)
        self.assertIn("Thiết kế công nghiệp", first["answer"])
        self.assertIn("Kỹ thuật phần mềm", first["answer"])
        self.assertEqual(first["sources"], [])
        self.assertTrue(first["answer"].endswith("?"))
        result = self.ask("Kỹ thuật phần mềm K27", first["conversation_id"])
        self.assertIn("Lập trình", result["answer"])
        self.assertNotIn("Toán", result["answer"])
        self.assertEqual(result["sources"][0]["filename"], "b.txt")

    def test_section_answers_are_bounded_cited_and_rechecked(self):
        self.db.seed(content=(ART + SECTIONS.replace("Chuyên viên", "Vị trí khác")).encode())
        current = self.db.seed(filename="k28.txt", content=(ART.replace("27", "28") + SECTIONS).encode())
        first = self.ask(EXTRAS)
        self.assertIn("Chương trình trải nghiệm", first["answer"])
        self.assertIn("Chương trình phục vụ cộng đồng", first["answer"])
        self.assertNotIn("HƯỚNG DẪN", first["answer"])
        self.assertNotIn("đoạn mô tả", first["answer"])
        second = self.ask(JOBS, first["conversation_id"])
        self.assertIn("Chuyên viên thiết kế sản phẩm", second["answer"])
        self.assertIn("Chuyên viên tư vấn sáng tạo", second["answer"])
        self.assertNotIn("Kết quả thi", second["answer"])
        for r in (first, second):
            self.assertIn("[1]", r["answer"])
            self.assertEqual([s["document_id"] for s in r["sources"]], [str(current)])
        self.missing(self.ask(JOBS.replace("k28", "k99")))
        self.db.as_user(self.db.admin)
        self.assertEqual(self.db.status(current, False).status_code, 200)
        self.db.as_user(uuid4())
        self.missing(self.ask(JOBS))

    def test_no_truncated_section_or_phantom_citation(self):
        self.db.seed(content=(ART.replace("27", "28") + SECTIONS.split("4. Phương")[0]).encode())
        self.missing(self.ask(JOBS))
        self.db.seed(filename="fake.txt", content=(ART.replace("27", "29") +
            SECTIONS.replace("sản phẩm", "sản phẩm [99]")).encode())
        self.missing(self.ask(JOBS.replace("k28", "k29")))

    def test_sibling_credit_sum_is_scoped_and_bound_to_the_verified_operands(self):
        self.db.seed(content=("Ngành: Tài chính\nKhóa: K31\nCấu trúc chương trình\n"
                              "Khối chuyên nghiệp gồm cơ sở ngành (18 tín chỉ), kiến thức ngành (21 tín chỉ) "
                              "và chuyên sâu (6 tín chỉ).").encode())
        self.db.seed(filename="other.txt", content=("Ngành: Tài chính\nKhóa: K30\n"
                     "Cơ sở ngành: 25 tín chỉ\nKiến thức ngành: 20 tín chỉ").encode())
        q = ("Ngành Tài chính K31, nếu chỉ cộng số tín chỉ của khối cơ sở ngành và "
             "khối kiến thức ngành thì được tổng cộng bao nhiêu tín chỉ? Ghi rõ phép cộng.")
        result = self.ask(q)
        self.assertIn("18 + 21 = 39 tín chỉ", result["answer"])
        self.assertEqual(len(result["sources"]), 1)
        for wrong in ("39 tín chỉ", "18 + 21", "Cơ sở ngành 18", "[1]"):
            with self.subTest(wrong=wrong):
                self.db.model.return_value = GroundedModelStub(lambda p: render_fields(p).replace(wrong, "40"))
                self.missing(self.ask(q))

    def test_paired_fields_keep_the_column_order_and_require_one_version(self):
        self.db.seed(content=("Ngành: Kế toán\nKhóa: K32\nCấu trúc chương trình\n"
                              "Cơ sở ngành lựa chọn / bắt buộc: 6 / 23 tín chỉ\n"
                              "Chuyên ngành bắt buộc / lựa chọn: 17 / 9 tín chỉ").encode())
        q = ("Ngành Kế toán K32, nếu cộng cả phần bắt buộc và phần lựa chọn của riêng "
             "khối cơ sở ngành thì được tổng cộng bao nhiêu tín chỉ? Ghi rõ phép cộng.")
        result = self.ask(q)
        self.assertIn("Cơ sở ngành bắt buộc 23 tín chỉ", result["answer"])
        self.assertIn("23 + 6 = 29 tín chỉ", result["answer"])
        self.db.seed(filename="other.txt", content=("Ngành: Kế toán\nKhóa: K32\n"
                     "Cơ sở ngành bắt buộc / lựa chọn: 21 / 8 tín chỉ").encode())
        self.missing(self.ask(q))

    def test_split_legend_with_complete_hour_columns_and_exact_units(self):
        from rag.ingestion import ingest_document
        from rag.curriculum_hours import _expanded_table
        pages = [
            "Ngành: Toán học\nKhóa: K30\nKhối lượng kiến thức toàn khóa: 15 tín chỉ\n"
            "Cấu trúc theo khối kiến thức\n" + EXPANDED + "\nLT: lý thuyết",
            "TH: thực hành\nTT: thực tế",
        ]
        with patch("rag.extraction._read_pdf_pages", return_value=pages), self.db.sessions() as session:
            ingest_document(session, "hours.pdf", "application/pdf", b"original")
        q = "Tổng số giờ lên lớp của kiến thức giáo dục đại cương ngành Toán học K30 là bao nhiêu?"
        with patch("rag.curriculum_hours._read_table", return_value=_expanded_table([(1, pages[0])])) as parse:
            result = self.ask(q)
            parse.assert_called_once_with(b"original", 1, 1)
            self.assertIn("75 giờ lên lớp", result["answer"])
            self.assertIn("15 giờ lý thuyết", result["answer"])
            self.assertEqual([s["page_start"] for s in result["sources"]], [1])
            self.missing(self.ask(q.replace("giờ", "tiết")))

    def test_credits_are_not_class_hours(self):
        self.db.seed(content=(ART + "1. Kiến thức giáo dục đại cương 41\n"
                              "2. Kiến thức giáo dục chuyên nghiệp 27").encode())
        for q in (GENERAL, HOURS):
            with self.subTest(q=q):
                self.missing(self.ask(q))

    def test_table_totals_need_every_citation_and_intact_original_bytes(self):
        from rag.curriculum_hours import _Row
        from rag.ingestion import ingest_document
        pages = [ART + "Khối lượng kiến thức toàn khóa: 12 tín chỉ\nCấu trúc theo khối kiến thức\n"
                 "1. Kiến thức giáo dục đại cương 3\n2. Kiến thức giáo dục chuyên nghiệp 2",
                 "2.1. Kiến thức ngành 3\n2.2. Kiến thức tốt nghiệp 4\nLT: lý thuyết\nTT: thực tế"]
        with patch("rag.extraction._read_pdf_pages", return_value=pages), self.db.sessions() as session:
            doc = ingest_document(session, "test.pdf", "application/pdf", b"original")
            path = self.db.storage / f"{doc.file_versions[0].id.hex}.pdf"
        events = [
            ("đại cương", 3), (1, _Row(1, 3, 45, 0, 0)),
            ("chuyên nghiệp", 2), (1, _Row(1, 2, 30, 0, 0)),
            ("ngành", 3), (1, _Row(2, 3, 15, 60, 0)),
            ("tốt nghiệp", 4), (1, _Row(2, 4, 0, 0, 180)),
        ]
        with patch("rag.curriculum_hours._read_table", return_value=events) as parse:
            result = self.ask(HOURS)
            parse.assert_called_once_with(b"original", 1, 2)
            self.assertIn("105 tiết lên lớp", result["answer"])
            self.assertEqual([s["page_start"] for s in result["sources"]], [1, 2])
            self.missing(self.ask(HOURS, top_k=1))
            parse.reset_mock()
            path.write_bytes(b"tampered")
            self.missing(self.ask(HOURS))
            parse.assert_not_called()

    def test_count_requires_both_excerpts_even_on_the_same_page(self):
        from rag.ingestion import ingest_document
        from rag.chunking import TextChunk
        head = ART + "2. Chuẩn đầu ra chương trình đào tạo (ELO)\nKiến thức\n"
        rows = [f"ELO {i}: Kết quả số {i}" for i in range(1, 11)]
        page = head + "\n".join(rows) + "\n3. Vị trí làm việc sau tốt nghiệp"
        split = page.index("ELO 10")
        overlap = page.index("ELO 9")
        chunks = [TextChunk(page[:split].strip(), 0, split - 1), TextChunk(page[overlap:], overlap, len(page))]
        with patch("rag.extraction._read_pdf_pages", return_value=[page]), \
                patch("rag.ingestion.chunk_pdf_page", return_value=chunks), self.db.sessions() as session:
            ingest_document(session, "test.pdf", "application/pdf", b"original")
        q = "có mấy chuẩn đầu ra của ngành thiết kế công nghiệp K27 vậy?"
        result = self.ask(q)
        self.assertIn("10 chuẩn đầu ra", result["answer"])
        self.assertIn("ELO 10", result["answer"])
        self.assertNotIn("Vị trí", result["answer"])
        self.assertEqual(len(result["sources"]), 2)
        self.missing(self.ask(q, top_k=1))

    def test_another_major_plo_spans_pages_without_counting_pi_or_matrices(self):
        from rag.ingestion import ingest_document
        pages = ["Ngành: Kiến trúc\nKhóa: K31\n2. Chuẩn đầu ra (PLO)\nPLO01\nMô tả\nPI 1.1 Học",
                 "PLO2: Sáng tạo\nPI 2.1 Thiết kế\n3. Vị trí việc làm\nPLO3: Ví dụ ngoài mục"]
        with patch("rag.extraction._read_pdf_pages", return_value=pages), self.db.sessions() as session:
            ingest_document(session, "art.pdf", "application/pdf", b"other")
        self.db.seed(content=(ART + "2. Chuẩn đầu ra\nELO1: Nghiên cứu\n3. Nghề nghiệp").encode())
        for q in ("Ngành Kiến trúc K31 có bao nhiêu PLO?", "Số chuẩn đầu ra của Kiến trúc K31 là bao nhiêu?",
                  "Có mấy chuẩn đầu ra ngành Kiến trúc khóa K31 ạ?"):
            result = self.ask(q)
            self.assertIn("2 chuẩn đầu ra", result["answer"])
            self.assertIn("PLO 2", result["answer"])
            self.assertEqual([s["page_start"] for s in result["sources"]], [1, 2])
        self.missing(self.ask("Kiến trúc K32 có bao nhiêu chuẩn đầu ra?"))

    def test_partial_mixed_or_conflicting_lists_are_not_counts(self):
        cases = ["ELO 1: A\nELO 2: B", "ELO 1: A\nELO 3: B\n3. Việc làm",
                 "ELO 1: A\nELO 1: B\n3. Việc làm", "ELO1: A\nPLO2: B\n3. Việc làm",
                 "ELO 1: A\nELO 2:\n3. Việc làm", "ELO 1: A\nELO 2.1: B\n3. Việc làm"]
        for i, body in enumerate(cases, 40):
            self.db.seed(filename=f"test{i}.txt", content=(
                ART.replace("27", str(i)) + "2. Chuẩn đầu ra\n" + body).encode())
            with self.subTest(body=body):
                self.missing(self.ask(f"Thiết kế công nghiệp K{i} có mấy chuẩn đầu ra?"))

    def test_generation_cannot_use_the_last_visible_identifier_as_a_total(self):
        from rag.claim_checks import claims_supported
        partial = "2. Chuẩn đầu ra\nELO1: Làm việc\nELO2: Giao tiếp"
        complete = partial + "\nELO3: Tự chủ\n3. Nghề nghiệp"
        self.assertFalse(claims_supported("Ngành này có 2 chuẩn đầu ra (ELO) [1].", {1: partial}))
        self.assertFalse(claims_supported("Có 2 chuẩn đầu ra [1].", {1: complete}))
        self.assertFalse(claims_supported("Có 19 ELO [1].", {1: complete}))
        self.assertFalse(claims_supported("Có 3 PLO [1].", {1: complete}))
        self.assertTrue(claims_supported("Có 3 chuẩn đầu ra [1].", {1: complete}))
        self.assertTrue(claims_supported("ELO 2 đề cập đến giao tiếp [1].", {1: partial}))

    def test_rag_counts_past_numbered_subsections_and_checks_kind(self):
        self.db.seed(content=(
            "Ngành: Ngôn ngữ học\nKhóa: K35\n2. Chuẩn đầu ra (ELO)\n"
            "1. Kiến thức\nELO 1: A\nELO 2: B\n2. Kỹ năng\nELO 3: C\n"
            "3. Tự chủ và trách nhiệm\nELO 4: D\n3. Vị trí làm việc"
        ).encode())
        q = "Nhờ bạn cho biết, khóa 35 của Ngôn ngữ học có tổng cộng bao nhiêu ELO?"
        with patch("rag.retrieval.embed_query", return_value=[1.] + [0.] * 767) as embed:
            result = self.ask(q)
            self.query.assert_called_once()
            embed.assert_called_once()
            self.db.model.assert_called()
        self.assertIn("4 chuẩn đầu ra", result["answer"])
        self.missing(self.ask(q.replace("ELO", "PLO")))
        for wrong in ("Có **2 chuẩn đầu ra**, từ ELO 1 đến ELO 2 [1].",
                      "Có **4 chuẩn đầu ra**, từ ELO 1 đến ELO 4 [2].",
                      "Có **4 chuẩn đầu ra**, từ ELO 1 đến ELO 4 [1]. Học phí là 0 đồng."):
            with self.subTest(wrong=wrong):
                self.db.model.return_value = GroundedModelStub(lambda _: wrong)
                self.missing(self.ask(q))

    def test_count_validation_uses_only_consecutive_current_cited_passages(self):
        from dataclasses import replace
        from rag.claim_checks import claims_supported
        from rag.retrieval import RetrievedChunk
        first = RetrievedChunk(uuid4(), uuid4(), "a.pdf", 2, "2. Chuẩn đầu ra\nELO 1: A",
                               0.2, 1, 1, source_file_version_id=uuid4())
        last = replace(first, chunk_id=uuid4(), chunk_index=3, page_start=2, page_end=2,
                       content="ELO 2: B\n3. Vị trí việc làm")
        texts = {1: first.content, 2: last.content}
        answer = "Số ELO là 2 [1][2]."
        self.assertTrue(claims_supported(answer, texts, chunks={1: first, 2: last}))
        self.assertFalse(claims_supported(answer, texts))
        for wrong in ("Số ELO là 9", "Tổng số chuẩn đầu ra: 9", "Có 2 PLO", "Có 1 chuẩn đầu ra",
                      "Có 2 ELO, từ ELO1 đến ELO9"):
            self.assertFalse(claims_supported(wrong + " [1][2].", texts, chunks={1: first, 2: last}))
        for changed in (replace(last, document_id=uuid4()), replace(last, source_file_version_id=uuid4()),
                        replace(last, chunk_index=4), replace(last, page_start=3, page_end=3),
                        replace(last, content=last.content + "\nELO3: C")):
            self.assertFalse(claims_supported(answer, texts, chunks={1: first, 2: changed}))

    def test_no_evidence_for_missing_hits_or_incompatible_embedding(self):
        from rag.models import Document
        key = self.db.seed(content=(ART + "2. Chuẩn đầu ra\nELO1: A\n3. Nghề nghiệp").encode())
        question = "Theo tài liệu, K27 ngành Thiết kế công nghiệp có bao nhiêu ELO?"
        with patch("rag.curriculum_lookup.retrieve_chunks", return_value=[]) as retrieve:
            self.missing(self.ask(question))
            retrieve.assert_called_once()
        with self.db.sessions.begin() as session:
            session.get(Document, key).embedding_profile = "incompatible-profile"
        self.missing(self.ask(question))
        self.db.model.assert_not_called()

    def test_major_foundation_table_is_never_a_block_foundation_list(self):
        self.db.seed(content=(
            "Ngành: Ngôn ngữ học\nKhóa: K35\nCơ sở ngành / 2 tín chỉ\n"
            "Mã học phần | Tên học phần | Tín chỉ\n71ABC10011 | Ngữ âm | 2\nKiến thức ngành / 3 tín chỉ"
        ).encode())
        question = "Ngôn ngữ học K35 có những môn cơ sở ngành nào?"
        self.assertIn("Ngữ âm", self.ask(question)["answer"])
        self.missing(self.ask(question.replace("cơ sở ngành", "cơ sở khối ngành")))

    def test_vertical_course_lists_and_wrapped_jobs_in_another_program(self):
        self.db.seed(content=(
            "Ngành: Khoa học và Kỹ thuật\nKhóa: K32\n"
            "2. Chuẩn đầu ra\nELO 1: Phân tích\nELO 2: Tổng hợp\n"
            "3. Vị trí việc làm\nChuyên viên nghiên cứu và\nphát triển, kỹ sư.\n"
            "4. Điều kiện tốt nghiệp\n6.2. Cơ sở khối ngành (3 tín chỉ)\nHọc phần\nTín chỉ\nToán\n3\n"
            "6.3. Cơ sở ngành (2 tín chỉ)\nHọc phần\nTín chỉ\nCơ học\n2\n6.4. Chuyên sâu\n"
        ).encode())
        subject = "ngành Khoa học và Kỹ thuật khóa 32"
        self.assertIn("2 chuẩn đầu ra", self.ask(f"{subject} có bao nhiêu chuẩn đầu ra?")["answer"])
        jobs = self.ask(f"Vị trí việc làm sau tốt nghiệp của {subject} là gì?")["answer"]
        self.assertIn("Chuyên viên nghiên cứu và phát triển, kỹ sư.", jobs)
        self.assertNotIn("tốt nghiệp", jobs)
        group = self.ask(f"Các môn cơ sở thuộc khối {subject} là gì?")["answer"]
        major = self.ask(f"Các môn cơ sở {subject} là gì?")["answer"]
        self.assertIn("Toán", group)
        self.assertNotIn("Cơ học", group)
        self.assertIn("Cơ học", major)
        self.assertNotIn("Toán", major)

    def test_split_lists_are_cited_without_mixing_cohorts_or_next_section(self):
        from rag.ingestion import ingest_document
        pages = ["Ngành: Kiến trúc\nKhóa: K31\nII.1 Kiến thức cơ sở khối ngành 5 tín chỉ\n"
                 "71ABC20012 | Cơ học | 2 | 1 | BB",
                 "71DEF20013 | Mỹ học | 3 | 1 | BB\nII.2 Kiến thức cơ sở ngành 4 tín chỉ\n"
                 "PHẦN C: CHƯƠNG TRÌNH KHÁC TRONG KHÓA HỌC\n1. Chương trình tham quan",
                 "2. Chương trình cộng đồng\nPHẦN D: HƯỚNG DẪN"]
        with patch("rag.extraction._read_pdf_pages", return_value=pages), self.db.sessions() as session:
            ingest_document(session, "art.pdf", "application/pdf", b"program")
        q = "Các môn cơ sở thuộc khối ngành Kiến trúc K31 là những môn gì?"
        self.assertEqual(self.ask(q)["answer"], "- “Cơ học” [1]\n- “Mỹ học” [2]")
        self.missing(self.ask(q, top_k=1))
        result = self.ask("Chương trình khác trong khóa học của ngành Kiến trúc K31 là gì?")
        self.assertEqual(result["answer"], "- “Chương trình tham quan” [1]\n- “Chương trình cộng đồng” [2]")
        self.assertEqual([s["page_start"] for s in result["sources"]], [2, 3])

    def test_mixed_question_does_not_drop_the_second_part(self):
        from rag.curriculum_lookup import curriculum_request
        for q in (JOBS + " Thời tiết hôm nay thế nào?",
                  JOBS.replace("thiết kế công nghiệp", "A và ngành B"),
                  GENERAL + " Trả lời bằng tiếng Anh.",
                  "Ngành A K27 có mấy chuẩn đầu ra và gồm những gì?",
                  "So sánh số chuẩn đầu ra của ngành A K27 và ngành B K28",
                  "Chuẩn đầu ra số 3 ngành Kiến trúc K31 là gì?",
                  "ELO 10 của ngành Kiến trúc K31 là gì?"):
            self.assertIsNone(curriculum_request(q, ()))
        for q in (QUESTION, "Ngành Thiết kế công nghiệp K27 có những môn kiến thức cơ sở khối ngành nào?"):
            self.assertEqual(curriculum_request(q, ()).topic, "foundation")

    def test_duplicate_programs_cannot_supply_an_arbitrary_list(self):
        body = ART.replace("27", "28") + SECTIONS
        self.db.seed(content=body.encode())
        self.db.seed(filename="second.txt", content=body.replace("sản phẩm", "nội thất").encode())
        self.missing(self.ask(JOBS))

    def test_unknown_program_and_closed_list_are_not_guessed(self):
        self.db.seed(content=(ART.replace("27", "28") + SECTIONS.replace("2. Chương", "3. Chương")).encode())
        self.missing(self.ask(EXTRAS))
        self.missing(self.ask(QUESTION))



EXPANDED = """Thứ tự số giờ: tổng / lý thuyết / thực hành / đồ án / thực tập.
Mã học phần | Tên học phần | Tín chỉ | Học kỳ | BB/TC | Số giờ
I. Kiến thức giáo dục đại cương 3 tín chỉ
I.1 Nền tảng 3 tín chỉ
71TEST10013 | Môn A | 3 | 1 | BB | 75 / 15 / 30 / 30 / –
II. Kiến thức giáo dục chuyên nghiệp 12 tín chỉ
71DEMO10012 | Môn B | 12 | 3 | BB | 180 / 180 / – / – / –"""


class DerivedEvidenceTests(unittest.TestCase):
    def test_explicit_columns_can_move_but_totals_and_subtotals_must_reconcile(self):
        from rag.curriculum_hours import _expanded_table, _validated_groups
        def parse(text):
            return _validated_groups(_expanded_table([(1, text)]), 15)
        moved = EXPANDED.replace("tổng / lý thuyết", "LT / tổng").replace("75 / 15", "15 / 75")
        row = parse(moved)["đại cương"][0]
        self.assertEqual((row.unit, row.lecture, row.practice, row.outside), ("giờ", 15, 60, 0))
        for original, bad in (
            ("75 / 15", "90 / 15"), ("75 / 15 / 30 / 30", "75 / – / – / –"),
            ("Nền tảng 3", "Nền tảng 2"), ("71DEMO10012", "71TEST10013"),
            ("thực tập.", "đồ án."), ("Số giờ", "Số tiết"), ("BB | 75", "TC | 75"),
            ("180 / 180 / – / – / –", "180 / 180 / – / –"),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse(EXPANDED.replace(original, bad))

    def test_counts_require_the_complete_section_and_distinct_rows(self):
        from rag.curriculum_credits import credit_request, answer_credits
        from rag.program_evidence import ProgramRecord
        from rag.retrieval import RetrievedChunk
        from dataclasses import replace
        doc, version = uuid4(), uuid4()
        content = ("Cơ sở ngành / 8 tín chỉ\nMã học phần | Tên học phần | Tín chỉ | Học kỳ\n"
                   "BIO101 | Sinh học | 3 | 1\nBIO102 | Di truyền | 3 | 1\nBIO103 | Sinh thái | 2 | 2\n"
                   "Kiến thức ngành / 9 tín chỉ\n")
        chunk = RetrievedChunk(uuid4(), doc, "program.pdf", 0, content, .1, 1, 1, source_file_version_id=version)
        record = ProgramRecord(doc, "program.pdf", None, "digest", cover=chunk, passages=[chunk])
        plan = credit_request("Trong khối cơ sở ngành có bao nhiêu học phần 3 tín chỉ?")
        self.assertIn("2 học phần 3 tín chỉ", answer_credits(record, plan, 1)[0])
        for broken in (content.replace("BIO102", "BIO101"), content.split("Kiến thức ngành")[0],
                       content.replace("8 tín chỉ", "9 tín chỉ"), content.replace(" | 2 | 2", " | — | 2")):
            record.passages = [replace(chunk, content=broken)]
            self.assertIsNone(answer_credits(record, plan, 1))
        record.passages = [replace(chunk, content="1. Cơ sở ngành (6 tín chỉ)\nHọc phần\nTín chỉ\n"
                                   "Học phần A\n3\nHọc phần B\n3\n2. Chuyên ngành")]
        self.assertIn("2 học phần 3 tín chỉ", answer_credits(record, plan, 1)[0])

    def test_derived_credit_operations_require_typed_non_overlapping_operands(self):
        from rag.curriculum_credits import credit_request, answer_credits
        from rag.program_evidence import ProgramRecord
        from rag.retrieval import RetrievedChunk
        doc, version = uuid4(), uuid4()
        content = "Đại cương: 30 tín chỉ\nChuyên nghiệp: 90 tín chỉ"
        chunk = RetrievedChunk(uuid4(), doc, "program.pdf", 0, content, .1, 1, 1, source_file_version_id=version)
        record = ProgramRecord(doc, "program.pdf", None, "digest", cover=chunk, passages=[chunk])
        for query, result in (
            ("tổng tín chỉ của đại cương và chuyên nghiệp", "30 + 90 = 120"),
            ("đại cương chênh lệch bao nhiêu tín chỉ với chuyên nghiệp", "90 − 30 = 60"),
            ("số tín chỉ chuyên nghiệp trừ đại cương", "90 − 30 = 60"),
            ("so sánh số tín chỉ đại cương và chuyên nghiệp", "30 < 90"),
            ("tín chỉ đại cương chiếm bao nhiêu phần trăm so với chuyên nghiệp", "33,33%"),
        ):
            with self.subTest(query=query):
                plan = credit_request(query)
                self.assertIsNotNone(plan)
                self.assertIn(result, answer_credits(record, plan, 1)[0])
        for invalid in ("đại cương và đại cương", "cơ sở ngành và chuyên nghiệp",
                        "đại cương và 5 tiết", "cơ sở ngành và học phí", "đại cương và chuyên nghiệp trừ 1",
                        "đại cương và chuyên nghiệp và điểm rèn luyện", "cơ sở ngành và kiến thức ngành của K99"):
            with self.subTest(invalid=invalid):
                self.assertIsNone(credit_request("tổng tín chỉ " + invalid))
        from dataclasses import replace
        plan = credit_request("tổng tín chỉ đại cương và chuyên nghiệp")
        for bad in [replace(chunk, content="Đại cương: 29 tín chỉ"), replace(chunk, document_id=uuid4()),
                    replace(chunk, source_file_version_id=uuid4())]:
            record.passages = [chunk, bad]
            self.assertIsNone(answer_credits(record, plan, 2))
        for unsupported in ("Đại cương: 30 tín chỉ\nHọc kỳ 9: 90 tín chỉ", "Đại cương: 30 tín chỉ\n"
                            "Chuyên nghiệp: 90 giờ", "Ví dụ đại cương: 30 tín chỉ\nChuyên nghiệp: 90 tín chỉ"):
            record.passages = [replace(chunk, content=unsupported)]
            self.assertIsNone(answer_credits(record, plan, 1))


class ClassHoursTests(unittest.TestCase):
    def test_alignment_keeps_practice_out_of_blank_lecture_cell(self):
        from rag.curriculum_hours import _HEADER, _native_rows
        from unittest.mock import Mock
        text = ("STT Mã học phần Tên học phần Số tín chỉ Số tiết (LT/TH/TT) BB/TC LT TH (/ĐA) TT\n"
                "1 71AAA20012 Môn A 2 60 BB")
        header = _HEADER.search(text)
        columns = {}
        for key, x in zip(("index", "credit", "lt", "th", "tt"), (50, 300, 350, 400, 450)):
            for i in range(*header.span(key)):
                columns[i] = x
        for value, x in (("1", 50), ("71AAA20012", 110), ("2", 300), ("60", 400)):
            start = text.index(" " + value + " ", header.end() - 1) + 1 if value != "1" else text.index("\n") + 1
            for i in range(start, start + len(value)):
                columns[i] = x
        tp = Mock()
        tp.get_charbox.side_effect = lambda i: (columns[i], 20, columns[i], 30)
        rows = _native_rows(tp, text, header, 5)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0][1].credits, rows[0][1].lecture, rows[0][1].practice), (2, 0, 60))
        with self.assertRaises(ValueError):
            _native_rows(tp, text.replace("60", "6?"), header, 5)

    def test_credit_checks_gaps_and_ambiguous_hours_block_totals(self):
        from rag.curriculum_hours import _Row, _validated_groups, _describe
        events = [
            ("đại cương", 3), (1, _Row(2, 3, 45, 0, 0)), (2, _Row(2, 0, 0, 0, 0, "giáo dục thể chất")),
            (3, _Row(3, 0, 15, 30, 0, "national defense")),
            ("chuyên nghiệp", 2), (1, _Row(4, 2, 30, 0, 0)),
            ("ngành", 3), (1, _Row(5, 3, 15, 60, 0)),
            ("tốt nghiệp", 4), (1, _Row(6, 4, 0, 0, 180)),
        ]
        groups = _validated_groups(events, 12)
        general = _describe(groups["đại cương"], True)
        self.assertIn("45 tiết lên lớp", general)
        self.assertIn("90 tiết", general)
        self.assertIn("chưa thể tính tổng đầy đủ", general)
        other = _describe(groups["chuyên nghiệp"] + groups["ngành"] + groups["tốt nghiệp"], False)
        self.assertIn("105 tiết lên lớp", other)
        self.assertIn("180 tiết ở cột TT", other)
        for damaged in (events[:-1], events[1:], events[:2] + events[3:],
                        events[:5] + [(1, _Row(4, 2, 0, 0, 0))] + events[6:],
                        events[:5] + [(1, _Row(4, 1, 30, 0, 0))] + events[6:]):
            with self.subTest(damaged=damaged), self.assertRaises(ValueError):
                _validated_groups(damaged, 12)
        with self.assertRaises(ValueError):
            _validated_groups(events, 11)

    def test_transcribed_course_rows_keep_empty_cells_and_reject_missing_fields(self):
        from rag.curriculum_hours import _pipe_rows
        header = ("Thứ tự số tiết: lý thuyết / thực hành hoặc đồ án / thực tập\n"
                  "Mã học phần | Tên học phần | Tín chỉ | Học kỳ | BB/TC | Số tiết\n")
        row = "71ABC10012 | Môn A | 2 | — | BB | – / 60 / –"
        entry = _pipe_rows(header + row, 3)[0][1]
        self.assertEqual((entry.credits, entry.lecture, entry.practice, entry.outside), (2, 0, 60, 0))
        with self.assertRaises(ValueError):
            _pipe_rows(header + row[:-4], 3)
        with self.assertRaises(ValueError):
            _pipe_rows(header + row.replace("BB", "TC"), 3)
