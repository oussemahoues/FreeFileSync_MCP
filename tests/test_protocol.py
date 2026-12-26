"""Actual stdio transport with a separate server subprocess, not an in-memory stub."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

EXPECTED = {"compare_multiple_folders","find_duplicate_files","rank_folder_copies","analyze_merge_candidates",
            "check_health","get_ffs_version","get_capabilities","compare_folders","list_sync_jobs","inspect_sync_job","create_sync_job","preview_sync",
            "get_sync_preview","execute_sync","get_sync_result","list_sync_results",
            "read_sync_log","schedule_sync","list_sync_schedules","cancel_sync_schedule"}


class ProtocolTest(unittest.IsolatedAsyncioTestCase):
    async def test_handshake_tools_calls_errors_and_restart(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve()
            src=root/"src"; dst=root/"dst"; src.mkdir(); dst.mkdir()
            (src/"a.txt").write_text("test")
            conf=root/"settings.json"
            conf.write_text(json.dumps({"data_dir":str(root/"state"),"source_roots":[str(src)],
                "destination_roots":[str(dst)],"execution_enabled":False}))
            params=StdioServerParameters(command=sys.executable,args=["-m","ffs_mcp","--config",str(conf),"serve"],
                                         env=dict(os.environ))
            async with stdio_client(params) as (r,w):
                async with ClientSession(r,w) as session:
                    handshake=await session.initialize()
                    self.assertEqual(handshake.serverInfo.name,"FreeFileSync MCP")
                    self.assertEqual(handshake.serverInfo.version,"0.3.0")
                    tools=await session.list_tools()
                    self.assertEqual({tool.name for tool in tools.tools},EXPECTED)
                    self.assertTrue(next(tool for tool in tools.tools if tool.name=="execute_sync").annotations.destructiveHint)
                    comparison=next(tool for tool in tools.tools if tool.name=="compare_folders")
                    self.assertTrue(comparison.annotations.readOnlyHint)
                    self.assertFalse(comparison.annotations.destructiveHint)
                    self.assertFalse(next(tool for tool in tools.tools if tool.name=="preview_sync").annotations.readOnlyHint)
                    self.assertFalse((root/"state").exists())
                    empty=await session.call_tool("list_sync_jobs",{})
                    self.assertFalse(empty.isError,empty)
                    self.assertEqual(empty.structuredContent["managed"],[])
                    compared=await session.call_tool("compare_folders",{"left":str(src),"right":str(dst),"extensions":[".txt"]})
                    self.assertFalse(compared.isError,compared)
                    self.assertEqual(compared.structuredContent["counts"]["left_only"],1)
                    self.assertFalse((root/"state").exists())
                    readonly={"compare_multiple_folders","find_duplicate_files","rank_folder_copies","analyze_merge_candidates",
                              "check_health","get_ffs_version","get_capabilities"}
                    for tool in tools.tools:
                        if tool.name in readonly:
                            self.assertTrue(tool.annotations.readOnlyHint)
                            self.assertFalse(tool.annotations.destructiveHint)
                    for tool_name,args in [
                        ("compare_multiple_folders",{"folders":[str(src),str(dst)],"extensions":[".txt"]}),
                        ("find_duplicate_files",{"folders":[str(src),str(dst)]}),
                        ("rank_folder_copies",{"folders":[str(src),str(dst)]}),
                        ("analyze_merge_candidates",{"folders":[str(src),str(dst)],"base_folder":str(dst)}),
                        ("check_health",{}),("get_ffs_version",{}),("get_capabilities",{})]:
                        res=await session.call_tool(tool_name,args)
                        self.assertFalse(res.isError,(tool_name,res))
                        data=res.structuredContent
                        if tool_name=="get_capabilities":
                            self.assertEqual(set(data["tools"]),EXPECTED)
                        elif tool_name=="compare_multiple_folders":
                            self.assertEqual(data["counts"]["only_one"],1)
                        elif tool_name=="rank_folder_copies":
                            self.assertEqual(data["leading_folder_ids"],[0])
                            self.assertFalse(data["canonical_decided"])
                        elif tool_name=="find_duplicate_files":
                            self.assertEqual(data["counts"]["matching_groups"],0)
                        elif tool_name=="analyze_merge_candidates":
                            self.assertEqual(data["counts"]["missing_content"],1)
                            self.assertFalse(data["authorized_to_write"])
                        elif tool_name=="check_health":
                            self.assertTrue(data["comparison_ready"])
                        elif tool_name=="get_ffs_version":
                            self.assertEqual(data["status"],"not_configured")
                    self.assertFalse((root/"state").exists())
                    invalid_family=await session.call_tool("compare_multiple_folders",{"folders":[str(src),str(src)]})
                    self.assertTrue(invalid_family.isError)
                    invalid_merge=await session.call_tool("analyze_merge_candidates",{"folders":[str(src),str(dst)],"base_folder":str(root)})
                    self.assertTrue(invalid_merge.isError)
                    self.assertFalse((root/"state").exists())
                    disallowed=await session.call_tool("compare_folders",{"left":str(root),"right":str(dst)})
                    self.assertTrue(disallowed.isError)
                    self.assertFalse((root/"state").exists())
                    result=await session.call_tool("create_sync_job",{"job_id":"demo","source":str(src),"destination":str(dst)})
                    self.assertFalse(result.isError, result)
                    preview=await session.call_tool("preview_sync",{"job_id":"demo"})
                    self.assertFalse(preview.isError, preview)
                    data=preview.structuredContent
                    self.assertEqual(data["counts"]["create"],1)
                    err=await session.call_tool("execute_sync",{"preview_id":data["preview_id"]})
                    self.assertTrue(err.isError)
                    invalid=await session.call_tool("create_sync_job",{"job_id":"../escape","source":str(src),"destination":str(dst)})
                    self.assertTrue(invalid.isError)
                    invalid=await session.call_tool("list_sync_jobs",{"limit":999})
                    self.assertTrue(invalid.isError)
            async with stdio_client(params) as (r,w):
                async with ClientSession(r,w) as session:
                    await session.initialize()
                    listing=await session.call_tool("list_sync_jobs",{})
                    self.assertFalse(listing.isError, listing)
                    self.assertEqual(listing.structuredContent["managed"][0]["job_id"],"demo")

if __name__=="__main__":
    unittest.main()
