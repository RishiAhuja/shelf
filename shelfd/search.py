"""Read-only search over the local index, with optional provider-assisted ranking."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from dataclasses import replace
from pathlib import Path

from . import filer
from .ai.service import LLM
from .config import ROOT
from .db import DB, rel_folder
from .privacy import cloud_candidate
from .search_filters import SearchFilters, parse_search

log = logging.getLogger("shelf.search")


def public_file(r: dict) -> dict:
    return {k: r.get(k) for k in ("id", "path", "name", "folder", "title", "summary", "tags", "kind",
                                  "mtime", "added_at", "status", "source_url", "excerpt", "country",
                                  "captured_at", "visual_caption", "user_note", "match_detail")} | \
           {"exists": os.path.exists(r["path"]), "why": r.get("why", "")}


class SearchEngine:
    def __init__(self, db: DB, llm: LLM):
        self.db = db
        self.llm = llm

    def _match_detail(self, row: dict, filters: SearchFilters) -> str:
        fields = (("Your note", row.get("user_note")), ("Original name", row.get("origin_name")),
                  ("File name", row.get("name")), ("Title", row.get("title")), ("Folder", row.get("folder")),
                  ("Visible text", row.get("visual_text")), ("File text", row.get("text_excerpt")),
                  ("Tags", row.get("tags")), ("Description", row.get("summary")))
        words = self.db.search_words(filters.text)
        matches = [(label, [word for word in words if word.rstrip(".") in (value or "").casefold()])
                   for label, value in fields]
        label, hits = max(matches, key=lambda pair: len(pair[1]))
        if hits:
            if label in ("File text", "Visible text") and re.search(
                r"timetable|schedule", " ".join(row.get(key) or "" for key in ("title", "name", "doc_type")), re.I
            ):
                label = "Schedule text"
            return label + " · " + ", ".join(hits[:4])
        metadata = []
        if filters.country:
            metadata.append(filters.country)
        if filters.start_date and row.get("captured_at"):
            metadata.append(row["captured_at"][:10])
        if filters.kind:
            metadata.append((filters.extension or filters.kind).capitalize())
        return "Matched filters · " + ", ".join(metadata) if metadata else ""

    def search(self, q: str, limit: int = 30) -> list[dict]:
        filters = parse_search(q)
        rows = self.db.search(q, limit=limit, filters=filters)
        if not rows and not filters.active:
            rows = self._spotlight(q, limit)
        return [public_file(dict(r, match_detail=self._match_detail(r, filters))) for r in rows
                if os.path.exists(r["path"])]

    def _spotlight(self, q: str, limit: int) -> list[dict]:
        try:
            out = subprocess.run(["mdfind", "-onlyin", str(ROOT), q], capture_output=True, text=True,
                                 timeout=10).stdout.splitlines()
        except subprocess.SubprocessError:
            return []
        return [{"id": 0, "path": p, "name": Path(p).name, "folder": rel_folder(p)} for p in out[:limit]]

    def ask(self, question: str) -> list[dict]:
        if not question.strip():
            return []
        filters = parse_search(question)
        if not self.llm.s.llm_enabled or not filters.text:
            return self.search(question, 15)
        try:
            generation = self.llm.generation
            plan = self.llm.plan(question, generation=generation)
            keywords = " ".join(plan.keywords)
            expanded = replace(filters, text=keywords)
            rows = self.db.search(question, limit=8, public_only=True, filters=filters)
            if plan.folder_hint:
                rows += self.db.search(keywords, limit=8, folder_hint=plan.folder_hint, public_only=True,
                                       filters=expanded)
            rows += self.db.search(keywords, limit=18, public_only=True, filters=expanded)
            candidates = {r["id"]: r for r in rows if cloud_candidate(r)}
            candidates = dict(list(candidates.items())[:24])
            if candidates:
                text = "\n".join(
                    f"[{r['id']}] {filer.rel(r['path'])} | {(r['title'] or '')[:120]} | "
                    f"{(r['summary'] or '')[:250]} | tags: {(r['tags'] or '')[:160]} | "
                    f"excerpt: {(r['excerpt'] or '')[:300]} | "
                    f"capture date: {r['captured_at'] or ''} | country: {r['country'] or ''} | "
                    f"modified {time.strftime('%Y-%m-%d', time.localtime(r['mtime'] or 0))}"
                    for r in candidates.values())
                matches = []
                for pick in self.llm.rerank(question, text, generation=generation).results:
                    row = candidates.pop(pick.id, None)
                    if row:
                        matches.append(public_file(dict(row, why=pick.why, match_detail=self._match_detail(row, filters))))
                if matches:
                    return matches
        except (RuntimeError, ValueError) as e:
            log.info("AI search fell back to local results: %s", e)
        return self.search(question, 15)
