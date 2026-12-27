"""Track downloads until they are stable enough for automatic filing."""

from __future__ import annotations

import logging
import os
import subprocess
import time
from pathlib import Path

from ..ai.service import LLMUnavailable
from ..config import ROOT, Settings
from ..core import Shelf
from ..extract import is_partial

log = logging.getLogger("shelf.watcher")
IGNORE_EXT = (".hive", ".lock")
READ_ERROR = "Cannot read ~/Downloads"
# When the AI provider is unreachable, leave a download where it is and try again before using the Inbox.
AI_RETRY_SECONDS = 300
AI_RETRIES = 12


class Watcher:
    def __init__(self, shelf: Shelf, settings: Settings):
        self.shelf = shelf
        self.s = settings
        self.state: dict[str, dict] = {}
        self.force = False
        self.last_error = ""
        self.last_app_seen = 0.0
        self.processing = ""

    def candidates(self) -> list[Path]:
        out = []
        try:
            entries = list(os.scandir(ROOT))
        except OSError as e:
            self.last_error = f"{READ_ERROR}: {e}. Give Shelf access in System Settings → " \
                              f"Privacy & Security → Files and Folders."
            return out
        if self.last_error.startswith(READ_ERROR):
            self.last_error = ""
        names = {e.name for e in entries}
        for e in entries:
            n = e.name
            if not e.is_file(follow_symlinks=False) or is_partial(n) or n in self.s.ignore_names \
                    or n.endswith(IGNORE_EXT):
                continue
            if any(f"{n}{suf}" in names for suf in (".crdownload", ".download", ".part")):
                continue
            skip = self.shelf.db.kv_get("skip:" + e.path)
            if skip == "1":
                continue
            if skip:
                try:
                    info = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if skip == f"{info.st_dev}:{info.st_ino}":
                    continue
            out.append(Path(e.path))
        return out

    def pending(self) -> list[dict]:
        now = time.time()
        return [{"name": Path(p).name, "seconds_left": max(0, int(max(
                    st["stable_since"] + self.s.grace_minutes * 60, st["retry_at"]) - now))}
                for p, st in self.state.items()]

    def tick(self) -> None:
        now = time.time()
        current = {str(p): p for p in self.candidates()}
        for gone in set(self.state) - set(current):
            self.state.pop(gone, None)
        for key, p in current.items():
            try:
                info = p.stat()
            except OSError:
                continue
            # Some downloaders reserve the full size first, so a stable size alone does not mean "finished".
            version = (info.st_size, info.st_mtime_ns)
            st = self.state.get(key)
            if not st or st["version"] != version:
                self.state[key] = {"version": version, "stable_since": now, "ai_failures": 0, "retry_at": 0.0}
                continue
            if now < st["retry_at"]:
                continue
            waited = now - st["stable_since"]
            ready = (waited >= self.s.grace_minutes * 60) or (self.force and waited >= self.s.scan_seconds)
            if ready and not self.s.paused:
                self.processing = p.name
                try:
                    ev = self.shelf.process(key, wait_for_ai=st["ai_failures"] < AI_RETRIES)
                    if ev:
                        self.notify_fallback(ev)
                    self.last_error = ""
                    self.state.pop(key, None)
                except LLMUnavailable as e:
                    st["ai_failures"] += 1
                    st["retry_at"] = time.time() + AI_RETRY_SECONDS
                    self.last_error = f"{p.name} is waiting for the AI provider. {e}"
                except Exception as e:
                    log.exception("processing %s failed", p.name)
                    self.last_error = f"{p.name}: {e}"
                    # Skip this file only. A later download may use the same name.
                    self.shelf.db.kv_set("skip:" + key, f"{info.st_dev}:{info.st_ino}")
                    self.state.pop(key, None)
                finally:
                    self.processing = ""
        if self.force and not self.state:
            self.force = False

    def notify_fallback(self, ev: dict) -> None:
        """If the menu bar app isn't running, still tell the user where the file went."""
        if time.time() - self.last_app_seen < 90:
            return
        script = 'on run argv\n display notification (item 1 of argv) with title "Shelf"\nend run'
        subprocess.run(["osascript", "-e", script, ev.get("message", "")],
                       capture_output=True, timeout=10)

    def loop(self) -> None:
        parent = os.getppid()
        supervised = os.environ.get("SHELF_SUPERVISED") == "1"
        while True:
            if supervised and os.getppid() != parent:   # the app went away: don't linger as an orphan
                log.info("parent app exited; stopping")
                os._exit(0)
            try:
                self.tick()
            except Exception:
                log.exception("watcher loop error")
            time.sleep(self.s.scan_seconds)
