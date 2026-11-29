## MODIFIED Requirements

### Requirement: Stage-layer timing is emitted at `NHMS_SCHEDULER_TIMING_LEVEL` ≥ `stage`

At level `stage` or `candidate`, the scheduler SHALL emit one stage-layer record per (source_id, cycle_id, stage_name) tuple executed within the pass. The `stage_name` domain is exactly the five entries of `services/orchestrator/chain_forecast_execution.py::_CANONICAL_TIMING_STAGES`: `convert`, `forcing`, `forecast`, `parse`, `state_save_qc` (the names `chain_repository_state.py::_FORECAST_STAGE_ORDER` also lists); `publish` opens no stage span. A chain cut by a terminal stage emits a record only for the stages it runs: with `forecast_state_save_qc`, the production setting of the compute role, those are `convert`, `forcing`, `forecast` and `state_save_qc`.

Each stage record SHALL include: `source_id`, `cycle_id`, `stage_name`, `stage_started_ms_from_pass_entry`, `stage_finished_ms_from_pass_entry`, `build_candidates_ms`, `dispatch_ms`, `slurm_wait_ms`, `python_time_ms`, `total_wall_ms`, `basin_count`, `submitted_count`, `failed_count`.

`dispatch_ms` measures python-only work inside `services/orchestrator/scheduler_execution.py::execute_candidate_cohort` up to the moment control leaves the cohort loop; `slurm_wait_ms` measures the union of the direct-measured `slurm_client.submit_job` and `_poll_until_terminal` spans inside `services/orchestrator/chain_forecast_execution.py::_submit_and_wait` (both call sites SHALL be wrapped so the already-terminal-on-submit fast path attributes correctly) and NO other work; `python_time_ms` = `build_candidates_ms + dispatch_ms`; `total_wall_ms` = `python_time_ms + slurm_wait_ms`.

The stage-record invariant `stage.python_time_ms + stage.slurm_wait_ms == stage.total_wall_ms` (± 5 ms) SHALL hold.

The pass-level invariant `union_ms(intervals=[(stage.stage_started_ms_from_pass_entry + stage.dispatch_ms, stage.stage_finished_ms_from_pass_entry) for stage in timing.stages] ∪ restart_reconcile_span) == pass.slurm_wait_ms` (± 5 ms cumulative) SHALL hold, where the union collapses overlapping intervals when `NHMS_SCHEDULER_CONCURRENT_SUBMIT_BOUND > 1`. When `NHMS_SCHEDULER_CONCURRENT_SUBMIT_BOUND == 1` (the default `DEFAULT_CONCURRENT_SUBMIT_BOUND` value in `services/orchestrator/scheduler.py` is `4`, but end-to-end serial execution keeps overlaps at zero anyway if the deployment sets the env to `1`) the union equals `sum(stage.slurm_wait_ms) + restart_reconcile.slurm_wait_ms` and the invariant reduces to a simple sum.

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

At level `candidate`, the scheduler SHALL emit one candidate-layer record per (basin_model_id, source_id, stage_name) submitted within the pass. Including `source_id` in the key is deliberate: the same basin_model_id runs against both `gfs` and `IFS` sources in a single pass, and their sub-phase timings must not collapse into one record.

Each candidate record SHALL include the following fields corresponding to concrete code regions:

- Keys: `model_id`, `basin`, `source_id`, `stage_name`
- Sub-phases inside `services/orchestrator/scheduler_execution.py::execute_candidate_cohort`: `output_uri_lookup_ms`, `basin_manifest_build_ms`, `slurm_env_check_ms`, `secret_manifest_scan_ms`, `resource_profile_check_ms`, `stage_raw_input_ms`, `orchestrator_dispatch_ms` (the `orchestrator.orchestrate_cycle` call) — **the first five (`output_uri_lookup_ms`, `basin_manifest_build_ms`, `slurm_env_check_ms`, `secret_manifest_scan_ms`, `resource_profile_check_ms`) are per-basin, opened inside the per-basin inner loop**; **`stage_raw_input_ms` and `orchestrator_dispatch_ms` are per-cohort, measured once at cohort scope and attributed per basin as an equal share for accounting simplicity**. This partition — 5 per-basin + 2 per-cohort — is canonical across `spec.md`, `tasks.md` §2.4, and issue #862.
- Sub-phases inside `services/orchestrator/chain_forecast_execution.py::_submit_and_wait` (invoked by `run_chain` per stage; see the known gap under "python-time and slurm-wait attribution is direct-measured, never inferred"): `build_stage_manifest_ms`, `submit_sbatch_ms` (direct-measured Slurm wait), `poll_until_terminal_ms` (when the initial status is non-terminal; `0` and the `submit_sbatch_ms` span covers the wait when the already-terminal-on-submit fast path fires), `post_stage_hook_ms` (`_after_stage_success` / `_after_stage_failure`).

Candidate-layer records SHALL NOT be written to stdout under any level to prevent operator log flood.

#### Scenario: Candidate level enables candidate records in evidence only

- **WHEN** `NHMS_SCHEDULER_TIMING_LEVEL=candidate` and a pass runs 13 basin models × 2 sources × 5 stages (the canonical workload on the retired node-22 host, recorded no later than 2026-07-25)
- **THEN** the evidence JSON `timing.candidates` array contains 130 records (13 × 2 × 5), one per `(basin_model_id, source_id, stage_name)` tuple
- **AND** each record has non-negative values for every included sub-phase duration
- **AND** the operator's `journalctl` output has zero lines with `level="candidate"`.

#### Scenario: Stage level omits candidate records

- **WHEN** `NHMS_SCHEDULER_TIMING_LEVEL=stage` (default)
- **THEN** the evidence JSON `timing.candidates` is absent or an empty array.

### Requirement: python-time and slurm-wait attribution is direct-measured, never inferred

`slurm_wait_ms` at every layer SHALL be measured by wrapping each concrete Slurm-boundary call in a timing span: inside `chain_forecast_execution._submit_and_wait` both `slurm_client.submit_job(payload)` (covers the already-terminal-on-submit fast path) and `self._poll_until_terminal(...)` (covers the non-terminal-then-poll path); inside `scheduler_runtime._run_restart_reconcile` the `sacct` `run_restart_reconcile` subprocess call. `slurm_wait_ms` SHALL NOT be derived by subtracting other durations from `total_wall_ms`.

Known gap (#3498): the spans above are opened in `_submit_and_wait`, which only `run_chain` calls. `orchestrate_cycle`, the path a scheduler pass takes, submits each stage through `services/orchestrator/chain_stage_execution.py::submit_and_wait_cycle_stage`, which adds no slurm-wait interval and opens no candidate span. Until that is closed, a stage record written by a scheduler pass carries `slurm_wait_ms` `0` and `timing.candidates` is empty, because the candidate record that the per-basin fields attach to is never created.

#### Scenario: Slurm-wait split is trustworthy under stubbed gateway (poll branch)

- **WHEN** a unit test injects a gateway stub whose `submit_job` returns a non-terminal status and whose `_poll_until_terminal` sleeps 100 ms before returning
- **THEN** the emitted `slurm_wait_ms` for that stage is within [90, 150] ms
- **AND** the emitted `dispatch_ms` for the same stage is under 50 ms.

#### Scenario: Slurm-wait split is trustworthy under stubbed gateway (already-terminal fast path)

- **WHEN** a unit test injects a gateway stub whose `submit_job` sleeps 100 ms before returning a **terminal** status (so `_poll_until_terminal` is never called and control follows the already-terminal-on-submit fast path)
- **THEN** the emitted `slurm_wait_ms` for that stage is within [90, 150] ms (attributed to the `submit_sbatch` sub-span)
- **AND** none of those 100 ms are attributed to `dispatch_ms` or `python_time_ms`.
