"""Keep a copy of chosen folders in Keeps. Nothing is ever changed or deleted on this Mac."""
from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import stat
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

from .. import filer, visual
from ..ai.credentials import Keychain
from ..config import HOME, ROOT
from ..core import WALK_SKIP
from ..db import DB
from ..extract import Info, inspect, is_partial
from ..privacy import private_path
from ..rules import private_category, private_search_context
from .keeps import Connection, ContentChanged, Disconnected, Full, Keeps, KeepsError, Unreachable
from .store import DONE, KEPT, NEW_VERSION, SOURCE, STATE, BackupStore

log = logging.getLogger("shelf.backup")

LOCATIONS = {"Downloads": ROOT, "Screenshots": HOME / "Pictures" / "Screenshots"}
SETTING = "backup"
KEYCHAIN_SERVICE = b"com.rishi.shelf.backup"

SCAN_SECONDS = 20
SETTLE_SECONDS = 60          # leave a file alone until it has stopped changing
REPEAT_SECONDS = 15 * 60     # at most one new version of the same file in this time
BATCH_FILES = 40
BATCH_BYTES = 64 * 1024 * 1024
MAX_BYTES = 5 * 1024 ** 3    # one S3 upload
MAX_VISUAL_BYTES = 300 * 1024 * 1024
UPLOADS = 4
CHECKS = 2
SHOW_ERROR_AFTER = 3
RETRY_SECONDS = 15
MAX_RETRY_SECONDS = 15 * 60
REPORT_SECONDS = 30 * 60

UNREADABLE = "Shelf couldn’t read it to check for private details"
CATEGORIES = {"keys": "Looks like a key or password", "ids": "Looks like an identity document",
              "finance": "Looks like a bank or tax document", "health": "Looks like a health document"}


class Backup:
    def __init__(self, db: DB, keychain: Keychain | None = None, locations: dict[str, Path] | None = None):
        self.db = db
        self.store = BackupStore(db)
        self.keychain = keychain or Keychain(KEYCHAIN_SERVICE)
        self.locations = locations or LOCATIONS
        self.lock = threading.RLock()
        self.choices = threading.RLock()  # A scan must not write back a choice that was just changed.
        self.wake = threading.Event()
        self.scanned = False
        self.next_scan = 0.0
        self.problem = ""
        self.current = ""
        self.pause_until = 0.0
        self.failures = 0
        self.reported: tuple[float, dict] = (0.0, {})
        self._client: Keeps | None = None

    # ---- settings --------------------------------------------------------
    def settings(self) -> dict:
        saved = json.loads(self.db.kv_get(SETTING) or "{}")
        return {"host": "", "device": "", "name": "", "enabled": False, "locations": list(self.locations)} | saved

    def _save(self, **changes) -> dict:
        settings = self.settings() | changes
        self.db.kv_set(SETTING, json.dumps(settings))
        return settings

    def _account(self, settings: dict) -> str:
        return f"{settings['host']}:{settings['device']}"

    def _valid_locations(self, names: object) -> list[str]:
        if not isinstance(names, list) or any(name not in self.locations for name in names):
            raise ValueError("Choose folders from the list.")
        return [name for name in self.locations if name in names]

    def connect(self, code: str, locations: object = None) -> dict:
        if not isinstance(code, str):
            raise ValueError("Paste the connection code from Keeps.")
        connection = Connection.from_code(code)
        chosen = self._valid_locations(list(self.locations) if locations is None else locations)
        client = Keeps(connection)
        try:
            name = client.call("hello")["name"]
        except KeepsError as error:
            client.close()
            raise ValueError(str(error)) from None
        with self.lock:
            previous = self.settings()
            settings = {"host": connection.host, "device": connection.device}
            self.keychain.put(self._account(settings), connection.secret)
            if self._account(previous) != self._account(settings):
                # Another backup starts empty. Fingerprints stay, so nothing needs to be read again.
                self.store.write(("UPDATE backup_files SET remote_place='', remote_digest='', backed_up_at=0",),
                                 ("DELETE FROM backup_gone",))
                if previous["device"]:
                    self.keychain.remove(self._account(previous))
            self._save(**settings, name=name, enabled=True, locations=chosen)
            self._use(client)
        return self.status()

    def disconnect(self) -> dict:
        with self.lock:
            settings = self.settings()
            if settings["device"]:
                self.keychain.remove(self._account(settings))
            self._save(host="", device="", name="", enabled=False)
            self._use(None)
        return self.status()

    def configure(self, payload: dict) -> dict:
        changes = {}
        if "enabled" in payload:
            if not isinstance(payload["enabled"], bool):
                raise ValueError("enabled must be true or false")
            changes["enabled"] = payload["enabled"]
        if "locations" in payload:
            changes["locations"] = self._valid_locations(payload["locations"])
        with self.lock:
            if changes.get("enabled") and not self.settings()["device"]:
                raise ValueError("Connect this Mac to Keeps first.")
            self._save(**changes)
            self._forget_unselected()
            self._resume()
        return self.status()

    def _use(self, client: Keeps | None) -> None:
        self._client = client
        self.reported = (0.0, {})
        self._resume()

    def _resume(self) -> None:
        self.problem, self.pause_until, self.failures = "", 0.0, 0
        self.next_scan = 0.0
        self.wake.set()

    def client(self) -> Keeps:
        with self.lock:
            if self._client is None:
                settings = self.settings()
                secret = self.keychain.get(self._account(settings))
                if not secret:
                    raise Disconnected("The Keeps key is missing. Connect this Mac again.")
                self._client = Keeps(Connection(settings["host"], settings["device"], secret))
            return self._client

    def active(self) -> bool:
        return bool(self.settings()["enabled"])

    # ---- finding files ---------------------------------------------------
    def _choice(self, path: str, inode: int, inherited: str, rules: dict) -> str:
        """The person's choice for this item. It follows the item through renames, moves and safe saves."""
        rule = rules["path"].get(path)
        if rule and rule["inode"] != inode:
            self.store.write(("UPDATE backup_rules SET inode=? WHERE path=?", inode, path))
        elif not rule and (rule := rules["inode"].get(inode)):
            if os.path.lexists(rule["path"]):
                rule = None
            else:
                self.store.write(("UPDATE OR REPLACE backup_rules SET path=? WHERE path=?", path, rule["path"]))
        if not rule:
            return inherited
        return "" if rule["choice"] == "auto" else rule["choice"]

    def _walk(self, folder: str, place: str, choice: str, rules: dict, found: dict, unread: list[str]) -> None:
        try:
            with os.scandir(folder) as listing:
                entries = list(listing)
        except OSError:
            unread.append(folder)
            return
        for entry in entries:
            name = entry.name
            if name.startswith("."):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    if name in WALK_SKIP or name.endswith((".app", ".photoslibrary")):
                        continue
                    self._walk(entry.path, f"{place}/{name}", self._choice(entry.path, entry.inode(), choice, rules),
                               rules, found, unread)
                elif entry.is_file(follow_symlinks=False) and not is_partial(name):
                    info = entry.stat(follow_symlinks=False)
                    found[entry.path] = (info.st_ino, info.st_size, info.st_mtime_ns, f"{place}/{name}",
                                         self._choice(entry.path, info.st_ino, choice, rules))
            except OSError:
                unread.append(entry.path)

    def _forget_unselected(self) -> None:
        selected = self.settings()["locations"]
        self.store.write(*(("DELETE FROM backup_files WHERE path>=? AND path<?", f"{root}/", f"{root}0")
                           for name, root in self.locations.items() if name not in selected))

    def scan(self) -> dict:
        """Compare the chosen folders with what was seen before."""
        with self.choices:
            return self._scan()

    def _scan(self) -> dict:
        rule_rows = self.store.rows("SELECT * FROM backup_rules")
        rules = {"path": {rule["path"]: rule for rule in rule_rows},
                 "inode": {rule["inode"]: rule for rule in rule_rows}}
        found: dict[str, tuple] = {}
        unread: list[str] = []
        for name in self.settings()["locations"]:
            root = str(self.locations[name])
            rule = rules["path"].get(root)
            self._walk(root, name, rule["choice"] if rule else "", rules, found, unread)

        self._forget_unselected()
        known = {row["path"]: row for row in self.store.rows("SELECT * FROM backup_files")}
        # A folder that cannot be read right now says nothing about its files.
        blocked = tuple(path + "/" for path in unread) + tuple(unread)
        vanished = {path: row for path, row in known.items()
                    if path not in found and not path.startswith(blocked)}
        by_version = {(row["inode"], row["size"], row["mtime_ns"]): row for row in vanished.values()}
        now = time.time()
        statements: list[tuple] = []
        added = changed = moved = 0
        for path, (inode, size, mtime_ns, place, choice) in found.items():
            place = unicodedata.normalize("NFC", place)  # Keeps stores names in this form.
            row = known.get(path)
            version = (inode, size, mtime_ns)
            if row is None and (row := by_version.pop(version, None)):
                vanished.pop(row["path"])
                statements.append(("UPDATE backup_files SET path=?, place=?, choice=? WHERE id=?",
                                   path, place, choice, row["id"]))
                # Another folder can mean another answer, such as a move into Personal.
                if row["checked"] and private_folder(path) != private_folder(row["path"]):
                    statements.append(("UPDATE backup_files SET checked=0, private='', check_at=0 WHERE id=?", row["id"]))
                moved += 1
            elif row is None:
                statements.append(("INSERT INTO backup_files(path, place, inode, size, mtime_ns, seen_at, choice) "
                                   "VALUES (?,?,?,?,?,?,?)", path, place, inode, size, mtime_ns, now, choice))
                added += 1
            elif version != (row["inode"], row["size"], row["mtime_ns"]):
                reset = NEW_VERSION | {"inode": inode, "size": size, "mtime_ns": mtime_ns, "seen_at": now,
                                       "choice": choice}
                statements.append((f"UPDATE backup_files SET {', '.join(f'{key}=?' for key in reset)} WHERE id=?",
                                   *reset.values(), row["id"]))
                changed += 1
            elif choice != row["choice"]:
                statements.append(("UPDATE backup_files SET choice=? WHERE id=?", choice, row["id"]))
        # Deletions free the unique paths that moved files may take over.
        removed = [("DELETE FROM backup_files WHERE id=?", row["id"]) for row in vanished.values()]
        removed += [("INSERT OR IGNORE INTO backup_gone VALUES (?)", row["remote_place"])
                    for row in vanished.values() if row["remote_place"]]
        if removed or statements:
            # New files in a folder that is kept on this Mac stay away from the AI provider too.
            self.store.write(*removed, *statements, (
                "UPDATE files SET keep_on_mac=1 WHERE keep_on_mac=0 AND path IN "
                "(SELECT path FROM backup_files WHERE choice='keep')",))
        # Whatever the person asked to send now has arrived, so later edits follow the usual pace.
        self.store.write((f"UPDATE backup_files AS b SET urgent=0 WHERE urgent=1 AND {DONE} AND remote_place=place",))
        self.scanned = True
        return {"added": added, "changed": changed, "moved": moved, "removed": len(vanished)}

    # ---- deciding what is private ----------------------------------------
    def private_reason(self, path: str) -> str | None:
        """Why a file should stay on this Mac, "" if it need not, or None if that is not known yet."""
        file = Path(path)
        if private_folder(path):
            return "In your Personal folder"
        info = file.lstat()
        row = self.db.by_path(path)
        unread = False
        if row and (row["inode"], row["size"], row["mtime"]) == (info.st_ino, info.st_size, info.st_mtime):
            if needs_vision(row["kind"], row["ext"], row["text_excerpt"]):
                if row["visual_state"] in (0, 2) and row["size"] < MAX_VISUAL_BYTES:
                    return None  # Shelf is about to read the text in this picture.
                unread = row["visual_state"] != 1
            details = Info(path=path, name=row["name"], ext=row["ext"] or "", kind=row["kind"] or "",
                           size=row["size"], inode=row["inode"], mtime=row["mtime"])
            texts = [row["text_excerpt"] or "", row["visual_text"] or ""]
        else:
            details = inspect(path)
            texts = [details.text]
            if needs_vision(details.kind, details.ext, details.text):
                if visual.executable() is None:
                    return None
                try:
                    if details.size >= MAX_VISUAL_BYTES:
                        raise ValueError("too large to read")
                    mode = "image" if details.kind == "image" else "pdf"
                    texts.append(" ".join(visual.read_visuals(path, mode)["text"].split()))
                except ValueError:  # Damaged, or locked with a password. A timeout is tried again later instead.
                    unread = True
        if details.ext == "svg":
            texts.append(re.sub(r"<[^>]*>", " ", file.read_text(errors="ignore")[:200_000]))
        folder = str(file.parent)
        for text in texts:
            details.text = text
            if category := private_category(details):
                return CATEGORIES[category]
            if private_search_context(details, folder):
                return "Contains private details"
        return UNREADABLE if unread else ""

    def _check(self, row: dict) -> None:
        try:
            reason = self.private_reason(row["path"])
        except FileNotFoundError:
            self.store.update(row["id"], check_at=time.time() + 30)
            return
        except Exception as error:
            log.info("private check failed for %s: %s", row["path"], error)
            self._file_failed(row, "Shelf couldn’t read this file.")
            self.store.update(row["id"], check_at=time.time() + 600)
            return
        if reason is None:
            self.store.update(row["id"], check_at=time.time() + 30)
        else:
            self.store.update_version(row, checked=1, private=reason, attempts=0, retry_at=0, error="")

    def check_some(self, workers: ThreadPoolExecutor) -> int:
        now = time.time()
        rows = self.store.rows(
            "SELECT * FROM backup_files WHERE checked=0 AND check_at<=? AND (urgent=1 OR seen_at<=?) "
            "ORDER BY urgent DESC, mtime_ns DESC LIMIT 16", now, now - SETTLE_SECONDS)
        list(workers.map(self._check, rows))
        return len(rows)

    # ---- sending ---------------------------------------------------------
    def _file_failed(self, row: dict, message: str, permanent: bool = False) -> None:
        attempts = row["attempts"] + 1
        delay = 86_400 if permanent else min(6 * 3600, 60 * 2 ** attempts)
        shown = message if permanent or attempts >= SHOW_ERROR_AFTER else ""
        self.store.update_version(row, attempts=attempts, retry_at=time.time() + delay, error=shown, urgent=0)

    def _ready(self, row: dict) -> bool:
        """Fingerprint one file. False if it should be left for later."""
        if unsupported := unsupported_reason(row):
            self._file_failed(row, unsupported, permanent=True)
            return False
        if row["digest"]:
            return True
        try:
            digest = filer.file_digest(Path(row["path"]))
            info = os.lstat(row["path"])
        except FileNotFoundError:
            return False
        except OSError as error:
            self._file_failed(row, f"Shelf couldn’t read this file: {error.strerror}.")
            return False
        if (info.st_ino, info.st_size, info.st_mtime_ns) != (row["inode"], row["size"], row["mtime_ns"]):
            return False  # The next scan sees the new version.
        row["digest"] = digest
        return self.store.update_version(row, digest=digest)

    def next_batch(self) -> list[dict]:
        now = time.time()
        rows = self.store.rows(
            f"SELECT b.* FROM {SOURCE} WHERE (b.checked=1 OR b.choice='back_up') AND NOT {KEPT} AND b.retry_at<=? "
            f"AND (NOT {DONE} OR b.remote_place<>b.place) "
            "AND (b.urgent=1 OR (b.seen_at<=? AND (b.backed_up_at<=? OR b.digest=b.remote_digest))) "
            "ORDER BY b.urgent DESC, b.mtime_ns DESC LIMIT ?",
            now, now - SETTLE_SECONDS, now - REPEAT_SECONDS, BATCH_FILES)
        batch: list[dict] = []
        total = 0
        for row in rows:
            sending = 0 if row["digest"] and row["digest"] == row["remote_digest"] else row["size"]
            if batch and total + sending > BATCH_BYTES:
                break
            if self._ready(row):
                batch.append(row)
                total += sending
        return batch

    def _allowed(self, row: dict) -> bool:
        """Asked again right before sending, because the person may have just chosen to keep the file here."""
        return bool(self.store.rows(f"SELECT 1 FROM {SOURCE} WHERE b.id=? AND NOT {KEPT}", row["id"]))

    def _commit(self, client: Keeps, batch: list[dict]) -> None:
        files = []
        for row in batch:
            file = {"path": row["place"], "digest": row["digest"], "bytes": row["size"],
                    "modifiedAt": row["mtime_ns"] // 1_000_000}
            old = row["remote_place"]
            # Another file may already have taken the old place. It speaks for itself.
            if old and old != row["place"] and not self.store.rows("SELECT 1 FROM backup_files WHERE place=?", old):
                file["from"] = old
            files.append(file)
        results = client.call("commit", files=files)["files"]
        now = time.time()
        for row, result in zip(batch, results, strict=True):
            if not result["stored"]:
                self._file_failed(row, "Keeps couldn’t confirm this file.")
                continue
            kept = self.store.write(
                ("DELETE FROM backup_gone WHERE place=?", row["place"]),
                ("UPDATE backup_files SET remote_place=?, remote_digest=?, backed_up_at=?, attempts=0, retry_at=0, "
                 "error='', urgent=0 WHERE id=?", row["place"], row["digest"],
                 row["backed_up_at"] if row["digest"] == row["remote_digest"] else now, row["id"]))
            if not kept:  # Deleted here while it was being sent.
                self.store.write(("INSERT OR IGNORE INTO backup_gone VALUES (?)", row["place"]))

    def send(self, batch: list[dict], workers: ThreadPoolExecutor) -> None:
        client = self.client()
        new = [row for row in batch if row["digest"] != row["remote_digest"]]
        targets = client.call("prepare", files=[{"digest": row["digest"], "bytes": row["size"]} for row in new])["files"] \
            if new else []

        def upload(copies: list[tuple[dict, dict]]) -> dict[int, KeepsError | OSError | None]:
            """Send identical files once. A copy that can't be sent, or is kept here, leaves it to the next one."""
            results: dict[int, KeepsError | OSError | None] = {}
            stored = copies[0][1]["stored"]
            for row, target in copies:
                if not stored:
                    if not self._allowed(row):
                        continue
                    self.current = Path(row["path"]).name
                    try:
                        client.upload(target, Path(row["path"]), row["size"])
                        stored = True
                    except Unreachable as error:
                        return results | {copy["id"]: error for copy, _ in copies if copy["id"] not in results}
                    except (KeepsError, OSError) as error:
                        results[row["id"]] = error
                        continue
                results[row["id"]] = None
            return results

        same: dict[str, list[tuple[dict, dict]]] = {}
        for row, target in zip(new, targets, strict=True):
            same.setdefault(row["digest"], []).append((row, target))
        results = {key: error for part in workers.map(upload, same.values()) for key, error in part.items()}
        ready = [row for row in batch if row["digest"] == row["remote_digest"]]
        interrupted: list[tuple[dict, KeepsError]] = []
        for row in new:
            if row["id"] not in results:
                continue  # Kept on this Mac a moment ago.
            error = results[row["id"]]
            if error is None:
                ready.append(row)
            elif isinstance(error, Unreachable):
                interrupted.append((row, error))
            elif isinstance(error, ContentChanged):
                self.store.update_version(row, digest="", retry_at=time.time() + SETTLE_SECONDS)
            elif not isinstance(error, FileNotFoundError):
                self._file_failed(row, "Shelf couldn’t read this file.")
        sent = bool(ready)
        ready = [row for row in ready if self._allowed(row)]
        if ready:
            try:
                self._commit(client, ready)
            except (Unreachable, Disconnected, Full):
                raise
            except KeepsError:
                # One refused file must not hold back the others.
                for row in ready:
                    try:
                        self._commit(client, [row])
                    except (Unreachable, Disconnected, Full):
                        raise
                    except KeepsError as error:
                        self._file_failed(row, str(error), permanent=True)
        # If others got through, or this keeps happening, these files wait their turn instead of blocking the rest.
        if interrupted and (sent or self.failures >= SHOW_ERROR_AFTER):
            for row, error in interrupted:
                self._file_failed(row, str(error))
        if interrupted and not sent:
            raise interrupted[0][1]

    def tell_gone(self) -> int:
        places = [row["place"] for row in self.store.rows("SELECT place FROM backup_gone LIMIT ?", BATCH_FILES)]
        if places:
            self.client().call("commit", gone=[{"path": place} for place in places])
            self.store.write(*(("DELETE FROM backup_gone WHERE place=?", place) for place in places))
        return len(places)

    def report(self) -> None:
        if time.time() - self.reported[0] < 60:
            return
        totals = self.store.totals()
        summary = {"files": totals["done"]["files"], "bytes": totals["done"]["bytes"],
                   "waiting": totals["waiting"]["files"], "kept": totals["kept"]["files"],
                   "failed": totals["failed"]["files"]}
        sent_at, sent = self.reported
        if summary == sent and time.time() - sent_at < REPORT_SECONDS:
            return
        self.client().call("report", **summary)
        self.reported = (time.time(), summary)

    def step(self, workers: ThreadPoolExecutor) -> bool:
        """Do one round of work. True if there may be more to do straight away."""
        if not self.scanned or not self.active() or time.time() < self.pause_until:
            return False
        try:
            batch = self.next_batch()
            if batch:
                self.send(batch, workers)
            worked = bool(self.tell_gone() or batch)
            self.report()
            self.failures, self.problem = 0, ""
            return worked
        except Disconnected as error:
            self.problem, self.pause_until = str(error), time.time() + 3600
        except Full as error:
            self.problem, self.pause_until = str(error), time.time() + 1800
        except (KeepsError, ValueError) as error:
            self.failures += 1
            self.problem = str(error)
            self.pause_until = time.time() + min(MAX_RETRY_SECONDS, RETRY_SECONDS * 2 ** min(self.failures, 6))
        finally:
            self.current = ""
        return False

    # ---- the person's choices --------------------------------------------
    def location_of(self, path: str) -> str:
        for name in self.settings()["locations"]:
            root = str(self.locations[name])
            if path == root or path.startswith(root + "/"):
                return name
        raise ValueError("Shelf backs up Downloads and Screenshots only.")

    def _rules_above(self, path: str) -> list[dict]:
        """Rules on the folders that contain this item, nearest first."""
        parents = {str(parent) for parent in Path(path).parents}
        above = [rule for rule in self.store.rows("SELECT * FROM backup_rules") if rule["path"] in parents]
        return sorted(above, key=lambda rule: -len(rule["path"]))

    def _inherits_keep(self, path: str) -> bool:
        above = self._rules_above(path)
        return bool(above) and above[0]["choice"] == "keep"

    def _own_rule(self, file: str, folder: str) -> bool:
        """Does the file, or a folder between it and this folder, have a choice of its own?"""
        return bool(self.store.rows("SELECT 1 FROM backup_rules WHERE path=?", file)) or any(
            rule["path"].startswith(folder + "/") for rule in self._rules_above(file))

    def choose_all(self, paths: object, choice: str) -> None:
        if not isinstance(paths, list) or not paths:
            raise ValueError("Choose at least one file.")
        for path in paths:
            # Sending several items at once does not release the private ones among them.
            together = choice == "back_up" and len(paths) > 1 and os.path.isfile(str(path))
            self.choose(path, "now" if together else choice)

    def choose(self, path: str, choice: str) -> None:
        """keep: never upload. back_up: upload now, even if it looks private. now: upload now unless it is kept.
        auto: follow Shelf's own check again."""
        if choice not in ("keep", "back_up", "now", "auto"):
            raise ValueError("Unknown choice.")
        with self.choices:
            self._choose(stored_path(path), choice)
        self.next_scan = 0.0
        self.wake.set()

    def _choose(self, path: str, choice: str) -> None:
        self.location_of(path)
        info = os.lstat(path)
        folder = stat.S_ISDIR(info.st_mode)
        if choice == "now" and not folder:
            self.store.write(("UPDATE backup_files SET urgent=1, retry_at=0, check_at=0, attempts=0, error='' "
                              "WHERE path=?", path))
            return
        statements: list[tuple] = []
        # Only a file can be backed up despite looking private. For a folder, private files inside stay put.
        if choice == "keep" or (choice == "back_up" and not folder):
            statements.append(("INSERT OR REPLACE INTO backup_rules VALUES (?,?,?)", path, info.st_ino, choice))
        elif self._inherits_keep(path):
            statements.append(("INSERT OR REPLACE INTO backup_rules VALUES (?,?,'auto')", path, info.st_ino))
        else:
            statements.append(("DELETE FROM backup_rules WHERE path=?", path))
        inside = path + "/", path + "0"
        if folder and choice == "keep":
            # The newest and safest choice wins over earlier ones inside the folder. Files that were already
            # kept one by one get a rule of their own, so that sending the folder later does not release them.
            statements += [
                ("DELETE FROM backup_rules WHERE path>=? AND path<? AND choice<>'keep'", *inside),
                ("INSERT OR IGNORE INTO backup_rules SELECT path, inode, 'keep' FROM files "
                 "WHERE keep_on_mac=1 AND path>=? AND path<? AND path NOT IN "
                 "(SELECT path FROM backup_files WHERE choice='keep')", *inside)]
        # The same choice keeps a file away from the AI provider.
        value = "" if choice == "auto" or (folder and choice == "back_up") else choice
        for row in self.store.under(path, "b.path, b.choice") if folder else [{"path": path, "choice": "keep"}]:
            file = row["path"]
            if folder and choice != "keep" and self._own_rule(file, path):
                continue
            if choice == "keep" or row["choice"] == "keep":
                statements.append(("UPDATE files SET keep_on_mac=? WHERE path=?", int(choice == "keep"), file))
            statements.append((
                "UPDATE backup_files SET choice=?, urgent=?, retry_at=0, check_at=0, attempts=0, error='' WHERE path=?",
                value, int(choice == "back_up"), file))
        self.store.write(*statements)

    # ---- what the app and Finder show ------------------------------------
    def folder_states(self, folder: str) -> dict[str, str]:
        """The state of everything directly inside a folder. A subfolder is done when all it should send is."""
        folder = stored_path(folder)
        self.location_of(folder)
        if not self.settings()["device"]:
            return {}
        states: dict[str, str] = {}
        rank = {"kept": 0, "done": 1, "waiting": 2, "failed": 3}
        for row in self.store.under(folder, f"b.path, b.inode, b.size, b.mtime_ns, {STATE} state"):
            name, _, deeper = row["path"][len(folder) + 1:].partition("/")
            if row["state"] == "done" and not deeper and not unchanged(row):
                row["state"] = "waiting"  # Edited a moment ago, before the next scan.
            if name not in states or rank[row["state"]] > rank[states[name]]:
                states[name] = row["state"]
        return states

    def watched_folders(self) -> list[str]:
        """Folders where Finder should show badges. None while paused, because edits would go unnoticed."""
        settings = self.settings()
        if not settings["enabled"] or not self.scanned:
            return []
        return [str(self.locations[name]) for name in settings["locations"]]

    def file_state(self, path: str) -> dict:
        rows = self.store.rows(f"SELECT {STATE} state, b.private, b.error, b.backed_up_at, b.remote_place, b.choice "
                               f"FROM {SOURCE} WHERE b.path=?", path)
        if not rows or not self.settings()["device"]:
            return {"state": ""}
        row = rows[0]
        return {"state": row["state"], "backed_up_at": row["backed_up_at"] or None, "in_keeps": bool(row["remote_place"]),
                "reason": row["error"] if row["state"] == "failed"
                else (row["private"] or "You chose to keep it on this Mac") if row["state"] == "kept" else ""}

    def items(self, state: str) -> list[dict]:
        if state not in ("failed", "kept", "waiting"):
            raise ValueError("Unknown list.")
        reason = {"failed": "b.error", "waiting": "''",
                  "kept": "CASE WHEN b.choice='keep' OR b.private='' THEN 'You chose to keep it, or Shelf marked it private' "
                          "ELSE b.private END"}[state]
        return self.store.rows(f"SELECT b.path, {reason} reason, b.size FROM {SOURCE} WHERE {STATE}=? "
                               "ORDER BY b.mtime_ns DESC LIMIT 500", state)

    def link(self, path: str) -> str:
        """Where to see this file or folder in Keeps. The part after # is never sent to a server."""
        settings = self.settings()
        if not settings["device"]:
            raise ValueError("Connect this Mac to Keeps first.")
        path = stored_path(path)
        root = self.location_of(path)
        place = root + path[len(str(self.locations[root])):]
        rows = self.store.rows("SELECT remote_place FROM backup_files WHERE path=?", path)
        if rows and not rows[0]["remote_place"]:
            raise ValueError("This file isn’t in Keeps yet.")
        if rows:
            folder, name = rows[0]["remote_place"].rsplit("/", 1)
            place = f"{quote(folder)}//{quote(name, safe='')}"
        else:
            place = quote(unicodedata.normalize("NFC", place))
        return f"{Connection(settings['host'], '', '').base}/#mac/{settings['device']}/{place}"

    def status(self) -> dict:
        settings = self.settings()
        totals = self.store.totals()
        connected = bool(settings["device"])
        if not connected:
            phase = "off"
        elif not settings["enabled"]:
            phase = "paused"
        elif self.problem:
            phase = "problem"
        elif not self.scanned:
            phase = "scanning"
        elif totals["waiting"]["files"]:
            phase = "working"
        else:
            phase = "ready"
        last = self.store.rows("SELECT max(backed_up_at) at FROM backup_files")[0]["at"]
        return {"connected": connected, "enabled": settings["enabled"], "host": settings["host"],
                "name": settings["name"], "phase": phase, "problem": self.problem, "current": self.current,
                "last_backup_at": last or None, "totals": totals,
                "locations": [{"name": name, "path": str(path), "enabled": name in settings["locations"]}
                              for name, path in self.locations.items()]}

    # ---- threads ---------------------------------------------------------
    def scan_loop(self) -> None:
        with ThreadPoolExecutor(max_workers=CHECKS, thread_name_prefix="backup-check") as workers:
            while True:
                try:
                    if self.active():
                        if time.monotonic() >= self.next_scan:
                            self.next_scan = time.monotonic() + SCAN_SECONDS
                            result = self.scan()
                            if any(result.values()):
                                log.info("backup scan: %s", result)
                        if self.check_some(workers):
                            continue
                    else:
                        self.next_scan = 0.0
                except Exception:
                    log.exception("backup scan failed")
                time.sleep(2)

    def send_loop(self) -> None:
        with ThreadPoolExecutor(max_workers=UPLOADS, thread_name_prefix="backup-send") as workers:
            while True:
                self.wake.clear()
                try:
                    more = self.step(workers)
                except Exception:
                    log.exception("backup failed")
                    more = False
                    self.pause_until = time.time() + 60
                if not more:
                    self.wake.wait(3)


def stored_path(path: object) -> str:
    """The path exactly as the disk spells it. Finder may send é as one character or as two."""
    if not isinstance(path, str) or not path.startswith("/") or os.path.normpath(path) != path:
        raise ValueError("Unknown file.")
    try:
        item = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except OSError:
        return path
    try:
        return fcntl.fcntl(item, fcntl.F_GETPATH, bytes(1024)).rstrip(b"\0").decode()
    except (OSError, UnicodeDecodeError):
        return path
    finally:
        os.close(item)


def unchanged(row: dict) -> bool:
    try:
        info = os.lstat(row["path"])
    except OSError:
        return False
    return (info.st_ino, info.st_size, info.st_mtime_ns) == (row["inode"], row["size"], row["mtime_ns"])


def private_folder(path: str) -> bool:
    file = Path(path)
    return file.is_relative_to(ROOT) and private_path(file)


def needs_vision(kind: str | None, ext: str | None, text: str | None) -> bool:
    """Is this file's text only visible by looking at it? An SVG is already text."""
    return (kind == "image" and ext != "svg") or (ext == "pdf" and len((text or "").strip()) <= 80)


def unsupported_reason(row: dict) -> str:
    if row["size"] > MAX_BYTES:
        return "Files over 5 GB can’t be backed up."
    segments = row["place"].split("/")
    if len(segments) > 60 or any(ord(char) < 32 or ord(char) == 127 for char in row["place"]):
        return "This name has characters Keeps can’t store."
    try:
        row["place"].encode()
    except UnicodeEncodeError:
        return "This name has characters Keeps can’t store."
    return ""
