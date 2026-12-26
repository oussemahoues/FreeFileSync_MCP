"""Operator CLI; interactive approval actions intentionally are not MCP tools."""
from __future__ import annotations
import argparse
import json
import os
import sys
import time
from pathlib import Path

from .core import Engine, Settings, SafetyError, HEX_ID, valid_id, PLAN_WARNING


def show(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=True))


def confirm(label: str, ident: str) -> None:
    if not sys.stdin.isatty():
        raise SafetyError("Approval requires an interactive operator terminal.")
    phrase=f"APPROVE {ident}"
    print(f"To authorize {label}, type exactly: {phrase}",file=sys.stderr)
    if input("> ") != phrase:
        raise SafetyError("Approval not granted.")


def main(argv: list[str] | None=None) -> int:
    parser=argparse.ArgumentParser(prog="ffs-mcp")
    parser.add_argument("--config", default=os.getenv("FFS_MCP_CONFIG"), help="Absolute settings JSON path (or FFS_MCP_CONFIG).")
    sub=parser.add_subparsers(dest="command",required=True)
    sub.add_parser("serve",help="Run FastMCP stdio server.")
    sub.add_parser("check-config",help="Validate local settings and allowed directories.")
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
        if args.command=="serve":
            from .server import build_server
            build_server(engine).run(transport="stdio",show_banner=False)
        elif args.command=="check-config":
            show({"status":"ok","execution_enabled":engine.cfg.execution_enabled,
                  "data_dir":str(engine.cfg.data_dir),
                  "source_roots":[str(x) for x in engine.cfg.source_roots],
                  "destination_roots":[str(x) for x in engine.cfg.destination_roots],
                  "existing_job_dirs":[str(x) for x in engine.cfg.existing_job_dirs],
                  "comparison_roots":[str(x) for x in engine.cfg.comparison_roots],
                  "executable":str(engine.cfg.executable) if engine.cfg.executable else None})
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
                except SafetyError as exc:
                    print(str(exc),file=sys.stderr,flush=True)
                if args.once:
                    break
                time.sleep(args.poll_seconds)
        return 0
    except KeyboardInterrupt:
        return 130
    except (SafetyError,OSError,KeyError,ValueError) as exc:
        print(f"Error: {exc}",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
