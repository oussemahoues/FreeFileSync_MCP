"""Scan, error-message, job-creation, paging and estimate regressions."""
import contextlib
import errno
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from ffs_mcp import core
from ffs_mcp.comparison import compare_folders
from ffs_mcp.core import SafetyError
from ffs_mcp.family import analyze_merge_candidates
from support import Workspace, make_junction


@contextlib.contextmanager
def unreadable(path: Path):
    """Hold a file the way another program does (Windows), or remove read permission."""
    if os.name == "nt":
        import _winapi
        handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
        try:
            yield
        finally:
            _winapi.CloseHandle(handle)
    else:
        if os.geteuid() == 0:
            raise unittest.SkipTest("root ignores permissions")
        path.chmod(0)
        try:
            yield
        finally:
            path.chmod(0o600)


class ScanTests(Workspace):
    def compare(self, eng=None, **kw):
        return compare_folders((eng or self.engine()).cfg, str(self.src), str(self.dst), **kw)

    def need_separate_names(self, first, second):
        """Skip where the disk stores both names as one, as macOS does for "straße" and "strasse"."""
        probe = self.other/first
        probe.touch()
        merged = (self.other/second).exists()
        probe.unlink()
        if merged:
            self.skipTest(f"this file system treats {first!r} and {second!r} as the same name")

    def test_excluded_junction_is_skipped_and_not_entered(self):
        (self.other/"secret.md").write_text("x")
        make_junction(self.src/"node_modules", self.other)
        self.addCleanup(lambda: os.rmdir(self.src/"node_modules") if os.name == "nt" else os.unlink(self.src/"node_modules"))
        result = self.compare(exclude_dir_names=["node_modules"])
        self.assertEqual(result["counts"]["left_only"], 0)
        self.assertEqual(result["coverage"]["left"]["excluded_dirs"], 1)
        with self.assertRaisesRegex(SafetyError, "node_modules"):
            self.compare()

    def test_excluded_name_on_a_file_is_still_compared(self):
        (self.src/"build").write_text("a file")
        self.assertEqual(self.compare(exclude_dir_names=["build"])["counts"]["left_only"], 1)

    def test_names_windows_keeps_apart_do_not_collide(self):
        self.need_separate_names("straße.md", "strasse.md")
        for name in ("straße.md", "strasse.md"):
            (self.src/name).write_text(name)
        (self.dst/"strasse.md").write_text("strasse.md")
        eng = self.engine()
        self.assertEqual(self.compare(eng)["counts"], {"identical": 1, "changed": 0, "left_only": 1, "right_only": 0})
        eng.create("backup", str(self.src), str(self.dst))
        self.assertEqual(eng.preview("backup")["counts"]["create"], 1)
        rows = analyze_merge_candidates(eng.cfg, [str(self.src), str(self.dst)], str(self.dst))["rows"]
        self.assertEqual([(r["path"], r["classification"]) for r in rows], [("straße.md", "missing_content")])

    def test_exclusion_does_not_reach_a_different_name(self):
        self.need_separate_names("Straße", "strasse")
        for name in ("Straße", "strasse"):
            (self.src/name).mkdir()
            (self.src/name/"a.md").write_text("x")
        result = self.compare(exclude_dir_names=["STRASSE"])
        self.assertEqual([r["path"] for r in result["rows"]], ["Straße/a.md"])
        self.assertEqual([r["path"] for r in self.compare(exclude_dir_names=["straße"])["rows"]], ["strasse/a.md"])

    def test_names_windows_treats_as_equal_still_collide(self):
        (self.src/"École.md").write_text("a")
        (self.dst/"école.md").write_text("a")
        eng = self.engine()
        eng.create("backup", str(self.src), str(self.dst))
        with self.assertRaisesRegex(SafetyError, "Case-only"):
            eng.preview("backup")

    @unittest.skipUnless(os.name == "nt", "compares with the real Windows file system")
    def test_name_key_agrees_with_the_file_system(self):
        for a, b in (("straße", "strasse"), ("ı", "I"), ("ſ", "s"), ("µ", "μ"), ("é", "É"), ("ǆ", "ǅ"), ("Ω", "ω")):
            with self.subTest(a=a, b=b):
                (self.other/a).write_text("x")
                self.assertEqual(core.name_key(a) == core.name_key(b), (self.other/b).exists())
                (self.other/a).unlink()

    def test_locked_file_is_named(self):
        (self.src/"sub").mkdir()
        locked = self.src/"sub"/"locked.md"
        locked.write_text("x")
        with unreadable(locked), self.assertRaisesRegex(SafetyError, r"sub/locked\.md"):
            self.compare()

    def test_leftover_lock_refusal_says_what_the_operator_can_do(self):
        (self.src/"sync.ffs_lock").write_text("")
        with self.assertRaisesRegex(SafetyError, r"sync\.ffs_lock.*interrupted.*delete"):
            self.compare()

    def test_limit_errors_give_limit_setting_and_path(self):
        (self.src/"note.md").write_text("content")
        for setting, value in (("max_entries", 1), ("max_hash_bytes", 3)):
            (self.src/"note2.md").write_text("content")
            with self.subTest(setting=setting), self.assertRaises(SafetyError) as caught:
                self.compare(self.engine(**{setting: value}))
            for part in (setting, str(value), str(self.conf), "note"):
                self.assertIn(part, str(caught.exception))

    def test_time_limit_error_gives_limit_and_setting(self):
        eng = self.engine(scan_timeout=7)
        (self.src/"note.md").write_text("content")
        with patch("ffs_mcp.core.time.monotonic", side_effect=[0]+[100]*20), self.assertRaises(SafetyError) as caught:
            self.compare(eng)
        self.assertIn("scan_timeout", str(caught.exception))
        self.assertIn("7", str(caught.exception))


class ServerErrorTests(Workspace):
    def test_unexpected_filesystem_error_states_cause_and_path(self):
        import asyncio
        from fastmcp.exceptions import ToolError
        from ffs_mcp.server import build_server
        eng = self.engine()
        error = PermissionError(errno.EACCES, "Permission denied", str(self.src))
        with patch.object(eng, "list_jobs", side_effect=error):
            server = build_server(eng)
            with self.assertRaises(ToolError) as caught:
                asyncio.run(server.call_tool("list_sync_jobs", {}))
        self.assertIn("Permission denied", str(caught.exception))
        self.assertIn(str(self.src), str(caught.exception))


class CreateJobTests(Workspace):
    def create(self, eng):
        return eng.create("backup", str(self.src), str(self.dst))

    def test_failed_creation_leaves_the_name_usable(self):
        eng = self.engine()
        failures = [("atomic_bytes", OSError("disk full"))]
        with patch("ffs_mcp.core.atomic_bytes", side_effect=failures[0][1]), self.assertRaises(OSError):
            self.create(eng)
        with patch.object(eng.store, "put", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.create(eng)
        self.assertEqual(eng.list_jobs()["managed"], [])
        self.create(eng)

    def test_leftovers_from_an_older_failure_are_named_not_deleted(self):
        eng = self.engine()
        leftover = self.state/"versions"/"backup"
        leftover.mkdir(parents=True)
        (leftover/"kept.txt").write_text("versioned data")
        with self.assertRaises(SafetyError) as caught:
            self.create(eng)
        self.assertIn(str(leftover), str(caught.exception))
        self.assertTrue((leftover/"kept.txt").exists())


class PagingAndEstimateTests(Workspace):
    def test_external_jobs_filling_a_page_do_not_promise_another(self):
        for i in range(2):
            (self.other/f"{i}.ffs_batch").write_text("<x/>")
        eng = self.engine(existing_job_dirs=[str(self.other)])
        full = eng.list_jobs(limit=2)
        self.assertEqual((len(full["external_read_only"]), full["next_offset"]), (2, None))
        first = eng.list_jobs(limit=1)
        self.assertEqual((len(first["external_read_only"]), first["next_offset"]), (1, 1))

    def test_list_calls_accept_every_offset_the_schema_allows(self):
        eng = self.engine()
        for call in (eng.list_jobs, eng.results, eng.schedules):
            with self.subTest(call=call.__name__):
                self.assertIsNone(call(offset=200000)["next_offset"])
                with self.assertRaises(SafetyError):
                    call(offset=200001)

    def test_only_identical_content_gets_the_two_second_tolerance(self):
        def counts(source, target, seconds):
            for folder, text, stamp in ((self.src, source, 1700000000), (self.dst, target, 1700000000+seconds)):
                (folder/"a.txt").write_text(text)
                os.utime(folder/"a.txt", (stamp, stamp))
            return eng.preview("backup")["counts"]["possible_overwrite"]
        eng = self.engine()
        eng.create("backup", str(self.src), str(self.dst))
        self.assertEqual(counts("same", "same", 1.9), 0)
        self.assertEqual(counts("same", "same", -1.9), 0)
        self.assertEqual(counts("same", "same", 2), 0)
        self.assertEqual(counts("same", "same", 3), 1)
        self.assertEqual(counts("same", "diff", 1), 1)


if __name__ == "__main__":
    unittest.main()
