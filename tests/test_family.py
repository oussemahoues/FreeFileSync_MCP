"""Contract tests for stateless multi-folder analysis."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ffs_mcp.core import Engine, Settings, SafetyError


class FamilyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.paths=[self.root/n for n in ("first","second","third")]
        for p in self.paths:
            p.mkdir()
        self.folders=[str(p) for p in self.paths]
        self.state=self.root/"unused"/"state"
        self.config={"data_dir":str(self.state),"comparison_roots":self.folders}
        self.configure()

    def configure(self,**changes):
        c=self.root/"config.json"
        c.write_text(json.dumps(self.config|changes),encoding="utf-8")
        self.cfg=Settings.load(c)

    def write(self,i,rel,data,mtime=1700000000):
        p=self.paths[i]/rel
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_bytes(data)
        os.utime(p,(mtime,mtime))

    def fixture(self):
        for i in range(3):
            self.write(i,"same.md",b"same")
            self.write(i,"version.md",b"v1" if i<2 else b"v2",1700000000+i)
        self.write(0,"old-name.md",b"renamed")
        self.write(1,"new-name.md",b"renamed")
        self.write(1,"unique.md",b"unique")
        self.write(1,"extra.md",b"extra")
        self.write(2,"historic.md",b"historic")
        self.write(0,"img.png",b"img")
        self.write(1,"img.png",b"img")
        self.write(1,"new.png",b"new-image")
        self.write(2,".obsidian/settings.json",b"settings")

    def opts(self,**kw):
        return {"extensions":[".md"],"include_attachments":True,"exclude_dir_names":[".obsidian"]}|kw

    def test_family_classes_and_coverage_no_state(self):
        from ffs_mcp.family import compare_multiple_folders
        self.fixture()
        before={p.relative_to(self.root).as_posix():p.stat().st_mtime_ns for p in self.root.rglob("*")}
        with patch("ffs_mcp.core.sqlite3.connect",side_effect=AssertionError("DB used")), patch("ffs_mcp.core.subprocess.run",side_effect=AssertionError("command used")):
            r=compare_multiple_folders(self.cfg,self.folders,**self.opts())
        self.assertTrue(r["read_only"])
        self.assertEqual(r["groups"]["selected"]["counts"],{"identical_all":1,"identical_subset":0,"conflicting_content":1,"only_one":5})
        self.assertEqual(r["groups"]["selected"]["distinct_content_hashes"],7)
        self.assertEqual(r["groups"]["other_files"]["counts"]["identical_subset"],1)
        self.assertEqual(r["folders"][1]["groups"]["selected"]["unique_to_folder_hashes"],2)
        self.assertEqual(r["coverage"][2]["excluded_dirs"],1)
        self.assertEqual(before,{p.relative_to(self.root).as_posix():p.stat().st_mtime_ns for p in self.root.rglob("*")})
        self.assertFalse(self.state.parent.exists())
        row=next(x for x in r["rows"] if x["path"]=="version.md")
        self.assertEqual(row["classification"],"conflicting_content")
        self.assertEqual(len(row["variants"]),2)

    def test_ranking_is_evidence_based_ties_and_recency(self):
        from ffs_mcp.family import rank_folder_copies
        self.fixture()
        r=rank_folder_copies(self.cfg,self.folders,**self.opts())
        self.assertEqual(r["leading_folder_ids"],[1])
        self.assertEqual(r["ranking"][0]["folder_id"],1)
        self.assertFalse(r["canonical_decided"])
        # Identical inventories and mtimes are an exact tie, never an arbitrary winner.
        for i in range(3):
            self.write(i,"tie.dat",b"tie")
        ties=rank_folder_copies(self.cfg,self.folders,extensions=[".dat"])
        self.assertEqual(ties["leading_folder_ids"],[0,1,2])
        self.assertTrue(ties["tied"])
        empty=rank_folder_copies(self.cfg,self.folders,extensions=[".pdf"])
        self.assertEqual(empty["leading_folder_ids"],[])
        self.assertFalse(empty["evidence_available"])

    def test_duplicate_groups_including_nonexclusive_and_within_folder(self):
        from ffs_mcp.family import find_duplicate_files
        self.fixture()
        self.write(0,"duplicate.md",b"same")
        r=find_duplicate_files(self.cfg,self.folders,extensions=[".md"],cross_path_only=True)
        self.assertEqual(r["counts"]["matching_groups"],2)
        group=next(x for x in r["rows"] if x["instances"]==4)
        self.assertTrue(group["cross_path"])
        self.assertTrue(group["within_folder"])
        self.assertEqual(group["folder_count"],3)
        selected=find_duplicate_files(self.cfg,self.folders,extensions=[".md"],sha256=group["sha256"],limit=1)
        self.assertEqual(selected["total_rows"],4)
        self.assertEqual(selected["rows"][0]["sha256"],group["sha256"])
        self.assertEqual(selected["next_offset"],1)
        self.assertFalse(self.state.exists())
        single=find_duplicate_files(self.cfg,[self.folders[0]],extensions=[".md"])
        self.assertEqual(single["counts"]["matching_groups"],1)

    def test_merge_candidates_conflicts_no_copy(self):
        from ffs_mcp.family import analyze_merge_candidates
        self.fixture()
        self.write(0,"Case.md",b"old")
        self.write(1,"case.md",b"new")
        self.write(0,"blocked",b"not a directory")
        self.write(1,"blocked/inside.md",b"candidate")
        r=analyze_merge_candidates(self.cfg,self.folders,base_folder=self.folders[0],**self.opts())
        by_path={x["path"]:x for x in r["rows"]}
        self.assertEqual(by_path["new-name.md"]["classification"],"already_in_base")
        self.assertEqual(by_path["version.md"]["classification"],"needs_conflict_review")
        self.assertEqual(by_path["unique.md"]["classification"],"missing_content")
        self.assertIn("case_only_path",by_path["case.md"]["conflict_reasons"])
        self.assertIn("ancestor_is_file",by_path["blocked/inside.md"]["conflict_reasons"])
        self.assertFalse(r["authorized_to_write"])
        self.assertFalse(self.state.exists())
        self.assertFalse((self.paths[0]/"unique.md").exists())

    def test_drift_and_aggregate_limits_and_root_validation(self):
        from ffs_mcp.family import compare_multiple_folders,find_duplicate_files,analyze_merge_candidates
        self.fixture()
        r=compare_multiple_folders(self.cfg,self.folders,limit=1)
        p=compare_multiple_folders(self.cfg,self.folders,offset=r["next_offset"],limit=1,expected_fingerprint=r["fingerprint"])
        self.assertEqual(p["fingerprint"],r["fingerprint"])
        self.write(2,"drift.md",b"drift")
        with self.assertRaisesRegex(SafetyError,"fingerprint"):
            compare_multiple_folders(self.cfg,self.folders,offset=1,expected_fingerprint=r["fingerprint"])
        for roots in ([self.folders[0]]*2,[self.folders[0],str(self.root)],[self.folders[0]]*17,[]):
            with self.assertRaises(SafetyError):
                compare_multiple_folders(self.cfg,roots)
        nested=self.paths[0]/"nested"; nested.mkdir()
        with self.assertRaisesRegex(SafetyError,"disjoint"):
            compare_multiple_folders(self.cfg,[self.folders[0],str(nested)])
        with self.assertRaises(SafetyError):
            analyze_merge_candidates(self.cfg,self.folders,base_folder=str(self.root))
        with self.assertRaisesRegex(SafetyError,"fingerprint"):
            find_duplicate_files(self.cfg,self.folders,offset=1)
        self.configure(max_entries=8)
        with self.assertRaisesRegex(SafetyError,"entry limit"):
            compare_multiple_folders(self.cfg,self.folders,extensions=[".md"])
        self.configure(max_hash_bytes=5)
        with self.assertRaisesRegex(SafetyError,"hashing budget"):
            compare_multiple_folders(self.cfg,self.folders)

    def test_filtered_ancestor_type_and_case_conflicts(self):
        from ffs_mcp.family import analyze_merge_candidates
        self.write(0,"blocked",b"filtered")
        self.write(1,"blocked/note.md",b"note")
        self.write(0,"folder.md/existing.md",b"old")
        self.write(1,"folder.md",b"new")
        self.write(0,"Dir/old.md",b"old")
        self.write(2,"dir/new.md",b"new")
        r=analyze_merge_candidates(self.cfg,self.folders,self.folders[0],extensions=[".md"])
        by_path={x["path"]:x for x in r["rows"]}
        self.assertIn("ancestor_is_file",by_path["blocked/note.md"]["conflict_reasons"])
        self.assertIn("file_directory_conflict",by_path["folder.md"]["conflict_reasons"])
        self.assertIn("case_only_path",by_path["dir/new.md"]["conflict_reasons"])
        self.assertEqual(r["coverage"][0]["filtered_files"],1)

    def test_fingerprint_specific_to_tool_and_selector(self):
        from ffs_mcp.family import compare_multiple_folders,find_duplicate_files
        self.fixture()
        r=compare_multiple_folders(self.cfg,self.folders)
        with self.assertRaisesRegex(SafetyError,"fingerprint"):
            find_duplicate_files(self.cfg,self.folders,expected_fingerprint=r["fingerprint"])
        dup=find_duplicate_files(self.cfg,self.folders)
        with self.assertRaisesRegex(SafetyError,"fingerprint"):
            find_duplicate_files(self.cfg,self.folders,expected_fingerprint=dup["fingerprint"],cross_path_only=True)
        with self.assertRaisesRegex(SafetyError,"fingerprint"):
            find_duplicate_files(self.cfg,self.folders,sha256=dup["rows"][0]["sha256"],expected_fingerprint=dup["fingerprint"])

    def test_duplicate_sample_and_multiple_source_variants(self):
        from ffs_mcp.family import analyze_merge_candidates,find_duplicate_files
        for i in range(12):
            self.write(1,f"copy{i}.md",b"repeat")
        self.write(1,"conflict.md",b"v1")
        self.write(2,"conflict.md",b"v2")
        dup=find_duplicate_files(self.cfg,self.folders)
        group=next(g for g in dup["rows"] if g["instances"]==12)
        self.assertTrue(group["locations_truncated"])
        self.assertEqual(len(group["locations"]),10)
        merged=analyze_merge_candidates(self.cfg,self.folders,self.folders[0])
        conflicts=[r for r in merged["rows"] if r["path"]=="conflict.md"]
        self.assertEqual(len(conflicts),2)
        self.assertTrue(all("multiple_source_versions" in r["conflict_reasons"] for r in conflicts))

if __name__=="__main__":
    unittest.main()
