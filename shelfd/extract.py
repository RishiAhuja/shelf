"""Pull what a file is about out of it, locally: text, source URL, dates, kind."""
from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import visual

DOC = {"pdf", "doc", "docx", "rtf", "odt", "pages", "txt", "md", "tex", "bib", "epub", "html", "htm",
       "ppt", "pptx", "key", "odp", "xls", "xlsx", "csv", "tsv", "numbers", "eml", "json", "drawio"}
IMAGE = {"jpg", "jpeg", "png", "gif", "heic", "heif", "webp", "svg", "bmp", "tif", "tiff", "dng", "avif"}
VIDEO = {"mov", "mp4", "m4v", "mkv", "avi", "webm", "3gp"}
AUDIO = {"mp3", "wav", "m4a", "aac", "flac", "ogg", "opus"}
ARCHIVE = {"zip", "tar", "gz", "tgz", "rar", "7z", "bz2", "xz"}
INSTALLER = {"dmg", "pkg", "mpkg", "exe", "msi", "iso", "apk", "ipa", "deb"}
CODE = {"py", "ipynb", "js", "ts", "tsx", "jsx", "css", "sh", "c", "cpp", "h", "java", "go", "rs", "dart",
        "kt", "swift", "sql", "xml", "yaml", "yml", "toml"}
KEYS = {"pem", "key", "p12", "pfx", "ppk", "crt", "cer"}

PLAIN = {"txt", "md", "tex", "bib", "csv", "tsv", "json", "html", "htm", "eml", "drawio", "xml", "yaml",
         "yml", "toml", "py", "js", "ts", "sh", "c", "cpp", "java", "go", "rs", "dart", "sql", "ipynb"}

PARTIAL_SUFFIXES = (".crdownload", ".download", ".part", ".partial", ".tmp", ".opdownload")


@dataclass
class Info:
    path: str
    name: str
    ext: str
    kind: str
    size: int
    inode: int
    mtime: float
    source_url: str = ""
    referrer: str = ""
    content_date: str = ""   # YYYY-MM-DD when the content was created (photos, PDFs)
    text: str = ""
    pages: int = 0
    title_meta: str = ""
    extra: dict = field(default_factory=dict)


def kind_of(ext: str) -> str:
    if ext in KEYS:
        return "key"
    if ext in DOC:
        return "document"
    if ext in IMAGE:
        return "image"
    if ext in VIDEO:
        return "video"
    if ext in AUDIO:
        return "audio"
    if ext in ARCHIVE:
        return "archive"
    if ext in INSTALLER:
        return "installer"
    if ext in CODE:
        return "code"
    return "other"


def _run(cmd: list[str], timeout: int = 30) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              errors="ignore").stdout
    except (subprocess.SubprocessError, OSError):
        return ""


def where_froms(path: str) -> list[str]:
    """The download source URL(s) macOS records on every downloaded file."""
    out = _run(["xattr", "-px", "com.apple.metadata:kMDItemWhereFroms", path], timeout=10)
    if not out.strip():
        return []
    try:
        data = plistlib.loads(bytes.fromhex(re.sub(r"\s+", "", out)))
        return [u for u in data if isinstance(u, str) and u]
    except Exception:
        return []


def _mdls(path: str, attr: str) -> str:
    v = _run(["mdls", "-raw", "-name", attr, path], timeout=10).strip()
    return "" if v in ("(null)", "") else v


def _strip_xml(raw: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw))


def read_text(path: str, ext: str, max_chars: int = 6000) -> tuple[str, int, str]:
    """Return (text, pages, title_from_metadata)."""
    pages, title = 0, ""
    text = ""
    if ext == "pdf":
        try:
            result = json.loads(visual.run(path, "pdf-text"))
            text, pages, title = result["text"], result["pages"], result["title"]
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            pass  # Password-protected or scanned PDFs can still be indexed by name.
    elif ext in ("doc", "docx", "rtf", "odt", "pages", "html", "htm"):
        text = _run(["textutil", "-convert", "txt", "-stdout", path], timeout=60)
    elif ext in ("pptx", "xlsx"):
        try:
            with zipfile.ZipFile(path) as z:
                names = sorted(n for n in z.namelist() if
                               (n.startswith("ppt/slides/slide") or n == "xl/sharedStrings.xml") and n.endswith(".xml"))
                parts = []
                for n in names[:12]:
                    with z.open(n) as member:
                        parts.append(_strip_xml(member.read(96_000).decode("utf-8", "ignore")))
                    if sum(map(len, parts)) > max_chars:
                        break
                text = " ".join(parts)
        except (zipfile.BadZipFile, OSError, KeyError):
            text = ""
    elif ext in PLAIN:
        try:
            with open(path, "r", errors="ignore") as f:
                text = f.read(max_chars * 2)
        except OSError:
            text = ""
    elif ext == "zip":
        try:
            with zipfile.ZipFile(path) as z:
                text = "Archive contents: " + ", ".join(z.namelist()[:60])
        except (zipfile.BadZipFile, OSError):
            text = ""
    text = re.sub(r"\s+", " ", text or "").strip()
    return text[:max_chars], pages, title


def content_date(path: str, kind: str, mtime: float) -> str:
    if kind in ("image", "video", "document"):
        v = _mdls(path, "kMDItemContentCreationDate")
        if re.match(r"\d{4}-\d{2}-\d{2}", v):
            return v[:10]
    return time.strftime("%Y-%m-%d", time.localtime(mtime))


def inspect(path: str, with_text: bool = True) -> Info:
    p = Path(path)
    st = p.lstat()
    ext = p.suffix.lower().lstrip(".")
    kind = "folder" if p.is_dir() else kind_of(ext)
    urls = where_froms(path)
    info = Info(path=str(p), name=p.name, ext=ext, kind=kind, size=st.st_size, inode=st.st_ino,
                mtime=st.st_mtime, source_url=urls[0] if urls else "",
                referrer=urls[1] if len(urls) > 1 else "")
    info.content_date = content_date(path, kind, st.st_mtime)
    if with_text and kind in ("document", "code", "archive") and st.st_size < 300 * 1024 * 1024:
        info.text, info.pages, info.title_meta = read_text(path, ext)
    return info


def is_partial(name: str) -> bool:
    return name.lower().endswith(PARTIAL_SUFFIXES) or name.startswith(".")


def file_size(path: str) -> int:
    try:
        return os.lstat(path).st_size
    except OSError:
        return -1
