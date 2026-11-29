# scheduler-pass-timing-instrumentation Specification

## Purpose
Every production scheduler pass of the compute role emits durable, structured timing evidence separating python-side planning cost from Slurm queue/compute wait, at pass / stage / candidate layers, so downstream optimisation decisions and long-term regression detection can rest on data rather than intuition.

## Requirements

### Requirement: Pass-layer timing is always emitted

The scheduler SHALL emit a pass-layer timing record for every `run_once` invocation regardless of `NHMS_SCHEDULER_TIMING_LEVEL`.

The record SHALL include: `schema_version` (fixed string `"nhms.scheduler_pass_timing.v1"`), `pass_id`, `pass_started_at` (UTC ISO 8601), `pass_finished_at` (UTC ISO 8601), `status` (mirroring `SchedulerPassResult.status`), `total_wall_ms` (from `time.monotonic()` deltas), `total_cpu_ms` (from `time.process_time()` deltas at pass boundary), `python_time_ms`, `slurm_wait_ms`.

The `SchedulerPassTiming` object SHALL be constructed as the **first statement** of `run_once` — before `root_preflight`, before `db_free_runtime_preflight`, before `NHMS_SCHEDULER_TIMING_LEVEL` validation, before every other side effect — so `timing.pass` is always populated even for the earliest-exit branches.

The invariant `python_time_ms + slurm_wait_ms == total_wall_ms` (± 5 ms tolerance for measurement noise) SHALL hold.

The `slurm_wait_ms` value SHALL be the **union of intervals** of every direct-measured Slurm wait span within the pass (the gateway submit and terminal-poll spans of every stage plus the `restart_reconcile` `sacct`-poll span), so the invariant remains correct whether stages execute serially or concurrently (`NHMS_SCHEDULER_CONCURRENT_SUBMIT_BOUND > 1`).

#### Scenario: Successful pass emits pass-layer timing

- **WHEN** a production `run_once` completes with `status="submitted"`
- **THEN** the pass evidence JSON contains a `timing.pass` object with all required fields including `schema_version="nhms.scheduler_pass_timing.v1"` and `total_cpu_ms >= 0`
- **AND** `python_time_ms + slurm_wait_ms` equals `total_wall_ms` within ±5 ms
- **AND** a single-line JSON record with `level="pass"` and `phase="finished"` is written to stdout with the same `schema_version` field.

#### Scenario: Every `SchedulerPassResult.status` value populates `timing.pass`

- **WHEN** `run_once` returns any of the enumerated `SchedulerPassResult.status` values — `submitted`, `preflight_blocked`, `lock_contended`, `lease_lost`, `resource_limit_blocked`, `slurm_status_synced`, `slurm_status_sync_failed`, `restart_reconciled`, `restart_reconcile_unknown`, `planned`, or any blocked-pass derivative status enumerated by `SchedulerPassResult`
- **THEN** the pass evidence JSON contains a `timing.pass` object with all required fields including `status` equal to the returned `SchedulerPassResult.status`
- **AND** the invariant `python_time_ms + slurm_wait_ms == total_wall_ms` (± 5 ms) holds for that status
- **AND** for statuses in which no Slurm dispatch occurred (`preflight_blocked`, `lock_contended`, `lease_lost`, `resource_limit_blocked`, `planned`, and blocked-pass derivatives) `slurm_wait_ms` is `0`.

#### Scenario: Blocked pass still emits pass-layer timing

- **WHEN** a pass returns early with `status="preflight_blocked"` or `status="lock_contended"`
- **THEN** the evidence JSON still contains a `timing.pass` object
- **AND** `slurm_wait_ms` is `0` because no Slurm dispatch occurred
- **AND** `python_time_ms` equals `total_wall_ms` within ±5 ms.

#### Scenario: Very-early preflight exit still emits `timing.pass`

- **WHEN** `run_once` short-circuits at `root_preflight` (before `db_free_runtime_preflight`, before any `NHMS_SCHEDULER_TIMING_LEVEL` handling)
- **THEN** the evidence JSON still contains a `timing.pass` object
- **AND** `total_wall_ms` is the small (typically <1 ms) time consumed by `root_preflight`
- **AND** `python_time_ms` equals `total_wall_ms` within ±5 ms and `slurm_wait_ms` is `0`.

### Requirement: Stage-layer timing is emitted at `NHMS_SCHEDULER_TIMING_LEVEL` ≥ `stage`

At level `stage` or `candidate`, the scheduler SHALL emit one stage-layer record per (source_id, cycle_id, stage_name) tuple executed within the pass. The `stage_name` domain is exactly the five entries of `services/orchestrator/chain_forecast_execution.py::_CANONICAL_TIMING_STAGES`: `convert`, `forcing`, `forecast`, `parse`, `state_save_qc` (the names `chain_repository_state.py::_FORECAST_STAGE_ORDER` also lists); `publish` opens no stage span. A chain cut by a terminal stage emits a record only for the stages it runs: with `forecast_state_save_qc`, the production setting of the compute role, those are `convert`, `forcing`, `forecast` and `state_save_qc`.

Each stage record SHALL include: `source_id`, `cycle_id`, `stage_name`, `stage_started_ms_from_pass_entry`, `stage_finished_ms_from_pass_entry`, `build_candidates_ms`, `dispatch_ms`, `slurm_wait_ms`, `python_time_ms`, `total_wall_ms`, `basin_count`, `submitted_count`, `failed_count`.

`dispatch_ms` measures python-only work inside `services/orchestrator/scheduler_execution.py::execute_candidate_cohort` up to the moment control leaves the cohort loop; `slurm_wait_ms` measures the union of two kinds of direct-measured span on the cycle-stage path (`services/orchestrator/chain_stage_execution.py::submit_and_wait_cycle_stage`, `submit_array_stage`, `resume_cycle_stage`): the gateway submit call (`slurm_client.submit_job`, `submit_job_array`) and the terminal poll (the call to `poll_cycle_stage_until_terminal`). Both SHALL be wrapped so a job that is already terminal at submit attributes correctly. The poll span is the whole poll call: its sleeps, its status calls and the bookkeeping of the polled job between them (status and event writes, log publication). Other gateway or accounting calls of a stage — array task accounting, a log fetch outside the poll, the immediate forcing-submit reconcile, anything inside the post-stage hook — are not counted as Slurm wait; they stay in `python_time_ms`; `python_time_ms` = `build_candidates_ms + dispatch_ms`; `total_wall_ms` = `python_time_ms + slurm_wait_ms`.

The stage-record invariant `stage.python_time_ms + stage.slurm_wait_ms == stage.total_wall_ms` (± 5 ms) SHALL hold.

The pass-level invariant `union_ms(every recorded stage submit and poll interval ∪ the restart_reconcile interval) == pass.slurm_wait_ms` (± 5 ms cumulative) SHALL hold, where the union collapses overlapping intervals when `NHMS_SCHEDULER_CONCURRENT_SUBMIT_BOUND > 1`. When `NHMS_SCHEDULER_CONCURRENT_SUBMIT_BOUND == 1` (the default `DEFAULT_CONCURRENT_SUBMIT_BOUND` value in `services/orchestrator/scheduler.py` is `4`, but end-to-end serial execution keeps overlaps at zero anyway if the deployment sets the env to `1`) the union equals `sum(stage.slurm_wait_ms) + restart_reconcile.slurm_wait_ms` and the invariant reduces to a simple sum.

#### Scenario: Default level emits stage records

- **WHEN** `NHMS_SCHEDULER_TIMING_LEVEL` is unset (default `stage`) and a pass with no terminal stage configured executes all five timed stages across 2 sources
- **THEN** the evidence JSON `timing.stages` array contains 10 records (5 stages × 2 sources)
- **AND** each record has non-negative `build_candidates_ms`, `dispatch_ms`, `slurm_wait_ms`, `python_time_ms`, `total_wall_ms`
- **AND** each record satisfies `stage.python_time_ms + stage.slurm_wait_ms == stage.total_wall_ms` within ±5 ms
- **AND** the pass-level union-of-intervals invariant holds within cumulative ±5 ms.

#### Scenario: Pass-only level suppresses stage records

- **WHEN** `NHMS_SCHEDULER_TIMING_LEVEL=pass` and a pass executes stages
- **THEN** the evidence JSON `timing.stages` is absent or an empty array
- **AND** no stdout log line with `level="stage"` is emitted
- **AND** the `timing.pass` object is still fully populated.

#### Scenario: A scheduler pass records the Slurm wait of each stage

- **WHEN** `orchestrate_cycle` runs under a bound timing collector at level `stage`, every gateway submit and status call takes a known time, and a step outside the Slurm boundary (the post-stage hook) takes a known time too
- **THEN** each stage record's `slurm_wait_ms` is at least the time the gateway calls of that stage took, and is not `0`
- **AND** the time of the step outside the Slurm boundary is in `python_time_ms`, not in `slurm_wait_ms`
- **AND** `invariant_violations` is absent or empty.

#### Scenario: A resumed stage records its poll

- **WHEN** a pass finds a stage's job already submitted and not terminal, and polls it to a terminal status
- **THEN** the stage record's `slurm_wait_ms` covers that poll.

#### Scenario: A submit that raises still attributes its wall

- **WHEN** the gateway submit call of a stage raises after consuming wall-clock
- **THEN** the stage ends with the same status and error code as it does with no collector bound
- **AND** the stage record's `slurm_wait_ms` covers the time the call consumed.

#### Scenario: An error that escapes the poll leaves the timing intact

- **WHEN** the terminal poll of a stage raises an error that `orchestrate_cycle` does not turn into a stage result
- **THEN** the same error leaves `orchestrate_cycle`
- **AND** the stage record's `slurm_wait_ms` covers the time the poll consumed
- **AND** at level `candidate` the candidate records of that stage are still written.

### Requirement: `restart_reconcile` is a first-class pseudo-record

At levels `stage` and `candidate`, the scheduler SHALL emit exactly one `timing.restart_reconcile` block per pass covering the `self._run_restart_reconcile()` invocation made by `services/orchestrator/scheduler_runtime.py::_restart_reconcile_with_timing`.

The block SHALL include: `python_time_ms` (time spent in the python side of `_run_restart_reconcile` outside the `sacct` subprocess wait), `slurm_wait_ms` (time spent inside the `sacct` `run_restart_reconcile` subprocess call, direct-measured by wrapping the subprocess call in a `slurm_wait` sub-span), `total_wall_ms` = sum.

`timing.restart_reconcile.slurm_wait_ms` SHALL be included in the pass-level union-of-intervals when computing `pass.slurm_wait_ms` (see Requirement "Stage-layer timing"), so no Slurm-side wall-clock silently leaks into `python_time_ms`.

#### Scenario: restart_reconcile time is attributed to Slurm-wait side

- **WHEN** a pass runs at level `stage` and `_run_restart_reconcile` calls `sacct` for 300 ms
- **THEN** the evidence JSON `timing.restart_reconcile.slurm_wait_ms` is within [280, 320] ms
- **AND** `pass.slurm_wait_ms` includes those ~300 ms as part of the union of intervals
- **AND** none of those ~300 ms are attributed to `pass.python_time_ms`.

### Requirement: Candidate-layer timing is emitted only at `NHMS_SCHEDULER_TIMING_LEVEL=candidate`

At level `candidate`, the scheduler SHALL emit one candidate-layer record per (basin_model_id, source_id, stage_name) for every basin that entered a timed stage within the pass. The cycle-stage path makes one submission per stage for the whole cohort; the records are written when the stage's span closes, on every exit path. `model_id`, `basin` and `source_id` of a record are the `model_id`, `basin_id` and `source_id` of the basin's entry in the cohort, and the record also carries the stage's `cycle_id`, so a basin that rides two cycles of one source in the same pass keeps one record per cycle; a stage that no basin entered writes no record. Including `source_id` in the key is deliberate: the same basin_model_id runs against both `gfs` and `IFS` sources in a single pass, and their sub-phase timings must not collapse into one record.

Each candidate record SHALL include the following fields corresponding to concrete code regions:

- Keys: `model_id`, `basin`, `source_id`, `stage_name`, and `cycle_id`
- Sub-phases inside `services/orchestrator/scheduler_execution.py::execute_candidate_cohort`: `output_uri_lookup_ms`, `basin_manifest_build_ms`, `slurm_env_check_ms`, `secret_manifest_scan_ms`, `resource_profile_check_ms`, `stage_raw_input_ms`, `orchestrator_dispatch_ms` (the `orchestrator.orchestrate_cycle` call) — **the first five (`output_uri_lookup_ms`, `basin_manifest_build_ms`, `slurm_env_check_ms`, `secret_manifest_scan_ms`, `resource_profile_check_ms`) are per-basin, opened inside the per-basin inner loop**; **`stage_raw_input_ms` and `orchestrator_dispatch_ms` are per-cohort, measured once at cohort scope and attributed per basin as an equal share for accounting simplicity**. This partition — 5 per-basin + 2 per-cohort — is canonical across `spec.md`, `tasks.md` §2.4, and issue #862.
- Sub-phases of the cycle-stage path (`services/orchestrator/chain_stage_execution.py::submit_and_wait_cycle_stage` and `resume_cycle_stage`): `build_stage_manifest_ms` (`_build_cycle_stage_manifest`), `submit_sbatch_ms` (direct-measured gateway submit), `poll_until_terminal_ms` (direct-measured terminal poll; `0.0` when the job was already terminal at submit, the `submit_sbatch_ms` span covering the wait), `post_stage_hook_ms` (`_after_cycle_stage_terminal`). Each is measured once for the cohort, accumulated over the stage including retries, and attributed per basin as an equal share; a sub-phase that did not run in the stage is `0.0`. `total_wall_ms` is the same equal share of the stage wall, and `candidate_started_ms_from_pass_entry` / `candidate_finished_ms_from_pass_entry` are the stage's bounds.

Candidate-layer records SHALL NOT be written to stdout under any level to prevent operator log flood.

#### Scenario: Candidate level enables candidate records in evidence only

- **WHEN** `NHMS_SCHEDULER_TIMING_LEVEL=candidate` and a pass runs 13 basin models × 2 sources × 5 stages (the canonical workload on the retired node-22 host, recorded no later than 2026-07-25)
- **THEN** the evidence JSON `timing.candidates` array contains 130 records (13 × 2 × 5), one per `(basin_model_id, source_id, stage_name)` tuple
- **AND** each record has non-negative values for every included sub-phase duration
- **AND** the operator's `journalctl` output has zero lines with `level="candidate"`.

#### Scenario: Stage level omits candidate records

- **WHEN** `NHMS_SCHEDULER_TIMING_LEVEL=stage` (default)
- **THEN** the evidence JSON `timing.candidates` is absent or an empty array.

#### Scenario: Cohort sub-phases are shared equally among the basins of a stage

- **WHEN** `orchestrate_cycle` runs a stage for a cohort of N basins under a collector at level `candidate`
- **THEN** `timing.candidates` holds N records for that stage, one per `(model_id, basin, source_id, stage_name)`
- **AND** each carries `build_stage_manifest_ms`, `submit_sbatch_ms`, `poll_until_terminal_ms` and `post_stage_hook_ms`
- **AND** the N values of `submit_sbatch_ms` add up to the gateway submit time of the stage, and likewise for `poll_until_terminal_ms`.

#### Scenario: Per-basin fields reach the records of a scheduler pass

- **WHEN** `execute_candidate_cohort` returns from `orchestrate_cycle` at level `candidate`
- **THEN** the five per-basin and two per-cohort fields it measured are present on the candidate records of every stage the basin entered in that cohort's cycle
- **AND** the records of the same basin and source in another cycle of the pass are not overwritten.

### Requirement: `NHMS_SCHEDULER_TIMING_LEVEL` validation is fail-closed at pass entry

The scheduler SHALL validate `NHMS_SCHEDULER_TIMING_LEVEL` inside `run_once` — after `pass_id` mint and `SchedulerPassTiming` construction, before `root_preflight` — and accept only one of `pass`, `stage`, `candidate` (case-insensitive).

An unrecognised value SHALL cause `run_once` to return `SchedulerPassResult(status="preflight_blocked", ...)` with a `timing.pass` block populated (per Requirement "Pass-layer timing is always emitted") and evidence `reason="scheduler_timing_level_unrecognised"`. Validation SHALL NOT be performed at config load / daemon startup because doing so would raise before `pass_id` is minted and violate the "always emit `timing.pass`" invariant.

#### Scenario: Unknown level blocks the pass and still emits `timing.pass`

- **WHEN** `NHMS_SCHEDULER_TIMING_LEVEL=verbose` (invalid) is set and a pass starts
- **THEN** the pass returns `status="preflight_blocked"`
- **AND** the evidence JSON contains a `timing.pass` block with `status="preflight_blocked"` and non-null `total_wall_ms`, `total_cpu_ms`, `python_time_ms`, `slurm_wait_ms=0`
- **AND** the evidence records reason `scheduler_timing_level_unrecognised`
- **AND** the error message enumerates the accepted values `pass|stage|candidate`.

#### Scenario: Case-insensitive accepted values

- **WHEN** `NHMS_SCHEDULER_TIMING_LEVEL=STAGE` is set
- **THEN** the pass runs normally at stage level.

### Requirement: Instrumentation overhead is bounded

The instrumentation SHALL add less than 1 % overhead to a nominal pass wall-clock at `NHMS_SCHEDULER_TIMING_LEVEL=candidate` (the noisiest setting).

#### Scenario: Overhead check on a synthetic pass

- **WHEN** a unit test runs a `run_once` variant with a mock gateway that skips Slurm dispatch, first with instrumentation disabled and then at level `candidate`
- **THEN** the wall-clock delta between the two runs is below 1 % of the baseline
- **OR** below 50 ms absolute, whichever is larger.

### Requirement: python-time and slurm-wait attribution is direct-measured, never inferred

`slurm_wait_ms` at every layer SHALL be measured by wrapping the Slurm-boundary calls named here in a timing span: on the cycle-stage path (`chain_stage_execution.submit_and_wait_cycle_stage`, `submit_array_stage`, `resume_cycle_stage`) both the gateway submit call — `slurm_client.submit_job(...)` or `submit_job_array(...)`, which covers a job that is already terminal at submit — and the call to `poll_cycle_stage_until_terminal(...)` (covers the non-terminal-then-poll path); inside `scheduler_runtime._run_restart_reconcile` the `sacct` `run_restart_reconcile` subprocess call. `slurm_wait_ms` SHALL NOT be derived by subtracting other durations from `total_wall_ms`. A stage that makes no gateway call records `0`.

The wraps read the collector and the stage span from the per-thread context a scheduler pass binds; with none bound they do nothing, and they SHALL NOT change what the wrapped call returns or raises. `chain_forecast_execution._submit_and_wait` (the `run_chain` path) carries wraps of the same shape, but no collector is bound on that path, so they record nothing.

#### Scenario: Slurm-wait split is trustworthy under stubbed gateway (poll branch)

- **WHEN** a test drives `orchestrate_cycle` with a gateway stub whose submit call returns a non-terminal status and whose status call sleeps a known time before returning a terminal one, and with a known delay in the post-stage hook
- **THEN** the emitted `slurm_wait_ms` for that stage is at least 0.9 × the time the gateway calls took
- **AND** the hook delay is in `python_time_ms` and not in `slurm_wait_ms`
- **AND** given a recorded interval of 100 ms and no other work, the collector reports `slurm_wait_ms` within [90, 150] ms and `dispatch_ms` under 50 ms.

#### Scenario: Slurm-wait split is trustworthy under stubbed gateway (already-terminal fast path)

- **WHEN** a test drives `orchestrate_cycle` with a gateway stub whose submit call sleeps a known time before returning a **terminal** status (so the terminal poll makes no status call and control follows the already-terminal-on-submit fast path)
- **THEN** the emitted `slurm_wait_ms` for that stage is at least 0.9 × that time (attributed to the `submit_sbatch` sub-span)
- **AND** `poll_until_terminal_ms` is `0.0` on that stage's candidate records.

### Requirement: Timing evidence is additive to existing scheduler evidence schema

The `timing:` block SHALL be a top-level key on the existing `SchedulerPassResult.evidence` JSON structure; no existing key SHALL be renamed, removed, or its semantics changed.

#### Scenario: Existing consumers still parse evidence

- **WHEN** a consumer that predates this change reads a post-change evidence artefact
- **THEN** it locates all previously-required keys unchanged
- **AND** ignores the unknown `timing:` block without error.

### Requirement: Stdout emission uses one flushed JSON line per event, versioned

At every `NHMS_SCHEDULER_TIMING_LEVEL` (including `pass`), the scheduler SHALL emit one complete JSON line to stdout per pass entry and pass exit. At levels `stage` and `candidate`, the scheduler SHALL additionally emit one complete JSON line per stage entry and stage exit. Candidate-layer events SHALL NOT reach stdout at any level. The rollback posture in design D3/rollback-note relies on `NHMS_SCHEDULER_TIMING_LEVEL=pass` preserving pass-boundary regression detection while silencing stage/candidate output.

Every stdout line SHALL be a self-delimited JSON object terminated with `\n`, containing at minimum `schema_version` (fixed string `"nhms.scheduler_pass_timing.v1"`), `ts` (UTC ISO 8601), `pass_id`, `level`, `phase`.

The scheduler SHALL flush each line when it writes it, so that a line is readable while the pass is still running whatever stdout is connected to. Where the lines can be read is decided by the unit that runs the scheduler, not by the scheduler. The compute role's scheduler unit (`infra/systemd/node22/nhms-compute-scheduler.service`) routes stdout with `StandardOutput=append:` to a file (and stderr with `StandardError=append:` to another); the lines are read from the stdout file and are not in the unit's journal.

#### Scenario: The unit's stdout file shows live stage transitions

- **WHEN** an operator follows the file named by the `StandardOutput=append:` setting of the compute role's scheduler unit (for example with `tail -f`) during an active pass
- **THEN** each stage entry is visible within one flush interval as a single-line JSON record containing `schema_version="nhms.scheduler_pass_timing.v1"`, `ts`, `pass_id`, `level`, and `phase`
- **AND** each line is independently parseable by `jq`.

#### Scenario: The journal of the unit carries no timing line

- **WHEN** the compute role's scheduler unit routes stdout and stderr with `StandardOutput=append:` and `StandardError=append:`, and an operator runs `journalctl --user -u nhms-compute-scheduler.service`
- **THEN** no line with `schema_version="nhms.scheduler_pass_timing.v1"` is shown
- **AND** the lines shown are the ones the service manager writes about the unit.

#### Scenario: No multi-line output

- **WHEN** the timing collector emits any stdout line
- **THEN** the line contains exactly one `\n` at its end
- **AND** contains no embedded newlines inside the JSON body.
