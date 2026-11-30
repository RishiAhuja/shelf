"""Schedule local scans and resumable description work for the running service."""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial

from .. import visual
from ..config import DESCRIPTION_SETTING
from ..core import DESCRIPTION_WORKERS, Shelf
from ..ai.service import LLMUnavailable

log = logging.getLogger("shelf.backfill")
RETRY_SECONDS = 60


class Backfill:
    def __init__(self, shelf: Shelf):
        self.shelf = shelf
        self.lock = threading.Lock()
        self.wake = threading.Event()
        if shelf.db.kv_get(DESCRIPTION_SETTING) is None:
            legacy = shelf.db.kv_get("background_claude_context")
            shelf.db.kv_set(DESCRIPTION_SETTING, legacy if shelf.s.llm_enabled and legacy is not None else "0")
        self.scan_requested = True
        self.legacy_remaining = 0
        self.scan = {"state": "waiting", "checked": 0, "total": 0, "error": ""}
        self.running = False
        self.retry_at = 0.0

    def request_scan(self, summarize: int = 0) -> None:
        with self.lock:
            self.scan_requested = True
            self.legacy_remaining = max(self.legacy_remaining, summarize)
            if self.scan["state"] != "scanning":
                self.scan = {"state": "waiting", "checked": 0, "total": 0, "error": ""}
        self.wake.set()

    def set_descriptions(self, enabled: bool, retry: bool = False) -> None:
        with self.lock:
            if enabled and not self.shelf.s.llm_enabled:
                raise ValueError("AI is disabled in Shelf settings")
            if retry:
                self.shelf.db.retry_descriptions()
            self.shelf.db.kv_set(DESCRIPTION_SETTING, "1" if enabled else "0")
            self.retry_at = 0.0
            if not enabled:
                self.legacy_remaining = 0
        self.wake.set()

    def status(self) -> dict:
        with self.lock:
            return {
                "scan": dict(self.scan),
                "visuals": self.shelf.db.visual_counts() | {"available": visual.executable() is not None},
                "descriptions": self.shelf.db.description_counts() | {
                    "available": self.shelf.s.llm_enabled,
                    "enabled": self.shelf.db.kv_get(DESCRIPTION_SETTING) == "1",
                    "running": self.running,
                    "retrying": self.retry_at > time.monotonic(),
                },
            }

    def _scan_progress(self, checked: int, total: int) -> None:
        with self.lock:
            self.scan.update(checked=checked, total=total)

    def visual_loop(self) -> None:
        with ThreadPoolExecutor(max_workers=2) as workers:
            while True:
                try:
                    if visual.executable():
                        metadata = self.shelf.db.to_analyze(2, metadata_only=True)
                        if metadata:
                            list(workers.map(partial(self.shelf.analyze_visual, metadata_only=True), metadata))
                            continue
                        rows = self.shelf.db.to_analyze(2)
                        if rows:
                            list(workers.map(self.shelf.analyze_visual, rows))
                            continue
                except Exception:
                    log.exception("visual index failed")
                time.sleep(3)

    def loop(self) -> None:
        next_scan = 0.0
        while True:
            self.wake.clear()
            now = time.monotonic()
            with self.lock:
                scan_due = self.scan_requested or now >= next_scan
                if scan_due:
                    self.scan_requested = False
                    self.scan = {"state": "scanning", "checked": 0, "total": 0, "error": ""}
            if scan_due:
                try:
                    log.info("reconciled index: %s", self.shelf.reconcile(progress=self._scan_progress))
                    with self.lock:
                        self.scan["state"] = "ready"
                except Exception as e:
                    log.exception("local scan failed")
                    with self.lock:
                        self.scan.update(state="error", error=str(e))
                next_scan = time.monotonic() + self.shelf.s.reconcile_minutes * 60
                continue

            with self.lock, self.shelf.llm.configuration_lock:
                enabled = self.shelf.db.kv_get(DESCRIPTION_SETTING) == "1"
                generation = self.shelf.llm.generation
                batch = DESCRIPTION_WORKERS if enabled else min(self.legacy_remaining, DESCRIPTION_WORKERS)
                if not self.shelf.s.llm_enabled or now < self.retry_at:
                    batch = 0
                if batch and not self.shelf.db.to_summarize(1, include_images=enabled):
                    self.legacy_remaining = batch = 0
                self.running = bool(batch)
            if not batch:
                self.wake.wait(3)
                continue

            try:
                self.shelf.summarize(batch, include_images=enabled, generation=generation)
                with self.lock:
                    self.legacy_remaining = max(0, self.legacy_remaining - batch)
            except LLMUnavailable as e:
                log.warning("description queue will retry: %s", e)
                with self.lock:
                    self.retry_at = time.monotonic() + RETRY_SECONDS
            except Exception:
                log.exception("description queue failed")
                with self.lock:
                    self.retry_at = time.monotonic() + RETRY_SECONDS
            finally:
                with self.lock:
                    self.running = False
