"""Moving files safely: never overwrite, archive old versions, write Finder tags, undo."""
from __future__ import annotations

import ctypes
import hashlib
import os
import plistlib
import re
import stat
import subprocess
import time
from pathlib import Path

from .config import ROOT

BAD = re.compile(r'[/\\:\x00-\x1f]')
MAX_NAME_BYTES = 200


def clean_name(name: str, ext: str) -> str:
    name = BAD.sub("-", name).strip().strip(".") or "file"
    if ext and not name.lower().endswith("." + ext.lower()):
        name = f"{name}.{ext}"
    # macOS limits a name to 255 bytes. Shorten the stem so the file keeps its type, and leave room for "_2".
    suffix = Path(name).suffix if ext else ""
    stem = name.removesuffix(suffix)
    room = MAX_NAME_BYTES - len(suffix.encode())
    if len(stem.encode()) > room:
        stem = stem.encode()[:room].decode(errors="ignore").rstrip()
    return stem + suffix


def clean_folder(folder: str) -> str:
    parts = [BAD.sub("-", p).strip() for p in folder.replace("\\", "/").split("/")]
    parts = [p for p in parts if p and p not in (".", "..")]
    return "/".join(parts)


def unique(dst: Path) -> Path:
    if not os.path.lexists(dst):
        return dst
    stem, suf = (dst.name, "") if dst.is_dir() else (dst.stem, dst.suffix)
    i = 2
    while True:
        cand = dst.with_name(f"{stem}_{i}{suf}")
        if not os.path.lexists(cand):
            return cand
        i += 1


def identity(path: Path) -> list[int] | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return [info.st_dev, info.st_ino] if stat.S_ISREG(info.st_mode) else None


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def archive_destination(old: Path) -> Path:
    date = time.strftime("%Y-%m-%d", time.localtime(old.stat().st_mtime))
    return old.parent / "_old-versions" / f"{old.stem}_{date}{old.suffix}"


def plan_moves(pairs: list[tuple[Path, Path]]) -> list[dict]:
    steps = []
    vacated: set[Path] = set()
    root = ROOT.resolve()
    for src, desired in pairs:
        if not all(path.parent.resolve().is_relative_to(root) for path in (src, desired)):
            raise ValueError("Shelf can only move files inside Downloads")
        fingerprint = identity(src)
        if fingerprint is None:
            raise ValueError(f"Could not find {rel(src)}")
        dst = desired if desired in vacated else unique(desired)
        parent = dst.parent
        while not parent.exists():
            parent = parent.parent
        if parent.stat().st_dev != fingerprint[0]:
            raise ValueError("Shelf cannot safely move files between volumes")
        steps.append({"source": str(src), "destination": str(dst), "identity": fingerprint})
        vacated.add(src)
    return steps


def _rename(src: Path, dst: Path) -> None:
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(os.fsencode(src), os.fsencode(dst), 0x00000004) != 0:  # RENAME_EXCL
        error = ctypes.get_errno()
        raise OSError(error, f"Could not move {rel(src)} to {rel(dst)}: {os.strerror(error)}")


def revert_moves(steps: list[dict]) -> bool:
    """Put back the steps that reached the disk. False if a file could not be returned to where it was."""
    for step in reversed(steps):
        src, dst = Path(step["source"]), Path(step["destination"])
        if identity(dst) == step["identity"]:
            try:
                _rename(dst, src)
            except OSError:
                return False
    return True


def apply_moves(steps: list[dict]) -> None:
    root = ROOT.resolve()
    for step in steps:
        src, dst = Path(step["source"]), Path(step["destination"])
        if not all(path.parent.resolve().is_relative_to(root) for path in (src, dst)):
            raise ValueError("Shelf can only move files inside Downloads")
        fingerprint = step["identity"]
        if identity(dst) == fingerprint:
            continue  # This step was committed to disk before Shelf stopped.
        if identity(src) != fingerprint:
            raise ValueError(f"{rel(src)} was moved or replaced")
        dst.parent.mkdir(parents=True, exist_ok=True)
        _rename(src, dst)


def _hexplist(obj) -> str:
    return plistlib.dumps(obj, fmt=plistlib.FMT_BINARY).hex()


def write_finder_metadata(path: Path, tags: list[str], summary: str) -> None:
    """Finder tags and comment, so Spotlight and Finder search can find the file by topic."""
    tags = [t.strip()[:40] for t in tags if t and t.strip()][:12]
    try:
        if tags:
            subprocess.run(["xattr", "-wx", "com.apple.metadata:_kMDItemUserTags", _hexplist(tags), str(path)],
                           capture_output=True, timeout=10)
        if summary:
            subprocess.run(["xattr", "-wx", "com.apple.metadata:kMDItemFinderComment",
                            _hexplist(summary[:700]), str(path)], capture_output=True, timeout=10)
    except (subprocess.SubprocessError, OSError):
        pass


def rel(p: Path | str) -> str:
    try:
        return str(Path(p).relative_to(ROOT))
    except ValueError:
        return str(p)
