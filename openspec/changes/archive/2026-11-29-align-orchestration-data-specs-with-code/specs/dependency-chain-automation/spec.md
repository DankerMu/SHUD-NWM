## RENAMED Requirements

- FROM: `### Requirement: Five-stage lazy submit orchestration`
- TO: `### Requirement: Six-stage lazy submit orchestration`

## MODIFIED Requirements

### Requirement: Six-stage lazy submit orchestration

The orchestrator SHALL submit stages one at a time, polling sacct for completion before deciding whether to submit the next stage. Stages are NOT submitted upfront.

#### Scenario: All five stages are submitted lazily in sequence

- **WHEN** the orchestrator triggers a forecast cycle
- **THEN** stage 1 (`convert_canonical`) MUST be submitted first, using raw source data already produced by node-27 and staged into the compute-visible object store
- **THEN** the orchestrator MUST poll sacct until stage 1 reaches a terminal state
- **THEN** if stage 1 succeeds, stage 2 (`produce_forcing_array`) MUST be submitted
- **THEN** this pattern MUST repeat for all 6 stages in order: `convert_canonical` → `produce_forcing_array` → `run_shud_forecast_array` → `parse_output_array` → `save_state_snapshot_array` → `publish_tiles`
- **THEN** each stage's `pipeline_job` record MUST be created at the time of submission, not upfront

#### Scenario: Orchestrator polls sacct for stage completion

- **WHEN** stage N has been submitted and is running
- **THEN** the orchestrator MUST poll sacct at a configurable interval (default 30s) to check the job status
- **THEN** for array job stages, the orchestrator MUST aggregate all task results to determine overall stage outcome
- **THEN** the orchestrator MUST evaluate: all tasks succeeded → submit next stage normally; partial success → submit next stage with reduced basin manifest; all tasks failed → do not submit next stage

#### Scenario: Array job completion triggers aggregation before next submit

- **WHEN** stage 2 (`produce_forcing_array`) is submitted as a job array and receives master job_id `12345`
- **THEN** the orchestrator MUST poll sacct for job `12345` until all array tasks reach terminal states
- **THEN** the orchestrator MUST aggregate task-level results (succeeded/failed/cancelled counts)
- **THEN** only after aggregation MUST the orchestrator decide whether to submit stage 3

---

### Requirement: Stage failure handling

If any stage fails entirely (all tasks fail), the orchestrator SHALL NOT submit subsequent stages. The orchestrator detects failure via sacct polling and updates the cycle status accordingly.

#### Scenario: Stage failure prevents downstream submission

- **WHEN** stage 2 (`produce_forcing_array`) transitions to `FAILED` (all tasks failed)
- **THEN** the orchestrator MUST NOT submit stages 3-6
- **THEN** no `pipeline_job` records SHALL be created for stages 3-6 (since they are never submitted)
- **THEN** the orchestrator MUST update the `met.forecast_cycle` status to the corresponding `failed_*` state (e.g., `failed_forcing`)

#### Scenario: Failure state mapping per stage

- **WHEN** a stage fails, the cycle status MUST be set according to:
  - stage 1 (`convert_canonical`) fails → `failed_convert`
  - stage 2 (`produce_forcing_array`) fails → `failed_forcing`
  - stage 3 (`run_shud_forecast_array`) fails → `failed_run`
  - stage 4 (`parse_output_array`) fails → `failed_parse`
  - stage 5 (`save_state_snapshot_array`) fails → `failed_publish`
  - stage 6 (`publish_tiles`) fails → `failed_publish`

#### Scenario: Failure event includes diagnostic detail

- **WHEN** a stage transitions to `FAILED`
- **THEN** the `ops.pipeline_event` record MUST include the sacct exit code and Slurm state string in `message`
- **THEN** if available, stderr from `fetch_logs` MUST be attached to the event

---

### Requirement: Crash recovery from persisted state

The orchestrator SHALL persist its orchestration state such that after a crash or restart, it can resume from the next unsubmitted stage without re-submitting completed stages.

#### Scenario: Orchestrator restarts and resumes from next unsubmitted stage

- **WHEN** the orchestrator process crashes after stage 3 (`run_shud_forecast_array`) has completed successfully
- **THEN** on restart, it MUST query `ops.pipeline_job` for the cycle's completed stages
- **THEN** it MUST identify that the last completed stage is stage 3
- **THEN** it MUST resume by submitting stage 4 (`parse_output_array`), continuing the lazy submit sequence

#### Scenario: Orchestrator restarts while a stage is still running

- **WHEN** the orchestrator crashes while stage 3 is still `running` (has a `slurm_job_id` but no terminal status)
- **THEN** on restart, it MUST resume sacct polling for the in-flight stage 3
- **THEN** it MUST NOT re-submit stage 3
- **THEN** once stage 3 reaches a terminal state, it MUST proceed with the lazy submit logic for stage 4

#### Scenario: All stages already terminal on restart

- **WHEN** the orchestrator restarts and finds all submitted stages in terminal states
- **THEN** it MUST NOT submit any new jobs
- **THEN** it MUST evaluate the final cycle status based on stage outcomes

#### Scenario: No stages submitted yet on restart

- **WHEN** the orchestrator restarts and finds no `pipeline_job` records for a cycle that was triggered but never started
- **THEN** it MUST begin the lazy submit sequence from stage 1 (`convert_canonical`)

---
