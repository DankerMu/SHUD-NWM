# slurm-job-chain Specification

## Purpose

How a forecast cycle runs as a chain of Slurm stages: stage order and dependencies, pipeline job records and events, the gateway HTTP contract, fail-closed terminal handling, duplicate-submission and reconciliation-pending deferral, retry and resume identity, and what a gateway-bound task payload may carry.

## Requirements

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

### Requirement: Cycle-stage terminal handling is fail-closed

The per-stage cycle executor for `orchestrate_cycle` SHALL advance to
a downstream stage only when the current stage's terminal status is in
the pipeline success set or is the partial-success status handled by
the partial-capture mechanics; every other stage terminal SHALL end the
cycle with an explicit non-success cycle terminal, and a cycle whose
work was skipped or unrecognized SHALL NOT report success on the cycle
result or on the scheduler evidence plane. The duplicate-submission
deferral SHALL be honored wherever a stage submission is issued —
including nested resubmissions inside the partial-array retry helper —
not only at the top-level stage result.

#### Scenario: Duplicate-submission skip defers the cycle

- **WHEN** a cycle stage submission returns
  `skipped_duplicate_submission` because the reserve gate found
  another pass holding the in-flight reservation — whether from the
  top-level stage submission or from a nested resubmission issued by
  the partial-array retry helper
- **THEN** the executor SHALL NOT run any downstream stage of that
  cycle in the same pass
- **THEN** the cycle SHALL terminate with the dedicated non-success
  terminal `skipped_duplicate_submission` — not a success status, and
  not a failure terminal that would trigger failure-retry adjudication
  or resubmission against the reservation-holding pass's active row
- **THEN** the executor SHALL NOT rewrite pending retry tasks as
  failed, SHALL NOT issue a further durable failed status write for
  the deferred tasks' runs as a consequence of the deferral, and
  SHALL NOT derive a further retry attempt (no fresh retry-suffixed
  idempotency key) from the deferred submission
- **THEN** the skipped stage's span counters SHALL record zero
  submissions and zero failures

#### Scenario: Skipped candidate is non-success on the evidence plane

- **WHEN** scheduler evidence is built for a candidate whose cohort
  cycle terminated with `skipped_duplicate_submission`
- **THEN** the candidate's evidence SHALL NOT report final candidate
  success and SHALL surface a not-successful residual signal
- **THEN** the candidate's evidence item SHALL carry retrievable
  duplicate-skip evidence derived from the cohort's cycle result
  (cohort-scoped, matching the existing stage-status fan-out
  semantics)
- **THEN** a pass that submitted other work before the skip SHALL
  surface as a partial, review-visible pass rather than a fully
  successful one

#### Scenario: Unrecognized stage terminal fails closed

- **WHEN** a cycle stage returns a terminal status that is neither in
  the pipeline success set, nor the partial-success status, nor a
  status with a dedicated break branch
- **THEN** the executor SHALL terminate the cycle as failed with an
  explicit error code identifying the unrecognized status rather than
  silently advancing downstream

#### Scenario: Stage-versus-cycle consistency invariant

- **WHEN** a cycle result is returned and any stage span with a
  positive entering basin count records every entering basin as failed
- **THEN** the cycle terminal SHALL NOT be a member of the pipeline
  success set

### Requirement: Duplicate-submission deferral has one cross-plane status meaning

The orchestrator SHALL preserve `skipped_duplicate_submission` as the raw reserve-gate terminal and SHALL translate that terminal to the existing production status `blocked` on every stage-evidence projection. The translator SHALL continue to map unrecognized statuses to `failed`.

#### Scenario: Duplicate-submission stage evidence is blocked

- **WHEN** either scheduler stage-evidence projection receives a stage whose status is `skipped_duplicate_submission`
- **THEN** the raw status SHALL remain `skipped_duplicate_submission`
- **THEN** its `production_status` SHALL be `blocked`
- **THEN** the value SHALL be a member of `PRODUCTION_STATUS_TAXONOMY`

#### Scenario: Unknown status still fails closed

- **WHEN** the production status translator receives an unrecognized status
- **THEN** it SHALL return `failed`
- **THEN** adding duplicate-submission support SHALL NOT broaden the unknown-status fallback

### Requirement: Reconciliation-pending nested submissions defer without manufacturing failure

The partial-array retry helper SHALL preserve a nested `submit_result_ambiguous` or `reconcile_unverified` result as a reconciliation deferral. It SHALL map either stage terminal to cycle terminal `reconciling`, while preserving the distinct duplicate-submission skip terminal.

#### Scenario: Nested ambiguous submission stops on reconciling

- **WHEN** a nested partial-array resubmission returns `submit_result_ambiguous` without an aggregation
- **THEN** the pending tasks SHALL NOT be rewritten as failed
- **THEN** the cycle SHALL terminate as `reconciling` with the raw ambiguous stage result
- **THEN** no downstream stage SHALL run and no further retry attempt SHALL be derived

#### Scenario: Nested unverified reconciliation preserves durable no-op

- **WHEN** a nested partial-array resubmission returns `reconcile_unverified` without an aggregation
- **THEN** the pending tasks SHALL NOT be rewritten as failed
- **THEN** the cycle SHALL terminate as `reconciling`
- **THEN** the existing reconciliation event or row MAY remain, but the executor SHALL NOT add a second partial or failed cycle-status write
- **THEN** no downstream stage or further retry attempt SHALL run

#### Scenario: Nested pending replacement preserves confirmed dispatch identity

- **GIVEN** the prior partial stage contains a non-empty Slurm master job identity proving that the full array was dispatched
- **WHEN** a nested resubmission returns a raw reconciliation-pending result with no Slurm identity or task outcomes
- **THEN** the returned pending stage SHALL retain the prior non-empty Slurm master job identity
- **THEN** it SHALL retain the raw pending terminal and empty task outcomes
- **THEN** it SHALL NOT reconstruct stale per-task outcomes or infer any additional submission

#### Scenario: Outer retry pending replacement preserves confirmed dispatch identity

- **GIVEN** the current cycle's prior whole-array stage contains a non-empty Slurm master job identity
- **WHEN** a same-stage outer retry returns a raw reconciliation-pending result with no Slurm identity or task outcomes
- **THEN** the replacement stage SHALL retain the prior non-empty Slurm master job identity
- **THEN** it SHALL retain the raw retry pipeline identity, pending terminal, error fields, and empty task outcomes
- **THEN** a non-empty raw retry master identity SHALL remain authoritative instead of being overwritten
- **THEN** no further retry or downstream stage SHALL be derived from the pending result

#### Scenario: Intermediate empty-ID failures cannot erase confirmed dispatch identity

- **GIVEN** the current stage has already returned a non-empty confirmed Slurm master identity
- **AND** one or more later same-stage retry results carry no Slurm identity, including a retryable `submission_failed`
- **WHEN** a subsequent same-stage retry returns an empty-ID reconciliation-pending result
- **THEN** the returned pending stage SHALL retain the earlier confirmed master identity
- **THEN** every intermediate durable retry row and the final raw retry metadata SHALL remain unchanged
- **THEN** no retry after the pending result or downstream stage SHALL run

#### Scenario: Normal-start indexed replacement preserves confirmed dispatch identity

- **GIVEN** a normal full-chain start has already completed stages before the current array stage
- **AND** the current stage has a confirmed Slurm master identity
- **WHEN** its outer retry returns an empty-ID reconciliation-pending result through the indexed result slot
- **THEN** the same confirmed-master preservation rule SHALL apply as on the restart-at-stage trailing slot
- **THEN** the returned result SHALL retain raw retry metadata and SHALL NOT derive another retry or downstream work

#### Scenario: Bare pending result does not manufacture dispatch identity

- **GIVEN** the current stage loop has never observed a confirmed Slurm submission identity
- **WHEN** a reconciliation-pending stage result is returned
- **THEN** the result SHALL remain without Slurm submission identity
- **THEN** the pending status alone SHALL NOT prove that Slurm submission occurred

#### Scenario: Reconciliation defer timing is neither submitted nor failed

- **WHEN** either governed nested reconciliation-pending terminal closes a stage span entered with `N` basins
- **THEN** the final span SHALL report `basin_count=N`
- **THEN** it SHALL report `submitted_count=0` and `failed_count=0`
- **THEN** ordinary failed or `submission_failed` terminals SHALL retain their existing failure attribution

#### Scenario: Unrelated nested terminals retain existing behavior

- **WHEN** a nested resubmission returns `skipped_duplicate_submission`, `submission_failed`, success, or an ordinary failed aggregation
- **THEN** duplicate skip SHALL retain its dedicated skip terminal
- **THEN** `submission_failed` and ordinary success/failure retry semantics SHALL remain unchanged

### Requirement: Cycle-stage retry attempt numbering SHALL use the last retry suffix

The cycle executor SHALL derive the next retry attempt for a stage from existing
job rows (when no explicit context retry attempt is set) as follows: each matching row
whose job id starts with the stage base id followed by `_retry_` SHALL contribute the attempt
encoded in its LAST `_retry_<n>` suffix, and the next attempt SHALL be the
maximum contribution plus one. A row whose last suffix does not parse SHALL
contribute nothing, regardless of any recorded retry count. An explicit context
retry attempt SHALL keep precedence, and the derivation SHALL keep using the
same jobs snapshot that selected the stage row. The explicit context retry
attempt is the invocation's own claim (an operator/API direct field or an
active manual-retry marker) as it stood when the cycle call started; the
attempt a stage obtains from its own reservation is scoped to that stage and
SHALL be reset to the invocation claim before the next stage is entered, so no
stage targets an attempt obtained by another stage's reservation. An explicit
invocation claim N is, by design, applied to every stage of that call; a stage
whose `_retry_N` row is already occupied remains governed by the manual-retry
claim contract. This supersedes the #1201 design D2 "inheritance retained"
wording.

#### Scenario: Stacked retry ids number past the last suffix

- **WHEN** the rows for a stage base `B` include `B_retry_1` and a selected
  terminal `B_retry_1_retry_2_retry_3`, and no context retry attempt is set
- **THEN** the minted retry id SHALL be `B_retry_4`, and the reservation key and
  gateway comment SHALL carry `retry_4`

#### Scenario: Flat suffixes and malformed tails are unchanged

- **WHEN** the rows include `B_retry_1`, `B_retry_2`, and `B_retry_garbage`
- **THEN** the next attempt SHALL be 3

#### Scenario: A downstream stage never inherits the upstream reservation attempt

- **WHEN** a markerless forced resubmission restarts at `forecast`, forecast
  reserves a fresh retry attempt, and the downstream `parse` stage already has
  a terminal `_retry_1` row
- **THEN** `parse` SHALL derive its attempt from its own rows, really submit,
  and SHALL NOT end as `skipped_duplicate_submission`

### Requirement: Forcing stage resume SHALL match the cohort's exact model set

A forcing row that carries complete member identity SHALL be, when the chain looks for an existing `forcing` array row to resume, a resume or terminal match
only when its member model set equals the current cohort's model set. A row
with complete identity whose members overlap the cohort and are still
unresolved SHALL keep blocking submission. A row without complete member
identity (pre-identity legacy) SHALL keep the prior stage-name match.

#### Scenario: A sibling model's terminal forcing row is not resumed

- **WHEN** an unscoped multi-model cohort runs and the cycle holds a terminal
  succeeded forcing row whose complete member identity names a different
  model set
- **THEN** the chain SHALL submit forcing for the current cohort instead of
  resuming that row

#### Scenario: An excluded sibling row holding the base id does not wedge the stage

- **WHEN** the excluded sibling forcing row occupies the shared run's bare
  forcing job id
- **THEN** the chain SHALL submit under a non-colliding `_retry_N` id and SHALL
  NOT end as `skipped_duplicate_submission`

#### Scenario: The cohort's own terminal forcing row is resumed

- **WHEN** the terminal forcing row's complete member identity equals the
  current cohort's model set
- **THEN** the chain SHALL resume it without a new submission

### Requirement: The cohort restart stage SHALL come only from the basin manifest's top-level field

The chain SHALL derive a cycle's restart stage only from each basin payload's
top-level `restart_stage`; it SHALL NOT fall back to `state_evidence`. The
candidate manifest builder SHALL write that field from the candidate's
evidence (`restart_stage`, else `restart_from_stage` when the scheduler's downstream-stage canonicalizer recognizes it), except for fresh
full-chain candidates, which carry none. The cohort start stage SHALL be the
earliest stage among members that carry one.

#### Scenario: A residual marker on a fresh full-chain member does not skip stages

- **WHEN** a `(0,"full")` cohort contains a fresh full-chain member whose
  evidence still holds `restart_stage: "forecast"`, plus markerless members
- **THEN** the chain SHALL start at `convert` and SHALL NOT skip convert or
  forcing for any member

#### Scenario: An ordinary restart candidate keeps its restart

- **WHEN** a non-fresh candidate's evidence carries only `restart_from_stage`
- **THEN** its manifest SHALL carry that value as the top-level `restart_stage`,
  and the chain SHALL canonicalize it on read and start at that stage when the
  chain recognizes it (an unrecognized value starts the chain at stage 0,
  never later)

### Requirement: The chain SHALL NOT carry a raw-manifest guard for a retired download stage

The forecast chain stage loop SHALL contain no probe keyed on a `download`
stage; raw-manifest repair belongs to scheduler admission only.

#### Scenario: A legacy download row does not trigger a download resubmission

- **WHEN** the cycle holds a legacy succeeded `download` row
- **THEN** the first submission SHALL be `convert` and no `download_retry_1`
  SHALL be minted

### Requirement: The Slurm gateway client timeout SHALL be configurable and fail closed

The production orchestrator's `HttpSlurmGatewayClient` timeout SHALL come from `SLURM_GATEWAY_CLIENT_TIMEOUT_SECONDS` when that variable is set and non-blank. When it is unset or blank, the timeout SHALL be 60 seconds.

A set value that is not a finite number greater than zero SHALL make configuration loading raise an error naming the variable. Such a value SHALL NOT fall back to the default and SHALL NOT be clamped.

Every rebuild of the orchestrator configuration on the scheduler path SHALL carry the configured timeout.

#### Scenario: The default timeout is unchanged
- **WHEN** `SLURM_GATEWAY_CLIENT_TIMEOUT_SECONDS` is unset or blank
- **THEN** the orchestrator's gateway client timeout is 60 seconds

#### Scenario: A configured timeout reaches the scheduler's gateway client
- **WHEN** `SLURM_GATEWAY_CLIENT_TIMEOUT_SECONDS=300`
- **AND** the scheduler builds its default orchestrator with Slurm execution enabled, for the configured source or for a different one
- **THEN** that orchestrator's gateway client timeout is 300 seconds

#### Scenario: An invalid timeout fails closed
- **WHEN** `SLURM_GATEWAY_CLIENT_TIMEOUT_SECONDS` is `abc`, `0`, `-5`, `nan` or `inf`
- **THEN** loading the orchestrator configuration raises an error whose message names `SLURM_GATEWAY_CLIENT_TIMEOUT_SECONDS`

### Requirement: Gateway-bound task payloads SHALL NOT carry candidate state evidence

The orchestrator SHALL remove the `state_evidence` key from every manifest entry it sends to the Slurm gateway and from every manifest index file it writes. This covers the array `tasks`, the stage manifest's `manifest_index`, and the publish stage's `basins`. The orchestrator's in-memory basins SHALL keep `state_evidence` unchanged.

#### Scenario: An array submission carries no state evidence
- **WHEN** the orchestrator submits an array stage for basins whose candidates carry `state_evidence`
- **THEN** no `tasks[*]` entry and no `manifest.manifest_index[*]` entry sent to the gateway contains `state_evidence`
- **AND** the written `<stage>_manifest_index.json` contains no `state_evidence`
- **AND** the orchestrator's active basins still carry their `state_evidence`

#### Scenario: The wire payload does not grow with recorded events
- **WHEN** two otherwise identical candidates carry 1 and 500 `state_evidence.pipeline_events` entries
- **THEN** their serialized gateway task entries are byte-identical

### Requirement: Gateway-bound task payloads SHALL NOT carry direct-grid station binding tables

The orchestrator SHALL remove `station_bindings` and `stations` from `resource_profile.direct_grid_forcing` in every manifest entry it sends to the Slurm gateway and in every manifest index file it writes. This covers the array `tasks`, the stage manifest's `manifest_index`, and the publish stage's `basins`. All other `resource_profile` and `direct_grid_forcing` keys SHALL be kept unchanged. The projection SHALL NOT mutate the orchestrator's in-memory basins, which SHALL keep the full station binding table. Entries whose `resource_profile` or `direct_grid_forcing` is absent or not a mapping SHALL pass through unchanged apart from the `state_evidence` removal.

#### Scenario: An array submission carries no station binding table
- **WHEN** the orchestrator submits an array stage for direct-grid basins whose `resource_profile.direct_grid_forcing` carries `station_bindings`
- **THEN** no `tasks[*]` entry and no `manifest.manifest_index[*]` entry sent to the gateway contains `station_bindings` or `stations` under `resource_profile.direct_grid_forcing`
- **AND** the written `<stage>_manifest_index.json` contains neither
- **AND** each entry keeps `direct_grid_forcing.binding_uri`, `direct_grid_forcing.binding_checksum` and `resource_profile.package_checksum`
- **AND** the orchestrator's active basins still carry their `station_bindings`

#### Scenario: Entries without a direct-grid block pass through
- **WHEN** an entry has no `resource_profile`, a non-mapping `resource_profile`, no `direct_grid_forcing`, a non-mapping `direct_grid_forcing`, or a `direct_grid_forcing` mapping with neither `station_bindings` nor `stations`
- **THEN** its gateway entry equals the input entry without `state_evidence`
- **AND** its `resource_profile` value is the same object as the input entry's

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

### Requirement: Hydro run status on the cycle path

On the `orchestrate_cycle` path — staging, submission and terminal handling of the forecast stage — the orchestrator SHALL write a basin's hydro run status at these points and no others:

- **Creation.** Staging the forecast runtime manifests creates one hydro run per active basin with status `created`, after every manifest of the stage has been written and validated. If a run with that id already exists and its status is neither `failed` nor `cancelled`, creation SHALL leave the stored status unchanged and return the existing row; a `failed` or `cancelled` row is replaced by a new `created` row. Creation SHALL tell its caller whether it wrote a `created` row or returned the existing row without writing it, decided under the same journal lock as the write. What a rerun under the same run id carries onto the durable row is stated in `production-scheduler-orchestration` ("A same-run_id forecast rerun SHALL carry the current submission attempt onto the durable hydro_run row").
- **Staging failure.** If creating a run, or attaching the manifest path, assembly payload and output URIs to its basin, raises, every run this staging call has created SHALL be set to `failed` with the error's `error_code`, or `RUNTIME_MANIFEST_STAGING_FAILED` when it has none. A run that already existed and that creation returned unchanged is not one this call created: staging failure SHALL NOT write it. A failure of one of these updates SHALL NOT stop the rest. The error is then re-raised to the stage submission, which handles it as a failed forecast submission (next item).
- **Failed forecast submission.** With a repository that supports accepted-submit reconcile (the file journal, the only repository implementation), a forecast submit failure that is not ambiguous — any error raised inside the submit attempt before the gateway call (runtime-manifest staging, the forecast stage-manifest rebuild after staging, the manifest index write) or a gateway error with a proven `rejected` disposition — SHALL be committed as one rejection batch. That batch sets to `failed`, with the error's code or `SBATCH_SUBMISSION_FAILED`, each run named in the master's `cohort_members` whose `submission_attempt` equals the rejected attempt and whose status is active. When the rejection is not committed, `ACCEPTED_SUBMIT_TRANSITION_CONFLICT` is raised and no hydro run status is written. An ambiguous failure (the gateway call was entered and the error carries no `rejected` disposition, e.g. `SLURM_GATEWAY_UNAVAILABLE` or an invalid submit response) writes no hydro run status. Without that capability, a forecast submit failure sets every active basin's run to `failed` with the recorded error code, or `SBATCH_SUBMISSION_FAILED` when there is none.
- **Terminal forecast array.** With a repository that supports accepted-submit reconcile, the terminal projection — applied only when the accounting gives every cohort task a terminal outcome and the master Slurm job id matches; otherwise it defers and writes no hydro run status — sets each newly projected task's run: `succeeded` for a succeeded task, clearing the error code and message; `failed` for a failed or cancelled task (both are projected as failed), with the task's error code or `SLURM_JOB_FAILED`. Both writes carry the task's Slurm job id and apply only to a run whose error code is empty, `SLURM_GATEWAY_UNAVAILABLE` or `SLURM_RESERVATION_LOST`, and whose status is active or is `failed` with one of those two codes. A task already projected to a terminal outcome is not projected again. Without that capability the stage's terminal hook writes instead: `succeeded` for a succeeded task, `failed` for a failed or cancelled task with the task's error code, or `FORECAST_TASK_FAILED` / `FORECAST_TASK_CANCELLED` when it has none. A stage result of `reconcile_unverified` writes no hydro run status from the hook.

The orchestrator SHALL write no hydro run status other than `created`, `failed` and `succeeded` at these points; in particular it SHALL NOT write `staged`, `pending`, `submitted`, `running` or `parsed`. Those statuses stay in the shared vocabulary: the SHUD runtime writes `staged` and `running` and the output parser writes `parsed` when they run with a database repository, and the scheduler's decision code and the journal's completed-pipeline probes read the status sets. How retry permission, operator-verified demotion and the restart-reconcile cohort projection treat an active row is stated in `production-scheduler-orchestration` ("Hydro run status sets have one definition shared by chain and the file journal").

#### Scenario: Staging creates the runs
- **WHEN** the forecast stage of a cycle stages runtime manifests for three active basins, all three manifests validate, and no hydro run with those ids exists
- **THEN** three hydro runs exist with status `created`, one per basin, each carrying the manifest's `submission_attempt`

#### Scenario: A failure part-way through staging fails the runs already created
- **WHEN** creating the second basin's hydro run raises an error that has no error code
- **THEN** the first basin's run, created by this call, is `failed` with `RUNTIME_MANIFEST_STAGING_FAILED`
- **AND** the error propagates out of staging and the forecast stage records it as a failed submission

#### Scenario: A failure part-way through staging leaves a run that already existed unchanged
- **WHEN** on the file journal a rerun under the same run ids stages the forecast stage, the first basin's run already exists as `succeeded` and creation returns it unchanged, and creating the second basin's run raises
- **THEN** the first basin's run is still `succeeded`, with the error code and error message it had before the rerun
- **AND** the error propagates out of staging and the forecast stage records it as a failed submission, which does not write that run either

#### Scenario: A proven rejection fails the cohort's runs in one batch
- **WHEN** the gateway rejects the forecast array submission with a proven rejection, on the file journal
- **THEN** in one batch every cohort member's run at the rejected attempt and in an active status is `failed` with the rejection's error code
- **AND** the per-basin failure write that otherwise follows a failed submission is skipped

#### Scenario: An ambiguous submit failure leaves the runs as they are
- **WHEN** the gateway is unavailable during the forecast array submission
- **THEN** no hydro run status is written

#### Scenario: Terminal tasks set each run through the projection
- **WHEN** the forecast array of a cycle run against the file journal ends with task 0 succeeded and task 1 failed, every task has a terminal outcome and the master Slurm job id matches
- **THEN** the terminal projection sets task 0's run to `succeeded` with no error code and task 1's run to `failed` with the task's error code, or `SLURM_JOB_FAILED` when there is none
- **AND** the stage's terminal hook writes no hydro run status

#### Scenario: Statuses the cycle path never writes
- **WHEN** a cycle runs from staging to a terminal forecast array
- **THEN** every hydro run status written by the orchestrator is `created`, `failed` or `succeeded`
