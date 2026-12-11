import unittest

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

    def test_rejects_missing_and_zero_source_references(self) -> None:
        for answer, count in (("Câu trả lời [0]", 3), ("Câu trả lời [4]", 3),
                              ("Câu trả lời [1, 9]", 3), ("Câu trả lời [1]", 0)):
            with self.subTest(answer=answer, count=count):
                with self.assertRaisesRegex(ValueError, "invalid citation"):
                    cited_source_indices(answer, count)


if __name__ == "__main__":
    unittest.main()
