"""Take explicit type, country, and calendar constraints out of search text."""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache

from .visual import boundaries

IMAGE_TERMS = {"image", "images", "photo", "photos", "photograph", "photographs", "picture", "pictures",
               "screenshot", "screenshots"}
VIDEO_TERMS = {"video", "videos", "recording", "recordings"}
DOCUMENT_TERMS = {"document", "documents", "pdf", "pdfs", "paper", "report", "slides"}
MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
MONTHS.update({name.lower(): i for i, name in enumerate(calendar.month_abbr) if name})
MONTHS["sept"] = 9
MONTH_YEAR = re.compile(rf"\b({'|'.join(MONTHS)})\s+(20\d{{2}})\b", re.I)
ISO_DATE = re.compile(r"(?<![\w.\-])(20\d{2})-(\d{2})(?:-(\d{2}))?(?![\w.\-])")
YEAR = re.compile(r"(?<![\w.\-])(20\d{2})(?![\w.\-])")
RELATIVE_DATE = re.compile(r"\b(today|yesterday|last week|last month)\b", re.I)


@dataclass(frozen=True)
class SearchFilters:
    text: str
    kind: str = ""
    extension: str = ""
    country: str = ""
    start_date: str = ""
    end_date: str = ""

    @property
    def active(self) -> bool:
        return bool(self.kind or self.extension or self.country or self.start_date)


@lru_cache(maxsize=1)
def country_names() -> dict[str, str]:
    names = {name.casefold(): name for name, _, _ in boundaries()}
    names.update({"usa": "United States of America", "united states": "United States of America",
                  "uk": "United Kingdom", "uae": "United Arab Emirates", "south korea": "South Korea"})
    return names


@lru_cache(maxsize=1)
def country_pattern() -> re.Pattern:
    names = sorted(country_names(), key=len, reverse=True)
    return re.compile(r"(?<![\w.\-])(?:" + "|".join(map(re.escape, names)) + r")(?![\w.\-])", re.I)


def month_window(year: int, month: int) -> tuple[date, date]:
    start = date(year, month, 1)
    end = start + timedelta(days=calendar.monthrange(year, month)[1])
    return start, end


def date_window(text: str, media: bool, today: date) -> tuple[re.Match | None, tuple[date, date] | None]:
    if match := MONTH_YEAR.search(text):
        return match, month_window(int(match[2]), MONTHS[match[1].lower()])
    if match := ISO_DATE.search(text):
        year, month = int(match[1]), int(match[2])
        try:
            if match[3]:
                start = date(year, month, int(match[3]))
                return match, (start, start + timedelta(days=1))
            return match, month_window(year, month)
        except ValueError:
            return None, None
    if match := RELATIVE_DATE.search(text):
        match match[1].lower():
            case "last month":
                previous = today.replace(day=1) - timedelta(days=1)
                return match, month_window(previous.year, previous.month)
            case "last week":
                monday = today - timedelta(days=today.weekday())
                return match, (monday - timedelta(days=7), monday)
            case "yesterday":
                return match, (today - timedelta(days=1), today)
            case _:
                return match, (today, today + timedelta(days=1))
    if (match := YEAR.search(text)) and (media or text.strip() == match[1] or text[:match.start()].rstrip().endswith(" in")):
        year = int(match[1])
        return match, (date(year, 1, 1), date(year + 1, 1, 1))
    return None, None


def parse_search(query: str, today: date | None = None) -> SearchFilters:
    text = query.strip()
    kind = extension = country = ""
    words = set(re.findall(r"(?<![\w.\-])[a-z]+(?![\w.\-])", text.lower()))
    if words & IMAGE_TERMS and not words & DOCUMENT_TERMS:
        kind = "image"
        terms = IMAGE_TERMS - {"screenshot", "screenshots"}
    elif words & VIDEO_TERMS and not words & DOCUMENT_TERMS:
        kind, terms = "video", VIDEO_TERMS - {"recording", "recordings"}
    elif words & {"pdf", "pdfs", "document", "documents"}:
        kind, terms = "document", {"pdf", "pdfs", "document", "documents"}
        if words & {"pdf", "pdfs"}:
            extension = "pdf"
    else:
        terms = set()
    if terms:
        text = re.sub(r"(?<![\w.\-])(?:" + "|".join(sorted(terms)) + r")(?![\w.\-])", " ", text, flags=re.I)
    media = kind in ("image", "video")
    if kind == "image" and (match := country_pattern().search(text)):
        country = country_names()[match[0].casefold()]
        text = text[:match.start()] + " " + text[match.end():]
    match, bounds = date_window(text, media, today or date.today())
    if match and bounds:
        text = text[:match.start()] + " " + text[match.end():]
    if kind or bounds:
        text = re.sub(r"\b(?:find|show|me|my|of|in|from|during|taken|modified|on|for|the)\b", " ", text, flags=re.I)
    start, end = (x.isoformat() for x in bounds) if bounds else ("", "")
    return SearchFilters(" ".join(text.split()), kind, extension, country, start, end)
