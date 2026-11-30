## REMOVED Requirements

### Requirement: Stage template definition

**Reason**: It describes the M1 chain: exactly five sbatch templates, starting at `download_gfs.sbatch`, rendered by the orchestrator. That chain (`trigger_forecast` → `run_chain` → `_submit_and_wait`) had no caller outside tests and is deleted (#3502). The cycle executor renders no template: it sends a job type and a manifest, and the Slurm gateway renders the template mapped to that job type.

**Migration**: None for operators; nothing in production used the removed chain. The stage list of the cycle executor is in "Dependency chain orchestration" and in `dependency-chain-automation`; what a submission carries is in "Slurm gateway HTTP integration".

### Requirement: End-to-end cycle trigger

**Reason**: `trigger_forecast` is deleted (#3502, owner ruling on #3495). It was the M1 single entry point for a five-stage chain and nothing outside tests called it.

**Migration**: None. A cycle is run by `orchestrate_cycle`, driven by the scheduler. A second run of a cycle that already has an active pipeline is refused there with `PIPELINE_ALREADY_ACTIVE`; how a lost reservation race is reported is in "Duplicate-submission deferral has one cross-plane status meaning".

### Requirement: Pipeline job tracking

**Reason**: Written for the M1 chain: five job types (`download`, `canonical`, `forcing`, `forecast`, `parse`), `status = submitted` and a log URI at submission, "exactly 5 records". None of that is what the cycle executor records.

**Migration**: Replaced by "Pipeline job records", which states what the cycle executor writes.

### Requirement: Pipeline event logging

**Reason**: Written for the M1 chain: two transitions per stage and "at least 10 events" for a five-stage pipeline. The cycle executor writes a `submission` event and one event per transition it observes, so a stage can have a single event.

**Migration**: Replaced by "Pipeline events".

### Requirement: Mock gateway integration

**Reason**: Written for the M1 chain against the mock backend: the orchestrator sending rendered sbatch script content, a one-second default poll, total duration as the sum of mock delays over five stages. The cycle executor sends no script, polls every 30 seconds by default, and cannot see which backend the gateway runs.

**Migration**: Replaced by "Slurm gateway HTTP integration".

## ADDED Requirements

### Requirement: Pipeline job records

The cycle executor (`orchestrate_cycle`) SHALL keep one pipeline job record per stage per attempt of a cycle in the orchestration repository (on the compute role the file orchestration journal; node-27's `ops.pipeline_job` is its projection, see `pipeline-job-persistence`): `job_<run_id>_<stage>` for the first attempt, `job_<run_id>_<stage>_retry_<n>` for a retry ("Cycle-stage retry attempt numbering SHALL use the last retry suffix"). A job-array stage has one master record for the whole array; on the forecast stage with accepted-submit reconcile the terminal projection also writes one record per array task (`job_<task_run_id>_forecast_reconciled_<master_slurm_job_id>_<task_id>`, where `<task_run_id>` is that basin's hydro run id, not the cycle's `<run_id>`). Each record MUST carry `job_type`, `stage`, the status, the log URI, and `submitted_at`, `started_at` and `finished_at`. `slurm_job_id` is set once the gateway accepts the submission, or once the exact-comment reconcile binds an ambiguous submission (`local` for a publish stage run inside the orchestrator), and stays NULL on a `submission_failed` record. `job_type` MUST be the stage's job type in `M3_STAGES`: `convert_canonical`, `produce_forcing_array`, `run_shud_forecast_array`, `parse_output_array`, `save_state_snapshot_array` or `publish_tiles`.

#### Scenario: Record is bound when the gateway accepts the submission

- **WHEN** the Slurm gateway accepts the submission of a stage's job
- **THEN** the stage's record MUST hold the `slurm_job_id` the gateway returned, and the stage's `job_type` and `stage`
- **THEN** its status MUST be the status the gateway reported, with the gateway's `submitted` recorded as `pending`, except as the last bullet states
- **THEN** `submitted_at` MUST be the gateway's submit time, or the current UTC time when the gateway gave none, and `started_at` MUST be the gateway's value, NULL when it gave none
- **THEN** on the forecast stage with accepted-submit reconcile, an array that is already terminal at submit MUST be recorded as `submitted` with no `finished_at`; its next status is written by the terminal projection (a terminal status, or `reconcile_unverified` when the projection is deferred)

#### Scenario: Record follows the status a poll observes

- **WHEN** a poll of the gateway observes a status that differs from the one last seen, other than a terminal status of an array stage
- **THEN** the record's status MUST be updated to it, with the `started_at` the gateway reported, unless the repository keeps a different status ("Pipeline events", scenario "Observed transition")
- **THEN** a terminal status of a single-job stage MUST be written with the gateway's `finished_at`
- **THEN** a terminal status (`succeeded`, `partially_failed`, `failed`, `cancelled`, `submission_failed`, `reservation_lost`, `permanently_failed`) ends the polling of that job
- **THEN** `log_uri` MUST be written only with a terminal status, or with `reconcile_unverified` on the forecast stage under accepted-submit reconcile (its poll timeout, or a terminal projection deferred because the task accounting is incomplete or fails identity validation), and only after the job's log has been published; it stays NULL when publication fails or the gateway reports `log_tree_present: false`

#### Scenario: A job-array stage's terminal status is not the gateway's master status

- **WHEN** a poll observes a terminal status for the job of an array stage
- **THEN** the poll MUST NOT write that status to the record
- **THEN** once the array's task results are read, the record's status MUST be their aggregate, or, on the forecast stage with accepted-submit reconcile, the outcome of the terminal projection

---

### Requirement: Pipeline events

The cycle executor SHALL write a pipeline event to the orchestration repository (projected to `ops.pipeline_event` on node-27) when a stage's job is submitted and for every status transition a poll observes and persists. An event of a stage's job MUST carry `entity_type = 'pipeline_job'`, the pipeline job id as `entity_id`, `status_from`, `status_to` and, except for the forecast projection's per-task `array_task_reconciled` events, a `message`. A transition that no poll observes has no event: a job seen `pending` and then `succeeded` has no `running` event.

#### Scenario: Submission event

- **WHEN** the gateway accepts a stage's submission, or a publish stage starts inside the orchestrator
- **THEN** one `submission` event MUST be written with `status_from` NULL and `status_to` the status recorded for the job at that point
- **THEN** a single-job stage that is already terminal at submit has its terminal status on this event and no `status_change` event
- **THEN** on the forecast stage with accepted-submit reconcile, an array that is already terminal at submit has `submitted` on this event
- **WHEN** the gateway rejects a submission
- **THEN** a `submission` event MUST be written with `status_to = 'submission_failed'`
- **WHEN** the gateway call of the `forcing` or `forecast` stage was entered and its outcome is not a proven rejection
- **THEN** a `submission_ambiguous` event (`status_from` and `status_to` both `reserved`) MUST be written instead of a `submission` event, and the record stays `reserved` with no `slurm_job_id`
- **THEN** for every other stage an ambiguous outcome is recorded as a rejected submission (`submission_failed`), with error code `STATE_SAVE_SUBMIT_AMBIGUOUS` on `state_save_qc`

#### Scenario: Observed transition

- **WHEN** a poll observes a status that differs from the one last seen, other than a terminal status of an array stage, and the repository persists that status
- **THEN** one `status_change` event MUST be written with `status_from` the previous status and `status_to` the new one
- **THEN** a `status_change` event that fails to write MUST NOT change the outcome: the status write has already landed and the event is evidence only
- **WHEN** the repository keeps a different status than the one observed (a record that is already `succeeded`, `failed`, `cancelled` or `permanently_failed`)
- **THEN** no event is written for the observation, and polling of that job ends when the kept status is terminal, else continues from it
- **THEN** on the forecast stage under accepted-submit reconcile, a status write that no longer matches the record MUST fail with `ACCEPTED_SUBMIT_RUNTIME_TRANSITION_CONFLICT`

#### Scenario: Failure event of a polled job

- **WHEN** a poll observes `failed` for a single-job stage
- **THEN** the `status_change` event's `message` MUST be `<stage> failed: <error_code> <error_message>`, where `<error_code>` is the gateway's or `UNKNOWN`, and `<error_message>` is the gateway's, redacted, or `No error message provided.`
- **THEN** an array stage's terminal event and a local publish stage's completion event carry their own messages, not this one

#### Scenario: Poll deadline

- **WHEN** the job deadline passes with every status query answered and the job not terminal
- **THEN** a `timeout` event MUST be written with `details.error_code = 'SLURM_JOB_TIMEOUT'` and the record becomes `failed`, except that on the forecast stage with accepted-submit reconcile a `reconcile_unverified` event is written and the record becomes `reconcile_unverified`
- **WHEN** the job deadline passes and at least one status query had failed
- **THEN** no status write and no event MUST be made, and the stage result is unverified with `SLURM_STATUS_QUERY_UNAVAILABLE`

---

### Requirement: Slurm gateway HTTP integration

The cycle executor SHALL submit jobs, poll their status, read array task results and fetch logs only through the Slurm gateway's HTTP API. The one direct Slurm access it makes is the exact-comment reconcile (`sacct`, `scontrol`, `sacctmgr`) of an ambiguous forcing submit. Which backend runs the jobs (`mock` or `slurm`) is a setting of the gateway service (`SLURM_GATEWAY_BACKEND`) and MUST NOT change what the orchestrator sends. The orchestrator MUST NOT render sbatch scripts: it sends a job type and a manifest, and the gateway renders the template mapped to that job type.

#### Scenario: Submission endpoints

- **WHEN** the orchestrator submits the job of a single-job stage
- **THEN** it MUST call `POST /api/v1/slurm/jobs` with a body that carries `run_id`, `model_id`, `job_type` and `manifest`
- **WHEN** the orchestrator submits a job-array stage
- **THEN** it MUST call `POST /api/v1/slurm/job-arrays` with a body that carries `job_type`, `cycle_id`, `stage_name`, `tasks` and `manifest`
- **THEN** in both cases the job id the gateway returns MUST be stored as the record's `slurm_job_id`

#### Scenario: Status polling

- **WHEN** the orchestrator waits for a submitted job
- **THEN** it MUST call `GET /api/v1/slurm/jobs/{job_id}` every `poll_interval_seconds` (default 30 seconds; `ORCHESTRATOR_POLL_INTERVAL_SECONDS`, floored at 1 second when read from the environment) until the job is terminal or `job_timeout_seconds` (default 3600; `ORCHESTRATOR_JOB_TIMEOUT_SECONDS`) has passed
- **THEN** a status query that fails MUST be retried at the next poll until that deadline
- **THEN** a job that is already terminal in the submit response MUST NOT be polled

#### Scenario: Log retrieval

- **WHEN** a stage's job, a single job or an array's master job, reaches a terminal status, or its poll times out with every status query answered, and no log has been published for it yet
- **THEN** the orchestrator MUST call `GET /api/v1/slurm/jobs/{job_id}/logs` with that job id and write the content to the stage's log location before `log_uri` is set on the record
- **THEN** when the gateway reports `log_tree_present: false`, nothing is written and no `log_uri` is set

## MODIFIED Requirements

### Requirement: Dependency chain orchestration

The per-stage cycle executor (`orchestrate_cycle`) SHALL use LAZY submission to execute the stages of a forecast cycle in strict sequential order: only the first stage is submitted initially, and each subsequent stage is started only after the previous stage reaches a terminal status that lets the chain advance ("Cycle-stage terminal handling is fail-closed"). The stage list is the one `dependency-chain-automation` states ("Six-stage lazy submit orchestration"): the six stages of `M3_STAGES`, starting at `convert`, or the shorter chain a configured terminal stage cuts with `stages_through`. Downloading source data is not a stage of the chain. The chain MUST be linear with no branching between stages; a stage that is a job array runs its tasks in parallel inside that one submission. The orchestrator MUST NOT pre-submit all stages with `--dependency=afterok`.

#### Scenario: Stages are submitted lazily in correct order

- **WHEN** the orchestrator runs a forecast cycle with no terminal stage configured
- **THEN** stage 1 (`convert`, job type `convert_canonical`) is submitted immediately with no dependency
- **THEN** stage 2 (`forcing`, `produce_forcing_array`) is submitted ONLY after stage 1 lets the chain advance
- **THEN** stage 3 (`forecast`, `run_shud_forecast_array`) is submitted ONLY after stage 2 lets the chain advance
- **THEN** stage 4 (`parse`, `parse_output_array`) is submitted ONLY after stage 3 lets the chain advance
- **THEN** stage 5 (`state_save_qc`, `save_state_snapshot_array`) is submitted ONLY after stage 4 lets the chain advance
- **THEN** stage 6 (`publish`, `publish_tiles`) starts ONLY after stage 5 lets the chain advance: it is submitted as a job, or, when `NHMS_PUBLISHED_ARTIFACT_ROOT` is set, runs inside the orchestrator without a Slurm submission
- **THEN** with terminal stage `forecast_state_save_qc` (the production setting of the compute role) the chain is `convert`, `forcing`, `forecast`, `state_save_qc`, submitted in that order under the same rule
- **THEN** the orchestrator MUST NOT use `--dependency=afterok` to chain jobs

#### Scenario: Chain halts when a stage fails

- **WHEN** any stage in the chain transitions to `failed` status
- **THEN** the orchestrator MUST NOT submit any subsequent stages
- **THEN** the cycle's `met.forecast_cycle` status MUST be set to the failing stage's `failed_*` state, with an `error_code` and `error_message` that identify the stage: the job's own when it reported them, else `<JOB_TYPE>_<STATUS>` and `Stage <stage> ended with <status>.`
- **THEN** the failure is recorded in `ops.pipeline_event` with `entity_type='pipeline_job'`, the failing stage's `entity_id` and `status_to='failed'`: as a `status_change` event with `status_from` (previous status) when polling observed the transition, or as a `timeout` event when the poll timed out. A job that is already terminal at submit has its status on the `submission` event instead, except that with accepted-submit reconcile that event records `submitted` and the terminal status is applied by the terminal projection
- **THEN** a `status_change` event that fails to write MUST NOT change the outcome: the status write has already landed and the event is evidence only

#### Scenario: Array stages fan out inside one submission per stage

- **WHEN** the orchestrator builds the job chain of a cycle
- **THEN** `convert` MUST be one single-job submission, and `forcing`, `forecast`, `parse` and `state_save_qc` MUST each be one job-array submission (`--array`) with one task per active basin of the cycle
- **THEN** `publish` MUST be one single-job submission, or no submission when `NHMS_PUBLISHED_ARTIFACT_ROOT` is set and it runs inside the orchestrator
- **THEN** two stages of one cycle MUST NOT run at the same time: the only parallelism is between the tasks of one array stage
- **THEN** a cycle that succeeds without a retry MUST make at most one submission per stage of its chain, submitted lazily
