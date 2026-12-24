import unittest
from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from rag.catalog_comparison import compare_entries
from rag.claim_checks import claims_supported
from rag.curriculum_review import Assessment, Draft, Fact, _synthesize, _limit, _check_facts
from rag.curriculum_search import rank_passages
from rag.major_catalog import MajorCatalog, MajorEvidence
from rag.program_scope import cohort_series
from rag.question_outcomes import Outcome
from rag.retrieval import RetrievedChunk


class CurriculumReviewTests(unittest.TestCase):
    def setUp(self):
        self.doc = uuid4()
        self.version = uuid4()
        self.header = "Mã học phần | Tên học phần | Tín chỉ | Học kỳ"
        self.catalog = MajorCatalog({"tài chính": MajorEvidence("Tài chính", self.chunk("Tài chính"))})

    def chunk(self, text, page=1, index=0):
        return RetrievedChunk(uuid4(), self.doc, "program.pdf", index, text, None, page, page,
                              source_file_version_id=self.version, mime_type="application/pdf")

    def test_labels_keep_user_order_and_reject_unknown_major(self):
        for text in ("Tài chính K40 sang K39", "K40 ELO and K39 PLO Tài chính",
                     "Tài chính K40 được xếp sớm hay muộn hơn K39"):
            self.assertEqual(cohort_series(self.catalog, text), ("k40", "k39"))
        self.assertFalse(cohort_series(self.catalog, "Tài chính K40 và Luật K39"))

    def test_rank_respects_local_table_and_new_code(self):
        appendix = self.chunk("Phụ lục đối sánh. Môn tự chọn 7. Trường khác", 7)
        source = self.chunk("Nhóm tự chọn 7, chọn 1 trong 3 học phần", 2)
        result = rank_passages("Which courses in elective group 7?", [appendix, source], [appendix], 1)
        self.assertEqual(result[0].page_start, 2)

    def test_rank_keeps_semantic_matches_without_lexical_overlap(self):
        match = self.chunk("Phương pháp luận", 1)
        self.assertEqual(rank_passages("Research", [match], [match], 1), [match])
        self.assertFalse(rank_passages("Research", [match], [], 1))

    def test_credit_comparison_preserves_markers_and_versions(self):
        question = "Học phần Kế toán ở danh mục và kế hoạch có mấy tín chỉ?"
        a = self.chunk("Danh mục học phần\n" + self.header + "\n73ACCT00001 | Kế toán | 0* | 3")
        b = self.chunk("Kế hoạch giảng dạy\n" + self.header + "\n73ACCT00001 | Kế toán | 4* | 3", 4, 1)
        answer, sources, result = compare_entries(question, [a, b], "vi", 2)
        self.assertEqual(result.outcome, Outcome.ANSWERED)
        self.assertEqual(sources, [a, b])
        self.assertIn("0* tín chỉ", answer)
        self.assertIn("4* tín chỉ", answer)
        self.assertEqual(answer.count("học kỳ 3"), 2)
        self.assertIsNone(compare_entries(question, [a, replace(b, source_file_version_id=uuid4())], "vi", 2))
        self.assertIsNone(compare_entries(question, [a, b], "vi", 1))

    def test_page_continuation_under_same_table(self):
        a = self.chunk("Danh mục học phần\n" + self.header, 5, 1)
        b = self.chunk("73ACCT00001 | Kế toán | 3 | 6", 5, 2)
        c = self.chunk("Kế hoạch giảng dạy\n" + self.header + "\n73ACCT00001 | Kế toán | 5 | 6", 7, 3)
        query = "So sánh tín chỉ Kế toán ở danh mục và kế hoạch."
        self.assertEqual(compare_entries(query, [a, b, c], "vi", 2)[1], [b, c])
        self.assertIsNone(compare_entries(query, [a, replace(b, page_start=6, page_end=6), c], "vi", 2))

    def test_semester_range_is_local(self):
        evidence = {1: "Tập trung vào các học kỳ 2 đến 8."}
        self.assertTrue(claims_supported("Từ học kỳ 2 đến học kỳ 8 [1].", evidence))
        self.assertFalse(claims_supported("Từ học kỳ 2 đến học kỳ 9 [1].", evidence))

    def test_fractions_require_a_unit(self):
        row = "Kiến thức giáo dục chuyên nghiệp: (75, chiếm tỷ lệ ~60 %)"
        claim = "Khối chuyên nghiệp có 75 tín chỉ [1]."
        self.assertFalse(claims_supported(claim, {1: row}))
        self.assertTrue(claims_supported(claim, {1: "Khối lượng kiến thức toàn khóa: 125 tín chỉ\n" + row}))

    def test_verification_rejects_invalid_reference_and_amount(self):
        chunk = self.chunk("Sinh viên cần 30 tín chỉ")
        self.assertEqual(_check_facts([Fact(text="30 tín chỉ", sources=[2])], {1: chunk}, "vi")[0],
                         "bad_reference")
        self.assertEqual(_check_facts([Fact(text="31 tín chỉ", sources=[1])], {1: chunk}, "vi")[0],
                         "claim_mismatch")

    def test_off_topic_fact_cannot_be_published(self):
        chunk = self.chunk("Thực tập ở học kỳ 5.")
        fact = Draft(facts=[Fact(text="Thực tập ở học kỳ 5", sources=[1])], missing="")
        reject = Assessment(supported=True, relevant=False, complete=False, problem="wrong_subject")
        with patch("rag.curriculum_review._call", side_effect=[fact, reject, Draft(facts=[], missing="mức phụ cấp")]):
            text, outcome = _synthesize("Trợ cấp là bao nhiêu?", [chunk], {self.doc:"K40"}, "vi", False, None)
        self.assertIn("mức phụ cấp", text)
        self.assertNotIn("học kỳ 5", text)
        self.assertEqual(outcome.outcome, Outcome.INSUFFICIENT)

    def test_personal_records_are_not_inferred(self):
        text = _limit("Em đã đăng ký thành công lớp nào?", "vi")
        self.assertIn("hồ sơ", text)
        self.assertIn("student record", _limit("Who approved my submission?", "en"))

    def test_verdict_requires_coverage_of_both_requested_fields(self):
        chunk = self.chunk("Thực tập ở học kỳ 5.")
        fact = Draft(facts=[Fact(text="Thực tập ở học kỳ 5", sources=[1])], missing="nơi thực tập")
        partial = Assessment(supported=True, relevant=True, complete=False, problem="missing_part")
        with patch("rag.curriculum_review._call", side_effect=[fact, partial, fact, partial]):
            text, outcome = _synthesize("Học kỳ và nơi thực tập?", [chunk], {self.doc:"K40"}, "vi", False, None)
        self.assertIn("[1]", text)
        self.assertIn("nơi thực tập", text)
        self.assertEqual(outcome.outcome, Outcome.PARTIAL)

    def test_personal_limit_identifies_the_missing_record(self):
        self.assertIn("điểm thi cá nhân", _limit("Điểm thi của tôi?", "vi"))
        self.assertIn("xếp lớp", _limit("Em đã đăng ký thành công lớp nào?", "vi"))
        self.assertIn("quy chế", _limit("Điểm trung bình tích lũy tối thiểu để tốt nghiệp?", "vi"))
