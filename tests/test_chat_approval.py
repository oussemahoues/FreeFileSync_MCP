"""A new comparison folder is confirmed by the user in their client; no terminal and no restart."""
import asyncio
import unittest
from unittest.mock import patch

from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult
from fastmcp.exceptions import ToolError
from mcp import McpError
from mcp.types import INTERNAL_ERROR, ErrorData

from ffs_mcp.comparison import compare_folders
from ffs_mcp.core import SafetyError
from ffs_mcp.diagnostics import check_health
from ffs_mcp.server import build_server
from support import Workspace


class ChatApprovalTests(Workspace):
    def setUp(self):
        super().setUp()
        (self.other/"a.md").write_text("x")
        self.questions = []

    def ask(self, eng, tool, answer, **args):
        """Call a tool through a real MCP session; answer=None is a client that cannot ask."""
        async def handler(message, response_type, params, context):
            self.questions.append(message)
            reply = answer() if callable(answer) else answer
            if isinstance(reply, Exception):
                raise reply
            return reply if isinstance(reply, ElicitResult) else ElicitResult(action="accept", content={"value": reply})
        async def run():
            async with Client(build_server(eng), elicitation_handler=handler if answer is not None else None) as client:
                return (await client.call_tool(tool, args)).structured_content
        return asyncio.run(run())

    def compare(self, eng, answer, **args):
        return self.ask(eng, "compare_folders", answer, **{"left": str(self.src), "right": str(self.other)} | args)

    def assertUnchanged(self, before):
        self.assertEqual(self.conf.read_bytes(), before)

    def test_allowing_continues_the_same_call_and_is_remembered(self):
        eng = self.engine()
        self.assertEqual(self.compare(eng, "Allow")["counts"]["right_only"], 1)
        self.assertEqual(self.saved()["comparison_roots"], [str(self.src), str(self.dst), str(self.other)])
        self.compare(eng, "Allow")
        self.assertEqual(len(self.questions), 1)
        self.assertIn(str(self.other), self.questions[0])
        self.assertNotIn(str(self.src), self.questions[0])

    def test_allowing_never_grants_synchronization(self):
        eng = self.engine()
        self.compare(eng, "Allow")
        with self.assertRaisesRegex(SafetyError, "source_roots"):
            eng.create("a", str(self.other), str(self.dst))
        self.assertEqual({k: v for k, v in self.saved().items() if k != "comparison_roots"}, self.config)

    def test_several_folders_are_one_question_in_every_comparison_tool(self):
        third = self.root/"third"
        third.mkdir()
        pair = [str(self.other), str(third)]
        for tool, args in {"compare_folders": {"left": pair[0], "right": pair[1]},
                           "compare_multiple_folders": {"folders": pair}, "find_duplicate_files": {"folders": pair},
                           "rank_folder_copies": {"folders": pair},
                           "analyze_merge_candidates": {"folders": pair, "base_folder": pair[0]}}.items():
            with self.subTest(tool=tool):
                self.questions.clear()
                self.ask(self.engine(), tool, "Allow", **args)
                self.assertEqual(len(self.questions), 1)
                for folder in pair:
                    self.assertIn(folder, self.questions[0])

    def test_anything_but_allow_changes_nothing(self):
        eng = self.engine()
        before = self.conf.read_bytes()
        for answer in ("Do not allow", ElicitResult(action="decline"), ElicitResult(action="cancel")):
            with self.subTest(answer=answer), self.assertRaisesRegex(ToolError, "not allowed by the user"):
                self.compare(eng, answer)
            self.assertUnchanged(before)

    def test_client_that_cannot_ask_gets_the_command_and_no_grant(self):
        eng = self.engine()
        before = self.conf.read_bytes()
        failed = McpError(ErrorData(code=INTERNAL_ERROR, message="no dialog"))
        for answer in (None, failed, ElicitResult(action="accept", content={"value": "something else"})):
            with self.subTest(answer=answer), self.assertRaisesRegex(ToolError, "allow-folder"):
                self.compare(eng, answer)
            self.assertUnchanged(before)

    def test_client_that_cannot_ask_is_never_sent_the_question(self):
        with patch("fastmcp.Context.elicit", side_effect=AssertionError("asked anyway")), \
             self.assertRaisesRegex(ToolError, "allow-folder"):
            self.compare(self.engine(), None)

    def test_question_can_be_turned_off_without_restart(self):
        eng = self.engine()
        self.save(ask_to_allow_folders=False)
        with self.assertRaisesRegex(ToolError, "allow-folder"):
            self.compare(eng, "Allow")
        self.assertEqual(self.questions, [])
        with self.assertRaisesRegex(SafetyError, "ask_to_allow_folders"):
            self.engine(ask_to_allow_folders="no")

    def test_folders_that_can_never_be_allowed_are_not_asked_about(self):
        eng = self.engine()
        self.state.mkdir()
        for bad in (self.state, self.root, self.root/"absent"):
            with self.subTest(path=bad), self.assertRaises(ToolError):
                self.compare(eng, "Allow", right=str(bad))
        self.assertEqual(self.questions, [])

    def test_sync_tools_do_not_ask(self):
        with self.assertRaisesRegex(ToolError, "source_roots"):
            self.ask(self.engine(), "create_sync_job", "Allow", job_id="a", source=str(self.other), destination=str(self.dst))
        self.assertEqual(self.questions, [])

    def test_hidden_characters_in_a_name_are_shown(self):
        odd = self.root/"notes\u202egpj"  # Would display the rest of the line backwards.
        odd.mkdir()
        self.compare(self.engine(), "Allow", right=str(odd))
        self.assertNotIn("\u202e", self.questions[0])
        self.assertIn("\\u202e", self.questions[0])

    def test_edit_made_while_the_question_is_open_is_kept(self):
        eng = self.engine()
        def edit_then_allow():
            self.save(execution_enabled=False)
            return "Allow"
        self.compare(eng, edit_then_allow)
        self.assertIs(self.saved()["execution_enabled"], False)
        self.assertEqual(self.saved()["comparison_roots"][-1], str(self.other))


class LiveListTests(Workspace):
    def test_added_folder_works_without_restart(self):
        eng = self.engine()
        self.save(comparison_roots=[str(self.src), str(self.other)])
        compare_folders(eng.cfg, str(self.src), str(self.other))
        self.assertIn(str(self.other), [r["path"] for r in check_health(eng.cfg)["roots"]["comparison_roots"]])

    def test_removed_folder_is_refused_without_restart(self):
        eng = self.engine(comparison_roots=[str(self.src), str(self.other)])
        self.save(comparison_roots=[str(self.src)])
        with self.assertRaisesRegex(SafetyError, "allowlist"):
            compare_folders(eng.cfg, str(self.src), str(self.other))

    def test_unreadable_settings_refuse_comparison_and_show_in_health(self):
        eng = self.engine()
        self.conf.write_text("{")
        with self.assertRaisesRegex(SafetyError, "settings"):
            compare_folders(eng.cfg, str(self.src), str(self.dst))
        health = check_health(eng.cfg)
        self.assertEqual(health["status"], "degraded")
        self.assertIs(health["comparison_ready"], False)

    def test_sync_folders_still_need_a_restart(self):
        eng = self.engine()
        self.save(source_roots=[str(self.src), str(self.other)])
        with self.assertRaisesRegex(SafetyError, "source_roots"):
            eng.create("a", str(self.other), str(self.dst))


class SeveralFoldersCommandTests(Workspace):
    def test_one_command_allows_several_folders(self):
        third = self.root/"third"
        third.mkdir()
        self.save(comparison_roots=[str(self.src)])
        args = ("allow-folder", str(self.other), str(third), str(self.src), "--compare-only")
        self.assertEqual(self.cli(*args, answer=f"APPROVE {self.other}")[0], 2)
        self.assertEqual(self.saved()["comparison_roots"], [str(self.src)])
        code, out, err = self.cli(*args, answer="APPROVE 2 FOLDERS")
        self.assertEqual(code, 0, err)
        self.assertNotIn("Restart", out)
        self.assertEqual(self.saved()["comparison_roots"], [str(self.src), str(self.other), str(third)])


if __name__ == "__main__":
    unittest.main()
