## MODIFIED Requirements

### Requirement: Cohort runtime identity cross-check SHALL treat absent hydro_run identity fields as not-stored, not as mismatched

The file-journal runtime identity cross-check SHALL, for accepted-submit forecast cohorts (`forecast_cohort_runtime_identity_matches`) and for each cohort member, continue to require a per-model `hydro_run` row in the same source and cycle that strictly matches on `run_id`, `model_id`, `scenario_id`, `source_id`, and `cycle_time`. For `candidate_id` and `basin_id` the check SHALL compare strictly when the `hydro_run` row carries a value, and SHALL skip the field — without failing the check — when the row's value is absent (`None`), because not every row carries them: the historical import (`append_historical_hydro_run`, driven by the state-migration tool) does not write these two fields, and rows written before #3508 by the removed legacy writer may lack them, while the cycle path's writer (`create_hydro_run_from_basin`) always persists both; a present-but-different value SHALL remain fatal for these two fields.

The check SHALL NOT compare `array_task_id` or `submission_attempt` at all. An array task id is the index a member occupied within a single array submission and is frozen on the `hydro_run` row at the submission that created it, so it is not stable across submissions when membership changes. The attempt number is likewise frozen on a successful per-model row while reclaim advances the accepted-submit master to a new attempt. Both fields SHALL remain persisted as lineage evidence for the submission that wrote the row, but neither is cross-submission equality identity.

The cohort-member side SHALL remain fully strict, and the reconcile-side gates (exact master Slurm id, ownership user/account, stage-family job name, comment-when-stored, and the task-id mapping against current `cohort_members`) SHALL be unchanged. Those gates draw their submission identity from the current durable master and live accounting rather than from frozen per-model lineage.

#### Scenario: A renumbered member set no longer fails the cohort

- **WHEN** a cohort is submitted whose member set differs from an earlier submission for the same source and cycle, so that members' array task indices are renumbered, and each member's per-model `hydro_run` row still carries the array task id written by that earlier submission, and every stable identity field agrees
- **THEN** the runtime identity cross-check SHALL pass, and restart reconcile SHALL NOT record `identity_mismatch_blocked` or `identity_mismatch_released` on the basis of the array task id

#### Scenario: A reclaimed cohort accepts frozen prior-attempt rows

- **WHEN** the current accepted-submit master is on submission attempt 2 and every otherwise matching successful per-model `hydro_run` row remains frozen at submission attempt 1
- **THEN** the runtime identity cross-check SHALL pass and SHALL NOT block the cohort on the attempt number alone

#### Scenario: Present-but-different sibling fields still block

- **WHEN** a per-model `hydro_run` row carries a non-absent `candidate_id` or `basin_id` that differs from the cohort member's value
- **THEN** the runtime identity cross-check SHALL fail and terminal restart reconcile SHALL record `identity_mismatch_blocked` with reason `runtime_identity_mismatch` and zero durable writes

#### Scenario: Strict fields stay strict when degradable fields are absent

- **WHEN** a per-model `hydro_run` row has absent `candidate_id` and `basin_id` but disagrees with the cohort member on `run_id`, `model_id`, `scenario_id`, `source_id`, or `cycle_time` — or the row is missing entirely
- **THEN** the runtime identity cross-check SHALL fail; tolerating frozen array/attempt lineage SHALL NOT weaken any stable identity field

#### Scenario: Production-shaped hydro_run rows reconcile to matched_bound

- **WHEN** an inflight forecast cohort's per-model `hydro_run` rows carry `None` for `candidate_id` and `basin_id` and `sacct` returns a terminal master record passing all reconcile-side identity gates with complete task accounting
- **THEN** restart reconcile SHALL record a `terminal` outcome with reconciliation decision `matched_bound` and project the per-task outcomes, instead of recording `identity_mismatch_blocked`
