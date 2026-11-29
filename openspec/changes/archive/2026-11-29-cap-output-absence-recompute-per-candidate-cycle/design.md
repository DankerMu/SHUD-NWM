# Design: the output-absence recompute cap (#3478, question 1)

## Context

- Channel: `_missing_forecast_output_recompute_evidence` (`services/orchestrator/scheduler_state_failure.py`); ladder
  rung in `_candidate_state_decision` (`scheduler_state_decision.py`), which offers the channel's forecast restart to
  the upstream-artifact guard before returning `retry` / `recompute_forecast_after_missing_output`.
- The decision travels as `state_evidence` to the chain; the chain reads only the literal
  `decision == "retry_missing_forecast_output"` (`chain_forced_resubmit.py`, `chain_runtime_utils.py`). The evidence
  itself is persisted only in the pass evidence file, which retention deletes.
- The forecast reservation master is built in `chain_forecast_orchestrator_cycle.py` (`_reserve_cycle_stage`)
  through the closed constructor `_pipeline_job_row` (`file_orchestration_journal.py`). Today it carries nothing
  that says "minted for a recompute".
- Precedent with the same shape: the journal-predecessor quarantine breaker (#1157). Stamp
  `quarantine_rerun_model_ids` on the master at reservation (`canonical_quarantine_rerun_model_ids`), count of
  stamped masters by the journal (`quarantine_rerun_count`, `_quarantine_rerun_masters`), blocked decision applied in
  candidate evaluation after the ladder (`_journal_predecessor_identity_quarantine`, `scheduler_candidates.py`).

## Decisions

**D1 — The count source is a stamp on the forecast cohort master, written at reservation.**
`missing_output_recompute_model_ids`: model ids of reserved basins whose `state_evidence.decision` is
`retry_missing_forecast_output`, less the models an earlier reservation of the same invocation already recorded
(D2). It joins the closed sets the quarantine stamp is in: the field constant and the
evidence normalizer in `accepted_submit_identity.py`, `ACCEPTED_SUBMIT_MASTER_ORDINARY_UPSERT_FIELDS` (not
`ACCEPTED_SUBMIT_MASTER_IMMUTABLE_FIELDS`, which is the reclaim identity compared in `file_journal_reclaim.py`: a
stamp there would make a reclaim whose request carries another decision fail to match and strand the master), the
upsert merge set and the closed constructor in `file_orchestration_journal.py`. A row without the field reads as an
empty list. A reclaim derives the row from the persisted one, so it keeps the first stamp and adds no count.
Rejected: counting forecast attempts or `_retry_N` suffixes (shared with ordinary retries, manual retries, quarantine
reruns and floored warm-start mints); a counter in the candidate state (the cohort master is compacted out of the
state projection, and the state would need a new key carried through the identity filter and every fake).

**D2 — The unit is one scheduler decision: the first forecast reservation of a chain invocation that carries the
model.** An invocation-local set on `CycleOrchestrationContext` (never persisted, same shape as
`forced_resubmit_veto` / `inherited_retry_attempt_floors` in `chain_types.py`) holds the models already stamped;
`_reserve_cycle_stage` stamps only recompute models not yet in it and adds them. An inline forecast retry
(`chain_forecast_execution.py`, the failed-stage retry) or a nested partial retry (the failed-array-task retry, which
copies the basins with their evidence) reserves a new master with the same basin evidence and is not stamped again.
Rejected: stamping every reservation. Production wires `FileJournalRetryService` (`scheduler_core.py`); with it one
`NODE_FAILURE` on the recompute's forecast plus a successful inline retry would leave two stamped masters, and the
one decision would have spent both recomputes.
The count takes stamped masters whatever their status: a reservation later released, refused by Slurm or failed was
still a restart the scheduler decided.

**D3 — The cap is applied once, immediately before the final `blocked` check of the candidate loop**
(`scheduler_candidates.py`, the `if state_decision ... action == "blocked"` that precedes selection). That is the
only point the three decider results converge on with no rewrite after them: the first decision passes the rewrites
of the strict-warm-start block, and the two re-decisions after a Slurm status sync skip those rewrites. Blockers
decided before it (warm admission, identity mismatch, the raw-manifest and canonical-readiness gates) stand.
The cap is keyed on the final evidence literal `decision == "retry_missing_forecast_output"`: the literal the stamp
reads at reservation, so "what is capped" and "what is counted" cannot drift apart. The literal is one named
constant in `accepted_submit_identity.py` beside `JOURNAL_PREDECESSOR_QUARANTINE_RETRY_DECISION`, a parallel of the
string the channel emits, with a test that pins them equal (the channel function and `scheduler_state_failure.py`
are not edited).
The pure ladder is unchanged, so its parity and direct-call tests are unchanged. Discovery scores every
non-terminal decision as a gap and needs no change: a capped cycle stays a gap and keeps its source's backfill slot,
exactly as a `permanent_failure_guard` cycle does (there is no breaker-style release).

**D4 — N = 2 is a constant, not a tunable.** Count 0 and 1 recompute; count >= 2 blocks. No env key.

**D5 — The blocked decision.** `blocked` / `missing_forecast_output_recompute_exhausted`. Evidence: the candidate's
terminal evidence plus `decision: blocked_missing_forecast_output_recompute_exhausted`, the reason,
`restart_stage: forecast`, `restart_from_stage: forecast`, `native_shud_resubmitted: false`,
`replacement_submitted: false`, `force_native_shud_rerun: false`, and `retry_policy` with
`automatic_retry_allowed: false`, `manual_retry_required: true`, `occurrences` (the count),
`occurrence_threshold` (2) and `recovery_runbook: failed-basin-retry`. The key names are the ones the operator
listing and the bounded pass summary already read. The candidate was merged with the recompute evidence before the
cap, and the blocked row is merged onto it key by key, so the row also keeps the recompute's
`retry_policy.attempt`, `retry_policy.retry_limit` and `retry_policy.override_reason` and its
`failure.retryable: true`: they say which channel was capped and that the ordinary budget was not read. The
listing shows that `attempt` and `retry_limit` beside `occurrences`. It does not carry the operator re-entry policy of the breaker: `confirm-operator-reentry`
accepts only the breaker's and the budget's decisions and would refuse this one. The literal is in neither
forced-resubmit whitelist, so nothing revives it into a submission. It joins `OPERATOR_ACTION_DECISIONS`.

**D6 — Precedence falls out of D3.** The forcing-package guard and the explicit top-level `permanent: true` (question
2) act inside the ladder; when either decides, the decision is not a recompute and the cap is not consulted. A
candidate at the cap whose forcing package is absent reads `missing_forcing_package_uri`: the repairable cause is
shown first. With a missing-forcing repair authorized, the repair policy turns that blocker into
`retry_repair_missing_forcing`; that retry is operator-gated, is not a recompute, and is neither stamped nor capped.

**D7 — No count, no cap.** A repository without the accessor, or a journal that cannot be read (`None`), leaves the
recompute decision as it is: fail toward liveness, as the quarantine breaker does. Pinned by a test.

**D8 — No reset.** The ruling is per candidate per cycle. The exit is the manual-retry marker
(`FileJournalRetryService.record_manual_repair`): it does not look at the scheduler decision, its lane runs before
the channel, its evidence literal is `manual_retry`, and its forecast master is not stamped. Where the marker
restarts is the #2600 rule, which this change does not touch (`_manual_retry_failed_stage_restart`): at the failed
downstream stage when the journal records the candidate's own forecast as succeeded (its hydro run in a durable
success status, or a succeeded forecast row naming its model or run), otherwise the full chain. The two rules read
different evidence — the channel reads the hydro status and the output reference, the marker reads the forecast
rows — so a capped candidate whose forecast rows succeeded is restarted downstream only, and no operator command
forces a native forecast rerun for it. For a failure of the cohort's model-less `state_save_qc` row the marker
targets the cohort master and re-runs every member. If the geometry returns after a manual rerun, the candidate is
blocked again and needs the operator again.

**D9 — Deploy boundary.** Masters written before the deploy have no stamp and count as zero.
`ACCEPTED_SUBMIT_CONTRACT_VERSION` does not move: the budget re-entry stamp was added without moving it, and a
legacy row normalizes to an empty list. A later upsert of a legacy row passes the frozen-field check.

**D10 — The retry budget is still not read (#1161).** A candidate with an exhausted downstream budget and a count
below two is still recomputed.

## Sketch seams under test

1. Reservation: basins with and without the recompute decision in one cohort -> the master's stamp lists exactly the
   recompute models; a cohort with none -> empty list.
2. Journal round trip: the stamp survives the closed constructor, an ordinary upsert, a status reconcile and a
   reclaim; a divergent later value is refused; a legacy row without the field upserts and counts as zero.
3. Count: stamped masters of other cycles, other models, per-model terminal copies and unstamped masters are not
   counted; two stamped masters of one cycle and model count two; a released reservation counts.
4. One invocation, one stamp: with the production retry service wired, an inline forecast retry and a nested partial
   retry leave exactly one stamped master; a second invocation stamps a second.
5. End to end on a real file journal: recompute decision -> reservation -> count 1 -> recompute -> count 2 ->
   blocked. No mocked count in this test.
6. Cap placement: the first decision and both post-sync re-decisions; with and without strict warm start; the
   forcing guard wins over the cap; the top-level `permanent: true` wins over the cap; a manual-retry marker at the
   cap still yields the manual retry; an exhausted budget below the cap still recomputes.
7. No accessor / `None` count -> recompute.
8. Operator listing and the no-progress observation of the new blocked row.

## Risks

- **A closed set forgotten.** The constructor drops unknown keys silently, so a mocked count stays green while the
  stamp never reaches disk. Mitigation: seam 5 and the mutation that removes the field from the constructor.
- **A path around the cap.** The decider is called at three places in `scheduler_candidates.py`. Closed by D3 and
  the post-sync tests.
- **Over-counting inside one invocation.** Closed by D2; the tests wire the production retry service, because the
  default test helper has none and would pin "one stamp" for the wrong reason.
- **A blocked state with no exit.** The marker is the exit (D8); the runbook says so, and seam 6 pins that the
  marker lane is not capped, using the real `record_manual_repair`.
- **A writer on old code during the deploy** could drop the field through the closed constructor on an upsert. The
  deploy is at a pass boundary; an undercount from a writer on old code is the safe direction.
