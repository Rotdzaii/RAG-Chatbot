"""Associate explicit course names and identifiers with their program mentions."""
from dataclasses import dataclass
import re

from rag.major_catalog import MajorCatalog, major_key
from rag.query_contract import MajorQuery

COURSE_ID = re.compile(r"(?<![\w-])(?:\d{1,3})?[a-z]{2,12}[-_]?\d{3,10}(?:[-_][a-z0-9]+)?(?![\w-])", re.I)
_SUBJECT = r"(?:học phần|môn học|môn|courses?|subjects?)"
_JOIN = re.compile(rf"(?:\s*[,;&]\s*|\s+(?:và|với|and)\s+)(?:{_SUBJECT}\s+)?", re.I)
_LIST = re.compile(
    rf"\b{_SUBJECT}\s+(?:mã\s+)?(.+?)(?=\s+(?:(?:thuộc|của|ở|trong|bên) (?:hai )?ngành\b|"
    r"(?:thuộc|của|ở|trong|bên|of|in|for)\s*"
    r"(?:(?:hai )?ngành|major|program)?\s*$|có (?:bao nhiêu|mấy)|được (?:bố trí|dạy|xếp))|$)"
)


def course_key(value: str) -> str:
    return major_key(value).replace("khoá", "khóa").strip(" .:;“”\"")


def is_course_code(value: str) -> bool:
    return bool(COURSE_ID.fullmatch(value))


@dataclass(frozen=True)
class CourseRequest:
    title: str = ""
    code: str = ""


def _read_list(text, pattern, titles):
    """Protect full titles before looking for list separators, including 'and'."""
    text = re.sub(r"(?:\s+(?:và|and|còn)|[,;])\s*(?:ngành|major|program)?$", "", text)
    tokens, spans = [], []
    for match in pattern.finditer(text):
        key = match[0]
        is_code = is_course_code(key) and key not in titles
        token = CourseRequest(code=key) if is_code else CourseRequest(title=key)
        # Pair adjacent title and code, including parenthesized identifiers.
        if tokens and bool(token.code) != bool(tokens[-1].code) and not (tokens[-1].code and tokens[-1].title):
            between = text[spans[-1][1]:match.start()]
            if re.fullmatch(r"[\s(:–-]*(?:mã(?: học phần)?\s*:?\s*)?", between):
                prev = tokens.pop()
                start, _ = spans.pop()
                token = CourseRequest(token.title or prev.title, token.code or prev.code)
                tokens.append(token)
                spans.append((start, match.end()))
                continue
        tokens.append(token)
        spans.append(match.span())
    # Retain explicitly named unknown members of a list as missing evidence.
    listing = _LIST.search(text)
    if listing:
        start, end = listing.span(1)
        pieces, offset = [], start
        for i, (left, right) in enumerate(spans):
            if left >= start and right <= end:
                pieces.extend((text[offset:left], f"\x00{i}\x00"))
                offset = right
        pieces.append(text[offset:end])
        parts = _JOIN.split("".join(pieces))
        if len(parts) > 1 or not tokens:
            ordered = []
            for part in parts:
                part = part.strip(" .“”\"()")
                if item := re.fullmatch(r"\x00(\d+)\x00", part):
                    ordered.append(tokens[int(item[1])])
                elif re.fullmatch(r"[\w ()/-]{2,100}", part):
                    ordered.append(CourseRequest(title=part))
                else:
                    break
            else:
                if all(item in ordered for item in tokens):
                    tokens = ordered
    if any(re.match(r"\s+\d+\b", text[end:]) for _, end in spans):
        return []
    return list(dict.fromkeys(tokens))


def course_requests(question: str, catalog: MajorCatalog, parts: tuple[MajorQuery, ...],
                    titles: dict[str, str], codes: set[str]) -> list[list[CourseRequest]] | None:
    """None means no matching table. An empty result means the pairing is ambiguous."""
    text = major_key(question).replace("khoá", "khóa").replace("\x00", " ")
    known = {key for key in titles.keys() | codes if key in text}
    if not known:
        return None
    terms = sorted(known | {m[0] for m in COURSE_ID.finditer(text)}, key=len, reverse=True)
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, terms)) + r")(?!\w)")
    if not pattern.search(text):
        return None

    mentions = []
    for start, end, name in catalog.mentions(text):
        for index, part in enumerate(parts):
            label, base = major_key(part.major), major_key(name)
            if label == base or label.startswith(base + " "):
                mentions.append((start, end, index))
                break
    # A course name can also start with a program name. Prefer explicit major
    # markers or an adjacent cohort over incidental mentions in course titles.
    explicit = [m for m in mentions if re.search(r"\b(?:ngành|major|program)\s+$", text[:m[0]])
                or re.match(r"[\s(-]+(?:(?:khóa|cohort)\s*)?k?\d{2,3}\b", text[m[1]:])]
    if len({m[2] for m in explicit}) == len(parts):
        mentions = explicit
    if len(parts) == 1 or len(mentions) < 2:
        shared = _read_list(text, pattern, titles)
        return [shared for _ in parts] if shared and len(shared) <= 12 else None
    # Course lists can precede or follow a major. Use the original text rather
    # than relying on the order or completeness of the planner's subquestions.
    gaps = [text[:mentions[0][0]]]
    gaps.extend(text[left[1]:right[0]] for left, right in zip(mentions, mentions[1:]))
    gaps.append(text[mentions[-1][1]:])
    lists = [_read_list(gap.strip(), pattern, titles) for gap in gaps]
    populated = [i for i, items in enumerate(lists) if items]
    if not populated:
        return None
    if {m[2] for m in mentions} != set(range(len(parts))):
        return []
    result = [[] for _ in parts]
    if len(populated) == 1 and populated[0] in (0, len(mentions)):
        shared = lists[populated[0]]
        if re.search(r"\b(?:lần lượt|tương ứng|respectively)\b", text):
            if len(shared) != len(mentions):
                return []
            for (_, _, index), req in zip(mentions, shared):
                result[index].append(req)
        else:
            result = [shared for _ in parts]
    elif bool(lists[0]) != bool(lists[-1]):
        before = bool(lists[0])
        for (_, _, index), reqs in zip(mentions, lists[:-1] if before else lists[1:]):
            result[index].extend(reqs)
    if not all(result) or any(len(items) > 12 for items in result):
        return []
    return [list(dict.fromkeys(items)) for items in result]
