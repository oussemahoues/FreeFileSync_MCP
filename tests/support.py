"""Shared fixture for the regression tests; contains no tests itself."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from ffs_mcp.cli import main
from ffs_mcp.core import Engine, Settings


def make_junction(link: Path, target: Path) -> None:
    """Directory junction on Windows (no privilege needed), symlink elsewhere."""
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def finished_engine(on_run=None):
    """Stand-in for the process boundary: report success, after an optional callback."""
    def run(args, **kwargs):
        if on_run:
            on_run()
        log = Path(ET.parse(args[1]).findtext("LogFolder"))/"log.txt"
        log.write_text("done")
        kwargs["stdout"].write(json.dumps({"syncResult": "success", "logFile": str(log)}).encode())
        return subprocess.CompletedProcess(args, 0)
    return run


class Workspace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.src, self.dst, self.other = (self.root/n for n in ("source", "destination", "other"))
        for d in (self.src, self.dst, self.other):
            d.mkdir()
        self.exe = self.root/"fake.exe"
        self.exe.write_text("mock engine")
        self.conf = self.root/"settings.json"
        self.state = self.root/"state"
        self.config = {"data_dir": str(self.state), "source_roots": [str(self.src)],
                       "destination_roots": [str(self.dst)], "ffs_executable": str(self.exe),
                       "execution_enabled": True}

    def save(self, **changes):
        self.conf.write_text(json.dumps(self.config | changes), encoding="utf-8")

    def engine(self, **changes):
        self.save(**changes)
        return Engine(Settings.load(self.conf))

    def saved(self):
        return json.loads(self.conf.read_text(encoding="utf-8"))

    def cli(self, *args, answer=None):
        """Run the operator CLI; answer=None means there is no interactive terminal."""
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdin.isatty", return_value=answer is not None), \
             patch("builtins.input", side_effect=lambda _="": answer() if callable(answer) else answer), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--config", str(self.conf), *args])
        return code, out.getvalue(), err.getvalue()

    def due_schedule(self, eng, **limits):
        s = eng.approve_schedule(eng.schedule("backup", 5, **limits)["schedule_id"])
        s["next_due"] = time.time()-1
        eng.store.put("schedule", s["schedule_id"], s)
        return s["schedule_id"]

    def schedule_state(self, eng, ident):
        return eng.store.get("schedule", ident)
