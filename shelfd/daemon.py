"""The always-on service: watches ~/Downloads, files new downloads, serves the local API."""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import taxonomy
from .backfill import Backfill
from .config import INBOX_NAME, ROOT, Settings, api_token, load_settings, save_settings
from .core import Shelf
from .db import DB
from .extract import is_partial

log = logging.getLogger("shelf.daemon")
VERSION = "0.1.0"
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
        msg = ev.get("message", "").replace('"', "'")
        subprocess.run(["osascript", "-e", f'display notification "{msg}" with title "Shelf"'],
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


def make_handler(shelf: Shelf, watcher: Watcher, settings: Settings, token: str, backfill: Backfill):
    class H(BaseHTTPRequestHandler):
        server_version = "Shelf/" + VERSION

        def log_message(self, fmt, *args):  # keep the log quiet
            pass

        def _send(self, code: int, obj) -> None:
            body = json.dumps(obj, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _auth(self) -> bool:
            if self.headers.get("X-Shelf-Token") != token:
                self._send(401, {"error": "unauthorized"})
                return False
            watcher.last_app_seen = time.time()
            return True

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}") if n else {}

        def do_GET(self):
            if not self._auth():
                return
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path == "/api/status":
                    day = time.time() - 86400
                    self._send(200, {
                        "version": VERSION, "paused": settings.paused, "grace_minutes": settings.grace_minutes,
                        "threshold": settings.confidence_threshold, "pending": watcher.pending(),
                        "processing": watcher.processing, "last_error": watcher.last_error,
                        "counts": shelf.db.counts(), "usage_24h": shelf.db.usage_totals(day),
                        "usage_total": shelf.db.usage_totals(0), "root": str(ROOT),
                        "index": backfill.status()})
                elif u.path == "/api/events":
                    self._send(200, shelf.db.events(int(q.get("after", 0)), int(q.get("limit", 50))))
                elif u.path == "/api/inbox":
                    self._send(200, [Shelf._public(r) | {"suggested_folder": r["suggested_folder"],
                                                         "suggested_name": r["suggested_name"],
                                                         "reason": r["reason"], "confidence": r["confidence"]}
                                     for r in shelf.db.inbox()])
                elif u.path == "/api/search":
                    self._send(200, shelf.search(q.get("q", ""), int(q.get("limit", 30))))
                elif u.path == "/api/note":
                    self._send(200, shelf.file_note(int(q["id"])))
                elif u.path == "/api/folders":
                    self._send(200, [f["path"] for f in taxonomy.folders() if "<YYYY-MM>" not in f["path"]])
                else:
                    self._send(404, {"error": "not found"})
            except (ValueError, KeyError) as e:
                self._send(400, {"error": str(e)})
            except Exception as e:
                log.exception("GET %s", u.path)
                self._send(500, {"error": str(e)})

        def do_POST(self):
            if not self._auth():
                return
            u = urlparse(self.path)
            try:
                b = self._body()
                if u.path == "/api/ask":
                    self._send(200, shelf.ask(b.get("q", "")))
                elif u.path == "/api/note":
                    updated = shelf.set_file_note(int(b["id"]), b["note"], b["revision"])
                    backfill.wake.set()
                    self._send(200, updated)
                elif u.path == "/api/privacy":
                    updated = shelf.set_cloud_hold(int(b["id"]), b["enabled"])
                    backfill.wake.set()
                    self._send(200, updated)
                elif u.path == "/api/approve":
                    self._send(200, shelf.approve(int(b["id"]), b.get("folder"), b.get("name")))
                elif u.path == "/api/undo":
                    self._send(200, shelf.undo(int(b["event_id"])))
                elif u.path == "/api/file-now":
                    watcher.force = True
                    self._send(200, {"ok": True})
                elif u.path == "/api/settings":
                    for k in ("paused", "grace_minutes", "confidence_threshold", "llm_enabled"):
                        if k in b:
                            setattr(settings, k, type(getattr(settings, k))(b[k]))
                    save_settings(settings)
                    self._send(200, {"ok": True})
                elif u.path == "/api/reindex":
                    backfill.request_scan(max(0, int(b.get("summarize", 0))))
                    self._send(200, {"ok": True})
                elif u.path == "/api/descriptions":
                    if not isinstance(b.get("enabled"), bool) or not isinstance(b.get("retry", False), bool):
                        raise ValueError("enabled and retry must be booleans")
                    backfill.set_descriptions(b["enabled"], b.get("retry", False))
                    self._send(200, {"ok": True})
                else:
                    self._send(404, {"error": "not found"})
            except (ValueError, KeyError) as e:
                self._send(400, {"error": str(e)})
            except Exception as e:
                log.exception("POST %s", u.path)
                self._send(500, {"error": str(e)})

    return H


def run() -> None:
    settings = load_settings()
    db = DB()
    shelf = Shelf(settings, db)
    (ROOT / INBOX_NAME).mkdir(exist_ok=True)
    watcher = Watcher(shelf, settings)
    backfill = Backfill(shelf)
    token = api_token()
    srv = ThreadingHTTPServer(("127.0.0.1", settings.port), make_handler(shelf, watcher, settings, token, backfill))
    watcher.last_error = shelf.recover_moves()
    threading.Thread(target=srv.serve_forever, daemon=True, name="api").start()
    threading.Thread(target=backfill.loop, daemon=True, name="index").start()
    threading.Thread(target=backfill.visual_loop, daemon=True, name="visual-index").start()
    log.info("Shelf %s watching %s; API on 127.0.0.1:%d", VERSION, ROOT, settings.port)
    watcher.loop()
