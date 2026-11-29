# job-retry-mechanism

## ADDED Requirements

### Requirement: The output-absence recompute SHALL be capped per candidate and cycle by a count of its own

The file journal SHALL record, on the cohort master row of every forecast submission it reserves, which of the
reserved models the scheduler restarted through the output-absence recompute channel: the models whose state
evidence carries `decision: retry_missing_forecast_output` at reservation and that no earlier reservation of the
same chain invocation recorded (see the next paragraph). The record (`missing_output_recompute_model_ids`) is
written once at reservation and SHALL NOT change afterwards; a master row without it — every row written before
this requirement — records no model.

The journal SHALL count, for a source, a cycle and a model, the cohort master rows of that cycle whose record names
the model, whatever their status — a reservation later released, refused by Slurm or failed counts as well. One
counted row is one restart the scheduler decided through the channel: within one chain invocation the record names
a model only on the first forecast cohort reservation that carries the recompute decision for it; a forecast
reservation the same invocation makes again — an inline retry of a failed forecast stage or a nested retry of its
failed array tasks — does not name it. Rows of another cycle or model, per-model terminal copies, and masters
stamped only for a quarantine rerun or a budget re-entry are not counted.

Candidate evaluation SHALL consult that count after the decision ladder and after every rewrite of the ladder's
decision. When the decision is still the recompute (`decision: retry_missing_forecast_output`) and the count is two
or more, the candidate SHALL be `blocked` with reason `missing_forecast_output_recompute_exhausted`; its evidence
SHALL carry `decision: blocked_missing_forecast_output_recompute_exhausted`, `restart_stage: forecast`,
`force_native_shud_rerun: false`, `retry_policy.automatic_retry_allowed: false`, `retry_policy.manual_retry_required: true`,
`retry_policy.occurrences` (the count) and `retry_policy.occurrence_threshold` (the threshold), and no forecast is
submitted for it. The threshold is a constant, not a tunable. A count of zero or one
leaves the recompute decision unchanged.

The cap reads only the count. It SHALL NOT read the retry budget: a candidate below the cap with an exhausted
downstream budget is still recomputed. It is consulted only for a recompute decision, so a blocker the ladder
returned first — the upstream-artifact guard's, or the permanent-failure guard's for a state that carries top-level
`permanent: true` — stands, and a manual-retry marker, whose lane precedes the channel, is not capped. The count is
per candidate and cycle and is never reset; a forecast submission minted by a manual retry is not counted. When the
repository offers no such count, or the journal cannot be read, the recompute decision SHALL stand.

The blocked decision SHALL be listed for the operator with the other decisions that require a manual retry, and it
SHALL NOT be a decision that forces a terminal resubmission. Its exit is the manual-retry marker; it is not a
decision `confirm-operator-reentry` accepts. The candidate's cycle stays incomplete while it is blocked, as for a
candidate blocked by the permanent-failure guard.

#### Scenario: The third recompute of a candidate in a cycle is blocked

- **WHEN** a candidate matches the recompute geometry, its forcing witness is found, and the journal holds two
  cohort master rows of its cycle whose recompute record names its model
- **THEN** the candidate is `blocked` with reason `missing_forecast_output_recompute_exhausted`, its evidence
  carries `decision: blocked_missing_forecast_output_recompute_exhausted`, `retry_policy.occurrences: 2`,
  `retry_policy.occurrence_threshold: 2` and `retry_policy.manual_retry_required: true`
- **AND** a live pass submits no forecast for it and lists it among its blocked candidates

#### Scenario: The first and the second recompute are not blocked

- **WHEN** a candidate matches the recompute geometry, its forcing witness is found, and the journal holds no, or
  one, cohort master row of its cycle whose recompute record names its model
- **THEN** the decision is `retry` with reason `recompute_forecast_after_missing_output`
- **AND** the cohort master reserved for that restart records the model in `missing_output_recompute_model_ids`

#### Scenario: A forecast retried inside one invocation is one recompute

- **WHEN** a candidate whose cycle holds no cohort master naming it in `missing_output_recompute_model_ids` is
  recomputed, its forecast cohort submission fails with `NODE_FAILURE`, the chain retries the forecast stage inside
  the same invocation, and the retry succeeds
- **THEN** exactly one cohort master of the cycle records the model in `missing_output_recompute_model_ids`
- **AND** when the downstream stage then fails again without durable forecast output, the next evaluation is `retry`
  with reason `recompute_forecast_after_missing_output`

#### Scenario: The cap does not read the retry budget

- **WHEN** a candidate's `state_save_qc` stage has failed with `NODE_FAILURE` as many times as its retry limit
  allows, the pipeline status is `permanently_failed`, no durable SHUD forecast output exists, its forcing witness
  is found, and the journal holds one cohort master row whose recompute record names its model
- **THEN** the candidate is recomputed from `forecast` and is not listed as blocked

#### Scenario: A repairable blocker is shown before the cap

- **WHEN** a candidate at the cap matches the recompute geometry and its recorded forcing package is absent from
  the object store
- **THEN** the decision is `blocked` with reason `missing_forcing_package_uri`, not
  `missing_forecast_output_recompute_exhausted`

#### Scenario: A manual retry is not capped

- **WHEN** a candidate at the cap carries an active manual-retry marker
- **THEN** the decision is the manual retry's, not `missing_forecast_output_recompute_exhausted`, and the forecast
  master reserved for it records no model in `missing_output_recompute_model_ids`

#### Scenario: A re-decision after a status sync is capped too

- **WHEN** a candidate at the cap is first seen with an active Slurm job (the ladder's `active_slurm_job` skip, or
  the pass's active-job listing), the status sync of the same live pass turns that job terminal, and the
  re-decision is the recompute
- **THEN** the candidate is `blocked` with reason `missing_forecast_output_recompute_exhausted`

#### Scenario: Only recompute submissions are counted

- **WHEN** the journal holds, for a candidate's cycle, two cohort master rows that name its model only in the
  quarantine-rerun record, or that carry no record at all, and the candidate matches the recompute geometry
- **THEN** the count is zero and the candidate is recomputed

#### Scenario: Without a count there is no cap

- **WHEN** a candidate matches the recompute geometry and the repository offers no recompute count, or the journal
  cannot be read
- **THEN** the decision is `retry` with reason `recompute_forecast_after_missing_output`

## MODIFIED Requirements

### Requirement: Pre-Guard Evidence Channels Consult Permanence

Every db-free decision-ladder evidence channel that can emit an automatic-retry decision before the permanent-failure guard — except the output-absence recompute channel, recorded exempt below — SHALL consult a single shared permanence judgement before overwriting a permanent failure classification, and SHALL refuse the overwrite when the failure's classification proves the channel's remedy cannot address the cause.

The permanent-failure guard remains consulted at emitting return points
(never as an unconditional pre-pass). The recorded-code scoping governs the
downstream-resume channel's unknown-code clause only: reader-synthesized
placeholder codes (defaults fabricated when the state records no error code at all)
are not evidence under that clause and keep their existing behavior,
including the existing classifier-based refusals; the raw-manifest and
model-package channels consult the judgement for every permanent
classification, recorded code or not. The clause's recorded-code domain is
scoped to codes recorded by the failing stage itself — stale codes from
recovered stages or retry-history keys are not evidence for the domain split,
even though they still supply the reason-code text. The fabrication condition
and the domain condition are therefore different sets: a failure whose own
stage recorded nothing sits in the placeholder domain even when a stale code
elsewhere supplies its classification.

This requirement carves out deliberate, recorded exceptions to "Retry
Guard — Non-Transient Error Exclusion" (and, where noted, to the
unknown-code default and max-retries clauses) for three geometries whose
structural evidence proves the remedy causal — these are recorded
exceptions to those clauses' blanket prohibitions, not reinterpretations:

- **Output-absence recompute** (ruled in #1161): when durable forecast
  output is absent, the recompute channel may schedule an automatic restart
  from the forecast stage for its approved code set (including
  `OUT_OF_MEMORY`), including with an exhausted retry budget (the channel
  carries no retry-budget gate; how often it may fire for one candidate and
  cycle is bounded by its own count — see "The output-absence recompute
  SHALL be capped per candidate and cycle by a count of its own"), and is
  exempt from the consultation obligation
  above (it gates on its own approved code set instead; an explicit
  top-level `permanent: true` in the state still stops it — see
  "Output-absence recompute restarts a downstream failure from the forecast
  stage").
- **Raw-manifest repair and post-repair downstream retry**: when the
  geometry itself evidences an input defect (a manifest probed missing
  after a previously successful download, or a repair download newer than
  the failure), the channels may re-emit their repair/retry decisions for
  any recorded code outside the remedy-non-causal classes — input-defect
  codes (e.g. `INVALID_MANIFEST`), unknown-default codes (e.g.
  `SLURM_JOB_FAILED`), and other listed non-transient codes (e.g.
  `OUTPUT_INCOMPLETE`) — including with an exhausted retry budget.
- **Model-package refresh** (ruled in #1161): when the model package
  genuinely changed, the refresh channel may claim codes outside its own
  refusal set (e.g. `TEMPLATE_NOT_ALLOWED`), because the changed package is
  itself the causal remedy for policy/template rejections, including with
  an exhausted retry budget.

Manual-retry paths are out of scope: their emitted decision, reason, and
retry policy are unchanged (the `failure.retryable` evidence field narrows
with the shared classification).

#### Scenario: Raw-manifest repair channels refuse remedy-non-causal permanent codes

- **WHEN** a candidate's failure state matches the missing-raw-manifest
  repair geometry (or the repaired-raw-manifest downstream geometry) and the
  recorded failure classifies as permanent with a classification proving the
  input-repair remedy non-causal (resource/configuration or policy/permission
  class — at minimum `OUT_OF_MEMORY`)
- **THEN** the channel SHALL NOT emit a retry decision — the ladder falls
  through to the remaining channels and, absent another legitimate claim,
  to the permanent-failure guard with `automatic_retry_allowed: false`

#### Scenario: Raw-manifest geometry evidence keeps other codes repairable

- **WHEN** the same raw-manifest geometries match with any other recorded
  code — input-defect codes (e.g. `INVALID_MANIFEST`) or unknown codes
  defaulted non-transient (e.g. `SLURM_JOB_FAILED`), including with an
  exhausted retry budget
- **THEN** the repair/downstream-retry decision SHALL be emitted exactly as
  before — the geometry itself (a manifest probed missing after a previously
  successful download, or a repair download newer than the failure) is the
  causal evidence that re-ingesting input is on point, and the repair remedy
  SHALL NOT be retired for production code shapes

#### Scenario: Downstream resume refuses recorded permanent and unknown-default codes

- **WHEN** a candidate with durable SHUD output fails a downstream stage
  with a genuinely recorded code that is non-transient (e.g.
  `OUTPUT_INCOMPLETE`, or a recorded `PARSE_FAILED` since the
  stage-failure family joined the non-transient list) or unknown and
  defaulted non-transient (e.g. a recorded `SLURM_JOB_FAILED`), or whose
  retry budget is exhausted
- **THEN** the downstream-resume channel SHALL NOT emit a resume decision;
  a recorded transient code within budget SHALL keep the existing resume
  behavior unless the state explicitly marks the failure permanent
  (top-level `permanent: true`, which forces permanence — see the top-level
  key scenario below)

#### Scenario: Synthesized placeholder codes keep existing downstream behavior

- **WHEN** a downstream failure state records no error code for the failing
  stage itself (stale codes elsewhere in the state — recovered stages,
  retry-history keys — do not count, even when such a stale code still
  supplies the classification's reason code), so the classification rests on
  no code this failure recorded — a stage-derived placeholder the reader
  synthesizes when the state carries no code at all
- **THEN** the downstream-resume decision SHALL behave exactly as before
  this change — the unknown-code clause governs recorded codes, not
  reader-fabricated defaults

#### Scenario: Top-level state retryable cannot whiten a permanent code

- **WHEN** a candidate state carries a top-level `retryable: true` key while
  its failure classifies as permanent (e.g. `OUT_OF_MEMORY`)
- **THEN** the permanence classification SHALL stand and the decision falls
  to the permanent-failure guard; the top-level key MAY only reassert
  retryability for codes whose classification is already retryable, and an
  explicit top-level `permanent: true` still forces permanence

#### Scenario: Model-package refresh and output-absence recompute rulings unchanged

- **WHEN** a candidate matches the model-package refresh geometry (permanent
  failure + changed package, refusing the resource-configuration class and
  `OUT_OF_MEMORY`), or the missing-forecast-output recompute geometry with a
  code in its approved recompute set and no top-level `permanent: true` in
  the state
- **THEN** both channels SHALL behave exactly as before this change — the
  refresh channel's refusal list moves to the shared judgement source with
  zero semantic change, and a code refused by the raw-manifest channels MAY
  still be legitimately claimed by the refresh channel when the package
  genuinely changed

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
same condition an exhausted retry budget SHALL NOT make a failure of this geometry a permanent failure.

An explicit top-level `permanent: true` in the candidate's state is not covered by that exemption. When the state
carries it, the channel SHALL emit nothing and the remaining rungs of the ladder decide, as for the
downstream-resume channel. The key is the state's own top-level key, read as the boolean `true`: a permanent
classification derived from the failure code or from the retry budget, and the pipeline status
`permanently_failed`, are not that key and do not stop the channel. The channel stops before its forecast restart
is offered to the upstream-artifact guard, so the guard's blocker for a recompute is not produced either. The
scenarios of this requirement that do not name the key describe a state that does not carry it.

The decision this requirement describes is the decision of the db-free ladder. Candidate evaluation applies a cap
to it afterwards — "The output-absence recompute SHALL be capped per candidate and cycle by a count of its own" — and the scenarios of this
requirement describe a candidate below that cap.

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

#### Scenario: An explicit top-level permanent marker stops the recompute

- **WHEN** no earlier rung decides the candidate, its failed stage is `parse`, `state_save_qc` or `publish`, no
  durable SHUD forecast output exists, its failure code is in the approved code set (`NODE_FAILURE`, for example)
  and its retry budget is not exhausted, its forcing witness is found, and its state carries top-level
  `permanent: true`
- **THEN** the decision is not `recompute_forecast_after_missing_output`, no evidence with
  `decision: retry_missing_forecast_output` is produced, and, absent another channel's claim, the decision is the
  permanent-failure guard's (`blocked`, reason `permanent_failure_guard`)
- **AND** for failed stage `copyback` the channel emits nothing either; when the state records no copyback source
  the guard's upstream-artifact check decides (`blocked`, reason `missing_copyback_source`)
- **AND** the same state with the recorded forcing package absent from the object store is not decided
  `missing_forcing_package_uri`: for `parse`, `state_save_qc` and `publish` the decision is still
  `blocked` / `permanent_failure_guard`
- **AND** the same state without the key, or with top-level `permanent: false`, is recomputed
