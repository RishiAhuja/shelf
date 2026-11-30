"""Authenticated loopback API consumed by the SwiftUI app and optional MCP integration."""

from __future__ import annotations

import hmac
import json
import logging
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

from .. import VERSION, taxonomy
from ..ai.benchmark import run_benchmark
from ..ai.estimates import estimate
from ..ai.service import LLMUnavailable
from ..ai.settings import configure, disconnect, public_settings, read_config
from ..config import ROOT, Settings, save_settings
from ..core import DESCRIPTION_WORKERS, Shelf
from ..search import public_file
from ..search_filters import parse_search
from .backfill import Backfill
from .watcher import Watcher

log = logging.getLogger("shelf.http")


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
            if not hmac.compare_digest(self.headers.get("X-Shelf-Token", "").encode(), token.encode()):
                self._send(401, {"error": "unauthorized"})
                return False
            watcher.last_app_seen = time.time()
            return True

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 <= n <= 65_536:
                raise ValueError("The request body is too large.")
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object.")
            return body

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
                elif u.path == "/api/ai":
                    self._send(200, public_settings(shelf.llm))
                elif u.path == "/api/estimates":
                    self._send(200, estimate(shelf.db, settings.ai, DESCRIPTION_WORKERS))
                elif u.path == "/api/activity":
                    self._send(200, {"last_event_id": shelf.db.last_event_id()})
                elif u.path == "/api/events":
                    self._send(200, shelf.db.events(int(q.get("after", 0)), int(q.get("limit", 50))))
                elif u.path == "/api/inbox":
                    self._send(200, [public_file(r) | {"suggested_folder": r["suggested_folder"],
                                                         "suggested_name": r["suggested_name"],
                                                         "reason": r["reason"], "confidence": r["confidence"]}
                                     for r in shelf.db.inbox()])
                elif u.path == "/api/search":
                    query = q.get("q", "")
                    results = shelf.search(query, int(q.get("limit", 30)))
                    self._send(200, {"results": results, "filters": asdict(parse_search(query))}
                               if q.get("details") == "1" else results)
                elif u.path == "/api/extraction-issues":
                    self._send(200, shelf.db.extraction_issues())
                elif u.path == "/api/note":
                    self._send(200, shelf.file_note(int(q["id"])))
                elif u.path == "/api/folders":
                    self._send(200, [f["path"] for f in taxonomy.folders() if "<YYYY-MM>" not in f["path"]])
                else:
                    self._send(404, {"error": "not found"})
            except LLMUnavailable as e:
                self._send(503, {"error": str(e)})
            except (ValueError, KeyError) as e:
                self._send(400, {"error": str(e)})
            except Exception as e:
                log.exception("GET %s", u.path)
                self._send(500, {"error": "Shelf couldn’t complete the request. See the service log for details."})

        def do_POST(self):
            if not self._auth():
                return
            u = urlparse(self.path)
            try:
                b = self._body()
                if u.path == "/api/ask":
                    query = b.get("q", "")
                    results = shelf.ask(query)
                    self._send(200, {"results": results, "filters": asdict(parse_search(query))}
                               if b.get("details") is True else results)
                elif u.path == "/api/ai":
                    self._send(200, configure(shelf.llm, b))
                    backfill.wake.set()
                elif u.path == "/api/ai/disconnect":
                    self._send(200, disconnect(shelf.llm))
                    backfill.wake.set()
                elif u.path == "/api/ai/check":
                    config, key = read_config(b)
                    shelf.llm.check(config, key)
                    self._send(200, {"ok": True})
                elif u.path == "/api/ai/benchmark":
                    self._send(200, run_benchmark(shelf.llm))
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
                    for k in ("paused", "grace_minutes", "confidence_threshold"):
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
            except LLMUnavailable as e:
                self._send(503, {"error": str(e)})
            except (ValueError, KeyError) as e:
                self._send(400, {"error": str(e)})
            except Exception as e:
                log.exception("POST %s", u.path)
                self._send(500, {"error": "Shelf couldn’t complete the request. See the service log for details."})

    return H
