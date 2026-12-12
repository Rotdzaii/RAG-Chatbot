"""Language checks for generated prose, independent of retrieval language."""

import re

from langdetect import DetectorFactory, LangDetectException, detect_langs


DetectorFactory.seed = 0
_QUOTED_OR_NON_PROSE = re.compile(
    r"""(?s:\x60{3}.*?\x60{3})|\x60[^\x60\n]*\x60|“[^”\n]*”|「[^」\n]*」|«[^»\n]*»|"[^"\n]*"|(?m:^[ \t]*>[^\n]*)"""
    r"|https?://\S+|\[[0-9]+\]"
)
_WORD = re.compile(r"[^\W\d_]+")
_JAPANESE = re.compile(r"[\u3041-\u30fa]")


class AnswerLanguageError(ValueError):
    """A generated answer still uses a different language after retrying."""


def detect_language(text: str) -> str | None:
    prose = _QUOTED_OR_NON_PROSE.sub(" ", text)
    words = _WORD.findall(prose)
    if len(_JAPANESE.findall(prose)) >= 4:
        return "ja"
    # Short answers can consist of course codes, numbers or untranslated names.
    if len(words) < 4 or sum(map(len, words)) < 18:
        return None
    try:
        best = detect_langs(prose)[0]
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
