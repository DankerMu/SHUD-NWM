# Tasks

## 1. Implementation (implementer)

- [x] 1.1 `resume_cycle_stage`: a `failed` master of a non-forecast array stage is aggregated and its status override recorded. Excluded: anything carrying `SLURM_JOB_TIMEOUT` (this pass's poll or the row), `submission_failed`, `permanently_failed`, `reconcile_unverified`, `cancelled`.
- [x] 1.2 Before that aggregation the current basins are put in the row's recorded task order (cohort members); no members or a different member set → no aggregation: a row polled to terminal gets the master's status and gateway evidence, a row already terminal is left as written.
- [x] 1.3 The returned stage result carries the recorded status, error code, error message, exit code and per-task results (read from what this pass wrote, not from the row snapshot taken before the poll).
- [x] 1.4 A `cancelled` master reached by polling is written `cancelled` in that pass with the gateway's terminal evidence; no aggregation, no retry.
- [x] 1.5 A row already terminal before the pass: rewritten only when the aggregation says `partially_failed`; otherwise no status write and no additional status-change event. A row already `cancelled` is left alone.
- [x] 1.6 A row already `partially_failed` on entry is mapped in the recorded task order when its members are the current basins; otherwise as before this change.

## 2. Tests (implementer)

Array stages under test: `forcing`, `parse`, `state_save_qc`. Task results carry no task-level error code unless a test says so (the gateway's do not); the aggregation's fallback `NODE_FAILURE` against a different master code is what tells the two apart.

New behaviour — each shown red against the unmodified code first:

- [x] 2.1 Failed master, mixed task results → `partially_failed`, aggregation's error code (not the master's), per-task outcomes recorded; with a retry granted the resubmitted array holds exactly the not-succeeded basins.
- [x] 2.2 The resuming pass lists the basins in another order → the not-succeeded basin is the one the row recorded for that task id (`parse`, a `failed`-row `forcing` case, and a row already `partially_failed`).
- [x] 2.3 A downstream row whose recorded members differ from the current basins, or that records none → no aggregation; row `failed` with the master's code, exit code, finish time.
- [x] 2.4 Failed master, no task succeeded, budget remaining → row `failed` + the aggregation's `NODE_FAILURE`; the real retry service schedules a retry.
- [x] 2.5 Failed master, per-task accounting unavailable (the production client error) → row `failed` with the master's error code, accounting-gap event recorded; with a non-transient master code the real retry service marks the job permanently failed.
- [x] 2.6 Cancelled master (with and without succeeded tasks) → row `cancelled` at the end of the pass with finish time, exit code and log reference; no aggregation; no retry; the stage loop stops; the next pass neither polls nor rewrites nor retries the row.
- [x] 2.7 Row already `failed` from restart reconcile, mixed task results → `partially_failed` with the aggregation's error code and a finish time.
- [x] 2.8 Forcing through the production entry: an ambiguous submission, the immediate submit reconcile binds the row, the master ends `failed` (mixed tasks → `partially_failed`) or `cancelled` (→ `cancelled`, no aggregation).

Must-preserve controls — green before and after; each shown to fail under a named mutation of the new code:

- [x] 2.9 Poll timeout on resume, and a `failed` row carrying `SLURM_JOB_TIMEOUT` from an earlier pass → no aggregation, code kept; the stage result of the poll that timed out carries `SLURM_JOB_TIMEOUT`.
- [x] 2.10 Row already `failed` from restart reconcile, all tasks failed → row and error code unchanged, no additional status-change event.
- [x] 2.11 Row already `failed` whose recorded members differ from the current basins, or that records none → no aggregation, row unchanged.
- [x] 2.12 Row already `cancelled` → not polled, not aggregated, not rewritten.
- [x] 2.13 A non-terminal forcing row whose recorded member identity does not match → not polled, not written, stage result `reconcile_unverified` with `FORCING_RESUME_IDENTITY_MISMATCH`.
- [x] 2.14 Unchanged and green — forecast cohort resume: `test_resume_of_a_terminal_cohort_projects_with_the_real_master_slurm_id`, `test_resume_of_a_bound_unprojected_cohort_master_reconciles_matched_bound`, `test_resume_of_a_fully_projected_cohort_master_writes_nothing`, `test_resume_gate_reads_the_durable_master_not_a_settled_looking_snapshot`, `test_round11_resumed_forecast_incomplete_projection_stays_reconciling`, `tests/test_forecast_cohort_projection_restart_stage.py`; resume of other rows: `test_resume_array_status_override_*` (four), `test_own_model_set_terminal_forcing_row_is_resumed_verbatim`, `tests/test_gateway_log_tree_absent.py`; and a resumed array whose master succeeded (new test file).

## 3. Evidence floor

- [x] 3.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; status-literal scan green without a blind allowlist extension; `openspec validate --specs --strict --no-interactive` passes after archive.
- [x] 3.2 Local: the new tests and every test file that drives `resume_cycle_stage` / `poll_cycle_stage_until_terminal` or seeds terminal array rows through the stage loop, green.
- [ ] 3.3 node-27: every test file that imports `chain_stage_execution` or drives the stage loop, green; receipt posted on the PR.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
- [ ] 3.5 The compute role takes this change only with a separately authorised deployment; not part of this PR.
