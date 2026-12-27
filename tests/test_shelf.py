import sqlite3
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from shelfd import core, db, filer, privacy, search, taxonomy, visual
from shelfd.config import Settings
from shelfd.extract import Info, inspect
from shelfd.rules import Decision, private_category


class ShelfTests(unittest.TestCase):
    def setUp(self):
        context = self.enterContext(ExitStack())
        self.root = Path(context.enter_context(TemporaryDirectory())).resolve() / "Downloads"
        self.root.mkdir()
        context.enter_context(patch.multiple(db, ROOT=self.root, ensure_dirs=lambda: None))
        for module in (core, filer, privacy, search, taxonomy):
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
        store.upsert(str(self.root / "IMG_001.jpg"), kind="image", visual_state=1, country=country,
                     captured_at="2026-08-17T13:38:00", visual_context=country + " August 2026",
                     visual_text="DoubtBench IndoML Poster")
        store.upsert(str(self.root / "Germany-Report.pdf"), kind="document", summary="Germany August 2026")
        self.assertEqual([r["name"] for r in store.search("Germany photos August 2026")], ["IMG_001.jpg"])
        self.assertEqual(store.search("DoubtBench poster IndoML")[0]["name"], "IMG_001.jpg")
        store.upsert(str(self.root / "IMG_002.jpg"), kind="image", country="India", captured_at="2023-02-08T13:45:00",
                     visual_context="India February 2023")
        self.assertFalse(store.search("Germany photos February 2023"))

    def test_filtered_search_stays_constrained_after_the_ai_query_expands(self):
        shelf = self.open()
        shelf.s.llm_enabled = True
        for name, country in (("IMG_01.jpg", "Germany"), ("IMG_02.jpg", "India")):
            path = self.root / name
            path.write_bytes(b"image fixture")
            shelf.db.upsert(str(path), kind="image", country=country, captured_at="2026-08-01T10:00:00",
                            visual_caption="Trees beside the river", mtime=path.stat().st_mtime)
        right = shelf.db.by_path(str(self.root / "IMG_01.jpg"))["id"]
        with patch.object(shelf.llm, "plan", return_value=SimpleNamespace(keywords=["trees", "river"], folder_hint="")), \
             patch.object(shelf.llm, "rerank", return_value=SimpleNamespace(results=[SimpleNamespace(id=right, why="Tree line")])) as rerank:
            hits = shelf.ask("Trees in Germany photos August 2026")
            self.assertEqual([r["id"] for r in hits], [right])
            self.assertNotIn("IMG_02.jpg", rerank.call_args.args[1])
        with patch.object(shelf.search_engine, "_spotlight") as spotlight:
            self.assertFalse(shelf.search("Germany photos February 2023"))
            spotlight.assert_not_called()

    def test_search_prefers_titles_and_identifies_schedule_text_matches(self):
        shelf = self.open()
        for filename, details in (
            ("lecture.pdf", {"title": "Introduction to UML and design"}),
            ("timetable.png", {"title": "Course timetable", "visual_text": "UML Tuesday 10:00 " * 20}),
        ):
            file = self.root / filename
            file.touch()
            shelf.db.upsert(str(file), **details)
        hits = shelf.search("uml")
        self.assertEqual([hit["name"] for hit in hits], ["lecture.pdf", "timetable.png"])
        self.assertEqual(hits[1]["match_detail"], "Schedule text · uml")

    def test_extraction_issue_list_matches_the_failed_count(self):
        store = self.open().db
        for filename, kind, state in (("broken.jpg", "image", -1), ("readable.jpg", "image", 1),
                                      ("queued.pdf", "document", 0)):
            store.upsert(str(self.root / filename), kind=kind, ext=filename.split(".")[-1], size=1024,
                         visual_state=state)
        issues = store.extraction_issues()
        self.assertEqual([row["name"] for row in issues], ["broken.jpg"])
        self.assertEqual(len(issues), store.visual_counts()["failed"])

    def test_private_text_is_found_anywhere_and_quickly(self):
        def category(text):
            return private_category(Info(path="/x/note.txt", name="note.txt", ext="txt", kind="document", size=1,
                                         inode=1, mtime=0, text=text))
        padding = "ordinary words, 12 of them\n" * 90
        for expected, text in (("ids", f"{padding}ABCDE1234F {padding}Permanent Account Number"),
                               ("finance", f"{padding}Closing Balance\n{padding}statement of account"),
                               ("health", f"Haemoglobin{padding}Patient Name"), ("keys", padding + '"private_key" : "x"'),
                               (None, f"{padding}Closing Balance{padding}")):
            self.assertEqual(category(text), expected)
        started = time.perf_counter()
        category("the closing words of a long page " * 200)
        self.assertLess(time.perf_counter() - started, 0.2)

    def test_source_domains_and_manual_keep_on_mac(self):
        shelf = self.open()
        shelf.s.llm_enabled = True
        path = self.root / "reference.txt"
        path.write_text("Discovery notes from a technical project.")
        shelf.index_path(str(path))
        row = shelf.db.by_path(str(path))
        info = inspect(str(path))
        info.source_url = "https://user:secret@example.org/signed/path?sig=secret#fragment"
        info.referrer = "https://example.net/project?token=secret"
        block = core.file_block(info)
        self.assertIn("example.org", block)
        self.assertIn("example.net", block)
        self.assertNotIn("secret", block)
        self.assertNotIn("signed/path", block)

        result = shelf.set_cloud_hold(row["id"], True)
        self.assertTrue(result["local_only"])
        self.assertTrue(shelf.search("reference.txt"))
        self.assertFalse(shelf.db.search("reference.txt", public_only=True))
        self.assertFalse(shelf.db.to_summarize(1))
        self.assertFalse(shelf.db.finish_description(row, context_state=1))
        with patch.object(shelf.llm, "classify") as classify:
            shelf.decide(info)
            classify.assert_not_called()
        self.assertTrue(self.open().file_note(row["id"])["keep_on_mac"])
        shelf.set_cloud_hold(row["id"], False)
        self.assertEqual(shelf.db.to_summarize(1)[0]["id"], row["id"])

    def test_image_copies_reuse_ocr_and_keep_per_file_date_fallback(self):
        shelf = self.open()
        for name in ("IMG_20260817.jpg", "IMG_20260818.jpg"):
            path = self.root / name
            path.write_bytes(b"identical synthetic photo bytes")
            shelf.index_path(str(path))
        normalized = {"text": "Welcome to the workshop", "labels": ["sign"], "country": ""}
        with patch.object(visual, "read_visuals", return_value=normalized) as analyzer:
            for row in shelf.db.to_analyze(10):
                shelf.analyze_visual(row)
            analyzer.assert_called_once()
        first = shelf.db.by_path(str(self.root / "IMG_20260817.jpg"))
        second = shelf.db.by_path(str(self.root / "IMG_20260818.jpg"))
        self.assertEqual(first["visual_digest"], second["visual_digest"])
        self.assertEqual(first["visual_text"], second["visual_text"])
        self.assertNotEqual(first["captured_at"], second["captured_at"])

    def test_undo_approval_restores_inbox_and_uses_actual_path_on_collision(self):
        shelf = self.open()
        (self.root / "Research").mkdir()
        incoming = self.root / "notes.txt"
        incoming.write_text("original notes")
        first = shelf.process(str(incoming))
        fid = shelf.db.by_path(first["path"])["id"]
        filed = shelf.approve(fid, "Research", "notes.txt")
        history = {event["id"]: event for event in shelf.db.events()}
        self.assertFalse(history[first["event_id"]]["can_undo"])
        self.assertTrue(history[filed["event_id"]]["can_undo"])
        undo_approval = shelf.undo(filed["event_id"])
        event = shelf.db.events()[0]
        self.assertEqual(shelf.db.last_event_id(), event["id"])
        self.assertEqual(event["reverses_event_id"], filed["event_id"])
        self.assertEqual(event["restored_path"], undo_approval["path"])
        self.assertFalse(event["can_undo"])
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

    def test_paused_scan_indexes_top_level_downloads_without_filing_them(self):
        shelf = self.open()
        file = self.root / "current-notes.txt"
        file.write_text("Synthetic notes about paper manufacturing.")
        (self.root / "partial.txt.crdownload").write_text("Partial file")
        shelf.reconcile()
        self.assertEqual(shelf.search("manufacturing")[0]["path"], str(file))
        self.assertEqual(shelf.db.counts()["indexed"], 1)
        self.assertFalse(shelf.db.events())
        self.assertTrue(file.exists())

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
        old = self.root / "Research/Paper-v1.txt"
        old.parent.mkdir()
        shared = ("The benchmark evaluates neural language models for reliable scientific classification under "
                  "controlled experimental conditions using repeated measurements, public reference datasets, "
                  "frozen checkpoints, synthetic adversarial examples, and randomly selected baselines.")
        old.write_text(shared + " Initial table.")
        shelf.index_path(str(old))
        incoming = self.root / "Paper-v2.txt"
        incoming.write_text(shared + " Updated appendix.")
        decision = Decision(folder="Research", filename="Paper-v2.txt", previous_version="Research/Paper-v1.txt", confidence=1)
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
        self.assertEqual((old.parent / "Paper-v2.txt").read_text(), shared + " Updated appendix.")
        reopened.undo(reopened.db.events(limit=1)[0]["id"])
        self.assertEqual(old.read_text(), shared + " Initial table.")
        self.assertEqual(incoming.read_text(), shared + " Updated appendix.")

    def test_unsure_replacement_goes_to_inbox_and_preserves_current_file(self):
        shelf = self.open()
        current = self.root / "Research/Draft-v3.txt"
        current.parent.mkdir()
        current.write_text("This is the current manuscript.")
        shelf.index_path(str(current))
        earlier = self.root / "Draft-v1.txt"
        earlier.write_text("Older different text from the initial proposal.")
        proposed = Decision(folder="Research", filename=current.name, previous_version="Research/Draft-v3.txt", confidence=1)
        with patch.object(shelf, "decide", return_value=proposed):
            result = shelf.process(str(earlier))
        self.assertEqual(result["folder"], "_Inbox")
        self.assertEqual(current.read_text(), "This is the current manuscript.")
        self.assertFalse((current.parent / "_old-versions").exists())
