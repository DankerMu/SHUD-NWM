## ADDED Requirements

### Requirement: Output-absence recompute restarts a downstream failure from the forecast stage

The db-free decision ladder SHALL recognise the output-absence recompute geometry: a candidate whose state carries
a failure signal, whose failed stage — the cycle's failed stage after the downstream stage aliases are applied — is
`parse`, `state_save_qc`, `publish` or `copyback`, whose state does not show durable SHUD forecast output (the
predicate the downstream-resume channel uses), and whose failure reason code is in the channel's approved code
set. That set is the seven codes `NODE_FAILURE`, `OUT_OF_MEMORY`, `PREEMPTED`, `SLURM_TIMEOUT`,
`STATE_SAVE_QC_TASK_FAILED`, `PARSE_TASK_FAILED` and `PUBLISH_TASK_FAILED` together with the scheduler-state
transient retry-reason set (`SLURM_DEADLINE`, for example); "its approved code set" in "Pre-Guard Evidence Channels
Consult Permanence" means this union.

The channel is consulted after the manual-retry lane and the downstream-resume channel and before the
permanent-failure guard. When no earlier rung of the ladder decides the candidate — an active or terminal skip, an
identity or cohort-membership blocker, a manual-retry marker — the ladder SHALL NOT resume the failed downstream
stage. It SHALL emit a `retry` decision with reason `recompute_forecast_after_missing_output` whose evidence
carries `decision: retry_missing_forecast_output`, `restart_stage: forecast`,
`failure.classifier: missing_forecast_output_recompute`, `failure.retryable: true`,
`retry_policy.automatic_retry_allowed: true` and `retry_policy.override_reason: missing_forecast_output_recompute`.
The channel reads neither the shared permanence judgement nor the retry budget: this is the exemption recorded
under "Pre-Guard Evidence Channels Consult Permanence", stated here as the channel's own behaviour, and under the
same condition an exhausted retry budget SHALL NOT make a failure of this geometry a permanent failure. Whether an
explicit top-level `permanent: true` stops the channel is not specified by this requirement.

The channel's decision is a forecast restart like any other and SHALL pass the upstream-artifact guard of "Missing
upstream artifacts SHALL demote failure-state retries to a stable repair-eligible blocker". When the guard
refuses, the candidate's decision is the guard's blocker and not the recompute.

A state outside the geometry is not the channel's. When the state carries no failure signal (a cancelled
pipeline, for example), when the failed stage is not one of the four (a `forecast` failure, for example), when
durable SHUD forecast output exists, or when the reason code is outside the approved code set — including a state
that carries no error code anywhere, for which the reader supplies a stage-derived placeholder — the channel
SHALL emit nothing and the remaining rungs of the ladder decide.
The scenario "Multi-member cohort permanent state_save_qc failure blocks members" of
`production-scheduler-orchestration` is such a case: the members' forecast output is durable there.

#### Scenario: A downstream failure without durable forecast output restarts from forecast

- **WHEN** no earlier rung decides the candidate, its failed stage resolves to `parse`, `state_save_qc`, `publish`
  or `copyback` (recorded under the stage's own name or under one of its aliases), its state does not show durable
  SHUD forecast output, its forcing witness is found, and the failure code is in the approved code set (for
  example `NODE_FAILURE`, `OUT_OF_MEMORY`, `PREEMPTED`, the stage's `*_TASK_FAILED` code, or the transient
  `SLURM_DEADLINE`)
- **THEN** the decision is `retry` with reason `recompute_forecast_after_missing_output`, its evidence carries
  `decision: retry_missing_forecast_output`, `restart_stage: forecast`,
  `failure.classifier: missing_forecast_output_recompute` and `retry_policy.automatic_retry_allowed: true`
- **AND** the failed downstream stage is not resumed

#### Scenario: An exhausted downstream budget does not mask the missing forecast output

- **WHEN** in a live (not dry-run) pass a candidate's `state_save_qc` stage has failed with `NODE_FAILURE` as many
  times as its retry limit allows, the pipeline status is `permanently_failed`, no durable SHUD forecast output
  exists, and the candidate's forcing witness is found
- **THEN** the pass submits the candidate with restart stage `forecast`, the candidate is not listed as blocked,
  and its evidence carries `decision: retry_missing_forecast_output`, `failure.retryable: true` and
  `retry_policy.override_reason: missing_forecast_output_recompute`

#### Scenario: A forecast-stage failure is not the recompute geometry

- **WHEN** no earlier rung decides the candidate, its failed stage is `forecast`, no durable SHUD forecast output
  exists, the recorded code is `OUT_OF_MEMORY`, and the candidate's forcing witness is found
- **THEN** the channel emits nothing and, absent another channel's claim, the decision is the permanent-failure
  guard's (`blocked`, reason `permanent_failure_guard`, manual retry required)

#### Scenario: A code outside the approved code set is not recomputed

- **WHEN** no earlier rung decides the candidate, its pipeline or hydro status is `failed`, its failed stage is
  `state_save_qc`, no durable SHUD forecast output exists, its forcing witness is found, and its failure code is
  outside the approved code set — a recorded `OUTPUT_INCOMPLETE`, or no error code anywhere in the state
- **THEN** the decision is not `recompute_forecast_after_missing_output`, no evidence with
  `decision: retry_missing_forecast_output` is produced, and, absent another channel's claim, the decision is the
  permanent-failure guard's

#### Scenario: A state without a failure signal is not recomputed

- **WHEN** no earlier rung decides the candidate, its pipeline and hydro status are `cancelled`, its state names
  failed stage `state_save_qc` and code `NODE_FAILURE`, and no durable SHUD forecast output exists
- **THEN** the decision is not `recompute_forecast_after_missing_output` and no evidence with
  `decision: retry_missing_forecast_output` is produced; the cancelled-candidate rung decides (`blocked`, reason
  `manual_retry_required_after_cancelled`)

#### Scenario: A missing forcing package blocks the recompute

- **WHEN** a candidate matches the recompute geometry and the forcing package reference recorded in its state,
  bound to the candidate's own identity, names a package that is absent from the object store
- **THEN** the decision is `blocked` with reason `missing_forcing_package_uri`, and the blocker's artifact-guard
  evidence names the planned decision `retry_missing_forecast_output`
- **AND** a live pass with no missing-forcing repair authorization for the cycle submits no forecast for the
  candidate
