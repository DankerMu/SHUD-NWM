# A cancelled-row block names the row and the run to mark (#3600)

## Why

A candidate whose pipeline (or hydro run) is `cancelled` is blocked as `cancelled_manual_retry_required` (reason `manual_retry_required_after_cancelled`) until an operator marks the run for a manual retry. Since #3574 (`attribute-cohort-convert-failure-to-members`) a model-less execution cohort's cancelled convert row holds **every** member of the cycle that way. The run to mark is the cohort's run — but the blocked row does not name it: `_cancelled_state_evidence` (`services/orchestrator/scheduler_state_failure.py`) writes `identity.run_id` = the candidate's own run id, which is not the cohort run, and neither `pipeline_job_id` nor `cohort_run_id`. The operator has to find the cancelled row in the journal's `pipeline-jobs/` records. The permanent-failure rung (#3574) and `blocked_cohort_membership_unprovable` already name their row; the cancelled rung is the one left.

The manual-retry tool already accepts a cancelled run (`services/orchestrator/retry.py::MANUAL_RETRY_SOURCE_STATUSES`).

## What changes

`services/orchestrator/scheduler_state_failure.py` only; additions to the evidence, no decision changes.

1. `_cancelled_state_evidence` adds the two top-level keys the permanent-failure rung writes, read from the **current cancelled job row** of the candidate's state: among the cancelled rows that are not repaired-stage evidence and that **no later row of their own canonical stage follows**, the latest by the terminal sort key `_latest_failed_job_for_stage` uses. A cancelled row that was since re-run — by a retry successor or under another run (a cohort re-dispatched under a full-chain run gets no repaired annotation) — is not named: marking its run would reach a target the manual-retry check treats as stale. The rung also fires on `hydro_status` alone and precedes the retry-failed rung, so such an old cancelled row can be in the state while the rung fires for another reason; the permanent-failure rung avoids the same trap by restricting itself to the state's failed stage.
   - `pipeline_job_id` — that row's job id, when it has one;
   - `cohort_run_id` — that row's run id, when it is a cycle-scope cohort run (`CYCLE_COHORT_RUN_ID_RE`; a one-model override cohort and a bare `cycle_<source>_<stamp>` run included).
2. No such row: neither key is written.
3. The row lookup is a small sibling helper of `_latest_failed_job_for_stage` (a status-set parameter cannot express "not followed by a later row of its stage"); the permanent-failure rung's lookup is not touched, and `FAILED_PIPELINE_STATUSES` is **not** extended (it is read by failure predicates elsewhere).
4. Existing keys are unchanged (`identity.run_id` stays the candidate's run id; `retry_policy`, `terminal_status`, …). `_BOUNDED_CANDIDATE_STATE_EVIDENCE_KEYS` already keeps both keys for every decision; no change expected there — a test proves the cancelled rows keep them in a summarized pass.

## Must preserve

- The decision, its reason and every existing evidence key and value of the cancelled rung; the order of the rungs.
- Every other rung's evidence, byte for byte (the helper change must not move which row the permanent-failure rung names).
- `tests/test_scheduler_permanent_convert_failure.py::test_c5_…` asserts today that the cancelled rung names neither key ("#3600 adds them"): those two assertions are reversed by this change; no other existing assertion changes.

## Out of scope

The manual-retry tool; the cancelled rung's decision; #3595; the stall probe; the operator listing (it lists `cancelled_manual_retry_required` already).

## Triage

Fixture level: compact. Risk packs: Legacy compatibility (evidence consumers, pinned tests); Observability (operator-facing evidence). Not selected: Scheduling behaviour (no decision changes), Data correctness, Concurrency, Secrets (job and run ids are already in the journal and in the permanent-failure evidence).
Suggested fixture level: compact. Minimal mergeable slice: atomic.
