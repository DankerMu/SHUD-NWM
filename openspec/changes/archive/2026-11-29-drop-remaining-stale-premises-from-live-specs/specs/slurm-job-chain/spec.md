## MODIFIED Requirements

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
