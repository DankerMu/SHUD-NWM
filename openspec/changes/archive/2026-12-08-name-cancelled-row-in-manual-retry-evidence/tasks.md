# Tasks — a cancelled-row block names the row and the run to mark (#3600)

## 1. Implementation

- [x] 1.1 `services/orchestrator/scheduler_state_failure.py`: `_cancelled_state_evidence` writes `pipeline_job_id` / `cohort_run_id` from the latest cancelled job row of the state (proposal 1–3). The permanent-failure rung's row selection is unchanged.
- [x] 1.2 Nothing else: not `FAILED_PIPELINE_STATUSES`, not `scheduler_evidence_payload.py` unless a test shows a cancelled row loses the keys in a summarized pass (then: report first).

## 2. Tests (`tests/test_scheduler_permanent_convert_failure.py`, the file's real-chain harness)

- [x] 2.1 `test_c5` (shared cohort's convert row cancelled): the two "neither key" assertions are reversed — every member's evidence carries `pipeline_job_id` = the cancelled row's job id and `cohort_run_id` = that row's run id; `identity.run_id` is still the candidate's own run id and differs from `cohort_run_id`. Every other assertion of the test unchanged.
- [x] 2.2 One-model override cohort's convert row cancelled: the same two keys on that model's blocked row.
- [x] 2.3 The manual-retry tool, preview mode, with the `cohort_run_id` taken from the blocked row (both layouts: the shared cohort and the one-model cohort): accepted (no `no_retryable_failed_job`); then `execute=True` and the next pass dispatches the cohort (decision `manual_retry` / `manual_retry_requested`). Assert the decision in the release pass, not completion (the file's cancelling fake cancels the successor as well).
- [x] 2.4 Latest row: a cancelled convert row, a manual retry whose successor row is cancelled again → the evidence names the successor.
- [x] 2.5 Injected states: no cancelled job row (only `hydro_status` cancelled) → neither key; `hydro_status` cancelled plus a cancelled convert row followed by a later succeeded convert row on another run → neither key; a current cancelled row of a non-cycle run → `pipeline_job_id` only; a cancelled convert row and a later cancelled forcing row, neither followed by a row of its stage → the forcing row is named.
- [x] 2.6 Summarized pass (as the file's existing summarized-pass test for the permanent rung does): cancelled rows keep both keys at the row's top level.
- [x] 2.7 The permanent-failure rung is untouched: the file's existing c-series passes unedited (apart from 2.1).
- [x] 2.8 Mutations, each red and restored: keys not written; the row taken from failed statuses instead of cancelled; the earliest instead of the latest current cancelled row (caught by the convert + forcing case of 2.5); the "no later row of its stage" condition dropped; `cohort_run_id` written for a non-cycle run; `identity.run_id` replaced by the cohort run id; the permanent rung made to read cancelled rows (caught by 2.9).
- [x] 2.9 The permanent-failure rung still names a failed row: injected state with top-level `pipeline_status` `permanently_failed`, a failed convert row and a NEWER cancelled convert row → the permanent evidence's `pipeline_job_id` is the failed row's (no real-chain state reaches that rung with a cancelled latest row, so this needs the injected form).

## 3. Evidence floor

- [x] 3.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; `openspec validate <change> --strict --no-interactive`; `openspec validate --specs --strict --no-interactive` after archive.
- [x] 3.2 Local: `tests/test_scheduler_permanent_convert_failure.py tests/test_convert_cohort_members.py`, the scheduler state test files that cover the cancelled rung (grep `cancelled_manual_retry_required` in `tests/`), `tests/test_operator_action_listing.py`, scanner guards, entropy-audit tests.
- [ ] 3.3 node-27, temporary worktree: the same files. Receipt on the PR and on #3600.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
- [x] 3.5 Docs (orchestrator): `docs/runbooks/failed-basin-retry.md` — the cancelled sentence of the #3574 entry (the blocked row now names the run); the sentence "The run id to mark is on the blocked row …" covers `cancelled_manual_retry_required` rows too; the `cancelled_manual_retry_required` bullet says `--run-id` = `cohort_run_id` when the row carries it, else `identity.run_id`; a one-line pointer in `docs/runbooks/node22-control-plane-manual-recovery.md` where it uses a generic `<run_id>`; spec delta; archive.
