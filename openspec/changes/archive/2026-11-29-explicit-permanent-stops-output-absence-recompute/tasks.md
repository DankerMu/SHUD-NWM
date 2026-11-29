# Tasks: an explicit top-level `permanent: true` stops the output-absence recompute (#3478, question 2)

Fixture level: `core`. Risk packs: state-machine (a rung of the scheduler decision ladder).

## Must preserve

- Every existing test of the channel stays green with its assertions unchanged: the `test_output_absence_recompute_*`
  tests, `test_missing_forecast_output_recompute_channel_is_unchanged` (all four codes, `OUT_OF_MEMORY` included),
  `test_out_of_memory_downstream_failure_without_forecast_output_still_recomputes_forecast`,
  `test_code_outside_the_approved_set_is_not_recomputed_without_forecast_output`, and the live-pass test of the
  scenario "An exhausted downstream budget does not mask the missing forecast output",
  `test_downstream_qc_failure_without_forecast_output_recomputes_forecast` (pipeline status `permanently_failed`,
  still submitted from `forecast`).
- The condition reads the state's own top-level `permanent` key with `is True`, exactly as `_failure_policy_payload`
  reads it. It does not read `failure["permanent"]` (the classification, which the downstream-resume channel reads
  and which is also true for `OUT_OF_MEMORY` and for an exhausted budget), `limit_exhausted`, the retry count or the
  pipeline status.
- The approved code set, the evidence the channel emits when it does fire, the forcing-package guard and the order
  of the ladder's rungs are unchanged.
- In both MODIFIED requirements every existing scenario is carried over byte for byte, except the WHEN of
  "Model-package refresh and output-absence recompute rulings unchanged", which gains one condition.
- The untracked `openspec/config.yaml` is not committed.

## 1. Channel (`services/orchestrator/scheduler_state_failure.py`)

- [x] 1.1 `_missing_forecast_output_recompute_evidence` returns `None` when `state.get("permanent") is True`, before
      it builds its evidence. The comment above the code-set check is extended by one sentence saying what the
      explicit key is and that it is not the shared permanence judgement.

## 2. Tests (`tests/test_production_scheduler.py`)

- [x] 2.1 A recompute-geometry state (`_out_of_memory_failure_state`, failed stage `state_save_qc`, code
      `NODE_FAILURE`, no durable output, forcing package present) with top-level `permanent: True`: the ladder's
      decision is `blocked` / `permanent_failure_guard`, and its evidence does not carry
      `decision: retry_missing_forecast_output`. Asserted on `_candidate_state_decision`, not only on the channel
      function.
- [x] 2.2 The same with `retryable: True` beside `permanent: True` (the pair the sibling test uses): still blocked.
- [x] 2.3 The same geometry with top-level `permanent: False`, and with the key absent: still
      `recompute_forecast_after_missing_output` (the second is covered by existing tests; name which). Also with
      the non-boolean `permanent: "true"`: still recomputed (the key is read as the boolean `true`).
- [x] 2.4 Parametrized over the four downstream stages. `parse`, `state_save_qc` and `publish` give `blocked` /
      `permanent_failure_guard`. `copyback` (the helper records no copyback source) gives `blocked` /
      `missing_copyback_source`, with the artifact guard naming the planned decision of the ordinary failure retry,
      not `retry_missing_forecast_output`. None of the four produces `retry_missing_forecast_output`. If the ladder
      returns something else for a stage, the test is not bent: report it.
- [x] 2.5 The marker with the recorded forcing package absent (the empty store of
      `test_output_absence_recompute_is_blocked_when_the_recorded_forcing_package_is_absent`), failed stage
      `state_save_qc`: `blocked` / `permanent_failure_guard`, and not `missing_forcing_package_uri`. This pins that
      the check sits in the channel, before its restart is offered to the upstream-artifact guard.

## 3. Mutations (each applied, shown red, reverted by hand)

- [x] 3.1 The early return removed: 2.1, 2.2, 2.4 and 2.5 red.
- [x] 3.2 The condition changed to `failure["permanent"]` (the classification): existing tests red — expected
      `test_missing_forecast_output_recompute_channel_is_unchanged[OUT_OF_MEMORY]`,
      `test_out_of_memory_downstream_failure_without_forecast_output_still_recomputes_forecast` and
      `test_downstream_qc_failure_without_forecast_output_recomputes_forecast`. Name the ones that actually go red.
- [x] 3.3 The condition changed to plain truthiness of `state.get("permanent")`: the `permanent: "true"` case of
      2.3 red.
- [x] 3.4 The check moved out of the channel to the ladder, after the upstream-artifact guard of the recompute
      (`scheduler_state_decision.py`, the block that calls the channel): 2.5 red.

## 4. Archive

- [x] 4.1 `openspec archive explicit-permanent-stops-output-absence-recompute --yes` in the final push.

## Evidence Floor

- `uv run pytest -q tests/test_production_scheduler.py` and every other test file that imports
  `scheduler_state_failure` or `scheduler_state_decision`, green locally and on node-27.
- The mutation table of section 3 with one red line each.
- `uv run ruff check --no-cache .`; `openspec validate explicit-permanent-stops-output-absence-recompute --strict
  --no-interactive`; markdownlint on the change; the hard gate's finding and failing counts before and after.
