# Design

Change surface: `services/orchestrator/cli.py` (reading the per-source keys in `plan-production`), `services/orchestrator/scheduler_config/config.py` (`ProductionSchedulerConfig`: a mapping of per-source lags, its validation, a lookup), `services/orchestrator/scheduler_discovery.py` (`discover_cycles`: per-source upper edge; the config protocol), `services/orchestrator/scheduler_evidence.py` (the sibling evidence key; the config protocol), `infra/env/compute.scheduler-dbfree.env.example`, `infra/env/README.md`; docs (orchestrator): `docs/runbooks/production-ops/recalibration-and-archive.md`, `docs/runbooks/node22-control-plane-manual-recovery.md`, `docs/runbooks/canonical-precip-mirror-backfill.md`.

Must preserve: with an empty mapping every code path computes what it computes today (same floor calls with the same arguments, same evidence keys in the same order); the integer evidence fields; every other reader of the lag.

Must add/change: `cycle_lag_hours_by_source` on the config (keys matched to configured sources without regard to case; each value an `int`, `0 <= value <= cycle_lag_hours`, validated before any clamp, error naming the env key); `discover_cycles` computes `end_time` per source inside the source loop with the same floor function and the same `sources` argument, and keeps the one shared `start_time`; evidence adds `cycle_lag_hours_by_source` only when the mapping is not empty.

Governing invariant: for every source, the discovery window with a per-source lag is a superset of the window without it, and differs only by newer cycles; no retention or prune bound derived from the lag moves. One thing does move, on purpose: the earliest moment a cycle can enter a source's window (`C + that source's lag`), which an operator runbook uses as a deadline.

Sibling surfaces:
- `scheduler_runtime._retention_discovery_window_floor` recomputes the window bottom from the shared lag: unchanged, and still the true bottom because the lower edge does not move.
- `scheduler_evidence.base_evidence` recomputes `cycle_window.start_time_utc` / `end_time_utc` from the shared lag: unchanged. With a per-source lag a source's real upper edge is later than `end_time_utc`; the new sibling key is what tells the reader.
- `operator_action_listing` reads only `cycle_window.lookback_hours` and `runtime_config.allowed_cycle_hours_utc`; it never reads the lag, so it cannot catch a wrong evidence shape. The guard for a new evidence sub-key is the scope-dimension closure test in `tests/test_production_scheduler.py` (`_scope_dimension_payloads` and its disposition table): it must see the new key (a leg with a per-source lag) and carry a disposition for it — not a scope dimension.
- `[cycle_window.start_time_utc, end_time_utc]` stays the shared-lag window. A source with its own lag is examined past `end_time_utc`; the listing's exit-0 boundary ("nothing pending inside the pass's own window") stays true because more was examined, not less. Its help text is left as it is (pinned by `tests/test_operator_action_listing.py`); the main spec's boundary paragraph gets one clarifying sentence.
- `docs/runbooks/production-ops/recalibration-and-archive.md` ("`t*` 怎么选") takes `C + cycle_window.cycle_lag_hours` as the publish deadline of a recalibration rollout, a correctness constraint. With a per-source lag the deadline is `C + the smallest lag among the sources`; the runbook must read `cycle_lag_hours_by_source` when present. Here a SMALLER lag is the dangerous side, unlike every other bound. Edited in this change (orchestrator).
- `docs/runbooks/node22-control-plane-manual-recovery.md` and `docs/runbooks/canonical-precip-mirror-backfill.md` describe the window as shifted by the lag and not widened: a one-line note each (the lookback bound they rely on is unchanged because the lower edge does not move).
- `scheduler_journal_retention`, `packages/common/state_manager.state_index_retention_floor_hours`, `scripts/node22_state_index_auto_prune.py`, `scripts/node22_state_index_capacity_watch.py`, `scripts/scheduler_state_index_repair.py`: read the shared key; untouched.
- Backfill selection inside `discover_cycles` (`_select_backfill_source_cycles`, the "waiting for global prior cycle" deferral): operates on the per-source discoveries and on cycle times across sources. A cycle visible for one source only must behave like any cycle that only one source has — both when the other source has no older gap (selected) and when it holds one (deferred as `backfill_deferred_waiting_for_global_prior_cycle`); confirmed by tests on both.
- Legacy (backfill off) selection: when no discovered cycle is available it selects an unavailable one; the incomplete-raw-data control names its leg.
- `--cycle-time`: forces lookback 0 and one computed lag; per-source keys are not read on that path, nor with `--cycle-lag-hours`.
- JSON schemas under `schemas/`: none carries the lag.
- Stall health and alerting: do not read the lag.
- `tests/test_env_templates.py` and the README's required-keys block: the new key is optional and commented out in the template; it is not added to the required list.

Seams under test: `plan-production` argument / environment parsing (the CLI seam the existing lag tests use); `discover_cycles` through the scheduler with an injected `now` and fake source adapters; the pass evidence.

Required evidence: no key → existing discovery and evidence tests unchanged and green. Shared 10, GFS 8, `now` = T + 8 h + a little → GFS T visible, IFS T not, both see T − 12 h, both windows' lower edge equal. GFS 11 with shared 10, GFS −1, GFS "x" → error naming `NHMS_SCHEDULER_CYCLE_LAG_HOURS_GFS`. `--cycle-lag-hours` or `--cycle-time` with the key set → the key is not read. Object-store retention floor with and without the key → equal; the window the state-index scripts derive with the key in the environment → equal to the one without. Evidence with the key → integer fields unchanged plus the sibling map; without → no new key. A visible cycle with incomplete raw data → deferred.

Non-goals: activation in production; changing any script; a per-source lookback.

Review focus:
1. Byte-for-byte equivalence when no per-source key is set (discovery and evidence).
2. The lower edge of every window is unchanged; the upper edge uses the same floor and grid.
3. Validation happens before the config's clamp and names the env key; a blank key means "not set".
4. No other reader of the lag was changed, and none needed to be (trace every read).
5. Backfill selection with a cycle visible for one source only.
