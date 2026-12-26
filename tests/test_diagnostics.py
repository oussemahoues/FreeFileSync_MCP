"""Diagnostics use metadata only and do not initialize state or launch executables."""
import json
import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ffs_mcp.core import Settings,Engine


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.src=self.root/"source";self.dst=self.root/"target"
        self.src.mkdir();self.dst.mkdir()
        self.conf=self.root/"settings.json";self.state=self.root/"absent"/"state"
        self.base={"data_dir":str(self.state),"comparison_roots":[str(self.src),str(self.dst)]}
        self.cfg=self.configure()

    def configure(self,**changes):
        self.conf.write_text(json.dumps(self.base|changes),encoding="utf-8")
        return Settings.load(self.conf)

    def test_comparison_only_health_and_capabilities_no_writes(self):
        from ffs_mcp.diagnostics import check_health,get_ffs_version,get_capabilities
        with patch("ffs_mcp.core.sqlite3.connect",side_effect=AssertionError("DB used")),patch("subprocess.run",side_effect=AssertionError("launch")),patch("subprocess.Popen",side_effect=AssertionError("launch")):
            h=check_health(self.cfg);v=get_ffs_version(self.cfg);c=get_capabilities(self.cfg)
        self.assertEqual(h["status"],"ok")
        self.assertTrue(h["comparison_ready"])
        self.assertFalse(h["synchronization_configured"])
        self.assertEqual(h["state"]["status"],"not_initialized")
        self.assertEqual(v["status"],"not_configured")
        self.assertEqual(c["server_version"],"0.3.0")
        self.assertEqual(c["tool_count"],20)
        self.assertFalse(c["native"]["structured_read_only_compare"])
        self.assertEqual(c["native"]["compatibility"],"unverified")
        self.assertFalse(self.state.parent.exists())

    def test_missing_root_and_missing_executable_report(self):
        from ffs_mcp.diagnostics import check_health,get_ffs_version
        ex=self.root/"exe";ex.write_bytes(b"test")
        cfg=self.configure(ffs_executable=str(ex),source_roots=[str(self.src)],destination_roots=[str(self.dst)],execution_enabled=True)
        ex.unlink();self.src.rmdir()
        v=get_ffs_version(cfg);h=check_health(cfg)
        self.assertEqual(v["status"],"unavailable")
        self.assertFalse(h["comparison_ready"])
        self.assertFalse(h["execution_preflight_ready"])
        self.assertEqual(h["status"],"degraded")

    def test_present_unknown_binary_not_certified(self):
        from ffs_mcp.diagnostics import check_health,get_ffs_version
        ex=self.root/"FreeFileSync.exe";ex.write_bytes(b"not a native executable")
        cfg=self.configure(ffs_executable=str(ex))
        v=get_ffs_version(cfg);h=check_health(cfg)
        self.assertEqual(v["status"],"unknown")
        self.assertIsNone(v["version"])
        self.assertEqual(h["native_compatibility"],"unverified")

    def test_state_header_corruption_and_existing_state_read_only(self):
        from ffs_mcp.diagnostics import check_health
        cfg=self.configure(source_roots=[str(self.src)],destination_roots=[str(self.dst)])
        e=Engine(cfg);e.create("test",str(self.src),str(self.dst))
        before={p.name:(p.stat().st_mtime_ns,p.read_bytes()) for p in self.state.glob("*.sqlite3")}
        with patch("ffs_mcp.core.sqlite3.connect",side_effect=AssertionError("DB used")):
            h=check_health(cfg)
        self.assertEqual(h["state"]["status"],"present")
        self.assertEqual(before,{p.name:(p.stat().st_mtime_ns,p.read_bytes()) for p in self.state.glob("*.sqlite3")})
        (self.state/"state.sqlite3").write_bytes(b"broken")
        self.assertEqual(check_health(cfg)["state"]["status"],"invalid")

    def test_macos_bundle_metadata_without_launch(self):
        from ffs_mcp.diagnostics import _mac_bundle_version
        app=self.root/"FreeFileSync.app"/"Contents"
        exe=app/"MacOS"/"FreeFileSync";exe.parent.mkdir(parents=True);exe.write_bytes(b"test")
        with (app/"Info.plist").open("wb") as f:
            plistlib.dump({"CFBundleExecutable":"FreeFileSync","CFBundleName":"FreeFileSync","CFBundleShortVersionString":"14.7","CFBundleVersion":"147"},f)
        v=_mac_bundle_version(exe)
        self.assertEqual(v["version"],"14.7")
        self.assertEqual(v["product_name"],"FreeFileSync")
        self.assertEqual(v["source"],"macos_bundle_plist")

    @unittest.skipUnless(os.name=="nt","Windows version-resource API")
    def test_windows_real_version_resource(self):
        from ffs_mcp.diagnostics import _windows_version
        v=_windows_version(Path(sys.executable).resolve())
        self.assertIsNotNone(v)
        self.assertRegex(v["file_version"],r"^\d+\.\d+\.\d+\.\d+$")
        self.assertEqual(v["source"],"windows_version_resource")


if __name__=="__main__":
    unittest.main()
