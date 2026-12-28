"""Static companion skill contract checks; not model/host trigger tests."""
import ast
import json
import re
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
SKILL=ROOT/"skills"/"freefilesync-mcp"

class SkillContractTests(unittest.TestCase):
    def test_tool_documentation_matches_all_registered_tools(self):
        tree=ast.parse((ROOT/"src"/"ffs_mcp"/"server.py").read_text(encoding="utf-8"))
        tools=set()
        for node in ast.walk(tree):
            if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
                for deco in node.decorator_list:
                    if isinstance(deco,ast.Call) and isinstance(deco.func,ast.Attribute) and deco.func.attr=="tool":
                        tools.add(node.name)
        framework=(SKILL/"references"/"framework.md").read_text(encoding="utf-8")
        documented=set(re.findall(r"^\| `([a-z_]+)` \| `",framework,re.M))
        self.assertEqual(len(tools),20)
        self.assertEqual(tools,documented)

    def test_structure_and_trigger_fixtures(self):
        body=(SKILL/"SKILL.md").read_text(encoding="utf-8")
        self.assertIn("name: freefilesync-mcp",body)
        self.assertIn("references/framework.md",body)
        self.assertTrue((SKILL/"references"/"framework.md").is_file())
        self.assertTrue((SKILL/"agents"/"openai.yaml").is_file())
        cases=json.loads((SKILL/"trigger-eval.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(cases),4)
        self.assertGreaterEqual(sum(c["should_trigger"] is True for c in cases),2)
        self.assertGreaterEqual(sum(c["should_trigger"] is False for c in cases),2)
        self.assertEqual(len({c["query"] for c in cases}),len(cases))
        self.assertTrue(all(type(c["should_trigger"]) is bool and c["query"].strip() for c in cases))
        self.assertTrue(all("OP0"+str(i) in body for i in range(1,7)))

    def test_read_only_workflow_has_explicit_routing_and_boundaries(self):
        body=(SKILL/"SKILL.md").read_text(encoding="utf-8")
        framework=(SKILL/"references"/"framework.md").read_text(encoding="utf-8")
        for marker in ("compare_folders", "no job", "read-only"):
            self.assertIn(marker,body.lower())
        for marker in ("expected_fingerprint","comparison_roots","other_files","possible_move","0.3.0"):
            self.assertIn(marker,framework)
        cases=json.loads((SKILL/"trigger-eval.json").read_text(encoding="utf-8"))
        self.assertTrue(any(c["should_trigger"] and "vault" in c["query"].lower() for c in cases))

    def test_family_and_diagnostics_contract(self):
        body=(SKILL/"SKILL.md").read_text(encoding="utf-8")
        framework=(SKILL/"references"/"framework.md").read_text(encoding="utf-8")
        for marker in ("OP07","OP08","compare_multiple_folders","rank_folder_copies","find_duplicate_files",
                       "analyze_merge_candidates","check_health","get_ffs_version","get_capabilities"):
            self.assertIn(marker,body)
        for marker in ("canonical_decided=false","authorized_to_write=false","needs_conflict_review",
                       "identical_subset","unique","unknown","20 tools"):
            self.assertIn(marker,framework)
        self.assertIn("Do not run the executable",body)

    def test_approval_and_recovery_boundaries_documented(self):
        body=(SKILL/"SKILL.md").read_text(encoding="utf-8")
        framework=(SKILL/"references"/"framework.md").read_text(encoding="utf-8")
        for marker in ("not FreeFileSync's native dry-run result","Do not enable execution",
                       "separate from conversational consent","Never assume partial synchronization was rolled back"):
            self.assertIn(marker,body)
        for marker in ("unverified","pending_approval","schedule_authorized","consumed",
                       "The scan is not a transactional filesystem lock"):
            self.assertIn(marker,framework)

    def test_refused_folder_procedure_stops_and_asks(self):
        body=(SKILL/"SKILL.md").read_text(encoding="utf-8")
        section=body.split("### OP09",1)[1].split("\n### ",1)[0].split("\n## ",1)[0]
        for marker in ("Stop","allow-folder","--compare-only","settings_path","Ask before using another method",
                       "Never run","Only the user answers","No restart"):
            self.assertIn(marker,section)

if __name__=="__main__":
    unittest.main()
