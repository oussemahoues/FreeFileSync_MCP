"""Operator CLI; interactive approval actions intentionally are not MCP tools."""
from __future__ import annotations
import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

from .access import apply_grant, plan_grant
from .core import Engine, Settings, SafetyError, HEX_ID, valid_id, PLAN_WARNING


def show(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=True))


def confirm(label: str, ident: str) -> None:
    if not sys.stdin.isatty():
        raise SafetyError("Approval requires an interactive operator terminal.")
    phrase=f"APPROVE {ident}"
    print(f"To authorize {label}, type exactly: {phrase}",file=sys.stderr)
    try:
        answer=input("> ")
    except EOFError:  # On Windows the null device also counts as a terminal.
        answer=""
    if answer != phrase:
        raise SafetyError("Approval not granted.")


def main(argv: list[str] | None=None) -> int:
    parser=argparse.ArgumentParser(prog="ffs-mcp")
    parser.add_argument("--config", default=os.getenv("FFS_MCP_CONFIG"), help="Absolute settings JSON path (or FFS_MCP_CONFIG).")
    sub=parser.add_subparsers(dest="command",required=True)
    sub.add_parser("serve",help="Run FastMCP stdio server.")
    sub.add_parser("check-config",help="Validate local settings and allowed directories.")
    p=sub.add_parser("allow-folder",help="Allow read-only comparison of more folders.")
    p.add_argument("paths",nargs="+",metavar="path")
    p.add_argument("--compare-only",action="store_true",required=True,
                   help="Required: states that this grants comparison, never synchronization.")
    for name in ("review-preview","approve-preview"):
        p=sub.add_parser(name); p.add_argument("preview_id")
    for name in ("review-schedule","approve-schedule"):
        p=sub.add_parser(name); p.add_argument("schedule_id")
    worker=sub.add_parser("worker",help="Process authorized recurring schedules.")
    worker.add_argument("--once",action="store_true")
    worker.add_argument("--poll-seconds",type=int,default=30)
    args=parser.parse_args(argv)
    if not args.config:
        parser.error("Supply --config or FFS_MCP_CONFIG.")
    try:
        engine=Engine(Settings.load(args.config))
        if engine.cfg.unavailable:
            print("Warning: configured but unavailable: "+"; ".join(map(str,engine.cfg.unavailable)),file=sys.stderr)
        if args.command=="serve":
            from .server import build_server
            build_server(engine).run(transport="stdio",show_banner=False)
        elif args.command=="check-config":
            show({"status":"degraded" if engine.cfg.unavailable else "ok",
                  "settings_path":str(engine.cfg.config_path),
                  "unavailable":[str(x) for x in engine.cfg.unavailable],"execution_enabled":engine.cfg.execution_enabled,
                  "data_dir":str(engine.cfg.data_dir),
                  "source_roots":[str(x) for x in engine.cfg.source_roots],
                  "destination_roots":[str(x) for x in engine.cfg.destination_roots],
                  "existing_job_dirs":[str(x) for x in engine.cfg.existing_job_dirs],
                  "comparison_roots":[str(x) for x in engine.cfg.comparison_roots],
                  "executable":str(engine.cfg.executable) if engine.cfg.executable else None})
            return 2 if engine.cfg.unavailable else 0
        elif args.command=="allow-folder":
            grant=plan_grant(engine.cfg,args.paths)
            if grant is None:
                show({"status":"already_allowed","paths":args.paths,"settings_path":str(engine.cfg.config_path)})
                return 0
            show({"settings_path":str(engine.cfg.config_path),"setting":"comparison_roots",
                  "add":[str(x) for x in grant.paths],"comparison_roots":grant.comparison_roots,
                  "existing_sync_folders_copied":grant.copied_defaults,
                  "effect":"Read-only comparison of these folders and everything below them. No synchronization rights."})
            confirm("read-only comparison",str(grant.paths[0]) if len(grant.paths)==1 else f"{len(grant.paths)} FOLDERS")
            apply_grant(engine.cfg,grant)
            show({"status":"allowed","paths":[str(x) for x in grant.paths],"next_step":"Repeat the comparison. No restart is needed."})
        elif args.command in {"review-preview","approve-preview"}:
            ident=valid_id(args.preview_id,HEX_ID)
            p=engine.store.get("preview",ident)
            job=engine.inspect(p["job_id"])
            show({"job":job,"preview":p,"warning":PLAN_WARNING})
            if args.command=="approve-preview":
                confirm("this single-use preview",ident)
                show(engine.approve_preview(ident))
        elif args.command in {"review-schedule","approve-schedule"}:
            ident=valid_id(args.schedule_id,HEX_ID)
            s=engine.store.get("schedule",ident)
            show({"job":engine.inspect(s["job_id"]),"schedule":s,
                  "warning":"Recurring execution authorizes future changes within these limits, until cancelled or paused."})
            if args.command=="approve-schedule":
                confirm("this recurring schedule",ident)
                show(engine.approve_schedule(ident))
        elif args.command=="worker":
            if not 5 <= args.poll_seconds <= 600:
                raise SafetyError("poll-seconds must be within 5..600.")
            while True:
                try:
                    output=engine.work_once()
                    if output:
                        print(json.dumps(output,ensure_ascii=True),file=sys.stderr,flush=True)
                except (SafetyError,sqlite3.Error) as exc:
                    # A schedule left as running by a database error is paused by the next poll.
                    print(str(exc),file=sys.stderr,flush=True)
                if args.once:
                    break
                time.sleep(args.poll_seconds)
        return 0
    except KeyboardInterrupt:
        return 130
    except (SafetyError,OSError,KeyError,ValueError,sqlite3.Error) as exc:
        print(f"Error: {exc}",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
