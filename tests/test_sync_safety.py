"""Timeouts, cancellation, interruption and the live execution switch."""
import json
import os
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from ffs_mcp.core import SafetyError
from support import Workspace, finished_engine

# A launcher that starts a separate writer, like FreeFileSync.exe and Bin\FreeFileSync_x64.exe.
WRITER = "import sys,time\nwhile True:\n open(sys.argv[1],'a').write('x'); time.sleep(.02)\n"
LAUNCHER = "import subprocess,sys,time\nsubprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2]])\ntime.sleep(float(sys.argv[3]))\n"


class ProcessTreeTests(Workspace):
    def launch(self, launcher_seconds, timeout, writer=WRITER):
        from ffs_mcp.process import run_tree
        self.beat = self.root/"beat"
        args = [sys.executable, "-c", LAUNCHER, writer, str(self.beat), str(launcher_seconds)]
        return run_tree(args, timeout=timeout, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def assert_writer_stopped(self):
        size = self.beat.stat().st_size
        self.assertGreater(size, 0)
        time.sleep(.5)
        self.assertEqual(self.beat.stat().st_size, size, "A child process is still writing")

    def test_timeout_stops_the_child_of_the_launched_process(self):
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            self.launch(60, 2)
        self.assertTrue(caught.exception.tree_stopped)
        self.assert_writer_stopped()

    def test_child_outliving_its_launcher_is_still_the_run(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.launch(0, 2)
        self.assert_writer_stopped()

    def test_run_ends_when_the_whole_tree_ends(self):
        brief = "import sys,time\ntime.sleep(1); open(sys.argv[1],'w').write('done')\n"
        self.assertEqual(self.launch(0, 30, brief).returncode, 0)
        self.assertEqual(self.beat.read_text(), "done")

    def test_exit_code_output_and_literal_arguments(self):
        from ffs_mcp.process import run_tree
        out = self.root/"out"
        with out.open("wb") as f:
            done = run_tree([sys.executable, "-c", "import sys;print(sys.argv[1]);sys.exit(3)", "a & echo b"],
                            timeout=30, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.DEVNULL)
        self.assertEqual((done.returncode, out.read_text().strip()), (3, "a & echo b"))

    def test_engine_timeout_stops_writer_before_releasing_the_lock(self):
        eng = self.engine(run_timeout=2)
        eng.create("backup", str(self.src), str(self.dst))
        ident = eng.preview("backup")["preview_id"]
        eng.approve_preview(ident)
        from ffs_mcp.process import run_tree
        self.beat = self.root/"beat"
        def launch(args, **kwargs):
            return run_tree([sys.executable, "-c", LAUNCHER, WRITER, str(self.beat), "60"], **kwargs)
        with patch("ffs_mcp.core.run_tree", side_effect=launch):
            result = eng.execute(ident)
        self.assertEqual(result["status"], "timeout")
        self.assertTrue(result["processes_stopped"])
        self.assert_writer_stopped()
        eng.preview("backup")


class ScheduleTests(Workspace):
    def setUp(self):
        super().setUp()
        self.eng = self.engine()
        self.eng.create("backup", str(self.src), str(self.dst))
        self.ident = self.due_schedule(self.eng)

    def work(self, on_run=None):
        with patch("ffs_mcp.core.run_tree", side_effect=finished_engine(on_run)) as runner:
            result = self.eng.work_once()
        return result, runner.call_count

    def test_cancel_during_a_run_is_recorded_and_applied(self):
        seen = []
        result, _ = self.work(lambda: seen.append(self.eng.cancel_schedule(self.ident)))
        self.assertEqual(seen[0]["status"], "running")
        self.assertTrue(seen[0]["cancel_requested_at"])
        self.assertEqual(result[0]["status"], "cancelled")
        final = self.schedule_state(self.eng, self.ident)
        self.assertEqual((final["status"], final["next_due"]), ("cancelled", None))
        self.assertEqual(final["last_run_id"], result[0]["last_run_id"])

    def test_cancel_during_the_scan_prevents_the_launch(self):
        plan = self.eng._plan
        def cancel_while_scanning(job, **kw):
            self.eng.cancel_schedule(self.ident)
            return plan(job, **kw)
        with patch.object(self.eng, "_plan", side_effect=cancel_while_scanning):
            _, launches = self.work()
        self.assertEqual(launches, 0)
        self.assertEqual(self.schedule_state(self.eng, self.ident)["status"], "cancelled")

    def test_cancel_of_an_idle_schedule_does_not_wait_for_another_run(self):
        idle = self.eng.schedule("backup", 5)["schedule_id"]
        self.work(lambda: self.eng.cancel_schedule(idle))
        self.assertEqual(self.schedule_state(self.eng, idle)["status"], "cancelled")

    def test_approval_cannot_undo_a_concurrent_cancel(self):
        ident = self.eng.schedule("backup", 5)["schedule_id"]
        check = self.eng._check_job
        def cancel_meanwhile(job):
            self.eng.cancel_schedule(ident)
            return check(job)
        with patch.object(self.eng, "_check_job", side_effect=cancel_meanwhile), self.assertRaises(SafetyError):
            self.eng.approve_schedule(ident)
        self.assertEqual(self.schedule_state(self.eng, ident)["status"], "cancelled")

    def test_database_error_pauses_the_schedule(self):
        with patch.object(self.eng, "_run", side_effect=sqlite3.OperationalError("disk I/O error")):
            result = self.eng.work_once()
        self.assertEqual(result[0]["status"], "paused")
        self.assertIn("disk I/O error", result[0]["pause_reason"])

    def test_interrupted_schedule_is_paused_and_not_rerun(self):
        self.eng.store.put("schedule", self.ident, self.schedule_state(self.eng, self.ident) | {"status": "running"})
        result, launches = self.work()
        self.assertEqual(launches, 0)
        self.assertEqual(result[0]["status"], "paused")
        self.assertIn("interrupted", result[0]["pause_reason"])
        self.assertEqual(self.schedule_state(self.eng, self.ident)["status"], "paused")

    def test_interrupted_schedule_with_cancel_request_becomes_cancelled(self):
        self.eng.store.put("schedule", self.ident, self.schedule_state(self.eng, self.ident) |
                           {"status": "running", "cancel_requested_at": "earlier"})
        self.work()
        self.assertEqual(self.schedule_state(self.eng, self.ident)["status"], "cancelled")

    def test_worker_survives_a_database_error(self):
        with patch("ffs_mcp.core.Engine.work_once", side_effect=sqlite3.OperationalError("database is locked")):
            code, _, err = self.cli("worker", "--once")
        self.assertEqual(code, 0)
        self.assertIn("database is locked", err)


class ExecutionSwitchTests(Workspace):
    def setUp(self):
        super().setUp()
        self.eng = self.engine()
        self.eng.create("backup", str(self.src), str(self.dst))

    def execute(self):
        ident = self.eng.preview("backup")["preview_id"]
        self.eng.approve_preview(ident)
        with patch("ffs_mcp.core.run_tree", side_effect=finished_engine()) as runner:
            try:
                return self.eng.execute(ident)["status"]
            finally:
                self.launches = runner.call_count

    def test_switching_off_stops_a_running_server(self):
        self.assertEqual(self.execute(), "success")
        self.save(execution_enabled=False)
        with self.assertRaisesRegex(SafetyError, "disabled"):
            self.execute()
        self.assertEqual(self.launches, 0)
        self.assertFalse(self.eng.inspect("backup")["execution_enabled"])

    def test_switching_off_stops_a_running_worker(self):
        ident = self.due_schedule(self.eng)
        self.save(execution_enabled=False)
        with patch("ffs_mcp.core.run_tree", side_effect=finished_engine()) as runner:
            self.eng.work_once()
        self.assertEqual(runner.call_count, 0)
        self.assertEqual(self.schedule_state(self.eng, ident)["status"], "paused")

    def test_unreadable_settings_block_execution(self):
        self.conf.write_text("{ half written")
        with self.assertRaisesRegex(SafetyError, "disabled"):
            self.execute()

    def test_switching_on_still_needs_a_restart(self):
        self.eng = self.engine(execution_enabled=False)
        self.save(execution_enabled=True)
        with self.assertRaisesRegex(SafetyError, "restart"):
            self.execute()


if __name__ == "__main__":
    unittest.main()
