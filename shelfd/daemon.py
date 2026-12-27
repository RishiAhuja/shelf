"""Compose and start the background service."""

from __future__ import annotations

import logging
import threading
from http.server import ThreadingHTTPServer

from . import VERSION
from .backup.service import Backup
from .config import INBOX_NAME, ROOT, api_token, load_settings
from .core import Shelf
from .db import DB
from .runtime.backfill import Backfill
from .runtime.http import make_handler
from .runtime.watcher import Watcher

log = logging.getLogger("shelf.daemon")


def run() -> None:
    settings = load_settings()
    db = DB()
    shelf = Shelf(settings, db)
    (ROOT / INBOX_NAME).mkdir(exist_ok=True)
    watcher = Watcher(shelf, settings)
    backfill = Backfill(shelf)
    backup = Backup(db)
    token = api_token()
    srv = ThreadingHTTPServer(("127.0.0.1", settings.port), make_handler(shelf, watcher, settings, token, backfill,
                                                                              backup))
    watcher.last_error = shelf.recover_moves()
    threading.Thread(target=srv.serve_forever, daemon=True, name="api").start()
    threading.Thread(target=backfill.loop, daemon=True, name="index").start()
    threading.Thread(target=backfill.visual_loop, daemon=True, name="visual-index").start()
    threading.Thread(target=backup.scan_loop, daemon=True, name="backup-scan").start()
    threading.Thread(target=backup.send_loop, daemon=True, name="backup-send").start()
    log.info("Shelf %s watching %s; API on 127.0.0.1:%d", VERSION, ROOT, settings.port)
    watcher.loop()
