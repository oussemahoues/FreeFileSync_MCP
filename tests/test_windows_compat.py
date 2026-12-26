"""Cross-platform regressions for failures observed in Windows CI."""
from __future__ import annotations

import contextlib
import os
import sqlite3
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from ffs_mcp.core import SafetyError, Store, snapshot


class _ScandirStat:
    """Preserve actual metadata except for Windows DirEntry's documented zeros."""
    def __init__(self, original, *, reparse=False):
        self.original = original
        self.st_dev = self.st_ino = self.st_nlink = 0
        self.st_file_attributes = getattr(original, "st_file_attributes", 0)
        if reparse:
            self.st_file_attributes |= stat.FILE_ATTRIBUTE_REPARSE_POINT

    def __getattr__(self, name):
        return getattr(self.original, name)


class _WindowsDirEntry:
    def __init__(self, original, *, reparse_name=None):
        self.original = original
        self.reparse_name = reparse_name

    def __getattr__(self, name):
        return getattr(self.original, name)

    def stat(self, *, follow_symlinks=True):
        return _ScandirStat(self.original.stat(follow_symlinks=follow_symlinks),
                            reparse=self.original.name == self.reparse_name)


@contextlib.contextmanager
def windows_direntry_metadata(*, reparse_name=None):
    """Simulate only the Windows scandir metadata boundary, not actual files."""
    real_scandir = os.scandir

    @contextlib.contextmanager
    def wrapped(path):
        with real_scandir(path) as entries:
            yield (_WindowsDirEntry(entry, reparse_name=reparse_name) for entry in entries)

    with patch("ffs_mcp.core.os.scandir", side_effect=wrapped):
        yield


class WindowsCompatibilityTests(unittest.TestCase):
    def test_regular_files_are_scanned_when_direntry_identity_is_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            nested = root / "folder"
            nested.mkdir()
            (nested / "file.txt").write_bytes(b"abc")
            with windows_direntry_metadata():
                try:
                    entries = snapshot(root, {"entries": 10, "bytes": 1024}, time.monotonic() + 10)
                except SafetyError as exc:
                    self.fail(f"Regular Windows entry was misclassified: {exc}")
            self.assertEqual(set(entries), {"folder", "folder/file.txt"})
            self.assertEqual(entries["folder/file.txt"]["type"], "file")
            self.assertEqual(entries["folder/file.txt"]["size"], 3)
            self.assertEqual(entries["folder/file.txt"]["sha256"],
                             "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")

    def test_reparse_metadata_is_not_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "reparse.txt").write_bytes(b"abc")
            with windows_direntry_metadata(reparse_name="reparse.txt"):
                with self.assertRaisesRegex(SafetyError, "Link, reparse point"):
                    snapshot(root, {"entries": 10, "bytes": 1024}, time.monotonic() + 10)

    def test_sqlite_connections_close_after_normal_and_exceptional_operations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            actual_connect = sqlite3.connect
            handles = []

            def tracked_connect(*args, **kwargs):
                conn = actual_connect(*args, **kwargs)
                handles.append(conn)  # Prevent garbage collection masking leaked handles.
                return conn

            try:
                with patch("ffs_mcp.core.sqlite3.connect", side_effect=tracked_connect):
                    store = Store(root)
                    store.put("job", "backup", {"name": "backup"}, new=True)
                    self.assertEqual(store.get("job", "backup"), {"name": "backup"})
                    self.assertEqual(store.list("job"), [{"name": "backup"}])
                    with self.assertRaises(SafetyError):
                        store.put("job", "backup", {"name": "duplicate"}, new=True)
                    with self.assertRaises(SafetyError):
                        store.get("job", "missing")
                    with self.assertRaisesRegex(RuntimeError, "intentional"):
                        with store.gate():
                            raise RuntimeError("intentional")
                    # Exceptional transaction paths must preserve previously committed data.
                    self.assertEqual(store.get("job", "backup"), {"name": "backup"})
                    with store.gate():
                        self.assertEqual(store.get("job", "backup"), {"name": "backup"})
                self.assertTrue(handles)
                for index, conn in enumerate(handles):
                    with self.subTest(connection=index):
                        with self.assertRaises(sqlite3.ProgrammingError):
                            conn.execute("SELECT 1")
            finally:
                for conn in handles:
                    conn.close()
