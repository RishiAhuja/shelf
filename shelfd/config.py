"""Paths and user settings for the Shelf daemon."""
from __future__ import annotations

import json
import os
import secrets
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

HOME = Path.home()
ROOT = HOME / "Downloads"
APP_DIR = HOME / "Library" / "Application Support" / "Shelf"
LOG_DIR = HOME / "Library" / "Logs" / "Shelf"
DB_PATH = APP_DIR / "shelf.db"
TOKEN_PATH = APP_DIR / "token"
SETTINGS_PATH = APP_DIR / "settings.json"

# Folders at the top of ~/Downloads that hold sorted files. New downloads land
# next to them; everything else at the top level is treated as incoming.
INBOX_NAME = "_Inbox"
INSTALLERS = "Installers"

# Never send file contents from these top-level folders to a cloud model.
PRIVATE_TOP = {"Personal"}

# Prices per million tokens for claude-haiku-5-5 (input, output), from the
# Azure Foundry skill (checked 2026-11-24).
PRICE_IN, PRICE_OUT = 0.10, 0.50


@dataclass
class Settings:
    grace_minutes: float = 5.0          # wait this long after a download finishes before moving it
    confidence_threshold: float = 0.7   # below this the file goes to _Inbox for a decision
    paused: bool = False
    llm_enabled: bool = True
    model: str = "claude-haiku-5-5"
    azure_resource: str = "example-foundry-resource"
    azure_group: str = "example-resource-group"
    port: int = 47321
    scan_seconds: float = 3.0
    reconcile_minutes: float = 15.0
    ignore_names: list[str] = field(default_factory=lambda: [".localized", ".DS_Store"])


_lock = threading.Lock()


def ensure_dirs() -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    ensure_dirs()
    s = Settings()
    if SETTINGS_PATH.exists():
        try:
            data = json.loads(SETTINGS_PATH.read_text())
            for k, v in data.items():
                if hasattr(s, k):
                    setattr(s, k, v)
        except (OSError, ValueError):
            pass
    return s


def save_settings(s: Settings) -> None:
    with _lock:
        ensure_dirs()
        tmp = SETTINGS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(s), indent=2))
        tmp.replace(SETTINGS_PATH)


def api_token() -> str:
    """Shared secret the menu bar app sends with every request."""
    ensure_dirs()
    if not TOKEN_PATH.exists():
        TOKEN_PATH.write_text(secrets.token_urlsafe(32))
        os.chmod(TOKEN_PATH, 0o600)
    return TOKEN_PATH.read_text().strip()
