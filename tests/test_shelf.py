import sqlite3
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from shelfd import core, db, filer, taxonomy, visual
from shelfd.config import Settings
from shelfd.rules import Decision


class ShelfTests(unittest.TestCase):
    def setUp(self):
        context = self.enterContext(ExitStack())
        self.root = Path(context.enter_context(TemporaryDirectory())).resolve() / "Downloads"
        self.root.mkdir()
        context.enter_context(patch.multiple(db, ROOT=self.root, ensure_dirs=lambda: None))
        for module in (core, filer, taxonomy):
            context.enter_context(patch.object(module, "ROOT", self.root))
        taxonomy.invalidate()
        context.callback(taxonomy.invalidate)
        self.db_path = self.root.parent / "test.db"

    def open(self):
        store = db.DB(self.db_path)
        self.addCleanup(store.conn.close)
        return core.Shelf(Settings(llm_enabled=False), store)

    def test_search_migrates_existing_index_and_matches_gps_date_ocr_and_original_name(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.executescript(db.SCHEMA)
            conn.execute("CREATE VIRTUAL TABLE files_fts USING fts5(name, content='files', content_rowid='id')")
            conn.execute("INSERT INTO files(path,name,folder,origin_name) VALUES (?,?,?,?)",
                         (str(self.root / "Paper.pdf"), "Paper.pdf", ".", "OriginalDownload.pdf"))
        store = self.open().db
        self.assertEqual(store.search("OriginalDownload.pdf")[0]["name"], "Paper.pdf")
        country = visual.country_at(53.0793, 8.8017)
        self.assertEqual(country, "Germany")
        self.assertEqual(visual.country_at(28.6139, 77.2090), "India")
        store.upsert(str(self.root / "IMG_001.jpg"), kind="image", visual_state=1,
                     visual_context=country + " August 2026", visual_text="DoubtBench IndoML Poster")
        store.upsert(str(self.root / "Germany-Report.pdf"), kind="document", summary="Germany August 2026")
        self.assertEqual([r["name"] for r in store.search("Germany photos August 2026")], ["IMG_001.jpg"])
        self.assertEqual(store.search("DoubtBench poster IndoML")[0]["name"], "IMG_001.jpg")

    def test_undo_approval_restores_inbox_and_uses_actual_path_on_collision(self):
        shelf = self.open()
        (self.root / "Research").mkdir()
        incoming = self.root / "notes.txt"
        incoming.write_text("original notes")
        first = shelf.process(str(incoming))
        fid = shelf.db.by_path(first["path"])["id"]
        filed = shelf.approve(fid, "Research", "notes.txt")
        shelf.undo(filed["event_id"])
        self.assertEqual(shelf.db.get(fid)["status"], "inbox")
        incoming.write_text("another file")
        restored = shelf.undo(first["event_id"])
        self.assertEqual(Path(restored["path"]).name, "notes_2.txt")
        self.assertEqual(shelf.db.get(fid)["path"], restored["path"])
        self.assertEqual(incoming.read_text(), "another file")

    def test_bulk_enrichment_waits_for_ocr_and_keeps_private_files_local(self):
        shelf = self.open()
        shelf.s.llm_enabled = True
        contents = (("street.jpg", "image", "CITY HALL"), ("identity.jpg", "image", "Passport Number"),
                    ("notes.md", "document", "Meeting notes on time series forecasting."),
                    ("demo.mov", "video", ""))
        ids = {}
        for filename, kind, text in contents:
            path = self.root / filename
            path.write_bytes(b"file fixture")
            signature = path.stat()
            ids[filename] = shelf.db.upsert(str(path), ext=path.suffix[1:], kind=kind, inode=signature.st_ino,
                    mtime=signature.st_mtime, size=signature.st_size, visual_state=2 if kind == "image" else 0,
                    text_excerpt=text if kind != "image" else "", summarized=1)
        self.assertEqual(shelf.db.description_counts()["waiting"], 2)
        self.assertEqual({r["name"] for r in shelf.db.to_summarize(10, include_images=True)}, {"notes.md", "demo.mov"})
        for filename, kind, text in contents:
            if kind == "image":
                shelf.db.update(ids[filename], visual_state=1, visual_text=text)
        response = SimpleNamespace(title="Searchable title", summary="A searchable description.",
                                   tags=["searchable"], doc_type="artifact")
        with patch.object(visual, "run", return_value=b"jpeg") as prepare, \
             patch.object(shelf.llm, "describe", return_value=response) as claude:
            self.assertEqual(shelf.summarize(10, include_images=True), 3)
            self.assertEqual(shelf.summarize(10, include_images=True), 0)
            prepare.assert_called_once_with(str(self.root / "street.jpg"), "jpeg")
            self.assertEqual(sum(call.args[1] == b"jpeg" for call in claude.call_args_list), 1)
            self.assertTrue(any("metadata only" in call.args[0] for call in claude.call_args_list))
            self.assertTrue(all("Passport Number" not in call.args[0] for call in claude.call_args_list))
        reopened = self.open().db
        self.assertEqual(reopened.get(ids["street.jpg"])["visual_caption"], response.summary)
        self.assertEqual(reopened.get(ids["identity.jpg"])["sensitive"], 1)
        self.assertEqual(reopened.description_counts()["metadata_only"], 1)
        self.assertFalse(reopened.to_summarize(10, include_images=True))

    def test_rescan_removes_a_missing_top_level_file_from_the_queue(self):
        shelf = self.open()
        path = self.root / "removed.txt"
        shelf.db.upsert(str(path), kind="document", context_state=-1)
        self.assertEqual(shelf.db.description_counts()["failed"], 1)
        self.assertEqual(shelf.reconcile()["removed"], 1)
        self.assertEqual(shelf.db.description_counts()["failed"], 0)

    def test_user_note_is_searchable_and_refreshes_existing_metadata_in_place(self):
        shelf = self.open()
        shelf.s.llm_enabled = True
        file = self.root / "Research/deck.txt"
        file.parent.mkdir()
        file.write_text("Presentation slides with the draft program and session outline.")
        shelf.index_path(str(file))
        fid = shelf.db.by_path(str(file))["id"]
        shelf.db.update(fid, title="Obsolete conference", summary="Previously described slides", context_state=1, summarized=1)
        unrelated = self.root / "new.txt"
        unrelated.write_text("Some unrelated text")
        shelf.index_path(str(unrelated))

        first = shelf.set_file_note(fid, "Cedar Grove workshop speaker rehearsal", 0)
        self.assertEqual(shelf.search("cedar grove")[0]["user_note"], first["user_note"])
        self.assertEqual(shelf.db.to_summarize(1)[0]["id"], fid)
        self.assertEqual(shelf.file_note(fid)["summary"], "Previously described slides")
        with self.assertRaisesRegex(ValueError, "note changed"):
            shelf.set_file_note(fid, "stale editor", 0)

        previous_job = shelf.db.get(fid)
        second = shelf.set_file_note(fid, "Cedar Grove workshop closing slides", first["note_revision"])
        self.assertFalse(shelf.db.finish_description(previous_job, context_state=1, summary="Stale reply"))
        answer = SimpleNamespace(title="Cedar Grove closing slides", summary="Closing slides for the Cedar Grove workshop.",
                                 tags=["cedar grove", "workshop"], doc_type="presentation")
        with patch.object(shelf.llm, "describe", return_value=answer) as claude:
            self.assertEqual(shelf.summarize(1), 1)
        self.assertIn(second["user_note"], claude.call_args.args[0])
        self.assertNotIn("Obsolete conference", claude.call_args.args[0])
        self.assertEqual(shelf.file_note(fid)["summary"], answer.summary)
        self.assertEqual(shelf.db.get(fid)["path"], str(file))
        self.assertEqual(self.open().file_note(fid)["user_note"], second["user_note"])

        private = shelf.set_file_note(fid, "Contains a passport number", second["note_revision"])
        self.assertTrue(private["local_only"])
        self.assertEqual(shelf.search("passport number")[0]["id"], fid)
        self.assertNotIn(fid, [r["id"] for r in shelf.db.search("passport number", public_only=True)])
        self.assertNotIn(fid, [r["id"] for r in shelf.db.to_summarize(10)])
        removed = shelf.set_file_note(fid, "", private["note_revision"])
        self.assertFalse(removed["local_only"])
        self.assertEqual(shelf.db.to_summarize(1)[0]["id"], fid)

    def test_recovers_after_archiving_but_before_filing_new_version(self):
        shelf = self.open()
        old = self.root / "Research/Paper.txt"
        old.parent.mkdir()
        old.write_text("first version")
        shelf.index_path(str(old))
        incoming = self.root / "new.txt"
        incoming.write_text("second version")
        decision = Decision(folder="Research", filename="Paper.txt", previous_version="Research/Paper.txt", confidence=1)
        apply = filer.apply_moves

        def interrupt(steps):
            apply(steps[:1])
            raise KeyboardInterrupt

        with patch.object(shelf, "decide", return_value=decision), patch.object(filer, "apply_moves", interrupt):
            with self.assertRaises(KeyboardInterrupt):
                shelf.process(str(incoming))
        self.assertFalse(old.exists())
        self.assertEqual(len(shelf.db.pending_moves()), 1)
        reopened = self.open()
        self.assertEqual(reopened.recover_moves(), "")
        self.assertFalse(reopened.db.pending_moves())
        self.assertEqual(old.read_text(), "second version")
        reopened.undo(reopened.db.events(limit=1)[0]["id"])
        self.assertEqual(old.read_text(), "first version")
        self.assertEqual(incoming.read_text(), "second version")
