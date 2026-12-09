## ADDED Requirements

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

## MODIFIED Requirements

### Requirement: Stage-less forcing-input manual retry stays full-chain on the strict lane

When a manual retry has no restart stage and its state evidence carries the forcing-input failure marker, the strict warm-start upgrader's result SHALL NOT replace it: the decision stays a full-chain retry and the next pass submits convert, forcing and forecast. Retries without this marker and without the pre-forecast failure marker (see "A stage-less manual retry of a failed convert or forcing stays full-chain on the strict lane") SHALL keep the existing upgrade and fallback behaviour. A limited checksum read of a missing or unreadable forcing object SHALL report a forcing-family error code that the forcing-input matcher recognises, and SHALL report the limit code only for a real limit violation.

#### Scenario: Forcing package failure before the run manifest reaches the object store
- **WHEN** a forecast failed with `FORCING_PACKAGE_CHECKSUM_MISMATCH`, no `input/manifest.json` exists in the object store, strict warm start is required and the operator marks a manual retry
- **THEN** the decision has no restart stage, its reason is not `strict_warm_start_retry_run_manifest_mismatch`, and convert, forcing and forecast are submitted

#### Scenario: Missing direct-grid tsd.forc member
- **WHEN** the direct-grid package lacks its `.tsd.forc` member
- **THEN** the runtime error code is not `DIRECT_GRID_TSD_FORC_TOO_LARGE` and the forcing-input matcher returns true
