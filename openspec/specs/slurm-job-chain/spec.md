# slurm-job-chain Specification

## Purpose

How a forecast cycle runs as a chain of Slurm stages: stage templates and dependencies, job tracking and event logging, the end-to-end trigger, fail-closed terminal handling, duplicate-submission and reconciliation-pending deferral, retry and resume identity, and what a gateway-bound task payload may carry.

## Requirements

### Requirement: Stage template definition

The job chain orchestrator SHALL define exactly 5 sbatch templates, one per pipeline stage. Each template MUST specify the script path, resource requirements, environment variables, and output/error log paths. Templates MUST be parameterized by cycle_time, basin_id, and run_id.

#### Scenario: All five sbatch templates are defined

- **WHEN** the orchestrator initializes for a forecast cycle
- **THEN** exactly 5 sbatch templates MUST be available: `download_gfs.sbatch`, `convert_canonical.sbatch`, `produce_forcing.sbatch`, `run_shud_forecast.sbatch`, `parse_output.sbatch`
- **THEN** each template MUST be a valid sbatch script with `#!/bin/bash` header and `#SBATCH` directives

#### Scenario: Templates are parameterized with cycle and run context

- **WHEN** a template is rendered for a specific cycle
- **THEN** the template MUST accept parameters: `cycle_time`, `basin_id`, `run_id`, and `workspace_dir`
- **THEN** the rendered script MUST substitute these parameters into environment variables and file paths
- **THEN** the output log path MUST follow the pattern `logs/{run_id}/{stage_name}.out`

#### Scenario: Templates define stage-specific resource requirements

- **WHEN** a template is rendered
- **THEN** each template MUST include `#SBATCH --job-name={stage_name}_{run_id}`
- **THEN** each template MUST include `#SBATCH --output` and `#SBATCH --error` directives pointing to distinct log files
- **THEN** the Mock Slurm Gateway MUST accept these directives without validation errors

---

### Requirement: Dependency chain orchestration

The per-stage cycle executor (`orchestrate_cycle`) SHALL use LAZY submission to execute the stages of a forecast cycle in strict sequential order: only the first stage is submitted initially, and each subsequent stage is started only after the previous stage reaches a terminal status that lets the chain advance ("Cycle-stage terminal handling is fail-closed"). The stage list is the one `dependency-chain-automation` states ("Six-stage lazy submit orchestration"): the six stages of `M3_STAGES`, starting at `convert`, or the shorter chain a configured terminal stage cuts with `stages_through`. Downloading source data is not a stage of the chain. The chain MUST be linear with no branching between stages; a stage that is a job array runs its tasks in parallel inside that one submission. The orchestrator MUST NOT pre-submit all stages with `--dependency=afterok`.

The requirements of this capability that count five stages or name `download_gfs` describe the M1 chain; they do not constrain `orchestrate_cycle`.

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
- **THEN** the failure is recorded in `ops.pipeline_event` with `entity_type='pipeline_job'`, the failing stage's `entity_id` and `status_to='failed'`: as a `status_change` event with `status_from` (previous status) when polling observed the transition, or as a `timeout` event when the poll timed out. A job that is already terminal at submit has its status on the `submission` event instead, except that with accepted-submit reconcile that event records `submitted` and the terminal status is applied by reconcile
- **THEN** a `status_change` event that fails to write MUST NOT change the outcome: the status write has already landed and the event is evidence only

#### Scenario: Array stages fan out inside one submission per stage

- **WHEN** the orchestrator builds the job chain of a cycle
- **THEN** `convert` MUST be one single-job submission, and `forcing`, `forecast`, `parse` and `state_save_qc` MUST each be one job-array submission (`--array`) with one task per active basin of the cycle
- **THEN** `publish` MUST be one single-job submission, or no submission when `NHMS_PUBLISHED_ARTIFACT_ROOT` is set and it runs inside the orchestrator
- **THEN** two stages of one cycle MUST NOT run at the same time: the only parallelism is between the tasks of one array stage
- **THEN** a cycle that succeeds without a retry MUST make at most one submission per stage of its chain, submitted lazily

---

### Requirement: Pipeline job tracking

The orchestrator SHALL write one `ops.pipeline_job` record per stage per cycle. Each record MUST track the `slurm_job_id`, `job_type`, status, log URI, and timing information (`submitted_at`, `started_at`, `finished_at`) to enable monitoring and debugging.

#### Scenario: Pipeline job record is created on submission

- **WHEN** a stage job is submitted to the Slurm Gateway
- **THEN** an `ops.pipeline_job` record MUST be inserted with:
  - `job_type`: one of `download`, `canonical`, `forcing`, `forecast`, `parse`
  - `slurm_job_id`: the mock job ID returned by the gateway (e.g., `mock_1001`)
  - `status`: `submitted`
  - `log_uri`: S3 URI to the expected log file
  - `submitted_at`: UTC timestamp of submission
  - `started_at`: NULL (not yet started)
  - `finished_at`: NULL (not yet finished)

#### Scenario: Pipeline job record is updated on status change

- **WHEN** the gateway reports a job status change (e.g., `submitted` → `running`)
- **THEN** the corresponding `ops.pipeline_job` record MUST be updated with the new `status`
- **THEN** `started_at` MUST be set when status transitions to `running`
- **THEN** `finished_at` MUST be set when status reaches a terminal state (`succeeded`, `failed`, `cancelled`)

#### Scenario: All five stages produce pipeline job records for a complete run

- **WHEN** a forecast cycle completes successfully end-to-end
- **THEN** exactly 5 `ops.pipeline_job` records MUST exist for that pipeline
- **THEN** all 5 records MUST have `status = succeeded`
- **THEN** each record MUST have non-NULL `submitted_at`, `started_at`, and `finished_at`

---

### Requirement: Pipeline event logging

The orchestrator SHALL write an `ops.pipeline_event` record for every status transition of every stage. Events provide an immutable audit trail of pipeline execution.

#### Scenario: Status transition generates an event

- **WHEN** a pipeline job transitions from one status to another (e.g., `submitted` → `running`)
- **THEN** an `ops.pipeline_event` record MUST be inserted with:
  - `entity_type`: the type of entity (e.g., `pipeline_job` or `hydro_run`)
  - `entity_id`: the identifier of the entity (e.g., the pipeline_job ID or the hydro_run ID)
  - `event_type`: the type of event (e.g., `status_change`)
  - `status_from`: the previous status (NULL for initial submission)
  - `status_to`: the new status
  - `created_at`: UTC timestamp of the transition
  - `message`: optional human-readable description

#### Scenario: Complete successful pipeline generates correct event count

- **WHEN** a 5-stage pipeline completes successfully
- **THEN** at least 10 `ops.pipeline_event` records MUST exist (2 transitions per stage: `submitted→running`, `running→succeeded`)
- **THEN** events MUST be ordered by `created_at` ascending

#### Scenario: Failure event includes diagnostic information

- **WHEN** a stage transitions to `failed`
- **THEN** the `ops.pipeline_event` record MUST include a `message` field with the error description
- **THEN** the `message` MUST include the stage name and the mock gateway error code (if available)

---

### Requirement: End-to-end cycle trigger

The orchestrator SHALL provide a single entry point that accepts a cycle_time and basin_id and triggers the full 5-stage chain from cycle discovery through `river_timeseries` ingestion. This is the primary interface for M1 forecast execution.

#### Scenario: Single trigger starts the full pipeline

- **WHEN** `trigger_forecast(cycle_time="2026050700", basin_id="changjiang_demo")` is called
- **THEN** the orchestrator MUST create a `hydro.hydro_run` record with `status="created"` (run_id e.g., `fcst_gfs_2026050700_changjiang_demo_shud_v12`)
- **THEN** the orchestrator MUST prepare the workspace and update status to `staged`
- **THEN** the orchestrator MUST render the stage 1 sbatch template and submit it
- **THEN** the `hydro.hydro_run` status MUST transition to `submitted` after stage 1 is submitted
- **THEN** the orchestrator MUST lazily submit each subsequent stage only after the previous stage succeeds
- **THEN** as each stage runs, the Slurm gateway updates status to `running`

#### Scenario: Pipeline completion updates hydro_run to parsed

- **WHEN** the final stage (`parse_output`) completes with `succeeded` status
- **THEN** the `hydro.hydro_run` record MUST be updated to `status="parsed"`
- **THEN** `hydro.river_timeseries` MUST contain forecast flow data (variable `q_down`) for the cycle's river segments

#### Scenario: Duplicate trigger for same cycle is rejected

- **WHEN** `trigger_forecast()` is called with a cycle_time and basin_id that already has an active (non-terminal) pipeline
- **THEN** the orchestrator MUST return an error indicating the pipeline is already in progress
- **THEN** no duplicate jobs MUST be submitted

---

### Requirement: Mock gateway integration

The orchestrator SHALL submit all jobs through the Mock Slurm Gateway when `slurm_gateway.backend = mock`. The integration MUST use the gateway's HTTP API for job submission, status polling, and log retrieval.

#### Scenario: Jobs are submitted via Mock Gateway HTTP API

- **WHEN** the orchestrator submits a stage job
- **THEN** it MUST call `POST /api/v1/slurm/jobs` on the Mock Slurm Gateway
- **THEN** the request body MUST include `run_id`, `model_id`, and the rendered sbatch script content
- **THEN** the returned job ID (e.g., `mock_1001`) MUST be stored as `slurm_job_id` in `ops.pipeline_job`

#### Scenario: Status polling uses Mock Gateway endpoint

- **WHEN** the orchestrator checks job progress
- **THEN** it MUST call `GET /api/v1/slurm/jobs/{job_id}` on the Mock Slurm Gateway
- **THEN** the returned status MUST be used to update `ops.pipeline_job` and generate `ops.pipeline_event` records

#### Scenario: Mock gateway delays are respected

- **WHEN** the Mock Gateway is configured with `delay_to_running_seconds=2` and `delay_to_succeeded_seconds=5`
- **THEN** the orchestrator MUST poll at a configurable interval (default 1 second) until the job reaches a terminal state
- **THEN** the orchestrator MUST NOT assume instant completion
- **THEN** the total pipeline duration MUST reflect the sum of mock delays across all 5 stages

#### Scenario: Log retrieval uses Mock Gateway endpoint

- **WHEN** a stage job reaches a terminal state
- **THEN** the orchestrator MUST call `GET /api/v1/slurm/jobs/{job_id}/logs` to retrieve mock log output
- **THEN** the log content MUST be uploaded to the `log_uri` specified in `ops.pipeline_job`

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
