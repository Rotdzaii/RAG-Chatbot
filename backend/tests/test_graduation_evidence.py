import unittest
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

from rag.graduation_evidence import graduation_comparison, thesis_weight
from rag.question_outcomes import Outcome
from rag.retrieval import RetrievedChunk


class GraduationEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.question = "Hai ngành có cùng điểm trung bình tích lũy tối thiểu khi tốt nghiệp không?"
        self.plan = "Mã học phần | Tên học phần | Tín chỉ | Học kỳ\n72ABCD40012 | Khóa luận tốt nghiệp | 6 | 9"
        self.weight = "What percentage of my thesis grade is assigned to the oral defense?"
        self.first = self.record("Các hình thức đánh giá", "5.1. Điều kiện tốt nghiệp\n"
                                 "Theo quy chế đào tạo, xem sổ tay sinh viên.\n6. Đối sánh\n"
                                 "Điểm trung bình tích lũy từ 3,00/4.")
        self.second = self.record("4. Điều kiện tốt nghiệp\nĐiểm trung bình tích lũy từ 2,50/4.")
        self.pair = [("Luật K41", self.first), ("Tài chính K42", self.second)]

    def record(self, *texts):
        doc, version = uuid4(), uuid4()
        parts = [RetrievedChunk(uuid4(), doc, "CTDT_K41.pdf", i, text, None, i+1, i+1,
                                source_file_version_id=version, mime_type="application/pdf")
                 for i, text in enumerate(texts)]
        return SimpleNamespace(id=doc, passages=parts)

    def test_grade_is_not_derived_from_credits(self):
        record = self.record("Mục lục", self.plan, "Thông tin chung")
        text, refs, result = thesis_weight(self.weight, record, "en")
        self.assertEqual(result.outcome, Outcome.INSUFFICIENT)
        self.assertEqual(refs, [record.passages[1]])
        self.assertIn("6-credit", text)
        self.assertIn("semester 9", text)
        self.assertEqual(text.count("[1]"), 1)
        self.assertEqual(text.count("oral defense"), 1)
        self.assertNotIn("%", text)

    def test_actual_grading_rule_must_remain_retrievable(self):
        for clause in ("Bảo vệ khóa luận: 35%", "Oral defense weight: 45 percent", "Trọng số bài thi"):
            self.assertIsNone(thesis_weight(self.weight, self.record(self.plan, clause), "en"))

    def test_no_shortcut_for_unrelated_or_conflicting_schedule(self):
        self.assertIsNone(thesis_weight("When is the thesis?", self.record(self.plan), "en"))
        self.assertIsNone(thesis_weight(self.weight, self.record(self.plan, self.plan.replace("6 | 9", "7 | 8")), "en"))
        self.assertIsNone(thesis_weight(self.weight, self.record("Khóa luận tốt nghiệp"), "en"))

    def test_two_programs_get_distinct_references_in_user_order(self):
        for named in (self.pair, self.pair[::-1]):
            text, refs, result = graduation_comparison(self.question, named, "vi", 5)
            self.assertEqual(result.outcome, Outcome.PARTIAL)
            self.assertEqual(refs, [r.passages[-1] for _, r in named])
            self.assertIn(named[0][0], text.split("[1]")[0])
            self.assertIn("sổ tay sinh viên", text)
            self.assertIn("Tài chính K42 yêu cầu điểm trung bình tích lũy từ 2,50/4", text)
            self.assertNotIn("3,00", text)
            self.assertEqual(text.count("[1]"), 1)
            self.assertEqual(text.count("[2]"), 1)

    def test_no_cross_program_fallback_for_ambiguous_or_insufficient_evidence(self):
        self.assertIsNone(graduation_comparison(self.question, self.pair, "vi", 1))
        self.assertIsNone(graduation_comparison(self.question, self.pair[:1]*2, "vi", 4))
        self.assertIsNone(graduation_comparison("How many semesters?", self.pair, "en", 4))
        self.first.passages[0] = replace(self.first.passages[0], source_file_version_id=uuid4())
        self.assertIsNone(graduation_comparison(self.question, self.pair, "vi", 4))

    def test_conflicting_thresholds_or_both_numeric_go_to_normal_search(self):
        for rule in ("Điểm trung bình tích lũy từ 2,30/4.",
                     "Điểm trung bình tích lũy từ 2,50/4. Điểm trung bình tích lũy từ 2,80/4."):
            item = self.record("Điều kiện tốt nghiệp\n" + rule)
            peer = self.second if "2,30" in rule else self.first
            self.assertIsNone(graduation_comparison(
                self.question, [("A", item), ("B", peer)], "vi", 2))
