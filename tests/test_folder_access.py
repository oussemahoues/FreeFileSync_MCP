"""Refused folders name the fix, and only an operator terminal can apply it."""
import json
import os
import subprocess
import threading
import unittest
from pathlib import Path

from ffs_mcp.comparison import compare_folders
from ffs_mcp.core import SafetyError, Settings
from ffs_mcp.diagnostics import check_health
from ffs_mcp.family import compare_multiple_folders
from support import Workspace


class FolderAccessTests(Workspace):
    def refused(self, fn, *args):
        with self.assertRaisesRegex(SafetyError, "allowlist") as caught:
            fn(*args)
        return str(caught.exception)

    def test_comparison_refusals_name_file_setting_and_command(self):
        cfg = self.engine().cfg
        for message in (self.refused(compare_folders, cfg, str(self.src), str(self.other)),
                        self.refused(compare_multiple_folders, cfg, [str(self.src), str(self.other)])):
            for part in (str(self.conf), "comparison_roots", "allow-folder", str(self.other), "--compare-only", "No restart is needed"):
                self.assertIn(part, message)

    def test_sync_refusal_names_file_and_the_right_setting(self):
        eng = self.engine()
        message = self.refused(eng.create, "a", str(self.other), str(self.dst))
        self.assertIn(str(self.conf), message)
        self.assertIn('"source_roots"', message)
        self.assertNotIn("allow-folder", message)  # That command never grants sync rights.
        self.assertIn('"destination_roots"', self.refused(eng.create, "a", str(self.src), str(self.other)))

    def test_suggested_command_survives_quotes_in_the_path(self):
        from ffs_mcp.core import shell_quote
        if os.name == "nt":  # PowerShell also ends a quoted string at a typographic apostrophe.
            self.assertEqual(shell_quote("C:\\l’été $x 'y'"), "'C:\\l’’été $x ''y'''")
        else:
            self.assertEqual(shell_quote("/a b/$x"), "'/a b/$x'")

    def test_health_shows_settings_path(self):
        self.assertEqual(check_health(self.engine().cfg)["settings_path"], str(self.conf))

    def test_first_grant_keeps_folders_that_were_allowed_by_default(self):
        self.save()
        code, out, err = self.cli("allow-folder", str(self.other), "--compare-only", answer=f"APPROVE {self.other}")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.saved()["comparison_roots"], [str(self.src), str(self.dst), str(self.other)])
        self.assertEqual({k: v for k, v in self.saved().items() if k != "comparison_roots"}, self.config)
        cfg = Settings.load(self.conf)
        compare_folders(cfg, str(self.src), str(self.other))
        compare_folders(cfg, str(self.src), str(self.dst))
        with self.assertRaises(SafetyError):
            cfg.pair(str(self.other), str(self.dst))

    def test_later_grant_only_appends(self):
        self.save(comparison_roots=[str(self.src)])
        self.assertEqual(self.cli("allow-folder", str(self.other), "--compare-only", answer=f"APPROVE {self.other}")[0], 0)
        self.assertEqual(self.saved()["comparison_roots"], [str(self.src), str(self.other)])

    def test_grant_needs_terminal_exact_phrase_and_explicit_scope(self):
        self.save()
        before = self.conf.read_bytes()
        self.assertEqual(self.cli("allow-folder", str(self.other), "--compare-only")[0], 2)
        self.assertEqual(self.cli("allow-folder", str(self.other), "--compare-only", answer="yes")[0], 2)
        with self.assertRaises(SystemExit):
            self.cli("allow-folder", str(self.other), answer=f"APPROVE {self.other}")
        self.assertEqual(self.conf.read_bytes(), before)

    def test_grant_rejects_state_volume_root_and_missing_folder(self):
        self.save()
        before = self.conf.read_bytes()
        self.state.mkdir()
        for bad in (self.state, self.root, Path(self.root.anchor), self.root/"absent"):
            with self.subTest(path=bad):
                self.assertEqual(self.cli("allow-folder", str(bad), "--compare-only", answer=f"APPROVE {bad}")[0], 2)
        self.assertEqual(self.conf.read_bytes(), before)

    def test_already_allowed_folder_changes_nothing(self):
        self.save()
        before = self.conf.read_bytes()
        self.assertEqual(self.cli("allow-folder", str(self.src), "--compare-only", answer="unused")[0], 0)
        self.assertEqual(self.conf.read_bytes(), before)

    @unittest.skipUnless(os.name == "nt", "Windows access rules")
    def test_grant_keeps_access_rules_set_on_the_settings_file(self):
        self.save()
        def rules():
            out = subprocess.run(["icacls", str(self.conf)], capture_output=True, text=True,
                                 errors="replace", check=True).stdout
            return sorted(line.replace(str(self.conf), "").strip() for line in out.splitlines() if ":(" in line)
        subprocess.run(["icacls", str(self.conf), "/inheritance:d"], capture_output=True, check=True)
        before = rules()
        self.assertTrue(before and not any("(I)" in rule for rule in before))
        self.assertEqual(self.cli("allow-folder", str(self.other), "--compare-only", answer=f"APPROVE {self.other}")[0], 0)
        self.assertEqual(rules(), before)
        self.assertEqual(self.saved()["comparison_roots"][-1], str(self.other))

    @unittest.skipUnless(os.name == "nt", "Windows file sharing")
    def test_grant_waits_for_a_program_that_briefly_holds_the_file(self):
        import _winapi
        self.save()
        share_read = 1  # As a virus scanner or indexer: readable, but not replaceable.
        def hold_then_approve():
            handle = _winapi.CreateFile(str(self.conf), _winapi.GENERIC_READ, share_read, 0, _winapi.OPEN_EXISTING, 0, 0)
            release = threading.Timer(.4, _winapi.CloseHandle, [handle])
            release.start()
            self.addCleanup(release.join)
            return f"APPROVE {self.other}"
        code, _, err = self.cli("allow-folder", str(self.other), "--compare-only", answer=hold_then_approve)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.saved()["comparison_roots"][-1], str(self.other))

    def test_end_of_input_is_a_refusal(self):
        self.save()
        def closed():
            raise EOFError
        code, _, err = self.cli("allow-folder", str(self.other), "--compare-only", answer=closed)
        self.assertEqual(code, 2)
        self.assertIn("not granted", err)

    def test_grant_does_not_overwrite_an_edit_made_while_waiting(self):
        self.save()
        def edit_then_approve():
            self.save(execution_enabled=False)
            return f"APPROVE {self.other}"
        code, _, err = self.cli("allow-folder", str(self.other), "--compare-only", answer=edit_then_approve)
        self.assertEqual(code, 2)
        self.assertIn("changed", err)
        self.assertEqual(self.saved(), self.config | {"execution_enabled": False})


class SettingsFileTests(Workspace):
    def test_unknown_key_is_rejected_with_suggestion(self):
        self.save(comparision_roots=[])
        with self.assertRaisesRegex(SafetyError, "comparision_roots.*comparison_roots"):
            Settings.load(self.conf)

    def test_byte_order_mark_is_accepted(self):
        self.conf.write_text(json.dumps(self.config), encoding="utf-8-sig")
        self.assertEqual(Settings.load(self.conf).source_roots, (self.src,))

    def test_non_object_settings_are_rejected(self):
        self.conf.write_text("[]")
        with self.assertRaisesRegex(SafetyError, "JSON object"):
            Settings.load(self.conf)


class UnavailablePathTests(Workspace):
    def test_missing_folder_and_program_do_not_stop_comparison(self):
        gone = self.root/"unplugged"
        eng = self.engine(destination_roots=[str(gone)], ffs_executable=str(self.root/"moved.exe"),
                          comparison_roots=[str(self.src), str(self.other), str(gone)])
        compare_folders(eng.cfg, str(self.src), str(self.other))
        health = check_health(eng.cfg)
        self.assertEqual(health["status"], "degraded")
        self.assertEqual({r["path"]: r["status"] for r in health["roots"]["comparison_roots"]},
                         {str(self.src): "accessible", str(self.other): "accessible", str(gone): "unavailable"})
        self.assertEqual(health["executable"]["status"], "unavailable")
        self.assertFalse(health["execution_preflight_ready"])

    def test_returning_folder_works_without_restart(self):
        gone = self.root/"unplugged"
        eng = self.engine(comparison_roots=[str(self.src), str(gone)])
        with self.assertRaisesRegex(SafetyError, "unavailable"):
            compare_folders(eng.cfg, str(self.src), str(gone))
        gone.mkdir()
        compare_folders(eng.cfg, str(self.src), str(gone))

    def test_missing_job_folder_does_not_hide_managed_jobs(self):
        gone = self.root/"unplugged"
        eng = self.engine(existing_job_dirs=[str(gone)])
        eng.create("backup", str(self.src), str(self.dst))
        listing = eng.list_jobs()
        self.assertEqual([j["job_id"] for j in listing["managed"]], ["backup"])
        self.assertEqual(listing["unavailable_job_dirs"], [str(gone)])

    def test_unsafe_missing_paths_still_stop_startup(self):
        for bad in ("relative/path", str(self.state/"inside")):
            with self.subTest(path=bad), self.assertRaises(SafetyError):
                self.engine(comparison_roots=[bad])

    def test_check_config_reports_missing_folder_and_fails(self):
        gone = self.root/"unplugged"
        self.save(comparison_roots=[str(self.src), str(gone)])
        code, out, _ = self.cli("check-config")
        self.assertEqual(code, 2)
        report = json.loads(out)
        self.assertEqual(report["status"], "degraded")
        self.assertEqual(report["unavailable"], [str(gone)])


if __name__ == "__main__":
    unittest.main()
