# job-retry-mechanism defines the output-absence recompute channel (#3469)

Part of epic #3217. Fixture level: `standard`. Risk packs: none (specification and tests; no product code).

## Why

Issue #3430 removed the active change `fix-node22-keliya-forecast-output-recompute`: it could not be archived as
written. Two of its three scenarios describe behaviour the scheduler has today, and the owner decided on
2026-11-28 that they go into the main spec.

The main spec already records the behaviour, but only as an exception. "Pre-Guard Evidence Channels Consult
Permanence" lists "Output-absence recompute (ruled in #1161)" among the channels exempt from the permanence
consultation and from the retry budget, and one scenario says the channel "SHALL behave exactly as before this
change". No requirement says what the channel is: which failed stages and codes select it, what it emits, and
that the upstream-artifact guard can turn its decision into a blocker. The decision, reason and classifier
literals occur in no main spec.

The removed scenarios are not pasted. They disagree with the code in three places:

| Removed text | Code (`services/orchestrator/scheduler_state_failure.py:528-594`) |
|---|---|
| "fails with a transient runtime error" | an approved code set that includes `OUT_OF_MEMORY` and three `*_TASK_FAILED` codes, plus the transient retry reason codes |
| "a failed downstream output-dependent stage such as `state_save_qc`" | four stages: `parse`, `state_save_qc`, `publish`, `copyback` |
| no mention of a guard | `services/orchestrator/scheduler_state_decision.py:394-406`: the upstream-artifact guard is applied to the decision and wins |

## What Changes

- `job-retry-mechanism`: one ADDED requirement, "Output-absence recompute restarts a downstream failure from the
  forecast stage", five scenarios. It refers to the exemption and to the guard requirement by title and does not
  repeat them; it fixes what "its approved code set" in the exemption means (the seven codes together with the
  transient retry-reason set) and says how it relates to the cohort scenario of
  `production-scheduler-orchestration` that has the same failure with durable output. No existing requirement is
  modified.
- `tests/test_production_scheduler.py`: tests for the clauses no test pins today. Every existing test that hits
  the channel uses failed stage `state_save_qc`; none feeds it a code outside both sets; none combines the
  recompute geometry with a missing forcing package.
- No product code changes.

## Not in this change

- **What bounds a repeated recompute.** The channel keeps no counter and reads no budget. When the recomputed
  forecast itself fails, the failure is a `forecast` failure and the forecast stage's own budget applies. When the
  forecast succeeds and the downstream stage fails again with the output still not durable, the channel emits the
  same decision again. The no-progress circuit counts blocked candidates only
  (`services/orchestrator/scheduler_no_progress.py`, `candidate_observations`), and a recompute is a submission, so
  nothing reports the repetition and nothing stops it. The existing exemption already says "the channel carries
  no budget gate" (#1161). This change describes the channel and adds no rule about repetition; the observation
  goes to the owner.
- **An explicit top-level `permanent: true`.** The channel overwrites it (`scheduler_state_failure.py:576-582`)
  and no test pins either outcome. Elsewhere the spec says the explicit key "still forces permanence", and the
  exemption grants the channel only the consultation and the budget. The new requirement therefore says in so
  many words that this case is not specified; the observation goes to the owner.
- **Earlier rungs of the ladder.** Skips for active or terminal states, the identity and cohort-membership
  blockers and the manual-retry marker are decided before the channel is consulted
  (`scheduler_state_decision.py:115-368`). The requirement names them as its condition and does not describe
  them.
- The removed change's third scenario ("all registered basins business-ready"): an acceptance statement about
  one production run, not a behaviour.
- The copyback leg of the upstream-artifact guard on a recompute decision: covered by the guard's own
  requirement, not restated here.
- Evidence fields no test pins (`restart_from_stage`, `stage`, `native_shud_resubmitted`,
  `durable_shud_output_reused`, `force_native_shud_rerun`, `missing_upstream`, `identity`): not named in the
  requirement.

## Impact

- Affected spec: `job-retry-mechanism` (additions only).
- Affected tests: `tests/test_production_scheduler.py` (additions only).
- No runtime, deployment or operator-procedure change.
