# Per-source scheduler cycle lag

Issue #3519 (Epic #3217). Owner decision 2026-12-04: file the issue and implement.

## Why

One lag, `NHMS_SCHEDULER_CYCLE_LAG_HOURS=10`, decides when a cycle becomes visible to the scheduler for both sources. One week of measurements (#3237, 17 cycles): GFS raw data is complete at T+6.4 .. 7.2 h (16 of 17), IFS at T+8.5 .. 9.5 h (15 of 17). The GFS forecast therefore waits about three hours for a window that was sized for IFS. A cycle whose raw data is incomplete is deferred, not submitted, so the lag only has to cover the normal case.

## What changes

- Configuration: an optional `NHMS_SCHEDULER_CYCLE_LAG_HOURS_<SOURCE>` per configured source (source id in upper case, like the node-27 download side's per-source delay). Blank or absent → the shared lag. A value that is not a whole non-negative number, or that is greater than the shared lag, stops the configuration with an error naming the key.
- Discovery: each source's window ends at `floor(pass start − that source's lag)`. The lower edge stays the one the shared lag and the lookback give, so a per-source lag only adds newer cycles.
- Everything else that reads the lag keeps the shared value: the object-store retention floor, the journal retention check, the state-index retention floor and the three scripts that derive a prune window. A per-source lag cannot exceed the shared one, so none of those bounds loosens and none of that code changes.
- Per-source keys are read only when neither `--cycle-lag-hours` nor `--cycle-time` is given; either flag keeps meaning one value for every source.
- Evidence: the shared lag stays where it is (an integer; pinned in the scope-dimension table); when a source has its own lag, a sibling `cycle_lag_hours_by_source` is added to `cycle_window` and `runtime_config`.
- Env template and README: the key is documented, commented out. Production behaviour does not change with this PR.
- Runbooks that derive something from the lag say what changes when a source has its own: the recalibration rollout's publish deadline (`C + lag` is the earliest window entry — with a per-source lag it is the smallest lag among the sources), and the two places that describe the window as only shifted by the lag.

Spec: `production-scheduler-orchestration` gains "The cycle lag SHALL be configurable per source, bounded by the shared lag"; in "A narrowed-scope pass SHALL NOT be read as evidence that nothing is pending" the window-boundary paragraph says what the recorded window means when a source has its own lag (one sentence; nothing else in that requirement changes).

## Must preserve

- With no per-source key: discovery results and pass evidence byte for byte (existing assertions unchanged; the scope-dimension closure test gains one leg and two rows for the new sibling key).
- `cycle_window.cycle_lag_hours` and `runtime_config.cycle_lag_hours` stay integers holding the shared lag (both are rows of the scope-dimension table in `tests/test_production_scheduler.py`).
- The retention floors, the journal retention check, the state-index scripts, the compression-lag constraint in the template comment.
- The deferral of a cycle with incomplete raw data.
- The silent clamp of a negative shared lag in the config object (existing behaviour; the new keys do not copy it).

## Out of scope

- Turning it on in production: a per-source key in the live scheduler env, at a pass boundary, with a deployment of this change to the compute control host. Needs the owner's go-ahead; then at least four cycles are observed and the before/after of the GFS forecast start is added to the issue.
- The IFS lag value, the lookback, the node-27 download side.
- A per-source lag larger than the shared lag (would require every bound to take a maximum across sources).

`design.md` carries the change surface, sibling surfaces and review focus.

## Triage

```text
Issue type: feature
Fixture level: expanded
Upstream suggested level: standard (override: not a contract level; expanded — CLI / env, evidence field, production config)
Blast radius: the scheduler sees cycles too early or not at all for one source; a retention or prune bound moves; an operator computes a recalibration publish deadline from the shared lag and misses the real one; a new evidence sub-key escapes the scope-dimension closure
Selected risk packs: Public API / CLI; Config; Concurrency / ordering; Legacy compatibility; Schema / field names; Error handling; Documentation (reasons in tasks.md)
Evidence floor: tasks.md section 4
```
