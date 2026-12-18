"""Language checks for generated prose, independent of retrieval language."""

import re
from locale import locale_alias
from unicodedata import normalize

from langdetect import DetectorFactory, LangDetectException
from langdetect.detector_factory import PROFILES_DIRECTORY


# The library's global factory is visible to other threads before profile
# loading completes. Build our own under the import lock. Each request gets
# a fresh detector, sharing only the fully populated language profiles.
def _load_profiles() -> DetectorFactory:
    factory = DetectorFactory()
    factory.set_seed(0)
    factory.load_profile(PROFILES_DIRECTORY)
    return factory


_PROFILES = _load_profiles()
_QUOTED_OR_NON_PROSE = re.compile(
    r"""(?s:\x60{3}.*?\x60{3})|\x60[^\x60\n]*\x60|“[^”\n]*”|「[^」\n]*」|«[^»\n]*»|"[^"\n]*"|(?m:^[ \t]*>[^\n]*)"""
    r"|https?://\S+|\[[0-9]+\]"
)
_WORD = re.compile(r"[^\W\d_]+")
_JAPANESE = re.compile(r"[\u3041-\u30fa]")
_LANGUAGE_REQUEST = re.compile(
    r"(?:^|[.!?,;:]\s*|\b(?:and|và)\s+)"
    r"(?:please\s+|(?:could|can|would) you\s+|(?:(?:cậu|bạn)\s+)?hãy\s+|(?:cậu|bạn)\s+)?"
    r"(?:(?:answer|respond|reply|explain|write)(?: this| (?:the|this) question)?\s+in"
    r"|(?:trả lời|phản hồi|giải thích|viết)(?: cho (?:tớ|mình|tôi|em))?\s+bằng"
    r"|(?:đổi|chuyển)(?: sang)?)\s+"
    r"(?P<language>[^\W\d_]+(?:[ -][^\W\d_]+){0,3}?)"
    r"(?:\s+(?:please|nhé|nha|ạ|đi))?(?=\s*(?:[.!?,;:]|$))",
    re.I | re.M,
)
_LANGUAGE_PREFIX = re.compile(r"^\s*in (?P<language>[^\W\d_]+(?: [^\W\d_]+){0,2}),", re.I)
_JAPANESE_REQUEST = re.compile(r"(?P<language>日本語|英語|ベトナム語)で(?:答えて|回答して|説明して)")
_LANGUAGE_NAMES = {
    "english": "en", "vietnamese": "vi", "japanese": "ja",
    "en": "en", "vi": "vi", "ja": "ja",
    "tiếng anh": "en", "tiếng việt": "vi", "tiếng nhật": "ja",
    "tiếng pháp": "fr", "tiếng đức": "de", "tiếng trung": "zh", "tiếng hàn": "ko",
    "tiếng tây ban nha": "es", "tiếng thái": "th",
    "日本語": "ja", "英語": "en", "ベトナム語": "vi",
}


class AnswerLanguageError(ValueError):
    """A generated answer still uses a different language after retrying."""


def explicit_answer_language(question: str) -> str | None:
    prose = _QUOTED_OR_NON_PROSE.sub(" ", normalize("NFC", question))
    matches = [*_LANGUAGE_REQUEST.finditer(prose), *_LANGUAGE_PREFIX.finditer(prose),
               *_JAPANESE_REQUEST.finditer(prose)]
    for match in sorted(matches, key=lambda item: item.start(), reverse=True):
        name = match["language"].casefold()
        if name in _LANGUAGE_NAMES:
            return _LANGUAGE_NAMES[name]
        if len(name) > 2 and (locale_name := locale_alias.get(name.replace(" ", "_"))):
            return locale_name.split("_", 1)[0].lower()
    return None


def detect_language(text: str) -> str | None:
    prose = _QUOTED_OR_NON_PROSE.sub(" ", text)
    words = _WORD.findall(prose)
    if len(_JAPANESE.findall(prose)) >= 4:
        return "ja"
    # Short answers can consist of course codes, numbers or untranslated names.
    if len(words) < 4 or sum(map(len, words)) < 18:
        return None
    try:
        detector = _PROFILES.create()
        detector.append(prose)
        results = detector.get_probabilities()
        if not results:
            return None
        best = results[0]
    except LangDetectException:
        return None
    return best.lang if best.prob >= 0.98 else None


def wrong_language(text: str, expected: str | None) -> bool:
    if expected is None:
        return False
    actual = detect_language(text)
    return actual is not None and actual != expected


def language_error_message(language: str | None) -> str:
    return {
        "vi": "Chưa thể tạo câu trả lời đúng ngôn ngữ. Bạn có thể thử lại.",
        "ja": "指定された言語で回答できませんでした。もう一度お試しください。",
    }.get(language or "vi", "The answer could not be generated in the requested language. Please try again.")
