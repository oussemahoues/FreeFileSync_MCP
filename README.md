# FreeFileSync MCP

A local, Python-based MCP server built on the **standalone FastMCP 3.4.17** framework. It exposes FreeFileSync's batch-job CLI to MCP clients while separating inspection, estimated previews, human authorization, and actual execution.

**Release:** 0.3.0 (integration prototype). Real synchronization is disabled by default.

**Unreleased, after 0.3.0:** a timeout now stops FreeFileSync's whole process tree; schedules can be cancelled during a run and recover from interruptions and database errors; `execution_enabled: false` applies without a restart; missing folders no longer stop the server; a comparison that needs a new folder asks you in the chat, or use `allow-folder` in a terminal; no restart is needed. **Unknown setting names are now rejected**, so run `check-config` after upgrading.

Version 0.3.0 adds seven read-only tools: bounded multi-copy comparison, duplicate inventory, explainable ranking, merge-candidate evidence, health, version and capability diagnostics. No native engine launch or state mutation is involved.

Version 0.2.0 adds stateless read-only folder comparison, separate comparison allowlists and lazy state initialization. See the [workflow audit](docs/workflow-gaps.md) for implemented and remaining capabilities.

Patch 0.1.1 corrects Windows filesystem identity queries and closes SQLite connections deterministically. The MCP tool contract and approval model are unchanged. The CI matrix now runs all platforms independently.

Patch 0.1.2 compares path and open-handle metadata separately across a read, correcting the Windows stat/fstat ctime mismatch while rechecking pathname identity and preserving actual mutation detection.

## What's implemented

| MCP tool | Behavior |
|---|---|
| `list_sync_jobs` | Lists managed jobs and explicitly configured existing batch-job files. |
| `inspect_sync_job` | Inspects job folders, comparison and deletion rules. Existing files are read-only. |
| `create_sync_job` | Generates a FreeFileSync XML batch job and a companion GUI comparison configuration. |
| `compare_folders` | Read-only SHA-256 inventory comparison of two existing allowlisted folders; no job, native engine, saved preview or server-state writes. |
| `compare_multiple_folders` | One content scan across 2–16 copies; union path versions, coverage and unique hashes. |
| `find_duplicate_files` | SHA-256-identical content within and across 1–16 folders, with full location pagination by hash. |
| `rank_folder_copies` | Explainable coverage/recency ranking with ties, unique material and no canonical decision. |
| `analyze_merge_candidates` | Read-only evidence of missing, already-present and conflicting content relative to an explicit base. |
| `check_health` | Static root accessibility, state headers and executable readiness hints without writes or native launch. |
| `get_ffs_version` | Passive version-resource/bundle metadata; unknown when unavailable. |
| `get_capabilities` | Wrapper tool inventory, configuration, limits and unsupported features. |
| `preview_sync` | Scans the filesystem and **writes** estimated changes and a short-lived preview identifier to protected state. Not read-only overall. |
| `execute_sync` | Runs the exact managed batch after interactive operator approval and revalidation. |
| `get_sync_result` | Reads persisted FreeFileSync exit status and structured JSON results. |
| `read_sync_log` | Reads a bounded, plain-text excerpt of a verified run log. |
| `schedule_sync` | Creates a recurring schedule pending operator approval, with estimated-change limits. |
| `get_sync_preview` | Pages through a saved preview and approval status. |
| `list_sync_results` | Lists previous runs. |
| `list_sync_schedules` | Lists schedules and their current state. |
| `cancel_sync_schedule` | Cancels future scheduled runs, also while one is running; does not terminate a running engine. |

## Install

Requirements:

- Python 3.11 or newer.
- FreeFileSync installed on the same machine that runs the MCP server.
- A current FreeFileSync release accepting XML format 23, and preferably the JSON-output CLI documented by FreeFileSync.
- A local MCP client supporting stdio.

Windows PowerShell:

```powershell
cd freefilesync-mcp
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
Copy-Item examples\settings.windows.json settings.json
# Edit settings.json: actual absolute paths, allowed roots and executable.
.\.venv\Scripts\python.exe -m ffs_mcp --config "$PWD\settings.json" check-config
```

Linux/macOS:

```bash
cd freefilesync-mcp
python3 -m venv .venv
.venv/bin/python -m pip install .
cp examples/settings.posix.json settings.json
# Edit settings.json. On macOS the usual executable is:
# /Applications/FreeFileSync.app/Contents/MacOS/FreeFileSync
.venv/bin/python -m ffs_mcp --config "$PWD/settings.json" check-config
```

The example paths are placeholders. Create the source and destination directories first, and choose an existing path to the real executable. You can set `ffs_executable` to `null` while using the server in preview-only mode.

Set the environment variable `FFS_MCP_CONFIG` to the absolute settings file path to omit `--config`.

### Connect your MCP client

Use the relevant example in `examples/mcp-client.windows.json` or `examples/mcp-client.posix.json` and replace the placeholder paths. The generic configuration uses the virtual environment's Python executable:

```json
{
  "mcpServers": {
    "freefilesync": {
      "command": "/absolute/path/freefilesync-mcp/.venv/bin/python",
      "args": ["-m", "ffs_mcp", "--config", "/absolute/path/settings.json", "serve"]
    }
  }
}
```

Some MCP clients use a different configuration format; the underlying command and arguments remain the same. This is a local **stdio** service; do not expose it through an unauthenticated HTTP proxy. A cloud-only MCP client cannot directly access this local process without a separately secured bridge.

## Controlled first run

1. Leave `execution_enabled` as `false`. Create two disposable test directories inside your allowlists. Add a new source file and a target-only test file.
2. Ask your MCP client to create a job and preview it. Example arguments (replace paths):

   ```json
   {"job_id":"test-backup","source":"C:\\TestData\\Source","destination":"D:\\TestBackups\\Target","mode":"update"}
   ```

   The generated job uses one-way TimeAndSize comparison, explicit difference rules and timestamped versioning of replaced/deleted files. `update` copies source-only and source-newer files without intentionally deleting target-only files; these are explicit difference-based rules, not FreeFileSync's database-based update variant. `mirror` may delete target-only files and overwrite files on the destination.

3. Call `inspect_sync_job` and obtain `native_gui_preview_path`. Open **only the .ffs_gui companion** with the installed FreeFileSync executable to compare the disposable folders natively, e.g.:

   ```powershell
   & "C:\Program Files\FreeFileSync\FreeFileSync.exe" "C:\path\to\state\jobs\test-backup.ffs_gui"
   ```

   Confirm that FreeFileSync accepts this format, that the source and target are correct, the intended direction rules are shown, conflicts are understood, versioning points at the protected versioning directory, and no unwanted operation is configured. Do not click Synchronize during comparison. Do not double-click the .ffs_batch file: it may immediately execute the job.

4. If the native comparison matches your intended policy, set `execution_enabled` to `true` in local settings and restart the MCP server. Create a fresh preview. Review it in a trusted local terminal:

   ```bash
   ffs-mcp --config /absolute/path/settings.json review-preview PREVIEW_ID
   ffs-mcp --config /absolute/path/settings.json approve-preview PREVIEW_ID
   ```

   Use the virtual environment's Python with `-m ffs_mcp` instead of `ffs-mcp` if the command isn't on PATH. The approval command displays the full estimated plan and job, and requires typing an exact confirmation phrase in an interactive terminal. It is deliberately not exposed as an MCP tool.

5. Call `execute_sync` with the approved preview ID. Approval is single-use, expires (10 minutes by default), and becomes invalid if the fingerprint of either folder changes. Run first against disposable data and verify the actual output and versioning recovery. Retrieve the result using `get_sync_result` and optional `read_sync_log`.

**No native engine dry-run API:** FreeFileSync documents GUI comparison and batch execution, but not a machine-readable non-destructive plan endpoint. The MCP preview hashes ordinary files and produces a **conservative independent estimate**. It counts any differing same-name file as a possible overwrite, including cases the actual update rule may skip. Files with identical content whose times differ by at most 2 seconds are not counted, matching FreeFileSync's default `FileTimeTolerance`. Different filesystem timestamp resolutions, FreeFileSync conflict handling, global settings, and engine rules can affect actual results. It is not a guarantee of the operations performed. For exact native comparison, use the companion GUI file.

## Compare folders without synchronization

For copy discovery, vault assessment, or auditing backups before choosing a canonical copy, call `compare_folders` directly rather than creating a job or calling `preview_sync`. It works even if no FreeFileSync executable or sync job exists.

Comparison-only settings (use existing operator-selected directories, not a volume root; use a separate absolute state path, which need not exist):

```json
{
  "data_dir": "C:\\Users\\YOUR_USER\\AppData\\Local\\FreeFileSyncMCP",
  "comparison_roots": ["F:\\Vaults", "D:\\VaultBackups"],
  "execution_enabled": false
}
```

Existing configs automatically use the union of source and destination roots when `comparison_roots` is omitted. If specified, that list is the entire comparison allowlist; an empty list disables comparison. It never grants synchronization permissions.

**Allowing another folder:** ask for the comparison. If a folder is not in the list yet, the server asks you in the chat; choose **Allow** and the same comparison continues. The folder is remembered in `comparison_roots`. The question goes to you through your client, not to the AI, and there is deliberately no tool or tool argument that answers it. It never allows synchronization.

This needs a client that supports MCP elicitation. If yours is set up to accept such questions automatically, nobody really confirms them: turn them off with `"ask_to_allow_folders": false`. Without the question, the refusal contains this command for your own terminal, which accepts several folders and asks for a confirmation phrase:

```powershell
ffs-mcp --config C:\path\to\settings.json allow-folder "D:\OldVault" "E:\Archive" --compare-only
```

If `comparison_roots` did not exist, your source and destination folders are first copied into it, because the setting replaces that default. Changes to the list, including removals and edits by hand, apply to the next comparison without a restart. If the settings file cannot be read, comparison is refused until it is repaired.

Both sync root lists can be omitted for comparison-only use. Startup and empty inventory reads do not create state.

Example tool arguments (replace paths):

```json
{
  "left": "F:\\Vaults\\ActiveVault",
  "right": "D:\\VaultBackups\\OldVault",
  "extensions": [".md"],
  "compare_method": "sha256",
  "detect_renames": true,
  "include_attachments": true,
  "exclude_dir_names": [".obsidian", ".git"],
  "limit": 50
}
```

- Exact relative paths use case-sensitive matching. SHA-256—not timestamps—determines identical or changed content. Left/right-only counts include possible moves. Matching exclusive hashes in both trees are possible moves, not proven renames; duplicate candidates are marked ambiguous.
- `extensions` is an optional 1–32 element literal dot-suffix list (case-insensitive). Without it, all regular files are selected. `include_attachments` includes all other regular files in a separate `other_files` group when a filter is present; it does not infer attachment links. `exclude_dir_names` is an optional list of up to 32 exact case-insensitive directory basenames; an excluded junction or link is skipped without being entered. No implicit vault exclusions.
- The result reports full counts per group, total files/bytes/latest UTC modification on both sides, coverage and bounded detail rows. Identical rows appear only with `include_identical=true`. Possible-move detail shows up to 10 paths per side and a truncation flag.
- For another page, keep the original arguments, set `offset` to `next_offset`, and pass the returned `fingerprint` as `expected_fingerprint`. Pages rehash both folders, so limit expensive scans; a changed fingerprint rejects pagination. No saved snapshot or approval ID.
- Comparison rejects identical/nested pairs, links/reparse points, detected nested mounts, selected hardlinks, special files, case-fold collisions, active FreeFileSync lock/temp artifacts, and exceeded limits. Regular `.ffs_db` files are ignored and counted; excluded directory contents are not scanned. The scan is not transactional, and filesystem reads can update OS access times. Hold folders quiescent and report inaccessible or excluded material as a coverage gap.
- Result metadata contains paths and hashes, not file contents. The tool performs an independent content comparison—not native FreeFileSync GUI comparison, a sync plan, or authorization to run a sync.

## Compare a family of copies (v0.3.0)

Discover candidate folders separately (e.g. with Everything). Compare a bounded family of up to 16 disjoint, allowlisted copies in one scan. Example `compare_multiple_folders` arguments:

```json
{
  "folders": ["F:\\Vaults\\Active", "D:\\OldBackups\\Copy", "E:\\VaultArchive\\Migration"],
  "extensions": [".md"],
  "include_attachments": true,
  "exclude_dir_names": [".obsidian", ".git"],
  "limit": 50
}
```

Each input has a zero-based `folder_id`. Results include groups for selected and optional other files, full per-folder content/path coverage and unique-to-folder hashes, latest UTC mtimes, and union-relative-path classes:

- `identical_all`: present in all copies, exactly one hash.
- `identical_subset`: present in at least two but fewer than all copies, one hash.
- `conflicting_content`: same relative path with multiple hashes (may also be missing from copies).
- `only_one`: path appears in exactly one copy. It can still have identical bytes elsewhere.

To locate identical content anywhere, use `find_duplicate_files` with the same scope; a single folder is also allowed. Set `cross_path_only=true` to omit identical same-relative-path groups. Each group returns counts and up to 10 location samples; select a group by returned `sha256` for all its locations, paged from offset zero. Byte-identical copies can be intentional; no deletion recommendation is produced.

Use `rank_folder_copies` for candidate review. Ranking descends lexicographically by distinct selected hashes, selected relative paths, distinct other-file hashes, other-file relative paths, then latest selected modification time. Equal metrics share a rank; an empty selected inventory yields no leader. More hashes may include older/conflicting versions, so rankings are **not** canonical decisions or content-quality judgments. Review the other copies' unique material and attachments.

After the operator identifies a review base, call `analyze_merge_candidates` with the same scope and `base_folder` exactly equal to one of the input paths. Each row describes a non-base path/hash variant: `missing_content` (novel bytes and no observed path conflict), `already_in_base` (same bytes at another path), or `needs_conflict_review` (same-path version, competing versions, case-only names, file/directory or ancestor-file conflict). Conflict classification takes precedence. The unique novel-content hash count differs from path-variant counts. Visited filtered path types help detect collisions, but unscanned material and concurrent changes may hide conflicts. No actual merge, destination creation or copy authorization exists.

All per-call scans share configured entry, byte and time limits across the whole input; errors fail closed. Detail rows are limited to 100 per page, with `next_offset` and `expected_fingerprint` on each rescan. Change tool/options (including duplicate hash selector) only with a new scan from offset zero. Excluded material is not assessed; multiple separately scanned families cannot be summed as one exact union. All four tools remain independent of job state, sync direction and native FreeFileSync.

## Passive diagnostics

- `get_capabilities()` reports the wrapper's 20-tool inventory, configured modes, actual supported wrapper features, limits and known unsupported native structured comparison.
- `check_health()` rechecks configured root accessibility nonrecursively, the state location (absence is valid), basic SQLite headers if present, and native executable metadata/format hints. It never opens a database connection, tests write access, or starts a process. Status `ok` and static execution preflight are not proof of database integrity, native compatibility, approval or worker liveness.
- `get_ffs_version()` reads the configured Windows executable's PE version resource or the matching macOS app bundle's Info.plist. Linux/generic binaries and missing metadata return `unknown`, missing executable returns `not_configured` or `unavailable`. No CLI probes, program launches or executable discovery. Metadata is not authenticity verification. Use the app's About dialog when version metadata is unknown.

Diagnostics operate on loaded settings; an invalid configuration that prevents startup must first be corrected by the operator using `check-config`. A missing folder, unplugged drive or moved executable does not prevent startup: it is reported as `unavailable`, and `check-config` then exits with code 2. The volume holding `data_dir` must be present. Compatibility remains unverified until operator-controlled tests against the installed engine are performed. For native documentation see [command line](https://freefilesync.org/manual.php?topic=command-line) and [scripting](https://freefilesync.org/manual.php?topic=scripting).

## Scheduling

Scheduling is persistent and works without the MCP client session, provided the worker runs under the appropriate local user's session. Request a schedule through `schedule_sync`:

```json
{
  "job_id": "test-backup",
  "interval_minutes": 60,
  "max_creates": 100,
  "max_overwrites": 0,
  "max_deletes": 0
}
```

Then the operator reviews and approves recurring execution (this authorizes future runs, not merely the next one):

```bash
ffs-mcp --config /absolute/path/settings.json review-schedule SCHEDULE_ID
ffs-mcp --config /absolute/path/settings.json approve-schedule SCHEDULE_ID
ffs-mcp --config /absolute/path/settings.json worker --poll-seconds 30
```

The first execution becomes due after the interval. Every occurrence performs a fresh estimated preview; a change estimate outside any approved cap pauses the schedule. A warning, error, cancellation, timeout, invalid configuration, missing/contradictory JSON result, or failed launch also pauses it. Run results remain in SQLite. Re-create and explicitly approve a replacement schedule after resolving the problem. A schedule left in `running` by an interrupted worker is paused the next time a worker polls; it is never retried automatically. Cancelling during a run is recorded at once and applied when the run ends.

To survive restarts, arrange for the worker process to launch under the same OS user (e.g. Windows Task Scheduler at logon, a user-level service on Linux, or a LaunchAgent on macOS). The worker may require access to the user's graphical environment and mounted destination. Alternatively invoke `worker --once` periodically with an OS scheduler; each call handles at most one due job. The scheduler uses elapsed-minute intervals, not cron expressions or wall-clock calendars. It does not install operating-system schedules itself. The server does not bypass interactive FreeFileSync dialogs or OS credentials.

## Configuration and security model

| Setting | Meaning |
|---|---|
| `data_dir` | Private state root, separate from all comparison and synchronization roots. Created only when a state mutation requires it. SQLite, generated jobs, logs and versions live here. |
| `comparison_roots` | Optional explicit allowlist for both comparison sides; defaults to the union of source/destination roots. Does not grant sync rights. Re-read before every comparison. |
| `ask_to_allow_folders` | Whether the server may ask you in the chat to allow a comparison folder that is not listed; defaults true. Re-read before every comparison. |
| `source_roots` | Operator-approved directory allowlist for sources. |
| `destination_roots` | Operator-approved directory allowlist for destinations. |
| `existing_job_dirs` | Optional non-recursive read-only discovery directories for existing .ffs_batch files. |
| `ffs_executable` | Trusted absolute path to the installed executable; no tool can modify it or supply extra CLI flags. |
| `execution_enabled` | Explicit operator opt-in; defaults false. Re-read before every run: `false`, or an unreadable settings file, blocks new runs at once in a running server or worker, but does not stop a run in progress. Turning it on, and every other setting not marked as re-read, needs a restart. |
| `max_entries`, `max_hash_bytes`, `scan_timeout` | Preview resource limits; fail closed if exceeded. Hashing can be expensive on large folders. |
| `run_timeout` | Maximum process runtime in seconds; on timeout FreeFileSync and all processes it started are stopped. This does not roll back a partial sync, and can leave `sync.ffs_lock` or `.ffs_tmp` files, which block new previews until you have checked and deleted them. |
| `approval_ttl_seconds` | Lifetime of a one-time preview approval, counted from preview creation. |

The server rejects nested or identical folder pairs, unsupported path expressions, symlinks/junctions/reparse points, nested filesystem mounts detected by device ID, hardlinks, special files, case-only name differences, file/directory type conflicts, and FreeFileSync internal artifacts. Empty-source mirrors against nonempty targets are blocked. The server validates job bytes before execution. A SQLite gate serializes server/worker mutation and execution on the same state database. It launches the configured executable with an argument vector, not a shell. Logs are restricted to recorded paths within controlled log directories.

**Trust boundary and limitations:**

- The operator's settings, executable, state directory and OS account are trusted. Use restrictive OS ACLs. Tool-level authorization is not an isolation boundary against an agent with general shell access as the same user, or a malicious local process.
- Keep both source and target quiescent from preview until execution finishes. Scans and rechecks are not a filesystem transaction, and concurrent external writes or mount substitutions remain a time-of-check/time-of-use risk. Estimated counts are guardrails, not enforceable engine quotas.
- Real FreeFileSync behavior and versioning recovery must be checked on the target installation. Make an independent backup first, especially before mirror mode. Version storage is local to the state directory; plan disk capacity and retention independently.
- The controlled engine supports **one local/mounted folder pair, update or mirror**. Two-way database reconciliation, native remote protocols such as SFTP/GDrive, custom filters/rules and arbitrary imported jobs are deliberately excluded from execution because the independent preview cannot reliably authorize them. Existing jobs are discoverable and inspectable, but must be recreated under the controlled rules before running.
- The XML generation targets format 23 based on observed FreeFileSync configurations. It has not been validated against a real executable in this build environment. Do not enable execution until the disposable-folder native test succeeds.
- Older FreeFileSync builds may return exit codes without JSON. Such outcomes are explicitly `unverified`, not successful.
- A sync may take longer than the MCP client's request deadline. If the request times out or disconnects, check recorded results and the actual engine before retrying. Do not treat an interrupted/running record as proof nothing happened.
- The worker runs only when launched and OS/user/session prerequisites are satisfied. No OS scheduler, service, or background process is installed by the MCP tools.
- The SQLite history, generated previews and versioning store are retained; manage their retention manually. Keep the private settings/state out of Git and don't grant other applications access to them.

## Project layout

```text
src/ffs_mcp/
  core.py       configuration, SQLite, XML generator, filesystem estimator, execution, scheduling
  process.py    process-tree launch and timeout
  access.py     operator-only comparison allowlist change
  server.py     FastMCP tools and validation
  cli.py        CLI server, operator approval, scheduler worker
  __main__.py   python -m ffs_mcp
tests/          unit, process-boundary and MCP stdio protocol tests
examples/       settings and client registration examples
.github/        Windows, Linux and macOS CI workflow (runs on push)
```

## Test and verify

After installation:

```bash
python -m unittest discover -s tests -v
```

The suite tests XML generation, approval enforcement and consumption, drift detection, process-tree timeouts, cancellation and interruption, config tampering, path safety, scheduling caps, log handling, status mapping, timeout, external job inspection, a mock local process, and an actual MCP stdio handshake/list/call/error/reconnect. It does **not** execute the real FreeFileSync app; the disposable-folder installation test above is required.

## Reference

- [FreeFileSync command line](https://freefilesync.org/manual.php?topic=command-line)
- [FreeFileSync scripting and JSON result](https://freefilesync.org/manual.php?topic=scripting)
- [FreeFileSync synchronization modes](https://freefilesync.org/manual.php?topic=synchronization-settings)
- [FreeFileSync batch scheduling](https://freefilesync.org/manual.php?topic=schedule-batch-jobs)
- [FreeFileSync versioning](https://freefilesync.org/manual.php?topic=versioning)
- [FastMCP framework](https://gofastmcp.com/docs/getting-started/welcome)

No GitHub repository is required to install or use this package. It is structured for publishing to a repository later. Choose a license before public distribution.

## Companion Agent Skill

The [FreeFileSync MCP Operator skill](skills/freefilesync-mcp/SKILL.md) is bundled as a portable skill source. It teaches a compatible agent how to discover jobs, estimate changes, surface mirror risks, request separate operator approval, check actual execution results, and manage recurring schedules without bypassing validation.

The skill does not install the FreeFileSync executable, expose a cloud endpoint, or automatically grant access to files. Configure the local MCP server separately using the installation guide above. Copy or install only the `skills/freefilesync-mcp/` directory using your AI client's supported skill installation mechanism. See its [operational framework](skills/freefilesync-mcp/references/framework.md) for the versioned tool contract, lifecycle and decision rules.

The bundled skill has been structurally validated and checked against the server's tool contract; native FreeFileSync integration and real-host trigger/behavior evaluation remain independent checks.
