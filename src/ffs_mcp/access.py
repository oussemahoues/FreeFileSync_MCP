"""Change of the comparison allowlist, only after a person confirmed it.

The CLI asks in the operator's terminal and the server asks through the client's own dialog.
No MCP tool or tool argument can confirm it.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .core import SafetyError, Settings, checked_path, overlap, parse_settings, within


@dataclass(frozen=True)
class Grant:
    paths: tuple[Path, ...]
    comparison_roots: list[str]
    copied_defaults: bool
    original: bytes


def plan_grant(settings: Settings, folders: list[str]) -> Grant | None:
    """Prepare read-only comparison of more folders; None when all are already allowed."""
    settings = settings.refreshed()
    paths: list[Path] = []
    for raw in folders:
        path = checked_path(raw)
        if path == Path(path.anchor) or overlap(path, settings.data_dir):
            raise SafetyError(f"A volume root, or a folder overlapping the server state, cannot be allowed: {path}")
        if not any(within(path, root) for root in (*settings.comparison_roots, *paths)):
            paths.append(path)
    if not paths:
        return None
    original = settings.config_path.read_bytes()
    current = parse_settings(original)
    # Once comparison_roots exists it replaces the default, which is every synchronization folder.
    copied = "comparison_roots" not in current
    roots = current["comparison_roots"] if not copied else list(dict.fromkeys(
        current.get("source_roots", []) + current.get("destination_roots", [])))
    if len(roots)+len(paths) > 32:
        raise SafetyError("comparison_roots can hold at most 32 folders. Edit the list in "
                          f"{settings.config_path}, for example to use a common parent folder.")
    return Grant(tuple(paths), [*roots, *map(str, paths)], copied, original)


# Access denied, sharing violation, "unable to remove the file to be replaced".
HELD_BY_ANOTHER_PROGRAM = (5, 32, 1175)


def _replace_content(target: Path, data: bytes) -> None:
    """Replace a file in one step, keeping the access rules that protect it."""
    tmp = target.with_name(f"{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            # Unlike os.replace, ReplaceFile keeps the ACL of the replaced file.
            replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
            replace.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                wintypes.LPVOID, wintypes.LPVOID]
            # Virus scanners and indexers often hold a new file for a moment. After any of
            # these errors the original file is still in place, so trying again is safe.
            deadline = time.monotonic()+5
            while not replace(str(target), str(tmp), None, 0, None, None):
                error = ctypes.get_last_error()
                if error not in HELD_BY_ANOTHER_PROGRAM or time.monotonic() >= deadline:
                    raise ctypes.WinError(error)
                time.sleep(0.05)
        else:
            tmp.chmod(target.stat().st_mode & 0o777)
            os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def apply_grant(settings: Settings, grant: Grant) -> None:
    target = settings.config_path.resolve(strict=True)
    if target.read_bytes() != grant.original:
        raise SafetyError("The settings file changed while waiting for approval. Nothing was written; run the command again.")
    updated = parse_settings(grant.original) | {"comparison_roots": grant.comparison_roots}
    _replace_content(target, (json.dumps(updated, indent=2, ensure_ascii=False)+"\n").encode("utf-8"))


_grant_lock = threading.Lock()


def grant_confirmed(settings: Settings, paths: tuple[Path, ...]) -> None:
    """Add folders the user has just confirmed, keeping any other edit made to the file meanwhile."""
    with _grant_lock:
        grant = plan_grant(settings, [str(path) for path in paths])
        if grant:
            apply_grant(settings, grant)
