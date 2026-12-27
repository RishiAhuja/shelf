"""Command line: `python -m shelfd run | backfill | search | ask | classify | status`."""
from __future__ import annotations

import argparse
import json
import logging
import sys
from logging.handlers import RotatingFileHandler

from .config import LOG_DIR, ensure_dirs, load_settings


def setup_logging(to_file: bool) -> None:
    ensure_dirs()
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if to_file:
        handlers = [RotatingFileHandler(LOG_DIR / "shelfd.log", maxBytes=2_000_000, backupCount=3)]
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # It logs every address in full, and an upload address works like a short-lived key.
    logging.getLogger("httpx2").setLevel(logging.WARNING)


def main() -> None:
    ap = argparse.ArgumentParser(prog="shelfd")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="run the background service")
    b = sub.add_parser("backfill", help="index everything already in ~/Downloads")
    b.add_argument("--summarize", type=int, default=0, help="also describe up to N documents with the model")
    s = sub.add_parser("search"); s.add_argument("q", nargs="+")
    a = sub.add_parser("ask"); a.add_argument("q", nargs="+")
    c = sub.add_parser("classify", help="show where a file would go, without moving it")
    c.add_argument("path")
    sub.add_parser("status")
    bench = sub.add_parser("benchmark", help="estimate workload and compare model prices")
    bench.add_argument("--live", action="store_true", help="send two synthetic requests to the configured provider")
    args = ap.parse_args()

    setup_logging(to_file=args.cmd == "run")
    if args.cmd == "run":
        from .daemon import run
        run()
        return

    from .core import Shelf
    from .db import DB
    from .extract import inspect
    shelf = Shelf(load_settings(), DB())
    if args.cmd == "backfill":
        print(json.dumps(shelf.reconcile(summarize_limit=args.summarize), indent=2))
    elif args.cmd == "search":
        for r in shelf.search(" ".join(args.q), 15):
            print(f"{r['folder']}/{r['name']}\n    {(r['title'] or '')[:90]}")
    elif args.cmd == "ask":
        for r in shelf.ask(" ".join(args.q)):
            print(f"{r['folder']}/{r['name']}  — {r['why']}")
    elif args.cmd == "classify":
        d = shelf.decide(inspect(args.path))
        print(json.dumps(d.__dict__, indent=2))
    elif args.cmd == "benchmark":
        from .ai.benchmark import run_benchmark
        from .ai.estimates import estimate
        from .core import DESCRIPTION_WORKERS
        report = (run_benchmark(shelf.llm) if args.live
                  else estimate(shelf.db, shelf.s.ai, DESCRIPTION_WORKERS))
        print(json.dumps(report, indent=2))
    elif args.cmd == "status":
        print(json.dumps({"counts": shelf.db.counts(), "usage": shelf.db.usage_totals()}, indent=2))


if __name__ == "__main__":
    main()
