"""Passive health and version evidence. Never execute a configured program or write a probe."""
from __future__ import annotations

import os
import platform
import plistlib
import re
import sys
from pathlib import Path
from xml.parsers.expat import ExpatError

from . import __version__
from .core import Settings, SafetyError, checked_directory_location, checked_path
from .family import MAX_FOLDERS

MAX_METADATA_BYTES = 1024*1024
TOOL_NAMES = (
    "compare_folders","compare_multiple_folders","find_duplicate_files","rank_folder_copies",
    "analyze_merge_candidates","check_health","get_ffs_version","get_capabilities",
    "list_sync_jobs","inspect_sync_job","create_sync_job","preview_sync","get_sync_preview",
    "execute_sync","get_sync_result","list_sync_results","read_sync_log","schedule_sync",
    "list_sync_schedules","cancel_sync_schedule",
)


def _clean(value):
    if not isinstance(value,str):
        return None
    return "".join(c for c in value[:200] if c.isprintable()).strip() or None


def _windows_version(executable: Path):
    """Read the PE version resource using Windows APIs; do not load/execute the program."""
    import ctypes
    from ctypes import wintypes

    api = ctypes.WinDLL("version", use_last_error=True)
    size_fn = api.GetFileVersionInfoSizeW
    size_fn.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    size_fn.restype = wintypes.DWORD
    read_fn = api.GetFileVersionInfoW
    read_fn.argtypes = [wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID]
    read_fn.restype = wintypes.BOOL
    query_fn = api.VerQueryValueW
    query_fn.argtypes = [wintypes.LPCVOID,wintypes.LPCWSTR,ctypes.POINTER(wintypes.LPVOID),ctypes.POINTER(wintypes.UINT)]
    query_fn.restype = wintypes.BOOL
    handle = wintypes.DWORD()
    size = size_fn(str(executable),ctypes.byref(handle))
    if not size or size>MAX_METADATA_BYTES:
        return None
    buffer = ctypes.create_string_buffer(size)
    if not read_fn(str(executable),0,size,buffer):
        return None

    def query(key):
        ptr = wintypes.LPVOID()
        n = wintypes.UINT()
        return (ptr,n.value) if query_fn(buffer,key,ctypes.byref(ptr),ctypes.byref(n)) and ptr else (None,0)

    ptr,n = query("\\")
    if ptr is None or n<52:
        return None
    fixed=ctypes.cast(ptr,ctypes.POINTER(wintypes.DWORD*13)).contents
    if fixed[0]!=0xFEEF04BD:
        return None

    def version(ms,ls):
        return ".".join(str(v) for v in (ms>>16,ms&65535,ls>>16,ls&65535))

    name=None
    trans,num=query(r"\VarFileInfo\Translation")
    if trans is not None and num>=4:
        words=ctypes.cast(trans,ctypes.POINTER(wintypes.WORD*2)).contents
        for lang,codepage in [(words[0],words[1]),(0x0409,0x04b0),(0x0409,0x04e4)]:
            value,length=query(f"\\StringFileInfo\\{lang:04x}{codepage:04x}\\ProductName")
            if value is not None and 0<length<=256:
                name=_clean(ctypes.wstring_at(value,length).rstrip("\x00"))
                if name:
                    break
    file_version=version(fixed[2],fixed[3])
    product_version=version(fixed[4],fixed[5])
    observed=product_version if product_version!="0.0.0.0" else file_version
    if observed=="0.0.0.0":
        return None
    return {"source":"windows_version_resource","version":observed,"file_version":file_version,
            "product_version":product_version,"product_name":name}


def _mac_bundle_version(executable: Path):
    if executable.parent.name!="MacOS" or executable.parent.parent.name!="Contents" or executable.parent.parent.parent.suffix.lower()!=".app":
        return None
    path=checked_path(executable.parent.parent/"Info.plist",kind="file")
    if path.stat().st_size>MAX_METADATA_BYTES:
        return None
    with path.open("rb") as f:
        raw=f.read(MAX_METADATA_BYTES+1)
    if len(raw)>MAX_METADATA_BYTES:
        return None
    info=plistlib.loads(raw)
    if not isinstance(info,dict) or info.get("CFBundleExecutable")!=executable.name:
        return None
    version=_clean(info.get("CFBundleShortVersionString")) or _clean(info.get("CFBundleVersion"))
    if not version:
        return None
    return {"source":"macos_bundle_plist","version":version,"file_version":_clean(info.get("CFBundleVersion")),
            "product_version":_clean(info.get("CFBundleShortVersionString")),
            "product_name":_clean(info.get("CFBundleName")) or _clean(info.get("CFBundleDisplayName"))}


def _format(path):
    # A bounded magic-header hint, not proof of authenticity or runnability.
    with path.open("rb") as f:
        header=f.read(64)
        if header.startswith(b"MZ") and len(header)>=64:
            offset=int.from_bytes(header[60:64],"little")
            if 64<=offset<=MAX_METADATA_BYTES:
                f.seek(offset)
                if f.read(4)==b"PE\0\0":
                    return "pe"
        elif header.startswith(b"\x7fELF"):
            return "elf"
        elif header[:4] in (b"\xfe\xed\xfa\xce",b"\xce\xfa\xed\xfe",b"\xfe\xed\xfa\xcf",b"\xcf\xfa\xed\xfe",
                           b"\xca\xfe\xba\xbe",b"\xbe\xba\xfe\xca",b"\xca\xfe\xba\xbf",b"\xbf\xba\xfe\xca"):
            return "mach_o"
        elif header.startswith(b"#!"):
            return "script"
    return "unknown"


def get_ffs_version(settings: Settings):
    """Observe metadata only from the configured executable (Windows PE/macOS bundle)."""
    base={"configured_path":str(settings.executable) if settings.executable else None,
          "version":None,"source":None,"product_name":None,"binary_format":None,
          "product_name_matches_freefilesync":None,"executable_access_hint":None,
          "native_compatibility":"unverified","native_executable_launched":False}
    if not settings.executable:
        return base|{"status":"not_configured","detail":"No executable is required for read-only analysis."}
    try:
        executable=checked_path(settings.executable,kind="file")
        binary_format=_format(executable)
        base.update(binary_format=binary_format,executable_access_hint=os.access(executable,os.X_OK))
    except (SafetyError,OSError):
        return base|{"status":"unavailable","detail":"Configured executable is unavailable, unsafe or unreadable."}
    metadata=None
    try:
        if os.name=="nt" and binary_format=="pe":
            metadata=_windows_version(executable)
        elif sys.platform=="darwin":
            metadata=_mac_bundle_version(executable)
    except (SafetyError,OSError,ValueError,plistlib.InvalidFileException,ExpatError):
        metadata=None
    if metadata:
        name=metadata.get("product_name")
        matches=bool(re.search(r"\bfreefilesync\b",name,re.I)) if name else None
        return base|metadata|{"status":"observed","product_name_matches_freefilesync":matches,
                              "detail":"Version is executable/bundle metadata, not a verified native compatibility result."}
    return base|{"status":"unknown","detail":"No supported version metadata observed. Check the installed app's About dialog; no executable or CLI probe was launched."}


def _root_status(root):
    try:
        verified=checked_path(root)
        with os.scandir(verified) as entries:
            next(entries,None)
        return {"path":str(root),"status":"accessible"}
    except (SafetyError,OSError):
        return {"path":str(root),"status":"unavailable"}


def _state_status(settings):
    """Check location and SQLite headers, without opening SQLite or writing probes."""
    p=settings.data_dir
    checks={}
    try:
        location=checked_directory_location(p)
        if location!=p:
            return {"path":str(p),"status":"invalid","checks":checks}
        if not p.exists():
            return {"path":str(p),"status":"not_initialized","checks":checks}
        checked_path(p)
        for name in ("state.sqlite3","gate.sqlite3"):
            path=p/name
            if not path.exists() and not path.is_symlink():
                checks[name]="absent"
                continue
            checked_path(path,kind="file")
            with path.open("rb") as f:
                checks[name]="sqlite_header" if f.read(16)==b"SQLite format 3\x00" else "invalid_header"
        for name in ("jobs","logs","versions"):
            path=p/name
            if path.exists() or path.is_symlink():
                checked_path(path)
                checks[name]="directory"
            else:
                checks[name]="absent"
        dbs=[checks["state.sqlite3"],checks["gate.sqlite3"]]
        if dbs==["absent","absent"]:
            status="not_initialized" if all(checks[n]=="absent" for n in ("jobs","logs","versions")) else "invalid"
        elif dbs==["sqlite_header","sqlite_header"]:
            status="present"
        else:
            status="invalid"
        return {"path":str(p),"status":status,"checks":checks}
    except (SafetyError,OSError):
        return {"path":str(p),"status":"invalid","checks":checks}


def check_health(settings: Settings):
    """Read-only static preflight: current roots, state location/headers, executable metadata."""
    scope={}
    warnings=[]
    try:
        settings=settings.refreshed()
    except SafetyError as exc:  # No comparison is possible until the file is repaired.
        warnings.append(str(exc))
    file_usable=not warnings
    execution_enabled=settings.execution_block() is None
    for name in ("comparison_roots","source_roots","destination_roots","existing_job_dirs"):
        scope[name]=[_root_status(p) for p in getattr(settings,name)]
    def available(name):
        return bool(scope[name]) and all(x["status"]=="accessible" for x in scope[name])
    state=_state_status(settings)
    version=get_ffs_version(settings)
    comparison_ready=file_usable and available("comparison_roots")
    sync_configured=bool(settings.source_roots and settings.destination_roots)
    native_present=version["status"] in ("observed","unknown")
    expected_format={"Windows":"pe","Darwin":"mach_o","Linux":"elf"}.get(platform.system())
    format_hint=version["binary_format"]==expected_format if expected_format else False
    # This is a static prerequisite check only. No write probe, engine launch, or approval.
    preflight=(execution_enabled and sync_configured and available("source_roots")
               and available("destination_roots") and state["status"]!="invalid" and native_present
               and version["executable_access_hint"] is True and format_hint
               and version["product_name_matches_freefilesync"] is not False)
    if settings.comparison_roots and not available("comparison_roots"):
        warnings.append("Some configured comparison roots are unavailable.")
    for key in ("source_roots","destination_roots","existing_job_dirs"):
        if scope[key] and not available(key):
            warnings.append(f"Some {key} are unavailable.")
    if state["status"]=="invalid":
        warnings.append("State location or basic file headers are invalid; do not mutate state.")
    if version["status"]=="unavailable":
        warnings.append("Configured executable is unavailable.")
    elif native_present and (not format_hint or version["product_name_matches_freefilesync"] is False):
        warnings.append("Configured executable metadata does not match expected native format or product.")
    if execution_enabled and not preflight:
        warnings.append("Static execution preflight did not pass.")
    return {"status":"degraded" if warnings else "ok","read_only":True,
            "server_version":__version__,"python_version":platform.python_version(),"platform":platform.system(),
            "comparison_ready":comparison_ready,"synchronization_configured":sync_configured,
            "settings_path":str(settings.config_path) if settings.config_path else None,
            "execution_enabled":execution_enabled,"execution_preflight_ready":bool(preflight),
            "native_compatibility":"unverified","roots":scope,"state":state,"executable":version,
            "warnings":warnings,"note":"Static checks only: root accessibility is nonrecursive; state check is header-only, not DB integrity; no write access, native behavior, worker status or synchronization approval is verified."}


def get_capabilities(settings: Settings):
    """Report actual server feature surface and configuration, not claimed native-engine abilities."""
    return {"server_version":__version__,"tool_count":len(TOOL_NAMES),"tools":list(TOOL_NAMES),
            "transport":"stdio","read_only_analysis":{"supported":True,"method":"sha256","max_folders":MAX_FOLDERS,
                "comparison_configured":bool(settings.comparison_roots),"duplicate_detection":True,
                "folder_ranking":True,"merge_candidate_analysis":True,"state_writes":False},
            "limits":{"max_entries":settings.max_entries,"max_hash_bytes":settings.max_hash_bytes,
                      "scan_timeout_seconds":settings.scan_timeout,"max_detail_rows":100},
            "synchronization":{"configured":bool(settings.source_roots and settings.destination_roots),
                "execution_enabled":settings.execution_block() is None,"operator_approval_required":True,
                "modes":["update","mirror"],"two_way":False,"native_remote_protocols":False,
                "actual_merge":False,"rollback":False},
            "native":{"executable_configured":bool(settings.executable),"version_probe":"passive metadata only",
                "compatibility":"unverified","structured_read_only_compare":False,
                "documented_batch_returns_result_json":True},
            "note":"Capabilities describe this wrapper, not the installed engine's verified features. Use check_health for static prerequisite checks."}
