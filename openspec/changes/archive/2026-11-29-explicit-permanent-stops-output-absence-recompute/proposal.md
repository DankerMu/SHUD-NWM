# Proposal: an explicit top-level `permanent: true` stops the output-absence recompute (#3478, question 2)

## Why

The output-absence recompute channel (`_missing_forecast_output_recompute_evidence`,
`services/orchestrator/scheduler_state_failure.py`) rewrites the failure classification of every state it accepts to
`retryable: true, permanent: false`. It reads neither the classification's `permanent` nor the state's own top-level
`permanent` key. The classification part is ruled (#1161): an exhausted retry budget or a permanent code such as
`OUT_OF_MEMORY` does not stop a recompute. The top-level key is a different thing: it is an explicit marker that a
state carries only when something set it on purpose, the identity filter passes it through unchanged on the
ordinary path, and for the sibling downstream-resume channel it forces permanence
(`test_explicit_top_level_permanent_still_forces_permanence`). The recompute channel silently overrides it, and
`job-retry-mechanism` says the case "is not specified by this requirement".

Owner ruling of 2026-11-29 on #3478, question 2: honour it. The channel emits nothing when the state carries
top-level `permanent: true`, and the ladder falls through to the permanent-failure guard, as for the
downstream-resume channel.

No production path writes the key: the state projections are closed literals without it (`candidate_state_from_rows`,
the file journal's blocked state, the file providers), so it reaches the channel only from a hand-built state. No
state seen in production is expected to change its decision.

## What changes

- The channel returns nothing when `state.get("permanent") is True`. The test is on the state's own key, not on the
  classification's `permanent`: the classification is also permanent for `OUT_OF_MEMORY` and for an exhausted
  budget, and those still recompute (#1161, unchanged).
- `job-retry-mechanism`, requirement "Output-absence recompute restarts a downstream failure from the forecast
  stage": the "not specified" sentence is replaced by the ruled behaviour, and one scenario is added. The six
  existing scenarios are carried over byte for byte; a sentence says they describe a state without the key.
- `job-retry-mechanism`, requirement "Pre-Guard Evidence Channels Consult Permanence": the bullet that records the
  output-absence exemption and the WHEN of the scenario "Model-package refresh and output-absence recompute rulings
  unchanged" name the key, so neither reads as "the channel ignores it".
- For failed stage `copyback` the ladder's decision after the channel steps aside is the upstream-artifact check's
  (`missing_copyback_source` when no copyback source is recorded), not `permanent_failure_guard`; with an exhausted
  budget the guard's reason is `retry_limit_exhausted`. Both are existing behaviour of the later rungs; the scenario
  is written so that it does not claim otherwise.

## Out of scope

- Question 1 of #3478 (a cap of two recomputes per candidate per cycle): its own change, after this one.
- The approved code set, the forcing-package guard, the #1161 budget exemption, the pipeline status
  `permanently_failed` (still recomputed), and the no-progress circuit.

## Impact

- Code: one condition in `services/orchestrator/scheduler_state_failure.py`.
- Tests: `tests/test_production_scheduler.py`.
- Spec: `job-retry-mechanism` (two MODIFIED requirements).
- Deployment: the scheduler runs from the production checkout of the compute role; the change takes effect there
  only after that checkout is fast-forwarded, a separate production action.
