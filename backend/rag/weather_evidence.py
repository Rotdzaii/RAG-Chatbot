"""Verify observations and reject incompatible temperatures in a forecast."""
from datetime import datetime, timedelta
import re
import unicodedata
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx

from rag.extraction import extract_text


_WEATHER = re.compile(r"\b(?:thời tiết|dự báo|weather|forecast)\b", re.I)
_LOCATION = re.compile(r"^#{1,6}\s*(?:thời tiết (?:cho|tại|ở)|weather (?:for|in))\s+(.+)", re.I)
_MONTHS = "january february march april may june july august september october november december".split()
_MONTH = "|".join(_MONTHS)
_DATE = re.compile(
    rf"\b(?:(?:20[0-9]{{2}})-(?P<iso_month>[0-9]{{2}})-(?P<iso_day>[0-9]{{2}})"
    rf"|(?P<day_first>[0-9]{{1,2}})\s+tháng\s+(?P<month_second>[0-9]{{1,2}})"
    rf"|tháng\s+(?P<month_first>[0-9]{{1,2}})\s+(?P<day_second>[0-9]{{1,2}})"
    rf"|(?P<name>{_MONTH})\s+(?P<english_day>[0-9]{{1,2}}))\b",
    re.I,
)
_METRIC = re.compile(
    r"\b(?P<kind>cao nhất|thấp nhất|cao|thấp|high(?:est)?|low(?:est)?)"
    r"\s*[:=]?\s*(?P<value>-?[0-9]+(?:[.,][0-9]+)?)\s*°?\s*(?P<unit>[cf])\b", re.I,
)
_TODAY = re.compile(r"\b(?:hôm nay|today)\b", re.I)
_TOMORROW = re.compile(r"\b(?:ngày mai|tomorrow)\b", re.I)


def _day(line: str) -> tuple[int, int] | None:
    date = _DATE.search(line)
    if date is None:
        return None
    if date["name"]:
        return _MONTHS.index(date["name"].lower()) + 1, int(date["english_day"])
    return (int(date["iso_month"] or date["month_first"] or date["month_second"]),
            int(date["iso_day"] or date["day_first"] or date["day_second"]))


def conflicting_forecast(question: str, answer: str) -> bool:
    if not _WEATHER.search(question):
        return False
    lines = answer.splitlines()
    # A provider may express one day as both 'today' and a calendar date.
    today = next((date for line in lines if _TODAY.search(line) and (date := _day(line))), "today")
    tomorrow = next((date for line in lines if _TOMORROW.search(line) and (date := _day(line))), "tomorrow")
    scope = (None, None)
    temperatures: dict[tuple, float] = {}
    for raw in lines:
        line = raw.replace("*", "").strip()
        location, day = scope
        if heading := _LOCATION.match(line):
            location, day = heading[1].strip(" :").casefold(), None
        day = _day(line) or (today if _TODAY.search(line) else tomorrow if _TOMORROW.search(line) else day)
        scope = location, day
        if day is None:
            continue
        for metric in _METRIC.finditer(line):
            value = float(metric["value"].replace(",", "."))
            celsius = (value - 32) * 5 / 9 if metric["unit"].lower() == "f" else value
            high = metric["kind"].lower().startswith(("cao", "high"))
            previous = temperatures.setdefault((*scope, high), celsius)
            # Allow conversion/rounding when a source publishes both units.
            if abs(previous - celsius) > 0.6:
                return True
    return False


_CURRENT_WEATHER = re.compile(r"\b(?:hiện tại|bây giờ|current(?:ly)?|right now)\b", re.I)
_FORECAST_REQUEST = re.compile(r"\b(?:dự báo|forecast|ngày mai|tomorrow|tuần tới|next week)\b", re.I)
_AUTHORITY_NAME = re.compile(
    r"\b(?:trung tâm dự báo (?:khí tượng th(?:ủy|uỷ) văn|kttv) quốc gia"
    r"|national cent(?:er|re) for hydrometeorological forecasting)\b", re.I,
)
_SOURCE_REFERENCE = re.compile(r"https?://[^\s<>]+|\b(?:[a-z0-9-]+\.)+[a-z]{2,}\b", re.I)
_OFFICIAL_HOSTS = {"kttv.gov.vn", "www.kttv.gov.vn"}
_STATION_DIRECTORY = "https://kttv.gov.vn/KttvsiteE/vi-VN/1/index.html"
_STATION_LINK = re.compile(r"""<a\b[^>]*\bhref=["']([^"']+)["'][^>]*>([^<]{1,100})</a\s*>""", re.I)
_STATION_PATH = re.compile(r"/(?:kttvsitee?|kttv)/vi-VN/1/[a-z0-9-]+-w[0-9]+\.html", re.I)
_TIMESTAMP = re.compile(r"Cập nhật:\s*([0-9]{1,2})h([0-9]{2})?\s+([0-9]{1,2}/[0-9]{1,2}/[0-9]{4})")
_TEMPERATURE = re.compile(r"(?:^|\n)Nhiệt độ\s*:\s*(-?[0-9]{1,2}(?:[.,][0-9]+)?)\s*°C\b")
_HUMIDITY = re.compile(r"(?:^|\n)Độ ẩm\s*:\s*([0-9]{1,3})(?:\s*%)?(?=\n|$)")
_CONDITION = re.compile(r"(?:^|\n)Thời tiết\s*:\s*([^\n]{1,120})")
_ICT = ZoneInfo("Asia/Ho_Chi_Minh")
_MAX_BULLETIN_AGE = timedelta(hours=3)
_MAX_BULLETIN_BYTES = 512 * 1024


def requires_current_observation(question: str) -> bool:
    intent = _AUTHORITY_NAME.sub("", unicodedata.normalize("NFC", question))
    return bool(_WEATHER.search(intent) and _CURRENT_WEATHER.search(intent) and not _FORECAST_REQUEST.search(intent))


def _official_station_url(link: str) -> str | None:
    try:
        parts = urlsplit(link)
        if (parts.scheme == "https" and parts.netloc.lower() in _OFFICIAL_HOSTS
                and _STATION_PATH.fullmatch(parts.path)):
            return "https://" + parts.netloc.lower() + parts.path
    except ValueError:
        return None
    return None


def _location_words(text: str) -> str:
    ascii_text = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in ascii_text if not unicodedata.combining(c))))


def _station_matches(label: str, question: str) -> bool:
    words = f" {_location_words(question)} "
    names = (_location_words(name) for name in re.split(r"[()]", label))
    names = (re.sub(r"^(?:tp|thanh pho|tinh)\s+", "", name) for name in names)
    return any(name and f" {name} " in words for name in names)


def _read_bulletin(url: str) -> bytes | None:
    body = bytearray()
    with httpx.stream("GET", url, timeout=6.0, follow_redirects=False) as response:
        response.raise_for_status()
        if "text/html" not in response.headers.get("content-type", "").lower():
            return None
        for chunk in response.iter_bytes():
            if len(body) + len(chunk) > _MAX_BULLETIN_BYTES:
                return None
            body.extend(chunk)
    return bytes(body)


def _render_observation(
    question: str, raw: bytes, now: datetime, *, answer_language: str | None = None,
) -> str | None:
    html = raw.decode("utf-8-sig")
    station = re.search(r"<h1\b[^>]*>\s*Thời tiết\s+([^<]{1,100})</h1\s*>", html, re.I)
    if station is None:
        return None
    location = extract_text(station[1].encode(), "text/html")
    if not _station_matches(location, question):
        return None
    # Parse only the current-reading list. The page also contains navigation,
    # daily forecasts, and forecasts with their own timestamps.
    current = re.search(r">\s*Thời tiết hiện tại\s*</a\s*>([\s\S]*?)</ul\s*>", html[station.end():], re.I)
    if current is None:
        return None
    block = extract_text(current[1].encode(), "text/html")
    time, temp = _TIMESTAMP.search(block), _TEMPERATURE.search(block)
    if time is None or temp is None:
        return None
    updated = datetime.strptime(time[3], "%d/%m/%Y").replace(
        hour=int(time[1]), minute=int(time[2] or 0), tzinfo=_ICT,
    )
    if not timedelta() <= now - updated <= _MAX_BULLETIN_AGE:
        return None
    humidity, condition = _HUMIDITY.search(block), _CONDITION.search(block)
    rh = int(humidity[1]) if humidity and int(humidity[1]) <= 100 else None
    stamp = updated.strftime("%H:%M, %d/%m/%Y")
    language = answer_language or ("en" if re.search(r"\bweather\b", question, re.I) else "vi")
    if language == "ja":
        detail = f"、湿度{rh}%" if rh is not None else ""
        return f"{location}の観測値（ベトナム時間{stamp}更新）：{temp[1]}℃{detail}。"
    if language == "en":
        detail = f", humidity {rh}%" if rh is not None else ""
        return f"Observation for {location}, updated at {stamp} (Vietnam time): {temp[1]}°C{detail}."
    if language != "vi":
        return None
    detail = f", độ ẩm {rh}%" if rh is not None else ""
    sky = f" {condition[1].strip().rstrip('.')}." if condition else ""
    return f"Quan trắc tại {location}, cập nhật lúc {stamp} (giờ Việt Nam): {temp[1]}°C{detail}.{sky}"


def _allows_official_source(question: str) -> bool:
    for reference in _SOURCE_REFERENCE.findall(question):
        try:
            host = urlsplit(reference if "://" in reference else f"//{reference}").hostname
        except ValueError:
            return False
        if host not in _OFFICIAL_HOSTS and reference.casefold() != "tp.hcm":
            return False
    return True


def official_current_observation(
    question: str, *, answer_language: str | None = None,
) -> tuple[str, str] | None:
    """Use the official directory to resolve an unambiguous location independently of web search."""
    if not _allows_official_source(question):
        return None
    try:
        raw = _read_bulletin(_STATION_DIRECTORY)
        if not raw:
            return None
        stations = {
            url for link, label in _STATION_LINK.findall(raw.decode("utf-8-sig"))
            if (url := _official_station_url(urljoin(_STATION_DIRECTORY, link)))
            and _station_matches(extract_text(label.encode(), "text/html"), question)
        }
    except (httpx.HTTPError, ValueError):
        return None
    if len(stations) == 1:
        return verified_current_observation(question, list(stations), answer_language=answer_language)
    return None


def verified_current_observation(
    question: str, citations: list[str], *, answer_language: str | None = None,
) -> tuple[str, str] | None:
    """Render only current measurements from a cited, location-matched station."""
    if not _allows_official_source(question):
        return None
    stations = dict.fromkeys(url for link in citations if (url := _official_station_url(link)))
    for url in list(stations)[:2]:
        try:
            raw = _read_bulletin(url)
            if raw and (answer := _render_observation(question, raw, datetime.now(_ICT), answer_language=answer_language)):
                return answer, url
        except (httpx.HTTPError, ValueError):
            continue
    return None
