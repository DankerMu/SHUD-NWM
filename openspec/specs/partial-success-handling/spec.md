# partial-success-handling Specification

## Purpose
Define how a cycle proceeds when some basins fail inside an array stage: per-task result aggregation from `sacct`,
partial cycle states, re-indexed manifests that carry only succeeded basins forward (each entry's `task_id` is its new
position and its `original_task_id` is kept), a
cycle status reflecting the worst outcome, a per-basin breakdown in the pipeline status API, and publication limited
to basins that completed every stage.

## Requirements

### Requirement: Array job result aggregation

The orchestrator SHALL aggregate individual array task results after an array job completes, counting succeeded, failed, and cancelled tasks.

#### Scenario: All tasks succeed

- **WHEN** an array job with 10 tasks completes and sacct reports all 10 tasks as `COMPLETED`
- **THEN** the aggregated result MUST be: `succeeded=10, failed=0, cancelled=0`
- **THEN** the cycle MUST transition to the normal next state (e.g., `forcing_ready` after forcing_array)

#### Scenario: Some tasks fail, some succeed

- **WHEN** an array job with 10 tasks completes with 7 tasks `COMPLETED` and 3 tasks `FAILED`
- **THEN** the aggregated result MUST be: `succeeded=7, failed=3, cancelled=0`
- **THEN** the cycle MUST transition to the partial state (e.g., `forcing_ready_partial` after forcing_array)

#### Scenario: All tasks fail

- **WHEN** an array job with 10 tasks completes with all 10 tasks `FAILED`
- **THEN** the aggregated result MUST be: `succeeded=0, failed=10, cancelled=0`
- **THEN** the cycle MUST transition to the corresponding `failed_*` state (e.g., `failed_forcing`)

#### Scenario: sacct query for array task results

- **WHEN** the orchestrator queries results for array job `12345` with 10 tasks
- **THEN** the system MUST invoke `sacct --parsable2 --noheader --format=JobID,State,ExitCode --jobs=12345`
- **THEN** the system MUST parse lines matching `12345_[0-9]+` (array task lines) and ignore `12345.batch` / `12345.extern` lines
- **THEN** each task's State MUST be mapped to `succeeded`, `failed`, or `cancelled`

---

### Requirement: Partial state transitions

The cycle status machine SHALL support partial states that indicate mixed success across basins within an array stage.

#### Scenario: forcing_array partial success → forcing_ready_partial

- **WHEN** the forcing_array stage completes with at least one succeeded task and at least one failed task
- **THEN** the `met.forecast_cycle` status MUST transition to `forcing_ready_partial`
- **THEN** the next stage (shud_forecast_array) SHALL be submitted for the succeeded basins only

#### Scenario: parse_array partial success → parsed_partial

- **WHEN** the parse_array stage completes with mixed results
- **THEN** the `met.forecast_cycle` status MUST transition to `parsed_partial`
- **THEN** downstream stages SHALL only process the basins that succeeded in parse_array

#### Scenario: Partial state after already-partial input

- **WHEN** stage N received a partial manifest (e.g., 7 out of 10 basins) and 5 out of 7 succeed
- **THEN** the new partial count MUST reflect cumulative success: 5 basins remain
- **THEN** the cycle status MUST remain in a `_partial` state

---

### Requirement: Successful basins continue to next stage

When a stage completes with partial success, the next stage's manifest index SHALL only include basins that succeeded in the previous stage.

#### Scenario: Next stage manifest excludes failed basins

- **WHEN** forcing_array completes with tasks 0,1,2,4,5,7,8,9 succeeded and tasks 3,6 failed
- **THEN** the shud_forecast_array manifest index MUST contain only 8 entries (for succeeded basins)
- **THEN** the array submission MUST use `--array=0-7%{max_concurrent}` (re-indexed to 0-based)
- **THEN** the new manifest index MUST map task_id 0-7 to the 8 succeeded basins' original parameters

#### Scenario: Mapping from original basin to current task_id is preserved

- **WHEN** the next stage's manifest index is generated for partial-success basins
- **THEN** each entry MUST include `original_task_id` (the task_id from the previous stage) in addition to `task_id` (the new 0-based index)
- **THEN** this mapping SHALL enable tracing a basin's journey across stages

#### Scenario: Stage with only one surviving basin

- **WHEN** a partial result leaves only 1 basin succeeding
- **THEN** the next stage MUST submit a non-array job (single basin)
- **THEN** the manifest index MUST contain exactly 1 entry

---

### Requirement: Cycle status reflects worst-case across basins

The overall cycle status SHALL reflect the worst outcome across all basins, providing an at-a-glance summary of the cycle's health.

#### Scenario: All basins succeed through all stages → complete

- **WHEN** all basins complete all 7 stages successfully
- **THEN** the `met.forecast_cycle` status MUST transition to `complete`

#### Scenario: Some basins fail at any stage → remains at last _partial state

- **WHEN** some basins fail at any stage but at least one basin completes all stages
- **THEN** the `met.forecast_cycle` status MUST remain at the last `_partial` state (e.g., `parsed_partial`)
- **THEN** the cycle SHALL NOT transition to `complete` until ALL basins finish all stages or manual acknowledgment occurs
- **THEN** publish proceeds for the successful basins' products, but does not change the cycle status

#### Scenario: All basins fail at any stage → failed state

- **WHEN** all basins fail at any single stage
- **THEN** the `met.forecast_cycle` status MUST transition to the corresponding `failed_*` state
- **THEN** no downstream stages SHALL be submitted

---

### Requirement: API response includes per-basin status breakdown

The pipeline status API SHALL return per-basin status for each stage, enabling operators to identify which basins succeeded or failed.

#### Scenario: Per-basin breakdown in cycle status response

- **WHEN** a client queries `GET /api/v1/pipeline/status?source={source}&cycle_time={cycle_time}` (matching upstream §7)
- **THEN** the response MUST include a `stages` array with one entry per stage
- **THEN** each stage entry MUST include `stage_name`, `slurm_job_id`, `status`, and `basin_results`
- **THEN** `basin_results` MUST be an array of objects with: `basin_id`, `task_id`, `status` (succeeded/failed/cancelled), `exit_code`

#### Scenario: Partial stage shows per-basin detail

- **WHEN** forcing_array completed with 7 succeeded and 3 failed basins
- **THEN** the `forcing_array` stage entry MUST list all 10 basins in `basin_results`
- **THEN** the 7 succeeded basins MUST have `status="succeeded"` and `exit_code=0`
- **THEN** the 3 failed basins MUST have `status="failed"` and their respective `exit_code` values

#### Scenario: Non-array stages have single basin_result entry

- **WHEN** a non-array stage (e.g., `download`, `canonical`, `publish`) completes
- **THEN** `basin_results` MUST contain a single entry with `basin_id=null` (stage is not basin-specific)
- **THEN** the entry MUST include `status` and `exit_code`

---

### Requirement: Publish proceeds for successful basins; cycle status reflects partial state

The publish stage SHALL proceed for basins that have successfully completed all preceding stages. When partial success occurs at the publish stage, the cycle stays at `parsed_partial` — it does NOT transition to a `published` or `published_partial` state. The cycle transitions to `complete` only when ALL basins finish all stages; otherwise it stays at the last `_partial` state until manual acknowledgment or all basins complete.

#### Scenario: Publish proceeds for successful basins in partial cycle

- **WHEN** the publish stage runs after a partial cycle
- **THEN** the publish manifest MUST only include basins that succeeded in ALL of: `produce_forcing_array`, `run_shud_forecast_array`, `parse_output_array`
- **THEN** the published product metadata MUST list which basins are included and which are excluded
- **THEN** the cycle status MUST remain at `parsed_partial` (NOT transition to `complete` or any published state)

#### Scenario: Published basin count matches fully-completed count

- **WHEN** 10 basins started the cycle, 3 failed at `produce_forcing_array`, 1 failed at `parse_output_array`
- **THEN** the publish stage MUST process exactly 6 basins
- **THEN** the published product MUST contain data for exactly 6 basins
- **THEN** the cycle metadata MUST record: `total_basins=10, published_basins=6, excluded_basins=[list of 4 basin_ids with failure stage]`
- **THEN** the cycle status MUST remain at `parsed_partial`

#### Scenario: No basins survive to publish

- **WHEN** all basins have failed at various stages and no basin completed `parse_output_array`
- **THEN** the publish stage MUST NOT be submitted
- **THEN** the cycle status MUST be set to a `failed_*` state corresponding to the latest stage with failures
- **THEN** an `ops.pipeline_event` MUST be recorded with message `"No basins available for publish; cycle failed"`

### Requirement: A resumed array stage SHALL settle a failed or cancelled master in the pass that observes it

When a scheduler pass resumes an array stage other than the forecast cohort stage (forcing, parse, state_save_qc) from an existing pipeline-job row that is bound to a Slurm job (the row is not re-submitted; the pass polls the bound job, or finds the row already terminal), the outcome of a `failed` or `cancelled` master SHALL be settled in that pass and, for a row this pass settles, SHALL feed the same decisions as on the pass that submitted the job.

**Task order.** Per-task results are mapped to basins by task id, and a resumed pass receives its basins in the order of that pass. Before the per-task results of a resumed row are mapped to basins for a `failed` master, or for a row that is already `partially_failed`, the current basins SHALL be put in the task order the row recorded when the job was submitted (its cohort members), as is already done for a resumed forcing row that is not terminal. For a row already `partially_failed` this applies only when its recorded members are exactly the current basins; otherwise its results are mapped as before this requirement. When a `failed` master's row records no members, or the recorded members are not exactly the current basins, the `failed` master SHALL NOT be aggregated: a row this pass polled to the terminal state is written with the master's status and the gateway's evidence, a row already terminal is left as its writer recorded it, and the stage result is the whole-stage outcome. A forcing row that is not terminal and whose recorded member identity does not match the current basins is not polled at all; it keeps its existing identity-mismatch outcome (`reconcile_unverified`). (A resumed master that succeeded is aggregated as before this requirement.)

**A `failed` master** SHALL be aggregated per task as after a fresh submission, because the gateway reports an array master `failed` once every task has ended and at least one of them failed:

- the row's status SHALL be the aggregated status (`partially_failed` when at least one task succeeded and at least one did not; `failed` when none succeeded; `succeeded` when every task succeeded, as after a fresh submission), its error code and message SHALL be the aggregation's, falling back to the master's when the aggregation has none, and the stage result returned to the stage loop SHALL carry the recorded status, error code, error message and the per-task results;
- when the per-task accounting cannot be obtained, the row SHALL be `failed` with the master's error code, and the accounting gap SHALL be recorded as it is after a fresh submission;
- a `partially_failed` result SHALL take the partial path of the stage loop (per-task outcomes recorded; when the retry decision grants a retry, the resubmitted array holds exactly the basins that did not succeed, and the basins that succeeded continue), and a `failed` result SHALL reach the retry decision with the recorded error code, so that a failure whose code is transient is retried and not classified as an unknown failure because the code was missing.

**A `cancelled` master** SHALL stay `cancelled`, even when some of its tasks succeeded: the row SHALL be written `cancelled` in that pass with the gateway's exit code, finish time and log reference (and error code when the gateway reports one); it SHALL NOT be aggregated, and the stage loop SHALL NOT schedule an automatic retry for it in that pass. This narrows "Array job result aggregation" for a master resumed from its bound row. The basins of that array, including those whose tasks succeeded, do not advance in the cycle until the stage is retried; later passes treat the row as any other `cancelled` row, which the scheduler's failure rules do not retry automatically (`job-retry-mechanism`). A cancellation is normally an operator's decision, and an automatic retry would undo it. (After a fresh submission a cancelled master is still aggregated like any other terminal master; this requirement does not change that path.)

**Not aggregated on resume:** a row whose status is `submission_failed` or `permanently_failed` (there is no Slurm job to account for); a row or a poll result that carries error code `SLURM_JOB_TIMEOUT`, whether this pass's poll timed out or an earlier pass's timeout handling wrote the row (the Slurm job may still be running); and a row whose status is `reconcile_unverified`, for which the resumed pass neither aggregates nor writes a master its poll finds `failed` or `cancelled` (reconcile settles it; a master found `succeeded` is aggregated as before this requirement). The stage result of a poll that timed out SHALL carry the status, `SLURM_JOB_TIMEOUT` and message the timeout handling recorded.

**A row already terminal before the pass.** A row already `failed` (for example written by restart reconcile with the error code of the Slurm state) SHALL still be aggregated, subject to the rules above, so that a partial failure is recognised: when the aggregation says `partially_failed` the row SHALL be rewritten to `partially_failed`, taking the aggregation's error code, and the time of the pass as its finish time when the row records none; any other aggregated status leaves the row unchanged, with no status write and no additional status-change event. A row that stays `failed` keeps the error code its writer recorded, and the retry decision reads that code; it can differ from the code the aggregation would have given on the pass that polled the job (the Slurm state mapping against the aggregation's per-task code). That difference is not changed by this requirement. A row already `cancelled` SHALL be left as it is.

The forecast cohort stage is outside this requirement and keeps its accepted-submit projection.

#### Scenario: A resumed array whose master failed with some tasks succeeded

- **WHEN** a pass resumes a non-terminal forcing, parse or state_save_qc array row bound to a Slurm job, the row's recorded members are the current basins, the gateway reports the master `failed`, and the per-task results are some `succeeded` and some `failed`
- **THEN** at the end of the pass the row is `partially_failed` with the aggregation's error code, not the master's, and the per-task outcomes are recorded
- **AND** when the retry decision grants a retry, the resubmitted array holds exactly the basins that did not succeed

#### Scenario: Task results follow the order the row recorded

- **WHEN** the pass that resumes the row receives the same basins in a different order than the pass that submitted the job, and task 0 failed while the others succeeded
- **THEN** the basin recorded as not succeeded is the one the row recorded as task 0, not the one that is first in the resuming pass

#### Scenario: A row already partially failed is mapped in the recorded order

- **WHEN** a pass resumes a row that is already `partially_failed`, whose recorded members are the current basins in a different order
- **THEN** the per-task results are mapped to the basins in the order the row recorded

#### Scenario: A downstream row whose recorded members are not the current basins

- **WHEN** a pass resumes a non-terminal parse or state_save_qc array row whose recorded members differ from the current basins, or that records none, and the gateway reports the master `failed`
- **THEN** no per-task aggregation is made, the row is `failed` with the master's error code, exit code and finish time, and the stage result is `failed`

#### Scenario: A forcing row whose recorded members are not the current basins

- **WHEN** a pass resumes a non-terminal forcing row whose recorded member identity does not match the current basins
- **THEN** the row is not polled and not written, and the stage result is `reconcile_unverified` with `FORCING_RESUME_IDENTITY_MISMATCH`

#### Scenario: A failed row already terminal whose recorded members are not the current basins

- **WHEN** a pass resumes an array row that is already `failed` and whose recorded members differ from the current basins, or that records none
- **THEN** no per-task aggregation is made and the row is left as its writer recorded it

#### Scenario: A resumed array whose tasks all failed with a transient code

- **WHEN** a pass resumes a non-terminal array row bound to a Slurm job, the gateway reports the master `failed`, no task succeeded, the aggregation's error code is transient (for tasks that carry no code of their own this is the aggregation's fallback, `NODE_FAILURE`), and retry budget remains
- **THEN** the row is `failed` with that error code and the retry decision schedules a retry instead of marking the job permanently failed

#### Scenario: Per-task accounting is unavailable for a failed master

- **WHEN** a pass resumes a non-terminal array row, the gateway reports the master `failed` with an error code, and the per-task results cannot be obtained
- **THEN** the row is `failed` with the master's error code and an accounting-gap event is recorded
- **AND** when that code is not transient the retry decision marks the job permanently failed

#### Scenario: A resumed array whose master was cancelled

- **WHEN** a pass resumes a non-terminal array row bound to a Slurm job and the gateway reports the master `cancelled`, with or without tasks that succeeded
- **THEN** at the end of that pass the row is `cancelled` with the gateway's finish time, exit code and log reference, no task aggregation is recorded, and no retry is scheduled for the stage
- **AND** the next pass neither polls nor rewrites the row and schedules no retry for it

#### Scenario: A row carrying the poll-timeout code is not aggregated

- **WHEN** the resumed poll ends in the poll timeout, or a pass resumes a `failed` row that an earlier pass's timeout handling wrote with `SLURM_JOB_TIMEOUT`
- **THEN** no per-task aggregation is attempted and the row keeps `SLURM_JOB_TIMEOUT`
- **AND** the stage result of the poll that timed out carries `SLURM_JOB_TIMEOUT`

#### Scenario: A row restart reconcile already settled as failed

- **WHEN** a pass resumes an array row that restart reconcile wrote `failed` with an error code, and the per-task results are all `failed`
- **THEN** the row keeps its status and error code and no additional status-change event is recorded for it

#### Scenario: A row restart reconcile settled as failed that was a partial failure

- **WHEN** a pass resumes an array row that restart reconcile wrote `failed`, the row's recorded members are the current basins, and the per-task results are some `succeeded` and some `failed`
- **THEN** the row becomes `partially_failed` with the aggregation's error code and a finish time

#### Scenario: A row already cancelled

- **WHEN** a pass resumes an array row that is already `cancelled`
- **THEN** the row is not polled, not aggregated and not rewritten

#### Scenario: A forcing row bound by the immediate submit reconcile

- **WHEN** a forcing submission's outcome is ambiguous, the immediate submit reconcile binds the row to its Slurm job in the same pass, and the gateway then reports the master `failed` or `cancelled`
- **THEN** the row is settled in that pass by the rules above (`partially_failed` or `failed` with the aggregation's code; `cancelled` without aggregation)

#### Scenario: The forecast cohort stage is unchanged

- **WHEN** a pass resumes the forecast cohort stage from a bound master on a repository that supports accepted-submit reconcile
- **THEN** the projection, the settled-master rule and the log publication behave as before this requirement
