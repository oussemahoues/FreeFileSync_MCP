"""Bounded, stateless multi-copy analysis; all paths remain read-only."""
from __future__ import annotations

import re
import time
from collections import Counter, defaultdict
from pathlib import Path

from .comparison import _names, _meta, _side, MAX_GROUP_PATHS
from .core import Settings, SafetyError, bounded_int, checked_path, digest, overlap, snapshot, within

MAX_FOLDERS = 16
MAX_OFFSET = 200000
FAMILY_CLASSES = ("identical_all", "identical_subset", "conflicting_content", "only_one")
MERGE_CLASSES = ("missing_content", "already_in_base", "needs_conflict_review")
HEXDIGEST = re.compile(r"[a-f0-9]{64}")
WARNING = ("Independent SHA-256 analysis, not a native FreeFileSync result or an execution preview. "
           "Only scanned scope is evidence; excluded contents are unknown. Exact relative paths are "
           "case-sensitive; hashes establish byte equality, not meaning or authority. Scans are not "
           "transactional; filesystem reads can update access-time metadata.")


def _boolean(value, name):
    if type(value) is not bool:
        raise SafetyError(f"{name} must be boolean.")


def _hash_input(value, name):
    if value is not None and (not isinstance(value, str) or not HEXDIGEST.fullmatch(value)):
        raise SafetyError(f"Invalid {name}.")


class Page:
    def __init__(self, limit, offset, expected):
        self.limit = bounded_int(limit, "limit", 1, 100)
        self.offset = bounded_int(offset, "offset", 0, MAX_OFFSET)
        _hash_input(expected, "comparison fingerprint")
        if offset and expected is None:
            raise SafetyError("A nonzero offset requires the preceding comparison fingerprint.")
        self.expected = expected
        self.rows = []
        self.total = 0

    def check(self, fingerprint):
        if self.expected is not None and self.expected != fingerprint:
            raise SafetyError("Comparison fingerprint changed; restart from offset 0.")

    def add(self, row):
        if self.offset <= self.total < self.offset + self.limit:
            self.rows.append(row)
        self.total += 1

    def result(self):
        return {"rows": self.rows, "offset": self.offset, "total_rows": self.total,
                "next_offset": self.offset + self.limit if self.offset + self.limit < self.total else None}


class Family:
    def __init__(self, settings: Settings, folders: list[str], extensions, include_attachments,
                 exclude_dir_names, *, minimum=2):
        if not isinstance(folders, list) or not minimum <= len(folders) <= MAX_FOLDERS:
            raise SafetyError(f"Supply {minimum}–{MAX_FOLDERS} existing folders.")
        _boolean(include_attachments, "include_attachments")
        self.ext = _names(extensions, extensions=True)
        excluded = _names(exclude_dir_names, extensions=False)
        self.roots = []
        for raw in folders:
            if not isinstance(raw, str) or not 1 <= len(raw) <= 2048:
                raise SafetyError("Folder paths must be nonempty strings of at most 2048 characters.")
            root = checked_path(raw)
            if not any(within(root, allowed) for allowed in settings.comparison_roots):
                raise SafetyError(f"Path outside configured comparison allowlist: {root}")
            if overlap(root, settings.data_dir):
                raise SafetyError("Comparison overlaps protected server state.")
            if any(overlap(root, previous) for previous in self.roots):
                raise SafetyError("Comparison requires distinct, disjoint, non-nested directories.")
            self.roots.append(root)
        self.names = ["selected"] + (["other_files"] if self.ext and include_attachments else [])
        self.options = {"extensions":sorted(self.ext) if self.ext else None,
                        "include_attachments":include_attachments,"exclude_dir_names":sorted(excluded),
                        "compare_method":"sha256"}
        budget = {"entries":settings.max_entries,"bytes":settings.max_hash_bytes}
        deadline = time.monotonic() + settings.scan_timeout

        def identity(root):
            st = root.stat()
            return (st.st_dev, st.st_ino, st.st_mtime_ns)

        identities = [identity(r) for r in self.roots]
        self.coverage = []
        scans = []
        self.inventory = []
        for i, root in enumerate(self.roots):
            coverage = dict(visited_entries=0, filtered_files=0, excluded_dirs=0, ignored_ffs_db=0)
            inventory = {}
            scans.append(snapshot(root, budget, deadline,
                                  file_filter=None if include_attachments else self.matches,
                                  excluded_dirs=excluded, coverage=coverage, path_inventory=inventory))
            self.coverage.append({"folder_id":i, **coverage})
            self.inventory.append(inventory)
        for root, initial in zip(self.roots, identities):
            if checked_path(root) != root or identity(root) != initial:
                raise SafetyError("Comparison root changed during the scan; retry with quiescent folders.")
        self.hashed_bytes = settings.max_hash_bytes - budget["bytes"]
        self.scan_fingerprint = digest({"roots":[str(r) for r in self.roots],
                                        "identities":identities,"options":self.options,
                                        "scans":scans,"coverage":self.coverage,"inventory":self.inventory})
        # Path and content indexes preserve duplicates and different versions separately.
        self.files = [{rel:m for rel,m in s.items() if m["type"]=="file"} for s in scans]
        self.paths = defaultdict(dict)
        self.hashes = defaultdict(list)
        self.group_hashes = {g:defaultdict(set) for g in self.names}
        for i, entries in enumerate(self.files):
            for rel, meta in entries.items():
                sha = meta["sha256"]
                self.paths[rel][i] = meta
                self.hashes[sha].append((i,rel))
                self.group_hashes[self.group(rel)][sha].add(i)

    def matches(self, rel):
        return not self.ext or Path(rel).suffix.casefold() in self.ext

    def group(self, rel):
        return "selected" if self.matches(rel) else "other_files"

    def fingerprint(self, tool, options):
        return digest({"scan":self.scan_fingerprint,"tool":tool,"options":options})

    def public(self, tool, options):
        return {"read_only":True,"method":"independent_sha256","options":self.options | options,
                "folders":[{"folder_id":i,"path":str(r)} for i,r in enumerate(self.roots)],
                "coverage":self.coverage,"hashed_bytes":self.hashed_bytes,
                "fingerprint":self.fingerprint(tool,options),"warning":WARNING}

    def variants(self, entries):
        variants = defaultdict(list)
        for i, m in entries.items():
            variants[m["sha256"]].append(i)
        return variants

    def statistics(self):
        groups = {g:{"counts":dict.fromkeys(FAMILY_CLASSES,0),"relative_paths":0,
                     "distinct_content_hashes":len(self.group_hashes[g])} for g in self.names}
        per_paths = [{g:[] for g in self.names} for _ in self.roots]
        for rel, entries in self.paths.items():
            name = self.group(rel)
            versions = self.variants(entries)
            status = self.classification(entries,versions)
            groups[name]["counts"][status] += 1
            groups[name]["relative_paths"] += 1
            for i, m in entries.items():
                per_paths[i][name].append(m)
        folders = []
        for i, root in enumerate(self.roots):
            per_group = {}
            for name in self.names:
                members = per_paths[i][name]
                hashes = {m["sha256"] for m in members}
                uni = self.group_hashes[name]
                per_group[name] = (_side(members) | {"distinct_content_hashes":len(hashes),
                    "family_content_hashes":len(uni),"missing_family_content_hashes":len(uni)-len(hashes),
                    "unique_to_folder_hashes":sum(len(uni[h])==1 for h in hashes),
                    "relative_paths":len(members),"family_relative_paths":groups[name]["relative_paths"],
                    "missing_relative_paths":groups[name]["relative_paths"]-len(members)})
            folders.append({"folder_id":i,"path":str(root),"groups":per_group})
        return groups,folders

    def classification(self, entries, variants):
        if len(entries)==1:
            return "only_one"
        if len(variants)>1:
            return "conflicting_content"
        return "identical_all" if len(entries)==len(self.roots) else "identical_subset"


def compare_multiple_folders(settings, folders, extensions=None, include_attachments=False,
                             exclude_dir_names=None, include_identical=False, limit=50, offset=0,
                             expected_fingerprint=None):
    """Classify union relative paths across all selected copies; counts are not pairwise totals."""
    _boolean(include_identical,"include_identical")
    page = Page(limit,offset,expected_fingerprint)
    family = Family(settings,folders,extensions,include_attachments,exclude_dir_names)
    result = family.public("compare_multiple_folders",{"include_identical":include_identical})
    page.check(result["fingerprint"])
    groups, stats = family.statistics()
    for rel, entries in sorted(family.paths.items()):
        variants = family.variants(entries)
        status = family.classification(entries,variants)
        if status=="identical_all" and not include_identical:
            continue
        page.add({"path":rel,"group":family.group(rel),"classification":status,
                  "present_folder_ids":sorted(entries),"missing_folder_ids":[i for i in range(len(family.roots)) if i not in entries],
                  "variants":[{"sha256":sha,"copies":[{"folder_id":i,**_meta(entries[i])} for i in ids]}
                              for sha,ids in sorted(variants.items())]})
    return result | {"groups":groups,"folders":stats,"counts":{k:sum(g["counts"][k] for g in groups.values()) for k in FAMILY_CLASSES}} | page.result()


def find_duplicate_files(settings, folders, extensions=None, include_attachments=False,
                         exclude_dir_names=None, cross_path_only=False, sha256=None, limit=50, offset=0,
                         expected_fingerprint=None):
    """Group identical bytes anywhere across the scope, including within individual folders."""
    _boolean(cross_path_only,"cross_path_only")
    _hash_input(sha256,"SHA-256 selector")
    page = Page(limit,offset,expected_fingerprint)
    family = Family(settings,folders,extensions,include_attachments,exclude_dir_names,minimum=1)
    result = family.public("find_duplicate_files",{"cross_path_only":cross_path_only,"sha256":sha256})
    page.check(result["fingerprint"])
    counts = dict(duplicate_groups=0,matching_groups=0,matching_instances=0,
                  cross_path_groups=0,within_folder_groups=0)
    for sha, locs in sorted(family.hashes.items()):
        if len(locs)<2:
            continue
        counts["duplicate_groups"]+=1
        per_folder = Counter(i for i,_ in locs)
        paths = {rel for _,rel in locs}
        cross_path = len(paths)>1
        within_folder = any(n>1 for n in per_folder.values())
        if (cross_path_only and not cross_path) or (sha256 is not None and sha256!=sha):
            continue
        counts["matching_groups"]+=1
        counts["matching_instances"]+=len(locs)
        counts["cross_path_groups"]+=cross_path
        counts["within_folder_groups"]+=within_folder
        ordered = sorted(locs)
        def location(i,rel):
            return {"folder_id":i,"path":rel,"group":family.group(rel),**_meta(family.files[i][rel])}
        if sha256 is not None:
            for i,rel in ordered:
                page.add(location(i,rel))
        else:
            sample = [location(i,rel) for i,rel in ordered[:MAX_GROUP_PATHS]]
            page.add({"sha256":sha,"instances":len(locs),"folder_count":len(per_folder),"distinct_paths":len(paths),
                      "cross_path":cross_path,"within_folder":within_folder,
                      "locations":sample,"locations_truncated":len(locs)>MAX_GROUP_PATHS})
    return result | {"counts":counts,"row_type":"locations" if sha256 is not None else "groups",
                     "duplicate_warning":"Byte-identical copies may be intentional; there is no deletion or savings recommendation."} | page.result()


def rank_folder_copies(settings, folders, extensions=None, include_attachments=False, exclude_dir_names=None):
    """Rank candidates lexicographically with explicit metrics, never decide canonical authority."""
    family = Family(settings,folders,extensions,include_attachments,exclude_dir_names)
    groups,stats = family.statistics()
    result = family.public("rank_folder_copies",{})
    ranking = []
    for info in stats:
        selected = info["groups"]["selected"]
        other = info["groups"].get("other_files",{})
        i=info["folder_id"]
        latest=max((m["mtime"] for rel,m in family.files[i].items() if family.matches(rel)),default=None)
        metrics=[selected["distinct_content_hashes"],selected["relative_paths"],
                 other.get("distinct_content_hashes",0),other.get("relative_paths",0),
                 latest if latest is not None else -(2**100)]
        ranking.append(info|{"ranking_metrics":metrics})
    ranking.sort(key=lambda r:tuple(r["ranking_metrics"]),reverse=True)
    evidence = groups["selected"]["distinct_content_hashes"]>0
    leaders = [r["folder_id"] for r in ranking if r["ranking_metrics"]==ranking[0]["ranking_metrics"]] if evidence else []
    previous=None
    rank=0
    for index,item in enumerate(ranking,1):
        metric=item["ranking_metrics"]
        if metric!=previous:
            rank=index
        previous=metric
        item["rank"]=rank if evidence else None
        # Null is unambiguous and avoids exposing a sentinel as a real timestamp.
        if metric[-1]==-(2**100):
            item["ranking_metrics"]=metric[:-1]+[None]
    return result | {"groups":groups,"ranking":ranking,"leading_folder_ids":leaders,"tied":len(leaders)>1,
                     "evidence_available":evidence,"canonical_decided":False,
                     "ranking_order":["selected_distinct_content_hashes","selected_relative_paths",
                                      "other_distinct_content_hashes","other_relative_paths","latest_selected_modified_ns"],
                     "ranking_warning":"Descending lexicographic coverage heuristic, not a quality score. Extra versions, duplicates, clock changes and backups can mislead; inspect unique and conflicting material before selecting a canonical folder."}


def analyze_merge_candidates(settings, folders, base_folder, extensions=None, include_attachments=False,
                             exclude_dir_names=None, limit=50, offset=0, expected_fingerprint=None):
    """Describe alternate path/content variants relative to a chosen base, without proposing writes."""
    page=Page(limit,offset,expected_fingerprint)
    # Validate base membership from the passed strings before any folder is scanned.
    if not isinstance(base_folder,str) or not isinstance(folders,list) or base_folder not in folders:
        raise SafetyError("base_folder must exactly match a supplied folder.")
    family=Family(settings,folders,extensions,include_attachments,exclude_dir_names)
    base=family.roots.index(checked_path(base_folder))
    result=family.public("analyze_merge_candidates",{"base_folder_id":base})
    page.check(result["fingerprint"])
    base_hashes=defaultdict(list)
    for rel,m in family.files[base].items():
        base_hashes[m["sha256"]].append(rel)
    base_samples={sha:sorted(paths)[:MAX_GROUP_PATHS] for sha,paths in base_hashes.items()}
    # Include visited unselected entries in path collision evidence, not their content.
    types=defaultdict(set)
    folded=defaultdict(set)
    for inventory in family.inventory:
        for rel,kind in inventory.items():
            types[rel.casefold()].add(kind)
            folded[rel.casefold()].add(rel)
    counts=dict.fromkeys(MERGE_CLASSES,0)
    novel=set()
    for rel,entries in sorted(family.paths.items()):
        variants=family.variants(entries)
        current=entries.get(base)
        source_variants={sha for sha,ids in variants.items() if any(i!=base for i in ids)}
        base_sha=current["sha256"] if current else None
        for sha,ids in sorted(variants.items()):
            if sha==base_sha:
                continue
            reasons=[]
            exact=rel.casefold()
            if current is not None:
                reasons.append("base_same_path_changed")
            if len(source_variants)>1:
                reasons.append("multiple_source_versions")
            if len(folded[exact])>1:
                reasons.append("case_only_path")
            if "dir" in types[exact]:
                reasons.append("file_directory_conflict")
            parts=rel.split("/")
            for n in range(1,len(parts)):
                if "file" in types["/".join(parts[:n]).casefold()]:
                    reasons.append("ancestor_is_file")
                    break
            # Directory spelling mismatches (e.g. Foo/a.md vs foo/b.md) are also collisions.
            if any(len(folded.get("/".join(parts[:n]).casefold(),()))>1 for n in range(1,len(parts))):
                if "case_only_path" not in reasons:
                    reasons.append("case_only_path")
            present=base_hashes.get(sha,[])
            if not present:
                novel.add(sha)
            status="needs_conflict_review" if reasons else ("already_in_base" if present else "missing_content")
            counts[status]+=1
            page.add({"path":rel,"group":family.group(rel),"sha256":sha,"classification":status,
                      "conflict_reasons":reasons,"source_folder_ids":ids,
                      "source_copies":[{"folder_id":i,**_meta(entries[i])} for i in ids],
                      "base_same_path":_meta(current),"base_equal_content_count":len(present),
                      "base_equal_content_paths":base_samples.get(sha,[]),
                      "base_equal_paths_truncated":len(present)>MAX_GROUP_PATHS})
    return result | {"base_folder_id":base,"counts":counts,"novel_content_hashes":len(novel),
                     "authorized_to_write":False,
                     "merge_warning":"Counts are alternate relative-path/content variants, not proposed copy actions. Conflicts require human review; missing content is not necessarily useful. Excluded or changing paths can hide conflicts. No copying, merging, deletion or destination selection is authorized."} | page.result()
