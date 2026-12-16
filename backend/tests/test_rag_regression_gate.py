import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from run_rag_regression_gate import RUBRIC, check_reuse, grade


class RegressionGateTests(unittest.TestCase):
    def setUp(self):
        rubric = json.loads(RUBRIC.read_text(encoding="utf-8"))
        self.cases = {case["id"]: case for case in rubric["cases"]}

    def software_response(self):
        return SimpleNamespace(
            answer="The Software Engineering major code is 7480103 and the program lasts 4 years [1].",
            resolution=SimpleNamespace(outcome=SimpleNamespace(value="answered")),
            cited_source_indices=(1,),
            sources=[SimpleNamespace(document_id="one", content="Mã ngành 7480103. Thời gian đào tạo 4 năm.",
                                     page_start=1, page_end=1)],
        )

    def test_pass_requires_the_expected_locale_and_cited_evidence(self):
        case = self.cases["image-1-english"]
        result = self.software_response()
        self.assertEqual(grade(case, result, "en", {"one": "software"}, lambda _: "en")["failure_reasons"], [])
        bad_language = grade(case, result, "en", {"one": "software"}, lambda _: "vi")
        self.assertIn("language_answer", bad_language["failure_reasons"])
        result.sources[0].page_start = result.sources[0].page_end = 2
        bad_page = grade(case, result, "en", {"one": "software"}, lambda _: "en")
        self.assertIn("citation:code", bad_page["failure_reasons"])
        self.assertIn("citation:duration", bad_page["failure_reasons"])
        result.cited_source_indices = ()
        uncited = grade(case, result, "en", {"one": "software"}, lambda _: "en")
        self.assertIn("wrong_or_missing_citation", uncited["failure_reasons"])

    def test_cohort_codes_must_cite_each_correct_cover_in_order(self):
        case = self.cases["k26-major-codes"]
        result = self.software_response()
        result.answer = "Quản trị kinh doanh K26 mã ngành là 7340101 [1]. Kỹ thuật phần mềm K26 mã ngành là 7480103 [2]."
        result.sources[0].content = "Khóa 26 ngành Kỹ thuật phần mềm Mã ngành 7480103"
        result.sources.insert(0, SimpleNamespace(document_id="two", page_start=1, page_end=1,
                                                content="Quản trị kinh doanh – K26 Mã ngành: 7340101"))
        mapping = {"one": "software", "two": "business"}
        result.cited_source_indices = (1, 2)
        self.assertFalse(grade(case, result, "vi", mapping, lambda _: "vi")["failure_reasons"])
        result.cited_source_indices = (2, 1)
        self.assertIn("citation:software-code", grade(case, result, "vi", mapping, lambda _: "vi")["failure_reasons"])

    def test_quotes_must_be_from_their_own_numbered_source_even_with_gaps(self):
        result = self.software_response()
        a, b = "Nội dung học phần về kinh doanh", "Nội dung học phần về kiểm thử"
        result.sources[0].content = b
        result.sources[:0] = [SimpleNamespace(document_id="two", content=a, page_start=2, page_end=2), None]
        result.cited_source_indices = (1, 3)
        mapping = {"one": "software", "two": "business"}
        case = {"id": "sparse-citations", "outcomes": ["answered"], "language": "vi", "require_source_quotes": True,
                "criteria": [{"id": name, "source": name, "answer": "học phần"} for name in mapping.values()]}
        result.answer = f"> “{a}” [1]\n\n> “{b}” [3]"
        self.assertEqual(grade(case, result, "vi", mapping, lambda _: "vi")["failure_reasons"], [])
        result.answer = f"> “{a}” [3]\n\n> “{b}” [1]"
        self.assertIn("quote_source_mismatch", grade(case, result, "vi", mapping, lambda _: "vi")["failure_reasons"])
        result.answer = f"> “{a}” [1]\n\n> “{b}” [2]"
        self.assertIn("unknown_quote_reference", grade(case, result, "vi", mapping, lambda _: "vi")["failure_reasons"])

    def test_gate_requires_a_matching_filename_and_page_per_excerpt(self):
        result = self.software_response()
        result.sources[0].filename = "example.pdf"
        case = dict(self.cases["image-1-english"], require_source_quotes=True, require_source_details=True)
        result.answer += "\n\n\x60example.pdf\x60 · trang 1\n\n> “Mã ngành 7480103. Thời gian đào tạo 4 năm.” [1]"
        def failures():
            return grade(case, result, "en", {"one": "software"}, lambda _: "en")["failure_reasons"]
        self.assertEqual(failures(), [])
        case["criteria"][0]["quote_evidence"] = "7480103"
        self.assertEqual(failures(), [])
        original = result.answer
        result.sources[0].content += " Phần mở đầu của chương trình."
        result.answer = original.split(">")[0] + "> “Phần mở đầu của chương trình.” [1]"
        self.assertIn("citation:code", failures())
        result.answer = original
        for wrong in ("trang 2", "trang 10", ""):
            result.answer = result.answer.split(" · ")[0] + f" · {wrong}\n\n> “{result.sources[0].content}” [1]"
            self.assertIn("missing_or_wrong_quote_location", failures())

    def test_followup_gate_requires_same_document_chunk_and_version_in_order(self):
        case = {"reuse": [3]}
        previous = {1: ("doc", "a", "v1"), 3: ("doc", "b", "v1")}
        result = {"failure_reasons": []}
        check_reuse(case, previous, {1: previous[3]}, result)
        self.assertFalse(result["failure_reasons"])
        for replacement in (previous[1], ("doc", "b", "v2"), ("other", "b", "v1")):
            result = {"failure_reasons": []}
            check_reuse(case, previous, {1: replacement}, result)
            self.assertIn("changed_previous_evidence", result["failure_reasons"])

    def test_genuinely_missing_course_cannot_pass_if_model_guesses(self):
        result = SimpleNamespace(
            answer="Mình chưa tìm thấy đủ thông tin trong tài liệu để trả lời câu hỏi này.",
            resolution=SimpleNamespace(outcome=SimpleNamespace(value="insufficient_evidence")),
            cited_source_indices=(), sources=[],
        )
        for case_id in ("genuinely-missing-course", "unverified-cohort", "previous-missing"):
            target = self.cases[case_id]
            self.assertEqual(grade(target, result, "vi", {}, lambda _: "vi")["failure_reasons"], [])
            extra = SimpleNamespace(**{**vars(result), "answer": result.answer + " Hãy bật tìm kiếm web."})
            self.assertIn("answer:no-guess", grade(target, extra, "vi", {}, lambda _: "vi")["failure_reasons"])
        result.answer += " Có thể học vào học kỳ 4."
        graded = grade(self.cases["genuinely-missing-course"], result, "vi", {}, lambda _: "vi")
        self.assertIn("forbidden_claim", graded["failure_reasons"])
