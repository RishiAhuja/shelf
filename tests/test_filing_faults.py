"""Filing must recover by itself from faults that are nobody's mistake."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from shelfd import core, db, filer, privacy, taxonomy
from shelfd.ai.service import LLMUnavailable
from shelfd.config import Settings
from shelfd.runtime import watcher


class FilingFaultTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve() / "Downloads"
        (self.root / "_Inbox").mkdir(parents=True)
        self.enterContext(patch.object(db, "ensure_dirs", lambda: None))
        for module in (core, db, filer, privacy, taxonomy, watcher):
            self.enterContext(patch.object(module, "ROOT", self.root))
        taxonomy.invalidate()
        self.addCleanup(taxonomy.invalidate)
        self.settings = Settings(paused=False, grace_minutes=0, llm_enabled=False)
        store = db.DB(self.root.parent / "test.db")
        self.addCleanup(store.conn.close)
        self.shelf = core.Shelf(self.settings, store)
        self.watcher = watcher.Watcher(self.shelf, self.settings)
        self.enterContext(patch.object(self.watcher, "notify_fallback"))

    def ticks(self, count=2):
        for _ in range(count):
            self.watcher.tick()

    def test_a_failed_move_does_not_block_later_files(self):
        first, second = self.root / "a.txt", self.root / "b.txt"
        first.write_text("a")
        second.write_text("b")
        with patch.object(filer, "apply_moves", side_effect=OSError(28, "No space left")), self.assertRaises(OSError):
            self.shelf.process(str(first))
        first.unlink()
        self.shelf.process(str(second))
        self.assertFalse(second.exists())
        self.assertFalse(self.shelf.recover_moves())

    def test_a_new_download_may_reuse_the_name_of_one_that_failed(self):
        file = self.root / "report.txt"
        file.write_text("one")
        with patch.object(self.shelf, "process", side_effect=RuntimeError("temporary")), \
                self.assertLogs("shelf.watcher", "ERROR"):
            self.ticks()
        self.ticks()
        self.assertTrue(file.exists(), "the same file is not tried again and again")
        replacement = self.root / ".new"
        replacement.write_text("two")
        os.replace(replacement, file)
        self.ticks()
        self.assertFalse(file.exists())

    def test_a_read_error_clears_once_downloads_is_readable(self):
        with patch.object(watcher.os, "scandir", side_effect=PermissionError("no")):
            self.watcher.tick()
        self.assertIn("Cannot read", self.watcher.last_error)
        self.watcher.tick()
        self.assertEqual(self.watcher.last_error, "")

    def test_a_download_that_reserved_its_full_size_is_left_until_it_stops_changing(self):
        file = self.root / "video.bin"
        file.write_bytes(bytes(100))
        self.watcher.tick()
        os.utime(file, ns=(1, 1))
        with patch.object(self.shelf, "process") as process:
            self.watcher.tick()
            process.assert_not_called()
            self.watcher.tick()
            process.assert_called_once()

    def test_a_file_waits_through_an_ai_outage_and_then_uses_the_inbox(self):
        file = self.root / "notes.txt"
        file.write_text("hello")
        outage = LLMUnavailable("offline")
        with patch.object(self.shelf, "process", side_effect=outage) as process:
            self.ticks(5)
            process.assert_called_once_with(str(file), wait_for_ai=True)
        self.assertGreater(self.watcher.pending()[0]["seconds_left"], 200)
        with patch.object(watcher, "AI_RETRY_SECONDS", -1), patch.object(self.shelf, "process", side_effect=outage) as process:
            self.watcher.state[str(file)]["retry_at"] = 0
            self.ticks(watcher.AI_RETRIES)
            self.assertFalse(process.call_args.kwargs["wait_for_ai"])

    def test_long_names_keep_their_ending_and_fit_the_disk(self):
        for name in ("x" * 230, "न" * 150):
            cleaned = filer.clean_name(name + ".pdf", "pdf")
            self.assertTrue(cleaned.endswith(".pdf"))
            self.assertLessEqual(len(cleaned.encode()), 255)


if __name__ == "__main__":
    unittest.main()
