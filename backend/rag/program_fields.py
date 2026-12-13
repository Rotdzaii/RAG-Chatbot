"""Extract declared program fields independently of their order on the page.

These are labels, not document templates. A bare number, filename, course
title or passing mention of a program is not an identity declaration.
"""
from dataclasses import dataclass, field
import re
import unicodedata


NAME = re.compile(r"[^\W\d_][\w &\-–—()]{0,119}")
ENGLISH_ALIASES = {
    "business administration": "quản trị kinh doanh",
    "software engineering": "kỹ thuật phần mềm",
    "industrial design": "thiết kế công nghiệp",
}
# This pattern is also used for PostgreSQL lexical retrieval.
PROGRAM_CODE_FIELD = (
    r"(?:^|[\r\n;|•])[ \t]*(?:mã[ \t]+(?:số[ \t]+)?ngành(?:[ \t]+đào tạo)?|(?:major|program(?:me)?)[ \t]+code)"
    r"[ \t]*[:：|]?[ \t\r\n]*([0-9]{7})(?=$|[^\w-])"
)


def major_key(name: str) -> str:
    name = unicodedata.normalize("NFC", " ".join(name.split())).casefold()
    return re.sub(r"\s*[-–—]\s*", "-", name)


_LABELS = {
    "code": r"mã (?:số )?ngành(?: đào tạo)?|(?:major|program(?:me)?) code",
    "name": r"(?:tên )?ngành(?: đào tạo)?|major(?: name)?|program(?:me)? name",
    "cohort": r"(?:khóa|khoá)(?: đào tạo| tuyển sinh| học)?|cohort",
    "intake": r"(?:năm )?(?:tuyển sinh|nhập học)(?: năm)?|intake(?: year)?",
}
# Some PDF extractors collapse columns into a single line. A new labeled
# value can start here, but an ordinary space within a name cannot split it.
_INLINE_LABEL = re.compile(r"(?<!\S)(?:" + "|".join(_LABELS.values()) + r")\s*[:=]", re.I)
_FIELD = re.compile(
    r"^(?:" + "|".join(f"(?P<{kind}>{label})" for kind, label in _LABELS.items()) +
    r")(?=$|[\s:=|–—-])(?P<sep>\s*(?:[:=|–—-]\s*)?)(?P<value>.*)$", re.I,
)
_INLINE_CODE = re.compile(
    r"\s+(?:[-–—]\s*)?(?:mã(?: số(?: ngành)?| ngành(?: đào tạo)?)?|(?:major|program(?:me)?) code)"
    r"\s*[:=]?\s*(\d{7})\s*[.;]?$", re.I,
)
_SUFFIX = re.compile(r"(?:\s*[-–—]\s*|\s+|\s*\()K\s*(\d{2,3})\)?(?:\s*\(nhãn bộ dữ liệu\))?$", re.I)
_COHORT = re.compile(r"K?\s*(\d{2,3})(?:\s*\((20\d\d)\))?[.,]?$", re.I)
_SCHOOL = re.compile(r"^(?:trường (?:đại học|cao đẳng)|đại học|university of)\b| university$", re.I)
_PROGRAM = re.compile(r"^(?:chương trình đào tạo|curriculum|training program(?:me)?)(?:$|[\s:])", re.I)
_OVERVIEW = re.compile(r"\Atổng quan\n(?P<name>[^\n]+?) là ngành học\b", re.I)
_PREFIX = re.compile(
    r"^(?:[•▪●*–—-]\s*|(?:\d+(?:\.\d+)*|[IVXLCDM]+|[A-Z])[.)]\s+)", re.I,
)
_SECTION_NUMBER = re.compile(
    r"^(?:(?:phần|chương|mục|section|chapter)\s+)?(?:\d+(?:\.\d+)*|[IVXLCDM]+)"
    r"\s*(?:[.:)–—-]\s*|\s+)", re.I,
)
_INVALID = {"chưa xác định", "chưa cập nhật", "đang cập nhật", "không rõ", "thông tin chung"}


@dataclass
class ProgramFields:
    names: dict[str, str] = field(default_factory=dict)
    codes: set[str] = field(default_factory=set)
    cohorts: set[str] = field(default_factory=set)
    intakes: set[str] = field(default_factory=set)
    curriculum: bool = False
    direct: bool = False
    overview: bool = False
    excluded: bool = False
    headings: list[tuple[str, str]] = field(default_factory=list)

    def add_name(self, value: str) -> None:
        code = _INLINE_CODE.search(value)
        if code:
            value = value[:code.start()].strip()
        suffix = _SUFFIX.search(value)
        if suffix:
            value = value[:suffix.start()].strip()
        if not NAME.fullmatch(value) or re.search(r"\bngành\b", value, re.I):
            return
        key = major_key(value)
        if key in _INVALID:
            return
        value = ENGLISH_ALIASES.get(key, value)
        # Prefer a mixed-case label over a repeated all-caps title.
        key = major_key(value)
        if value.isupper() and " " in value:
            self.names.setdefault(key, value.capitalize())
        else:
            self.names[key] = value[0].upper() + value[1:]
        if code:
            self.codes.add(code[1])
        if suffix:
            self.cohorts.add("k" + suffix[1])

    def add_field(self, kind: str, label: str, value: str) -> None:
        if kind == "name":
            self.add_name(value)
        elif kind == "code":
            if re.match(r"[0-9]{7}(?=$|[^\w-])", value):
                # A second distinct code in the same cell is ambiguous too.
                self.codes.update(re.findall(r"(?<![\w-])[0-9]{7}(?![\w-])", value))
        elif kind == "cohort":
            if match := _COHORT.fullmatch(value):
                self.cohorts.add("k" + match[1])
                if match[2] and "tuyển sinh" in label.casefold():
                    self.intakes.add(match[2])
        elif kind == "intake" and re.fullmatch(r"20\d\d[.]?", value):
            self.intakes.add(value[:4])


# Section boundaries, not merely the immediately preceding line, determine
# whether a declaration can contribute to the program's identity.
_EXCLUDED = re.compile(
    r"^(?:phụ lục|appendix|ví dụ|minh h[oọ]a|mẫu (?:đơn|phiếu)|hướng dẫn (?:điền|ghi)"
    r"|(?:tài liệu |thông tin )?tham khảo|examples?|illustration|sample form|references?|bibliography)\b", re.I,
)
_PROGRAM_HEADING = re.compile(
    r"^[ \t]*(?:lưu đồ )?chương trình (?:môn học|đào tạo) ngành[ \t]+"
    r"(?P<name>[^\n]{1,120}?)[ \t]*[-–—][ \t]*K(?P<number>[0-9]{2,3})[ \t]*$", re.I | re.M,
)
_MAIN = re.compile(
    r"^(?:chương trình đào tạo|curriculum|training program(?:me)?|"
    r"thông tin (?:chung (?:về )?)?(?:chương trình đào tạo|ngành đào tạo)|"
    r"program(?:me)? information)(?:\s*[:.])?$", re.I,
)


def declaration_text(text: str, excluded: bool = False) -> tuple[str, bool]:
    """Only for field recognition. Never rewrite the source used for quoting."""
    output = []
    for line in text.splitlines():
        heading = _SECTION_NUMBER.sub("", _PREFIX.sub("", line.strip()))
        # An appendix can be the actual curriculum. Resume at its explicit
        # program heading, never merely at a new page or at a field label.
        if _EXCLUDED.match(heading):
            excluded = True
        elif _MAIN.fullmatch(heading) or _PROGRAM_HEADING.fullmatch(heading):
            excluded = False
        if not excluded:
            output.append(line)
    return "\n".join(output), excluded


def field_label(text: str) -> str | None:
    match = _FIELD.fullmatch(text)
    if match and not match["value"]:
        return next(k for k in _LABELS if match[k])
    return None


def valid_field_row(labels: list[str], values: list[str]) -> bool:
    """Validate every column independently before trusting alignment."""
    kinds = [field_label(label) for label in labels]
    if (len(labels) != len(values) or len(set(kinds)) != len(kinds)
            or None in kinds or not {"name", "code"}.issubset(kinds)):
        return False
    for kind, value in zip(kinds, values):
        if kind == "name" and (not NAME.fullmatch(value) or _FIELD.match(value)):
            return False
        if kind == "code" and not re.fullmatch(r"[0-9]{7}", value):
            return False
        if kind == "cohort" and not _COHORT.fullmatch(value):
            return False
        if kind == "intake" and not re.fullmatch(r"20[0-9]{2}", value):
            return False
    return True


def _flat_tables(cells: list[str]) -> list[str]:
    """Recover header-then-value tables, including repeated complete rows."""
    result = []
    i = 0
    while i < len(cells):
        end = i
        while end < min(len(cells), i + len(_LABELS)) and field_label(cells[end]):
            end += 1
        width = end - i
        if width >= 2:
            labels = cells[i:end]
            while valid_field_row(labels, cells[end:end + width]):
                result.extend(f"{k.rstrip(':= ')}: {v}" for k, v in zip(labels, cells[end:end + width]))
                end += width
            if end > i + width:
                i = end
                continue
        result.append(cells[i])
        i += 1
    return result


def _join_wrapped(cells: list[str]) -> list[str]:
    # Only rejoin a broken label when its combined text matches a known
    # field and has an explicit separator, or is itself a complete label.
    result = []
    i = 0
    while i < len(cells):
        cell = cells[i]
        if i + 1 < len(cells) and len(cell) < 28:
            joined = f"{cell} {cells[i + 1]}"
            match = _FIELD.fullmatch(joined)
            if match and match.start("sep") > len(cell) and (match["sep"].strip() or not match["value"]):
                cell = joined
                i += 1
        result.append(cell)
        i += 1
    return result


def _continued_name(cells: list[str], index: int, value: str) -> str:
    # Do not consume a heading or arbitrary body text after a name. Only
    # accept short lowercase continuations bounded by the next field.
    parts = []
    for following in cells[index + 1:index + 5]:
        if _FIELD.match(following):
            return " ".join([value, *parts])
        if not following[:1].islower() or not NAME.fullmatch(following) or len(following.split()) > 5:
            break
        parts.append(following)
    return value


def _columns(line: str) -> list[str]:
    # Treat alignment spaces as column boundaries only inside a detected table.
    return [s.strip() for s in re.split(r"\|" if "|" in line else r" {2,}", line)]


def _cells(text: str) -> list[str]:
    """Map row-wise and column-wise text tables to label/value pairs."""
    lines = [line.strip(" |") for line in text.splitlines() if line.strip(" |")]
    cells = []
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        labels = _columns(line)
        if len(labels) == 2 and field_label(labels[0]) and not _FIELD.match(labels[1]):
            # Preserve a table's explicit pairing even on non-opening pages,
            # where a standalone "Major" or "Ngành" would be too weak.
            cells.append(labels[0].rstrip(":= ") + ": " + labels[1])
            continue
        if len(labels) > 1 and all(field_label(label) for label in labels):
            # Read every matching row. Taking only row one would silently
            # attribute a list of programs to the first program in the list.
            while i < len(lines):
                values = _columns(lines[i])
                if len(values) != len(labels) or any(_FIELD.match(v) for v in values):
                    break
                cells.extend(label.rstrip(":= ") + ": " + v for label, v in zip(labels, values) if v)
                i += 1
            continue
        row = re.sub(r" +", " ", line)
        for part in re.split(r"\s*(?:[;•|]|\s+/\s+)\s*", row):
            # Consume each complete label, so "Mã ngành" is never split at "ngành".
            inline = _INLINE_LABEL.finditer(part)
            next(inline, None)
            start = 0
            for label in inline:
                cells.append(part[start:label.start()].rstrip(" –—-"))
                start = label.start()
            cells.append(part[start:])
    return [cell for cell in cells if cell]


def extract_fields(text: str, *, opening: bool = True, excluded: bool = False) -> ProgramFields:
    text = unicodedata.normalize("NFKC", text).replace("\u200b", "").replace("\r\n", "\n").replace("\r", "\n")
    text, excluded = declaration_text(text, excluded)
    text = re.sub(r"[^\S\n]", " ", text.replace("\t", "|"))
    cells = _flat_tables(_join_wrapped([_PREFIX.sub("", c).strip() for c in _cells(text)]))
    result = ProgramFields(curriculum=any(_PROGRAM.match(c) for c in cells), excluded=excluded)
    result.headings = [(major_key(m["name"]), m["number"]) for m in _PROGRAM_HEADING.finditer(text)]
    school = any(_SCHOOL.search(c) for c in cells)
    if opening and (overview := _OVERVIEW.match("\n".join(cells))):
        result.add_name(re.sub(r" \([^()]+\)$", "", overview["name"]))
        result.overview = result.direct = True
    for index, cell in enumerate(cells):
        previous = cells[index - 1] if index else ""
        if school and _PROGRAM.fullmatch(previous) and _SUFFIX.search(cell) and not _FIELD.match(cell):
            result.add_name(cell)
        match = _FIELD.fullmatch(cell)
        if not match:
            continue
        kind = next(k for k in _LABELS if match[k] is not None)
        value = match["value"]
        value_index = index
        if not value and index + 1 < len(cells) and not _FIELD.match(cells[index + 1]):
            value_index += 1
            value = cells[value_index]
        if not value:
            continue
        if kind == "name":
            value = _continued_name(cells, value_index, value)
            heading = school and result.curriculum and (_PROGRAM.fullmatch(previous) or _SUFFIX.search(cell))
            # A line break can leave the last word of "Các môn chuyên ngành"
            # above a course title. A bare generic noun is too weak here.
            if not match["sep"].strip() and not heading:
                generic = match[kind].casefold() in {"ngành", "major"}
                if match["value"] or (generic and not (opening and index == 0)):
                    continue
            if opening and (index == 0 or previous.casefold().startswith(
                ("trường:", "nguồn thử nghiệm:", "trang giới thiệu ngành ")
            )):
                result.direct = True
        result.add_field(kind, match[kind], value)
    return result
