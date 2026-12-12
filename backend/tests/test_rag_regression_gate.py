import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from run_rag_regression_gate import RUBRIC, grade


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

    def test_genuinely_missing_course_cannot_pass_if_model_guesses(self):
        case = self.cases["genuinely-missing-course"]
        result = SimpleNamespace(
            answer="Chưa có thông tin xác nhận học phần mã 71DGAP99999 trong tài liệu.",
            resolution=SimpleNamespace(outcome=SimpleNamespace(value="insufficient_evidence")),
            cited_source_indices=(), sources=[],
        )
        self.assertEqual(grade(case, result, "vi", {}, lambda _: "vi")["failure_reasons"], [])
        result.answer += " Có thể học vào học kỳ 4."
        self.assertIn("forbidden_claim", grade(case, result, "vi", {}, lambda _: "vi")["failure_reasons"])
