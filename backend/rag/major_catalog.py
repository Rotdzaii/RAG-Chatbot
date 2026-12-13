"""Major identities supported by the opening declaration of current source documents."""

from dataclasses import dataclass, field
import re
import unicodedata
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from rag.models import Chunk, Document
from rag.retrieval import RetrievedChunk, active_document_scope
from rag.source_metadata import RetrievalFilters
from rag.question_drafts import cancellable_search


# Recognize the structured header of a program sheet and the opening definition
# of a VLU program overview. Never scan body text for mentions of other majors.
_HEADER = re.compile(
    r"\A(?:(?:nguồn thử nghiệm:|trang giới thiệu ngành |chương trình đào tạo\b)[^\n]*\n)?"
    r"(?:trường:[^\n]*\n)?(?:(?:tên )?ngành(?: đào tạo)?|major|program(?:me)? name)"
    r"[ \t]*[:：][ \t]*(?P<name>[^\n]+)",
    re.IGNORECASE,
)
# Official curricula may start with a numbered cover and declare the major
# farther down the same opening chunk. Require the program and school headings.
_PROGRAM_COVER = re.compile(
    r"\A(?:[ \t]*[0-9]+[ \t]*\n)?[ \t\n]*"
    r"(?:Bộ Giáo dục và Đào tạo[ \t]*\n[ \t]*)?Trường Đại học Văn Lang[ \t]*\n"
    r"(?s:.*?)^[ \t]*Chương trình đào tạo[ \t]*$"
    r"(?s:.*?)^[ \t]*(?:Tên )?Ngành(?: đào tạo)?[ \t]*[:：][ \t]*(?P<name>[^\n]+)",
    re.I | re.M,
)
# Compiled curricula have a running title, a page number and a school
# masthead. The line immediately below the program heading names the major.
_SUMMARY_COVER = re.compile(
    r"\A(?:[^\n]{1,160}\n)?(?:[ \t]*1[ \t]*\n)?"
    r"[ \t]*Trường Đại học Văn Lang(?:[ \t]*[/•][ \t]*"
    r"(?:(?:khóa|khoá) K?(?P<intake>[0-9]{2,3})|dữ liệu kiểm thử))?[ \t]*\n"
    r"[ \t]*Chương trình đào tạo[ \t]*\n[ \t]*"
    r"(?P<label>ngành[ \t]+)?(?P<name>[^\n]+?)"
    r"(?:[ \t]*[-–—][ \t]*K(?P<cohort>[0-9]{2,3})(?:[ \t]*\(nhãn bộ dữ liệu\))?)?[ \t]*$",
    re.I | re.M,
)
PROGRAM_CODE_FIELD = (
    r"(?:^|[\r\n])[ \t]*(?:mã[ \t]+(?:số[ \t]+)?ngành(?:[ \t]+đào tạo)?|(?:major|program)[ \t]+code)"
    r"[ \t]*[:：]?[ \t\r\n]*([0-9]{7})(?=$|[^\w-])"
)
_TRAILING_PROGRAM_CODE = re.compile(
    r"[ \t]+(?:mã(?: số(?: ngành)?| ngành(?: đào tạo)?)?|(?:major|program) code)"
    r"[ \t]*[:：][ \t]*([0-9]{7})[ \t]*$", re.I,
)
_OVERVIEW = re.compile(r"\Atổng quan\n(?P<name>[^\n]+?) là ngành học\b", re.IGNORECASE)
_NAME = re.compile(r"[^\W\d_][\w &\-–—()]{0,119}")
# These translations identify an already verified local program. An alias
# never adds a program to the catalog or substitutes for its source.
_ENGLISH_ALIASES = {
    "business administration": "quản trị kinh doanh",
    "software engineering": "kỹ thuật phần mềm",
    "industrial design": "thiết kế công nghiệp",
}


def major_key(name: str) -> str:
    name = unicodedata.normalize("NFC", " ".join(name.split())).casefold()
    return re.sub(r"\s*[-–—]\s*", "-", name)


def major_display_name(name: str, language: str | None) -> str:
    if language == "en":
        base = re.sub(r" (?:K\d{2,3}|20\d\d)$", "", name)
        translated = next((alias.title() for alias, key in _ENGLISH_ALIASES.items() if key == major_key(base)), base)
        return translated + name[len(base):]
    return name


def _identify_subject(content: str) -> tuple[str | None, str]:
    opening = unicodedata.normalize("NFC", content.strip()).replace("\r\n", "\n")
    match = _HEADER.match(opening) or _PROGRAM_COVER.match(opening) or _OVERVIEW.match(opening)
    if match is None:
        match = _SUMMARY_COVER.match(opening)
        if match and not (match["label"] or match["cohort"]):
            match = None
    if match is None:
        return None, "unrecognized_declaration" if opening else "empty_opening_chunk"
    name = _TRAILING_PROGRAM_CODE.sub("", match["name"]).strip()
    name = re.sub(r"[ \t]+[-–—][ \t]*K\d{2,3}$", "", name, flags=re.I)
    if not _NAME.fullmatch(name) or re.search(r"\b(?:chuyên ngành|ngành)\b", name, re.I):
        return None, "invalid_subject_name"
    if major_key(name) in {"chưa xác định", "chưa cập nhật", "đang cập nhật", "không rõ"}:
        return None, "placeholder_subject"
    # These overviews put a translation in parentheses after the program name.
    if match.re == _OVERVIEW:
        name = re.sub(r" \([^()]+\)$", "", name)
    # A sheet with several subject declarations needs manual disambiguation.
    if re.search(r"^[ \t]*(?:(?:tên )?ngành(?: đào tạo)?|major|program(?:me)? name)[ \t]*[:：]", opening[match.end():], re.I | re.M):
        return None, "multiple_declarations"
    name = _ENGLISH_ALIASES.get(major_key(name), name)
    return name[0].upper() + name[1:], "overview_definition" if match.re == _OVERVIEW else "subject_header"


def opening_fields(content: str) -> tuple[str | None, set[str]]:
    """Read only the program declaration, never an unrelated 'Mã số' in body text."""
    opening = unicodedata.normalize("NFC", content.strip()).replace("\r\n", "\n")
    match = _HEADER.match(opening) or _PROGRAM_COVER.match(opening) or _SUMMARY_COVER.match(opening)
    if not match:
        return None, set()
    numbers = set()
    if match.re == _SUMMARY_COVER:
        numbers.update(value for value in (match["intake"], match["cohort"]) if value)
    name = _TRAILING_PROGRAM_CODE.sub("", match["name"]).strip()
    if label := re.search(r"[ \t]+[-–—][ \t]*K([0-9]{2,3})$", name, re.I):
        numbers.add(label[1])
    code = _TRAILING_PROGRAM_CODE.search(match["name"])
    return code[1] if code else None, {"k" + value for value in numbers}


def subject_name(content: str) -> str | None:
    return _identify_subject(content)[0]


@dataclass
class MajorEvidence:
    name: str
    source: RetrievedChunk
    header_ids: list[UUID] = field(default_factory=list)


@dataclass
class MajorCatalog:
    majors: dict[str, MajorEvidence] = field(default_factory=dict)
    incomplete: bool = False

    def code_requests(self, question: str) -> list[tuple[str, str]]:
        """Resolve an explicit list of major + cohort pairs in the user's order."""
        text = re.sub(
            r"[?!.] (?:please answer in (?:english|vietnamese)|hãy trả lời bằng tiếng (?:anh|việt))[.!]?$",
            "", major_key(question),
        )
        if reverse := re.fullmatch(r"(?:ngành )?(.+?) (?:có )?mã (?:số )?ngành(?: đào tạo)? là (?:gì|bao nhiêu)[?!.]*", text):
            text = "mã ngành " + reverse[1]
        match = re.fullmatch(
            r"(?:mã (?:số )?ngành(?: đào tạo)?(?: của)?|(?:what (?:is|are) the )?(?:major|program) codes? (?:for|of)) "
            r"(.+?)(?: (?:lần lượt )?là (?:gì|bao nhiêu)|,? respectively)?[?!.]*", text,
        )
        if not match:
            return []
        pairs = []
        for part in re.split(r"(?<=\d)(?:, (?:và |and )?| (?:và|and) )", match[1]):
            item = re.fullmatch(
                r"(?:ngành )?(.+?) (?:(?:(?:khóa|khoá|cohort) k?|k)([0-9]{2,3})"
                r"|(?:(?:năm )?(?:tuyển sinh|nhập học)(?: năm)?|intake(?: year)?) (20[0-9]{2}))", part,
            )
            if not item:
                return []
            key = _ENGLISH_ALIASES.get(item[1], item[1])
            if not _NAME.fullmatch(key):
                return []
            entry = self.majors.get(key)
            pairs.append((entry.name if entry else key, "k" + item[2] if item[2] else item[3]))
        return pairs if any(major_key(name) in self.majors for name, _ in pairs) else []

    def mentions(self, question: str) -> list[tuple[int, int, str]]:
        # Prefer the longest match when one program name contains another.
        if not self.majors:
            return []
        keys = {name: name for name in self.majors}
        for alias, name in _ENGLISH_ALIASES.items():
            if name in self.majors:
                keys.setdefault(alias, name)
        names = "|".join(map(re.escape, sorted(keys, key=len, reverse=True)))
        matches = re.finditer(rf"(?<!\w)(?:{names})(?!\w)", major_key(question))
        return [(m.start(), m.end(), self.majors[keys[m[0]]].name) for m in matches]

    def named_in(self, question: str) -> list[str]:
        return list(dict.fromkeys(name for _, _, name in self.mentions(question)))

    def inventory_answer(self) -> tuple[str, list[RetrievedChunk]]:
        entries = [self.majors[key] for key in sorted(self.majors)]
        listing = "\n".join(f"- {entry.name} [{i}]" for i, entry in enumerate(entries, 1))
        if self.incomplete:
            answer = "Chưa đủ bằng chứng để chốt tổng số ngành vì còn tài liệu chưa xác định được ngành."
            if entries:
                answer = (
                    f"Đã xác minh {len(entries)} ngành trong kho tài liệu đang sử dụng.\n\n{listing}\n\n"
                    + answer
                )
        elif entries:
            answer = f"Kho tài liệu hiện có thông tin về **{len(entries)} ngành**.\n\n{listing}"
        else:
            answer = "Không có tài liệu đang sử dụng trong phạm vi truy vấn."
        return answer, [entry.source for entry in entries]


def read_major_catalog(session: Session, filters: RetrievalFilters | None, *,
                       inventory: list[dict] | None = None) -> MajorCatalog:
    # Include documents without chunks: silently dropping them would imply a
    # complete inventory. Counting uses text evidence and needs no embeddings.
    statement = (
        select(Document.id, Document.filename, Document.mime_type, Document.source_url,
               Chunk.id.label("chunk_id"), Chunk.content, Chunk.page_start, Chunk.page_end,
               Chunk.source_file_version_id)
        .outerjoin(Chunk, and_(Chunk.document_id == Document.id, Chunk.chunk_index == 0))
        .where(*active_document_scope(filters))
        .order_by(Document.id)
        .execution_options(yield_per=256)
    )
    catalog = MajorCatalog()
    with cancellable_search(session):
        rows = session.execute(statement)
        for row in rows:
            name, reason = _identify_subject(row.content or "")
            if inventory is not None:
                inventory.append({
                    "document_id": str(row.id), "filename": row.filename, "major": name,
                    "recognition": reason if row.chunk_id is not None else "missing_opening_chunk",
                    "chunk_id": str(row.chunk_id) if row.chunk_id is not None else None,
                    "chunk_index": 0 if row.chunk_id is not None else None, "content": row.content,
                    "page_start": row.page_start, "page_end": row.page_end,
                })
            if name is None:
                catalog.incomplete = True
                continue
            key = major_key(name)
            source = RetrievedChunk(
                chunk_id=row.chunk_id, document_id=row.id, filename=row.filename,
                chunk_index=0, content=row.content, cosine_distance=None,
                mime_type=row.mime_type, source_url=row.source_url, title=name,
                source_file_version_id=row.source_file_version_id,
                page_start=row.page_start, page_end=row.page_end,
            )
            entry = catalog.majors.setdefault(key, MajorEvidence(name, source))
            entry.header_ids.append(row.chunk_id)
    return catalog
