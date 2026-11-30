"""File eligibility shared by filing, background descriptions and cloud-assisted search."""

import stat
from pathlib import Path

from .config import PRIVATE_TOP, ROOT


def private_path(path: Path) -> bool:
    parts = path.relative_to(ROOT).parts
    return bool(parts and parts[0].casefold() in {name.casefold() for name in PRIVATE_TOP})


def cloud_candidate(row: dict) -> bool:
    if row["sensitive"] or row.get("note_private") or row.get("keep_on_mac"):
        return False
    try:
        path = Path(row["path"])
        return (not private_path(path) and not private_path(path.resolve(strict=True))
                and stat.S_ISREG(path.lstat().st_mode))
    except (OSError, RuntimeError, ValueError):
        return False
