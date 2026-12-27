import os
import shutil
import subprocess
import tempfile
import time
import unicodedata
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from shelfd import config, core, db, filer, privacy, taxonomy
from shelfd.backup import service
from shelfd.backup.keeps import Connection, ContentChanged, Disconnected, Full, KeepsError, Unreachable

CODE = "keeps/keeps.test/" + "0" * 8 + "-0000-4000-8000-" + "0" * 12 + "." + "s" * 43


class FakeKeychain:
    def __init__(self):
        self.saved = {}

    def get(self, account):
        return self.saved.get(account, "")

    def put(self, account, key):
        self.saved[account] = key

    def remove(self, account):
        self.saved.pop(account, None)


class FakeKeeps:
    """Behaves like the Keeps API: content by fingerprint, and one entry per place."""

    def __init__(self):
        self.blobs, self.places, self.gone, self.uploads, self.fail, self.on_upload = {}, {}, set(), [], None, None

    def call(self, action, **body):
        if self.fail:
            raise self.fail
        if action == "hello":
            return {"name": "Test Mac"}
        if action == "prepare":
            return {"files": [{"stored": f["digest"] in self.blobs, "digest": f["digest"]} for f in body["files"]]}
        if action == "commit":
            results = []
            for f in sorted(body.get("files", []), key=lambda f: "from" in f):
                if "bad" in f["path"]:
                    raise KeepsError("Invalid path.")
                if stored := f["digest"] in self.blobs:
                    self.places[f["path"]] = f["digest"]
                    self.gone.discard(f["path"])
                    if f.get("from") and f["from"] != f["path"]:
                        self.places.pop(f["from"], None)
                results.append({"stored": stored})
            self.gone.update(g["path"] for g in body.get("gone", []) if g["path"] in self.places)
            return {"files": results}
        return {}

    def upload(self, target, path, size):
        if self.on_upload:
            self.on_upload(path)
        if filer.file_digest(path) != target["digest"]:
            raise ContentChanged("changed")
        self.blobs[target["digest"]] = path.read_bytes()
        self.uploads.append(path.name)


class BackupTests(unittest.TestCase):
    def setUp(self):
        home = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, home)
        self.root, self.shots = home / "Downloads", home / "Pictures" / "Screenshots"
        self.root.mkdir()
        self.shots.mkdir(parents=True)
        for module in (db, core, filer, privacy, taxonomy, service):
            patcher = patch.object(module, "ROOT", self.root)
            patcher.start()
            self.addCleanup(patcher.stop)
        for patcher in (patch.object(db, "ensure_dirs", lambda: None), patch.object(service, "SETTLE_SECONDS", -1),
                        patch.object(service, "REPEAT_SECONDS", -1)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.store = db.DB(home / "test.db")
        self.addCleanup(self.store.conn.close)
        self.keeps, self.keychain = FakeKeeps(), FakeKeychain()
        self.workers = ThreadPoolExecutor(2)
        self.addCleanup(self.workers.shutdown)
        self.backup = service.Backup(self.store, self.keychain, {"Downloads": self.root, "Screenshots": self.shots})
        patcher = patch.object(service, "Keeps", lambda connection: self.keeps)
        patcher.start()
        self.addCleanup(patcher.stop)

    def connect(self):
        return self.backup.connect(CODE)

    def file(self, path, text="content"):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        return file

    def run_all(self):
        self.backup.pause_until = 0
        self.backup.scan()
        while self.backup.check_some(self.workers):
            pass
        while self.backup.step(self.workers):
            pass

    def states(self, folder=""):
        return self.backup.folder_states(str(self.root / folder) if folder else str(self.root))

    def test_nothing_happens_before_the_person_connects(self):
        self.file("a.txt")
        self.backup.scan()
        self.assertFalse(self.backup.step(self.workers))
        self.assertEqual((self.keeps.uploads, self.states(), self.backup.status()["phase"]), ([], {}, "off"))
        with self.assertRaises(ValueError):
            self.backup.configure({"enabled": True})

    def test_key_goes_to_the_keychain_and_not_to_the_database(self):
        self.connect()
        self.store.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.assertNotIn(b"s" * 43, self.store.path.read_bytes())
        self.assertEqual(list(self.keychain.saved.values()), ["s" * 43])
        self.assertNotIn("s" * 43, str(self.backup.status()))
        self.backup.disconnect()
        self.assertEqual(self.keychain.saved, {})
        for bad in ("", "keeps.test", CODE + "x", CODE.replace("keeps.test", "evil.test/x"), "https://keeps.test"):
            with self.assertRaises(ValueError):
                Connection.from_code(bad)
        self.assertEqual(Connection.from_code(CODE).base, "https://keeps.test")

    def test_moves_edits_copies_and_deletions(self):
        self.connect()
        first = self.file("College/a.txt", "one")
        self.file("copy.txt", "one")
        (self.shots / "note.txt").write_text("shot")
        self.run_all()
        self.assertEqual(sorted(self.keeps.places), ["Downloads/College/a.txt", "Downloads/copy.txt", "Screenshots/note.txt"])
        self.assertEqual(self.states(), {"College": "done", "copy.txt": "done"})
        sent = len(self.keeps.uploads)

        moved = self.root / "Sem 5" / "b.txt"
        moved.parent.mkdir()
        first.rename(moved)
        self.run_all()
        self.assertEqual(len(self.keeps.uploads), sent, "a move must not upload again")
        self.assertIn("Downloads/Sem 5/b.txt", self.keeps.places)
        self.assertNotIn("Downloads/College/a.txt", self.keeps.places)

        moved.write_text("two, edited")
        self.backup.scan()
        self.assertEqual(self.states("Sem 5"), {"b.txt": "waiting"})
        self.run_all()
        self.assertEqual(self.keeps.blobs[self.keeps.places["Downloads/Sem 5/b.txt"]], b"two, edited")

        moved.unlink()
        self.run_all()
        self.assertEqual(self.keeps.gone, {"Downloads/Sem 5/b.txt"})
        self.assertIn("Downloads/Sem 5/b.txt", self.keeps.places)

    def test_identical_copies_are_uploaded_once(self):
        self.connect()
        for name in ("a.txt", "b.txt", "Sub/c.txt"):
            self.file(name, "the same")
        self.run_all()
        self.assertEqual((len(self.keeps.uploads), len(self.keeps.places)), (1, 3))

    def test_a_copy_that_cannot_be_sent_does_not_hold_back_the_others(self):
        self.connect()
        faults = {"deleted": lambda path: path.unlink(), "edited": lambda path: path.write_text("another text"),
                  "kept": lambda path: self.backup.choose(str(path), "keep")}
        for number, (name, fault) in enumerate(faults.items()):
            with self.subTest(name):
                for copy in ("a", "b", "c"):
                    self.file(f"{name}/{copy}.txt", f"the same {number}")
                self.backup.scan()
                while self.backup.check_some(self.workers):
                    pass
                tried = []

                def once(path):
                    if path.parent.name != name:
                        return  # Left over from the case before.
                    tried.append(path)
                    if len(tried) == 1:
                        fault(path)
                self.keeps.on_upload = once
                if name == "kept":  # Chosen after the batch was picked, and before its first upload.
                    first = Path(self.backup.next_batch()[0]["path"])
                    real = self.keeps.call

                    def call(action, **body):
                        if action == "prepare":
                            fault(first)
                        return real(action, **body)
                    tried.append(first)
                    with patch.object(self.keeps, "call", call):
                        self.backup.step(self.workers)
                else:
                    self.backup.step(self.workers)
                sent = {place for place in self.keeps.places if f"/{name}/" in place}
                self.assertEqual((len(tried), len(sent)), (2, 2))
                self.assertFalse(any(place.endswith(f"/{name}/{tried[0].name}") for place in sent))

    def test_the_log_never_holds_an_upload_address(self):
        import logging

        from shelfd.__main__ import setup_logging
        root, client = logging.getLogger(), logging.getLogger("httpx2")
        self.addCleanup(root.setLevel, root.level)
        self.addCleanup(client.setLevel, client.level)
        root.setLevel(logging.INFO)  # What the service runs with.
        client.setLevel(logging.NOTSET)
        with patch("logging.basicConfig"):
            setup_logging(False)
        self.assertFalse(client.isEnabledFor(logging.INFO))

    def test_a_new_file_at_an_old_place_does_not_erase_the_moved_one(self):
        self.connect()
        old = self.file("report.txt", "january")
        self.run_all()
        old.rename(self.root / "january.txt")
        self.file("report.txt", "february")
        self.run_all()
        text = {place: self.keeps.blobs[digest] for place, digest in self.keeps.places.items()}
        self.assertEqual(text, {"Downloads/report.txt": b"february", "Downloads/january.txt": b"january"})

    def test_private_files_stay_unless_the_person_sends_them(self):
        self.connect()
        self.file("Personal/diary.txt")
        self.file("aadhaar.txt")
        self.file("notes.txt", "api_key = 'abcdefghijklmnop1234'")
        self.file("ok.txt")
        self.run_all()
        self.assertEqual(sorted(self.keeps.places), ["Downloads/ok.txt"])
        self.assertEqual(self.states(), {"Personal": "kept", "aadhaar.txt": "kept", "notes.txt": "kept", "ok.txt": "done"})
        self.assertIn("identity", self.backup.file_state(str(self.root / "aadhaar.txt"))["reason"])
        # Backing up a folder does not release what is private inside it. Choosing the file does.
        self.backup.choose(str(self.root / "Personal"), "back_up")
        self.run_all()
        self.assertEqual(sorted(self.keeps.places), ["Downloads/ok.txt"])
        self.backup.choose(str(self.root / "Personal/diary.txt"), "back_up")
        self.run_all()
        self.assertEqual(sorted(self.keeps.places), ["Downloads/Personal/diary.txt", "Downloads/ok.txt"])

    def test_moving_a_file_into_personal_is_noticed(self):
        self.connect()
        file = self.file("plan.txt")
        with patch.object(self.backup, "step", return_value=False):
            self.run_all()
        (self.root / "Personal").mkdir()
        file.rename(self.root / "Personal/plan.txt")
        self.run_all()
        self.assertEqual(self.keeps.places, {})

    def test_keep_on_this_mac_follows_renames_edits_and_safe_saves(self):
        self.connect()
        file, folder = self.file("secret plan.txt"), self.file("Draft/x.txt").parent
        self.backup.choose(str(file), "keep")
        self.backup.choose(str(folder), "keep")
        self.run_all()
        folder.rename(self.root / "Draft 2")
        self.file("Draft 2/later.txt")
        renamed = self.root / "renamed.txt"
        file.rename(renamed)
        renamed.write_text("edited after the rename")
        self.run_all()
        replacement = self.file(".tmp-save", "saved by an editor")
        os.replace(replacement, renamed)
        self.run_all()
        renamed.rename(self.root / "again.txt")
        (self.root / "again.txt").write_text("edited once more")
        self.run_all()
        self.assertEqual(self.keeps.places, {})
        self.assertEqual(self.states(), {"Draft 2": "kept", "again.txt": "kept"})
        self.backup.choose(str(self.root / "Draft 2/x.txt"), "auto")
        self.run_all()
        self.assertEqual(list(self.keeps.places), ["Downloads/Draft 2/x.txt"])
        self.backup.choose(str(self.root / "Draft 2"), "back_up")
        self.run_all()
        self.assertIn("Downloads/Draft 2/later.txt", self.keeps.places)

    def test_the_index_and_backup_agree_on_keep_on_this_mac(self):
        self.connect()
        shelf = core.Shelf(config.Settings(llm_enabled=False), self.store)
        file = self.file("Notes/a.txt")
        shelf.index_path(str(file))
        row = self.store.by_path(str(file))
        shelf.set_cloud_hold(row["id"], True)
        self.run_all()
        self.assertEqual(self.keeps.places, {})
        self.backup.choose(str(file), "back_up")
        self.assertEqual(self.store.get(row["id"])["keep_on_mac"], 0)
        self.run_all()
        self.assertEqual(list(self.keeps.places), ["Downloads/Notes/a.txt"])
        self.backup.choose(str(file.parent), "keep")
        self.assertEqual(self.store.get(row["id"])["keep_on_mac"], 1)

    def test_sending_a_folder_does_not_release_files_kept_one_by_one(self):
        self.connect()
        shelf = core.Shelf(config.Settings(llm_enabled=False), self.store)
        held, other = self.file("Work/held.txt", "held"), self.file("Work/other.txt", "other")
        for file in (held, other):
            shelf.index_path(str(file))
        shelf.set_cloud_hold(self.store.by_path(str(held))["id"], True)  # Before backup knew about it.
        self.run_all()
        for choice in ("back_up", "keep", "back_up"):
            self.backup.choose(str(held.parent), choice)
            self.run_all()
        self.assertEqual(list(self.keeps.places), ["Downloads/Work/other.txt"])
        self.assertEqual([self.store.by_path(str(file))["keep_on_mac"] for file in (held, other)], [1, 0])

    def test_new_files_in_a_kept_folder_stay_away_from_the_ai_provider(self):
        self.connect()
        shelf = core.Shelf(config.Settings(llm_enabled=False), self.store)
        self.file("Work/a.txt")
        self.backup.choose(str(self.root / "Work"), "keep")
        shelf.index_path(str(self.file("Work/b.txt")))
        self.run_all()
        self.assertEqual(self.store.by_path(str(self.root / "Work/b.txt"))["keep_on_mac"], 1)

    def test_accented_names_match_in_either_spelling(self):
        self.connect()
        self.file(unicodedata.normalize("NFD", "Café/Résumé.txt"))
        self.run_all()
        for form in ("NFC", "NFD"):
            path = unicodedata.normalize(form, str(self.root / "Café/Résumé.txt"))
            self.assertTrue(self.backup.link(path).endswith("/Downloads/Caf%C3%A9//R%C3%A9sum%C3%A9.txt"))
            self.assertEqual(list(self.backup.folder_states(os.path.dirname(path)).values()), ["done"])
        self.assertEqual(list(self.keeps.places), ["Downloads/Café/Résumé.txt"])

    def test_pictures_wait_until_their_text_was_read(self):
        self.connect()
        shelf = core.Shelf(config.Settings(llm_enabled=False), self.store)
        file = self.file("Media/card.png")
        shelf.index_path(str(file))
        self.run_all()
        self.assertEqual(self.states("Media"), {"card.png": "waiting"})
        row = self.store.by_path(str(file))
        self.store.save_visuals(row, visual_state=1, visual_text="1234 5678 9012 Unique Identification Authority UIDAI")
        self.store.conn.execute("UPDATE backup_files SET check_at=0")
        self.run_all()
        self.assertEqual((self.keeps.places, self.states("Media")), ({}, {"card.png": "kept"}))

    def test_a_file_that_cannot_be_checked_stays_until_the_person_sends_it(self):
        self.connect()
        (self.shots / "locked.png").write_bytes(b"not a picture")
        (self.shots / "slow.png").write_bytes(b"takes too long")
        (self.shots / "icon.svg").write_text("<svg><text>hello</text></svg>")
        (self.shots / "card.svg").write_text("<svg><text>Permanent Account Number ABCDE1234F</text></svg>")
        shelf = core.Shelf(config.Settings(llm_enabled=False), self.store)
        failed = self.file("Media/broken.jpg")
        shelf.index_path(str(failed))
        self.store.save_visuals(self.store.by_path(str(failed)), visual_state=-1)

        def read(path, mode):
            if "slow" in path:
                raise subprocess.TimeoutExpired("vision", 40)
            raise ValueError("unreadable")
        with patch.object(service.visual, "executable", return_value=Path("/usr/bin/true")), \
                patch.object(service.visual, "read_visuals", side_effect=read):
            self.run_all()
        self.assertEqual(list(self.keeps.places), ["Screenshots/icon.svg"])
        self.assertEqual(self.backup.folder_states(str(self.shots)),
                         {"locked.png": "kept", "slow.png": "waiting", "icon.svg": "done", "card.svg": "kept"})
        self.assertEqual(self.backup.file_state(str(failed))["reason"], service.UNREADABLE)
        self.backup.choose(str(self.shots / "locked.png"), "back_up")
        self.run_all()
        self.assertIn("Screenshots/locked.png", self.keeps.places)

    def test_an_unreadable_folder_is_not_mistaken_for_deleted_files(self):
        self.connect()
        self.file("Locked/a.txt")
        self.run_all()
        real = os.scandir
        with patch.object(service.os, "scandir", side_effect=lambda p: (_ for _ in ()).throw(PermissionError()) if str(p).endswith("Locked") else real(p)):
            self.run_all()
        shutil.move(self.shots, self.shots.with_name("Elsewhere"))
        self.run_all()
        self.assertEqual((self.keeps.gone, self.states("Locked")), (set(), {"a.txt": "done"}))

    def test_a_file_that_changes_during_upload_is_sent_again_whole(self):
        self.connect()
        file = self.file("live.txt", "before")

        def edit(path):
            self.keeps.on_upload = None
            path.write_text("after, longer")
        self.keeps.on_upload = edit
        self.run_all()
        self.assertEqual(self.keeps.places, {})
        self.store.conn.execute("UPDATE backup_files SET retry_at=0")
        self.run_all()
        self.assertEqual(self.keeps.blobs[self.keeps.places["Downloads/live.txt"]], b"after, longer")
        self.assertEqual(file.read_text(), "after, longer")

    def test_choosing_keep_during_an_upload_or_a_scan_wins(self):
        self.connect()
        first, second = self.file("during upload.txt", "a"), self.file("during scan.txt", "b")

        def keep(path):
            if path == first:
                self.backup.choose(str(first), "keep")
        self.keeps.on_upload = keep
        real, clicks = self.backup._forget_unselected, []

        def click():  # The scan has read the rules, and has not written anything yet.
            clicks.append(Thread(target=self.backup.choose, args=(str(second), "keep")))
            clicks[-1].start()
            real()
        self.backup.scan()
        with patch.object(self.backup, "_forget_unselected", click):
            self.backup.scan()
        clicks[0].join(5)
        self.run_all()
        self.assertEqual((self.keeps.places, set(self.states().values())), ({}, {"kept"}))

    def test_a_file_deleted_during_upload_is_marked(self):
        self.connect()
        self.file("brief.txt")
        real = self.keeps.call

        def call(action, **body):
            if action == "commit" and body.get("files"):
                (self.root / "brief.txt").unlink(missing_ok=True)
                self.backup.scan()
            return real(action, **body)
        with patch.object(self.keeps, "call", call):
            self.run_all()
        self.assertEqual(self.keeps.gone, {"Downloads/brief.txt"})

    def test_faults_pause_and_recover(self):
        self.connect()
        self.file("a.txt")
        for fault, phase in ((Unreachable("offline"), "problem"), (Full("full"), "problem"), (Disconnected("gone"), "problem")):
            self.keeps.fail = fault
            self.run_all()
            status = self.backup.status()
            self.assertEqual((status["phase"], status["problem"]), (phase, str(fault)))
            self.assertGreater(self.backup.pause_until, time.time())
        self.keeps.fail = None
        self.backup.configure({"enabled": True})
        self.run_all()
        self.assertEqual((list(self.keeps.places), self.backup.status()["phase"]), (["Downloads/a.txt"], "ready"))

    def test_one_refused_or_stubborn_file_does_not_stop_the_others(self):
        self.connect()
        self.file("bad.txt")
        self.file("good.txt")
        self.file("line\nbreak.txt")
        self.file("stubborn.txt", "x")

        def upload(path):
            if path.name == "stubborn.txt":
                raise Unreachable("interrupted")
        self.keeps.on_upload = upload
        self.run_all()
        self.assertEqual(list(self.keeps.places), ["Downloads/good.txt"])
        self.assertEqual(self.states(), {"bad.txt": "failed", "good.txt": "done", "line\nbreak.txt": "failed",
                                         "stubborn.txt": "waiting"})
        self.assertEqual(len(self.backup.items("failed")), 2)

    def test_turning_a_folder_off_stops_it_without_marking_files_deleted(self):
        self.connect()
        (self.shots / "one.txt").write_text("1")
        self.run_all()
        self.backup.configure({"locations": ["Downloads"]})
        (self.shots / "two.txt").write_text("2")
        self.run_all()
        self.assertEqual((list(self.keeps.places), self.keeps.gone), (["Screenshots/one.txt"], set()))
        with self.assertRaises(ValueError):
            self.backup.configure({"locations": ["Documents"]})

    def test_back_up_now_on_several_items_leaves_private_ones(self):
        self.connect()
        paths = [str(self.file(name)) for name in ("aadhaar.txt", "a.txt", "b.txt")]
        with patch.object(service, "SETTLE_SECONDS", 3600):
            self.run_all()
            self.assertEqual(self.keeps.places, {})
            self.backup.choose_all(paths, "back_up")
            self.run_all()
            self.assertEqual(sorted(self.keeps.places), ["Downloads/a.txt", "Downloads/b.txt"])
            self.backup.choose_all(paths[:1], "back_up")
            self.run_all()
            self.assertIn("Downloads/aadhaar.txt", self.keeps.places)
            # Once sent, later edits wait until the file settles again.
            Path(paths[1]).write_text("half written")
            self.run_all()
        self.assertEqual(self.keeps.blobs[self.keeps.places["Downloads/a.txt"]], b"content")

    def test_badge_changes_as_soon_as_a_file_is_edited(self):
        self.connect()
        file = self.file("a.txt")
        self.assertEqual(self.backup.watched_folders(), [])
        self.run_all()
        self.assertEqual((self.states(), len(self.backup.watched_folders())), ({"a.txt": "done"}, 2))
        file.write_text("edited just now")
        self.assertEqual(self.states(), {"a.txt": "waiting"})
        self.backup.configure({"enabled": False})
        self.assertEqual(self.backup.watched_folders(), [])

    def test_links_open_the_file_or_folder(self):
        self.connect()
        file = self.file("Sem 5/a #1.txt")
        self.run_all()
        base = "https://keeps.test/#mac/" + CODE.split("/")[2].split(".")[0]
        self.assertEqual(self.backup.link(str(file)), base + "/Downloads/Sem%205//a%20%231.txt")
        self.assertEqual(self.backup.link(str(file.parent)), base + "/Downloads/Sem%205")
        with self.assertRaises(ValueError):
            self.backup.link("/etc/passwd")

    def test_hidden_partial_and_project_folders_are_skipped(self):
        self.connect()
        for path in (".hidden", "movie.mp4.crdownload", "app/node_modules/x.js", "app/.git/config", "Tool.app/x"):
            self.file(path)
        os.symlink("/etc/hosts", self.root / "link")
        self.run_all()
        self.assertEqual(self.keeps.places, {})


if __name__ == "__main__":
    unittest.main()
