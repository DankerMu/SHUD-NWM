# Tasks

## 1. Implementation

- [x] 1.1 `services/orchestrator/file_orchestration_journal.py` `has_completed_pipeline`: classify the cycle's rows once per call with `_cycle_scope_cohort_membership`; drop `non_member` rows; test terminal success on the member row view built from `_cohort_member_task_outcomes` (the view `candidate_state` builds); stage and current-completion tests read the raw row.

## 2. Tests

- [x] 2.1 File journal (`tests/test_cohort_membership_attribution.py`): a sibling cohort's succeeded `state_save_qc` row with members not containing X, X's own convert `permanently_failed` → gate False for X, True for members; `member` / `unwitnessed` / `incomplete` rows keep answering True.
- [x] 2.2 Narrowed retry: master `partially_failed` (one member's task failed, transient), retry row recording only that member succeeded → gate True for all three members.
- [x] 2.3 Partial row with no retry (`permanently_failed` with a non-transient code; `partially_failed` without a retry service): gate True for the members whose task succeeded, False for the failed member.
- [x] 2.4 Scheduler level, strict warm start off (`tests/test_scheduler_permanent_convert_failure.py` `test_d12`): the cycle is a `gap`, X is in `blocked_candidates` with `permanent_failure_guard`; the D8.9 shortcut answers False for X by direct call.
- [x] 2.5 `test_d6[override]`: the failed cycle is no longer scored complete (audit `(0, 4)`); the rest of the pass pinned as measured in that harness.
- [x] 2.6 Mutations, each red and restored: conjunct removed; inverted to exclude `member`; `unwitnessed` excluded too; task-outcome rule removed. ("Task-outcome rule applied to non-member rows" is equivalent: the outcome function answers only for recorded members.)

## 3. Evidence Floor

- [x] 3.1 `uv run ruff check --no-cache .`; hard gate 0 failing; `openspec validate narrow-completion-gate-by-cohort-membership --strict --no-interactive`.
- [x] 3.2 Local: `tests/test_file_orchestration_journal.py tests/test_file_journal_latest_model_scope.py tests/test_scheduler_permanent_convert_failure.py tests/test_cohort_membership_attribution.py tests/test_scheduler_backfill.py tests/test_scheduler_generation.py tests/test_scheduler_global_deferral_lift.py tests/test_scheduler_guard_held_terminal_models.py tests/test_orchestration_chain.py tests/test_production_scheduler.py`, scanner guards.
- [ ] 3.3 node-27, temporary worktree: the same files. Receipt on the PR and the issue.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
