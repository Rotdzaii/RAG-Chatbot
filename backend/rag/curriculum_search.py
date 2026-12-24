"""Hybrid retrieval over an already bound set of active, versioned curriculum PDFs."""
from collections import Counter
from dataclasses import replace
from math import log1p
import re
import unicodedata

from rag.qa_audit import record
from rag.qa_diagnostics import observe_search
from rag.retrieval import retrieve_chunks

_STOP = set("của em các môn học phần ngành ở có nào và với thì bao nhiêu the is in of and for how what which".split())
# Translate field names for lexical matching. Values, identifiers and course titles
# come from the current documents, never from an answer dictionary.
_FIELDS = (
    (r"teaching (?:approach|method)|instructional method|phương pháp (?:giảng )?dạy", "phương pháp giảng dạy học tập đào tạo"),
    (r"elective(?: course)? group\s*(\d+)", r"nhóm tự chọn \1"),
    (r"credit|tín chỉ", "tín chỉ"),
    (r"workload|class hours?|giờ lên lớp", "quy ước thời lượng giờ học tập lý thuyết thực hành"),
    (r"semester|intake|kỳ học|xếp sớm", "học kỳ kế hoạch giảng dạy"),
    (r"critical thinking", "tư duy phản biện"),
    (r"\bgpa\b|graduat", "điểm trung bình tích lũy tốt nghiệp"),
    (r"mobile programming", "lập trình di động"),
    (r"\bmaterials?\b", "vật liệu"),
    (r"chỉ báo|\bpi\s*\d", "chỉ báo đánh giá"),
    (r"chuẩn đầu ra|\b[ep]lo", "chuẩn đầu ra"),
    (r"giai đoạn|nền tảng|chuyên sâu", "đào tạo học kì"),
    (r"đại cương|chuyên nghiệp", "khối lượng kiến thức"),
    (r"tự chọn|elective", "chọn trong học phần"),
    (r"tiên quyết|trước môn|prerequisite", "tiên quyết học trước"),
    (r"thời gian|bao nhiêu năm|kéo dài", "thời gian đào tạo tích lũy"),
)
_CODE = re.compile(r"\b(?:\d{2}[a-z]{2,9}\d{3,9}|[a-z]{2,10}-\d{2,8})\b")
_APPENDIX = re.compile(r"phụ lục đối sánh|so sánh với các trường|benchmarking appendix")
_COMPARE = re.compile(r"đối sánh|trường khác|other universit|benchmark")
_TOKEN = re.compile(r"[^\W_]+(?:[./-]\d+)?")
_TABLE = re.compile(r"danh mục học phần|kế hoạch giảng dạy|[|] (?:tín chỉ|số tc) [|]")
_TERM = re.compile(r"semester|học k[ỳì]|kỳ học|kỳ nào|kỳ mấy|xếp sớm")


def normal(value):
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def tokens(value):
    return [t for t in _TOKEN.findall(value) if t not in _STOP]


def _terms(question):
    expanded = question
    for trigger, fields in _FIELDS:
        if match := re.search(trigger, question):
            expanded += " " + match.expand(fields)
    return expanded


def _features(question, passage):
    """Structural preferences supplement exact terms and embedding ranks."""
    bonus = 0
    if _APPENDIX.search(passage) and not _COMPARE.search(question):
        return -100
    if re.search(r"teaching (?:approach|method)|phương pháp (?:giảng )?dạy", question):
        if re.search(r"phương pháp (?:giảng )?dạy|phương pháp học|phương pháp đào tạo|learning\b|classroom\b", passage):
            bonus += 12
    if m := re.search(r"(?:elective(?: course)? group|nhóm (?:học phần )?tự chọn)\s*(\d+)", question):
        if re.search(r"tự chọn\s*" + m[1] + r"\b.{0,55}chọn\s+\d+\s+trong", passage):
            bonus += 13
    if re.search(r"workload|class hours?|giờ lên lớp|quy ước", question):
        if re.search(r"giờ lên lớp|giờ học tập định mức|giờ tín chỉ", passage):
            bonus += 12
    if re.search(r"tổng (?:số )?tín chỉ|tổng tích lũy|tỷ lệ|phần trăm", question):
        if re.search(r"khối lượng kiến thức toàn khóa|tổng tích lũy|chiếm tỷ lệ", passage):
            bonus += 6
    if re.search(r"giai đoạn|nền tảng|lộ trình đào tạo", question) and re.search(r"các học k[ìỳ] \d", passage):
        bonus += 7
    if re.search(r"tư duy|thinking|chuẩn đầu ra|\b[ep]lo", question) and re.search(r"\b[ep]lo\s*\d", passage):
        bonus += 4
    if re.search(r"tiên quyết|học trước|trước môn|prerequisite", question) and re.search(r"tiên quyết|học trước", passage):
        bonus += 3
    if _TERM.search(question) and _TABLE.search(passage):
        bonus += 2
    if re.search(r"weeks?|tuần|bao nhiêu học kỳ", question) and re.search(r"\d+ tuần|weeks? per", passage):
        bonus += 15
    if re.search(r"chuẩn đầu ra|outcomes?", question):
        bonus += 2 * min(8, len(set(re.findall(r"\b[ep]lo\s*\d+", passage))))
    if "lưu đồ" in question and ("lưu đồ" in passage or re.search(r"hk\s*\d", passage)):
        bonus += 20
    return bonus


def rank_passages(query, passages, vector_hits, limit):
    """BM25, rank fusion, table/description links and coverage of distinct clauses."""
    if not passages or limit < 1:
        return []
    text = [normal(c.content) for c in passages]
    counts = [Counter(tokens(t)) for t in text]
    df = Counter(k for d in counts for k in d)
    avg = max(1, sum(sum(d.values()) for d in counts) / len(counts))
    question = normal(query)
    terms = sorted(set(tokens(_terms(question))))
    idf = {t: log1p((len(counts) - df[t] + .5) / (df[t] + .5)) for t in terms}
    vector = {c.chunk_id: (i, c.cosine_distance) for i, c in enumerate(vector_hits, 1)}
    scores = []
    phrases = _TOKEN.findall(question)
    pairs = set(zip(phrases, phrases[1:]))
    for c, d, passage in zip(passages, counts, text):
        adjustment = 1.5 * (.25 + .75 * sum(d.values()) / avg)
        lexical = sum(idf[t] * 2.5 * d[t] / (d[t] + adjustment) for t in terms if d[t])
        words = _TOKEN.findall(passage)
        phrase = len(pairs.intersection(zip(words, words[1:])))
        score = lexical + 1.5 * phrase + _features(question, passage)
        if c.chunk_id in vector:
            score += 9 / (1 + .4 * (vector[c.chunk_id][0] - 1))
        if set(_CODE.findall(question)).intersection(_CODE.findall(passage)):
            score += 12
        scores.append(score)

    # Join descriptions to plan rows only on course codes actually near a
    # matching term. Do not import every code in a multi-course passage.
    anchors = set(_CODE.findall(question))
    rare = {t for t in tokens(question) if len(t) > 3 and 0 < df[t] <= max(3, len(text) // 20)}
    for idx in sorted(range(len(text)), key=scores.__getitem__, reverse=True)[:4]:
        if scores[idx] <= 0:
            continue
        for m in _CODE.finditer(text[idx]):
            row = text[idx][m.start():m.start() + 320]
            row = _CODE.split(row, maxsplit=2)[1]
            if rare.intersection(tokens(row)):
                anchors.add(m[0])
    if anchors:
        for i, t in enumerate(text):
            if anchors.intersection(_CODE.findall(t)) and _TABLE.search(t):
                scores[i] += 5
    # Lists of numbered outcomes can continue on a second chunk of one page.
    if re.search(r"bao nhiêu chuẩn|how many (?:learning )?outcomes|số (?:lượng )?chuẩn", question):
        for i, part in enumerate(text):
            if re.search(r"\b[ep]lo\s*\d+\s+\w", part) and not re.search("ma trận|matrix", part):
                scores[i] += 14
                # A continuation starting with an outcome is stronger than a
                # separate indicator section that merely mentions that outcome.
                if re.match(r"^[ep]lo\s*\d+\s+", part):
                    scores[i] += 18
    chosen = []
    covered = set()
    available = [i for i, s in enumerate(scores) if s > 0]
    while available and len(chosen) < limit:
        def gain(i):
            fresh = sum(idf[t] for t in terms if t not in covered and counts[i][t])
            return scores[i] + .75 * fresh
        best = max(available, key=gain)
        available.remove(best)
        item = passages[best]
        covered.update(counts[best])
        chosen.append(replace(item, cosine_distance=vector.get(item.chunk_id, (0, None))[1]))
    return chosen


def hybrid_search(session, records, question, search_query, top_k, filters, diagnostics):
    headers = tuple(r.cover.chunk_id for r in records)
    limit = min(20, max(10, top_k * 3))
    with observe_search(diagnostics, None, None, question, search_query,
                        candidate_limit=limit, context_budget=top_k) as trace:
        vector = retrieve_chunks(session, search_query, limit, filters=filters, subject_headers=headers)
        # Never use a cached row if a replacement changed the version mid-query.
        versions = {r.id: r.cover.source_file_version_id for r in records}
        if any(versions.get(c.document_id) != c.source_file_version_id for c in vector):
            return []
        selected = []
        base, more = divmod(top_k, len(records))
        for i, r in enumerate(records):
            matches = [v for v in vector if v.document_id == r.id]
            candidates = rank_passages(question, r.passages, matches, base + int(i < more))
            selected.extend(candidates)
            record("fusion", scope=i, vectors=len(matches), chunks=[c.chunk_index for c in candidates])
        if trace is not None:
            numbers = {str(c.chunk_id): i for i, c in enumerate(selected, 1)}
            trace.record_selection(numbers)
            for candidate in trace.candidates:
                number = numbers.get(candidate["chunk_id"])
                if number and candidate["retrieved_rank"] is None:
                    candidate.update(decision="selected_lexically", citation=number)
        return selected
