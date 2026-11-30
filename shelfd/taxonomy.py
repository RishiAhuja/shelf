"""A compact picture of the folder tree, used in the model prompt and the app's folder picker."""
from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

from .config import INBOX_NAME, PRIVATE_TOP, ROOT

SKIP_DIRS = {"_old-versions", ".git", "node_modules", ".venv", "venv", "__pycache__", "LaTeX-Sources",
             "Notion-Exports", INBOX_NAME}
MONTH = re.compile(r"^\d{4}-\d{2}$")
# How deep to describe each top-level area.
DEPTH = {"Research": 3, "College": 3, "Career": 3, "Media": 3, "Code": 1, "Installers": 1}
PROMPT_LIMIT = 14_000

_cache: tuple[float, list[dict]] | None = None
_lock = threading.Lock()


def _count_files(d: str) -> int:
    try:
        return sum(1 for e in os.scandir(d) if e.is_file() and not e.name.startswith("."))
    except OSError:
        return 0


def _looks_like_project(d: str) -> bool:
    try:
        names = set(os.listdir(d))
    except OSError:
        return False
    return bool(names & {".git", "pyproject.toml", "package.json", "requirements.txt", "Makefile"}) or \
        any(n.endswith((".photoslibrary", ".sty", ".bst")) for n in names)


def folders(max_age: float = 300) -> list[dict]:
    """List of {path, files} for sortable folders, relative to ~/Downloads."""
    global _cache
    with _lock:
        if _cache and time.time() - _cache[0] < max_age:
            return _cache[1]
        out: list[dict] = []
        for top in sorted(os.listdir(ROOT)):
            tp = ROOT / top
            if top.startswith((".", "_")) or tp.is_symlink() or not tp.is_dir():
                continue
            depth = DEPTH.get(top, 2)
            out.append({"path": top, "files": _count_files(str(tp))})
            _walk(tp, top, 1, depth, out)
        _cache = (time.time(), out)
        return out


def _walk(d: Path, rel: str, level: int, depth: int, out: list[dict]) -> None:
    if level > depth or _looks_like_project(str(d)):
        return
    try:
        subs = sorted(e.name for e in os.scandir(d) if e.is_dir(follow_symlinks=False) and not e.name.startswith("."))
    except OSError:
        return
    months = [s for s in subs if MONTH.match(s)]
    if months:
        out.append({"path": f"{rel}/<YYYY-MM>", "files": sum(_count_files(str(d / m)) for m in months)})
    for s in subs:
        if s in SKIP_DIRS or MONTH.match(s) or s.startswith("Overleaf"):
            continue
        p = f"{rel}/{s}"
        out.append({"path": p, "files": _count_files(str(d / s))})
        _walk(d / s, p, level + 1, depth, out)


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None


def as_prompt_text() -> str:
    private = {name.casefold() for name in PRIVATE_TOP}
    entries = [folder for folder in folders() if folder["path"].split("/", 1)[0].casefold() not in private]
    if not entries:
        return "(No existing folders yet. Leave uncertain files for review.)"
    # Retain top-level coverage when a large local hierarchy exceeds the model budget.
    broad_first = sorted(entries, key=lambda item: (item["path"].count("/"), -item["files"]))
    text = "\n".join(f"{f['path']}  ({f['files']} files)" for f in broad_first)
    if len(text) > PROMPT_LIMIT:
        return text[:PROMPT_LIMIT].rsplit("\n", 1)[0]
    return text


def top_levels() -> set[str]:
    return {f["path"] for f in folders() if "/" not in f["path"]}
