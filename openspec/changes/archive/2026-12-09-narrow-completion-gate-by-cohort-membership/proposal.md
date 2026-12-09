# Narrow the completion gate by recorded cohort membership (#3609)

## Why

A cycle's downstream stages run once per execution cohort, and a model-less cohort row records its members (#2603). The candidate state reads such a row by that membership: a sibling cohort's row (`non_member`) is dropped, and in a partially failed member row a model whose own array task succeeded is read as succeeded. The file journal's completion gate `has_completed_pipeline` did neither: every model-less completion row completed every candidate of the cycle. So for a model whose own one-model cohort's convert failed permanently, the sibling cohort's `state_save_qc` success answered "completed" at the gate while the candidate state answered `permanent_failure_guard` — two read surfaces, opposite answers for the same (model, cycle). Where completion scoring falls back to the gate (strict warm start not required for the cycle and no model has strict evidence), the cycle was scored complete: not selected, no blocked row, no alert, no forecast for that model.

Unreachable under the production template (strict required for every cycle); reachable when `NHMS_REQUIRE_FORECAST_WARM_START` is missing or, inside a `REQUIRED_FROM` bootstrap window, when no model of the cycle has strict evidence.

The capability spec states the old behaviour in so many words ("model-less cycle-scope cohort completion rows (which stay cycle-wide — every candidate completes through them)"), so the spec changes with the code.

## What changes

1. `has_completed_pipeline` (file journal) reads a model-less cohort completion row through the classifier and the member task-outcome rule that `candidate_state` already applies to the same rows:
   - `non_member` row → does not complete the candidate;
   - `member` row → completes the candidate when the row succeeded, and when the row ended partially failed while the candidate's own array task succeeded;
   - a row of the bare cycle run id, a row without recorded members, or with truncated / invalid membership → unchanged (cycle-wide).
2. The second half of rule 1's `member` leg is needed, not optional: a nested retry of a partially failed array stage is narrowed to the failed members and records only them, so for the survivors the retry row is a `non_member` row. Without the task-outcome rule the survivors would lose their completion at the gate (review finding on the first cut).
3. Consequence, stated: in a partially failed row with **no** retry, members whose own task succeeded now answer "completed" at the gate (before: not completed); the member whose task failed still answers "not completed". This moves the gate to the candidate state's answer.

## Must preserve

- The shared row-match predicate and the duplicate-submission gates (`has_active_pipeline`, `active_slurm_jobs`): unchanged (#1302 / #1472).
- Another model's NAMED exact cycle-run row never completes the candidate (#1302): unchanged.
- Rows without recorded members (journals written before members were recorded): unchanged.
- The decision ladder is not shared: the gate still does not look at whether a completion row is superseded.

## Out of scope

- The per-model `continue` in completion scoring's first branch (a model without provider evidence is not scored).
- The remaining disagreement for `unwitnessed` / `incomplete` rows (gate: completed; candidate state: not terminal).

## Risk

`db-free`, `compute`; fixture level standard. The dangerous direction is a finished model losing its completion; covered by rule 2 and its tests.
