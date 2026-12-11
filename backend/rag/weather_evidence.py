"""Reject incompatible daily temperatures reported for the same forecast."""
import re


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
