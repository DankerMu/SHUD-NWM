# strict-warm-start Specification

## Purpose
Define strict forecast warm start: a forecast starts only from the usable, lineage-compatible state snapshot whose
valid time equals its cycle time, and a missing or invalid successor fails with a stable error and no side effects
instead of falling back, except for the first cycle of a model without prior state. The scheduler's comparison of a
terminal run's recorded initial state with the strict resolution decides reuse or recompute.

## Requirements

### Requirement: Strict Forecast Warm-Start Mode

The orchestrator SHALL support an explicit strict forecast warm-start mode for
business production forecast runs.

#### Scenario: Production env enables strict mode

- **GIVEN** `NHMS_REQUIRE_FORECAST_WARM_START=true`
- **WHEN** orchestrator config is constructed from the production environment
- **THEN** strict forecast warm-start mode is enabled
- **AND** forecast staging must enforce exact-successor state validation

#### Scenario: Non-strict compatibility remains available

- **GIVEN** strict forecast warm-start mode is disabled
- **WHEN** a forecast or analysis path has no exact successor state
- **THEN** existing non-strict fallback or cold-start behavior remains available
- **AND** legacy non-production tests can opt out of strict mode

### Requirement: Strict Mode Requires Exact Successor State

In strict mode, a forecast run SHALL use only an exact successor state snapshot
whose `valid_time` equals the target `cycle_time`.

#### Scenario: Exact successor exists for 00 to 12

- **GIVEN** strict mode is enabled
- **AND** the target forecast cycle is UTC `12`
- **AND** an exact state snapshot exists with `valid_time == cycle_time`
- **AND** the state has `lead_hours == 12`
- **AND** the state is usable, QC-passing, and lineage-compatible
- **WHEN** the forecast is staged
- **THEN** that state is selected as the initial state
- **AND** the run manifest records `initial_state.valid_time == cycle_time`
- **AND** runtime `init_mode` indicates warm start

#### Scenario: Exact successor exists for 12 to next-day 00

- **GIVEN** strict mode is enabled
- **AND** the target forecast cycle is UTC `00`
- **AND** an exact state snapshot exists with `valid_time == cycle_time`
- **AND** the state has `lead_hours == 12`
- **WHEN** the forecast is staged
- **THEN** that state is selected as the initial state
- **AND** no older latest-usable state is considered

#### Scenario: Exact successor is missing

- **GIVEN** strict mode is enabled
- **AND** no exact state snapshot exists for `valid_time == cycle_time`
- **WHEN** the forecast is requested
- **THEN** the orchestrator returns a stable missing-successor error
- **AND** the error code is `warm_start_successor_checkpoint_missing`
- **AND** it does not call latest-usable fallback
- **AND** it does not write a run manifest, create or update a hydro_run, or
  submit Slurm work

#### Scenario: Newly registered model may seed its first cycle cold

- **GIVEN** generation-scoped state history proves the model has no prior state in any generation
- **AND** the scheduler records `cold_new_model` with `cold_start_reason=no_prior_history`
- **WHEN** the model's first forecast cycle is staged
- **THEN** that first cycle may use cold start with `init_mode=1`
- **AND** after it produces a successor checkpoint, the next cycle is governed by exact-successor
  strict warm-start rules and may not cold-start again

### Requirement: Strict Mode Rejects Invalid Successor States

In strict mode, an exact successor state SHALL be rejected when it is unusable,
QC-failing, lineage-incompatible, or not the previous allowed-cycle `+12h`
checkpoint.

#### Scenario: Exact state is unusable or fails QC

- **GIVEN** strict mode is enabled
- **AND** an exact state exists for the target cycle
- **AND** the state has `usable_flag=false` or fails the state-variable QC hook
- **WHEN** the forecast is requested
- **THEN** the orchestrator returns a stable unusable/QC error
- **AND** the error code is `warm_start_successor_checkpoint_unusable`
- **AND** no run manifest, hydro_run, or Slurm side effect is produced

#### Scenario: Selected exact state becomes unavailable during runtime staging

- **GIVEN** strict mode selected an exact successor and the runtime manifest records
  `warm_start_policy=exact_required`
- **WHEN** the state object is missing, unreadable, or has a checksum mismatch during staging
- **THEN** runtime fails with a stable warm-state-unavailable error
- **AND** it does not query an older state and does not change the manifest to cold start

#### Scenario: Exact state lineage does not match target

- **GIVEN** strict mode is enabled
- **AND** an exact state exists for the target cycle
- **AND** the state source, model package version, or model package checksum does
  not match the target forecast
- **WHEN** the forecast is requested
- **THEN** the orchestrator returns a stable lineage mismatch error
- **AND** the error code is `warm_start_lineage_mismatch`
- **AND** no run manifest, hydro_run, or Slurm side effect is produced

#### Scenario: Exact state is not the +12h successor checkpoint

- **GIVEN** strict mode is enabled
- **AND** an exact state exists for the target cycle
- **AND** the state `lead_hours` is not `12`
- **WHEN** the forecast is requested
- **THEN** the orchestrator returns a stable lineage mismatch error
- **AND** the error code is `warm_start_lineage_mismatch`
- **AND** the state is not used as a forecast initial state

### Requirement: Prefilled Warm-Start Fields Use Same Strict Validator

Scheduler-prefilled warm-start fields SHALL NOT bypass strict exact-successor
validation.

#### Scenario: Scheduler prefilled state is invalid

- **GIVEN** strict mode is enabled
- **AND** the scheduler provides `init_state_uri` or `init_state_id` on a basin
- **AND** the referenced or described state is not an exact, usable,
  QC-passing, lineage-compatible `lead_hours=12` successor
- **WHEN** `orchestrate_cycle` applies cohort warm-start fields
- **THEN** orchestration fails with the same stable strict warm-start error
- **AND** no cycle-stage manifest, run manifest, hydro_run, or Slurm side effect
  is produced

#### Scenario: Scheduler prefilled state is valid

- **GIVEN** strict mode is enabled
- **AND** the scheduler provides a valid exact successor state on a basin
- **WHEN** `orchestrate_cycle` applies cohort warm-start fields
- **THEN** the state remains selected
- **AND** the same state identity, checksum, valid time, and lineage flow into
  the scheduler basin record, cycle-stage entries, and runtime manifest

### Requirement: Terminal init-state comparison SHALL distinguish absence from conflict via a single shared helper

The scheduler SHALL evaluate a terminal decision's recorded init-state identity against the strict warm start resolution through one shared helper returning exactly one of `match`, `absent`, `conflict`. Comparison SHALL be per-present-field: `absent` means the terminal evidence carries no init-state identity fields at all; when `init_state_id` is present, every additionally present field (`checksum`, `uri`, `valid_time`; redaction placeholders skipped as today) SHALL agree for `match`; any present field in disagreement SHALL classify as `conflict`. A record carrying only `init_state_id` SHALL retain today's match semantics unchanged; a record carrying other identity fields without `init_state_id` SHALL classify as `conflict`. The helper SHALL be a pure field comparison: the candidate path's existing special branches — the `candidate_state` terminal-source branch and the `COLD_START_QUARANTINED` escape — SHALL remain candidate-side short-circuits ahead of the helper and SHALL NOT enter the verdict path; when the strict resolution is READY but carries no `candidate_state` (the cold-start generation shapes), the verdict path SHALL bypass the helper and keep today's gap behavior unchanged; when the strict resolution is NOT READY **and its reason appears in the closed allowlist of reasons meaning "no predecessor state exists"** — the verdict path SHALL bypass the helper and classify `unverifiable`, which the cycle-completion verdict tolerates if and only if the successor state proves continuity; a not-ready reason outside that allowlist SHALL classify `conflict` and keep today's hard gap. The discriminator is the strict resolution's READY flag, never the mere presence or absence of `candidate_state`. This reverses the previously recorded decision that a strict resolution naming no state keeps the gap unconditionally: that decision was taken when the verdict path was reachable only for a ready strict resolution, so "names no state" could only mean a cold-start shape. Evaluating the terminal decision before the strict early-return makes the not-ready case reachable, where "names no state" instead means the checkpoint the candidate would have needed is missing — which says nothing about whether the run already completed. The verdict path SHALL consume this helper for the init-identity field comparison.

The candidate path's final `hydro_run`-record comparison SHALL retain the selected-driven strict semantics (`_warm_state_record_matches`: a field present on the selected state but absent on the observed record is a mismatch) as its default, with exactly one narrow upgrade. When the terminal `hydro_run` record's `init_state_id` equals the strict resolution's selected `state_id` and none of the record's remaining identity fields disagrees — that is, each is either **absent** or **present and in agreement**, the per-present-field `match` classification defined above; the strictly id-only case is the shape every file-journal `hydro_run` writer produces — the scheduler SHALL consult `run_manifest_initial_state`. A full four-field match there SHALL admit the candidate through the existing terminal reuse exit; the candidate SHALL be reported skipped with its terminal reason and SHALL NOT be resubmitted. Anything else SHALL classify as not-match exactly as today.

The upgraded shape SHALL remain subject to every admission gate that already follows the terminal reuse decision — in particular the successor-state readiness gate, which SHALL apply to an id-only record admitted by the run manifest exactly as it applies to a record matching on all four of its own fields.

The upgrade SHALL NOT widen any other route. Where the run manifest is absent, or any run-manifest field disagrees, or the terminal record's own present fields disagree, or the record carries no identity fields at all, or the record carries identity fields without `init_state_id`, the decision SHALL remain the budgeted `strict_warm_start_terminal_init_state_mismatch` path (#1173) and SHALL NOT be rerouted onto the unbudgeted `strict_warm_start_terminal_run_manifest_missing` retry. Reuse on `init_state_id` alone is forbidden: the run manifest's `checksum` is what preserves the repaired-checkpoint protection, under which a corrupt object's repaired successor keeps its deterministic `state_id` while its checksum changes.

For a terminal `hydro_run` record whose `init_state_id` matches and whose run manifest proves all four fields, the candidate path and the cycle-completion verdict path SHALL reach the same conclusion that the record is current. Outside that shape the two paths MAY differ, and the differences named above — the candidate-side special branches and the budget routing — are contract rather than drift. The candidate path's remaining admission segments are out of scope.

#### Scenario: Absence is distinguished from conflict

- **WHEN** a terminal-success row carries no init-state identity fields
- **THEN** the helper returns `absent`, not `conflict`

#### Scenario: Legacy id-only records keep matching

- **WHEN** a terminal row carries only `init_state_id` and it equals the strict resolution's state id
- **THEN** the helper returns `match`, byte-identical in effect to today's verdict-side behavior

#### Scenario: Id-only terminal record is reused when the run manifest proves the init state

- **WHEN** the candidate admission ladder compares a strict `candidate_state` carrying a checksum against a terminal `hydro_run` record carrying only a matching `init_state_id`, and `run_manifest_initial_state` matches the selected state on all four identity fields, and no successor-state readiness gate intervenes (the successor state, where one is resolved, is ready)
- **THEN** the candidate is reported skipped through the terminal reuse exit, no `retry_strict_warm_start_terminal_init_state_mismatch` decision is emitted, and no forecast work is resubmitted

#### Scenario: Partially recorded but agreeing terminal record is reused on the same terms

- **WHEN** the terminal `hydro_run` record carries a matching `init_state_id` plus at least one further identity field that AGREES with the strict resolution, its remaining fields absent, and `run_manifest_initial_state` matches the selected state on all four identity fields, and no successor-state readiness gate intervenes
- **THEN** the candidate is reported skipped through the terminal reuse exit, exactly as for the strictly id-only shape — the discriminator is absence-versus-disagreement, never the number of recorded fields

#### Scenario: Id-only terminal record without a run manifest stays on the budgeted path

- **WHEN** the candidate admission ladder compares a strict `candidate_state` carrying a checksum against a terminal `hydro_run` record carrying only a matching `init_state_id`, and no `run_manifest_initial_state` is recorded
- **THEN** the candidate is classified not-match and routed through the budgeted `strict_warm_start_terminal_init_state_mismatch` decision — never through the unbudgeted `strict_warm_start_terminal_run_manifest_missing` retry

#### Scenario: Repaired checkpoint is still recomputed

- **WHEN** the terminal `hydro_run` record carries only an `init_state_id` equal to the selected state's, but `run_manifest_initial_state` carries a `checksum` that disagrees with the selected state's
- **THEN** the candidate is classified not-match, the budgeted mismatch decision is emitted, and the forecast is recomputed

#### Scenario: Any present-field disagreement is conflict

- **WHEN** a terminal row carries `init_state_id` plus at least one further identity field and any present field disagrees with the strict resolution
- **THEN** the helper returns `conflict`

#### Scenario: Candidate-path special branches stay candidate-side

- **WHEN** the candidate ladder evaluates a terminal whose evidence takes the `candidate_state` terminal-source branch or the `COLD_START_QUARANTINED` escape
- **THEN** the candidate-side wrapper short-circuits to match ahead of the helper, the emitted candidate decision shapes are unchanged from today, and the cycle-completion verdict path never inherits these escapes — it classifies the same shapes through the plain helper (`absent`), so their completion still requires proven successor continuity (the design's named cold-seed residual risk)

#### Scenario: Strict resolution without candidate_state keeps gap

- **WHEN** the strict warm-start resolution is ready but carries no `candidate_state` (cold-start generation shapes)
- **THEN** the verdict path bypasses the helper and the cycle verdict remains `gap` as today

#### Scenario: Not-ready strict resolution classifies unverifiable rather than conflict

- **WHEN** the strict warm-start resolution is not ready, so it names no state to compare against, and the terminal decision is a success
- **THEN** the verdict path returns `unverifiable` rather than `conflict`, and the cycle verdict is decided by the successor-continuity rule rather than by an unconditional gap

#### Scenario: Shared helper value domain is unchanged

- **WHEN** the shared init-state comparison helper is invoked
- **THEN** it still returns exactly one of `match`, `absent`, `conflict` — `unverifiable` is produced by the verdict-path wrapper ahead of the helper and never by the helper itself

### Requirement: Stage-less forcing-input manual retry stays full-chain on the strict lane

When a manual retry has no restart stage and its state evidence carries the forcing-input failure marker, the strict warm-start upgrader's result SHALL NOT replace it: the decision stays a full-chain retry and the next pass submits convert, forcing and forecast. Retries without this marker and without the pre-forecast failure marker (see "A stage-less manual retry of a failed convert or forcing stays full-chain on the strict lane") SHALL keep the existing upgrade and fallback behaviour. A limited checksum read of a missing or unreadable forcing object SHALL report a forcing-family error code that the forcing-input matcher recognises, and SHALL report the limit code only for a real limit violation.

#### Scenario: Forcing package failure before the run manifest reaches the object store
- **WHEN** a forecast failed with `FORCING_PACKAGE_CHECKSUM_MISMATCH`, no `input/manifest.json` exists in the object store, strict warm start is required and the operator marks a manual retry
- **THEN** the decision has no restart stage, its reason is not `strict_warm_start_retry_run_manifest_mismatch`, and convert, forcing and forecast are submitted

#### Scenario: Missing direct-grid tsd.forc member
- **WHEN** the direct-grid package lacks its `.tsd.forc` member
- **THEN** the runtime error code is not `DIRECT_GRID_TSD_FORC_TOO_LARGE` and the forcing-input matcher returns true

### Requirement: A stage-less manual retry of a failed convert or forcing stays full-chain on the strict lane

When a manual-retry marker is the decision for a candidate, the decision carries no restart stage, and the failed stage — resolved on the scope-blind failed-stage axis, so a failure recorded on a model-less cohort row counts — is `convert` or `forcing`, and the candidate's own forecast output is not durable, the decision's state evidence SHALL carry `manual_retry_pre_forecast_failure` set to `true`. The key SHALL be absent in every other case: a failed `forecast`, a failed stage after forecast, a failed stage that does not resolve (`download` does not), a candidate whose own forecast output is durable (the failed convert or forcing row is then another cohort's or an older attempt's, and the retry must not resume that forecast unchecked), and any decision that is not a manual retry. The status that made the marker necessary does not matter: the key SHALL be written whenever the decision is the manual retry and the conditions above hold — for a `permanently_failed` row, a `cancelled` row, and a `failed` row at its retry limit alike. (A cancelled forcing row behind a succeeded convert does not reach the manual-retry decision at all: the chain resumes at forcing by itself, marked or not.)

On a cycle whose strict warm-start resolution is present, the strict warm-start upgrader's result SHALL NOT replace a retry decision that carries this marker with the value `true` and no restart stage: the decision stays the stage-less full-chain retry, it carries none of the upgrader's evidence (`planned_retry_decision`, `planned_retry_reason`, a `forecast` restart stage), and the forcing witness is not what decides it. The retry SHALL be dispatched as the same manual retry is when the strict resolution is None: while the cycle's canonical product is not ready, on the failed `…_convert_cohort_<digest>` run as the failed row's `_retry_<n>` successor; once it is ready, on a full-chain run (`…_full_cohort_<digest>`, `…_full_<model>`), carrying the marker's retry attempt. Its forecast takes the strict-selected warm state like any dispatch of that cycle.

The upgrade SHALL still apply to a stage-less manual retry whose failed stage is after forecast, and to every retry without a marker. A cycle whose strict warm-start resolution is not ready stays blocked by the strict reason; this requirement does not release it.

#### Scenario: A marked permanently failed convert is re-run on a warm cycle

- **WHEN** a cycle's convert row is `permanently_failed`, the cycle's strict warm-start resolution is ready, and the operator marks the failed run for a manual retry
- **THEN** on the next pass each member's decision is the stage-less manual retry with `manual_retry_pre_forecast_failure` `true` and no `planned_retry_decision`
- **AND** convert is submitted under the `_retry_1` successor of the failed run, and no member is blocked with `forcing_version_row_absent`

#### Scenario: The same holds for a one-model cohort and for a failed forcing

- **WHEN** the permanently failed row is a one-model cohort's convert row, or a forcing row after a successful convert
- **THEN** the marked candidates' decisions carry the marker, are not rewritten into a `forecast` restart, and they are dispatched under the run the canonical layout gives, as stated above

#### Scenario: A stage after forecast is still upgraded

- **WHEN** an operator marks a candidate whose `state_save_qc` failed and whose own forecast output is not provably durable, on a cycle whose strict resolution is ready
- **THEN** the decision carries no `manual_retry_pre_forecast_failure` and is rewritten by the upgrader as before

#### Scenario: A candidate whose own forecast is durable gains no marker

- **WHEN** the newest failed row visible to a marked candidate is a convert row, and the candidate's own forecast output is durable
- **THEN** the decision carries no `manual_retry_pre_forecast_failure` and the upgrader's result stands

#### Scenario: The forecast of the recovered retry starts from the strict-selected state

- **WHEN** the recovered full-chain retry reaches its forecast
- **THEN** the run manifest's initial state is the state the strict resolution selected for that candidate

#### Scenario: An unresolved failed stage gains no marker

- **WHEN** the marked candidate's failed stage does not resolve to a chain stage
- **THEN** the decision carries no `manual_retry_pre_forecast_failure`

#### Scenario: A strict resolution that is not ready still blocks

- **WHEN** a marked convert failure belongs to a cycle whose strict warm-start resolution is not ready
- **THEN** the candidate stays blocked with the strict reason and nothing is submitted
