"""Conservative ordering for explicitly versioned filenames."""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

NUMBER = re.compile(r"(?i)(?:^|[ _.-])(?:v(?:ersion)?|rev(?:ision)?)[ _.-]*(\d+)(?=$|[ _.-])")
DATE = re.compile(r"(?<!\d)(20\d{2})[-_](\d{2})[-_](\d{2})(?!\d)")


def version_name(filename: str) -> tuple[str, str, int]:
    stem = Path(filename).stem
    if number := NUMBER.search(stem):
        series = stem[:number.start()] + " " + stem[number.end():]
        kind, revision = "revision", int(number[1])
    elif dated := DATE.search(stem):
        try:
            revision = date(*map(int, dated.groups())).toordinal()
        except ValueError:
            return "", "", 0
        series = stem[:dated.start()] + " " + stem[dated.end():]
        kind = "date"
    else:
        return "", "", 0
    return " ".join(re.findall(r"[^\W_]+", series.casefold())), kind, revision


def clearly_newer(incoming: str, current: str) -> bool:
    series, kind, revision = version_name(incoming)
    old_series, old_kind, old_revision = version_name(current)
    return bool(series and series == old_series and kind == old_kind and revision > old_revision)
