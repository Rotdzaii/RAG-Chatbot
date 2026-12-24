import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from rag.curriculum_review import scoped_answer
from rag.major_catalog import MajorCatalog, MajorEvidence
from rag.outcome_pairs import compare_outcome_pairs
from rag.program_evidence import ProgramRecord
from rag.question_outcomes import Outcome
from rag.retrieval import RetrievedChunk


class ScopedPairTests(unittest.TestCase):
    def record(self, label, *parts):
        doc, version = uuid4(), uuid4()
        item = ProgramRecord(doc, f"CTDT_{label}.pdf", None, None, passages=[])
        for i, text in enumerate(parts):
            item.observe(RetrievedChunk(uuid4(), item.id, item.filename, i, text, None, 2, 2,
                                        source_file_version_id=version, mime_type="application/pdf"), True)
        item.name = "Tài chính"
        item.cohorts = {label.casefold(): item.cover}
        return item

    def setUp(self):
        self.plan = SimpleNamespace(answer_language="vi", major_queries=(),
                                    search_query="K40 Kế toán học kỳ mấy?")
        header = "Mã học phần | Tên học phần | Tín chỉ | Học kỳ\n"
        self.current = self.record("K41", header + "72ACCT30001 | Kế toán | 3 | 4",
                                  header + "72AUDI30001 | Kiểm toán | 2 | 8")
        self.other = self.record("K40", header + "72AUDI30001 | Kiểm toán | 5 | 7")
        self.catalog = MajorCatalog({"tài chính": MajorEvidence("Tài chính", self.current.cover)})
        self.courses = "Em hay nhầm Kế toán với Kiểm toán ở Tài chính K41. Hai môn ở kỳ nào, mỗi môn mấy tín chỉ?"
        self.query = "Which K41 ELO and K42 PLO mention teamwork? What is paired with it?"
        self.first = self.record("K41", "Chuẩn đầu ra chương trình đào tạo (ELO)\n"
                                 "ELO 1: Thể hiện giao tiếp và làm việc nhóm.\n2. Nghề nghiệp")
        self.second = self.record("K42", "Chuẩn đầu ra chương trình đào tạo (PLO)\nPLO1 Kỹ năng khác.\n"
                                  "PLO2 Vận dụng làm việc nhóm và ra quyết định trong quản trị kinh doanh.\n"
                                  "3. Việc làm")

    def lookup(self, query, items, budget=5):
        with (patch("rag.program_scope.read_program_records", return_value=items),
              patch("rag.curriculum_review.hybrid_search", side_effect=AssertionError("unexpected fallback"))):
            return scoped_answer(None, query, self.plan, self.catalog, None, budget, None, False)

    def test_separate_rows_same_page_beat_wrong_intake_in_rewrite(self):
        answer, sources, result = self.lookup(self.courses, [self.other, self.current])
        self.assertEqual(result.outcome, Outcome.ANSWERED)
        self.assertEqual(sources, self.current.passages)
        self.assertIn("học kỳ 4", answer)
        self.assertIn("học kỳ 8", answer)
        self.assertNotIn("học kỳ 7", answer)
        self.assertIn("3 tín chỉ", answer)
        self.assertIn("2 tín chỉ", answer)

    def test_missing_or_ambiguous_program_cannot_supply_course_values(self):
        self.assertIsNone(self.lookup(self.courses, [self.other]))
        self.assertIsNone(self.lookup(self.courses, [self.current, replace(self.current, id=uuid4())]))

    def test_budget_does_not_turn_partial_lookup_into_full_answer(self):
        answer, sources, result = self.lookup(self.courses, [self.current, self.other], 1)
        self.assertEqual(len(sources), 1)
        self.assertEqual(result.outcome, Outcome.PARTIAL)
        self.assertIn("chưa xác minh", answer)
        self.assertNotIn("học kỳ 7", answer)

    def pairs(self, query=None, budget=5):
        return compare_outcome_pairs(query or self.query, [self.first, self.second], ("k41", "k42"), "en", budget)

    def test_term_on_either_side_of_conjunction_with_domain(self):
        text, sources, result = self.pairs()
        self.assertEqual(result.outcome, Outcome.ANSWERED)
        self.assertIn("ELO1 pairs teamwork with communication", text)
        self.assertIn("PLO2 pairs teamwork with decision making in business administration", text)
        self.assertEqual(sources, [self.first.cover, self.second.cover])

    def test_fallback_for_incomplete_conflicting_or_unknown_rows(self):
        for phrase in ("bảo đảm chất lượng", "ra quyết định trong một lĩnh vực khác",
                       "giao tiếp và quản lý dự án"):
            self.second = self.record("K42", "Chuẩn đầu ra chương trình đào tạo (PLO)\n"
                                      f"PLO1 Vận dụng làm việc nhóm và {phrase}.\n3. Nghề nghiệp")
            self.assertIsNone(self.pairs())
        self.second = self.record("K42", "Chuẩn đầu ra chương trình đào tạo (PLO)\n"
                                  "PLO1 Giao tiếp và làm việc nhóm.\nPLO2 Làm việc nhóm và ra quyết định.\n3. Khác")
        self.assertIsNone(self.pairs())

    def test_incomplete_evidence_or_wrong_label_cannot_be_assumed(self):
        self.assertIsNone(self.pairs(budget=1))
        self.assertIsNone(self.pairs(self.query.replace("K42 PLO", "K42 ELO")))
        self.assertIsNone(self.pairs(self.query + " How many credits?"))
        self.assertIsNone(self.pairs(self.query.replace("teamwork", "conflict resolution")))
        self.second.passages[0] = replace(self.second.cover, source_file_version_id=None)
        self.assertIsNone(self.pairs())

    def test_vietnamese_keeps_full_scope_of_the_second_skill(self):
        text, _, _ = compare_outcome_pairs("Chuẩn đầu ra nào ghép làm việc nhóm cùng với kỹ năng khác?",
                                           [self.first, self.second], ("k41", "k42"), "vi", 2)
        self.assertIn("ra quyết định trong quản trị kinh doanh", text)
