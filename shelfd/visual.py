"""On-device image/PDF analysis and country lookup. Raw coordinates are never indexed."""
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime
from functools import lru_cache
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent


def executable() -> Path | None:
    installed = os.getenv("SHELF_VISION_BIN")
    paths = [Path(installed)] if installed else [PROJECT / "app/.build/release/ShelfVision"]
    return next((p for p in paths if p.is_file() and os.access(p, os.X_OK)), None)


def run(path: str, mode: str) -> bytes:
    binary = executable()
    if binary is None:
        raise RuntimeError("Shelf’s on-device image analyzer is unavailable")
    result = subprocess.run([str(binary), mode, path], capture_output=True, timeout=40)
    if result.returncode:
        raise ValueError("The on-device analyzer could not read this file")
    return result.stdout


@lru_cache(maxsize=1)
def boundaries() -> list:
    # Natural Earth v5.1.2, 1:110m admin-0 polygons (public domain).
    data = json.loads((Path(__file__).parent / "data/countries.json").read_text())
    parts = []
    for name, polygons in data:
        for polygon in polygons:
            xs, ys = zip(*polygon[0])
            parts.append((name, (min(xs), min(ys), max(xs), max(ys)), polygon))
    return parts


def inside_ring(lon: float, lat: float, ring: list) -> bool:
    inside = False
    prev_x, prev_y = ring[-1]
    for x, y in ring:
        if (y > lat) != (prev_y > lat) and lon < (prev_x - x) * (lat - y) / (prev_y - y) + x:
            inside = not inside
        prev_x, prev_y = x, y
    return inside


def country_at(lat: float | None, lon: float | None) -> str:
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return ""
    for name, (left, bottom, right, top), rings in boundaries():
        if (left <= lon <= right and bottom <= lat <= top and inside_ring(lon, lat, rings[0])
                and not any(inside_ring(lon, lat, r) for r in rings[1:])):
            return name
    return ""


def capture_date(value: str, filename: str) -> datetime | None:
    for pattern, limit in (("%Y:%m:%d %H:%M:%S", 19), ("%Y-%m-%dT%H:%M:%S", 19),
                           ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(value[:limit], pattern)
        except ValueError:
            pass
    match = re.match(r"(?:IMG[_-]|PXL[_-]|DSC[_-]|Screenshot[_ -]?)?(20\d\d)[-_]?(\d\d)[-_]?(\d\d)(?:\D|$)",
                     filename, re.IGNORECASE)
    if match:
        try:
            return datetime(*map(int, match.groups()))
        except ValueError:
            pass
    return None


def read_visuals(path: str, mode: str) -> dict:
    data = json.loads(run(path, mode))
    data["country"] = country_at(data.pop("latitude", None), data.pop("longitude", None))
    return data


def analyze(data: dict, filename: str, *, is_image: bool, metadata_only: bool) -> dict:
    text = "" if metadata_only else " ".join(data["text"].split())[:6000]
    labels = [] if metadata_only else [label.strip() for label in data["labels"] if label.strip()]
    country = data["country"]
    captured = capture_date(data.get("captured") or "", filename) if is_image else None
    date_terms = captured.strftime("%Y-%m-%d %B %Y") if captured else ""
    # Scene labels are observations, not a guess about where the image was taken.
    caption = "Likely subjects: " + ", ".join(labels[:3]) + "." if labels else ""
    if not caption and text and is_image:
        caption = "Visible text: " + text[:160]
    return {"visual_state": 2 if metadata_only else 1, "visual_text": text, "visual_caption": caption,
            "visual_context": " ".join([country, date_terms, *labels]),
            "captured_at": captured.isoformat(timespec="seconds") if captured else None, "country": country}
