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
_PREFIX = re.compile(r"^(?:[•▪●*–—-]\s*|\d+(?:\.\d+)*[.)]\s+)")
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
        if len(labels) > 1 and all(
            (m := _FIELD.fullmatch(label)) and not m["value"] for label in labels
        ):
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


def extract_fields(text: str, *, opening: bool = True) -> ProgramFields:
    text = unicodedata.normalize("NFKC", text).replace("\u200b", "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[^\S\n]", " ", text.replace("\t", "|"))
    cells = [_PREFIX.sub("", c).strip() for c in _cells(text)]
    result = ProgramFields(curriculum=any(_PROGRAM.match(c) for c in cells))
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
        if not value and index + 1 < len(cells) and not _FIELD.match(cells[index + 1]):
            value = cells[index + 1]
        if not value or re.match(r"^(?:ví dụ|example|tham khảo|reference)\b", previous, re.I):
            continue
        if kind == "name":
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
