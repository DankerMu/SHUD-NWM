# A staging failure leaves a hydro run that already existed as it was

Issue #3514 (Epic #3217).

## Why

`prepare_forecast_runtime_manifests` creates one hydro run per active basin and, when anything in that loop raises, sets "the runs this call created" to `failed`. It decides what it created by the fact that `create_hydro_run_from_basin` returned. But creation also returns, unchanged, a row that already exists and is neither `failed` nor `cancelled` — for example the `succeeded` row of a first run, when a whitelisted forced resubmit restages the forecast under the same run ids. The caller cannot tell the two apart, so a failure later in the same loop rewrites that durable success to `failed` and leaves the staging error code on it. Nothing writes it back: the rejection batch that follows only releases active rows of the rejected attempt.

The spec already says the right thing ("every run this staging call has created"); the code does more than that.

Reachability, from reading the code (not reproduced, not observed in production): a same-run-id rerun of a terminal forecast (pinned by `tests/test_hydro_run_attempt_triage.py`) plus a per-model or transient failure while creating a later basin's run. Frequency unknown.

## What changes

- `create_hydro_run_from_basin` returns `(row, created)`: `created` is true when it wrote a `created` row, false when it returned an existing row unchanged. The journal decides this where it already decides whether to write, under the cycle lock. The method keeps its name; every implementation (the file journal, the protocol declaration, the three test doubles) and every caller that reads the result follows.
- The staging loop records a run id for rollback only when `created` is true.

No new method, no new write path: the rollback writes a subset of what it wrote before.

Spec: `slurm-job-chain`, requirement "Hydro run status on the cycle path" — the creation rule says creation reports what it did, the staging-failure rule says an existing run is not written, one new scenario.

## Must preserve

- Runs this call did create are still set to `failed` with the error's code or `RUNTIME_MANIFEST_STAGING_FAILED` (`test_forecast_staging_failure_fails_the_runs_this_call_created`).
- What creation writes and returns as a row: an existing non-retriable row unchanged, a `failed` / `cancelled` row replaced by a new `created` row.
- `update_hydro_run_status`, the rejection batch, the absence retry permit and the operator demotion.
- The sibling write in `submit_and_wait_cycle_stage` that fails every active basin's run after a failed forecast submission on a repository without accepted-submit reconcile (reached only by test doubles; pinned by `test_forecast_submission_failure_marks_staged_hydro_runs_failed`). Not changed here.

## Out of scope

- `update_hydro_run_status` has no guard against overwriting a durable success; other callers rely on writing `failed`. Reported.
- That sibling write does not tell new rows from existing ones either. It is unreachable on the file journal. Reported.
- A row this call created that another writer changes before the rollback is overwritten by the rollback (same unguarded write). Reported.

## Behaviour change to know about

A row that already exists in an active status (`created`, `running`, …) is also "not created by this call": after this change a staging failure no longer sets it to `failed`. When its attempt equals the rejected attempt the rejection batch still releases it. A row left active at another attempt would stay active; `tests/test_hydro_run_attempt_triage.py` pins that this state is not reachable on the reclaim and terminal-success paths.

Pre-existing, unchanged: when the journal appends the row and then raises before returning (materialising the latest view), creation raises although the row exists; the staging rollback does not see that run, the rejection batch releases it.

`design.md` carries the change surface, sibling surfaces and review focus.

Fixture level: expanded (agree with the issue: public journal method and protocol return type, rollback writes on persisted state). Risk packs: `error-handling-rollback`, `public-method-surface`, `mock-vs-real-parity`.
