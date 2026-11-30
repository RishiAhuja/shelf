"""The filing pipeline, the index reconciler and AI search."""
from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import stat
import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

from . import filer, taxonomy, versions, visual
from .config import INBOX_NAME, PRIVATE_TOP, ROOT, Settings
from .db import DB, VISUAL_COLUMNS, rel_folder
from .extract import Info, inspect
from .llm import LLM, LLMUnavailable
from .rules import Decision, media_decision, private_category, private_decision, private_search_context
from .search_filters import SearchFilters, parse_search

log = logging.getLogger("shelf.core")

WALK_SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", ".Trash"}
DESCRIPTION_WORKERS = 6


def private_path(path: Path) -> bool:
    parts = path.relative_to(ROOT).parts
    return bool(parts and parts[0].casefold() in {name.casefold() for name in PRIVATE_TOP})


def cloud_candidate(row: dict) -> bool:
    if row["sensitive"] or row.get("note_private") or row.get("keep_on_mac"):
        return False
    try:
        path = Path(row["path"])
        return (not private_path(path) and not private_path(path.resolve(strict=True))
                and stat.S_ISREG(path.lstat().st_mode))
    except (OSError, RuntimeError, ValueError):
        return False


def file_signature(path: str | Path) -> tuple[int, int, float] | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if stat.S_ISREG(st.st_mode):
        return st.st_ino, st.st_size, st.st_mtime
    return None


def source_domain(value: str) -> str:
    try:
        parsed = urlsplit(value)
        return (parsed.hostname or "") if parsed.scheme in ("http", "https") else ""
    except ValueError:
        return ""


def file_block(info: Info, text_chars: int = 3500) -> str:
    lines = [f"name: {info.name}", f"kind: {info.kind}", f"size: {info.size // 1024} KB",
             f"date: {info.content_date}"]
    if domain := source_domain(info.source_url):
        lines.append(f"download source domain: {domain}")
    if domain := source_domain(info.referrer):
        lines.append(f"referring page domain: {domain}")
    if info.pages:
        lines.append(f"pages: {info.pages}")
    if info.title_meta:
        lines.append(f"embedded title: {info.title_meta[:200]}")
    if info.text:
        lines.append(f"text (start):\n{info.text[:text_chars]}")
    return "\n".join(lines)


class Shelf:
    def __init__(self, settings: Settings, db: DB):
        self.s = settings
        self.db = db
        self.llm = LLM(settings, db)
        self.lock = threading.Lock()
        self.filesystem_lock = threading.Lock()
        self.visual_locks = [threading.Lock() for _ in range(8)]

    # ------------------------------------------------------------ decide --
    @staticmethod
    def similarity(a: str, b: str) -> float:
        wa = set(re.findall(r"\w{3,}", (a or "")[:2500].lower()))
        wb = set(re.findall(r"\w{3,}", (b or "")[:2500].lower()))
        if len(wa) < 15 or len(wb) < 15:
            return 0.0
        return len(wa & wb) / len(wa | wb)

    def best_version_match(self, info: Info) -> tuple[str, float]:
        """The existing current file whose text is closest to the new one (same extension)."""
        best, score = "", 0.0
        probe = " ".join(filter(None, [info.title_meta, info.text[:300]]))
        cands = self.db.same_title(info.title_meta, public_only=True) + self.db.search(
            probe, limit=12, exclude_old=True, public_only=True, filters=SearchFilters(probe))
        for r in cands:
            if r["path"] == info.path or (r["ext"] or "") != info.ext or not cloud_candidate(r):
                continue
            if not versions.clearly_newer(info.name, r["origin_name"] or r["name"]):
                continue
            s = self.similarity(info.text, r["text_excerpt"] or "")
            if s > score:
                best, score = filer.rel(r["path"]), s
        return best, score

    def related(self, info: Info) -> str:
        probe = " ".join(filter(None, [info.title_meta, re.sub(r"[_\-\.]", " ", Path(info.name).stem),
                                       info.text[:200]]))
        rows = self.db.same_title(info.title_meta, public_only=True) + self.db.search(
            probe, limit=12, exclude_old=True, public_only=True, filters=SearchFilters(probe))
        seen: set[str] = set()
        uniq = []
        for r in rows:
            if r["path"] in seen or r["path"] == info.path or not cloud_candidate(r):
                continue
            seen.add(r["path"])
            uniq.append(r)
        out = []
        for r in uniq[:8]:
            sim = self.similarity(info.text, r["text_excerpt"] or "") if (r["ext"] or "") == info.ext else 0
            flag = f" | TEXT {sim:.0%} SAME AS NEW FILE" if sim >= 0.5 else ""
            out.append(f"- {filer.rel(r['path'])} | title: {(r['title'] or '')[:120]}{flag} | "
                       f"{(r['summary'] or (r['text_excerpt'] or '')[:150])[:200]}")
        return "\n".join(out)

    def decide(self, info: Info) -> Decision:
        cat = private_category(info)
        if cat:
            return private_decision(info, cat)
        if Path(info.path).is_relative_to(ROOT) and private_path(Path(info.path)):
            return Decision(folder="Personal", filename=info.name, reason="Kept on this Mac", source="private")
        m = media_decision(info)
        if m:
            return m
        existing = self.db.by_path(info.path)
        if existing and (existing["keep_on_mac"] or existing["note_private"] or existing["sensitive"]):
            return Decision(folder="", filename=info.name, reason="Review locally")
        if private_search_context(info, rel_folder(info.path)):
            return Decision(folder="", filename=info.name, reason="Review this potentially private file locally", source="private")
        if not self.s.llm_enabled:
            return Decision(folder="", filename=info.name, confidence=0, reason="AI filing is turned off")
        c = self.llm.classify(file_block(info), taxonomy.as_prompt_text(), self.related(info))
        d = Decision(folder=c.folder, filename=c.filename, title=c.title, summary=c.summary, tags=c.tags,
                     doc_type=c.doc_type, confidence=c.confidence, previous_version=c.previous_version,
                     reason=c.reason, source="llm")
        # A near-identical existing document is a version of it, even if the model missed that.
        match, score = self.best_version_match(info)
        if not d.previous_version and match and score >= 0.8:
            d.previous_version = match
            d.filename = Path(match).name
            d.folder = str(Path(match).parent)
            d.confidence = max(d.confidence, 0.85)
            d.reason = f"Newer version of {match} ({score:.0%} same text). " + d.reason
        return d

    def _verified_previous_version(self, info: Info, proposed: str) -> Path | None:
        previous = ROOT / filer.clean_folder(proposed)
        row = self.db.by_path(str(previous))
        if (not row or previous == Path(info.path) or "_old-versions" in previous.parts or row["ext"] != info.ext
                or not cloud_candidate(row)
                or file_signature(previous) != (row["inode"], row["size"], row["mtime"])):
            return None
        if not versions.clearly_newer(info.name, row["origin_name"] or row["name"]):
            return None
        evidence = max(row["text_excerpt"] or "", row["visual_text"] or "", key=len)
        if self.similarity(info.text, evidence) < 0.8:
            return None
        if info.size == row["size"]:
            try:
                if filer.file_digest(Path(info.path)) == filer.file_digest(previous):
                    return None
            except OSError:
                return None
        return previous

    def _valid_folder(self, folder: str) -> str:
        folder = filer.clean_folder(folder)
        if not folder or folder.split("/")[0] not in taxonomy.top_levels() | {"Installers", "Media", "Personal"}:
            return ""
        return folder

    # -------------------------------------------------------------- file --
    def process(self, path: str) -> dict:
        """Decide and file one new download. Returns the event."""
        with self.lock:
            p = Path(path)
            if not p.exists():
                return {}
            info = inspect(str(p))
            try:
                d = self.decide(info)
                err = ""
            except Exception as e:  # model down, filtered, no az login...
                log.warning("decide failed for %s: %s", p.name, e)
                d, err = Decision(folder="", filename=info.name, reason=f"Could not classify: {e}"), str(e)
            folder = self._valid_folder(d.folder)
            name = filer.clean_name(d.filename or info.name, info.ext)
            fields = dict(ext=info.ext, kind=info.kind, size=info.size, mtime=info.mtime, added_at=time.time(),
                          source_url=info.source_url, title=d.title or info.title_meta, summary=d.summary,
                          tags=",".join(d.tags), doc_type=d.doc_type, text_excerpt=info.text[:4000],
                          confidence=d.confidence, reason=d.reason, origin_name=info.name,
                          sensitive=int(d.source == "private"), summarized=int(d.source == "llm"))
            if folder and d.confidence >= self.s.confidence_threshold and not err:
                previous = self._verified_previous_version(info, d.previous_version) if d.previous_version else None
                if d.previous_version and previous is None:
                    reason = "Review the suggested replacement. Shelf could not verify that it is a newer version."
                    fields["reason"] = reason
                    return self._to_inbox(p, info, folder, name, d, fields, reason)
                return self._file(p, info, folder, name, d, fields, previous=previous)
            return self._to_inbox(p, info, folder, name, d, fields, err)

    def _file(self, p: Path, info: Info, folder: str, name: str, d: Decision, fields: dict,
              kind: str = "filed", previous: Path | None = None) -> dict:
        pairs: list[tuple[Path, Path]] = []
        target = ROOT / folder / name
        if previous:
            pairs.append((previous, filer.archive_destination(previous)))
            target = previous.parent / name
            if target == previous and versions.clearly_newer(info.name, previous.name):
                target = previous.parent / filer.clean_name(info.name, info.ext)
        steps = filer.plan_moves(pairs + [(p, target)])
        new = Path(steps[-1]["destination"])
        where = filer.rel(new.parent)
        msg = f"{new.name} → {where}" + (" (previous version archived)" if pairs else "")
        eid = self._run_moves({"steps": steps, "kind": kind, "title": d.title or new.name, "message": msg,
                               "fields": fields | {"status": "filed"}})
        log.info("filed %s -> %s (%.2f, %s)", info.name, filer.rel(new), d.confidence, d.source)
        return {"event_id": eid, "path": str(new), "folder": where, "message": msg}

    def _to_inbox(self, p: Path, info: Info, folder: str, name: str, d: Decision, fields: dict,
                  err: str) -> dict:
        steps = filer.plan_moves([(p, ROOT / INBOX_NAME / p.name)])
        new = steps[0]["destination"]
        why = err or (f"not sure ({d.confidence:.0%})" if folder else "no good folder found")
        msg = f"{p.name} needs a decision: {why}" + (f". Suggested: {folder}" if folder else "")
        eid = self._run_moves({"steps": steps, "kind": "inbox", "title": d.title or p.name, "message": msg,
                               "fields": fields | {"status": "inbox", "suggested_folder": folder,
                                                   "suggested_name": name}})
        return {"event_id": eid, "path": new, "folder": INBOX_NAME, "message": msg}

    def _run_moves(self, operation: dict) -> int:
        with self.filesystem_lock:
            oid = self.db.begin_moves(operation)
            return self._finish_moves(oid, operation)

    def _finish_moves(self, oid: int, operation: dict) -> int:
        filer.apply_moves(operation["steps"])
        if operation["kind"] in ("filed", "approved"):
            new = Path(operation["steps"][-1]["destination"])
            fields = operation["fields"]
            filer.write_finder_metadata(new, (fields.get("tags") or "").split(","), fields.get("summary") or "")
        eid = self.db.finish_moves(oid, operation)
        taxonomy.invalidate()
        return eid

    def recover_moves(self) -> str:
        with self.filesystem_lock:
            for oid, operation in self.db.pending_moves():
                try:
                    self._finish_moves(oid, operation)
                except (ValueError, OSError) as error:
                    log.error("interrupted move needs attention: %s", error)
                    return f"An interrupted move needs attention. {error}"
        return ""

    def approve(self, fid: int, folder: str | None = None, name: str | None = None) -> dict:
        with self.lock:
            row = self.db.get(fid)
            if not row or row["status"] != "inbox":
                raise ValueError("not an inbox item")
            p = Path(row["path"])
            folder = self._valid_folder(folder or row["suggested_folder"] or "")
            if not folder:
                raise ValueError("choose a destination folder")
            name = filer.clean_name(name or row["suggested_name"] or p.name, row["ext"] or "")
            d = Decision(folder=folder, filename=name, title=row["title"] or "", summary=row["summary"] or "",
                         tags=[t for t in (row["tags"] or "").split(",") if t], confidence=1.0)
            fields = {k: row[k] for k in ("ext", "kind", "size", "mtime", "added_at", "source_url", "title",
                                          "summary", "tags", "doc_type", "text_excerpt", "origin_name",
                                          "sensitive", "summarized")}
            fields.update(confidence=1.0, reason="Approved by you")
            info = inspect(str(p), with_text=False)
            return self._file(p, info, folder, name, d, fields, kind="approved")

    def undo(self, eid: int) -> dict:
        with self.lock:
            ev = self.db.event(eid)
            if not ev or ev["undone"] or not ev["moves"]:
                raise ValueError("nothing to undo")
            row = self.db.get(ev["file_id"]) if ev["file_id"] else None
            if row and row["path"] != ev["moves"][-1][1]:
                raise ValueError("This file has moved again. Undo its latest move first.")
            steps = filer.plan_moves([(Path(dst), Path(src)) for src, dst in reversed(ev["moves"])])
            if ev["move_identities"] and [step["identity"] for step in reversed(steps)] != ev["move_identities"]:
                raise ValueError("One of the files was replaced since Shelf moved it")
            target = Path(steps[0]["destination"])
            status = "inbox" if target.parent == ROOT / INBOX_NAME else "indexed" if target.parent == ROOT else None
            entry = self._run_moves({"steps": steps, "kind": "undone", "title": ev["title"],
                                     "message": "Restored " + filer.rel(target), "file_id": ev["file_id"],
                                     "undo_event": eid, "previous_status": status})
            return {"ok": True, "problems": [], "event_id": entry, "path": str(target)}

    # ------------------------------------------------------------ index ---
    def _note_file(self, fid: int) -> dict:
        row = self.db.get(fid)
        if not row:
            raise ValueError("Shelf could not find that file in the index")
        path = Path(row["path"])
        if not path.is_relative_to(ROOT) or file_signature(path) != (row["inode"], row["size"], row["mtime"]):
            raise ValueError("The file has moved or changed. Rescan Downloads and try again.")
        return row

    @staticmethod
    def _public_note(row: dict) -> dict:
        detail = ("id", "name", "path", "folder", "origin_name", "title", "tags", "country", "captured_at",
                  "user_note", "note_revision")
        return {key: row[key] for key in detail} | {
            "summary": row["summary"] or row["visual_caption"],
            "described_by_claude": bool(row["summarized"] == 1),
            "local_only": not cloud_candidate(row) or row["kind"] == "key",
            "keep_on_mac": bool(row["keep_on_mac"]),
        }

    def file_note(self, fid: int) -> dict:
        return self._public_note(self._note_file(fid))

    def set_cloud_hold(self, fid: int, enabled: bool) -> dict:
        if not isinstance(enabled, bool):
            raise ValueError("Provide a true or false local-only setting")
        with self.filesystem_lock, self.db.lock:
            row = self._note_file(fid)
            self.db.update(fid, keep_on_mac=int(enabled))
            return self._public_note(row | {"keep_on_mac": int(enabled)})

    def set_file_note(self, fid: int, note: str, revision: int) -> dict:
        if not isinstance(note, str) or not isinstance(revision, int):
            raise ValueError("Provide the note text and its current revision")
        note = note.strip()
        if len(note) > 2000 or "\0" in note:
            raise ValueError("Keep your note under 2,000 characters")
        with self.filesystem_lock, self.db.lock:
            row = self._note_file(fid)
            if row["note_revision"] != revision:
                raise ValueError("This note changed. Reopen it to see the latest version.")
            if row["user_note"] == note:
                return self._public_note(row)
            info = Info(path=row["path"], name=row["name"], ext=row["ext"], kind=row["kind"], size=row["size"],
                        inode=row["inode"], mtime=row["mtime"], text=note)
            fields = {"user_note": note, "note_revision": max(time.time_ns() // 1_000_000, revision + 1),
                      "note_private": int(bool(note) and private_search_context(info, row["folder"])),
                      "context_state": 0}
            self.db.update(fid, **fields)
            return self._public_note(row | fields)

    def index_path(self, path: str) -> bool:
        p = Path(path)
        info = inspect(path, with_text=True)
        signature = (info.inode, info.size, info.mtime)
        with self.filesystem_lock, self.db.lock:
            if file_signature(path) != signature:
                return False
            current = self.db.by_path(path)
            if current and signature == (current["inode"], current["size"], current["mtime"]):
                return False
            sensitive = private_path(p) or bool(private_category(info)) or bool(current and current["sensitive"])
            stale = dict(summary=None, tags=None, doc_type=None, summarized=0, context_state=0) if current else {}
            if current:
                stale.update({column: None for column in VISUAL_COLUMNS}, visual_state=0)
            self.db.upsert(path, ext=info.ext, kind=info.kind, size=info.size, inode=info.inode, mtime=info.mtime,
                           source_url=info.source_url, title=info.title_meta or None,
                           text_excerpt=(info.text[:4000] or None), sensitive=int(sensitive), **stale)
            return True

    def reconcile(self, summarize_limit: int = 0, progress: Callable[[int, int], None] | None = None) -> dict:
        """Bring the index in line with the disk: new files, moved files (by inode), deleted files."""
        with os.scandir(ROOT):
            pass  # Surface a missing or unreadable Downloads folder.
        known = self.db.all_paths()
        by_inode = {(r["inode"], r["size"], r["mtime"]): r for r in known.values() if r["inode"]}
        seen: list[str] = []
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = [d for d in dirnames if d not in WALK_SKIP and not d.startswith(".")
                           and not d.endswith((".photoslibrary", ".app"))]
            if Path(dirpath) == ROOT:
                continue  # top level is the watcher's job
            seen.extend(os.path.join(dirpath, fn) for fn in filenames if not fn.startswith("."))
        paths = set(seen)
        added = moved = updated = 0
        if progress:
            progress(0, len(seen))
        for checked, fp in enumerate(seen, 1):
            try:
                signature = file_signature(fp)
                if not signature:
                    continue
                row = known.get(fp)
                if row and signature == (row["inode"], row["size"], row["mtime"]):
                    continue
                hit = by_inode.get(signature)
                if not row and hit and hit["path"] not in paths:
                    with self.filesystem_lock:
                        if (not os.path.exists(hit["path"]) and file_signature(fp) == signature
                                and self.db.track_move(hit, fp, private_path(Path(fp)))):
                            moved += 1
                            continue
                if self.index_path(fp):
                    added += int(row is None)
                    updated += int(row is not None)
            except Exception as e:
                log.debug("index failed %s: %s", fp, e)
            finally:
                if progress and (checked % 10 == 0 or checked == len(seen)):
                    progress(checked, len(seen))
        removed = 0
        with self.filesystem_lock:
            for path, row in known.items():
                if path not in paths and not os.path.exists(path):
                    if self.db.delete_path(row["id"], path):
                        removed += 1
        done = self.summarize(summarize_limit) if summarize_limit else 0
        taxonomy.invalidate()
        return {"added": added, "updated": updated, "moved": moved, "removed": removed, "summarized": done}

    def summarize(self, limit: int, include_images: bool = False) -> int:
        if not self.s.llm_enabled:
            return 0
        n = 0
        # The CLI and the background service may share this index. Hold the lock only for one batch.
        with ThreadPoolExecutor(max_workers=DESCRIPTION_WORKERS) as workers:
            for start in range(0, limit, DESCRIPTION_WORKERS):
                with self.db.path.with_suffix(".descriptions.lock").open("a") as lease:
                    fcntl.flock(lease, fcntl.LOCK_EX)
                    rows = self.db.to_summarize(min(limit - start, DESCRIPTION_WORKERS), include_images)
                    if not rows:
                        break
                    n += sum(workers.map(self._describe_one, rows))
        return n

    def _describe_one(self, row: dict) -> int:
        p = Path(row["path"])
        signature = (row["inode"], row["size"], row["mtime"])
        if not cloud_candidate(row) or file_signature(p) != signature:
            self.db.finish_description(row, context_state=-1)
            return 0
        text = row["text_excerpt"] or ""
        ocr = row["visual_text"] or ""
        excerpt = max(text, ocr, key=len)[:6000]
        info = Info(path=str(p), name=row["origin_name"] or row["name"], ext=row["ext"], kind=row["kind"],
                    size=row["size"], inode=row["inode"], mtime=row["mtime"], text=excerpt)
        if private_search_context(info, row["folder"]):
            self.db.finish_description(row, sensitive=1)
            return 0
        source = source_domain(row["source_url"] or "")
        jpeg = None
        if row["kind"] == "image" and row["visual_state"] == 1:
            try:
                jpeg = visual.run(str(p), "jpeg")
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
                log.info("image preview unavailable for %s: %s", row["name"], e)
        # An edited or removed note can invalidate metadata from an earlier Claude pass.
        past_labels = (row["title"] or "", row["doc_type"] or "") if not (
            row["note_revision"] and row["summarized"]) else ("", "")
        indexed_title, artifact_type = past_labels
        block = (f"filename: {row['name']}\noriginal filename: {row['origin_name'] or ''}\n"
                 f"kind: {row['kind']} ({row['ext'] or 'no extension'})\nfolder path: {row['folder']}\n"
                 f"indexed title: {indexed_title}\nsource domain: {source}\n"
                 f"modified date: {time.strftime('%Y-%m-%d', time.localtime(row['mtime']))}\n"
                 f"capture date: {(row['captured_at'] or '')[:10]}\ncountry: {row['country'] or ''}\n"
                 f"artifact type: {artifact_type}\n"
                 f"indexed evidence: {'image and optional text' if jpeg else 'text excerpt' if excerpt else 'metadata only'}\n"
                 f"file text or visible OCR:\n{excerpt}")
        if row["user_note"]:
            block += f"\n\nContext supplied by the person who filed this item:\n{row['user_note']}"
        current = self.db.get(row["id"])
        if (not current or current["note_revision"] != row["note_revision"]
                or current["path"] != row["path"] or not cloud_candidate(current)):
            return 0
        if file_signature(p) != signature:
            self.db.finish_description(row, context_state=-1)
            return 0
        try:
            d = self.llm.describe(block, jpeg)
            summary = d.summary.strip()[:480]
            if not summary:
                raise ValueError("Claude returned an empty summary")
        except LLMUnavailable:
            raise
        except Exception as e:
            log.info("describe failed %s: %s", p.name, e)
            self.db.finish_description(row, context_state=-1)
            return 0
        tags = list(dict.fromkeys(t.strip()[:70] for t in d.tags if t.strip()))[:12]
        fields = dict(title=d.title.strip()[:240] or row["title"] or row["name"], summary=summary,
                      tags=",".join(tags), doc_type=d.doc_type.strip()[:80] or row["doc_type"],
                      summarized=1, context_state=1 if jpeg or excerpt or row["user_note"] else 2)
        if row["kind"] == "image":
            fields["visual_caption"] = summary
        with self.filesystem_lock:
            if file_signature(p) != signature:
                self.db.finish_description(row, context_state=-1)
                return 0
            return int(self.db.finish_description(row, **fields))

    def analyze_visual(self, row: dict, metadata_only: bool = False) -> None:
        path = row["path"]
        signature = (row["inode"], row["size"], row["mtime"])
        if file_signature(path) != signature:
            self.db.save_visuals(row, visual_state=-1)
            return
        try:
            if row["kind"] == "image":
                digest = filer.file_digest(Path(path))
                with self.visual_locks[int(digest[:2], 16) % len(self.visual_locks)]:
                    self._save_visual_analysis(row, signature, metadata_only, digest)
            else:
                self._save_visual_analysis(row, signature, metadata_only, "")
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
            log.info("visual analysis failed for %s: %s", row["name"], e)
            self.db.save_visuals(row, visual_state=-1)

    def _save_visual_analysis(self, row: dict, signature: tuple, metadata_only: bool, digest: str) -> None:
        path = row["path"]
        mode = "metadata" if metadata_only else "image" if digest else "pdf"
        data = self.db.cached_visuals(digest, metadata_only) if digest else None
        data = data or visual.read_visuals(path, mode)
        fields = visual.analyze(data, row["name"], is_image=bool(digest), metadata_only=metadata_only)
        if digest:
            fields.update(visual_digest=digest, visual_analysis=json.dumps(data))
        info = Info(path=path, name=row["name"], ext=row["ext"], kind=row["kind"], size=row["size"],
                    inode=row["inode"], mtime=row["mtime"], text=fields["visual_text"])
        fields["sensitive"] = int(row["sensitive"] or private_path(Path(path)) or bool(private_category(info)))
        if file_signature(path) == signature:
            self.db.save_visuals(row, **fields)

    # ----------------------------------------------------------- search ---
    @staticmethod
    def _public(r: dict) -> dict:
        return {k: r.get(k) for k in ("id", "path", "name", "folder", "title", "summary", "tags", "kind",
                                      "mtime", "added_at", "status", "source_url", "excerpt", "country",
                                      "captured_at", "visual_caption", "user_note", "match_detail")} | \
               {"exists": os.path.exists(r["path"]), "why": r.get("why", "")}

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
        return [self._public(dict(r, match_detail=self._match_detail(r, filters))) for r in rows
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
        if not self.s.llm_enabled or not filters.text:
            return self.search(question, 15)
        try:
            plan = self.llm.plan(question)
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
                for pick in self.llm.rerank(question, text).results:
                    row = candidates.pop(pick.id, None)
                    if row:
                        matches.append(self._public(dict(row, why=pick.why, match_detail=self._match_detail(row, filters))))
                if matches:
                    return matches
        except (RuntimeError, ValueError) as e:
            log.info("AI search fell back to local results: %s", e)
        return self.search(question, 15)
