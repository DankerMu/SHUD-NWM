# Tasks: job-retry-mechanism defines the output-absence recompute channel (#3469)

## Must preserve

- No file under `services/`, `workers/`, `packages/`, `apps/`, `scripts/` changes.
- No existing requirement, scenario or scenario title of `job-retry-mechanism` changes; the archived diff of the
  main spec is additions only.
- No existing test changes; the new tests are additions to `tests/test_production_scheduler.py`.
- The new spec text uses no codename of the compute role.

## 1. Tests for the unpinned clauses

- [x] 1.1 Each of the four stages selects the channel: `parse` with `PARSE_TASK_FAILED`, `state_save_qc` with
      `STATE_SAVE_QC_TASK_FAILED`, `publish` with `PUBLISH_TASK_FAILED`, `copyback` with `NODE_FAILURE`; plus
      `PREEMPTED` on one of them; plus one case where the stage is recorded under an alias and resolved from a
      failed job row instead of the top-level key. Asserts: action, reason, evidence decision, restart stage,
      classifier, automatic retry allowed.
- [x] 1.2 A code outside the approved code set is not recomputed, failed stage `state_save_qc`, forcing witness
      present: a recorded `OUTPUT_INCOMPLETE`, and a state that carries no error code anywhere. Asserts: the
      decision is the permanent-failure guard's, and the evidence decision is not `retry_missing_forecast_output`.
- [x] 1.2b A state without a failure signal — pipeline and hydro status `cancelled`, failed stage `state_save_qc`,
      code `NODE_FAILURE`, no durable output — is not recomputed (added after the PR review).
- [x] 1.3 The recompute geometry with an identity-bound recorded forcing reference whose package is absent:
      `blocked`, reason `missing_forcing_package_uri`,
      `artifact_guard.planned_retry_decision == "retry_missing_forecast_output"`; and through a live `run_once`:
      nothing submitted, the orchestrator not called.
- [x] 1.4 Each new test is shown red under a mutation of the line it pins, then the mutation is reverted: the
      stage set reduced to `state_save_qc`; three codes removed from the seven; the code gate removed; the guard
      ignored on the recompute branch; the alias map skipped; the failure-signal check removed. `PREEMPTED` stays green when it is removed from the
      seven, because the transient retry-reason set admits it too; `NODE_FAILURE` and `SLURM_TIMEOUT` are in both
      sets likewise.

## 2. Specification

- [x] 2.1 Delta: one ADDED requirement with six scenarios.
- [x] 2.2 The Evidence Floor table below names the test node id for every clause.

## 3. Archive

- [x] 3.1 `openspec archive define-output-absence-recompute-channel --yes` in the PR's last push; the diff of
      `openspec/specs/job-retry-mechanism/spec.md` is additions only.

## Evidence Floor

All node ids are in `tests/test_production_scheduler.py`.

| Clause | Test |
|---|---|
| `state_save_qc`, absent output, `OUT_OF_MEMORY` → recompute, restart stage `forecast`, classifier, automatic retry allowed | `test_out_of_memory_downstream_failure_without_forecast_output_still_recomputes_forecast` |
| approved-set and transient codes (`OUT_OF_MEMORY`, `PARSE_TASK_FAILED`, `SLURM_TIMEOUT`, `SLURM_DEADLINE`) | `test_missing_forecast_output_recompute_channel_is_unchanged` |
| the other three stages; `STATE_SAVE_QC_TASK_FAILED`, `PUBLISH_TASK_FAILED`, `PREEMPTED` | `test_output_absence_recompute_is_selected_by_each_downstream_stage` (five cases) |
| a stage recorded under an alias on a failed job row | `test_output_absence_recompute_resolves_the_stage_from_an_aliased_failed_job_row` |
| exhausted budget and `permanently_failed` still submit with restart stage `forecast`; `failure.retryable`, `override_reason`; not blocked | `test_downstream_qc_failure_without_forecast_output_recomputes_forecast` |
| a `forecast` failure is not the geometry | `test_out_of_memory_failure_without_missing_output_geometry_requires_manual_retry` |
| durable output present: the channel does not claim the candidate | `test_out_of_memory_downstream_failure_with_durable_output_blocks_downstream_resume` |
| a code outside the approved code set, recorded or absent, with a `failed` status → the permanent-failure guard | `test_code_outside_the_approved_set_is_not_recomputed_without_forecast_output` (two cases) |
| a state without a failure signal (cancelled) is not recomputed | `test_cancelled_state_without_failure_signal_is_not_recomputed_without_forecast_output` |
| the guard's blocker wins over the recompute decision; a live pass without repair authorization submits nothing | `test_output_absence_recompute_is_blocked_when_the_recorded_forcing_package_is_absent` |

Commands:

- `uv run --no-sync pytest -q -p no:cacheprovider tests/test_production_scheduler.py -k "<the node ids above>"`
  with `NHMS_RUN_INTEGRATION`, `NHMS_INTEGRATION_DATABASE_URL` and `DATABASE_URL` unset.
- `uv run ruff check --no-cache tests`.
- `openspec validate define-output-absence-recompute-channel --strict --no-interactive` before the archive.
- After the archive: `git diff master -- openspec/specs/job-retry-mechanism/spec.md` shows no removed line.
- Topology hard gate: 0 failing, the finding multiset unchanged.
- node-27, on the pushed head: `tests/test_production_scheduler.py` whole file, same failures as on the base
  (none expected).
- CI: every shard of "Unit Tests (full)" green.
