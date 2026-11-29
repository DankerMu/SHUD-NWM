# canonical-precip-copyback Specification

## Purpose
Define how canonical precipitation products and grid definitions are mirrored from the compute hosts' object store to
the copyback root that node-27 reads: an idempotent, fail-open mirror at the `convert` stage's terminal entry with a
chain-exit recovery, a scheduler-journal receipt whose per-tree entries separate planned from completed copies, and a
standalone backfill script. Retention prunes mirrored cycles and the precipitation PNG cache on one watermark, never
the grid.

## Requirements

### Requirement: The `convert` stage's terminal entry mirrors canonical precipitation products
When the forecast chain's `convert` stage reaches a terminal job state for `(source, cycle)` on a deployment that configures `NHMS_OBJECT_STORE_COPYBACK_ROOT`, the orchestrator SHALL mirror `canonical/<storage_source>/<cycle_token>/prcp_rate_or_amount/` and every `canonical/<storage_source>/grid/<grid_id>/` directory that exists under the source root (storage source `gfs`/`IFS` via `normalize_source_id`, cycle token `%Y%m%d%H`) from `OBJECT_STORE_ROOT` to `NHMS_OBJECT_STORE_COPYBACK_ROOT` under the same keyspace using the existing temp-tree + rollback copy pattern with its own rollback batch, never any sibling copyback batch.

The mirror is idempotent at **tree** granularity: a mirrored tree whose destination holds exactly the same file names with identical sizes is skipped without rewriting any file; any other state (missing file, extra file, size mismatch) replaces that whole tree atomically. Per-file skipping is not available because the reused copy helper rebuilds a temp tree and promotes it with a single `os.replace`.

The mirror MUST NOT fail, block, or roll back the `convert` stage for **any** reason ("block" here carries the sense it has always had in this requirement: the stage MUST proceed regardless of the mirror's outcome. It is a bound on control flow, not on wall time — see the **Known limit** on wall time recorded in this requirement) — missing source products, unsafe entry names, symlinks, tree/byte/depth limits, IO errors, or a failed rollback. Every such failure is swallowed and recorded in the mirror receipt under the top-level key `precip_mirror` as `{"status": "failed", ...}`, carrying `missing_path` when the cause is an absent source directory and `error`/`error_type` otherwise. On success the key records `{"status": "ok", "file_count": <files mirrored across all trees>, "trees": [...]}`; when every tree was skipped it records `{"status": "skipped", ...}`.

**Known limit — the mirror is bounded in size, not in time.** `_COPYBACK_MAX_FILES`, `_COPYBACK_MAX_DIRECTORIES`, `_COPYBACK_MAX_TOTAL_BYTES`, `_COPYBACK_MAX_FILE_BYTES` and `_COPYBACK_MAX_DEPTH` bound how much the mirror may copy; nothing bounds how long it may take, and the two swallows catch raised exceptions rather than elapsed time. On the compute hosts the copyback root is the NFS mount shared with node-27 while the journal and object-store roots are on the compute hosts' own storage, so a stalled mount blocks the hook. Binding the hook to `convert` moves that exposure from the tail of the chain to its head: what a stall now delays is not one cycle-status write but **every downstream stage of the cycle** — on the compute role's `forecast_state_save_qc` terminal contract that is `forcing`, `forecast`, `state_save_qc` (`stages_through` returns no `parse` for that terminal) — and the scheduler pass carrying them. Nothing is lost — the `pipeline_job` terminal status has already landed and the cycle is re-planned on a later pass — but the delay is chain-wide rather than write-local. Tracked as #2070, whose blast radius this requirement widens.

**Ordering (#2070).** Within `_after_cycle_stage_terminal` the mirror SHALL run only after that entry's persisted cycle-status write (`update_forecast_cycle_status` in the `succeeded`, `partially_failed` and failure-tail arms), and it SHALL still run when that write raises (the write's exception propagates unchanged after the mirror returns). A stalled mount therefore can no longer delay the `convert` entry's own cycle-status write; it still delays the stages that follow in the pass. The wall-time known limit above is **retained, not closed**: the copy is synchronous file IO under the copyback batch lock, and abandoning it mid-copy from a timer would leave a promoted-or-not tree whose rollback cannot run under the lock — a worse state than a slow one.

The `precip_mirror` payload MUST NOT claim work that did not happen, so each `trees[]` entry separates plan intent from outcome. `action` is the intent decided in the read-only plan phase and is always present: `copy` for a tree that needs replacing, `skip` for one whose destination already holds the same file names with identical sizes. `status` is the outcome and takes exactly five values: `skipped` (nothing to do), `pending` (a planned copy not yet promoted), `copied` (promoted, set only after the copy helper returned, with that tree's `file_count` **and** `byte_count` taken from the helper's returned counts rather than the plan-phase source stat, so the two numbers cannot describe different file sets), `rolled_back` (promoted and then undone by this step's own rollback, which returned cleanly), and `rollback_unknown` (promoted, this step's rollback raised, destination state unknown — the cycle MUST be re-mirrored before it is trusted).

A status MUST NOT be written at a point where the corresponding filesystem outcome is not knowable. Therefore, when this step's own rollback raises, **every** tree still at `copied` becomes `rollback_unknown`: the rollback helper collects per-entry errors and raises once at the end, so a tree it did undo is indistinguishable from one it did not, and even a tree whose own rollback raised may be absent from disk. The top-level `rollback_error`/`rollback_error_type` carry the cause. Trees never promoted stay `pending`. `file_count` is present on the `ok` record and on the `trees_already_mirrored` `skipped` record, and MUST be absent from a `failed` record (the same-root `copyback_root_matches_object_store_root` `skipped` record carries none either); the top-level `file_count` is summed after the copy phase, so every `copied` tree contributes the copy helper's own count, while a `skipped` tree contributes its plan-phase count — the only honest number available for it, because nothing was written. `trees` is absent when the failure happened during planning, before the list was attached to the record.

The legacy q_down call site was removed by #2068. `_copyback_canonical_precip` now has exactly one caller, the public `copyback_canonical_precip` entry point this requirement describes, and `PublishResult.lineage` no longer carries a `precip_mirror` key. The `pipeline_event` receipt is therefore the single outlet for this payload.

The mirror runs only when a copyback root is configured: when `NHMS_OBJECT_STORE_COPYBACK_ROOT` is unset no mirror is attempted and no `precip_mirror` receipt is emitted, and when the copyback root resolves to the same directory identity as `OBJECT_STORE_ROOT` the key records `{"status": "skipped", "reason": "copyback_root_matches_object_store_root"}`.

The mirror receipt is a `pipeline_event` on the forecast cycle, `event_type = "canonical_precip_mirror"`, `entity_id` the cycle id, `status_to` the payload's `status`, and `details` exactly `{"precip_mirror": <payload>}` (one level of nesting). The persisted journal record wraps the whole event under a `payload` key, so the receipt is read at `.payload.details.precip_mirror` on a record whose `.record_type` is `pipeline_event` — the event's own `details` nesting and the journal's envelope are two separate levels and both must be traversed.

This outlet sanitizes filesystem paths, so the payload MUST NOT rely on them. `_public_pipeline_event_payload` renders every key ending `_path`/`_root` and every scalar beginning `/` as `[local-path]`, which erases `root` and `missing_path` and would otherwise make "source `prcp_rate_or_amount` tree absent" and "`canonical/<storage_source>/grid/` absent" byte-identical — the two states Requirement 1 requires be distinguishable. The payload therefore ALSO carries `missing_object_key`, the **relative** object key of the absent directory (`canonical/<storage_source>/<cycle_token>/prcp_rate_or_amount`, `canonical/<storage_source>/grid`, or `canonical/<storage_source>/grid/<grid_id>/grid.json` when the grid directory exists but that one file does not), which has no leading `/` and survives sanitization. This is a deliberate payload addition, not a shape-preserving move: `missing_path` remains for the in-process return value and is expected to render as `[local-path]` in the persisted receipt. On the DB-free profile the repository is `FileOrchestrationJournalRepository`, so the event is appended to `<NHMS_SCHEDULER_JOURNAL_ROOT>/journal/<storage_source>/<cycle_token>.jsonl`, partitioned by the **normalized** source (`IFS`, not the `ifs` that `entity_id`'s cycle id carries) and rotated into `<cycle_token>.<n>.jsonl` segments. The payload key naming the cycle MUST be `cycle`, never `cycle_token`: the event passes through `redact_payload()`, whose sensitive-key regex substring-matches `token` and would blank the value.

`_after_cycle_stage_terminal` may run more than once for one cycle's `convert` stage — a retried attempt after a `convert` failure, or a later pass resuming the same job through `resume_cycle_stage` — so a cycle MAY carry more than one `canonical_precip_mirror` receipt. The contract is therefore that at least one receipt records the mirror's outcome; a later duplicate MAY record `skipped`, because the mirror is idempotent.

The producer derives its identity without a database: `storage_source` is the orchestration context's already-normalized `source_id`, and `cycle_token` is `format_cycle_time(context.cycle_time)`. Neither MAY be recovered from `context.cycle_id`, which lowercases the source and so loses the `IFS`/`ERA5` spelling that the `canonical/<storage_source>/` directory name requires.

The mirror MUST NOT inherit the two gates that guard the sibling run-tree copyback at the same seam, because neither is a property of precipitation products: it MUST run even when the cycle has no active basins (the run-tree copyback early-returns on an empty `run_ids`, but precipitation is a source/cycle-level product), and it MUST run on **every** entry into the terminal-stage hook for the `convert` stage except `reconcile_unverified`, which returns before it — `succeeded` and the failure tail alike. (`partially_failed` is unreachable for `convert`: the hook's partial arm needs an `ArrayAggregation`, and `chain_stage_execution.py` computes one only for `stage.is_array`, which `convert` is not. The "no `succeeded` gate" rule is therefore carried by the failure tail — `failed` (including the `SLURM_JOB_TIMEOUT` poll-timeout arm), `cancelled`, `reservation_lost`, `permanently_failed` — not by `partially_failed`.) The gate is the stage alone: it MUST NOT read `config.terminal_stage`. That predicate encodes the run-tree copyback's chain-terminal semantics, which say nothing about a `convert` product, and it is not the profile fence — `NHMS_OBJECT_STORE_COPYBACK_ROOT` is (the display profile forbids that variable outright, `apps/api/runtime_mode.py`, and the mirror early-returns when it is unset). A terminal entry for any other stage — `forcing`, `forecast`, `parse`, `state_save_qc`, `publish` — MUST NOT mirror; `_stage_should_copyback_run_trees` keeps its own `state_save_qc` + `forecast_state_save_qc` predicate unchanged.

Binding the mirror to `convert` closes the residual **reachability** gap by construction, because `convert` is the stage that **writes** the products (`workers/canonical_converter/converter.py`). Reachability only: the next paragraph states what the mirror does and does not say about product *completeness*. One control-flow shape that never reaches this hook is a `submission_failed` minted in the submit arm (`chain_stage_execution.py` returns from `_record_submission_failure` before the hook call site), or a chain that dies earlier still; there `sbatch` was never accepted, so there is nothing to mirror — no accepted `convert` submission means no `prcp_rate_or_amount` tree under `OBJECT_STORE_ROOT`. Within a pass that runs `convert`, "products exist ⇔ `convert` terminal reached ⇔ hook called" therefore holds — in the weak sense of *exist*, never *complete*. Two shapes fall outside that qualifier, and both are closed by the **chain-exit recovery** below (#2076). (i) A pass entered with `context.restart_stage` downstream of `convert` (`DOWNSTREAM_RESTART_STAGES` in `scheduler_state_types.py`, minted by the scheduler's restart decision) skips `convert` entirely at `_run_cycle_chain`'s `stage_index < start_stage_index` guard, so it reaches no `convert` terminal. (ii) A mirror that recorded `failed` gets no retry from the hook itself.

**Chain-exit recovery (#2076).** On every exit from `_run_cycle_chain` — normal return or raised exception — the orchestrator SHALL run the mirror once more for the cycle when a copyback root is configured, `canonical/<storage_source>/<cycle_token>/prcp_rate_or_amount/` exists as a directory (not a symlink) under the local object-store root, and either (a) the pass's restart index skipped the `convert` stage, or (b) the mirror already ran in this invocation and its last recorded outcome was `failed` (the outcome is recorded before the receipt write, so a failed receipt write does not hide it). It SHALL NOT run when the hook already ran in this invocation with a non-`failed` outcome, when the pass did reach `convert` but the hook never ran (a `convert` that is not yet terminal, or `submission_failed`), or when the local tree is absent (a retention-pruned cycle emits no receipt). The recovery is the same idempotent, fail-open mirror: it never changes the pass's result, never raises, and a raised chain exception propagates unchanged after it. Its receipt is the same `canonical_precip_mirror` event with the same `details` shape; only `message` differs ("Canonical precipitation mirror recovered at chain exit."), so an operator can tell the two triggers apart. The recovery piggy-backs on passes the scheduler already runs for the cycle and adds no per-pass scan of the discovery window; a cycle that receives no further pass after a failed mirror (chain complete, retry exhausted) still relies on the Requirement 2 backfill script. The determination behind this (#2076): before this change no automatic path re-entered the hook for such a cycle except a full-chain pass, which for an already-converted cycle arises on two paths — the raw-manifest-missing repair's `restart_stage = None` re-plan (`scheduler_state_failure.py`), and a cohort in which no basin carries a restart stage (`_restart_stage_from_basins` in `chain_runtime_utils.py`), which runs the full chain and re-enters through `resume_cycle_stage`; neither is routine for an already-converted cycle, and the receipt `docs/runbooks/receipts/2026-09-06-precip-copyback-backfill.md` (taken on the retired node-22 host) §6.1 observed exactly one receipt per source hours after `convert`, consistent with no routine re-entry. Wall-time exposure: a downstream-restart pass now performs one mirror plan (listing/stat of both trees, bytes rewritten only on mismatch) at its chain exit, after that pass's cycle-status writes — the same coverage the pre-#2069 `state_save_qc` binding carried, and bound by the same Known limit. When the copyback tree already matches, such a pass still acquires the copyback batch lock once, lists both trees once and appends one `skipped` (`trees_already_mirrored`) receipt; this is accepted because the predicate MUST NOT read the copyback root or the journal, and downstream-restart passes for one cycle are bounded by the scheduler's retry policy rather than by the discovery window. The local-tree check MUST refuse a symlink at any path component, matching the publisher's own source-tree walk, and a check that raises counts as absent. The #2070 disposition: the ordering defect is closed by the paragraph above; the absence of a wall-time bound remains an accepted known limit; `convert`'s stage timing still includes the mirror's wall time. A `submit_result_ambiguous` is **not** a third residual here, despite being one for the forecast cohort: the submit arm mints it only inside a branch guarded by `is_forecast_cohort_stage(stage)` (`chain_stage_execution.py`), and `convert` is not in `_FORECAST_STAGE_ALIASES`, so that status is unreachable for this stage and no `convert` `sbatch` can be left running behind an ambiguous submit. Besides the chain-exit recovery, a later full-chain re-plan still carries the already-terminal `convert` job back into this hook through `resume_cycle_stage` (`chain_stage_execution.py` skips the poll and, `convert` being non-array, the aggregation branch), and the backfill script of Requirement 2 remains the manual path. In particular, a cycle whose `state_save_qc` never submits successfully on any pass — the hydro terminal stage failing — MUST still carry its precipitation mirror, because the two lifecycles are unrelated. The mirror is also fail-open where the run-tree sibling is fail-closed: a `RunTreeCopybackError` aborts the stage, whereas any mirror failure is swallowed into the receipt. The swallow MUST cover the receipt write itself — `insert_pipeline_event` can raise `FileOrchestrationJournalError`, which is a sibling of `OrchestratorError` rather than a subclass, so a journal fault MUST NOT abort the `convert` stage either.

The mirror describes bytes, not completeness, and on `convert`'s failure tail the two diverge. `convert` writes each forecast lead individually into its final object key (`workers/canonical_converter/converter.py`), with no directory-level atomicity, so a job that dies partway leaves a partial `prcp_rate_or_amount` tree. Worse, the orchestrator never issues a `scancel` of its own on any failure-tail path (the sole `cancel_job` call site under `services/orchestrator/` is the operator entry point in `chain_forecast_control.py`), so an orchestrator-terminal is not a compute-terminal. The sharp case is a poll timeout, which is **not** a distinct status — `timeout` is an event type, never a member of `TERMINAL_JOB_STATUSES` — but a `failed` carrying `error_code == "SLURM_JOB_TIMEOUT"`, minted by `record_cycle_stage_poll_timeout` in `chain_stage_execution.py` while the gateway still reports the job running. There the `sbatch` MAY be writing the very tree the mirror is copying. The other arms differ in mechanism, and not all of them even leave a partial tree: `cancelled` is observed from the gateway, so Slurm already stopped the job and the tree is frozen-incomplete rather than mid-write; `reservation_lost` is minted only on a *confirmed* accounting absence (`reconcile.py`), meaning the `sbatch` never took, so there is nothing written to mirror at all. This is the reason the "no `succeeded` gate" rule above is safe to state, and it MUST NOT be read as a claim that failure-tail products are whole: `ok` means the destination matched the source **at copy time**, never that `convert` succeeded or that the lead set is complete. Completeness is visible only as the receipt's per-tree `file_count`/`byte_count`, and the receipt lives in the scheduler journal on storage private to the compute hosts, so a display-side reader cannot see it and the mirrored tree carries no completeness marker of its own. Two consequences follow. A partial mirror is self-healing at tree granularity but not within the pass: a later full-chain re-plan re-enters this hook through `resume_cycle_stage`, and a later downstream-restart pass runs the chain-exit recovery; either replaces the whole tree whenever any file name or size differs, and it does so only while the cycle is still inside the scheduler's discovery window. And whether a reader may fall back past an incomplete but more recent mirrored cycle is **not** decided here — it is the window resolver's contract in `precipitation-raster-overlay`, which today selects on mirror presence alone. Narrowing this gate to `succeeded` is NOT the remedy: it would contradict the failure-tail rule above, and a tree holding 50 of 56 leads still serves every early-lead window correctly.

The `<grid_id>` segment MUST NOT be derived by importing `workers/canonical_converter/converter.py`; the mirror and the backfill script each discover it by listing `canonical/<storage_source>/grid/*/` on the source root and mirroring each grid directory found. Discovery is directories-only, as `grid/*/` states: an entry under `canonical/<storage_source>/grid/` that is not a directory is not a tree to mirror and is ignored whatever its name, so it MUST NOT fail the mirror; a symlinked entry is still refused, and a *directory* whose name fails the safe-id rule is still refused by name. When `prcp_rate_or_amount` exists but no `grid.json` does, the status is `failed` with the absent grid path in `missing_path`. `missing_path` is used only where the path it names is genuinely absent: a `canonical/<storage_source>/grid/` that exists and lists successfully but holds no `<grid_id>` directory is reported with `error`/`error_type` instead, because the absent-`grid/` case emits that same path value and the two states would otherwise be indistinguishable in the receipt — and because `missing_path` and `error`/`error_type` are mutually exclusive, the cause would be dropped entirely.

#### Scenario: Successful mirror
- **WHEN** the `convert` stage reaches its terminal entry for `gfs` cycle `2026090212` and the source root holds 56 `.nc` files plus one `grid.json`
- **THEN** the copyback root contains the same 56 files and `grid.json` with identical bytes
- **AND** the receipt records `precip_mirror.status == "ok"` with `file_count == 57` (both trees counted)

#### Scenario: A failure tail mirrors the truncated tree and says so only through `file_count`
- **WHEN** the `convert` stage reaches a failure-tail terminal (for example a poll timeout, which mints `failed` without cancelling the Slurm job) while the source tree holds only the leads written so far
- **THEN** the copyback root holds exactly those leads and no others
- **AND** the receipt records `precip_mirror.status == "ok"` — the copy itself succeeded — with a `file_count` equal to the truncated count, which is what distinguishes this from a complete cycle

#### Scenario: Idempotent re-run
- **WHEN** the mirror runs again for a cycle whose every mirrored tree already holds the same file names with identical sizes
- **THEN** no file is rewritten (mtimes unchanged) and the receipt records `precip_mirror.status == "skipped"`

#### Scenario: Partially mirrored tree is replaced whole
- **WHEN** the destination `prcp_rate_or_amount` tree is missing one `.nc` file or holds one of a different size
- **THEN** that whole tree is replaced atomically and the receipt records `precip_mirror.status == "ok"`
- **AND** the grid tree, being unchanged, is still skipped

#### Scenario: Missing source does not block the `convert` stage
- **WHEN** the source `prcp_rate_or_amount` directory is absent
- **THEN** the `convert` stage still completes
- **AND** the receipt records `precip_mirror.status == "failed"` naming the absent path in `missing_path`

#### Scenario: Mirror failure other than a missing source does not block the `convert` stage
- **WHEN** the source tree is unsafe or unreadable — a symlinked entry, an entry over `_COPYBACK_MAX_FILE_BYTES`, or an `OSError` raised mid-copy
- **THEN** the `convert` stage still completes
- **AND** the receipt records `precip_mirror.status == "failed"` with `error` and `error_type`, and — when the record carries no `rollback_error` — no temp tree is left under the copyback root
- **AND** the record carries no `file_count`, and no tree reports `copied` unless the destination holds the source bytes

#### Scenario: A tree promoted before the batch failed is reported as rolled back
- **WHEN** the first mirrored tree has been promoted and a later tree's copy fails, so this step's own rollback runs
- **THEN** the promoted tree is removed (or restored byte-for-byte to the content the destination held before the run) and its `trees[]` entry reports `"action": "copy"` with `"status": "rolled_back"`, while a tree never attempted stays `"pending"`
- **AND** the `convert` stage still completes and the cycle's copyback products are untouched

#### Scenario: A rollback that itself raised reports an unknown destination state, never `copied`
- **WHEN** this step's own rollback runs and raises — the promoted tree was replaced by a symlink, or a restore failed between its `rmtree` and its `os.replace`, or one entry of a multi-tree batch failed while another was undone successfully
- **THEN** no tree reports `copied`: every tree that had been promoted reports `"status": "rollback_unknown"`, including any the rollback did undo and whose destination is therefore absent, while a tree never attempted stays `"pending"`
- **AND** the receipt carries the top-level `rollback_error`/`rollback_error_type`, and a `.copyback-backup.<hex>` (or other `.copyback-*`) residue MAY be left under the copyback root — a restore that fails after its `rmtree` provably leaves one
- **AND** the `convert` stage still completes and the cycle's copyback products are untouched

#### Scenario: A non-directory beside the grid directories is ignored
- **WHEN** `canonical/<storage_source>/grid/` holds a plain file next to the `<grid_id>` directories, with a name the safe-id rule accepts or rejects
- **THEN** that entry is not mirrored and does not become a tree, and the receipt records `precip_mirror.status == "ok"` with the `prcp_rate_or_amount` and `<grid_id>` trees mirrored as usual
- **AND** a *directory* under `canonical/<storage_source>/grid/` whose name the safe-id rule rejects is still `failed` with `error_type == "SafeFilesystemError"` naming the unsafe entry

#### Scenario: A grid directory with no grid found reports the cause, not a missing path
- **WHEN** `canonical/<storage_source>/grid/` exists and lists successfully but holds no `<grid_id>` directory
- **THEN** the receipt records `precip_mirror.status == "failed"` with `error`/`error_type` and no `missing_path`, so it is distinguishable from an absent `canonical/<storage_source>/grid/`, which does record `missing_path`

#### Scenario: A tree's counts describe the copy phase, not the plan phase
- **WHEN** the converter writes one more lead into the source `prcp_rate_or_amount` tree between the read-only plan phase and the copy
- **THEN** that tree's `file_count` and `byte_count`, and the top-level `file_count`, all describe the file set the copy helper mirrored — which is what the copyback root then holds — never the smaller plan-phase measurement

#### Scenario: Only the `convert` stage triggers the mirror
- **WHEN** the `forcing`, `forecast`, `parse`, `state_save_qc`, or `publish` stage reaches a terminal entry with a copyback root configured
- **THEN** no mirror is attempted and no `canonical_precip_mirror` receipt is emitted for that entry
- **AND** a `convert` terminal entry still mirrors on a deployment whose `config.terminal_stage` is unset or is not `forecast_state_save_qc`

#### Scenario: A cycle whose hydro terminal stage never submits still carries its mirror
- **WHEN** `convert` completes for a cycle and every later `state_save_qc` submission on every pass fails, so the cycle ends `submission_failed`
- **THEN** the cycle still holds at least one `canonical_precip_mirror` receipt recording `status == "ok"` and the mirrored trees are present under the copyback root

#### Scenario: A downstream-restart pass mirrors the cycle at chain exit
- **WHEN** a pass enters `_run_cycle_chain` with `restart_stage == "forecast"` for a cycle whose local `prcp_rate_or_amount` tree exists and whose copyback root lacks it
- **THEN** `convert` is not submitted or resumed, and after the pass's stages the copyback root holds the tree
- **AND** exactly one `canonical_precip_mirror` receipt is appended, with message "Canonical precipitation mirror recovered at chain exit."

#### Scenario: A failed mirror is healed by a later downstream-restart pass
- **WHEN** the `convert` terminal mirror records `failed` (its chain-exit retry in the same pass also fails), and a later pass for the same cycle enters with a downstream `restart_stage` after the fault clears
- **THEN** that later pass's chain-exit recovery leaves the copyback tree identical to the source and records a non-`failed` receipt

#### Scenario: The recovery does not run when there is nothing to recover
- **WHEN** the hook already recorded `ok` or `skipped` in this invocation, or the pass reached `convert` without a terminal entry, or the local `prcp_rate_or_amount` tree is absent, or no copyback root is configured
- **THEN** no chain-exit recovery runs and no extra receipt is appended

#### Scenario: The recovery is fail-open
- **WHEN** the chain-exit recovery's mirror or its receipt write raises
- **THEN** `_run_cycle_chain` returns the same result it would have returned without the recovery, and an exception already propagating from the chain propagates unchanged

#### Scenario: The mirror runs after the entry's cycle-status write
- **WHEN** `convert` reaches a terminal entry (`succeeded` or a failure-tail status) with a copyback root configured
- **THEN** that entry's `update_forecast_cycle_status` call is recorded before the mirror starts
- **AND** if that status write raises, the mirror still runs and the write's exception is what the caller sees

#### Scenario: Copyback root not configured
- **WHEN** `NHMS_OBJECT_STORE_COPYBACK_ROOT` is unset
- **THEN** no mirror is attempted and no `precip_mirror` receipt is emitted

### Requirement: One-shot backfill mirrors retained cycles without touching the environment
A script `scripts/canonical_precip_copyback_backfill.py` SHALL mirror every `canonical/<storage_source>/<cycle_token>/prcp_rate_or_amount/` directory present under `--source-root` and each source's `canonical/<storage_source>/grid/*/grid.json` using only the standard library plus one named in-tree exception (it MUST NOT import `services`, `workers`, or any third-party module, and of `packages` it MAY import only `packages.common.copyback_guard` and that module's own transitive closure, which is the standard library plus `packages.common.safe_fs` — the keyspace rule is still not shared with the publisher; the script copies the on-disk directory names verbatim and never normalizes a source id. The exception exists because #2035 makes this script share the publisher's copyback batch mutex, and a mutex is identified by the path constant that names its lock file: re-declaring that constant here rather than importing it is the classic way two writers end up flocking different files. The property the original ban protected — the frozen checkout of the compute hosts never needs an environment built — is preserved, and is now enforced by a transitive-closure assertion rather than by a blanket ban), runnable on the compute control host **from the repo root** as `cd /scratch/frd_muziyao/NWM && /scratch/frd_muziyao/NWM/.venv/bin/python -m scripts.canonical_precip_copyback_backfill --source-root <root> --copyback-root <root>` (the `cd` is mandatory: from any other cwd the launch fails with `ModuleNotFoundError` and exit `1` — the same code as clause "completed but something failed", told apart only by the absent JSON summary); it MUST print a JSON summary (per cycle: copied/skipped/failed) to stdout. It writes by default and only `--dry-run` suppresses writes — the inverse of `services/tile_publisher/forcing_copyback_backfill.py`, because the operation in this change's tasks (run on the retired node-22 host, 2026-09-06) invoked it without a flag. Exit code: `0` when the run completes with no failure, `1` when the run completes but any cycle or grid reports `failed > 0` (the summary is still printed), `2` for unusable arguments or roots. A `canonical/` directory that exists under `--source-root` but is unreadable, is not a directory, or is a symlink IS an unusable root and exits `2` (the summary, carrying `root_error`, is still printed) — not `1`, because no cycle or grid entry exists for clause 1's predicate to be true of. An **absent** `canonical/` is not an error at all: there is nothing to mirror and the run exits `0`. Per file it skips a destination of identical size and otherwise copies through a temp name plus `os.replace`.

The script MUST NOT follow a symlinked tree **root**: `canonical/`, `canonical/<storage_source>/grid/` and `canonical/<storage_source>/<cycle_token>/prcp_rate_or_amount/` are built as paths and are therefore `lstat`ed before being descended into, so a symlink there is recorded as a failure ("refusing to mirror a symlinked directory") rather than deep-copied out of `--source-root` into the shared copyback root. That refusal is one of three distinct rules and the spec claims no more than each enforces: (a) the three built tree roots above are `lstat`-rejected; (b) entries *inside* a tree are rejected as failures by the per-entry `S_ISLNK` check; (c) the directory names the script *discovers* by listing — `<storage_source>`, `<cycle_token>` and `<grid_id>` — are filtered by `entry.is_dir(follow_symlinks=False)`, so a symlink there is silently **skipped** and never appears in the summary at all. Destination-side path *components* under `--copyback-root` are NOT checked and ARE followed: the script `mkdir -p`s into the destination with no `lstat` or `O_NOFOLLOW` walk. That is a deliberate, recorded gap relative to the publisher (which walks its destination with an `O_NOFOLLOW` fd-walk plus a root component check, a rule a stdlib `lstat`-then-`mkdir` walk cannot match without a race) and not a privilege boundary, because `--copyback-root` is operator-supplied and anyone who can plant such a link already has write access to it. The per-file *leaf* is outside that gap and MUST stay so: the temp name `.<name>.backfill.<pid>.tmp` is opened `O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW`, so a symlink planted at it is refused and counted `failed` rather than followed out of the root (which would overwrite and widen an arbitrary outside file while still reporting the copy as `copied`), and a regular file already present at this run's own temp name is likewise refused, counted `failed` and unlinked. A temp left by a crashed run under a *different* pid does not collide with this run's temp name: it is neither refused nor swept, and the run reports it nowhere. A destination component that already exists under a name that is not a directory — a dangling symlink is enough, since the `exists()` probe follows it and reports absence — is likewise re-raised and recorded, never written through. Every directory the script creates under `--copyback-root` MUST be left group/world readable (`0o755`) and every file it promotes there MUST be left group/world readable (`0o644`), both applied with an explicit `chmod`/`fchmod` because `mkdir` and `O_CREAT` alike mask their mode argument with the process umask and `shutil.copyfile` does not carry permissions over, because the compute role writes as one account and node-27 reads the same NFS as another; directories the script did not create and files it did not write — an identical-size destination is skipped — are left alone with the mode they already had.

> Supersession（原文保留、追加指针）：上段「Every directory the script creates … `0o755`」记录的是出厂形状；change `fix-canonical-mirror-prune-permissions`（#2100）之后，backfill 脚本与 publisher 的 canonical 降水镜像车道对 `canonical/<storage_source>/<cycle>/` 及其拷贝树显式写 `0o2775`（共享组 + setgid），文件仍 `0o644`；`runs/`、`forcing/` 车道保持 `0o755`；publisher 经 traversal helper 创建的上层目录仍落 `0o755`，backfill 只让 `canonical/` 保持 `0o755`、其下各级写 `0o2775`，`canonical/<storage_source>/` 与 `grid/` 由存量 sweep 收敛到 `2775`。当前权威：`openspec/specs/filesystem-permission-determinism/spec.md` 与 `openspec/changes/fix-canonical-mirror-prune-permissions/specs/`。

#### Scenario: Backfill summary
- **WHEN** the script runs against a source root with two sources and N cycles each
- **THEN** it exits 0 and prints a JSON summary listing every cycle with `copied`, `skipped`, and `failed` counts

#### Scenario: Dry run
- **WHEN** `--dry-run` is passed
- **THEN** no file and no directory is created under the copyback root and the summary reports the planned copies

#### Scenario: Failed cycle is signalled by the exit code
- **WHEN** one cycle cannot be mirrored (its source directory is unreadable) while others succeed
- **THEN** the summary is still printed with that cycle's `failed` count non-zero and the process exits 1

#### Scenario: A symlinked tree root is refused, not followed
- **WHEN** `canonical/`, `canonical/<storage_source>/grid/` or `canonical/<storage_source>/<cycle_token>/prcp_rate_or_amount/` is a symlink to a directory outside `--source-root`
- **THEN** the run exits non-zero (2 for `canonical/`, 1 for the other two), the summary reports the refusal with `failed > 0`, and no file from outside `--source-root` exists under `--copyback-root`

#### Scenario: Created directories and promoted files stay readable under a restrictive umask
- **WHEN** the script runs with a process umask of `0o077`
- **THEN** every directory it created under `--copyback-root`, intermediates included, is group/world readable and traversable
- **AND** every file it promoted there is group/world readable (`0o644`), so the reading account can open the products and not merely traverse to them
- **AND** a destination file the script did not write — skipped because its size already matches — keeps the mode it already had

#### Scenario: A partially created directory chain is still readable
- **WHEN** the `mkdir` of the leaf destination directory fails under a process umask of `0o077` after its ancestors have been created
- **THEN** those ancestors are already group/world readable in that same run (a single `mkdir(parents=True)` followed by a trailing `chmod` loop leaves them at the umask, because the loop is never reached)
- **AND** they are still group/world readable after a later clean rerun, which no longer counts them as newly created

#### Scenario: A dangling symlink at a precipitation tree root is refused, not read as "no products"
- **WHEN** `canonical/<storage_source>/<cycle_token>/prcp_rate_or_amount` is a symlink whose target does not exist
- **THEN** that cycle reports `status == "failed"` with the refusal message and the run exits 1 — never `status == "no_precip_products"` with exit 0

#### Scenario: A symlinked discovered directory name is skipped, not followed
- **WHEN** one of the directory names the script discovers by listing — `<storage_source>`, `<cycle_token>` or `<grid_id>` — is a symlink to a directory outside `--source-root`
- **THEN** that name is silently skipped: it appears in no cycle or grid entry of the summary, the run's `failed` total is unchanged, and no file from outside `--source-root` exists under `--copyback-root`

#### Scenario: A symlink planted at the per-file temp name is refused
- **WHEN** `.<name>.backfill.<pid>.tmp` in a destination directory is a symlink to a file outside `--copyback-root`
- **THEN** that file is recorded `failed` and not `copied`, the outside file keeps its bytes and its mode, and no symlink is promoted into the mirror

#### Scenario: Unusable canonical root exits 2 while an absent one exits 0
- **WHEN** `canonical/` under `--source-root` is a regular file or is unreadable
- **THEN** the summary is printed with `root_error` and the process exits 2
- **AND** when `canonical/` is simply absent the run exits 0 with empty `cycles` and `grids`

#### Scenario: Standard library only apart from the named copyback-guard import
- **WHEN** the script's imports are inspected, or it is run as `python -m scripts.canonical_precip_copyback_backfill` in a subprocess
- **THEN** it imports no `services`, no `workers`, and no third-party module, and the only `packages` import is `packages.common.copyback_guard`
- **AND** that module's own transitive import closure is the standard library plus `packages.common.safe_fs`, so the frozen checkout of the compute hosts still needs no environment built
- **AND** it runs to completion

### Requirement: Canonical mirror is pruned with the raw retention watermark
`scripts/node27_raw_retention.py` SHALL include `canonical/<storage_source>/<cycle_token>` directories in its retention targets using the same cutoff it applies to `raw/<source>/<cycle_token>` (`display_watermark − retention_days`, anchor unchanged), and MUST never delete `canonical/<storage_source>/grid/`. Because the script's configured sources are lower-case (`gfs`, `ifs`) while canonical directories carry the storage spelling (`gfs`, `IFS`), the canonical target path MUST be derived with `packages/common/source_identity.py::normalize_source_id`, not by reusing the raw source token verbatim.

#### Scenario: Old canonical cycle pruned
- **WHEN** a canonical cycle directory is older than the retention cutoff
- **THEN** it is listed in the retention targets and removed in the same run as the corresponding raw cycle

#### Scenario: Configured source `ifs` prunes the upper-case canonical directory
- **WHEN** the configured sources are `gfs, ifs` and both `raw/ifs/2026083012` and `canonical/IFS/2026083012` are older than the cutoff
- **THEN** the targets include `canonical/IFS/2026083012`
- **AND** no target path `canonical/ifs/...` is produced

#### Scenario: Grid definitions are preserved
- **WHEN** retention runs
- **THEN** `canonical/<storage_source>/grid/**` is never a target regardless of age

### Requirement: Precipitation PNG file cache is pruned on the mirror watermark
node-27 SHALL prune `NHMS_MVT_FILE_CACHE_DIR/precip/<storage_source>/<cycle_token>` in the same retention run and on the same cutoff that prunes `canonical/<storage_source>/<cycle_token>`, so a cycle whose mirror is gone cannot keep being served from rendered PNGs. The `<storage_source>/<cycle_token>` pair is byte-identical between the two trees, so the prune is a name-for-name mapping and needs no separate policy. The resulting cache inventory is bounded by `2 sources × 57 distinct (valid_time, palette_version) pairs per cycle × kept cycles`; a valid time MAY hold more than one PNG (one per `<slice_digest>`, see `precipitation-raster-overlay`) when a later-arriving intermediate cycle changed its resolved slice set, until the cycle directory itself is pruned.

#### Scenario: Pruned cycle stops serving cached PNGs
- **WHEN** the mirror directory `canonical/IFS/2026083012` is pruned and a PNG for that cycle was previously rendered and cached
- **THEN** the retention run also removes `NHMS_MVT_FILE_CACHE_DIR/precip/IFS/2026083012`
- **AND** a subsequent `GET /api/v1/precip/ifs/2026-08-30T12:00:00Z/<valid_time>.png` returns HTTP 404 `PRECIP_CYCLE_NOT_MIRRORED`, not a cache hit

#### Scenario: Cache inventory stays bounded
- **WHEN** retention has run and `K` cycles remain mirrored per source
- **THEN** `NHMS_MVT_FILE_CACHE_DIR/precip/**` holds at most `2 × 57 × K` distinct `(valid_time, palette_version)` pairs (a pair MAY carry more than one `<slice_digest>` file until its cycle directory is pruned), and no directory exists under it whose `<storage_source>/<cycle_token>` has no counterpart under `canonical/`
- **AND** the node-27 deployment receipt records the measured file count and `df -h` for the cache filesystem

#### Scenario: A kept cycle that borrowed from a pruned cycle degrades through the index
- **WHEN** a kept cycle's lead 0–21h windows borrowed slices from a cycle that has since been pruned
- **THEN** the index for the kept cycle stops listing those valid times (the resolver is evaluated against the mirror as it exists now), so the frontend hides the overlay for them by the existing index rule
- **AND** a direct PNG request for such a valid time is answered from the resolver first: it either resolves a different slice set (a different `<slice_digest>`, so the old file is not hit and a re-render or 404 follows) or raises `PrecipWindowIncomplete` (404); the old-digest file stays on disk unreferenced until the cycle directory it belongs to is pruned

### Requirement: Mirror keep watermark covers every selectable cycle
The precipitation mirror keep set SHALL cover every cycle that `GET /api/v1/layers/discharge/cycles` can return for either source, plus the earlier cycles that the oldest listed cycle's lead-0 window borrows from — that is, `oldest_listed_cycle − 24h ≥ display_watermark − retention_days` MUST hold for both sources. The node-27 deployment receipt MUST record both sides of that inequality. If it does not hold, `retention_days` MUST be raised (deviation recorded in the receipt) rather than leaving the cycle selector offering cycles whose precipitation cannot be rendered.

#### Scenario: Receipt proves the coverage inequality
- **WHEN** the node-27 deployment receipt is produced
- **THEN** it lists, per source, the oldest cycle returned by the cycles endpoint, the retention cutoff `display_watermark − retention_days`, and the evaluated inequality `oldest_listed_cycle − 24h ≥ cutoff`

#### Scenario: Coverage violation is fixed by retention, not hidden
- **WHEN** the oldest listed cycle minus 24h falls before the retention cutoff
- **THEN** `retention_days` is raised so the inequality holds again, and the deviation is recorded in the receipt
- **AND** the frontend behaviour in the interim is the `PRECIP_CYCLE_NOT_MIRRORED` notice required by `precipitation-raster-overlay`, never a silent empty map
