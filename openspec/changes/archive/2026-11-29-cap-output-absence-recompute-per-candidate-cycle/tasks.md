# Tasks: the output-absence recompute has a cap of its own (#3478, question 1)

Fixture level: `expanded`. Risk packs: state-machine (scheduler decision), durable-contract (a new field on the
accepted-submit master row of the file journal), operator-surface (a new blocked decision), mock-vs-real parity (the
test chain helper wires no retry service; production does).

## Must preserve

- The pure ladder (`_candidate_state_decision`), `scheduler_state_failure.py` (the channel function, its approved
  code set, its module constants), the forcing-package guard and the top-level `permanent: true` rule of question 2
  are not edited. Every existing test of them stays green with unchanged assertions.
- The retry budget is not read by the cap: `test_downstream_qc_failure_without_forecast_output_recomputes_forecast`
  (exhausted budget, pipeline status `permanently_failed`, no stamped master) still submits from `forecast`.
- The quarantine and budget re-entry stamps, their counts, the breaker and the confirmation flow are unchanged. No
  existing assertion about the master's field sets, the upsert merge set or the closed constructor changes.
- `ACCEPTED_SUBMIT_MASTER_IMMUTABLE_FIELDS` (the reclaim identity) is not extended. A reclaim of a stamped master
  still matches.
- `ACCEPTED_SUBMIT_CONTRACT_VERSION` does not move. A journal row written before this change (no stamp field) reads,
  upserts, reconciles, reclaims and counts as before.
- Discovery's completion scoring is unchanged.
- No `ruff format`; no reformatting of untouched lines; the untracked `openspec/config.yaml` is not committed.

## 1. The stamp (`accepted_submit_identity.py`, `chain_types.py`, `chain_forecast_orchestrator_cycle.py`)

- [x] 1.1 In `accepted_submit_identity.py`: the field constant `missing_output_recompute_model_ids`; a named
      constant for the decision literal `retry_missing_forecast_output` beside
      `JOURNAL_PREDECESSOR_QUARANTINE_RETRY_DECISION` (a parallel of the string the channel emits; a test pins the
      two equal by reading the channel's evidence); a projection over the reserved basins: the model ids whose
      `state_evidence.decision` is that literal, in basin order, no duplicates, empty when none.
- [x] 1.2 An invocation-local set on `CycleOrchestrationContext` (never persisted; the shape of
      `forced_resubmit_veto` / `inherited_retry_attempt_floors`). The reservation of a forecast cohort master
      records the projected models that are not yet in the set, and adds them after the reservation row is
      written by this pass. An inline forecast retry and a nested partial retry of the same invocation therefore
      record an empty list. No child context exists: the inline retry loop and the nested partial retry reuse the
      one context `orchestrate_cycle` builds (the nested retry only reassigns `context.active_basins`). The set is
      declared with `field(default_factory=set)` and is NOT cleared in the nested retry's `finally` block (unlike
      `inherited_retry_attempt_floors`).
- [x] 1.3 The field joins `ACCEPTED_SUBMIT_MASTER_ORDINARY_UPSERT_FIELDS` beside the quarantine stamp, and the
      evidence normalizer, with the same list shape and the same treatment of a malformed value. It does NOT join
      `ACCEPTED_SUBMIT_MASTER_IMMUTABLE_FIELDS`.
- [x] 1.4 `file_orchestration_journal.py`: the upsert merge set and the closed row constructor carry the field.

## 2. The count (`services/orchestrator/file_orchestration_journal.py`)

- [x] 2.1 `missing_output_recompute_count(source_id, cycle_time, model_id) -> int | None`: the cohort masters of the
      cycle whose stamp names the model, whatever their status; `None` when the journal cannot be read. Built on
      the existing stamped-master filter with its `provenance_field` parameter.
- [x] 2.2 Any new top-level function of a journal module is entered in `tests/fixtures/file_journal_cluster_map.json`.

## 3. Tests of stamp and count

- [x] 3.1 Seam 1 of design.md (mixed cohort, empty cohort); the decision constant equals the channel's literal.
- [x] 3.2 Seam 2: round trip through the constructor, an ordinary upsert, a status reconcile and a reclaim (the
      reclaim keeps the first stamp and still matches); a divergent later value is refused; a malformed stored
      value behaves as the quarantine stamp's does; a legacy row without the field upserts and counts zero.
- [x] 3.3 Seam 3: other cycle, other model, per-model terminal copy, unstamped master, quarantine-stamped master are
      not counted; two stamped masters count two; a released reservation counts; an unreadable journal gives `None`.
- [x] 3.4 Seam 4, with the production retry service wired (`FileJournalRetryService`, as `scheduler_core.py` does;
      the default test helper has none; the test builds its `RetryConfig(max_retries=1, backoff_schedule=[0])`
      itself instead of reading settings, so it does not wait): (a) the recompute's forecast master fails once with `NODE_FAILURE`, the
      inline retry succeeds -> exactly one stamped master; (b) the forecast array partially fails with the
      recompute model in the failed subset, nested retry -> exactly one stamped master; (c) a second chain
      invocation with the recompute decision stamps a second master.

## 4. The cap (`services/orchestrator/scheduler_candidates.py`)

- [x] 4.1 A threshold constant (2) and one function: given the active repository, the candidate and the final state
      decision, return the blocked decision of design.md D5 when the decision's evidence literal is the recompute
      and the count is at or above the threshold; otherwise return the decision unchanged. No accessor or a `None`
      count: unchanged.
- [x] 4.2 The function is applied once, immediately before the final `blocked` check of the candidate loop: the only
      point the three decider results converge on with no rewrite after them (the first decision through the
      strict-warm-start rewrites; the two re-decisions after a Slurm status sync, which skip those rewrites).
      Blockers decided before it stand. If the source shows another convergence point is the right one, report it
      instead of bending the placement.
- [x] 4.3 The blocked evidence is the candidate's terminal evidence plus
      `decision: blocked_missing_forecast_output_recompute_exhausted`,
      `reason: missing_forecast_output_recompute_exhausted`, `restart_stage: forecast`,
      `restart_from_stage: forecast`, `native_shud_resubmitted: false`, `replacement_submitted: false`,
      `force_native_shud_rerun: false`,
      `retry_policy: {automatic_retry_allowed: false, manual_retry_required: true, occurrences: <count>,
      occurrence_threshold: 2, recovery_runbook: failed-basin-retry}`. It does NOT spread the operator re-entry
      policy of the breaker. Neither forced-resubmit whitelist (`chain_forced_resubmit.py`,
      `chain_runtime_utils.py`) contains the literal; a test pins that.

## 5. Tests of the cap (`tests/test_production_scheduler.py`)

- [x] 5.1 End to end on a real file journal, no mocked count (seam 5): the recompute geometry; the first evaluation
      recomputes and its reservation stamps the master; with one and then two stamped masters in the journal the
      next evaluation recomputes, then blocks with `missing_forecast_output_recompute_exhausted`; the blocked
      candidate is listed in the pass's blocked candidates and nothing is submitted for it.
- [x] 5.2 Count 0 and 1 -> recompute; 2 and 3 -> blocked; evidence carries `retry_policy.occurrences` and
      `retry_policy.occurrence_threshold`.
- [x] 5.3 Both lanes: without strict warm start and with it.
- [x] 5.4 At the cap with the recorded forcing package absent -> `missing_forcing_package_uri`, not the cap's reason.
- [x] 5.5 At the cap with top-level `permanent: true` -> the question-2 outcome, not the cap's reason.
- [x] 5.6 At the cap, a marker written by the real `FileJournalRetryService.record_manual_repair` -> the next
      evaluation is `manual_retry_requested`, not blocked, and it moves no count. On the test's geometry the
      journal records the forecast as succeeded, so the marker restarts at `state_save_qc` (the #2600 rule) and
      reserves no forecast master; that a forecast master reserved for a non-recompute decision carries an empty
      stamp is pinned by the empty-cohort case of 3.1.
- [x] 5.7 Below the cap with an exhausted downstream budget -> still recomputed (the existing live test's geometry,
      plus one stamped master).
- [x] 5.8 Repository without the accessor, and accessor returning `None` -> recompute.
- [x] 5.9 A decision that is not the recompute (an ordinary failure retry, a quarantine retry) with two stamped
      masters in the journal is not touched by the cap.
- [x] 5.10 The no-progress adapter observes the blocked row as `blocked:missing_forecast_output_recompute_exhausted`.
- [x] 5.11 A candidate first decided `skip` / `active_slurm_job` whose status sync turns the downstream job terminal,
      so the re-decision is the recompute, with two stamped masters -> `blocked` /
      `missing_forecast_output_recompute_exhausted`. One case per re-decision site.

## 6. Operator surface (`services/orchestrator/operator_action_listing.py`)

- [x] 6.1 `blocked_missing_forecast_output_recompute_exhausted` joins `OPERATOR_ACTION_DECISIONS`, the help text and
      whatever per-decision text the listing prints; the tests that enumerate the set are extended; the listing
      shows the count (`retry_policy.occurrences`).

## 7. Mutations (each applied, shown red, reverted by hand)

- [x] 7.1 The field removed from the closed row constructor: 5.1 red (and 3.2), while 5.2 (if its count is supplied
      by a fake) stays green — say which tests stayed green.
- [x] 7.2 The field removed from the upsert merge set in `file_orchestration_journal.py`: the "divergent later value
      is refused" case of 3.2 red (the divergent value is silently kept or dropped). The field removed from
      `ACCEPTED_SUBMIT_MASTER_ORDINARY_UPSERT_FIELDS`: the same refusal red. Name the actual red lines.
- [x] 7.3 The reservation does not write the stamp: 5.1 red.
- [x] 7.4 Threshold 3: 5.1 and the count-2 case of 5.2 red. Comparison `>` instead of `>=`: the count-2 case red.
- [x] 7.5 The cap placed right after the strict-warm-start rewrites instead of before the final `blocked` check:
      5.11 red. The cap placed inside the strict-warm-start-only block: the non-strict case of 5.3 red.
- [x] 7.6 The cap applied to every retry decision instead of the recompute literal: 5.9 red.
- [x] 7.7 `None` treated as "at the cap": 5.8 red.
- [x] 7.8 The count also taking quarantine-stamped masters: 3.3 red.
- [x] 7.9 The invocation-local guard removed (every reservation stamps): 3.4 (a) and (b) red.
- [x] 7.10 The field added to `ACCEPTED_SUBMIT_MASTER_IMMUTABLE_FIELDS`: the reclaim case of 3.2 red (or name what
      catches it; if nothing does, add the pin).

## 8. Runbooks (orchestrator)

- [x] 8.1 `docs/runbooks/scheduler-dbfree-typed-reasons.md`: the reason, what it means, what to check (why the
      forecast output is not durable), that the cycle stays a gap and keeps its source's backfill slot like a
      `permanent_failure_guard` cycle, and the exit: the manual-retry marker, which restarts at the failed stage
      when the journal records the candidate's own forecast as succeeded and otherwise re-runs the full chain
      (the #2600 rule), and which, for a failure of the cohort's model-less `state_save_qc` row, targets the
      cohort master and re-runs every member. `confirm-operator-reentry` does not accept this decision.
- [x] 8.2 `docs/runbooks/failed-basin-retry.md`: one entry in the place that lists blocked reasons needing a manual
      retry.
- [x] 8.3 `docs/runbooks/node22-control-plane-manual-recovery.md`: one row in the decision table.

## 9. Archive

- [x] 9.1 `openspec archive cap-output-absence-recompute-per-candidate-cycle --yes` in the final push;
      `openspec validate --specs --strict --no-interactive` still exits 0.

## Evidence Floor

- `uv run pytest -q` on every test file that imports a touched module, green locally and on node-27. No real-DB run:
  the file journal is database-free.
- The mutation table of section 7 with one red line each.
- `uv run ruff check --no-cache .`; `openspec validate cap-output-absence-recompute-per-candidate-cycle --strict
  --no-interactive`; `openspec validate --specs --strict --no-interactive` after the archive; markdownlint on the
  edited runbook pages; the hard gate's finding and failing counts before and after.
