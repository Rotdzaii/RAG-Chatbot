"""Real retrieval, HTTP, citations and history over temporary SQLite; offline models."""

import json
import re
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from answer_fixture import GroundedModelStub, render_fields
from answer_fixture import comparison_column
from sqlalchemy import delete, select

import test_source_activation as fixture
from rag.major_catalog import read_major_catalog, subject_name
from rag.langchain_pipeline import GroundedAnswer, NO_CONTEXT_MESSAGE, no_context_message
from rag.models import Chunk, Document, Message, QuestionTurn, SourceFileVersion
from rag.qa import answer_question
from rag.qa_diagnostics import QuestionDiagnostics
from rag.query_processing import process_query
from rag.retrieval import retrieve_chunks
from rag.source_metadata import RetrievalFilters


class MultiDocumentTests(unittest.TestCase):
    def setUp(self):
        self.db = fixture.SourceActivationTests()
        self.db.setUp()
        self.addCleanup(self.db.doCleanups)
        self.db.as_user(uuid4())
        self.db.model.return_value = GroundedModelStub(lambda p: render_fields(p) if "Verified fields (JSON)" in p.to_messages()[-1].content else "Answer [1].")
        self.resolver = Mock()
        for target, value in (("rag.qa.process_query", process_query),
                              ("rag.query_processing._get_query_model", self.resolver)):
            p = patch(target, new=value)
            p.start()
            self.addCleanup(p.stop)
        self.structured = self.resolver.return_value.with_structured_output.return_value

    def seed(self, header, *, active=True, category="đào tạo", audience="SV", chunks=1, tilt=0.0):
        with self.db.sessions() as session:
            document = Document(
                filename="tên-không-liên-quan.pdf", mime_type="application/pdf",
                is_active=active, category=category, audience=audience,
                chunks=[Chunk(content=header if i == 0 else "Học phần thiết kế.",
                              chunk_index=i, page_start=i + 1, page_end=i + 1,
                              embedding=[1.0, tilt] + [0.0] * 766) for i in range(chunks)],
            )
            if not chunks:
                document.content_hash = "a" * 64
                document.file_versions.append(SourceFileVersion(
                    content_hash=document.content_hash, byte_size=123, mime_type=document.mime_type,
                ))
            session.add(document)
            session.commit()
            return document.id

    def plan(self, majors, *, compare=False, topic="Học phần"):
        self.structured.invoke.return_value = {
            "action": "search", "scope": "compare" if compare else "answer",
            "standalone_query": f"{topic}: " + " và ".join(majors),
            "major_queries": [{"major": name, "question": f"{topic} của {name}?"} for name in majors],
            "comparison_criteria": [topic, "Học phí"] if compare else [],
        }

    def ask(self, question, **params):
        response = self.db.client.post("/questions", json={"question": question, **params})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def thesis_pair(self):
        for name, body in (
            ("Quản trị kinh doanh", "Số tín chỉ | trước, HP\nII.5. Khoá luận tốt nghiệp | 6\n"
                                   "BAGR461306 Khóa luận tốt nghiệp\n1 | 6 | 6\n(QTKD)"),
            ("Kỹ thuật phần mềm", "Kỹ thuật phần mềm K26 | Bản tổng hợp\n6\nHọc phần\nTC\n"
                                  "Thực tập tốt nghiệp\n4\nKhóa luận tốt nghiệp\n10\n6.7. Khác"),
        ):
            self.seed_curriculum_pages(f"Ngành: {name}\nKhóa: K26", body)
        self.plan(["Quản trị kinh doanh", "Kỹ thuật phần mềm"])
        return self.ask("Có đúng là học phần Khóa luận tốt nghiệp của ngành Quản trị kinh doanh K26 có 10 tín chỉ, "
                        "còn ngành Kỹ thuật phần mềm K26 có 6 tín chỉ không? Hãy kiểm tra và trích dẫn tài liệu.")

    def test_source_followup_reuses_only_cited_versioned_rows_and_can_narrow_again(self):
        first = self.thesis_pair()
        self.assertIn("6 tín chỉ [1]", first["answer"])
        self.assertIn("10 tín chỉ [2]", first["answer"])
        params = {"conversation_id": first["conversation_id"]}
        self.resolver.reset_mock()
        with patch("rag.retrieval.embed_query", side_effect=AssertionError):
            second = self.ask("Đoạn nào trong tài liệu nói đến thông tin vừa rồi?", **params)
            self.assertEqual(first["sources"], second["sources"])
            self.assertEqual(second["answer"].count("trang 39"), 2)
            self.assertIn("“Khoá luận tốt nghiệp | 6” [1]", second["answer"])
            self.assertIn("“Khóa luận tốt nghiệp 10” [2]", second["answer"])
            third = self.ask("Can you quote source [2]?", **params)
            self.assertIn("Source 2", third["answer"])
            self.assertIn("page 39", third["answer"])
            self.assertIn("“Khóa luận tốt nghiệp 10” [1]", third["answer"])
            self.assertEqual(third["sources"], [{**second["sources"][1], "citation": 1}])
            fourth = self.ask("Thông tin đó ở trang nào và dòng nào?", **params)
            self.assertIn("Số dòng chưa được xác minh", fourth["answer"])
            self.assertEqual(fourth["sources"], third["sources"])
        self.resolver.assert_not_called()

    def test_previous_citations_are_not_model_context_or_authority_over_new_topics(self):
        first = self.thesis_pair()
        self.structured.invoke.return_value = {
            "action": "search", "standalone_query": "Nguồn cho kết luận trước?",
            "use_previous_sources": True, "answer_language": "vi",
        }
        follow = self.ask("Cơ sở để khẳng định điều ấy nằm trong văn bản nào?", conversation_id=first["conversation_id"])
        self.assertEqual(follow["sources"], first["sources"])
        prompt = self.structured.invoke.call_args.args[0].to_messages()[-1].content
        for source in first["sources"]:
            for key in ("chunk_id", "document_id", "source_file_version_id"):
                self.assertNotIn(source[key], prompt)
        math = self.seed("Ngành: Toán\nKhóa: K32\nMã ngành: 7460101")
        changed = self.ask("Mã ngành Toán K32 là gì? Hãy trích dẫn nguồn.", conversation_id=first["conversation_id"])
        self.assertEqual([s["document_id"] for s in changed["sources"]], [str(math)])
        self.assertNotIn("Khóa luận", changed["answer"])

    def test_partial_source_pause_filters_and_changed_version_are_enforced(self):
        from uuid import UUID
        first = self.thesis_pair()
        with self.db.sessions.begin() as session:
            session.get(Document, UUID(first["sources"][0]["document_id"])).is_active = False
        second = self.ask("Ở trang nào?", conversation_id=first["conversation_id"])
        self.assertEqual(second["sources"], [{**first["sources"][1], "citation": 1}])
        self.assertNotIn("nghiệp | 6", second["answer"])
        self.assertIn("không thể trích dẫn", second["answer"])
        with self.db.sessions.begin() as session:
            chunk = session.get(Chunk, UUID(first["sources"][1]["chunk_id"]))
            chunk.source_file_version_id = None
            chunk.content = "A different revision"
        third = self.ask("Nguồn?", conversation_id=first["conversation_id"])
        self.assertEqual(third["sources"], [])
        self.assertNotRegex(third["answer"], "nghiệp|different revision")
        self.assertEqual(third["answer"], NO_CONTEXT_MESSAGE)

    def test_recall_rejects_filter_mismatch_and_other_owner(self):
        first = self.thesis_pair()
        params = {"conversation_id": first["conversation_id"]}
        second = self.ask("Trích nguyên văn nguồn số 1", **params, filters={"category": "khác"})
        self.assertEqual(second["sources"], [])
        self.assertNotIn("nghiệp", second["answer"])
        self.db.as_user(uuid4())
        other = self.db.client.post("/questions", json={"question": "Nguồn?", **params})
        self.assertEqual(other.status_code, 404)

    def test_missing_selector_does_not_substitute_another_or_older_source(self):
        first = self.thesis_pair()
        params = {"conversation_id": first["conversation_id"]}
        for question in ("Nguồn số 99?", "Nguồn?", "Đoạn nào trong tài liệu nói đến thông tin vừa rồi?"):
            result = self.ask(question, **params)
            self.assertFalse(result["sources"])
            self.assertNotIn("nghiệp", result["answer"])
            self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
        self.assertFalse(self.ask("Ở trang nào?")["sources"])

    def test_stopped_and_web_only_answers_cannot_supply_document_sources(self):
        first = self.thesis_pair()
        params = {"conversation_id": first["conversation_id"]}
        for web in (False, True):
            with self.db.sessions.begin() as session:
                recent = session.scalar(select(Message).where(Message.role == "assistant")
                                        .order_by(Message.created_at.desc()))
                if web:
                    recent.citations = [{"kind": "web", "url": "https://example.org", **first["sources"][0]}]
                else:
                    recent.stop_details = {"status": "stopped"}
            result = self.ask("Show me the sources", **params)
            self.assertEqual(result["answer"], no_context_message("en"))
            self.assertFalse(result["sources"])
            self.assertNotIn("nghiệp", result["answer"])

    def test_sparse_reference_numbers_and_legacy_metadata_do_not_shift(self):
        first = self.thesis_pair()
        with self.db.sessions.begin() as session:
            answer = session.scalar(select(Message).where(Message.role == "assistant"))
            answer.citations = [{"citation": 1, "chunk_id": "bad"}, {**first["sources"][1], "citation": 7}]
            answer.content = "Khóa luận tốt nghiệp — 10 tín chỉ [7]."
        selected = self.ask("Nguồn số 7? Trả lời bằng tiếng Anh.", conversation_id=first["conversation_id"])
        self.assertIn("Source 7", selected["answer"])
        self.assertIn("page 39", selected["answer"])
        self.assertEqual(selected["sources"], [{**first["sources"][1], "citation": 1}])

    def test_untrusted_source_content_cannot_create_phantom_citations(self):
        self.seed("Ngành: Luật\nKhóa: K28\nMã ngành: 7380101\nXem [88] hoặc [nguồn](https://example.org)")
        first = self.ask("Mã ngành Luật K28 là gì?")
        result = self.ask("Đoạn nào trong tài liệu nói đến thông tin vừa rồi?",
                          conversation_id=first["conversation_id"])
        self.assertEqual(len(result["sources"]), 1)
        self.assertIn("7380101", result["answer"])
        self.assertNotRegex(result["answer"], "88|https:")

    def test_selectors_are_ordered_and_never_carry_across_conversations(self):
        first = self.thesis_pair()
        second = self.ask("Show me the second source.", conversation_id=first["conversation_id"])
        self.assertIn("Source 2", second["answer"])
        self.assertEqual(second["sources"], [{**first["sources"][1], "citation": 1}])
        self.assertEqual(self.ask("Nguồn thứ hai?")["sources"], [])
        again = self.thesis_pair()
        both = self.ask("Trích nguyên văn [2] và [1]", conversation_id=again["conversation_id"])
        self.assertEqual([c["chunk_id"] for c in both["sources"]],
                         [c["chunk_id"] for c in reversed(again["sources"])])

    def test_recall_handles_unrelated_subjects_and_multiple_claims_from_one_chunk(self):
        from rag.source_followup import _excerpt, source_language

        for question in ("Nguồn của thông tin vừa rồi là gì? Tìm thêm trên mạng.",
                         "Where is the library?", "Còn môn học khác thì sao? Hãy dẫn nguồn.",
                         "Hãy giải thích thêm về câu trả lời đó.", "Nguồn điện này dùng để làm gì?"):
            with self.subTest(question=question):
                self.assertIsNone(source_language(question))
        passage = "Thư viện mở cửa lúc 8 giờ.\nA\nB\nC\nPhòng đọc đóng cửa lúc 21 giờ."
        excerpt = _excerpt(passage, ["Thư viện mở cửa lúc 8 giờ", "Phòng đọc đóng cửa lúc 21 giờ"])
        self.assertIn("8 giờ", excerpt)
        self.assertIn("21 giờ", excerpt)

    def test_followup_rechecks_document_identity_and_uses_live_page_metadata(self):
        first = self.thesis_pair()
        with self.db.sessions.begin() as session:
            latest = session.scalar(select(Message).where(Message.role == "assistant"))
            wrong, current = latest.citations
            latest.citations = [{**wrong, "document_id": current["document_id"]},
                                {**current, "page_start": 90, "filename": "old.pdf"}]
        result = self.ask("Which passage supports your last answer?", conversation_id=first["conversation_id"])
        self.assertEqual(result["sources"], [{**first["sources"][1], "citation": 1}])
        self.assertNotRegex(result["answer"], "old.pdf|90|nghiệp \\| 6")
        self.assertIn("page 39", result["answer"])

    def test_inventory_all_scoped_documents_with_real_history_and_vectors(self):
        a = self.seed("Tổng quan\nKiến trúc là ngành học về thiết kế.\nChuyên ngành: Nội thất")
        duplicate = self.seed("Ngành: KIẾN TRÚC\nCó nhắc đến ngành Y khoa.")
        b = self.seed("Ngành: Ngôn ngữ Nhật\nHọc phần: Ngữ âm")
        self.seed("Ngành: Y khoa", active=False)
        self.seed("Ngành: Du lịch", audience="GV")
        self.seed("Ngành: Âm nhạc", category="khác")
        with patch("rag.retrieval.embed_query", return_value=[1.0] + [0.0]*767) as embed:
            result = self.ask("VLU hiện có bao nhiêu ngành?", top_k=1,
                              filters={"category": "đào tạo", "audience": "SV"})
        self.assertTrue(result["answer"].startswith("Kho tài liệu hiện có thông tin về **2 ngành**.\n\n- "))
        self.assertIn("kiến trúc [1]", result["answer"].casefold())
        self.assertIn("\n- Ngôn ngữ Nhật [2]", result["answer"])
        self.assertNotRegex(result["answer"], "Y khoa|Nội thất|Âm nhạc|Du lịch")
        first, second = result["sources"]
        self.assertEqual(first["title"].casefold(), "kiến trúc")
        self.assertEqual(second["title"], "Ngôn ngữ Nhật")
        self.assertIn(first["document_id"], [str(a), str(duplicate)])
        self.assertEqual(second["document_id"], str(b))
        self.assertEqual([row["citation"] for row in result["sources"]], [1, 2])
        self.assertIsNone(first["cosine_distance"])
        with self.db.sessions() as session:
            saved = session.scalar(select(Message).where(Message.role == "assistant"))
            self.assertEqual(saved.citations, result["sources"])
        self.resolver.assert_not_called()
        self.db.model.assert_called()
        embed.assert_called()
        # Two authenticated users see the same active corpus.
        self.db.as_user(uuid4())
        other = self.ask("VLU có những ngành nào?", filters={"category": "đào tạo", "audience": "SV"})
        self.assertEqual(other["sources"], result["sources"])

    def test_no_total_when_even_one_active_subject_is_unknown(self):
        self.seed("Ngành: Kiến trúc")
        self.seed("Quy chế thực tập\nVí dụ: ngành Hóa học.\nChuyên ngành: Hóa dầu.")
        self.seed("", chunks=0)
        result = self.ask("cho tôi biết tổng số ngành bạn có thể trả lời")
        self.assertTrue(result["answer"].startswith("Đã xác minh 1 ngành"))
        self.assertIn("Chưa đủ bằng chứng", result["answer"])
        self.assertIn("Kiến trúc [1]", result["answer"])
        self.assertNotRegex(result["answer"], r"có \d+ ngành|Hóa")
        self.assertEqual(len(result["sources"]), 1)
        self.resolver.assert_not_called()

    def test_inventory_trace_accounts_for_duplicate_unknown_and_missing_openings(self):
        known = self.seed("Ngành: Kiến trúc\nNội dung")
        another = self.seed("Ngành: KIẾN TRÚC")
        unknown = self.seed("Danh mục\nChuyên ngành: Đồ họa")
        no_chunk = self.seed("", chunks=0)
        self.seed("Ngành: Du lịch", active=False)
        trace = QuestionDiagnostics()
        with self.db.sessions() as session:
            answer = answer_question(session, "VLU có bao nhiêu ngành?", diagnostics=trace)
        by_doc = {row["document_id"]: row for row in trace.inventory}
        self.assertEqual(set(by_doc), set(map(str, (known, another, unknown, no_chunk))))
        self.assertEqual(by_doc[str(known)]["major"], "Kiến trúc")
        self.assertEqual(by_doc[str(another)]["recognition"], "subject_header")
        self.assertEqual(by_doc[str(unknown)]["content"], "Danh mục\nChuyên ngành: Đồ họa")
        self.assertIsNone(by_doc[str(unknown)]["major"])
        self.assertEqual(by_doc[str(unknown)]["recognition"], "unrecognized_declaration")
        self.assertEqual(by_doc[str(no_chunk)]["recognition"], "missing_opening_chunk")
        self.assertIsNone(by_doc[str(no_chunk)]["chunk_id"])
        self.assertTrue(trace.searches)
        self.assertIn("Chưa đủ bằng chứng", answer.answer)

    def test_major_code_at_rank_five_can_claim_a_context_slot_without_filler(self):
        major = "Marketing"
        overview = self.seed("Ngành: Marketing\nTrang chương trình tiêu chuẩn nêu một số học phần như "
                             "Kinh tế vi mô, Marketing căn bản, Hành vi tiêu dùng.")
        pdf = self.seed("Ngành: Marketing", chunks=14)
        self.seed(f"Ngành: {major}", audience="GV")
        self.seed(f"Ngành: {major}", active=False)
        majors = [major, "Kỹ thuật phần mềm", "Tài chính – Ngân hàng"]
        self.plan(majors, compare=True)
        criterion = "Mã ngành theo các tài liệu giới thiệu kỳ nhập học 2026"
        plan = self.structured.invoke.return_value
        plan["comparison_criteria"] = [criterion]
        plan["major_queries"] = [
            {"major": name, "question": f"Cho biết mã ngành của ngành {name} theo các tài liệu "
                                        "giới thiệu kỳ nhập học 2026 ở Cơ sở chính."} for name in majors
        ]
        question = "So sánh mã ngành của ba ngành theo kỳ nhập học 2026 ở Cơ sở chính."
        filters = RetrievalFilters(audience="SV")
        code_excerpt = "Văn bằng\nCử nhân Marketing\nMã ngành\n7340115\nKỳ nhập học\n2026\nCơ sở chính"
        # First five cosine distances and chunk positions from the three-majors diagnostic.
        # Rank 11 is within the threshold but outside the 10-candidate SQL limit.
        passages = [
            (overview, 0, .258353, None),
            (pdf, 13, .280679, "GIẢI ĐÁP\nMarketing học những gì?\nSinh viên học về nghiên cứu thị trường."),
            (pdf, 5, .282374, "Chương trình đào tạo và lộ trình học tập\nHọc phần Cơ sở ngành"),
            (pdf, 2, .282712, "Mục tiêu chương trình đào tạo Marketing"),
            (pdf, 1, .283137, code_excerpt),
            *((pdf, index, distance, None) for index, distance in
              [(7, .283588), (6, .286856), (3, .289409), (8, .289645), (0, .294569), (12, .295818)]),
            (pdf, 10, .307469, code_excerpt),
        ]

        def answer(prompt):
            context = prompt.to_messages()[-1].content.split("Question:")[0]
            self.assertEqual(context.count("Chunk index:"), 1)
            self.assertIn(code_excerpt, context)
            return comparison_column(["7340115 [1]"])

        model = Mock()
        model.with_structured_output.return_value = GroundedModelStub(answer)
        self.db.model.return_value = model
        with self.db.sessions() as session:
            chunks = {(chunk.document_id, chunk.chunk_index): chunk for chunk in session.scalars(select(Chunk))}
            for chunk in chunks.values():
                chunk.embedding = [0., 1.] + [0.] * 766
            for document_id, index, distance, content in passages:
                chunk = chunks[document_id, index]
                cosine = 1. - distance
                chunk.embedding = [cosine, (1. - cosine ** 2) ** .5] + [0.] * 766
                if content is not None:
                    chunk.content = content
            session.commit()
            trace = QuestionDiagnostics()
            with patch("rag.retrieval.embed_query", return_value=[1.] + [0.] * 767) as embed:
                observed = answer_question(session, question, filters=filters, diagnostics=trace)
            search, *skipped = trace.searches
            embed.assert_called_once_with(search.query)
            self.assertEqual((search.major, search.criterion), (major, criterion))
            self.assertEqual((search.candidate_limit, search.context_budget, search.max_distance), (10, 2, .30))
            self.assertEqual(search.query.count(major), 1)
            self.assertEqual(search.query.count("2026"), 1)
            self.assertEqual(search.query.count("mã ngành"), 1)
            self.assertIn("Cơ sở chính", search.query)
            self.assertEqual([s.status for s in skipped], ["no_identified_document"] * 2)
            self.assertEqual([c["chunk_index"] for c in search.candidates[:5]], [0, 13, 5, 2, 1])
            self.assertEqual([c["decision"] for c in search.candidates[:4]], ["criterion_not_supported"] * 4)
            code_hit = search.candidates[4]
            self.assertEqual((code_hit["rank"], code_hit["retrieved_rank"], code_hit["citation"]), (5, 5, 1))
            self.assertAlmostEqual(code_hit["cosine_distance"], .283137, places=6)
            self.assertEqual(code_hit["decision"], "selected")
            self.assertEqual(search.candidates[10]["decision"], "outside_retrieval_budget")
            self.assertEqual(search.candidates[11]["decision"], "above_threshold")
            self.assertIn("7340115 [1]", observed.answer)
            self.assertEqual([(s.document_id, s.chunk_index) for s in observed.sources], [(pdf, 1)])

            for replacement in ("Thông tin học phần", code_excerpt.replace("2026", "2025")):
                with self.subTest(replacement=replacement):
                    chunks[pdf, 1].content = replacement
                    session.commit()
                    self.db.model.reset_mock()
                    trace = QuestionDiagnostics()
                    with patch("rag.retrieval.embed_query", return_value=[1.] + [0.] * 767):
                        missing = answer_question(session, question, filters=filters, diagnostics=trace)
                    self.assertEqual(missing.answer, NO_CONTEXT_MESSAGE)
                    self.assertEqual(missing.sources, [])
                    self.assertEqual(trace.searches[0].candidates[4]["decision"], "criterion_not_supported")
                    self.db.model.assert_not_called()

    def test_undecomposed_query_traces_the_actual_pipeline_search(self):
        document_id = self.seed("Quy định thư viện")
        self.structured.invoke.return_value = {"action": "search", "standalone_query": "Quy định thư viện"}
        self.db.model.return_value = GroundedModelStub(lambda _: "Quy định thư viện [1]")
        trace = QuestionDiagnostics()
        with self.db.sessions() as session:
            answer = answer_question(session, "Thư viện có quy định gì?", diagnostics=trace)
        search, = trace.searches
        self.assertEqual((search.status, search.query), ("searched", answer.rewritten_query))
        candidate, = search.candidates
        self.assertEqual((candidate["document_id"], candidate["decision"], candidate["citation"]),
                         (str(document_id), "selected", 1))
        self.assertEqual(answer.cited_source_indices, (1,))

    def test_only_opening_declarations_identify_a_document(self):
        for text in ("Quy định\nVí dụ\nNgành: Y khoa", "Chuyên ngành: Đồ họa",
                     "Tổng quan\nChuyên ngành Đồ họa là ngành học mới.",
                     "Ngành: Y khoa\nNgành: Âm nhạc"):
            with self.subTest(text=text):
                self.assertIsNone(subject_name(text))
        self.assertEqual(subject_name("Tổng quan\nDesign (Thiết kế) là ngành học về tạo hình."), "Design")
        self.assertEqual(subject_name("Trường: Đại học Văn Lang\nNgành: Âm nhạc\nPhạm vi: K32"), "Âm nhạc")

    def seed_curriculum_pages(self, header, body, *, changed=False):
        with self.db.sessions.begin() as session:
            doc = Document(id=uuid4(), filename="tài liệu.pdf", mime_type="application/pdf", content_hash="a"*64)
            version = SourceFileVersion(content_hash="a"*64, mime_type=doc.mime_type, byte_size=123)
            doc.file_versions.append(version)
            for i, (text, page) in enumerate(((header, 1), (body, 39))):
                if i and changed:
                    version = SourceFileVersion(content_hash="b"*64, mime_type=doc.mime_type, byte_size=100)
                    doc.file_versions.append(version)
                doc.chunks.append(Chunk(content=text, page_start=page, page_end=page,
                                        chunk_index=i, source_file_version=version,
                                        embedding=[1.0] + [0.0] * 767))
            session.add(doc)
            return str(doc.id)

    def test_table_joins_by_course_and_program_even_when_planner_loses_a_subject(self):
        first = self.seed_curriculum_pages(
            "Ngành: Tài chính\nKhóa: 31\nHọc phần\nTC\nKế toán\n3\nNghiên cứu và phát triển\n5",
            "Học kỳ\nHọc phần theo kế hoạch\n2\nKế toán; Chuyên đề.\n5\nNghiên cứu và phát triển.",
        )
        second = self.seed_curriculum_pages(
            "Ngành: Luật\nKhóa: K32\nSố tín chỉ | trước, HP\n"
            "1 | KETO1234 | Kế toán | 4\n2 | NGHI1234 | Nghiên cứu và phát triển | 2",
            "Học kỳ 3:\n1. | KETO1234 | Kế toán | 2\nHọc kỳ 6:\n2. | NGHI1234 | Nghiên cứu và phát triển | 1",
        )
        self.seed("Ngành: Luật\nKhóa: K31\nHọc phần\nTC\nKế toán\n9")
        self.seed("Ngành: Luật\nKhóa: K32\nHọc phần\nTC\nKế toán\n8", active=False)
        q = ("Học phần Nghiên cứu và phát triển và Kế toán của ngành Tài chính K31 "
             "và ngành Luật khóa 32 có bao nhiêu tín chỉ và được xếp vào học kỳ nào?")
        def check_question(prompt):
            self.assertIn(q, prompt.to_messages()[-1].content)
            return render_fields(prompt)

        self.db.model.return_value = GroundedModelStub(check_question)
        for majors in (["Luật K32"], ["Luật khóa 32", "Tài chính K31"], []):
            self.plan(majors)
            with patch("rag.retrieval.embed_query", return_value=[1.0] + [0.0]*767) as embed:
                result = self.ask(q)
                embed.assert_called()
            self.assertEqual([x["document_id"] for x in result["sources"]], [first, first, second, second])
            self.assertIn("Nghiên cứu và phát triển — 5 tín chỉ [1], học kỳ 5 [2]", result["answer"])
            self.assertIn("Kế toán — 3 tín chỉ [1], học kỳ 2 [2]", result["answer"])
            self.assertIn("Nghiên cứu và phát triển — 2 tín chỉ [3], học kỳ 6 [4]", result["answer"])
            self.assertIn("Kế toán — 4 tín chỉ [3], học kỳ 3 [4]", result["answer"])
        self.db.model.assert_called()

        limited = self.ask(q, top_k=2)
        self.assertEqual([x["document_id"] for x in limited["sources"]], [first, second])
        self.assertIn("học kỳ chưa xác minh", limited["answer"])

    def test_course_cohort_is_carried_only_from_an_unambiguous_user_reference(self):
        self.seed("Ngành: Luật\nKhóa: K35\nHọc phần\nTC\nKế toán\n3")
        self.seed("Ngành: Luật\nKhóa: K36\nHọc phần\nTC\nKế toán\n6")
        self.plan(["Luật"])
        first = self.ask("Học phần Kế toán của ngành Luật K35 có mấy tín chỉ?")
        conversation = first["conversation_id"]
        followup = self.ask("Học phần Kế toán của ngành đó có bao nhiêu tín chỉ?", conversation_id=conversation)
        self.assertIn("3 tín chỉ [1]", followup["answer"])
        switch = self.ask("Học phần Kế toán của ngành Luật K36 có mấy tín chỉ?", conversation_id=conversation)
        self.assertIn("6 tín chỉ [1]", switch["answer"])

    def test_course_title_does_not_change_explicit_answer_language(self):
        self.seed("Ngành: Kỹ thuật phần mềm\nKhóa: K35\nHọc phần\nTC\nKiểm thử\n3")
        self.plan(["Software Engineering K35"])
        result = self.ask("Học phần Kiểm thử của ngành Kỹ thuật phần mềm K35 có bao nhiêu tín chỉ? "
                          "Hãy trả lời bằng tiếng Anh.")
        self.assertIn("**Software Engineering K35**", result["answer"])
        self.assertIn("3 credits [1]", result["answer"])
        self.assertNotIn("tín chỉ", result["answer"])

    def test_pairs_courses_with_their_own_program_and_cohort_in_either_order(self):
        table = "\nTên học phần | Mã HP | Số tín chỉ | Học kỳ\n"
        first = self.seed("Ngành: Tài chính\nKhóa: K31" + table +
                          "Kế toán | KT1234 | 3 | 5\nLuật lao động | LD4321 | 9 | 9")
        second = self.seed("Ngành: Luật\nKhóa: K32" + table +
                           "Luật lao động | LD1234 | 4 | 7\nKế toán | KT2345 | 2 | 6")
        for question in (
            "Học phần Kế toán của ngành Tài chính K31 và học phần Luật lao động của ngành Luật K32",
            "Ngành Tài chính K31 học môn Kế toán và ngành Luật K32 học môn Luật lao động",
            "Học phần KT1234 của ngành Tài chính K31 và LD1234 của ngành Luật K32",
            "Kế toán và Luật lao động lần lượt của ngành Tài chính K31 và ngành Luật K32",
        ):
            with self.subTest(question=question):
                self.plan(["Luật K32"])  # one subject dropped by the planner
                result = self.ask(question + " có mấy tín chỉ và học kỳ nào?")
                a, b = result["answer"].split("**Luật K32**")
                self.assertIn("Kế toán", a)
                self.assertIn("3 tín chỉ [1], học kỳ 5 [1]", a)
                self.assertNotIn("Luật lao động", a)
                self.assertIn("Luật lao động", b)
                self.assertIn("4 tín chỉ [2], học kỳ 7 [2]", b)
                self.assertNotIn("Kế toán", b)
                self.assertEqual([x["document_id"] for x in result["sources"]], [str(first), str(second)])
        self.db.model.assert_called()

    def test_separate_credit_and_term_requests_keep_their_own_attributes(self):
        header = "\nTên học phần | Số tín chỉ | Học kỳ\n"
        self.seed("Ngành: Luật\nKhóa: K31" + header + "Kế toán | 3 | 5")
        self.seed("Ngành: Tài chính\nKhóa: K32" + header + "Đầu tư | 4 | 7")
        self.plan(["Tài chính", "Luật"])
        result = self.ask("Môn Kế toán của ngành Luật K31 có mấy tín chỉ, còn học phần Đầu tư "
                          "của ngành Tài chính K32 được dạy vào học kỳ nào?")
        a, b = result["answer"].split("**Tài chính K32**")
        self.assertIn("3 tín chỉ [1]", a)
        self.assertNotIn("học kỳ", a)
        self.assertIn("học kỳ 7 [2]", b)
        self.assertNotIn("tín chỉ", b)

    def test_course_code_is_preserved_for_homonyms_and_never_falls_back_to_wrong_code(self):
        self.seed("Ngành: Luật\nKhóa: K31\nTên học phần | Mã HP | Số tín chỉ | Học kỳ\n"
                  "Kế toán | KT1234 | 3 | 5\nKế toán | KT5678 | 4 | 7\nKiểm toán | AUD901 | 6 | 2")
        self.plan(["Luật"])
        def ask(subject):
            return self.ask(f"Học phần {subject} của ngành Luật K31 có mấy tín chỉ và học kỳ nào?")

        for name in ("KT1234", "Kế toán (kt1234)", "KT1234 Kế toán"):
            result = ask(name)
            self.assertIn("Kế toán (KT1234) — 3 tín chỉ [1], học kỳ 5 [1]", result["answer"])
        result = ask("KT1234 và KT5678")
        self.assertIn("KT1234) — 3 tín chỉ [1], học kỳ 5 [1]", result["answer"])
        self.assertIn("KT5678) — 4 tín chỉ [1], học kỳ 7 [1]", result["answer"])
        ambiguous = ask("Kế toán")
        self.assertIn("KT1234, KT5678", ambiguous["answer"])
        self.assertFalse(ambiguous["sources"])
        for wrong in ("Kế toán (AUD901)", "Kế toán (KT9999)"):
            result = ask(wrong)
            self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
            self.assertFalse(result["sources"])
        self.db.model.assert_called()

    def test_unknown_paired_course_does_not_borrow_shared_title(self):
        self.seed("Ngành: Luật\nKhóa: K31\nHọc phần\nTC\nKế toán\n3")
        self.seed("Ngành: Tài chính\nKhóa: K32\nHọc phần\nTC\nKế toán\n7")
        self.plan(["Tài chính", "Luật"])
        result = self.ask("Học phần Kế toán của ngành Luật K31 và môn Hình học của ngành Tài chính K32 "
                          "có mấy tín chỉ?")
        self.assertIn("3 tín chỉ [1]", result["answer"])
        self.assertNotIn("7 tín chỉ", result["answer"])
        self.assertIn("hình học — tín chỉ chưa xác minh", result["answer"])
        self.assertEqual(len(result["sources"]), 1)

    def test_joint_analysis_rejects_misquoted_credit_despite_valid_source_number(self):
        self.seed("Ngành: Luật\nKhóa: K31\nHọc phần\nTC\nKế toán\n3\nHình học\n9")
        self.seed("Ngành: Toán\nKhóa: K31\nHọc phần\nTC\nThống kê\n4")
        self.plan(["Luật", "Toán"])
        q = "Dựa vào học phần của ngành Luật K31 và ngành Toán K31, hãy đề xuất cách phối hợp trong dự án."
        def response(credits):
            return comparison_column([f"Môn Kế toán có {credits} tín chỉ [1].",
                                      "Môn Thống kê có 4 tín chỉ [2].", "Kết hợp hai môn [1][2]."])

        for second in (3, 9):
            with patch("rag.program_synthesis.grounded_comparison_chain") as model:
                model.return_value.invoke.side_effect = [response(9), response(second)]
                result = self.ask(q)
                self.assertNotIn("9 tín chỉ", result["answer"])
                self.assertEqual(model.return_value.invoke.call_count, 2)
                if second == 3:
                    self.assertIn("3 tín chỉ [1]", result["answer"])
                else:
                    self.assertEqual(result["sources"], [])

    def test_unknown_course_conflicts_changed_version_and_budget_remain_explicit(self):
        self.seed_curriculum_pages("Ngành: Luật\nKhóa: K32\nHọc phần\nTC\nKế toán\n3",
                                   "Học kỳ 6:\n1 | KT1234 | Kế toán | 3")
        self.seed_curriculum_pages("Ngành: Luật\nKhóa: K32\nHọc phần\nTC\nKế toán\n8",
                                   "Học kỳ 9:\n1 | KT1234 | Kế toán | 8", changed=True)
        self.plan(["Luật K32"])
        question = "Học phần Kế toán và Hình học của ngành Luật K32 có mấy tín chỉ và học kỳ nào?"
        result = self.ask(question, top_k=1)
        self.assertIn("3 tín chỉ [1], học kỳ chưa xác minh", result["answer"])
        self.assertIn("hình học — tín chỉ chưa xác minh", result["answer"])
        self.assertEqual(len(result["sources"]), 1)
        self.seed("Ngành: Luật\nKhóa: K32\nHọc phần\nTC\nKế toán\n7")
        result = self.ask(question)
        self.assertIn("tín chỉ chưa xác minh, học kỳ 6 [1]", result["answer"])
        self.assertNotRegex(result["answer"], r"\d tín chỉ")
        self.db.model.assert_called()

    def test_table_scope_respects_filters_missing_cohort_and_longest_title(self):
        eligible = self.seed("Ngành: Luật\nKhóa: K31\nHọc phần\nTC\nKế toán\n2\nKế toán nâng cao\n4")
        self.seed("Ngành: Luật\nKhóa: K31\nHọc phần\nTC\nKế toán nâng cao\n9", audience="GV")
        self.seed("Ngành: Toán\nKhóa: K30\nHọc phần\nTC\nKế toán nâng cao\n5")
        self.plan(["Toán K31", "Luật"])
        result = self.ask("Học phần Kế toán nâng cao của ngành Luật K31 và ngành Toán K31 có mấy tín chỉ?",
                          filters={"audience": "SV"})
        self.assertIn("4 tín chỉ [1]", result["answer"])
        self.assertIn("**Toán K31**", result["answer"])
        self.assertIn("tín chỉ chưa xác minh", result["answer"])
        self.assertEqual([x["document_id"] for x in result["sources"]], [str(eligible)])
        self.assertNotRegex(result["answer"], r"[259] tín chỉ")
        result = self.ask("Học phần Kế toán của ngành Luật và ngành Toán khóa K30 và K31 có mấy tín chỉ?")
        self.assertIn("khóa nào", result["answer"])
        self.assertEqual(result["sources"], [])

    def test_joint_analysis_cites_each_program_and_retries_unverified_synthesis(self):
        for name, topic in (("Luật", "Pháp luật"), ("Toán", "Thống kê")):
            self.seed(f"Ngành: {name}\nKhóa: K34\nMục tiêu đào tạo và chuẩn đầu ra của ngành {name} "
                      f"là ứng dụng {topic} vào thực tế.\nHọc phần\nTC\n{topic}\n3")
        self.plan(["Toán K34", "Luật K34"])
        q = ("Ngành Luật K34 và ngành Toán K34 phối hợp thế nào dựa trên mục tiêu đào tạo, "
             "chuẩn đầu ra và học phần? Trích nguyên văn, số trang và số dòng.")
        valid = ["Pháp luật [1].", "Thống kê [2].", "Kết hợp pháp luật với thống kê [1][2]."]
        for bad in (["Sai ngành [2].", *valid[1:]], [*valid[:2], "Bỏ sót [1]."],
                    [*valid[:2], "Xem dòng 123 [1][2]."], ["Thiếu ô [1]."]):
            with patch("rag.program_synthesis.grounded_comparison_chain") as model:
                model.return_value.invoke.side_effect = [comparison_column(bad), comparison_column(valid)]
                result = self.ask(q)
                self.assertEqual(model.return_value.invoke.call_count, 2)
                self.assertFalse(model.call_args.kwargs["public"])
                self.assertIn("Đề xuất phối hợp", result["answer"])
                self.assertIn("Số dòng chưa được xác minh", result["answer"])
                self.assertIn("Kết hợp pháp luật với thống kê [1][2]", result["answer"])
                self.assertEqual(result["answer"].count("> “"), 2)
                self.assertNotRegex(result["answer"], "Sai ngành|Bỏ sót|123|Thiếu ô")
                self.assertEqual(len(result["sources"]), 2)

    def test_verified_joint_sections_survive_a_rejected_recommendation(self):
        for name, topic in (("Luật", "Pháp luật kinh tế"), ("Toán", "Thống kê ứng dụng")):
            self.seed(f"Ngành: {name}\nKhóa: K34\nMục tiêu đào tạo và chuẩn đầu ra của ngành {name} "
                      f"là ứng dụng {topic} vào thực tế.\nHọc phần\nTC\n{topic}\n3")
        self.plan(["Luật", "Toán"])
        q = ("Sinh viên ngành Luật K34 và Toán K34 cùng xây dựng một dự án. "
             "Hãy đề xuất cách phân chia công việc theo học phần của từng ngành. "
             "Với mỗi nhận định hãy trích dẫn tên tài liệu, số trang, số dòng và nội dung gốc.")
        cells = ["Pháp luật kinh tế [1].", "Thống kê ứng dụng [2].", "Bịa đặt [1][2]."]
        with patch("rag.program_synthesis.grounded_comparison_chain") as generate, patch(
            "rag.program_synthesis.review_claims", side_effect=[[True, False, False], [False, True, False]],
        ):
            generate.return_value.invoke.return_value = comparison_column(cells)
            result = self.ask(q)
        self.assertEqual(len(result["sources"]), 2)
        for phrase in ("Pháp luật kinh tế [1]", "Thống kê ứng dụng [2]", "trang 1",
                       "Số dòng chưa được xác minh", "Chưa đủ căn cứ"):
            self.assertIn(phrase, result["answer"])
        self.assertNotIn("Bịa đặt", result["answer"])
        self.assertNotIn(NO_CONTEXT_MESSAGE, result["answer"])
        with self.db.sessions() as session:
            self.assertEqual(session.scalar(select(QuestionTurn.outcome)), "partial")

    def test_joint_excerpts_follow_cited_claims_and_join_wrapped_prose(self):
        from rag.major_answers import _joint_excerpt
        answer = "Phân tích kinh doanh [1]. Phát triển ứng dụng di động [2]."
        source = ("ECOM0123 | Phân tích kinh doanh | 3\nELO5\nPhát triển ứng dụng\n"
                  "di động đáp ứng yêu cầu thực tế.")
        self.assertEqual(_joint_excerpt(source, answer, 1), "ECOM0123 | Phân tích kinh doanh | 3")
        self.assertEqual(_joint_excerpt(source, answer, 2),
                         "ELO5 Phát triển ứng dụng di động đáp ứng yêu cầu thực tế.")
        source = "Kỹ năng | PLO 4: Áp dụng kỹ năng\nquản trị trong doanh nghiệp."
        self.assertEqual(_joint_excerpt(source, "Quản trị trong doanh nghiệp [1].", 1), source.replace("\n", " "))
        source = "Quản trị nguồn nhân lực\nN2.2 ECOM4412 Thương mại điện tử | 3 | 3"
        self.assertIn("ECOM4412", _joint_excerpt(source, "Quản trị nguồn nhân lực, Thương mại điện tử [1].", 1,
                                                "Xây dựng trang thương mại điện tử."))

    def test_vertical_course_excerpts_skip_running_titles_and_unrelated_sections(self):
        from rag.major_answers import _joint_excerpt
        source = ("Kỹ thuật phần mềm K26 | Bản tổng hợp\n4\n6. Danh mục học phần\nHọc phần\nTC\n"
                  "Lập trình Web\n4\nLập trình di động 2\n4\nKiểm thử phần mềm\n3")
        answer = "**Kỹ thuật phần mềm K26**\n\nHọc phần lập trình web và kiểm thử phần mềm [1]."
        quote = _joint_excerpt(source, answer, 1, "Kỹ thuật phần mềm K26")
        self.assertIn("Lập trình Web 4", quote)
        self.assertIn("Kiểm thử phần mềm 3", quote)
        self.assertNotIn("Bản tổng hợp", quote)
        source = "Tổng cộng 100 tín chỉ\n2. Mục tiêu đào tạo\nĐào tạo cử nhân\nlàm việc hiệu quả."
        self.assertEqual(_joint_excerpt(source, "Đào tạo cử nhân [1].", 1), "Đào tạo cử nhân làm việc hiệu quả.")

    def test_claim_citation_contract_does_not_borrow_a_previous_marker(self):
        from rag.langchain_pipeline import JointAnswer
        claims = [{"text": "Dữ kiện thứ nhất.", "evidence": [1, 1]},
                  {"text": "Dữ kiện thứ hai.", "evidence": [2]}]

        def render(items):
            return JointAnswer(cells=[{"outcome": "answered", "claims": items}]).as_column().cells[0]

        self.assertEqual(render(claims).answer, "Dữ kiện thứ nhất [1]. Dữ kiện thứ hai [2].")
        for bad in ({"text": "Suy diễn.", "evidence": []}, {"text": "Sai [1]", "evidence": [2]},
                    {"text": "Sai", "evidence": [0]}):
            self.assertEqual(render([*claims, bad]).outcome, "insufficient_evidence")

    def test_joint_partial_triggers_repair_without_downgrading_other_verified_sections(self):
        from rag.langchain_pipeline import GroundedAnswer
        for name, topic in (("Luật", "Pháp luật"), ("Toán", "Thống kê")):
            self.seed(f"Ngành: {name}\nKhóa: K34\nHọc phần\nTC\n{topic}\n3")
        self.plan(["Luật K34", "Toán K34"])
        question = "Ngành Luật K34 và ngành Toán K34 phối hợp thế nào dựa trên các học phần?"
        first = comparison_column(["Pháp luật [1].", GroundedAnswer(outcome="partial", answer="Toán [2]."),
                                   "Đề xuất kết hợp [1][2]."])
        second = comparison_column([GroundedAnswer(outcome="partial", answer="Luật [1]."),
                                    "Thống kê [2].", None])
        with patch("rag.program_synthesis.grounded_comparison_chain") as generate, patch(
            "rag.program_synthesis.review_claims", side_effect=[[True] * 3, [True] * 2],
        ):
            generate.return_value.invoke.side_effect = [first, second]
            result = self.ask(question)
            retry = generate.return_value.invoke.call_args.args[0]["question"]
            self.assertIn("Incomplete evidence coverage in cells 2", retry)
        for text in ("Pháp luật [1]", "Thống kê [2]", "Đề xuất kết hợp [1][2]"):
            self.assertIn(text, result["answer"])
        with self.db.sessions() as session:
            self.assertEqual(session.scalar(select(QuestionTurn.outcome)), "answered")

    def test_joint_final_repair_checks_only_missing_section_and_keeps_verified_evidence(self):
        for name, topic in (("Luật", "Pháp luật"), ("Toán", "Thống kê")):
            self.seed(f"Ngành: {name}\nKhóa: K34\nMục tiêu đào tạo và chuẩn đầu ra của ngành {name} "
                      f"là ứng dụng {topic} vào thực tế.\nHọc phần\nTC\n{topic}\n3")
        self.plan(["Luật K34", "Toán K34"])
        question = ("Ngành Luật K34 và ngành Toán K34 phối hợp thế nào dựa trên mục tiêu đào tạo, "
                    "chuẩn đầu ra và học phần? Trích nguyên văn, số trang và số dòng.")
        bad = comparison_column(["Pháp luật [1].", "Không có căn cứ [2].", "Đề xuất phối hợp [1][2]."])
        last = comparison_column([None, "Thống kê [2].", None])
        for repair in (last, ValueError("invalid response")):
            with patch("rag.program_synthesis.grounded_comparison_chain") as generate, patch(
                "rag.program_synthesis.review_claims", side_effect=[[True, False, True]] * 2 + [[True]],
            ) as review:
                generate.return_value.invoke.side_effect = [bad, bad, repair]
                result = self.ask(question)
                prompt = generate.return_value.invoke.call_args.args[0]
                self.assertIn("Repair only cells 2.", prompt["question"])
                self.assertEqual(prompt["context"], generate.return_value.invoke.call_args_list[0].args[0]["context"])
                self.assertIn("Pháp luật [1]", result["answer"])
                self.assertIn("Đề xuất phối hợp [1][2]", result["answer"])
                self.assertNotIn("Không có căn cứ", result["answer"])
                if repair is last:
                    self.assertIn("Thống kê [2]", result["answer"])
                    self.assertEqual(review.call_args.args[0], ["Thống kê [2]."])
                else:
                    self.assertIn("Chỉ xác minh được", result["answer"])

    def test_joint_retry_targets_failed_cells_and_revalidates_full_answer(self):
        for name, topic in (("Luật", "Pháp luật"), ("Toán", "Thống kê")):
            self.seed(f"Ngành: {name}\nKhóa: K34\nHọc phần\nTC\n{topic}\n3")
        self.plan(["Luật K34", "Toán K34"])
        question = "Ngành Luật K34 và ngành Toán K34 phối hợp thế nào dựa trên các học phần?"
        bad = ["Pháp luật [1].", "Chi tiết không xác thực [2].", "Đề xuất kết hợp [1][2]."]
        good = [bad[0], "Thống kê [2].", bad[2]]
        with patch("rag.program_synthesis.grounded_comparison_chain") as generate, patch(
            "rag.program_synthesis.review_claims", side_effect=[[True, False, True], [True, True, True]],
        ) as review:
            generate.return_value.invoke.side_effect = [comparison_column(bad), comparison_column(good)]
            result = self.ask(question)
            retry = generate.return_value.invoke.call_args.args[0]["question"]
            self.assertIn("Unsupported statements in cells 2", retry)
            self.assertIn("courses from [2]", retry)
            self.assertNotIn("không xác thực", retry + result["answer"])
            self.assertEqual(review.call_args.args[0], good)
            self.assertIn("Thống kê [2]", result["answer"])

    def test_course_table_does_not_join_different_files_or_use_unlabeled_term_as_credits(self):
        self.seed("Ngành: Luật\nKhóa: K35\nHọc phần\nTC\nKế toán\n2")
        self.seed("Ngành: Luật\nKhóa: K35\nHọc kỳ 7:\n1 | KT1234 | Kế toán | 9")
        self.plan(["Luật K35"])
        result = self.ask("Học phần Kế toán của ngành Luật K35 có mấy tín chỉ và học kỳ nào?")
        self.assertEqual(len(result["sources"]), 1)
        self.assertIn("chưa xác minh", result["answer"])
        self.assertNotIn("9 tín chỉ", result["answer"])
        self.assertNotRegex(result["answer"], r"2 tín chỉ.*học kỳ 7")

    def test_reordered_columns_and_task_verbs_inside_course_titles(self):
        self.seed("Ngành: Luật\nKhóa: K35\nTên học phần | Học kỳ | Mã HP | Số tín chỉ\n"
                  "Phân tích rủi ro | 3 | PA1234 | 5\nĐiều kiện thương mại | 2 | DC1234 | 4")
        self.plan(["Luật K35"])
        result = self.ask("Học phần Phân tích rủi ro và Điều kiện thương mại của ngành Luật K35 "
                          "có mấy tín chỉ và học kỳ nào?")
        self.assertIn("Phân tích rủi ro — 5 tín chỉ [1], học kỳ 3 [1]", result["answer"])
        self.assertIn("Điều kiện thương mại — 4 tín chỉ [1], học kỳ 2 [1]", result["answer"])
        self.assertEqual(len(result["sources"]), 1)
        self.db.model.assert_called()

    def test_citation_request_keeps_the_selected_cohort_and_both_source_pages(self):
        selected = self.seed_curriculum_pages(
            "Ngành đào tạo: Thiết kế công nghiệp   Mã số: 7210402",
            "LƯU ĐỒ CHƯƠNG TRÌNH MÔN HỌC NGÀNH TKCN - K27",
        )
        self.seed_curriculum_pages("Ngành đào tạo: Thiết kế công nghiệp   Mã số: 7210402", "Khóa: K28")
        question = ("Ngành Thiết kế công nghiệp khóa 27 có mã ngành là bao nhiêu? "
                    "Hãy trích dẫn căn cứ xác định ngành và khóa.")
        self.resolver.side_effect = TimeoutError
        for stream in (False, True):
            with self.subTest(stream=stream):
                if stream:
                    response = self.db.client.post("/questions/stream", json={
                        "question": question, "request_id": str(uuid4()),
                    })
                    self.assertEqual(response.status_code, 200)
                    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
                    result = events[-1]["response"]
                else:
                    result = self.ask(question)
                self.assertIn("Mã ngành là 7210402 [1][2]", result["answer"])
                self.assertEqual([(s["document_id"], s["page_start"]) for s in result["sources"]],
                                 [(selected, 1), (selected, 39)])
        self.assertFalse(self.ask(question.replace("khóa 27", "khóa 29"))["sources"])
        self.resolver.assert_not_called()

    def test_code_presentation_requests_do_not_discard_new_facts(self):
        from rag.major_catalog import MajorCatalog

        catalog = MajorCatalog()
        lookup = "Mã ngành Luật K31 là gì?"
        for instruction in ("Hãy trích dẫn nguồn.", "Vui lòng nêu rõ tài liệu và số trang.",
                            "Kèm dẫn chứng.", "Hãy trích dẫn căn cứ xác định ngành và khóa."):
            self.assertEqual(catalog.code_requests(lookup + " " + instruction), [("luật", "k31")])
        self.assertEqual(catalog.code_requests("What is the program code for Software Engineering K26? "
                                               "Please cite your sources. Please answer in Vietnamese."),
                         [("kỹ thuật phần mềm", "k26")])
        for instruction in ("Hãy trích dẫn nguồn và cho biết học phí.", "Trích dẫn thời gian đào tạo.",
                            "Hãy trích dẫn nguồn của ngành Luật K32.", "Còn ngành khác thì sao?",
                            "Hãy trích dẫn nguyên văn và ghi số dòng.", "Hãy so sánh với K32."):
            self.assertEqual(catalog.code_requests(lookup + " " + instruction), [])

    def test_cross_page_code_is_scoped_and_works_without_query_rewriting(self):
        document = self.seed_curriculum_pages(
            "1\nTrường Đại học Văn Lang\nChương trình đào tạo\nNgành đào tạo: Thiết kế công nghiệp   Mã số: 7210402",
            "Theo Quy chế tuyển sinh năm 2021\nLƯU ĐỒ CHƯƠNG TRÌNH MÔN HỌC NGÀNH TKCN - K27",
        )
        self.resolver.side_effect = TimeoutError
        for question, expected in (
            ("Ngành Thiết kế công nghiệp khóa 27 có mã ngành là gì?", "Mã ngành là"),
            ("What is the major code for Industrial Design K27?", "The major code is"),
            ("Mã ngành Thiết kế công nghiệp K27 là gì? Hãy trả lời bằng tiếng Anh.", "The major code is"),
            ("What is the program code for Industrial Design cohort 27? Please answer in Vietnamese.", "Mã ngành là"),
        ):
            result = self.ask(question)
            self.assertIn(expected + " 7210402 [1][2]", result["answer"])
            self.assertEqual([(s["document_id"], s["page_start"]) for s in result["sources"]],
                             [(document, 1), (document, 39)])
        for scope in ("K28", "tuyển sinh năm 2021"):
            answer = self.ask(f"Mã ngành Thiết kế công nghiệp {scope} là gì?")
            self.assertEqual(answer["sources"], [])
            self.assertNotIn("7210402", answer["answer"])
        self.assertEqual(self.ask("Mã ngành Thiết kế công nghiệp K27 là gì?", top_k=1)["sources"], [])
        self.resolver.assert_not_called()

    def test_program_code_and_distant_cohort_are_both_retrieved_with_weak_vector_matches(self):
        # The declaration and cohort are separated by more than the entire
        # retrieval budget. Neither is a semantic neighbor of the distractors.
        with self.db.sessions.begin() as session:
            contents = (["Ngành đào tạo: Kiến trúc   Mã số: 7580101"]
                        + ["Kiến trúc công trình."] * 17
                        + ["Chương trình đào tạo ngành Kiến trúc - K36"])
            session.add(Document(
                filename="architecture.pdf", mime_type="application/pdf", is_active=True,
                chunks=[Chunk(chunk_index=i, page_start=i+1, page_end=i+1, content=content,
                              embedding=([0., 1.] if i in (0, 18) else [1., 0.]) + [0.] * 766)
                        for i, content in enumerate(contents)],
            ))
        result = self.ask("Mã ngành Kiến trúc K36 là gì?")
        self.assertIn("7580101 [1][2]", result["answer"])
        self.assertEqual([s["page_start"] for s in result["sources"]], [1, 19])
        self.assertFalse(self.ask("Mã ngành Kiến trúc K37 là gì?")["sources"])
        self.assertFalse(self.ask("Mã ngành Kiến trúc K36 là gì?", top_k=1)["sources"])

    def test_cross_page_lookup_rejects_other_documents_versions_and_unsupported_fields(self):
        self.seed_curriculum_pages("Tên ngành: Thiết kế công nghiệp\nMã ngành: 7210402", "Khóa: K27", changed=True)
        self.seed("Ngành: Thiết kế công nghiệp\nKhóa: K27\nMã số: 7777777")
        self.seed("Ngành: Thiết kế công nghiệp\nMã ngành: 7210402")
        self.seed_curriculum_pages("Ngành: Thiết kế công nghiệp\nMã ngành: 7210402",
                                   "Lưu đồ chương trình môn học ngành KTPM - K27\nKhóa: K27")
        self.seed_curriculum_pages("Ngành: Thiết kế công nghiệp\nMã ngành: 7210402", "Ngành: Khác\nKhóa: K27")
        self.seed_curriculum_pages("Ngành: Thiết kế công nghiệp\nMã ngành: 7210402", "Khóa: K27\nKhóa: K25")
        result = self.ask("Mã ngành Thiết kế công nghiệp K27 là gì?")
        self.assertEqual(result["sources"], [])
        self.assertNotRegex(result["answer"], r"\d{7}")

    def test_intake_year_and_english_fields_do_not_imply_a_cohort(self):
        self.seed("Program name: Software Engineering\nMajor code: 7480103\nIntake year: 2020")
        self.assertIn("7480103 [1]", self.ask("Mã số ngành Kỹ thuật phần mềm tuyển sinh năm 2020 là gì?")["answer"])
        self.assertEqual(self.ask("Mã ngành Kỹ thuật phần mềm K26 là gì?")["sources"], [])
        self.assertIsNone(subject_name("Major: Software Engineering\nProgram name: Industrial Design"))

    def test_reformatted_programs_resolve_the_reported_pair_with_current_page_citations(self):
        business = self.seed_curriculum_pages(
            "Phụ lục\nTrường Đại học Văn Lang\n1. Chương trình đào tạo\n"
            "Ngành đào tạo: QUẢN TRỊ KINH DOANH — Mã số: 7340101\nKhóa tuyển sinh: K27 (2021); Thời gian: 4 năm",
            "Các môn chuyên\nngành\nThẩm mỹ hình khối",
        )
        software = self.seed_curriculum_pages(
            "Trường Đại học Văn Lang\nChương trình đào tạo\nKỸ THUẬT PHẦN MỀM – K27\n"
            "Tên ngành: Kỹ thuật phần mềm\nMã ngành: 7480103",
            "Tên ngành: KỸ THUẬT PHẦN MỀM\nMã ngành: 7480103",
        )
        question = "Mã ngành của ngành Quản trị kinh doanh K27 và ngành Kỹ thuật phần mềm K27 lần lượt là gì?"
        for query, ids, codes in (
            (question, [business, software], ["7340101", "7480103"]),
            ("What are the major codes for Software Engineering K27 and Business Administration K27?",
             [software, business], ["7480103", "7340101"]),
        ):
            result = self.ask(query)
            self.assertEqual(re.findall(r"\d{7}", result["answer"]), codes)
            self.assertEqual([(s["document_id"], s["page_start"]) for s in result["sources"]],
                             [(doc, 1) for doc in ids])
        self.assertEqual(self.ask(question.replace("K27", "K26"))["sources"], [])
        self.assertIn("7340101", self.ask("Mã ngành Quản trị kinh doanh tuyển sinh năm 2021 là gì?")["answer"])
        self.resolver.assert_not_called()

    def test_identification_after_front_matter_uses_the_declaring_page(self):
        doc = self.seed_curriculum_pages(
            "Thông báo\nQuyết định ban hành kèm theo\nMục lục",
            "Mã ngành | Khoá tuyển sinh | Tên ngành\n7220201 | K31 | Ngôn ngữ Anh",
        )
        answer = self.ask("Mã ngành Ngôn ngữ Anh K31 là gì?")
        self.assertIn("7220201 [1]", answer["answer"])
        self.assertEqual([(s["document_id"], s["page_start"]) for s in answer["sources"]], [(doc, 39)])
        self.assertEqual(self.ask("Mã ngành Ngôn ngữ Anh tuyển sinh năm 2025 là gì?")["sources"], [])
        self.resolver.assert_not_called()

    def test_varied_field_order_separators_and_unicode_do_not_change_identification(self):
        from itertools import permutations
        from unicodedata import normalize
        from rag.program_fields import extract_fields

        fields = ("Tên ngành đào tạo", "Mã số ngành", "Khóa tuyển sinh")
        values = ("Toán ứng dụng", "7460112", "K 32 (2026)")
        for order in permutations(range(3)):
            for sep in (": ", "：", " = ", "\n", " | "):
                rows = [fields[i] + sep + values[i] for i in order]
                data = normalize("NFD", "\r\n".join(rows).replace(" ", "\u00a0"))
                with self.subTest(order=order, sep=sep):
                    record = extract_fields(data)
                    self.assertEqual(record.names, {"toán ứng dụng": "Toán ứng dụng"})
                    self.assertEqual(record.codes, {"7460112"})
                    self.assertEqual(record.cohorts, {"k32"})
                    self.assertEqual(record.intakes, {"2026"})

    def test_packed_columns_and_multiple_rows_do_not_silently_select_the_first_program(self):
        from rag.program_fields import extract_fields

        for text in ("Khóa: K32    Tên ngành: Toán ứng dụng   Mã ngành: 7460112",
                     "Tên ngành     Mã ngành     Khóa\nToán ứng dụng    7460112      K32",
                     "Tên ngành\tMã ngành\tKhóa\nToán ứng dụng\t7460112\tK32"):
            with self.subTest(text=text):
                fields = extract_fields(text)
                self.assertEqual(fields.names, {"toán ứng dụng": "Toán ứng dụng"})
                self.assertEqual(fields.codes, {"7460112"})
                self.assertEqual(fields.cohorts, {"k32"})
        table = "Tên ngành | Mã ngành | Khóa\nToán | 7460101 | K30\nLuật | 7380101 | K30"
        self.assertIsNone(subject_name(table))
        self.assertEqual(extract_fields(table).codes, {"7460101", "7380101"})
        self.seed("Ngành: Toán\nMã ngành: 7460101 hoặc 7380101\nKhóa: K30")
        self.assertEqual(self.ask("Mã ngành Toán K30 là gì?")["sources"], [])

    def test_conflicting_and_unrelated_values_cannot_supply_program_codes(self):
        for name, row in (("Toán", "Mã ngành: 7654321"), ("Luật", "Tên ngành: Hóa học"),
                          ("Kiến trúc", "Khóa: K34")):
            self.seed_curriculum_pages(f"Ngành: {name}\nMã ngành: 7123456\nKhóa: K33", row)
            with self.subTest(name=name):
                self.assertEqual(self.ask(f"Mã ngành {name} K33 là gì?")["sources"], [])
        self.seed("Ngành: Vật lý\nKhóa: K33\nMã số: 7123456")
        self.assertEqual(self.ask("Mã ngành Vật lý K33 là gì?")["sources"], [])
        self.assertIsNone(subject_name("Ngành: Chưa xác định\nMã ngành: 7123456"))
        self.assertIsNone(subject_name("Ví dụ\nNgành: Toán\nMã ngành: 7123456"))

    def test_upload_and_replacement_use_only_the_new_layout_and_version(self):
        from test_extraction import create_two_page_pdf

        self.db.as_user(self.db.admin)
        initial = create_two_page_pdf("Major: Software Engineering; Cohort: K30; Major code: 7111111", "Page two")
        response = self.db.client.post("/documents", files={"file": ("K30.pdf", initial, "application/pdf")})
        doc = response.json()["document_id"]
        self.db.as_user(uuid4())
        question = "What is the major code for Software Engineering K30?"
        first = self.ask(question)
        self.assertIn("7111111 [1]", first["answer"])
        replacement = create_two_page_pdf(
            "Contents", "Program code | Program name | Cohort\n7222222 | Software Engineering | K31",
        )
        self.db.as_user(self.db.admin)
        result = self.db.client.put(f"/admin/knowledge-sources/{doc}/file",
                                    files={"file": ("still-K30.pdf", replacement, "application/pdf")})
        self.assertEqual(result.status_code, 200, result.text)
        self.db.as_user(uuid4())
        self.assertEqual(self.ask(question)["sources"], [])
        latest = self.ask(question.replace("K30", "K31"))
        self.assertIn("7222222 [1]", latest["answer"])
        source, = latest["sources"]
        self.assertEqual((source["document_id"], source["page_start"]), (doc, 2))
        self.assertNotEqual(source["source_file_version_id"], first["sources"][0]["source_file_version_id"])
        self.resolver.assert_not_called()

    def test_explicit_code_request_does_not_use_examples_when_catalog_has_no_match(self):
        self.seed_curriculum_pages("Hướng dẫn điền phiếu\nVí dụ minh họa\nHọ tên: Sinh viên A",
                                   "Tên ngành: Kế toán\nKhóa: K31\nMã ngành: 7340301")
        self.seed_curriculum_pages("Ngành: Luật\nKhóa: K31",
                                   "Phụ lục. Ví dụ minh họa\nHọ tên: Sinh viên B\nMã ngành: 7340101")
        for question in ("Mã ngành Kế toán K31 là gì?", "Mã ngành Luật K31 là gì?",
                         "What is the major code for Accounting K31?"):
            with self.subTest(question=question):
                result = self.ask(question)
                self.assertEqual(result["sources"], [])
                self.assertNotRegex(result["answer"], r"\d{7}")
        self.resolver.assert_not_called()
        self.db.model.assert_not_called()

    def test_semantic_code_search_checks_the_section_before_the_selected_chunk(self):
        from langchain_core.documents import Document as Passage
        from rag.major_answers import _verified_code_hits

        self.seed_curriculum_pages("Ngành: Luật\nKhóa: K31\nMã ngành: 7380101\nTài liệu tham khảo",
                                   "Mã ngành: 7340101\nThời gian đào tạo: 4 năm")
        with self.db.sessions() as session:
            hits = [Passage(page_content=c.content, metadata={
                "chunk_id": str(c.id), "source_file_version_id": str(c.source_file_version_id)
            }) for c in session.scalars(select(Chunk).order_by(Chunk.chunk_index))]
            kept = _verified_code_hits(session, None, hits)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].page_content, "Ngành: Luật\nKhóa: K31\nMã ngành: 7380101")
        self.assertEqual(kept[0].metadata, hits[0].metadata)
        self.assertIn("Tài liệu tham khảo", hits[0].page_content)

    def seed_compiled_programs(self):
        business = self.seed("Bản biên soạn\n1\nTRƯỜNG ĐẠI HỌC VĂN LANG • DỮ LIỆU KIỂM THỬ\n"
                             "Chương trình đào tạo\nQuản trị kinh doanh – K26 (nhãn bộ dữ liệu)\n"
                             "1. Thông tin chung\nMã ngành: 7340101. Đại học chính quy.", tilt=5)
        software = self.seed("Kỹ thuật phần mềm K26  |  Bản tổng hợp\n1\nTRƯỜNG ĐẠI HỌC VĂN LANG / KHÓA 26\n"
                             "Chương trình đào tạo\nngành Kỹ thuật phần mềm\n1. Thông tin chung\n"
                             "Mã ngành\n7480103\nThời gian\n4 năm (8 học kỳ chính)", tilt=5)
        return [str(business), str(software)]

    def test_compiled_covers_scope_major_codes_by_cohort_and_preserve_citations(self):
        ids = self.seed_compiled_programs()
        self.seed("Ngành: Quản trị kinh doanh\nKhóa: K25\nMã ngành: 7999999")
        self.seed("Ngành: Kỹ thuật phần mềm\nKhóa: K26\nMã ngành: 7888888", active=False)
        self.seed("Ngành: Quản trị kinh doanh\nKhóa: K26\nMã ngành: 7777777", audience="GV")
        self.plan(["Kỹ thuật phần mềm K26", "Quản trị kinh doanh K26"], topic="Mã ngành")
        question = "Mã ngành đào tạo của ngành Quản trị kinh doanh K26 và ngành Kỹ thuật phần mềm K26 lần lượt là gì?"
        provider = patch("rag.retrieval.embed_query", return_value=[1.0] + [0.0]*767)
        embedding = provider.start()
        self.addCleanup(provider.stop)
        for channel in ("direct", "stream"):
            payload = {"question": question, "filters": {"audience": "SV"}}
            if channel == "direct":
                result = self.ask(**payload)
            else:
                payload["request_id"] = str(uuid4())
                response = self.db.client.post("/questions/stream", json=payload)
                frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
                result = frames[-1]["response"]
            self.assertRegex(result["answer"], r"Quản trị kinh doanh K26\*\*\s+Mã ngành là 7340101 \[1\]")
            self.assertIn("7480103 [2]", result["answer"])
            self.assertEqual([s["document_id"] for s in result["sources"]], ids)
            self.assertEqual([s["page_start"] for s in result["sources"]], [1, 1])
        embedding.assert_called()
        self.db.model.assert_called()

    def test_code_lookup_missing_or_conflicting_cohort_never_borrows_another_code(self):
        ids = self.seed_compiled_programs()
        self.plan([], topic="Mã ngành")
        other = "Mã ngành của Kỹ thuật phần mềm K26 và Quản trị kinh doanh K28 là gì?"
        result = self.ask(other)
        self.assertIn("7480103 [1]", result["answer"])
        self.assertNotIn("7340101", result["answer"])
        self.assertIn("Chưa đủ thông tin", result["answer"])
        self.assertEqual([s["document_id"] for s in result["sources"]], ids[1:])
        self.seed("Ngành: Quản trị kinh doanh\nKhóa: K26\nMã ngành: 7999999", tilt=0)
        result = self.ask("Mã ngành Quản trị kinh doanh K26 là gì?")
        self.assertEqual(result["sources"], [])
        self.assertNotRegex(result["answer"], "7340101|7999999")
        self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)

    def test_english_major_codes_keep_the_requested_order_after_a_clarification_plan(self):
        ids = self.seed_compiled_programs()
        self.structured.invoke.return_value = {"action": "clarify", "clarification": "Which cohort?"}
        result = self.ask("What are the major codes for Software Engineering K26 and Business Administration K26?")
        self.assertIn("Software Engineering K26", result["answer"])
        self.assertIn("The major code is 7480103 [1]", result["answer"])
        self.assertIn("Business Administration K26", result["answer"])
        self.assertIn("The major code is 7340101 [2]", result["answer"])
        self.assertEqual([s["document_id"] for s in result["sources"]], ids[::-1])

    def test_compiled_program_in_english_uses_the_duration_in_the_program_table(self):
        ids = self.seed_compiled_programs()
        self.plan(["Software Engineering"], topic="Major code and training duration")
        result = self.ask("What is the major code and training duration for Software Engineering at Van Lang University?")
        self.assertIn("7480103 [1]", result["answer"])
        self.assertIn("4 years [1]", result["answer"])
        self.assertEqual([s["document_id"] for s in result["sources"]], ids[1:])
        self.db.model.assert_called()

    def test_compiled_cover_requires_delimited_subject_and_school(self):
        for header in ("Chương trình đào tạo\nngành Kiến trúc",
                       "Trường Đại học Văn Lang\nChương trình đào tạo\nThông tin chung",
                       "Trường Đại học Văn Lang / KHÓA 26\nChương trình đào tạo\nngành Kiến trúc\nNgành: Luật"):
            self.assertIsNone(subject_name(header))

    def test_inventory_normalizes_spelling_but_preserves_question_qualifiers(self):
        self.seed("Ngành: Tài chính – Ngân hàng")
        self.seed("Ngành: TÀI CHÍNH-NGÂN HÀNG")
        result = self.ask("VLU có bao nhiêu ngành?")
        self.assertIn("**1 ngành**.", result["answer"])
        self.structured.invoke.return_value = {"action": "clarify", "clarification": "Bạn muốn xét năm nào?"}
        for question in ("VLU có bao nhiêu ngành đạt kiểm định năm 2025?",
                         "Bạn có thể trả lời về bao nhiêu ngành tuyển sinh năm 2025?"):
            result = self.ask(question)
            self.assertEqual(result["sources"], [])
            self.assertIn("Bạn muốn xét năm nào?", result["answer"])
        self.assertEqual(self.structured.invoke.call_count, 2)

    def test_source_replacement_between_planning_and_search_cannot_leak_into_old_group(self):
        doc_id = self.seed("Ngành: Kiến trúc")
        with self.db.sessions() as session:
            ids = read_major_catalog(session, None).majors["kiến trúc"].header_ids
            session.execute(delete(Chunk).where(Chunk.document_id == doc_id))
            session.add(Chunk(document_id=doc_id, chunk_index=0, content="Ngành: Luật",
                              embedding=[1.0] + [0.0] * 767))
            session.commit()
            self.assertEqual(retrieve_chunks(session, "Học phí", subject_headers=tuple(ids)), [])

    def test_new_turn_uses_replacement_and_excludes_stale_assistant_history(self):
        question = "Ngành Marketing học bao lâu?"
        old = "Ngành: Marketing\nThời gian đào tạo: 3,5 năm.".encode()
        new = "Ngành: Marketing\nThời gian đào tạo: 4 năm.".encode()
        self.db.as_user(self.db.admin)
        upload = self.db.client.post("/documents", files={"file": ("A1.txt", old, "text/plain")})
        self.assertEqual(upload.status_code, 201, upload.text)
        document_id = upload.json()["document_id"]
        user_id = uuid4()
        self.db.as_user(user_id)
        self.plan(["Marketing"], topic="Thời gian đào tạo")

        def answer_from_context(prompt):
            context = prompt.to_messages()[-1].content.split("\n\nQuestion:")[0]
            duration = re.search(r"Thời gian đào tạo: ([^\n.]+)\.", context)[1]
            return f"Thời gian đào tạo là {duration} [1]."

        self.db.model.return_value = GroundedModelStub(answer_from_context)
        first = self.ask(question, request_id=str(uuid4()))
        self.assertIn("3,5 năm [1]", first["answer"])
        conversation_id = first["conversation_id"]
        old_source = first["sources"][0]

        self.db.as_user(self.db.admin)
        replaced = self.db.client.put(
            f"/admin/knowledge-sources/{document_id}/file",
            files={"file": ("A2.txt", new, "text/plain")},
        )
        self.assertEqual(replaced.status_code, 200, replaced.text)
        self.assertEqual(replaced.json()["status"], "updated")
        self.db.as_user(user_id)

        second = self.ask(question, conversation_id=conversation_id, request_id=str(uuid4()))
        self.assertIn("4 năm [1]", second["answer"])
        self.assertNotIn("3,5 năm", second["answer"])
        resolver_prompt = self.structured.invoke.call_args.args[0].to_messages()[-1].content
        self.assertNotIn("3,5 năm", resolver_prompt)
        new_source = second["sources"][0]
        self.assertEqual(new_source["document_id"], document_id)
        self.assertNotEqual(new_source["chunk_id"], old_source["chunk_id"])
        self.assertNotEqual(new_source["source_file_version_id"], old_source["source_file_version_id"])

        followup = self.ask("Ngành đó hiện học bao lâu?", conversation_id=conversation_id,
                            request_id=str(uuid4()))
        self.assertIn("4 năm [1]", followup["answer"])
        self.assertEqual(followup["sources"], second["sources"])
        resolver_prompt = self.structured.invoke.call_args.args[0].to_messages()[-1].content
        self.assertIn(f"user: {question}", resolver_prompt)
        self.assertIn("4 năm [1]", resolver_prompt)
        self.assertNotIn("3,5 năm", resolver_prompt)

        history = self.db.client.get(f"/conversations/{conversation_id}/messages")
        self.assertEqual(history.status_code, 200, history.text)
        answers = [message for message in history.json() if message["role"] == "assistant"]
        self.assertEqual([message["content"] for message in answers],
                         [first["answer"], second["answer"], followup["answer"]])
        self.assertEqual(answers[0]["citations"], first["sources"])
        self.assertEqual(answers[1]["citations"], second["sources"])

    def test_global_top_hits_are_one_major_yet_both_receive_cited_answers(self):
        a = self.seed("Ngành: Kiến trúc\nHọc phần: Đồ án", chunks=7)
        b = self.seed("Ngành: Ngôn ngữ Nhật\nHọc phần: Ngữ âm", tilt=0.3)
        with self.db.sessions() as session:
            for chunk in session.scalars(select(Chunk).where(Chunk.document_id == a, Chunk.chunk_index > 0)):
                chunk.embedding = [1.0, .05] + [0.0] * 766
            session.commit()
            self.assertEqual({r.document_id for r in retrieve_chunks(session, "Môn học", 5)}, {a})
        self.plan(["Kiến trúc", "Ngôn ngữ Nhật"])
        contexts = []

        def reply(prompt):
            context = prompt.to_messages()[-1].content
            contexts.append(context)
            citation = re.search(r"\[(\d+)\]", context)[0]
            return ("Ngữ âm " if "Ngữ âm" in context else "Đồ án ") + citation

        self.db.model.return_value = GroundedModelStub(reply)
        result = self.ask("Cho vài môn học của Kiến trúc và Ngôn ngữ Nhật.")
        self.assertIn("Đồ án [1]", result["answer"])
        self.assertIn("Ngữ âm [4]", result["answer"])
        self.assertEqual([row["document_id"] for row in result["sources"]], [str(a), str(b)])
        self.assertEqual([row["chunk_index"] for row in result["sources"]], [0, 0])
        self.assertIn("Học phần: Đồ án", contexts[0])
        self.assertIn("Học phần: Ngữ âm", contexts[1])
        self.assertNotIn("Ngữ âm", contexts[0])
        self.assertNotIn("Kiến trúc", contexts[1])
        self.assertLessEqual(sum(text.count("Chunk index:") for text in contexts), 5)

    def test_comparison_uses_each_majors_own_evidence_per_criterion(self):
        self.seed("Ngành: Kiến trúc\nHọc phần: Đồ án")
        self.seed("Ngành: Ngôn ngữ Nhật\nHọc phần: Ngữ âm")
        self.plan(["Kiến trúc", "Ngôn ngữ Nhật"], compare=True)
        structured = Mock()
        structured.with_structured_output.return_value = GroundedModelStub(
            lambda prompt: comparison_column(["Đồ án [1]", None] if "Đồ án" in prompt.to_messages()[-1].content
                                                else ["Ngữ âm [2]", None])
        )
        self.db.model.return_value = structured
        result = self.ask("So sánh học phần và học phí hai ngành.")
        self.assertIn("| Học phần | Đồ án [1] | Ngữ âm [2] |", result["answer"])
        self.assertEqual(result["answer"].count("Chưa đủ thông tin"), 2)
        self.assertEqual(len(result["sources"]), 2)
        with self.db.sessions() as session:
            turn = session.scalar(select(QuestionTurn))
            self.assertEqual((turn.outcome, turn.reasons), ("partial", ["missing_evidence"]))

    def test_distinct_scoped_passages_are_retrieved_for_each_comparison_cell(self):
        majors = ["Kiến trúc", "Ngôn ngữ Nhật"]
        facts = [("Đồ án", "12 triệu"), ("Ngữ âm", "15 triệu")]
        expected = {}
        for name, (course, fee) in zip(majors, facts):
            expected[course] = self.seed(f"Ngành: {name}\nK32 học {course}.", audience="K32")
            expected[fee] = self.seed(f"Ngành: {name}\nHọc phí K32 là {fee}.", audience="K32", tilt=10)
            self.seed(f"Ngành: {name}\nHọc phí K31 là 99 triệu.", audience="K31", tilt=10)
        self.plan(majors, compare=True)
        for part in self.structured.invoke.return_value["major_queries"]:
            part["question"] = f"Theo đề cương khóa K32 của ngành {part['major']}?"
        searches = []

        def vector(query):
            searches.append(query)
            return ([0., 1.] if "học phí" in query.casefold() else [1., 0.]) + [0.] * 766

        def answer(prompt):
            passages = prompt.to_messages()[-1].content.split("Question:")[0]
            cells = [None, None]
            for number, content in re.findall(r"\[(\d+)\]\nFilename:.*?Content:\n(.*?)(?=\n\n\[|\Z)",
                                              passages, re.S):
                for course, fee in facts:
                    for index, value in enumerate((course, fee)):
                        if value in content:
                            cells[index] = f"{value} [{number}]"
            return comparison_column(cells)

        model = Mock()
        model.with_structured_output.return_value = GroundedModelStub(answer)
        self.db.model.return_value = model
        with patch("rag.retrieval.embed_query", side_effect=vector):
            result = self.ask("So sánh học phần và học phí khóa K32 của Kiến trúc và Ngôn ngữ Nhật.",
                              filters={"audience": "K32"})
        cited = {row["citation"]: row["document_id"] for row in result["sources"]}
        for fact, document in expected.items():
            match = re.search(rf"{fact} \[(\d+)\]", result["answer"])
            self.assertIsNotNone(match, fact)
            self.assertEqual(cited[int(match[1])], str(document))
        for name in majors:
            for criterion in ("Học phần", "Học phí"):
                self.assertTrue(any(name in q and criterion in q and "K32" in q for q in searches))
        self.assertNotIn("99 triệu", result["answer"])

        # One passage per major. The fee passages passed retrieval but could
        # not fit. Distinguish that from a corpus with no relevant fee evidence.
        model.with_structured_output.return_value = GroundedModelStub(
            lambda p: comparison_column(answer(p).cells[:1]))
        with patch("rag.retrieval.embed_query", side_effect=vector):
            limited = self.ask("So sánh học phần và học phí khóa K32.", top_k=2, filters={"audience": "K32"})
        self.assertEqual(limited["answer"].count("Chưa đủ ngân sách"), 2)
        self.assertIn("| Học phần | Đồ án [1] | Ngữ âm [2] |", limited["answer"])
        self.assertEqual([r["document_id"] for r in limited["sources"]],
                         [str(expected["Đồ án"]), str(expected["Ngữ âm"])])

        # The course and fee indices both exist within major A. Swapping them
        # must fail even though both indices pass the global range check.
        model.with_structured_output.return_value = GroundedModelStub(
            lambda _: comparison_column(["Đồ án [2]", "12 triệu [1]"]))
        with patch("rag.retrieval.embed_query", side_effect=vector):
            invalid = self.db.client.post("/questions", json={"question": "So sánh hai tiêu chí K32",
                                                             "filters": {"audience": "K32"}})
        self.assertEqual(invalid.status_code, 503)

    def test_three_and_four_majors_select_their_own_courses_without_filling_from_far_hits(self):
        majors = {"Kiến trúc": "Đồ án", "Ngôn ngữ Nhật": "Ngữ âm", "Âm nhạc": "Hòa âm", "Du lịch": "Lữ hành"}
        expected = {}
        for name, course in majors.items():
            expected[name] = self.seed(f"Ngành: {name}\nHọc phần: {course}")
            self.seed(f"Ngành: {name}\nĐịa chỉ văn phòng", tilt=5.0)
        prompts = []

        def answer(prompt):
            context = prompt.to_messages()[-1].content.split("Question:")[0]
            prompts.append(context)
            self.assertNotIn("văn phòng", context)
            course = re.search(r"Học phần: ([^\n]+)", context)[1]
            return course + " " + re.search(r"\[\d+\]", context)[0]

        self.db.model.return_value = GroundedModelStub(answer)
        for count in (3, 4):
            with self.subTest(count=count):
                names = list(majors)[:count]
                prompts.clear()
                self.plan(names)
                result = self.ask("Môn học của " + ", ".join(names) + "?")
                self.assertEqual(sum(p.count("Chunk index:") for p in prompts), count)
                for index, name in enumerate(names, 1):
                    self.assertIn(f"**{name}**\n\n{majors[name]} [{index}]", result["answer"])
                    self.assertEqual(result["sources"][index - 1]["document_id"], str(expected[name]))

    def test_small_budget_prefers_passage_supporting_two_criteria_and_names_the_gap(self):
        names = ["Kiến trúc", "Ngôn ngữ Nhật"]
        sheets = [self.seed(f"Ngành: {name}\nMã ngành: 750000{i}, thời gian {i} năm.") for i, name in enumerate(names, 1)]
        self.seed("Ngành: Kiến trúc\nHọc phí: 12 triệu.", tilt=10)
        self.plan(names, compare=True, topic="Theo bản giới thiệu")
        self.structured.invoke.return_value["comparison_criteria"] = ["Học phí", "Mã ngành", "Thời gian"]

        def respond(prompt):
            context = prompt.to_messages()[-1].content.split("Question:")[0]
            number, code, duration = re.search(r"\[(\d+)\].*?Mã ngành: (\d{7}), thời gian (\d+ năm)", context, re.S).groups()
            return comparison_column([f"{code} [{number}]", f"{duration} [{number}]"])

        model = Mock()
        model.with_structured_output.return_value = GroundedModelStub(respond)
        self.db.model.return_value = model
        trace = QuestionDiagnostics()
        question = "So sánh học phí, mã ngành và thời gian."
        with patch("rag.retrieval.embed_query", side_effect=lambda q:
                   ([0., 1.] if q.startswith("Học phí") else [1., 0.]) + [0.] * 766):
            result = self.ask(question, top_k=2)
            with self.db.sessions() as session:
                observed = answer_question(session, question, top_k=2, diagnostics=trace)
        self.assertEqual(observed.answer, result["answer"])
        fees = {s.major: s.candidates for s in trace.searches if s.criterion == "Học phí"}
        fee_hit = next(c for c in fees[names[0]] if c["retrieved_rank"] == 1)
        self.assertEqual((fee_hit["decision"], fee_hit["citation"]), ("outside_context_budget", None))
        self.assertEqual([c["decision"] for c in fees[names[1]]], ["above_threshold"])
        for s in trace.searches:
            if s.criterion in ("Mã ngành", "Thời gian"):
                self.assertEqual(s.candidates[0]["citation"], names.index(s.major) + 1)
                self.assertEqual(s.candidates[0]["decision"], "selected")
        self.assertIn("| Học phí | Chưa đủ ngân sách đoạn trích để trả lời tiêu chí này. "
                      "| Chưa đủ thông tin trong các tài liệu đang sử dụng. |", result["answer"])
        self.assertIn("| Mã ngành | 7500001 [1] | 7500002 [2] |", result["answer"])
        self.assertIn("| Thời gian | 1 năm [1] | 2 năm [2] |", result["answer"])
        self.assertEqual([r["document_id"] for r in result["sources"]], list(map(str, sheets)))

    def test_declaration_in_later_chunk_does_not_complete_inventory(self):
        known = self.seed("Ngành: Kiến trúc")
        unknown = self.seed("Quy định về học phần")
        with self.db.sessions() as session:
            session.add(Chunk(document_id=unknown, chunk_index=1, content="Ngành: Du lịch",
                              source_file_version_id=session.get(Document, unknown).file_versions[0].id,
                              embedding=[1.0] + [0.0] * 767))
            session.commit()
        result = self.ask("VLU có bao nhiêu ngành?")
        self.assertIn("Chưa đủ bằng chứng", result["answer"])
        self.assertNotRegex(result["answer"], r"có \d+ ngành|Du lịch")
        self.assertEqual([r["document_id"] for r in result["sources"]], [str(known)])

    def test_partial_answer_if_b_is_absent_disabled_or_below_threshold(self):
        a = self.seed("Ngành: Kiến trúc\nHọc phần: Đồ án")
        self.seed("Ngành: Ngôn ngữ Nhật", active=False)
        self.seed("Ngành: Ngôn ngữ Nhật", tilt=3.0)
        self.seed("Ngành: Ngôn ngữ Nhật", category="khác")
        self.plan(["Kiến trúc", "Ngôn ngữ Nhật", "Âm nhạc"])
        self.db.model.return_value = GroundedModelStub(lambda _: "Đồ án [1]")
        result = self.ask("Môn học của ba ngành?", filters={"category": "đào tạo"})
        self.assertIn("**Kiến trúc**\n\nĐồ án [1]", result["answer"])
        for name in ("Ngôn ngữ Nhật", "Âm nhạc"):
            self.assertIn(f"**{name}**\n\nChưa đủ thông tin", result["answer"])
        self.assertEqual([row["document_id"] for row in result["sources"]], [str(a)])

    def test_uncited_private_claims_and_oversized_legacy_context(self):
        self.seed("Ngành: Kiến trúc\n" + "x" * 2000 + "OUTSIDE_BUDGET")
        self.plan(["Kiến trúc"])

        def unsupported(prompt):
            self.assertNotIn("OUTSIDE_BUDGET", prompt.to_messages()[-1].content)
            return "Học phí là 15 triệu."

        self.db.model.return_value = GroundedModelStub(unsupported)
        result = self.ask("Học phí ngành Kiến trúc?")
        self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
        self.assertNotIn("15 triệu", result["answer"])
        self.assertEqual(result["sources"], [])

    def test_valid_marker_cannot_support_undocumented_tuition(self):
        self.seed("Ngành: Kiến trúc\nMã ngành: 7580101\nHọc phần: Đồ án.")
        self.plan(["Kiến trúc"])
        self.db.model.return_value = GroundedModelStub(lambda _: "Học phí là 987 triệu đồng [1].")
        result = self.ask("Học phí ngành Kiến trúc?")
        self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
        self.assertNotIn("987", result["answer"])
        self.assertEqual(result["sources"], [])
        self.plan([])
        generic = self.ask("Học phí trong tài liệu là bao nhiêu?")
        self.assertNotIn("987", generic["answer"])
        self.assertEqual(generic["sources"], [])

    def test_explicit_duration_survives_distance_cutoff_for_the_correct_cohort(self):
        names = ["Marketing", "Kỹ thuật phần mềm"]
        sheets = [
            self.seed("Ngành: Marketing\nKhóa: K80\nTổng số tín chỉ: 126 tín chỉ. Thời gian đào tạo: 3,5 năm.", tilt=5.0),
            self.seed("Ngành: Kỹ thuật phần mềm\nKhóa: K80\nTài liệu không công bố tổng số tín chỉ. Thời gian đào tạo: 4 năm.", tilt=5.0),
        ]
        self.seed("Ngành: Kỹ thuật phần mềm\nKhóa: K81\nThời gian đào tạo: 5 năm.", tilt=3.0)
        self.seed("Ngành: Kỹ thuật phần mềm\nKhóa: K80\nThời gian đào tạo: 6 năm.", active=False)
        # The known facts are inline, outside the vector cutoff, and qualify
        # by the original K80 question even when the planner omits that scope.
        self.plan(names, compare=True, topic="Theo tài liệu")
        self.structured.invoke.return_value["comparison_criteria"] = ["Tổng số tín chỉ", "Thời gian đào tạo"]
        question = "So sánh tổng số tín chỉ và thời gian đào tạo khóa K80 của Marketing và Kỹ thuật phần mềm."
        first = self.ask(question)
        second = self.ask(question)
        self.assertEqual((first["answer"], first["sources"]), (second["answer"], second["sources"]))
        self.assertIn("| Thời gian đào tạo | 3,5 năm [1] | 4 năm [2] |", first["answer"])
        self.assertIn("| Tổng số tín chỉ | 126 tín chỉ [1] | "
                      "Tài liệu trích dẫn không công bố tổng số tín chỉ [2]. |", first["answer"])
        streamed = self.db.client.post("/questions/stream", json={"question": question, "request_id": str(uuid4())})
        frames = [json.loads(line[6:]) for line in streamed.text.splitlines() if line.startswith("data: ")]
        self.assertEqual([f["stage"] for f in frames if "stage" in f], ["query", "retrieval", "generation", "validation"])
        result = frames[-1]["response"]
        self.assertEqual((result["answer"], result["sources"]), (first["answer"], first["sources"]))
        self.assertNotIn("| 5 năm", first["answer"])
        self.assertNotIn("| 6 năm", first["answer"])
        self.assertEqual([row["document_id"] for row in first["sources"]], list(map(str, sheets)))
        self.db.model.assert_called()

    def test_switch_followup_and_ambiguous_referent_use_owned_history(self):
        self.seed("Ngành: Kiến trúc")
        b = self.seed("Ngành: Ngôn ngữ Nhật")
        self.plan(["Kiến trúc"])
        conversation = self.ask("Ngành Kiến trúc học gì?")["conversation_id"]
        # Even a stale provider rewrite carrying A cannot redirect an explicit switch to B.
        result = self.ask("Còn ngành Ngôn ngữ Nhật?", conversation_id=conversation)
        self.assertEqual([row["document_id"] for row in result["sources"]], [str(b)])
        self.plan(["Ngôn ngữ Nhật"])
        result = self.ask("Ngành đó học gì?", conversation_id=conversation)
        self.assertEqual([row["document_id"] for row in result["sources"]], [str(b)])
        self.plan(["Kiến trúc", "Ngôn ngữ Nhật"])
        self.db.model.return_value = GroundedModelStub(lambda p: re.search(r"\[\d+\]", p.to_messages()[-1].content)[0])
        self.ask("Nêu môn học của Kiến trúc và Ngôn ngữ Nhật", conversation_id=conversation)
        self.plan(["Kiến trúc"])  # Resolver guesses one of two equally plausible referents.
        self.db.model.reset_mock()
        result = self.ask("Ngành đó học gì?", conversation_id=conversation)
        self.assertIn("ngành nào", result["answer"])
        self.assertEqual(result["sources"], [])
        self.db.model.assert_not_called()
        prompt = self.structured.invoke.call_args.args[0].to_messages()[-1].content
        self.assertIn("Nêu môn học của Kiến trúc và Ngôn ngữ Nhật", prompt)

    def test_budget_and_cross_major_citations_do_not_publish_invalid_answers(self):
        self.seed("Ngành: Kiến trúc")
        self.seed("Ngành: Ngôn ngữ Nhật")
        self.plan(["Kiến trúc", "Ngôn ngữ Nhật"])
        result = self.ask("Học phí hai ngành?", top_k=1)
        self.assertIn("ưu tiên", result["answer"])
        self.db.model.assert_not_called()
        contexts = []

        def wrong_major(prompt):
            contexts.append(prompt.to_messages()[-1].content.split("Question:")[0])
            return "Học phí [1]."

        self.db.model.return_value = GroundedModelStub(wrong_major)
        response = self.db.client.post("/questions", json={"question": "Học phí hai ngành?"})
        self.assertEqual(response.status_code, 503)
        self.assertIn("[1]", contexts[0])
        self.assertIn("Ngành: Kiến trúc", contexts[0])
        self.assertIn("[2]", contexts[1])
        self.assertIn("Ngành: Ngôn ngữ Nhật", contexts[1])
        self.assertNotIn("[1]", contexts[1])
        with self.db.sessions() as session:
            self.assertEqual(len(session.scalars(select(Message)).all()), 2)

    def test_inventory_via_sse_preserves_citations(self):
        self.seed("Ngành: Kiến trúc")
        self.seed("Ngành: Marketing")
        self.seed("Quy định học vụ")
        response = self.db.client.post("/questions/stream", json={
            "question": "Cho tôi biết tổng số ngành bạn có thể trả lời", "request_id": str(uuid4()),
        })
        self.assertEqual(response.status_code, 200)
        frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        self.assertEqual([f["stage"] for f in frames if "stage" in f], ["query", "retrieval", "generation", "validation"])
        result = frames[-1]["response"]
        self.assertTrue(result["answer"].startswith("Đã xác minh 2 ngành"))
        self.assertIn("- Kiến trúc [1]\n- Marketing [2]", result["answer"])
        self.assertEqual([source["page_start"] for source in result["sources"]], [1, 1])
        self.resolver.assert_not_called()

    def test_multilingual_stream_keeps_original_question_and_localizes_refusal(self):
        major = "Kỹ thuật phần mềm"
        self.seed(f"Ngành: {major}\nMã ngành: 7480103")
        cases = [
            ("ja", "VLUのソフトウェア工学専攻の学科コードは何ですか？", f"Mã ngành {major} tại VLU",
             GroundedAnswer(outcome="answered", answer="学科コードは7480103です [1]。"),
             "学科コードは7480103です [1]。", 1),
            ("en", "What is VLU's Software Engineering tuition in 2037?", f"Học phí {major} tại VLU năm 2037",
             GroundedAnswer(outcome="insufficient_evidence", answer=""),
             "The available documents do not contain enough information to answer this question.", 0),
        ]
        for language, question, search_query, generated, expected, citations in cases:
            with self.subTest(language=language):
                self.structured.invoke.return_value = {
                    "action": "search", "standalone_query": question, "answer_language": language,
                    "major_queries": [{"major": major, "question": question, "search_question": search_query}],
                }

                def answer(prompt):
                    system, user = prompt.to_messages()
                    self.assertIn(f"entire answer in {language}.", system.content)
                    self.assertIn(question, user.content)
                    self.assertNotIn(search_query, user.content)
                    return generated

                self.db.model.return_value = GroundedModelStub(answer)
                with patch("rag.retrieval.embed_query", return_value=[1.] + [0.] * 767) as embed:
                    response = self.db.client.post("/questions/stream", json={
                        "question": question, "request_id": str(uuid4()),
                    })
                embed.assert_called_once_with(search_query)
                self.assertEqual(response.status_code, 200)
                frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
                result = frames[-1]["response"]
                self.assertEqual(result["answer"], expected)
                self.assertEqual(len(result["sources"]), citations)
                history = self.db.client.get(f"/conversations/{result['conversation_id']}/messages").json()
                self.assertEqual(next(message["content"] for message in history if message["role"] == "user"), question)

    def test_vlu_curriculum_cover_identifies_the_major_for_scoped_search(self):
        major = "Thiết kế công nghiệp"
        cover = (
            "1\n\nBỘ GIÁO DỤC VÀ ĐÀO TẠO\nTRƯỜNG ĐẠI HỌC VĂN LANG\n"
            "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n\nCHƯƠNG TRÌNH ĐÀO TẠO\n"
            "Tên chương trình: Chương trình đào tạo Cử nhân thiết kế công nghiệp\n"
            "Trình độ đào tạo: Đại học\nNgành đào tạo: Thiết kế công nghiệp   Mã số: 7210402\n"
            "Tin học ứng dụng 2 có 2 tín chỉ."
        )
        self.assertEqual(subject_name(cover), major)
        self.assertIsNone(subject_name("Cẩm nang\nThông tin tham khảo\nNgành đào tạo: " + major))
        self.assertIsNone(subject_name(cover + "\nNgành đào tạo: Mỹ thuật"))
        self.seed(cover)
        question = "Tin học ứng dụng 2 của ngành Thiết kế công nghiệp có bao nhiêu tín chỉ?"
        self.structured.invoke.return_value = {
            "action": "search", "standalone_query": question, "answer_language": "vi",
            "major_queries": [{"major": major, "question": question}],
        }
        self.db.model.return_value = GroundedModelStub(lambda _: "Tin học ứng dụng 2 có 2 tín chỉ [1].")
        response = self.ask(question)
        self.assertIn("2 tín chỉ [1]", response["answer"])
        self.assertEqual(len(response["sources"]), 1)

    def test_english_major_answer_retries_vietnamese_generation(self):
        major = "Kỹ thuật phần mềm"
        self.seed(f"Ngành: {major}\nChương trình dạy thiết kế, phát triển và kiểm thử phần mềm.")
        question = "What does the Software Engineering program teach at Van Lang University?"
        search = "Nội dung đào tạo ngành Kỹ thuật phần mềm tại Đại học Văn Lang"
        self.structured.invoke.return_value = {
            "action": "search", "standalone_query": question, "answer_language": "en",
            "major_queries": [{"major": major, "question": question, "search_question": search}],
        }
        vietnamese = "Ngành Kỹ thuật phần mềm dạy thiết kế, phát triển và kiểm thử phần mềm [1]."
        english = "The Software Engineering program teaches software design, development, and testing [1]."
        prompts = []

        def answer(prompt):
            prompts.append(prompt.to_messages()[0].content)
            return english if "Correct the language" in prompts[-1] else vietnamese

        self.db.model.return_value = GroundedModelStub(answer)
        response = self.db.client.post("/questions/stream", json={"question": question, "request_id": str(uuid4())})
        self.assertEqual(response.status_code, 200, response.text)
        frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        result = frames[-1]["response"]
        self.assertEqual(result["answer"], english)
        self.assertEqual(len(result["sources"]), 1)
        self.assertEqual(len(prompts), 2)
        self.assertTrue(all("entire answer in en." in prompt for prompt in prompts))
        self.assertNotIn(vietnamese, response.text)

        # A clear language request at the end of an English question wins over
        # detection of the question itself. It does not change the search language.
        explicit = question + " Please answer in Vietnamese."
        self.structured.invoke.return_value.update(
            standalone_query=explicit, requested_answer_language="vi",
        )
        prompts.clear()
        with patch("rag.retrieval.embed_query", return_value=[1.] + [0.] * 767) as embed:
            switched = self.ask(explicit)
        embed.assert_called_once_with(search)
        self.assertIn(vietnamese, switched["answer"])
        self.assertEqual(len(prompts), 1)
        self.assertIn("entire answer in vi.", prompts[0])

        self.structured.invoke.return_value.update(standalone_query=question, requested_answer_language=None)
        self.db.model.return_value = GroundedModelStub(lambda _: vietnamese)
        unavailable = self.ask(question)
        self.assertIn("could not be generated in the requested language", unavailable["answer"])
        self.assertEqual(unavailable["sources"], [])

    def test_bilingual_program_facts_are_read_from_labeled_pdf_fields(self):
        with self.db.sessions() as session:
            rows = [
                "Tổng quan\nKỹ thuật phần mềm là ngành học đào tạo kỹ năng phát triển phần mềm.",
                "Mã ngành\n7480999\nKỳ nhập học\n2026\nThời gian đào\n"
                "tạo\n3,5 năm\nTổ hợp môn xét tuyển\nA00 A01",
            ]
            session.add(Document(
                filename="program.pdf", mime_type="application/pdf", is_active=True,
                chunks=[Chunk(
                    chunk_index=index, content=content, page_start=1, page_end=1,
                    embedding=[1.] + [0.] * 767,
                ) for index, content in enumerate(rows)],
            ))
            session.commit()

        question = "What is the major code and training duration for Software Engineering at Van Lang\nUniversity?"
        self.structured.invoke.return_value = {
            "action": "search", "standalone_query": question, "answer_language": "vi",
            "requested_answer_language": "vi",
            "major_queries": [{"major": "Software Engineering", "question": question}],
        }
        self.db.model.reset_mock()
        direct = self.ask(question)
        self.assertIn("The major code is 7480999", direct["answer"])
        self.assertIn("3.5 years", direct["answer"])
        self.assertEqual([source["page_start"] for source in direct["sources"]], [1])

        explicit = question + " Please answer in Vietnamese."
        self.structured.invoke.return_value.update(
            standalone_query=explicit, requested_answer_language="vi",
        )
        response = self.db.client.post("/questions/stream", json={"question": explicit, "request_id": str(uuid4())})
        self.assertEqual(response.status_code, 200, response.text)
        frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        result = frames[-1]["response"]
        self.assertIn("Mã ngành là 7480999", result["answer"])
        self.assertIn("3,5 năm", result["answer"])
        self.assertEqual([source["page_start"] for source in result["sources"]], [1])

    def test_verified_generation_scopes_single_line_evidence_and_rejects_extra_figures(self):
        from rag.question_outcomes import Outcome, Resolution
        from rag.retrieval import RetrievedChunk
        from rag.verified_generation import generate_verified

        doc, version = uuid4(), uuid4()
        sources = [RetrievedChunk(uuid4(), doc, "program.pdf", i, text, .12, i+1, i+1,
                                  source_file_version_id=version)
                   for i, text in enumerate(["Unrelated details", "Thời gian đào tạo: 4 năm (8 học kỳ)"])]
        target = "The program lasts 4 years [2]."

        def generator(prompt):
            messages = prompt.to_messages()
            self.assertIn("English", messages[0].content)
            self.assertNotIn("Unrelated details", messages[-1].content)
            self.assertIn("[2] program.pdf", messages[-1].content)
            self.assertIn("4 năm (8 học kỳ)", messages[-1].content)
            return render_fields(prompt) if valid else "The program lasts 4 years (9 semesters) [2]."

        self.db.model.return_value = GroundedModelStub(generator)
        for valid in (False, True):
            answer, resolution = generate_verified(
                "Thời gian đào tạo là bao lâu? Trả lời bằng tiếng Anh.", target, sources,
                Resolution(Outcome.ANSWERED), "en", False, None,
            )
            self.assertEqual(answer, target if valid else no_context_message("en"))
            self.assertEqual(resolution.outcome, Outcome.ANSWERED if valid else Outcome.INSUFFICIENT)

    def test_facet_hints_use_retrieved_course_names_only_when_requested(self):
        from rag.major_answers import _facet_guidance

        blocks = {5: "2. Chuẩn đầu ra\nELO 1: Đọc bản vẽ", 6: "34 71ART22514 Kiến trúc cảnh quan 3TC"}
        question = "Chuẩn đầu ra K36 của ngành Kiến trúc là gì?"
        self.assertNotIn("Kiến trúc cảnh quan", _facet_guidance(question, blocks))
        hints = _facet_guidance(question + " Nêu nội dung các học phần liên quan.", blocks)
        self.assertIn("Chuẩn đầu ra — [5]", hints)
        self.assertIn("Kiến trúc cảnh quan [6]", hints)

    def test_revised_synthesis_must_pass_both_evidence_checks(self):
        self.seed("Ngành: Kiến trúc\n2. Chuẩn đầu ra\nELO 1: Phác thảo\n3. Nghề nghiệp")
        question = "Phân tích chuẩn đầu ra ngành Kiến trúc."
        self.plan(["Kiến trúc"], topic="Chuẩn đầu ra")
        supported = "Sinh viên có khả năng phác thảo [1]."
        for second, verdict, expected in (
            (supported, True, True), (supported, False, False), ("Có 9 chuẩn đầu ra [1].", True, False),
        ):
            with self.subTest(second=second, verdict=verdict):
                drafts = iter(["Sinh viên có thể làm việc ở nước ngoài [1].", second])
                self.db.model.return_value = GroundedModelStub(lambda _: next(drafts))
                with patch("rag.major_answers.review_claims", side_effect=[[False], [verdict]]) as reviewer:
                    result = self.ask(question)
                self.assertEqual(reviewer.call_count, 2 if second == supported else 1)
                if expected:
                    self.assertIn(supported, result["answer"])
                    self.assertNotIn("nước ngoài", result["answer"])
                else:
                    self.assertEqual(result["answer"], NO_CONTEXT_MESSAGE)
                    self.assertEqual(result["sources"], [])

    def test_requested_objective_keeps_its_own_excerpt_if_generation_only_cites_outcomes(self):
        name = "Thiết kế công nghiệp"
        question = f"Phân tích mục tiêu đào tạo và chuẩn đầu ra ngành {name}."
        objective = "Chương trình cung cấp kiến thức nền tảng về thiết kế sản phẩm và phân tích thị trường."
        with self.db.sessions() as session:
            rows = [
                (1, f"Ngành: {name}\n1. Mục tiêu\n1.1. Mục tiêu chung:\n{objective}"),
                (3, "Chuẩn đầu ra\nELO 3: Sinh viên phát triển ý tưởng, phác thảo và dựng mô hình."),
            ]
            session.add(Document(
                filename="career.pdf", mime_type="application/pdf", is_active=True,
                chunks=[Chunk(
                    chunk_index=index, page_start=page, page_end=page, content=content,
                    embedding=[1.] + [0.] * 767,
                ) for index, (page, content) in enumerate(rows)],
            ))
            session.commit()

        self.structured.invoke.return_value = {
            "action": "search", "standalone_query": question, "answer_language": "vi",
            "major_queries": [{"major": name, "question": question}],
        }

        def answer(prompt):
            context = prompt.to_messages()[1].content
            match = re.search(r"\[(\d+)\]\nFilename: career\.pdf\nChunk index: 1", context)
            self.assertIsNotNone(match)
            return f"Sinh viên phát triển ý tưởng, phác thảo và dựng mô hình [{match[1]}]."

        self.db.model.return_value = GroundedModelStub(answer)
        result = self.ask(question)
        citations_by_page = {source["page_start"]: source["citation"] for source in result["sources"]}
        self.assertEqual(set(citations_by_page), {1, 3})
        self.assertIn(f"> “{objective}” [{citations_by_page[1]}]", result["answer"])

    def test_named_curriculum_course_recovers_scope_and_reserves_both_exact_records(self):
        name = "Thiết kế công nghiệp"
        question = ("Học phần Tin học ứng dụng 2 thuộc ngành Thiết kế công nghiệp có bao nhiêu tín chỉ "
                    "và học kỳ nào? Trích cả phần mô tả.")
        self.structured.invoke.return_value = {"action": "search", "standalone_query": question}
        with self.db.sessions() as session:
            rows = [
                (1, f"Ngành: {name}", [1., 0.]),
                (20, "27 71DGAP20012 Tin học ứng dụng 2TC\\nPhotoshop.", [1., 0.]),
                (23, "41 71DGAP30022 Tin học ứng dụng 2 2TC\\nSolidWorks, lắp ráp và kiểm tra động học.", [0.1, 0.99]),
                (35, "23 4 71DGAP30022 Tin học ứng dụng 2 2 60 BB Không Không", [0.1, 0.99]),
            ]
            session.add(Document(filename="curriculum.pdf", mime_type="application/pdf", is_active=True,
                                 chunks=[Chunk(chunk_index=i, content=content, page_start=page, page_end=page,
                                               embedding=vector + [0.] * 766)
                                         for i, (page, content, vector) in enumerate(rows)]))
            session.commit()

        def answer(prompt):
            context = prompt.to_messages()[1].content.split("\\n\\nQuestion:", 1)[0]
            self.assertNotIn("Photoshop", context)
            self.assertIn("23 4 71DGAP30022", context)
            self.assertIn("SolidWorks", context)
            return "Học phần Tin học ứng dụng 2 có 2 tín chỉ và được dạy vào học kỳ 4 [1][2]."

        self.db.model.return_value = GroundedModelStub(answer)
        result = self.ask(question)
        self.assertEqual({source["page_start"] for source in result["sources"]}, {23, 35})
