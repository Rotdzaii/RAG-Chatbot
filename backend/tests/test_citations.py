import json
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.modules.setdefault("config", SimpleNamespace(settings=SimpleNamespace(
    database_url="postgresql+psycopg://offline:offline@localhost/offline"
)))

from rag.citations import citation_safe_draft, cited_source_indices, monetary_claims_supported, strip_unverified_citation_locations


class CitationTests(unittest.TestCase):
    def test_preserves_original_indices_and_deduplicates_groups(self) -> None:
        self.assertEqual(
            cited_source_indices("Một ý [2, 3], ý khác [1; 2].", 3),
            (2, 3, 1),
        )

    def test_ignores_markdown_links_and_handles_no_citations(self) -> None:
        self.assertEqual(cited_source_indices("[1](https://example.test) [2]", 2), (2,))
        self.assertEqual(cited_source_indices("Không đủ thông tin.", 3), ())

    def test_discards_unverified_inline_source_locations(self) -> None:
        self.assertEqual(
            strip_unverified_citation_locations(
                "Học kỳ 4, trang 1, dòng 3–5 [1]. "
                "The meeting is on Tuesday (p. 2, lines 8–10) [2]. "
                "Phòng K302, dòng 7 [3]. Hệ điều hành, trang 1 [4]."
            ),
            "Học kỳ 4 [1]. The meeting is on Tuesday [2]. Phòng K302 [3]. Hệ điều hành [4].",
        )

    def test_leaves_line_numbers_in_the_content_alone(self) -> None:
        answer = "Chiếu dòng 4 của đoạn mã [1]. Xem mục khác, dòng 8 [2](https://example.test)."
        self.assertEqual(strip_unverified_citation_locations(answer), answer)

    def test_stream_draft_hides_amount_until_factual_validation(self) -> None:
        self.assertEqual(citation_safe_draft("Học phí là 987"), "")
        self.assertEqual(citation_safe_draft("Mức đóng là 987 triệu đồng [1]."), "")
        self.assertEqual(citation_safe_draft("Học kỳ 4, trang 1 [1]."), "Học kỳ 4 [1].")

    def test_amount_must_come_from_the_cited_clause(self) -> None:
        sources = {1: "Học phí 12.500.000 VND", 2: "Mức khác là 4 triệu đồng"}
        self.assertTrue(monetary_claims_supported("Học phí 12,5 triệu đồng [1].", sources))
        self.assertFalse(monetary_claims_supported("Học phí 12,5 triệu đồng [2]. 4 triệu đồng [1].", sources))
        self.assertFalse(monetary_claims_supported("Học phí 9 triệu đồng [1].", sources))

    def test_each_academic_fact_requires_its_own_evidence_and_unit(self):
        from rag.claim_checks import claims_supported
        evidence = {
            1: "Học phần | Mã HP | Tín chỉ | Học kỳ\nKế toán | KT1234 | 3 | 5\nĐầu tư | DT1234 | 9 | 7",
            2: "Mã ngành 7340101\nThời gian đào tạo 3,5 năm.",
            3: "Thời gian đào tạo 4 năm. Môn Kế toán có 9 tín chỉ.",
        }
        for answer in (
            "Môn Kế toán có 3 tín chỉ, học kỳ 5 [1].",
            "KT1234 has 3 credits in semester 5 [1].",
            "Thời gian đào tạo 3.5 năm [2]. Mã ngành là 7340101 [2].",
            "Môn Kế toán có 9 tín chỉ [3].",
        ):
            self.assertTrue(claims_supported(answer, evidence), answer)
        for answer in (
            "Môn Kế toán có 9 tín chỉ [1].", "KT1234 has 5 credits [1].",
            "Môn Kế toán học kỳ 3 [1].", "Học phần DT1234 có 3 tín chỉ [1].",
            "Thời gian đào tạo là 4 năm [2]. Đào tạo chuyên sâu [3].",
            "Mã ngành 7340102 [2].", "Mã học phần KT9999 [1].",
            "Mã ngành 7340101 [2]. Môn Kế toán có 3 tín chỉ.",
            "Môn Kế toán có 3 tín chỉ [2]. Môn Đầu tư có 9 tín chỉ [1].",
            "“Sinh viên bắt buộc đi làm trước khi tốt nghiệp” [3].",
        ):
            self.assertFalse(claims_supported(answer, evidence), answer)

    def test_wrapped_pdf_prose_supports_only_the_stated_course_fact(self):
        from rag.claim_checks import claims_supported

        sentence = "Học phần WEB-RAG-01 thuộc chương trình Kỹ thuật phần mềm và được bố trí ở học kỳ 5."
        answer = "Học phần WEB-RAG-01 được bố trí ở học kỳ 5 [1]."
        # Shift the wrap point without changing the meaning or the citation.
        words = sentence.split()
        for i in range(1, len(words)):
            wrapped = " ".join(words[:i]) + "\r\n  " + " ".join(words[i:])
            with self.subTest(split=i):
                self.assertTrue(claims_supported(answer, {1: wrapped}))
                self.assertFalse(claims_supported(answer.replace("5", "6"), {1: wrapped}))
        page = sentence.replace("phần mềm", "phần\nmềm")
        self.assertTrue(claims_supported(sentence[:-1] + " [1].", {1: page}))
        self.assertTrue(claims_supported("WEB-RAG-01 học kỳ 5 [1].", {1: page}))
        self.assertTrue(claims_supported("Môn Kế toán có 3 tín chỉ [1].", {1: "Môn Kế toán có 3 tín\nchỉ."}))
        self.assertTrue(claims_supported("Course NET-214 is in semester 4 [1].",
                                         {1: "Course NET-214 is offered\nin semester 4."}))

    def test_wrapped_evidence_cannot_cross_subjects_rows_or_citations(self):
        from rag.claim_checks import claims_supported

        claim = "Học phần WEB-RAG-01 được bố trí ở học kỳ 5 [1]."
        start = "Học phần WEB-RAG-01 thuộc chương trình Kỹ thuật phần"
        end = "mềm và được bố trí ở học kỳ 5."
        valid = start + "\n" + end
        for source in (
            start + ".\n" + end, start + "\n\n" + end, start + "\f" + end,
            start + "\n- " + end, start + "\n| " + end, start + "\nGhi chú: " + end,
            start + "\nHọc phần WEB-RAG-02 được bố trí ở học kỳ 5.",
            start + "\nmôn khác được bố trí ở học kỳ 5.",
            "Học phần WEB-RAG-01\nHọc kỳ 5\nHọc phần WEB-RAG-02",
            "Học phần WEB-RAG-01 không được bố trí\nở học kỳ 5.",
            "Học phần WEB-RAG-01 được bố trí ở học kỳ 3.\n" + valid.replace("-01", "-02"),
            "Học phần WEB-RAG-01 | 3\nHọc phần WEB-RAG-02 | học kỳ 5",
        ):
            with self.subTest(source=source):
                self.assertFalse(claims_supported(claim, {1: source}))
        self.assertFalse(claims_supported(claim.replace("[1]", "[1, 2]"), {1: start, 2: end}))
        for wrong in ("WEB-RAG-02 học kỳ 5 [1].", "RAG-01 học kỳ 5 [1].", "WEB-RAG-01 có 5 tín chỉ [1].",
                      "WEB-RAG-01 học kỳ 5 [2].", "WEB-RAG-01 học kỳ 5.", "WEB-RAG-01 học kỳ 5 [1, 9]."):
            with self.subTest(wrong=wrong):
                self.assertFalse(claims_supported(wrong, {1: valid, 2: "WEB-RAG-01 thực hành ở Lab B204."}))

    def test_reviewer_requires_complete_verdicts_and_only_sends_cited_passages(self):
        from rag.langchain_pipeline import EvidenceReview, review_claims

        answers = ["Có học phần đầu tư [2].", "Có học phần tài chính [2]. Bảo đảm có việc làm."]
        config = SimpleNamespace(settings=SimpleNamespace(rag_chat_provider="openrouter"))
        with patch.dict(sys.modules, {"config": config}), patch("rag.langchain_pipeline._get_chat_model"), \
                patch("rag.langchain_pipeline.structured_output") as structured:
            sources = {1: "Do not include this.", 2: "Học phần đầu tư và tài chính."}
            structured.return_value.invoke.return_value = EvidenceReview(verdicts=[
                {"id": 1, "supported": True}, {"id": 2, "supported": True}, {"id": 3, "supported": False}
            ])
            self.assertEqual(review_claims(answers, sources, None), [True, False])
            self.assertFalse(structured.call_args.kwargs["public"])
            prompt = structured.return_value.invoke.call_args.args[0]
            payload = json.loads(prompt.to_messages()[-1].content)
            self.assertEqual(payload["sources"], {"2": sources[2]})
            self.assertEqual(payload["claims"][2]["evidence"], [])
            for ids in ((), (1, 2), (1, 2, 2), (2, 1, 3)):
                structured.return_value.invoke.return_value = EvidenceReview(
                    verdicts=[{"id": i, "supported": True} for i in ids])
                self.assertEqual(review_claims(answers, sources, None), [False, False])

    def test_rejects_missing_and_zero_source_references(self) -> None:
        for answer, count in (("Câu trả lời [0]", 3), ("Câu trả lời [4]", 3),
                              ("Câu trả lời [1, 9]", 3), ("Câu trả lời [1]", 0)):
            with self.subTest(answer=answer, count=count):
                with self.assertRaisesRegex(ValueError, "invalid citation"):
                    cited_source_indices(answer, count)


if __name__ == "__main__":
    unittest.main()
