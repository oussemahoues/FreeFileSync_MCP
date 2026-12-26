import json
import os
import subprocess
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from ffs_mcp.core import Engine, Settings, SafetyError


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.src=self.root/"source"; self.dst=self.root/"destination"; self.imports=self.root/"external"
        for d in (self.src,self.dst,self.imports):
            d.mkdir()
        self.exe=self.root/"fake.exe"
        self.exe.write_text("mock engine")
        self.conf=self.root/"settings.json"
        self.conf.write_text(json.dumps({"data_dir":str(self.root/"state"),
            "source_roots":[str(self.src)], "destination_roots":[str(self.dst)],
            "existing_job_dirs":[str(self.imports)], "ffs_executable":str(self.exe),
            "execution_enabled":True,"max_hash_bytes":1000000}),encoding="utf-8")
        self.eng=Engine(Settings.load(self.conf))
        (self.src/"new.txt").write_text("source")
        (self.dst/"old.txt").write_text("old target")
    
    def create(self, mode="update", name="backup"):
        return self.eng.create(name,str(self.src),str(self.dst),mode)

    def mock_engine(self, exit_code=0, result="success", bad_json=False, log=True):
        def run(args, **kwargs):
            self.assertEqual(args[0],str(self.exe))
            self.assertFalse(kwargs["shell"])
            xml=ET.parse(args[1])
            self.assertEqual(xml.findtext("Synchronize/DeletionPolicy"),"Versioning")
            self.assertEqual(xml.findtext("Batch/ErrorDialog"),"Cancel")
            self.assertEqual(xml.find("Batch/ProgressDialog").get("AutoClose"),"true")
            logdir=Path(xml.findtext("LogFolder"))
            lp=logdir/"test.html"
            if log:
                lp.write_text("<html><style>ignored</style><p>Copied file</p><script>not displayed</script></html>")
            payload={"syncResult":result,"processedItems":1,"errors":0,"warnings":0,"logFile":str(lp)}
            kwargs["stdout"].write(b"not json" if bad_json else json.dumps(payload).encode())
            return subprocess.CompletedProcess(args,exit_code)
        return run

    def test_create_inspect_xml(self):
        job=self.create()
        root=ET.parse(job["batch_path"]).getroot()
        self.assertEqual(root.get("XmlFormat"),"23")
        gui=ET.parse(job["native_gui_preview_path"]).getroot()
        self.assertEqual(gui.get("XmlType"),"GUI")
        self.assertIsNone(gui.find("Batch"))
        self.assertEqual(root.find("Synchronize/Differences").get("RightOnly"),"none")
        self.assertEqual(root.findtext("Compare/Symlinks"),"Exclude")
        self.assertEqual(root.findtext("PostSyncCommand"),"")
        self.assertEqual(self.eng.list_jobs()["managed"][0]["job_id"],"backup")
        with self.assertRaises(SafetyError):
            self.create()

    def test_update_and_mirror_estimates(self):
        self.create()
        p=self.eng.preview("backup")
        self.assertEqual(p["counts"],{"create":1,"possible_overwrite":0,"delete":0})
        self.create("mirror","mirror")
        m=self.eng.preview("mirror")
        self.assertEqual(m["counts"]["delete"],1)
        self.assertIn("NOT a native",m["warning"])
    
    def test_unapproved_and_single_use(self):
        self.create()
        p=self.eng.preview("backup")["preview_id"]
        with self.assertRaises(SafetyError):
            self.eng.execute(p)
        self.eng.approve_preview(p)
        with patch("ffs_mcp.core.subprocess.run",side_effect=self.mock_engine()) as runner:
            r=self.eng.execute(p)
            self.assertEqual(r["status"],"success")
            self.assertEqual(runner.call_count,1)
            self.assertEqual(self.eng.result(r["run_id"])["exit_code"],0)
            log=self.eng.log(r["run_id"])
            self.assertIn("Copied file",log["text"])
            self.assertNotIn("not displayed",log["text"])
            with self.assertRaises(SafetyError):
                self.eng.execute(p)
    
    def test_drift_detected_and_config_tamper(self):
        job=self.create()
        p=self.eng.preview("backup")["preview_id"]
        self.eng.approve_preview(p)
        (self.src/"new.txt").write_text("new version")
        with self.assertRaisesRegex(SafetyError,"changed"):
            self.eng.execute(p)
        self.assertEqual(self.eng.get_preview(p)["approval"],"invalidated")
        Path(job["batch_path"]).write_text("<tampered/>")
        with self.assertRaisesRegex(SafetyError,"configuration changed"):
            self.eng.preview("backup")
    
    def test_reject_outside_nested_and_empty_mirror(self):
        with self.assertRaisesRegex(SafetyError,"allowlist"):
            self.eng.create("bad",str(self.root),str(self.dst))
        with self.assertRaises(SafetyError):
            self.eng.create("bad2",str(self.src),str(self.src))
        self.create("mirror")
        (self.src/"new.txt").unlink()
        with self.assertRaisesRegex(SafetyError,"Empty-source"):
            self.eng.preview("backup")
        
    def test_link_and_case_conflict(self):
        self.create()
        link=self.src/"symlink"
        try:
            link.symlink_to(self.dst/"old.txt")
        except (PermissionError,NotImplementedError,OSError):
            self.skipTest("Symlinks not available")
        with self.assertRaisesRegex(SafetyError,"Link"):
            self.eng.preview("backup")
    
    def test_type_conflict(self):
        self.create()
        (self.dst/"new.txt").mkdir()
        with self.assertRaisesRegex(SafetyError,"type conflict"):
            self.eng.preview("backup")
    
    def test_hardlink_rejected(self):
        self.create()
        try:
            os.link(self.src/"new.txt",self.src/"alias.txt")
        except OSError:
            self.skipTest("Hardlinks not available")
        with self.assertRaisesRegex(SafetyError,"Hardlinked"):
            self.eng.preview("backup")

    def test_unverified_result_and_untrusted_log(self):
        self.create()
        ident=self.eng.preview("backup")["preview_id"]; self.eng.approve_preview(ident)
        with patch("ffs_mcp.core.subprocess.run",side_effect=self.mock_engine(bad_json=True)):
            result=self.eng.execute(ident)
        self.assertEqual(result["status"],"unverified")
        self.assertEqual(result["exit_code"],0)
        self.assertFalse(result["log_available"])
        with self.assertRaises(SafetyError):
            self.eng.log(result["run_id"])

    def test_nonzero_status_and_timeout(self):
        self.create()
        p=self.eng.preview("backup")["preview_id"]; self.eng.approve_preview(p)
        with patch("ffs_mcp.core.subprocess.run",side_effect=self.mock_engine(1,"warning")):
            self.assertEqual(self.eng.execute(p)["status"],"warning")
        p=self.eng.preview("backup")["preview_id"]; self.eng.approve_preview(p)
        with patch("ffs_mcp.core.subprocess.run",side_effect=subprocess.TimeoutExpired("mock",1)):
            self.assertEqual(self.eng.execute(p)["status"],"timeout")

    def test_expired_preview(self):
        self.create()
        ident=self.eng.preview("backup")["preview_id"]
        p=self.eng.store.get("preview",ident); p["expiry_epoch"]=time.time()-1
        self.eng.store.put("preview",ident,p)
        with self.assertRaisesRegex(SafetyError,"expired"):
            self.eng.approve_preview(ident)

    def test_schedule_pending_paused_and_run(self):
        self.create()
        s=self.eng.schedule("backup",5,0)
        self.assertEqual(s["status"],"pending_approval")
        self.assertEqual(self.eng.work_once(),[])
        s=self.eng.approve_schedule(s["schedule_id"])
        s["next_due"]=time.time()-1
        self.eng.store.put("schedule",s["schedule_id"],s)
        self.assertEqual(self.eng.work_once()[0]["status"],"paused")
        s=self.eng.schedule("backup",5,100)
        s=self.eng.approve_schedule(s["schedule_id"])
        s["next_due"]=time.time()-1
        self.eng.store.put("schedule",s["schedule_id"],s)
        with patch("ffs_mcp.core.subprocess.run",side_effect=self.mock_engine()):
            s=self.eng.work_once()[0]
        self.assertEqual(s["status"],"active")
        self.assertTrue(s["last_run_id"])
        self.assertEqual(self.eng.cancel_schedule(s["schedule_id"])["status"],"cancelled")
    
    def test_external_inspection_is_read_only(self):
        job=self.create()
        p=self.imports/"imported.ffs_batch"
        p.write_bytes(Path(job["batch_path"]).read_bytes())
        ext=self.eng.list_jobs()["external_read_only"][0]
        self.assertEqual(self.eng.inspect(ext["job_id"])["execution_allowed"],False)
        with self.assertRaises(SafetyError):
            self.eng.preview(ext["job_id"])
    
    def test_execution_disabled(self):
        self.create()
        data=json.loads(self.conf.read_text()); data["execution_enabled"]=False
        self.conf.write_text(json.dumps(data))
        e=Engine(Settings.load(self.conf))
        p=e.preview("backup")["preview_id"]; e.approve_preview(p)
        with self.assertRaisesRegex(SafetyError,"disabled"):
            e.execute(p)

    @unittest.skipIf(os.name=="nt","POSIX executable script integration")
    def test_real_subprocess_boundary(self):
        self.exe.write_text("#!"+os.sys.executable+"\nimport json,sys\nprint(json.dumps({'syncResult':'success','processedItems':0}))\n")
        self.exe.chmod(0o700)
        self.create()
        p=self.eng.preview("backup")["preview_id"]; self.eng.approve_preview(p)
        self.assertEqual(self.eng.execute(p)["status"],"success")

if __name__=="__main__":
    unittest.main()
