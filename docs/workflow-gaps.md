# Workflow audit — v0.1.2 to v0.3.0

The read-only audit of duplicate Obsidian vaults exposed a design gap: a user needed content comparison with no job, preview, state changes or synchronization. The existing server offered only managed-job previews, which write persistent metadata and report estimated actions, not symmetric inventory evidence. The following audit covers the remaining operator workflow from discovery to recovery. It is a capability audit, not a claim that the native engine lacks every feature.

| Priority | Omitted workflow | v0.3.0 disposition |
|---|---|---|
| P0 | Compare arbitrary existing allowlisted folders without a job or native engine | Implemented: stateless `compare_folders`; comparison roots independent of sync direction. |
| P0 | Start a read-only session and list an empty job inventory without creating state | Implemented: deferred state initialization and read-only SQLite inventory access. |
| P0 | Separate equal-content files, changed files and relative-path exclusives; detect possible moves | Implemented: SHA-256 classes and grouped exclusive-path hash matches, explicit ambiguity. |
| P1 | Compare selected note types, separately count other files, exclude irrelevant directory trees, assess modification recency | Implemented: extension and exact directory-name filtering, grouped coverage, UTC timestamps. Other files are not automatically identified as semantic attachments. |
| P1 | Inspect large comparisons with bounded results and consistent pagination | Implemented: full counts, bounded rows, rescanned fingerprint validation; fail closed on limits or drift. |
| P1 | Discover vaults across volumes, reconcile an existing candidate index and identify nested vaults | Keep discovery separate; use Everything or authorized targeted filesystem checks. No universal/broad drive search added. |
| P1 | Compare multiple copies, rank completeness and discover unique notes across an entire family | Implemented: bounded N-way comparison, duplicate inventory, transparent candidate ranking, alternate path/hash conflict analysis. Canonical selection remains a human decision. |
| P1 | Verify installed FreeFileSync version, native CLI compatibility and capabilities | Implemented: passive health, dependency version metadata and wrapper capabilities. Native compatibility and disposable real-engine integration remain unverified. |
| P1 | Native machine-readable GUI-equivalent comparison without executing | Not implemented: independent SHA-256 comparison is not FreeFileSync's native comparator. No documented machine-readable native dry-run contract used. |
| P2 | Edit, import, disable or delete managed jobs, or pause/resume schedules | External batch inspection, managed creation and schedule cancellation already exist. Controlled lifecycle modifications require new validation and approval design. |
| P2 | Recover versioned files, audit partial runs, rollback, retention and cancel an in-flight run | Existing result/log and versioning evidence supports diagnosis; restoration, rollback, retention and active cancellation remain separate user-authorized operations. |
| P2 | Curate or merge files after review, including resolving content conflicts | Implemented read-only merge-candidate evidence. Actual curation/conflict resolution still requires separate explicit authorization and a future write workflow. |

The release does not widen execution authority. No jobs, previews, SQLite records, native commands, sync actions or curated files are produced by comparison. OS access-time bookkeeping and concurrent external modifications are outside its control.
