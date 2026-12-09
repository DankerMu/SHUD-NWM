# A manual retry of a failed convert or forcing stays a full chain on the strict lane (#3619)

## Why

The documented exit for a permanently failed convert is: mark the failed run for a manual retry; the next pass re-submits the chain under a `_retry_<n>` successor (`docs/runbooks/failed-basin-retry.md`). Measured in #3612 (`tests/test_scheduler_same_source_strict_after_permanent_failure.py::test_m4a_a_marker_while_00z_is_in_the_window_…`): on a cycle whose strict warm-start resolution is not None — every cycle under the production template — the exit does not work.

1. For a failed `convert` or `forcing`, the manual-retry decision carries no restart stage (`_manual_retry_failed_stage_restart` returns None; by design since #2600: these failures rerun the full chain).
2. The strict upgrader `_upgrade_retry_for_strict_warm_start_manifest` sees a retry without a restart stage and without a matching run manifest and rewrites it into a `forecast` restart. Its exemptions cover an **explicit** `restart_stage` of `convert` / `forcing` (#2439), which a stage-less retry does not have.
3. The forcing witness finds no forcing package (the convert never succeeded) and blocks the candidate: `blocked_missing_upstream_artifact` / `forcing_version_row_absent`. No Slurm submission; the operator is sent into a second block.
4. Neither rescue applies: the #2600 fallback needs `manual_retry_restart_stage_added`; the #2670 recovery needs the forecast-only forcing-input marker.

`tests/test_scheduler_permanent_convert_failure.py::test_c1…`, on which the runbook's claim rests, releases only because its harness has an empty state index and no package checksum, so the strict resolution is None.

Nothing is stuck in production now (the journal's 7 permanently failed convert rows were each followed by a succeeded row of the same run); the defect bites at the next permanent convert or forcing failure.

## What changes

Direction B of the issue (decided there): the strict lane keeps what the capability spec already promises for these failures — a full chain — in the shape of the #2670 recovery.

1. **Marker.** `_manual_retry_state_evidence` (`services/orchestrator/scheduler_state_failure.py`) writes `manual_retry_pre_forecast_failure: True` when the decision carries no restart stage **and** the canonical failed stage (`_canonical_downstream_stage(_failed_stage(state))`, the scope-blind axis #2600 and #2670 already use) is `convert` or `forcing` **and** the candidate's own forecast output is not durable (`_manual_retry_own_forecast_output` is False). The last condition matters because the failed-stage axis is scope-blind: a sibling cohort's newer failed convert row could otherwise put the marker on a candidate whose own forecast already succeeded on the dispatch run, and a stage-less `manual_retry` is not on the force-resubmit whitelist — that forecast would be resumed with no manifest check. Not for `forecast` (its own branch, incl. the #2670 marker), not for a stage after forecast, not when the failed stage does not resolve.
2. **Recovery.** At the point where the #2670 recovery runs — after the upgrader, before the forcing witness — the pre-upgrade decision is restored when: it is a `retry`, the new marker `is True`, and both restart keys are empty. One function recognises both markers (the #2670 marker and the new one); no second call site.
3. **Nothing else moves.** The upgrader itself, its exemptions, the witness, the #2600 fallback and the repair policy are unchanged. A manual retry of a failed forecast, or of a later stage without durable output, is still upgraded. Automatic retries never carry the marker (only `_manual_retry_state_evidence` writes it). A cycle whose strict resolution is **not ready** is blocked before this point, as today.
4. **What the recovered decision then does** (to be proven by the real-chain tests, not assumed): the stage-less retry reaches the canonical-readiness step; with canonical not ready and the raw manifest present, the raw-manifest restart evidence gives `restart_stage="convert"`, the restart cohort key and run id equal the failed run's, the marker's `retry_attempt` makes the orchestrator mint the `_retry_<n>` successor, and convert → forcing → forecast → state_save_qc are submitted; the forecast takes the strict-selected warm state like any dispatch of that cycle. With canonical ready (a failed forcing; a one-model cohort whose sibling cohort converted): a full-chain run as in `test_c27` (`…_full_cohort_<digest>` / `…_full_<model>`, convert a base row), carrying the marker's retry attempt.

## Evidence keys

- New, in the manual-retry decision's state evidence: `manual_retry_pre_forecast_failure` (`True`; absent otherwise). No restart key is added (the decision stays stage-less — `production-scheduler-orchestration` "Convert or forcing failures are unchanged" keeps holding for `restart_stage` / `restart_from_stage`).
- A recovered decision carries none of the upgrader's keys (`planned_retry_decision`, `planned_retry_reason`, `restart_stage=forecast`).

## Must preserve

- #2670: a stage-less forcing-input manual retry stays full-chain; its tests unedited.
- #2600: a marker restarts at a failed stage after forecast when the candidate's own output is durable; otherwise full chain — and on the strict lane that stage-less post-forecast retry is still upgraded (`job-retry-mechanism`, the protections for forecast and later stages).
- #2439: an explicit `restart_stage` of `convert` / `forcing` is exempt from the upgrade.
- "Unknown stage gains no bypass": a failed stage that does not resolve gets no marker.
- The legacy / cold path (`strict_warm_start` None): unchanged (`test_c1` green, unedited).
- A marked `cancelled` convert row behaves as a permanently failed one (`test_e2` proves the release on the non-strict lane; the strict lane gets its mirror). Measured during implementation: a cancelled **forcing** row behind a succeeded convert never reaches the manual-retry decision — the resume rung of the decision ladder wins (`resume_after_completed_stage`), marked or not — so there is nothing to release; a cancelled forcing behind a cancelled convert is a marked convert case.
- `download` does not canonicalize to a chain stage: no marker, unchanged.
- The after-window case (a marker placed after the failed cycle left the scheduler's window changes nothing) is NOT fixed here; its measurement tests stay green. It belongs to #3612's decision and #3620.

## Out of scope

- The predecessor emitter (#3620); what releases the same source after the window (#3612).
- An explicit `restart_stage=convert` for a failed convert (direction A): rejected in the issue — it changes run-id semantics and the durable-output evidence.
- `--repair-missing-forcing`: unchanged. After this change a marked convert / forcing failure no longer lands on `forcing_version_row_absent`, so the repair is no longer the next thing the runbook points at for this shape. The issue's acceptance items about that flag on a cycle whose convert never succeeded were measured under #3612 (authorised, then rejected `canonical_not_ready`) and stay with #3612.

## Spec reading

No formal contradiction is being resolved. `job-retry-mechanism` "Unknown stage gains no bypass" still holds: the upgrader's exemptions grant nothing new; its result is discarded afterwards for a marked retry, as with #2670. `production-scheduler-orchestration`'s scenario "Convert or forcing failures are unchanged" speaks of the decision's action, reason and restart keys; evidence keys are additive (the #2670 change added its marker the same way and left that scenario alone).

## Risk

`db-free`, `compute`, state machine of the retry lane; fixture level **expanded** (two reviewer seats: correctness / state machine, tests / spec / docs). The dangerous direction is a recovery that is too wide: a retry that should have been forced to re-run forecast (or blocked by the witness) passing as a full chain, or a forecast-reuse path losing its manifest check. The marker's four conditions (a manual retry, no restart stage, failed stage `convert` or `forcing`, own forecast output not durable) and the mutation list below bound it.
