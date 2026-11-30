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
DESCRIPTION_SETTING = "background_ai_descriptions"

# Folders at the top of ~/Downloads that hold sorted files. New downloads land
# next to them; everything else at the top level is treated as incoming.
INBOX_NAME = "_Inbox"
INSTALLERS = "Installers"

# Never send file contents from these top-level folders to a cloud model.
PRIVATE_TOP = {"Personal"}

@dataclass(frozen=True)
class AIConfig:
    provider: str = "local"
    model: str = ""
    azure_resource: str = ""
    azure_group: str = ""
    azure_auth: str = "key"
    pricing_model: str = ""
    input_price: float | None = None
    output_price: float | None = None

    @property
    def credential_account(self) -> str:
        if self.provider == "azure":
            return f"azure:{self.azure_resource.lower()}"
        return self.provider


@dataclass
class Settings:
    grace_minutes: float = 5.0          # wait this long after a download finishes before moving it
    confidence_threshold: float = 0.7   # below this the file goes to _Inbox for a decision
    paused: bool = True
    llm_enabled: bool = False
    ai: AIConfig = field(default_factory=AIConfig)
    port: int = 47321
    scan_seconds: float = 3.0
    reconcile_minutes: float = 15.0
    ignore_names: list[str] = field(default_factory=lambda: [".localized", ".DS_Store"])


_lock = threading.Lock()


def ensure_dirs() -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    LOG_DIR.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    ensure_dirs()
    s = Settings()
    if SETTINGS_PATH.exists():
        try:
            data = json.loads(SETTINGS_PATH.read_text())
            for k in s.__dataclass_fields__:
                if k != "ai" and k in data:
                    setattr(s, k, data[k])
            if isinstance(data.get("ai"), dict):
                s.ai = AIConfig(**{k: v for k, v in data["ai"].items() if k in AIConfig.__dataclass_fields__})
            elif data.get("azure_resource") and data.get("azure_group"):
                s.ai = AIConfig(provider="azure", model=data["model"], azure_resource=data["azure_resource"],
                                azure_group=data["azure_group"], azure_auth="cli")
            s.llm_enabled = bool(s.llm_enabled and s.ai.provider != "local")
        except (KeyError, OSError, TypeError, ValueError):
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
    with _lock:
        try:
            with os.fdopen(os.open(TOKEN_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
                stream.write(secrets.token_urlsafe(32))
        except FileExistsError:
            pass
    return TOKEN_PATH.read_text().strip()
