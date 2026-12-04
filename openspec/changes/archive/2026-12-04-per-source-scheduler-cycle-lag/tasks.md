# Tasks

Risk packs:
- Public API / CLI / script entry — selected: `plan-production` reads new environment keys and its two existing flags keep their meaning (tests 2.2, 2.7).
- Config / project setup — selected: a new optional key in the scheduler env template and README (task 1.6; the env-template tests in 4.2).
- Concurrency / shared state / ordering — selected: which cycles a pass sees, and how the backfill selection orders them when one source is ahead (tests 2.1, 2.4, 2.5, 2.9).
- Legacy compatibility / examples — selected: no key set must behave exactly as today, and every other reader of the lag keeps the shared value (tests 2.6, 2.8).
- Schema / columns / units / field names — selected: pass evidence gains a sibling key and keeps its integer fields (test 2.3).
- Error handling / rollback / partial outputs — selected: invalid values stop the configuration naming the key (test 2.2); a visible cycle with incomplete raw data is deferred (test 2.10).
- Documentation / migration notes — selected: template comment, README, three runbooks (task 1.6, section 3); activation is an explicit non-goal (4.5).
- Resource limits / large input / discovery — not selected: a source's window grows at its newer end by whole cycles (the upper edge is floored to the cycle grid): at most one cycle while the lag difference is within one grid step; the discovery limit is unaffected.
- File IO / path safety, Auth / permissions / secrets, Release / packaging — not selected: no file writes, permissions or dependencies change.

## 1. Implementation (implementer)

- [x] 1.1 Trace first, and list in the report: every read of the cycle lag in `services apps packages workers scripts`, and every consumer of the discovery window's upper edge inside and after `discover_cycles` (backfill selection, legacy selection, the cross-source deferral, the raw-manifest discovery). Anything that would need the per-source value besides the window's upper edge is reported before coding.
- [x] 1.2 Config: `cycle_lag_hours_by_source`, validated (`int`, not `bool`, `0 <= value <= cycle_lag_hours`, key is a configured source without regard to case), error naming the env key; a lookup that returns the shared lag for a source without its own.
- [x] 1.3 CLI: per configured source read `NHMS_SCHEDULER_CYCLE_LAG_HOURS_<SOURCE upper>`; blank or absent → not set; not an integer → error naming the key; read only when neither `--cycle-lag-hours` nor `--cycle-time` is given.
- [x] 1.4 Discovery: per-source upper edge; shared lower edge; same floor function and `sources` argument as today.
- [x] 1.5 Evidence: `cycle_lag_hours_by_source` next to `cycle_lag_hours` in `cycle_window` and `runtime_config`, only when not empty; `start_time_utc` / `end_time_utc` unchanged (shared lag).
- [x] 1.6 `infra/env/compute.scheduler-dbfree.env.example`: the key documented and commented out (on its own line, no inline comment on an assignment line), with the measurement it rests on, the rule that it cannot exceed the shared lag, and a pointer to the recalibration runbook's deadline. `infra/env/README.md`: the same rule, and that the key belongs to the scheduler's own env file only.

## 2. Tests (implementer)

Observables: "visible" = the cycle is inside the `(start_time, end_time)` the source's window provider receives (the seam the existing backfill tests use); "lower edge" = that `start_time`. Every test that depends on the per-source extension pins `now` inside `[T + per-source lag, T + shared lag)`.

New behaviour — each shown red against the unmodified code first:

- [x] 2.1 Shared 10, GFS 8. `now` a little after T + 8 h: GFS sees T, IFS does not; both see T − 12 h; `start_time` equal for both. `now` a little after T + 10 h: IFS sees T too.
- [x] 2.2 Invalid per-source values (greater than shared, negative, not an integer) fail naming the key; a blank value means not set.
- [x] 2.3 Evidence with a per-source lag carries the sibling map in `cycle_window` and `runtime_config`; the integer fields and `start_time_utc` / `end_time_utc` are what the shared lag gives. Scope-dimension closure (`tests/test_production_scheduler.py`): `_scope_dimension_payloads` gains a leg with a per-source lag, and `cycle_window.cycle_lag_hours_by_source` / `runtime_config.cycle_lag_hours_by_source` get a disposition (not a scope dimension; the documented set of scope dimensions is unchanged). Mutation: drop the two disposition rows → the closure test fails.
- [x] 2.4 Backfill mode, the other source has no older gap: a cycle visible for GFS only is selected for GFS; IFS is unaffected.
- [x] 2.5 Backfill mode, IFS holds an older available gap: the GFS-only cycle is deferred with `backfill_deferred_waiting_for_global_prior_cycle`. Mutation: leave cycles from the per-source extension out of the cross-source minimum → fails.

Must-preserve controls — green before and after; each shown to fail under the named mutation of the new code:

- [x] 2.6 No per-source key: the existing discovery, CLI lag and evidence assertions unchanged; evidence has no new key. Mutation: always emit the sibling key.
- [x] 2.7 `--cycle-lag-hours 4` and `--cycle-time` with `NHMS_SCHEDULER_CYCLE_LAG_HOURS_GFS` set to `8` and to `x`: no error, every source uses the one value. Mutation: read the keys regardless of the flags.
- [x] 2.8 Bounds: the object-store retention floor of a pass is equal with and without a per-source key (mutation: compute the floor from the smallest per-source lag); with the key in the environment, the window `scripts/node22_state_index_capacity_watch.py` and `scripts/scheduler_state_index_repair.py` derive equals the one without it (those scripts do not change; the test shows the key is inert for them — use lags in the range where the lag decides the result, e.g. shared `294` with `_GFS=120`, as the existing derived-from-lag case in `tests/test_node22_state_index_capacity_watch.py` does; with 10 / 8 both scripts sit on their default and the test proves nothing).
- [x] 2.9 Lower edge: a cycle at the bottom of the window stays visible for a source with a smaller lag. Mutation: derive `start_time` from the per-source upper edge.
- [x] 2.10 Incomplete raw data, on each selection leg (backfill on / off): a GFS cycle visible only under its per-source lag whose raw manifest is incomplete gets the same decision an incomplete cycle gets today under the shared lag (name that decision in the report) and nothing is submitted for it; a later pass with the manifest complete selects it. Mutation: treat cycles from the per-source extension as available.

## 3. Docs (orchestrator)

- [x] 3.1 `docs/runbooks/production-ops/recalibration-and-archive.md` ("`t*` 怎么选"): the deadline is `C` plus the smallest lag among the sources; read `cycle_window.cycle_lag_hours_by_source` when the evidence has it.
- [x] 3.2 `docs/runbooks/node22-control-plane-manual-recovery.md` (exit-0 time-window boundary) and `docs/runbooks/canonical-precip-mirror-backfill.md` (the two lag notes): one line each on a source with its own lag.

## 4. Evidence floor

- [x] 4.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; markdown lint on the touched docs; `openspec validate --specs --strict --no-interactive` passes after archive.
- [x] 4.2 Local: the scheduler config / discovery / evidence / backfill / retention-frontier / env-template / operator-listing / state-index-script test files, green.
- [ ] 4.3 node-27: the test files that import the changed modules, green; receipt posted on the PR.
- [ ] 4.4 CI: every shard of Unit Tests (full) green.
- [ ] 4.5 Activation (a per-source key in the live scheduler env plus a deployment to the compute control host, at a pass boundary) needs the owner's go-ahead and is not part of this PR; after it, four cycles are observed and the result added to the issue. The compression-lag constraint in the template is unaffected: the lower edge does not move, so the depth a pass can reach back is still shared lag + lookback.
