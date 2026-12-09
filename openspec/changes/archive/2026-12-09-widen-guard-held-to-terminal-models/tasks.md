# Tasks — widen the guard-held cycle to models that finished (#3610)

Fixture level: compact+ (one routing extraction in the construction hot path → two review seats). Risk packs: state-machine / scheduler selection; behaviour-preserving refactor.

## 0. Before writing code

- [x] 0.1 Run unmodified and record counts: `tests/test_scheduler_permanent_convert_failure.py`, `tests/test_scheduler_global_deferral_lift.py`, `tests/test_production_scheduler.py` (full, output to a scratch file).
- [x] 0.2 Confirm by reading the two seams as the proposal describes them (rule 3). A persistent side effect before a skip exit, a leg of the dispatch whose condition cannot move without changing a body, or a gate between the seams the proposal does not list: STOP and report.

## 1. Implementation — two commits in one PR

Commit 1, the pure extraction (no behaviour change; `tests/test_production_scheduler.py` and the construction-routing tests green at this commit, unedited):

- [x] 1.1 `services/orchestrator/scheduler_candidates.py`: seam A's condition and seam B's dispatch route as read-only functions (rule 3). Conditions move verbatim, in the same order; `build_candidates` branches on them; every branch body is unchanged; the quarantine call stays lazy on its two legs and its decision is returned with the route.

Commit 2, the behaviour change:

- [x] 1.2 Same module: `terminal_candidate_would_skip(context, candidate, cycle, decision) -> bool` exactly as rule 3 defines it.
- [x] 1.3 `SchedulerDiscoveryContext` gains an optional callable for 1.2, wired where `model_source_is_out_of_scope` is wired; the callable builds the construction context at call time. Not wired → a terminal model does not count.
- [x] 1.4 `services/orchestrator/scheduler_discovery.py`: the predicate counts guard-blocked models and terminal models that construction skips, stops at the first other model, and holds only with at least one guard-blocked model. `_cycle_is_guard_held` keeps returning a boolean; the counts of the lifted entry (`guard_held_model_count` = guard-blocked, `terminal_model_count` always present) come from that one evaluation per lifted cycle. `_backfill_global_turn`'s contract does not change.

## 2. Tests

Seams for injection: `replace(discovery_context, strict_warm_start_for_candidate=…)` does NOT reach the routing (the callable reads the construction context). Tests either patch the scheduler instance before `_discovery_context()` is called, or `replace` the new callable field.

- [x] 2.1 `test_d6` `shared` group, from measurement to assertion (real chain `_Chain`, no strict): in one pass the other source's later cycle is selected and submitted; the failed cycle stays selected, model_0 / model_1 in `blocked_candidates` (`permanent_failure_guard`), the override model in `skipped_candidates` (`terminal_hydro_success`); lifted entry `guard_held_model_count == 2`, `terminal_model_count == 1`; `global_deferral_lifted_count == 1`. The `override` group's expectations unchanged.
- [x] 2.2 Existing exact lifted dicts gain only `terminal_model_count: 0`: `test_a6`, `CHAIN_LIFTED_ENTRY`, `test_d8` (two entries — the issue lists `test_d8` as unchanged; recorded as a deviation), `test_d10` (its docstring's claim that the count is the completion scope is corrected). No other existing assertion is edited, except the predicate table row of 2.4.
- [x] 2.3 An all-terminal cycle scored `complete` is not selected, produces no lifted entry, and the predicate is not called for it.
- [x] 2.4 Predicate table (`tests/test_scheduler_global_deferral_lift.py`, `_harness` + `replace` of the callable field): the `terminal_success` row moves from "not guard-held" to: alone → not held (no guard-blocked model); paired with a guard-blocked model and construction skipping it → held, counts (1, 1). Each of these, paired with one terminal model and one guard-blocked model → not held: no decision, `retry_failed_candidate`, `manual_retry_requested`, in flight (`active_slurm_job` / `active_duplicate_pipeline`), `manual_retry_required_after_cancelled`, `retry_limit_exhausted`, `policy_blocked`, `cohort_membership_unprovable`, `terminal_completed_cycle`.
- [x] 2.5 The callable not wired (`None`): a terminal model paired with a guard-blocked model → not held (#3595 behaviour).
- [x] 2.6 Selected all-terminal cycle. Floor, predicate level: a stub decision function through `replace` (every in-scope model a terminal decision construction skips, none guard-blocked) → not held, and through the walk the later cycle is deferred. If it can be built on `_registry_scheduler` (`tests/test_scheduler_permanent_convert_failure.py`) with the real decision function — strict ready, a matching id-only `hydro_run`, a run manifest, a ready successor and a stale-token repository (completion scoring answers `gap` through the journal-identity check, construction skips at the strict-match exit) — also through a real pass: no lifted entry, the other source's later cycle deferred with `backfill_deferred_waiting_for_global_prior_cycle`. Say in the report which level was reached. Removing "at least one guard-blocked" must turn this red.
- [x] 2.7 Re-routed terminal models, each paired with a guard-blocked model, parametrised by the leg, through the wired callable with instance-patched strict / successor evidence (real pass on `_registry_scheduler` with source-scoped patches where it can be built, else predicate level — say which per row): init-state conflict under strict not ready; strict not ready without continuity; strict not ready with the repair flag on; strict ready and matching but run manifest not matching; strict ready, successor checkpoint missing; strict ready, not matching; no strict, successor not ready; no strict, run manifest missing; no strict, journal-identity quarantine. Each → not held; the other source's later cycle deferred. The three skip exits, each paired with a guard-blocked model → held. And: strict ready and matching with a stale token, paired with a guard-blocked model → **held** (the predicate follows construction, not completion scoring).
- [x] 2.8 Parity, the drift guard for what the shared functions do not cover: for every row of 2.7 plus a terminal model with a malformed direct-grid contract, the predicate side computed **through discovery** (the decision read with `event_evidence=False`, the callable discovery wires) and the construction side through `build_candidates`: the candidate is in `skipped` under a terminal reason if and only if the predicate side counted it. One table, both sides computed.
- [x] 2.9 Invariant through a real pass (the `shared` layout and at least one injected strict layout): no candidate of a lifted cycle is in `candidates`, none is submitted.
- [x] 2.10 Construction unchanged: every existing test of construction's terminal routing passes unedited at commit 1 and at commit 2 (`tests/test_production_scheduler.py` in full; name the pinning tests in the report).
- [x] 2.11 Cost, 132 in-scope models: all guard-blocked (state reads as in #3595); 131 terminal + 1 guard-blocked (state, strict and successor reads counted; wall time); first model disqualifying → one state read.
- [x] 2.12 Mutations, each red and restored: "at least one guard-blocked" dropped (2.6); terminal counted without asking construction (2.7); each condition of seam A and each leg of seam B inverted or removed, one at a time (2.7 and the existing construction tests — name which); the direct-grid gate removed from the predicate (2.8); the repair-flag leg removed (2.7); a stale-token check added to the predicate (2.7's held row); the two counts swapped or summed into one (2.1); `terminal_model_count` omitted when 0 (2.2); the unwired callable treated as "skips" (2.5); `terminal_completed_cycle` added to the set (2.4).

## 3. Evidence Floor

- [x] 3.1 `uv run ruff check --no-cache .`; hard gate 0 failing; `openspec validate widen-guard-held-to-terminal-models --strict --no-interactive`. After archiving: `openspec validate --specs --strict --no-interactive`.
- [x] 3.2 Local: the three files of 0.1, `tests/test_scheduler_backfill.py`, `tests/test_scheduler_per_source_cycle_lag.py`, `tests/test_operator_action_listing.py`, `tests/test_scheduler_evidence_decidability.py`, scanner guards.
- [ ] 3.3 node-27, temporary worktree: the same files. Receipt on the PR and the issue.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
- [x] 3.5 Docs (orchestrator): `docs/runbooks/failed-basin-retry.md` — the lifted entry's keys (`guard_held_model_count` now the guard-blocked models; `terminal_model_count`) and the "other source is still held when…" list (a cycle with one cohort failed and another finished is no longer held; what still holds); spec delta; archive.
