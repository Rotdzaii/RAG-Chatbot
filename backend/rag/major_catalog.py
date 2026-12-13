"""Catalog and query matching based on the same program evidence as answer generation."""

from dataclasses import dataclass, field, replace
import re
from uuid import UUID

from sqlalchemy.orm import Session

from rag.program_evidence import read_program_records
from rag.program_fields import ENGLISH_ALIASES as _ENGLISH_ALIASES, NAME as _NAME, major_key, extract_fields
from rag.retrieval import RetrievedChunk
from rag.source_metadata import RetrievalFilters


# Only remove entire clauses that the cited lookup already satisfies. Keep the
# original question for language selection and any additional information needs.
_CODE_PRESENTATION = re.compile(
    r"please answer in (?:english|vietnamese)|hãy trả lời bằng tiếng (?:anh|việt)"
    r"|(?:(?:vui lòng|hãy|xin) )?(?:trích dẫn|dẫn|nêu|ghi|chỉ ra|kèm|đưa ra)(?: rõ)? "
    r"(?:nguồn(?: tài liệu)?|tài liệu|căn cứ|dẫn chứng|bằng chứng|trích dẫn|số trang)"
    r"(?: (?:để )?(?:xác định|xác nhận|chứng minh) (?:mã (?:số )?)?ngành(?: và (?:khóa|khoá))?"
    r"| (?:và |kèm )?(?:số )?trang)?"
    r"|(?:please )?(?:cite|include|provide|show) (?:(?:the|your) )?"
    r"(?:sources?|references?|citations?|evidence)(?: and (?:page numbers?|pages?))?"
)


def _code_lookup_text(question: str) -> str:
    text = major_key(question).rstrip(" ?!.")
    for boundary in reversed(list(re.finditer(r"[?!.;,]+ *", text))):
        if not _CODE_PRESENTATION.fullmatch(text[boundary.end():]):
            break
        text = text[:boundary.start()].rstrip()
    return text


def major_display_name(name: str, language: str | None) -> str:
    if language == "en":
        base = re.sub(r" (?:K\d{2,3}|20\d\d)$", "", name)
        translated = next((alias.title() for alias, key in _ENGLISH_ALIASES.items() if key == major_key(base)), base)
        return translated + name[len(base):]
    return name


def subject_name(content: str) -> str | None:
    fields = extract_fields(content)
    if len(fields.names) == 1 and (fields.direct or fields.curriculum or fields.codes):
        return next(iter(fields.names.values()))
    return None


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
        text = _code_lookup_text(question)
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
        # A complete, explicit lookup with no authoritative declaration must
        # not fall through to vector search over examples or reference forms.
        return pairs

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
    catalog = MajorCatalog()
    openings = read_program_records(session, filters, opening_only=True)
    # Most declarations fit the first chunk. Resolve only unknown, versioned
    # PDFs in a single additional streaming query, without a fixed page limit.
    pending = {r.cover.chunk_id for r in openings
               if not r.name and not r.ambiguous and r.cover and r.cover.mime_type == "application/pdf"
               and r.cover.source_file_version_id}
    expanded = {r.id: r for r in read_program_records(session, filters, headers=pending)} if pending else {}
    for initial in openings:
        record = expanded.get(initial.id, initial)
        source = record.cover
        name = record.name if not (record.mixed_versions or record.ambiguous) else None
        if inventory is not None:
            inventory.append({
                "document_id": str(record.id), "filename": record.filename, "major": name,
                "recognition": record.recognition if source else "missing_opening_chunk",
                "chunk_id": str(source.chunk_id) if source else None,
                "chunk_index": source.chunk_index if source else None,
                "content": source.content if source else None,
                "page_start": source.page_start if source else None,
                "page_end": source.page_end if source else None,
            })
        if name is None or source is None:
            catalog.incomplete = True
            continue
        key = major_key(name)
        entry = catalog.majors.setdefault(key, MajorEvidence(name, replace(source, title=name)))
        entry.header_ids.append(source.chunk_id)
    return catalog
