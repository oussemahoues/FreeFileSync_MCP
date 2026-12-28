"""Symmetric, stateless SHA-256 comparison; no job store or FreeFileSync process."""
from __future__ import annotations

import re
import time
from collections import defaultdict
from pathlib import Path

from .core import Settings, SafetyError, bounded_int, checked_path, digest, overlap, snapshot, utc

CLASSES = ("identical", "changed", "left_only", "right_only")
MAX_GROUP_PATHS = 10


def _names(values: list[str] | None, *, extensions: bool) -> frozenset[str]:
    if values is None:
        return frozenset()
    if not isinstance(values, list) or len(values) > 32 or (extensions and not values):
        raise SafetyError("Supply 1–32 extensions, or at most 32 excluded directory names.")
    for value in values:
        if not isinstance(value, str) or not 1 <= len(value) <= 128 or any(
            c in value for c in "/\\%|\x00\r\n"
        ) or value in (".", "..") or (extensions and not re.fullmatch(r"\.[A-Za-z0-9_-]+", value)):
            raise SafetyError("Use literal dot extensions (e.g. .md) and exact directory basenames.")
    # Extensions are ASCII. Directory names must not be case-folded: that would merge names
    # that Windows keeps apart, and exclude the wrong directory without notice.
    return frozenset(v.lower() for v in values)


def _side(files: list[dict]) -> dict:
    latest = max((m["mtime"] for m in files), default=None)
    return {"files": len(files), "bytes": sum(m["size"] for m in files),
            "latest_modified_utc": utc(latest / 1e9) if latest is not None else None}


def _meta(m: dict | None) -> dict | None:
    if m is None:
        return None
    return {"bytes": m["size"], "sha256": m["sha256"],
            "modified_utc": utc(m["mtime"] / 1e9), "modified_ns": m["mtime"]}


def compare_folders(
    settings: Settings, left: str, right: str, extensions: list[str] | None = None,
    compare_method: str = "sha256", detect_renames: bool = True,
    include_attachments: bool = False, exclude_dir_names: list[str] | None = None,
    include_identical: bool = False, limit: int = 50, offset: int = 0,
    expected_fingerprint: str | None = None,
) -> dict:
    """Return exact-path content classes and possible moves, without any persisted state."""
    if compare_method != "sha256":
        raise SafetyError("compare_method must be sha256.")
    if any(type(flag) is not bool for flag in (detect_renames, include_attachments, include_identical)):
        raise SafetyError("Comparison flags must be boolean.")
    bounded_int(limit, "limit", 1, 100)
    bounded_int(offset, "offset", 0, 400000)
    if expected_fingerprint is not None and (
        not isinstance(expected_fingerprint, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_fingerprint)
    ):
        raise SafetyError("Invalid comparison fingerprint.")
    if offset and expected_fingerprint is None:
        raise SafetyError("A nonzero offset requires the preceding comparison fingerprint.")
    allowed_ext = _names(extensions, extensions=True)
    excluded = _names(exclude_dir_names, extensions=False)
    settings = settings.refreshed()
    roots = (checked_path(left), checked_path(right))
    for root in roots:
        settings.require_allowed(root, "comparison_roots")
        if overlap(root, settings.data_dir):
            raise SafetyError("Comparison overlaps protected server state.")
    if overlap(*roots):
        raise SafetyError("Comparison requires disjoint, non-nested directories.")

    def matches(rel: str) -> bool:
        return not allowed_ext or Path(rel).suffix.casefold() in allowed_ext

    budget = settings.scan_budget()
    deadline = time.monotonic() + settings.scan_timeout
    coverage = {side: dict(visited_entries=0, filtered_files=0, excluded_dirs=0, ignored_ffs_db=0)
                for side in ("left", "right")}
    def identity(root):
        st = root.stat()
        return (st.st_dev, st.st_ino, st.st_mtime_ns)
    identities = [identity(root) for root in roots]
    scans = [snapshot(root, budget, deadline,
                      file_filter=None if include_attachments else matches,
                      excluded_dirs=excluded, coverage=coverage[side])
             for root, side in zip(roots, ("left", "right"))]
    for root, initial in zip(roots, identities):
        if checked_path(root) != root or identity(root) != initial:
            raise SafetyError("Comparison root changed during the scan; retry with quiescent folders.")
    a, b = ({rel: m for rel, m in scan.items() if m["type"] == "file"} for scan in scans)
    options = {"extensions": sorted(allowed_ext) if allowed_ext else None,
               "compare_method": compare_method, "include_attachments": include_attachments,
               "exclude_dir_names": sorted(excluded), "detect_renames": detect_renames,
               "include_identical": include_identical}
    fingerprint = digest({"roots": [str(r) for r in roots], "identities": identities,
                          "options": options, "scans": scans, "coverage": coverage})
    if expected_fingerprint is not None and expected_fingerprint != fingerprint:
        raise SafetyError("Comparison fingerprint changed; restart from offset 0.")

    names = ("selected", "other_files") if allowed_ext and include_attachments else ("selected",)
    group_counts = {name: dict.fromkeys(CLASSES, 0) for name in names}
    group_sides = {name: {"left": [], "right": []} for name in names}
    only = {"left": defaultdict(list), "right": defaultdict(list)}
    # Store bounded detail only; counters always cover the entire selected inventory.
    rows = []
    total_rows = 0
    def add_row(row):
        nonlocal total_rows
        if offset <= total_rows < offset + limit:
            rows.append(row)
        total_rows += 1

    for rel in sorted(a.keys() | b.keys()):
        x, y = a.get(rel), b.get(rel)
        group = "selected" if matches(rel) else "other_files"
        if x is not None:
            group_sides[group]["left"].append(x)
        if y is not None:
            group_sides[group]["right"].append(y)
        if x is not None and y is not None:
            status = "identical" if x["sha256"] == y["sha256"] else "changed"
        elif x is not None:
            status = "left_only"
            if detect_renames:
                only["left"][x["sha256"]].append(rel)
        else:
            status = "right_only"
            if detect_renames:
                only["right"][y["sha256"]].append(rel)
        group_counts[group][status] += 1
        if status != "identical" or include_identical:
            add_row({"kind": "file", "path": rel, "group": group, "classification": status,
                     "left": _meta(x), "right": _meta(y)})

    shared = sorted(only["left"].keys() & only["right"].keys())
    ambiguous = 0
    for sha in shared:
        ls, rs = only["left"][sha], only["right"][sha]
        multiple = len(ls) != 1 or len(rs) != 1
        ambiguous += multiple
        add_row({"kind":"possible_move", "sha256":sha, "left_count":len(ls), "right_count":len(rs),
                 "left_paths":ls[:MAX_GROUP_PATHS], "right_paths":rs[:MAX_GROUP_PATHS],
                 "paths_truncated":len(ls)>MAX_GROUP_PATHS or len(rs)>MAX_GROUP_PATHS,
                 "ambiguous":multiple})
    groups = {name: {"counts": group_counts[name], "left": _side(group_sides[name]["left"]),
                     "right": _side(group_sides[name]["right"])} for name in names}
    return {"read_only": True, "method": "independent_sha256", "left": str(roots[0]),
            "right": str(roots[1]), "options": options, "groups": groups,
            "counts": {k: sum(g[k] for g in group_counts.values()) for k in CLASSES},
            "coverage": coverage, "hashed_bytes": settings.max_hash_bytes-budget["bytes"],
            "possible_moves": {"groups":len(shared), "ambiguous_groups":ambiguous,
                               "left_files":sum(len(only["left"][sha]) for sha in shared),
                               "right_files":sum(len(only["right"][sha]) for sha in shared)},
            "fingerprint": fingerprint, "offset": offset, "total_rows": total_rows,
            "rows": rows, "next_offset": offset+limit if offset+limit < total_rows else None,
            "warning": ("Independent content comparison, not native FreeFileSync or an execution preview. "
                        "Exact relative paths are case-sensitive; possible moves are identical-content candidates, "
                        "not confirmed renames, and remain in exclusive counts. Exclusions are not scanned. "
                        "Timestamps are clues, not proof of authority; scans are not transactional.")}
