import unittest
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

from rag.curriculum_facts import (
    course_notes, explicit_policy, flowchart_schedule, numbered_sequence, paired_plan, specialization,
)
from rag.curriculum_review import _limit
from rag.retrieval import RetrievedChunk


class LabeledFactsTests(unittest.TestCase):
    def setUp(self):
        self.doc, self.version = uuid4(), uuid4()
        self.header = "Mã học phần | Tên học phần | Tín chỉ | Học kỳ\n"
        self.plan = "Kế hoạch giảng dạy\n" + self.header

    def chunk(self, text, index=0, page=1):
        return RetrievedChunk(uuid4(), self.doc, "plan.pdf", index, text, None, page, page,
                              source_file_version_id=self.version, mime_type="application/pdf")

    def pair(self, query, left, right, budget=4):
        other = uuid4()
        v = uuid4()
        items = [SimpleNamespace(passages=left), SimpleNamespace(
            passages=[replace(p, document_id=other, source_file_version_id=v) for p in right])]
        return paired_plan(query, items, ("k43", "k41"), "vi", budget)

    def test_one_policy_not_a_comparison_or_fee_question(self):
        item = self.chunk("Đào tạo 3 năm (9 học kỳ, mỗi học kỳ có 14 tuần).")
        query = "How many semesters and weeks?"
        self.assertIn("9 semesters of 14 weeks", explicit_policy(query, [item], "en")[0])
        self.assertIsNone(explicit_policy(query + " Tuition?", [item], "en"))
        self.assertIsNone(explicit_policy(query, [item, self.chunk("4 năm (8 học kỳ, mỗi học kỳ 15 tuần)")], "en"))

    def test_minimum_gpa_requires_graduation_clause(self):
        query = "Minimum GPA for graduation?"
        row = "Điểm trung bình tích lũy từ 2,50/4."
        self.assertIsNone(explicit_policy(query, [self.chunk(row)], "en"))
        item = self.chunk("Điều kiện tốt nghiệp\n" + row)
        self.assertIn("2.50", explicit_policy(query, [item], "en")[0])
        self.assertIsNone(explicit_policy(query, [replace(item, source_file_version_id=None)], "en"))

    def test_course_pair_uses_each_credit_and_each_semester_once(self):
        a = self.chunk(self.plan + "72ACCT40012 | Kế toán 1 | 3 | 4\n72ACCT40013 | Kế toán 2 | 5 | 7")
        query = "Kế toán 1 và 2 học kỳ nào, tổng cộng bao nhiêu tín chỉ?"
        result = numbered_sequence(query, [SimpleNamespace(passages=[a])], "vi", 2)
        self.assertIn("8 tín chỉ", result[0])
        self.assertEqual(result[1], [a])
        self.assertIsNone(numbered_sequence(query + " Học phí?", [SimpleNamespace(passages=[a])], "vi", 2))

    def test_online_rates_require_two_rows_and_no_ambiguous_terms(self):
        a = self.chunk(self.plan + "72ACCT40012 | Kế toán | 3 | 5\nTrực tuyến: 15%\n"
                       "72AUDE40013 | Kiểm toán | 2 | 5\nTrực tuyến: 25%")
        q = "Tỷ lệ trực tuyến của Kế toán và Kiểm toán ở kế hoạch kỳ 5?"
        self.assertIn("10 điểm phần trăm", course_notes(q, [a], "vi", 1)[0])
        self.assertIsNone(course_notes(q.replace("kỳ 5", "kỳ 6"), [a], "vi", 1))
        self.assertIsNone(course_notes(q, [replace(a, content=a.content.replace("25%", "125%"))], "vi", 1))

    def test_keep_prior_study_separate_from_mandatory_status(self):
        a = self.chunk("Danh mục học phần\n" + self.header +
                       "72ACCT40012 | Kế toán | 3 | 5 | BB\nHọc trước: [72MATH10001] Toán")
        query = "Trước môn Kế toán cần điều kiện gì trong danh mục?"
        reply = course_notes(query, [a], "vi", 1)[0]
        self.assertIn("Học trước", reply)
        self.assertIn("72MATH10001", reply)
        self.assertNotIn("BB", reply)

    def test_course_direction(self):
        a = self.chunk(self.plan + "72ACCT40012 | Kế toán | 3 | 5\nTiên quyết: Không • Học trước: Trước Kiểm toán")
        q = "Kế toán phải học trước môn nào? Có tiên quyết không?"
        self.assertIn("Kế toán phải học trước Kiểm toán", course_notes(q, [a], "vi", 1)[0])

    def test_outcomes_count_only_consecutive_numbers_and_deduplicate_overlap(self):
        a = self.chunk("Chuẩn đầu ra chương trình đào tạo (PLO)\n PLO1 Tư duy\nPI 1.1\nPLO2 Trình bày")
        b = self.chunk("PLO2 Trình bày\nPLO3 Kỹ thuật\n3. Việc làm", 1)
        c = self.chunk("Chuẩn đầu ra chương trình đào tạo (ELO)\nELO 1: Phân tích\n2. Việc làm")
        q = "Có bao nhiêu chuẩn đầu ra?"
        self.assertIn("K43 có 3 chuẩn", self.pair(q, [a, b], [c])[0])
        self.assertIsNone(self.pair(q, [a, replace(b, page_start=2, page_end=2)], [c]))
        self.assertIsNone(self.pair(q, [a, b], [c], budget=2))
        self.assertIsNone(self.pair(q, [a, replace(b, content=b.content.replace("PLO3", "PLO4"))], [c]))

    def test_plan_pair_excludes_second_course_and_keeps_question_order(self):
        a = self.chunk(self.plan + "72ACCT40012 | Kế toán | 2 | 7\n72AUDE40013 | Kiểm toán | 3 | 8")
        b = self.chunk(self.plan + "72ACCT40012 | Kế toán | 2 | 4")
        query = "Kỳ học và tín chỉ của Kế toán. Đừng tính Kiểm toán."
        self.assertIn("K43 học muộn hơn K41 3 học kỳ", self.pair(query, [a], [b])[0])
        self.assertIsNone(self.pair(query, [a], [replace(b, content=b.content.replace("40012", "40013"))]))

    def test_flowchart_needs_a_semester_heading_on_the_same_line(self):
        a = self.chunk(self.plan + "72ACCT40012 | Kế toán | 2 | 7")
        b = self.chunk("Lưu đồ học phần\nHK 6 Kế toán", 1, 3)
        q = "Học kỳ Kế toán ở kế hoạch và lưu đồ?"
        self.assertIn("học kỳ 6", flowchart_schedule(q, [a, b], "vi", 2)[0])
        self.assertIsNone(flowchart_schedule(q, [a, replace(b, content="Lưu đồ\nHK 6\nKế toán")], "vi", 2))

    def test_sum_validates_operands_and_stated_total_separately(self):
        a = self.chunk("Khối chuyên sâu (7 tín chỉ)")
        b = self.chunk("Chuyên sâu / 3 tín chỉ bắt buộc\n" + self.header +
                       "72ACCT40012 | Kế toán | 3 | 5\nChuyên đề tự chọn / Chọn 1 trong 2 học phần, tổng 4 tín chỉ\n"
                       "72AUDE40013 | Kiểm toán | 4 | 8\n72BANK30015 | Ngân hàng | 4 | 8", 1, 2)
        q = "Kế toán cộng chuyên đề có khớp tổng chuyên sâu?"
        self.assertIn("Tổng là 7", specialization(q, [a, b], "vi", 2)[0])
        self.assertIsNone(specialization(q, [a, replace(b, content=b.content.replace("tổng 4", "tổng 5"))], "vi", 2))

    def test_missing_information_does_not_invent_a_price(self):
        text = _limit("What is the tuition for 20 credits?", "en")
        self.assertIn("tuition", text)
        self.assertNotIn("20", text)
        self.assertIn("sĩ số", _limit("Sĩ số tối đa của lớp?", "vi"))
