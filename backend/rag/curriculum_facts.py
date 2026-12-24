"""Exact facts from labeled lines of validated, versioned curriculum records."""
import re

from rag.catalog_comparison import named_entries
from rag.course_tables import _same_table_page, course_table
from rag.question_outcomes import Outcome, Resolution


def _one_version(passages):
    versions = {(p.document_id, p.source_file_version_id) for p in passages}
    return len(versions) == 1 and bool(next(iter(versions))[1])



def explicit_policy(question, passages, language):
    """Cite a single unambiguous policy when all requested values occur together."""
    text = " ".join(question.casefold().split())
    english = language == "en"
    if not _one_version(passages):
        return None
    if re.search(r"except|unless|ngoại trừ|quy đổi|tuition|học phí|vắng|nghỉ|học bổng|exempt", text):
        return None
    if (re.search(r"weeks?|tuần", text) and re.search(r"semesters?|học k[ìỳ]", text)
            and not re.search(r"môn |thực tập|course|credits?|tín chỉ|internship|điều kiện|hours?|giờ|deadline|mỗi năm|per year", text)):
        pattern = (r"(\d{1,2})\s*năm\s*\(\s*(\d{1,2}) học k[ìỳ],?\s*"
                   r"mỗi học k[ìỳ](?: dài| kéo dài| gồm| có)? (\d{1,2}) tuần")
        kind = "duration"
    elif (re.search(r"gpa|điểm trung bình tích lũy", text) and re.search(r"tốt nghiệp|graduat", text)
          and re.search(r"minimum|tối thiểu|thang điểm|grading scale", text)
          and not re.search(r"other|so với|có phải|how many|bao nhiêu tín chỉ|xếp loại|ngoại ngữ|certificate|graduation requirements|credits?|tín chỉ", text)):
        pattern = r"điểm trung bình tích lũy (?:từ|tối thiểu|ít nhất) (\d(?:[,.]\d+)?)\s*/\s*(\d{1,2})\b"
        kind = "gpa"
    else:
        return None
    values = {}
    for part in passages:
        source = " ".join(part.content.casefold().split())
        if re.search("đối sánh|ví dụ|trường khác", source):
            continue
        if kind == "gpa" and not re.search(r"điều kiện (?:xét )?tốt nghiệp", source):
            continue
        for match in re.finditer(pattern, source):
            values.setdefault(match.groups(), part)
    if len(values) != 1:
        return None
    fields, source = next(iter(values.items()))
    if kind == "duration":
        years, terms, weeks = fields
        result = (f"The program spans {years} years, with {terms} semesters of {weeks} weeks each."
                  if english else f"Chương trình kéo dài {years} năm, gồm {terms} học kỳ, mỗi học kỳ {weeks} tuần.")
    else:
        value, scale = fields
        result = (f"The minimum cumulative GPA for graduation is {value.replace(',', '.')} on a {scale}-point scale."
                  if english else f"Điểm trung bình tích lũy tối thiểu để tốt nghiệp là {value}/{scale}.")
    return result[:-1] + " [1].", [source], Resolution(Outcome.ANSWERED)



def numbered_sequence(question, records, lang, top_k):
    """Resolve two numbered courses from exact titles in one scoped program."""
    if len(records) != 1 or top_k < 2 or not _one_version(records[0].passages):
        return None
    text = " ".join(question.casefold().split())
    if not (re.search(r"credits?|tín chỉ", text) and re.search(r"together|combined|in total|tổng cộng|cộng lại", text)
            and re.search(r"semester|schedul|when|học kỳ|kỳ nào", text)):
        return None
    if re.search(r"prerequisite|tuition|học phí|tiên quyết|except|excluding|ngoại trừ|phần trăm|(?:and|và) \d+ (?:and|và)|fees|hours|giờ", text):
        return None
    aliases = {"lập trình di động": "mobile programming", "anh văn": "english",
               "cơ sở dữ liệu": "databases", "hình họa": "figure drawing"}
    rows = course_table(records[0])
    pairs = []
    for row in rows:
        m = re.fullmatch(r"(.+?)\s+(\d{1,2})", row.title.casefold())
        if not m:
            continue
        for name in {m[1], aliases.get(m[1], m[1])}:
            pattern = (r"(?<!\w)" + re.escape(name) + " " + m[2] + r" (?:and|và|&) " +
                       r"(?:" + re.escape(name) + r" )?(\d{1,2})(?!\w)")
            match = re.search(pattern, text)
            if match and match[1] != m[2]:
                for second in rows:
                    if second.title.casefold() == m[1] + " " + match[1]:
                        pairs.append((row, second))
    if len(pairs) != 1:
        return None
    sources, lines, total = [], [], 0
    for row in pairs[0]:
        if len(row.terms) != 1 or len(row.credits) != 1:
            return None
        semester, passage = next(iter(row.terms.items()))
        value, credit_source = next(iter(row.credits.items()))
        if passage.chunk_id != credit_source.chunk_id or not row.code:
            return None
        if passage not in sources:
            sources.append(passage)
        ref = sources.index(passage) + 1
        total += value
        key, number = row.title.rsplit(" ", 1)
        title = aliases.get(key.casefold(), key).title() + " " + number if lang == "en" else row.title
        facts = f"semester {semester}, {value} credits" if lang == "en" else f"học kỳ {semester}, {value} tín chỉ"
        lines.append(f"{title} ({row.code.upper()}) — {facts} [{ref}].")
    refs = "".join(f"[{n+1}]" for n in range(len(sources)))
    lines.append((f"Together they carry {total} credits" if lang == "en" else f"Tổng cộng {total} tín chỉ")
                 + f" {refs}.")
    return "\n\n".join(lines), sources, Resolution(Outcome.ANSWERED)


def _named_rows(passages, text):
    for tag, item, note in named_entries(passages, text):
        row = (item.code, item.title, item.credits, int(item.semester))
        yield tag, row, note, item.source


def course_notes(question, passages, lang, budget):
    text = " ".join(question.casefold().split())
    if lang != "vi" or not _one_version(passages) or re.search(
            r"học phí|tín chỉ|điểm|học bổng|miễn|đăng ký|tổng số|thi lại|giờ|bao nhiêu tiết", text):
        return None
    rate = "trực tuyến" in text and "tỷ lệ" in text
    before = "học trước" in text and "tiên quyết" in text
    relation = "trước môn" in text and "điều kiện" in text
    if sum((rate, before, relation)) != 1:
        return None
    rows = {}
    for section, row, note, src in _named_rows(passages, text):
        if ("kế hoạch" in text and section != "plan") or ("danh mục" in text and section != "catalog"):
            continue
        rows.setdefault((row, note), src)
    if not rate and len(rows) == 1:
        ((_, title, _, _), note), source = next(iter(rows.items()))
        if before and (m := re.fullmatch(r"Tiên quyết:\s*Không\s*•\s*Học trước:\s*Trước ([^•|]+)", note, re.I)):
            line = f"{title} phải học trước {m[1].strip()}. Cột tiên quyết của {title} ghi “Không” [1]."
        elif relation and (m := re.fullmatch(r"(Học trước|Tiên quyết):\s*\[([\w-]+)\] ([^•|]+)", note, re.I)):
            line = f"Điều kiện của {title} được ghi ở mục “{m[1]}” — {m[3]} ({m[2]}) [1]."
        else:
            return None
        return line, [source], Resolution(Outcome.ANSWERED)
    if not rate or len(rows) != 2 or len({r[0] for r, _ in rows}) != 2:
        return None
    terms = {int(x) for x in re.findall(r"k[ỳì]\s+(\d+)", text)}
    sources, lines, values = [], [], []
    for ((_, title, _, term), note), source in rows.items():
        pct = re.search(r"(?:^|•\s*)Trực tuyến:\s*(\d{1,3})%(?:$| •)", note, re.I)
        if not pct or int(pct[1]) > 100 or (terms and terms != {term}):
            return None
        if source not in sources:
            sources.append(source)
        values.append(int(pct[1]))
        lines.append(f"{title} học trực tuyến {pct[1]}% [{sources.index(source)+1}].")
    if len(sources) > budget:
        return None
    diff = abs(values[0]-values[1])
    refs = "".join(f"[{i+1}]" for i in range(len(sources)))
    conclusion = f"Hai tỷ lệ chênh nhau {diff} điểm phần trăm" if diff else "Hai tỷ lệ bằng nhau"
    return " ".join(lines + [f"{conclusion} {refs}."]), sources, Resolution(Outcome.ANSWERED)


def _program_fact(passages, kind):
    if kind == "outcomes":
        return _outcome_list(passages)
    matches = {}
    for src in passages:
        text = src.content.casefold()
        if "đối sánh" in text:
            continue
        if kind == "credits":
            m = re.search(r"khối lượng kiến thức toàn khóa:\s*(\d+)\s*tín chỉ", text)
            if m:
                if m[1] not in matches or "đại cương" in text:
                    matches[m[1]] = [src]
    return next(iter(matches.items())) if len(matches) == 1 else None


def paired_plan(question, records, labels, lang, budget):
    """Use both source records in question order. Ambiguity goes to normal retrieval."""
    if len(records) != 2 or len(labels) != 2 or any(not _one_version(r.passages) for r in records):
        return None
    text = " ".join(question.casefold().split())
    if re.search(r"trợ cấp|học phí|miễn|học bổng|tỷ lệ|số tiết|tiên quyết|điểm|học trước|mô tả|"
                 r"thời lượng|điều kiện|trực tuyến|hours|fee|tuition|prerequisite|allowance|danh mục", text):
        return None
    a, b = [k.upper() for k in labels]
    en = lang == "en"
    totals = "tổng số tín chỉ" in text and not re.search(r"chuyên nghiệp|đại cương|tự chọn|học kỳ|môn|chuyên sâu", text)
    count = "chuẩn đầu ra" in text and "bao nhiêu chuẩn" in text
    if not en and (totals or count):
        pair = [_program_fact(r.passages, "credits" if totals else "outcomes") for r in records]
        if not all(pair):
            return None
        (x, p), (y, q) = pair
        if len(p) + len(q) > budget:
            return None
        if totals:
            diff = abs(int(x)-int(y))
            conclusion = f"Chênh lệch {diff} tín chỉ" if diff else "Tổng số tín chỉ không thay đổi"
            answer = f"{a} có {x} tín chỉ [1]. {b} có {y} tín chỉ [2]. {conclusion} [1][2]."
        else:
            answer = (f"{a} có {x[1]} chuẩn, từ {x[0]}1 đến {x[0]}{x[1]} [1]. "
                      f"{b} có {y[1]} chuẩn, từ {y[0]}1 đến {y[0]}{y[1]} [2].")
        if count:
            left = "".join(f"[{i+1}]" for i in range(len(p)))
            right = "".join(f"[{i+1}]" for i in range(len(p), len(p)+len(q)))
            answer = answer.replace("[2]", right).replace("[1]", left)
        return answer, p + q, Resolution(Outcome.ANSWERED)
    if not re.search(r"kỳ|semester|xếp sớm|xếp muộn", text):
        return None
    target = re.split(r"\b(?:đừng tính|không tính cả|excluding|exclude)\b", text)[0]
    pair = []
    for record in records:
        rows = {row: src for tag, row, _, src in _named_rows(record.passages, target) if tag == "plan"}
        if len(rows) != 1:
            return None
        pair.append(next(iter(rows.items())))
    (x, p), (y, q) = pair
    if x[0] != y[0] or x[1].casefold() != y[1].casefold() or not all(r[2].isdigit() for r in (x, y)):
        return None
    diff = abs(y[3]-x[3])
    earlier = a if x[3] < y[3] else b
    later = b if earlier == a else a
    if en:
        answer = (f"{x[1]} ({x[0]}) is scheduled for semester {x[3]} in {a} ({x[2]} credits) [1] "
                  f"and semester {y[3]} in {b} ({y[2]} credits) [2]. ")
        answer += (f"{earlier} takes it {diff} semester{'s' if diff != 1 else ''} earlier than {later}"
                   if diff else "Both intakes take it in the same semester")
        if "credit" in text:
            answer += " with the same credit value" if x[2] == y[2] else " with different credit values"
    else:
        answer = (f"{x[1]} ({x[0]}) được xếp ở học kỳ {x[3]} của {a}, {x[2]} tín chỉ [1] "
                  f"và học kỳ {y[3]} của {b}, {y[2]} tín chỉ [2]. ")
        answer += (f"{later} học muộn hơn {earlier} {diff} học kỳ" if diff else "Hai khóa học cùng kỳ")
        if "tín chỉ" in text:
            answer += ", số tín chỉ không đổi" if x[2] == y[2] else ", số tín chỉ khác nhau"
    return answer + " [1][2].", [p, q], Resolution(Outcome.ANSWERED)


def _outcome_list(passages):
    """Require a bounded list with consecutive codes, ignoring indicators and page overlap."""
    matched = []
    for i, p in enumerate(passages):
        heading = re.search(r"chuẩn đầu ra chương trình đào tạo\s*\(([ep]lo)\)", p.content, re.I)
        if not heading:
            continue
        prefix = heading[1].upper()
        seen, sources = [], []
        for j, part in enumerate(passages[i:], i):
            if j != i and not _same_table_page(passages[j-1], part):
                break
            raw = part.content[heading.end():] if i == j else part.content
            end = re.search(r"(?m)^\s*\d+\.\s+[^\n]+", raw)
            body = raw[:end.start()] if end else raw
            values = [int(k) for k in re.findall(rf"(?im)^[ \t]*{prefix}\s*(\d+)(?=[: ])", body)]
            if values:
                sources.append(part)
                for value in values:
                    if not seen or seen[-1] != value:
                        seen.append(value)
            if end:
                if seen and seen == list(range(1, len(seen)+1)):
                    matched.append(((prefix, len(seen)), sources))
                break
    return matched[0] if len(matched) == 1 else None


def specialization(question, passages, lang, budget):
    if (lang != "vi" or budget < 2 or not _one_version(passages)
            or not re.search(r"chuyên sâu", question, re.I) or not re.search(r"cộng|khớp", question, re.I)
            or not re.search(r"chuyên đề", question, re.I)
            or re.search(r"miễn|học phí|học kỳ|bao nhiêu tiền|ngoại trừ", question, re.I)):
        return None
    totals, choices = {}, {}
    for part in passages:
        text = part.content
        for n in re.findall(r"\bchuyên sâu\s*\((\d+) tín chỉ\)", text, re.I):
            totals[int(n)] = part
        required = re.search(r"chuyên sâu\s*/\s*(\d+) tín chỉ bắt buộc", text, re.I)
        opt = re.search(r"chuyên đề tự chọn\s*/\s*chọn (\d+) trong (\d+) học phần, tổng (\d+) tín chỉ", text, re.I)
        if not (required and opt and required.end() < opt.start()):
            continue
        def listed(block):
            return re.findall(r"(?im)^\s*[\w-]{5,18}\s*\|\s*([^|\n]+?)\s*\|\s*(\d+)\s*\|", block)
        core = listed(text[required.end():opt.start()])
        rows = listed(text[opt.end():].split("Tốt nghiệp /")[0])
        if (len(core) != 1 or core[0][0].casefold() not in question.casefold() or core[0][1] != required[1]
                or len(rows) != int(opt[2]) or not rows or len(set(rows)) != len(rows)
                or len({n for _, n in rows}) != 1 or not 0 < int(opt[1]) <= len(rows)
                or int(opt[1]) * int(rows[0][1]) != int(opt[3])):
            continue
        choices[core[0][0], int(required[1]), int(opt[1]), int(rows[0][1])] = part
    if len(totals) != 1 or len(choices) != 1:
        return None
    total, p = next(iter(totals.items()))
    (title, required, count, unit), q = next(iter(choices.items()))
    amount = required + count * unit
    conclusion = "khớp" if total == amount else "không khớp"
    answer = (f"Cơ cấu quy định {total} tín chỉ chuyên sâu [1]. {title} có {required} tín chỉ bắt buộc, "
              f"cộng {count} chuyên đề × {unit} tín chỉ [2]. Tổng là {amount} tín chỉ, {conclusion} với cơ cấu [1][2].")
    return answer, [p, q], Resolution(Outcome.ANSWERED)


def flowchart_schedule(question, passages, lang, budget):
    text = question.casefold()
    if lang != "vi" or budget < 2 or not _one_version(passages) or not all(
            k in text for k in ("lưu đồ", "kế hoạch", "kỳ")):
        return None
    if re.search(r"tín chỉ|điều kiện|học phí|trực tuyến|tiên quyết|tổng số", text):
        return None
    rows = {row: src for tag, row, _, src in _named_rows(passages, text) if tag == "plan"}
    if len(rows) != 1:
        return None
    (_, title, _, term), plan = next(iter(rows.items()))
    suffix = re.sub(r"^thiết kế (?:sản phẩm )?", "", title.casefold())
    variants = [title]
    if suffix != title.casefold() and len(suffix.split()) >= 2:
        variants.extend(["tk sp " + suffix, "thiết kế sp " + suffix, "tk " + suffix])
    matches = {}
    pattern = r"\b(?:" + "|".join(re.escape(v) for v in variants) + r")\b"
    for part in passages:
        if "lưu đồ" not in part.content.casefold():
            continue
        for line in part.content.splitlines():
            header = re.match(r"\s*HK\s*(\d+)\s+", line, re.I)
            m = re.search(pattern, line, re.I)
            if header and m and len(re.findall(r"\bHK\s*\d+", line, re.I)) == 1:
                matches[int(header[1]), m[0]] = part
    if len(matches) != 1:
        return None
    (other, label), diagram = next(iter(matches.items()))
    answer = f"Kế hoạch giảng dạy xếp {title} ở học kỳ {term} [1]. Lưu đồ ghi “{label}” ở học kỳ {other} [2]. "
    answer += ("Hai phần cùng ghi một học kỳ [1][2]." if term == other else
               "Hai phần khác nhau [1][2]. Hãy xác nhận với đơn vị học vụ trước khi đăng ký.")
    return answer, [plan, diagram], Resolution(Outcome.ANSWERED)
