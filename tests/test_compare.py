"""Read-only comparison contract, including zero-state startup and paging."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ffs_mcp.core import Engine, Settings, SafetyError


class CompareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.a = self.root / "left"
        self.b = self.root / "right"
        self.a.mkdir()
        self.b.mkdir()
        self.state = self.root / "missing" / "state"
        self.conf = self.root / "settings.json"
        self.config = {"data_dir": str(self.state), "comparison_roots": [str(self.a), str(self.b)]}
        self.configure()

    def configure(self, **changes):
        self.conf.write_text(json.dumps(self.config | changes), encoding="utf-8")
        self.engine = Engine(Settings.load(self.conf))

    def write(self, root, rel, data, stamp=1700000000):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        os.utime(p, (stamp, stamp))
        return p

    def compare(self, **options):
        from ffs_mcp.comparison import compare_folders
        return compare_folders(self.engine.cfg, str(self.a), str(self.b), **options)

    def fixture(self):
        for root, stamp in ((self.a, 1700000000), (self.b, 1700000100)):
            self.write(root, "same.md", b"same", stamp)
            self.write(root, "changed.md", b"left" if root == self.a else b"rght")
            self.write(root, ".obsidian/settings.json", b"not selected")
            self.write(root, "pic.PNG", b"image")
        self.write(self.a, "old.md", b"move")
        self.write(self.b, "sub/new.MD", b"move")
        self.write(self.a, "unique.md", b"left only")
        self.write(self.b, "unique2.md", b"right only")
        self.write(self.a, "left.png", b"attachment")
        self.write(self.a, "sync.ffs_db", b"internal")

    def test_startup_and_empty_inventory_do_not_create_state(self):
        self.assertFalse(self.state.parent.exists())
        self.assertEqual(self.engine.list_jobs()["managed"], [])
        self.assertEqual(self.engine.store.list("preview"), [])
        self.assertFalse(self.state.parent.exists())

    def test_content_counts_filters_timestamps_and_no_writes(self):
        self.fixture()
        def tree():
            return {str(p.relative_to(self.root)): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                    for p in self.root.rglob("*")}
        before = tree()
        with patch("ffs_mcp.core.sqlite3.connect", side_effect=AssertionError("database used")), \
             patch("ffs_mcp.core.subprocess.run", side_effect=AssertionError("native command run")):
            result = self.compare(extensions=[".MD"], exclude_dir_names=[".obsidian"], include_attachments=True)
        self.assertEqual(before, tree())
        self.assertFalse(self.state.parent.exists())
        self.assertEqual(result["groups"]["selected"]["counts"], {"identical":1,"changed":1,"left_only":2,"right_only":2})
        self.assertEqual(result["groups"]["other_files"]["counts"], {"identical":1,"changed":0,"left_only":1,"right_only":0})
        self.assertEqual(result["groups"]["selected"]["left"]["files"], 4)
        self.assertEqual(result["groups"]["selected"]["right"]["latest_modified_utc"], "2023-11-14T22:15:00+00:00")
        self.assertEqual(result["coverage"]["left"]["ignored_ffs_db"], 1)
        self.assertEqual(result["coverage"]["left"]["excluded_dirs"], 1)
        moves = [row for row in result["rows"] if row["kind"]=="possible_move"]
        self.assertEqual(len(moves),1)
        self.assertEqual(moves[0]["left_paths"],["old.md"])
        self.assertEqual(moves[0]["right_paths"],["sub/new.MD"])
        self.assertFalse(moves[0]["ambiguous"])
        self.assertNotIn("preview_id",result)
        self.assertNotIn("job_id",result)
        self.assertTrue(result["read_only"])

    def test_pagination_drift_and_ambiguity(self):
        self.fixture()
        self.write(self.a,"duplicate.md",b"move")
        first = self.compare(extensions=[".md"],limit=2)
        self.assertEqual(len(first["rows"]),2)
        second = self.compare(extensions=[".md"],limit=100,offset=first["next_offset"],expected_fingerprint=first["fingerprint"])
        self.assertEqual(first["fingerprint"],second["fingerprint"])
        move = next(r for r in second["rows"] if r["kind"]=="possible_move")
        self.assertTrue(move["ambiguous"])
        self.assertEqual(move["left_count"],2)
        self.write(self.a,"new.md",b"changed")
        with self.assertRaisesRegex(SafetyError,"fingerprint"):
            self.compare(extensions=[".md"],expected_fingerprint=first["fingerprint"])

    def test_options_and_scope_are_fail_closed(self):
        self.fixture()
        for kwargs in ({"extensions":[]},{"extensions":["md"]},{"exclude_dir_names":["../x"]},
                       {"compare_method":"size"},{"limit":0},{"offset":-1},{"expected_fingerprint":"bad"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(SafetyError):
                self.compare(**kwargs)
        from ffs_mcp.comparison import compare_folders
        with self.assertRaises(SafetyError):
            compare_folders(self.engine.cfg,str(self.a),str(self.a))
        with self.assertRaises(SafetyError):
            compare_folders(self.engine.cfg,str(self.a),str(self.root))
        self.configure(comparison_roots=[str(self.a)])
        with self.assertRaises(SafetyError):
            self.compare()
        with self.assertRaises(SafetyError):
            self.configure(comparison_roots=[str(self.root)])

    def test_filter_does_not_bypass_scan_limits_or_touch_internal_lock(self):
        self.fixture()
        self.configure(max_entries=2)
        with self.assertRaisesRegex(SafetyError,"entry limit"):
            self.compare(extensions=[".md"])
        self.configure(max_hash_bytes=1)
        with self.assertRaisesRegex(SafetyError,"hashing budget"):
            self.compare(extensions=[".md"])
        self.configure()
        self.write(self.b,"active.ffs_lock",b"lock")
        with self.assertRaisesRegex(SafetyError,"internal artifact"):
            self.compare(extensions=[".md"])

    def test_explicit_comparison_roots_do_not_grant_sync_permissions(self):
        self.assertEqual(self.engine.cfg.source_roots,())
        with self.assertRaises(SafetyError):
            self.engine.create("denied",str(self.a),str(self.b))
        self.assertFalse(self.state.parent.exists())

    def test_old_configuration_works_and_state_stays_unchanged(self):
        self.config.pop("comparison_roots")
        self.configure(source_roots=[str(self.a)],destination_roots=[str(self.b)])
        self.fixture()
        self.engine.create("job",str(self.a),str(self.b))
        before = {p.name:(p.stat().st_mtime_ns,p.read_bytes()) for p in self.state.glob("*.sqlite3")}
        with patch("ffs_mcp.core.sqlite3.connect",side_effect=AssertionError("database used")):
            self.compare(extensions=[".md"])
        self.engine.list_jobs()
        self.assertEqual(before,{p.name:(p.stat().st_mtime_ns,p.read_bytes()) for p in self.state.glob("*.sqlite3")})

    def test_empty_and_exact_case_paths(self):
        empty = self.compare()
        self.assertEqual(empty["counts"], dict.fromkeys(("identical","changed","left_only","right_only"),0))
        self.assertIsNone(empty["groups"]["selected"]["left"]["latest_modified_utc"])
        self.write(self.a,"Note.MD",b"x")
        self.write(self.b,"note.md",b"x")
        self.write(self.a,"same.md",b"same")
        self.write(self.b,"same.md",b"same")
        result = self.compare(extensions=[".md"],include_identical=True,detect_renames=False)
        self.assertEqual(result["counts"],{"identical":1,"changed":0,"left_only":1,"right_only":1})
        self.assertEqual(result["possible_moves"]["groups"],0)
        self.assertEqual(len(result["rows"]),3)
        with self.assertRaisesRegex(SafetyError,"fingerprint"):
            self.compare(offset=1)

    def test_filtered_content_is_not_hashed_and_group_paths_are_bounded(self):
        self.write(self.a,"large.bin",b"x"*1000)
        self.write(self.a,"only.md",b"a")
        self.configure(max_hash_bytes=1)
        result = self.compare(extensions=[".md"])
        self.assertEqual(result["coverage"]["left"]["filtered_files"],1)
        self.assertEqual(result["hashed_bytes"],1)
        self.configure()
        for i in range(12):
            self.write(self.a,f"{i}.md",b"move")
        self.write(self.b,"new.md",b"move")
        result = self.compare(extensions=[".md"], include_attachments=False)
        move = next(r for r in result["rows"] if r["kind"]=="possible_move")
        self.assertEqual(move["left_count"],12)
        self.assertEqual(len(move["left_paths"]),10)
        self.assertTrue(move["paths_truncated"])

    def test_reject_links_even_when_filtered(self):
        self.fixture()
        try:
            (self.a/"link.bin").symlink_to(self.b/"same.md")
        except (OSError,NotImplementedError):
            self.skipTest("Symlink creation unavailable")
        with self.assertRaisesRegex(SafetyError,"Link, reparse point"):
            self.compare(extensions=[".md"])

if __name__ == "__main__":
    unittest.main()
