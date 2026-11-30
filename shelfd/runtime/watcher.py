"""Track downloads until they are stable enough for automatic filing."""

from __future__ import annotations

import logging
import os
import subprocess
import time
from pathlib import Path

from ..config import ROOT, Settings
from ..core import Shelf
from ..extract import is_partial

log = logging.getLogger("shelf.watcher")
IGNORE_EXT = (".hive", ".lock")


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
            self.last_error = f"Cannot read ~/Downloads: {e}. Give Shelf access in System Settings → " \
                              f"Privacy & Security → Files and Folders."
            return out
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
        return [{"name": Path(p).name, "seconds_left": max(0, int(st["stable_since"] + self.s.grace_minutes * 60
                                                                    - now))}
                for p, st in self.state.items()]

    def tick(self) -> None:
        now = time.time()
        current = {str(p): p for p in self.candidates()}
        for gone in set(self.state) - set(current):
            self.state.pop(gone, None)
        for key, p in current.items():
            try:
                size = p.stat().st_size
            except OSError:
                continue
            st = self.state.get(key)
            if not st or st["size"] != size:
                self.state[key] = {"size": size, "stable_since": now}
                continue
            waited = now - st["stable_since"]
            ready = (waited >= self.s.grace_minutes * 60) or (self.force and waited >= self.s.scan_seconds)
            if ready and not self.s.paused:
                self.processing = p.name
                try:
                    ev = self.shelf.process(key)
                    if ev:
                        self.notify_fallback(ev)
                    self.last_error = ""
                except Exception as e:
                    log.exception("processing %s failed", p.name)
                    self.last_error = f"{p.name}: {e}"
                    self.shelf.db.kv_set("skip:" + key, "1")
                finally:
                    self.processing = ""
                    self.state.pop(key, None)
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
