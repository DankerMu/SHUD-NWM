# job-retry-mechanism Specification

## Purpose
Define how failed pipeline jobs are retried: orchestrator-driven automatic retry with backoff, retry scope and
guards, permanent-failure marking, audit evidence, and the manual-repair marker lane of the compute role that lets the scheduler
mint a retry.

## Requirements

### Requirement: Automatic Retry by Orchestrator

The Orchestrator SHALL automatically retry failed tasks up to a configurable maximum number of retries.

#### Scenario: Auto-retry on transient failure

- **WHEN** a `pipeline_job` transitions to `failed` with a transient error code and `retry_count < max_retries`
- **THEN** the Orchestrator SHALL schedule a retry after the configured backoff delay
- **THEN** a new `pipeline_job` record SHALL be created with `retry_count` incremented by 1
- **THEN** a `pipeline_event` SHALL be appended with `details_json` containing `{"trigger": "auto", "previous_job_id": "<failed_job_id>", "retry_count": <N>, "error_code": "<original_error_code>"}`

#### Scenario: Default max_retries configuration

- **WHEN** the `slurm_gateway` configuration does not specify `max_retries`
- **THEN** the system SHALL default to `max_retries: 3`

#### Scenario: Per-model max_retries override

- **WHEN** a model's configuration specifies a custom `max_retries` value
- **THEN** the Orchestrator SHALL use the model-specific value instead of the global default

---

### Requirement: Exponential Backoff Schedule

Retry delays SHALL follow a configured backoff schedule to avoid overwhelming Slurm with rapid resubmissions.

#### Scenario: Default backoff schedule

- **WHEN** the `slurm_gateway` configuration specifies `retry_backoff_seconds: [60, 300, 900]`
- **THEN** the Orchestrator SHALL delay:
  - 1st retry: 60 seconds after failure
  - 2nd retry: 300 seconds after failure
  - 3rd retry: 900 seconds after failure

#### Scenario: Retry count exceeds backoff array length

- **WHEN** `retry_count` exceeds the length of the `retry_backoff_seconds` array (e.g., 4th retry with a 3-element array)
- **THEN** the Orchestrator SHALL use the last element of the backoff array as the delay (i.e., 900 seconds)

#### Scenario: Backoff timer precision

- **WHEN** the Orchestrator schedules a retry with a backoff delay
- **THEN** the actual submission time SHALL be within +/- 5 seconds of the configured delay (accounting for scheduling jitter)

---

### Requirement: Retry Scope — Failed Basin Only

Retry SHALL target only the specific failed basin or task within an array job, not the entire array.

#### Scenario: Single basin failure in array job

- **WHEN** an array job for the `shud_forecast` stage completes with 1 of 128 basins failed
- **THEN** the Orchestrator SHALL retry only the failed basin's task, creating a single new `pipeline_job` for that basin
- **THEN** the Orchestrator MUST NOT resubmit the entire 128-basin array

#### Scenario: Multiple basin failures in array job

- **WHEN** an array job completes with 5 of 128 basins failed
- **THEN** the Orchestrator SHALL create 5 new `pipeline_job` records (one per failed basin) and submit them as individual jobs or as a new smaller array job
- **THEN** each retry job SHALL reference the original `run_id` and the specific `model_id` of the failed basin

#### Scenario: Cycle-level stage failure (non-array)

- **WHEN** a cycle-level stage (e.g., `download`) fails
- **THEN** the Orchestrator SHALL retry the entire stage as a single job since it has no per-basin granularity

---

### Requirement: Retry Audit Logging

Each retry attempt MUST be logged to `ops.pipeline_event` for audit traceability.

#### Scenario: Auto-retry event logged

- **WHEN** the Orchestrator triggers an automatic retry
- **THEN** a `pipeline_event` record SHALL be appended with:
  - `job_id` — the new retry job's ID
  - `from_status` — NULL (new job)
  - `to_status` — `submitted`
  - `details_json` — containing:
    - `trigger` — `"auto"`
    - `previous_job_id` — the failed job's `job_id`
    - `retry_count` — the current retry attempt number
    - `previous_error_code` — the error code from the failed job
    - `previous_error_message` — truncated error message (max 500 chars)
    - `backoff_seconds` — the delay applied before this retry

#### Scenario: Manual retry event logged

- **WHEN** an operator records a manual repair through `FileJournalRetryService.record_manual_repair`
- **THEN** a `pipeline_event` record SHALL be appended with:
  - `details_json` containing:
    - `trigger` — `"manual"`
    - `requested_by` — the requesting operator's identifier, when one was supplied
    - `previous_job_id` — the failed job's `job_id`
    - `retry_count` — the current retry attempt number

### Requirement: Retry Guard — Non-Transient Error Exclusion

The Orchestrator SHALL NOT automatically retry jobs that failed with non-transient error codes.

#### Scenario: Non-transient error codes block auto-retry

- **WHEN** a `pipeline_job` fails with one of the following error codes:
  - `INVALID_MANIFEST` — manifest file is malformed or missing required fields
  - `PERMISSION_DENIED` — insufficient permissions to access resources
  - `OUTPUT_INCOMPLETE` — output schema validation failed (data integrity error, not retryable)
  - `TEMPLATE_NOT_ALLOWED` — sbatch template rejected by security policy
  - `MANIFEST_SCHEMA_INVALID` — manifest file fails JSON schema validation
  - `OUT_OF_MEMORY` — Slurm OOM kill (configuration error: memory_gb too low for workload, not transient)
  - `SHUD_FAILED` — SHUD runtime failure; rerunning the same configuration does not converge (classifier: `shud_runtime_failure`)
  - `FAILED_RUN` — SHUD runtime failure, legacy spelling (same family as `SHUD_FAILED`)
  - `RUNTIME_FAILED` — SHUD runtime failure, legacy spelling (same family as `SHUD_FAILED`)
  - `CONVERT_FAILED` — downstream stage failure, minted as `{STAGE}_FAILED` over the canonical downstream stage domain
  - `FORCING_FAILED` — downstream stage failure (same minted family)
  - `FORECAST_FAILED` — downstream stage failure (same minted family)
  - `PARSE_FAILED` — downstream stage failure (same minted family)
  - `STATE_SAVE_QC_FAILED` — downstream stage failure (same minted family)
  - `PUBLISH_FAILED` — downstream stage failure (same minted family)
  - `COPYBACK_FAILED` — downstream stage failure (same minted family)
  - `STATE_SAVE_QC_TASK_FAILED` — task-level downstream failure code
  - `PARSE_TASK_FAILED` — task-level downstream failure code
  - `PUBLISH_TASK_FAILED` — task-level downstream failure code
- **THEN** the Orchestrator MUST NOT schedule an automatic retry
- **THEN** the Orchestrator SHALL mark the job as permanently failed immediately
- **THEN** a `pipeline_event` SHALL be appended with `details_json` containing `{"auto_retry_skipped": true, "reason": "non_transient_error", "error_code": "<code>"}`

#### Scenario: Transient error codes allow auto-retry

- **WHEN** a `pipeline_job` fails with one of the following error codes:
  - `SLURM_TIMEOUT` — Slurm walltime exceeded
  - `SLURM_DEADLINE` — Slurm `--deadline` scheduling window closed before completion (transient scheduling failure)
  - `NODE_FAILURE` — compute node crashed or became unreachable
  - `STORAGE_WRITE_FAILED` — transient storage I/O error
  - `SBATCH_SUBMISSION_FAILED` — sbatch command returned non-zero (transient Slurm scheduler issue)
  - `SLURM_UNAVAILABLE` — Slurm controller unreachable at submission time
- **THEN** the Orchestrator SHALL proceed with automatic retry (subject to `max_retries` and backoff)

#### Scenario: Unknown error code defaults to non-transient

- **WHEN** a `pipeline_job` fails with an error code not listed in the non-transient or transient lists
- **THEN** the Orchestrator SHALL treat it as non-transient and MUST NOT schedule an automatic retry
- **THEN** a `pipeline_event` SHALL be appended with `details_json` containing `{"auto_retry_skipped": true, "reason": "unknown_error_code_defaulted_non_transient", "error_code": "<code>"}`
- **THEN** the Orchestrator SHALL log a warning: `"unknown error_code '<code>' defaulted to non-transient — add to classification list"`

#### Scenario: Stage-failure codes track the canonical downstream stage domain

- **WHEN** the canonical downstream restart stage domain (`DOWNSTREAM_RESTART_STAGES`) contains a stage
- **THEN** the non-transient classification set SHALL contain that stage's minted failure code `{STAGE}_FAILED`, derived mechanically from the domain constant rather than maintained as a hand-copied list, so a future canonical stage cannot mint an unclassified production-mainline code

#### Scenario: Classification parity between this requirement and code is test-anchored

- **WHEN** the repository test suite runs
- **THEN** a test SHALL read this requirement's non-transient code list from the spec text and assert that `OUT_OF_MEMORY` appears there, is a member of the orchestrator's non-transient classification set, and is absent from every transient classification surface (`TRANSIENT_ERROR_CODES` and the scheduler-state transient retry-reason set), so that a reopened spec-code drift on this code fails the suite rather than surviving to review

#### Scenario: auto_retry_skipped payload rides the permanently_failed event

- **WHEN** the guard blocks automatic retry for a non-transient or unknown error code and marks the job permanently failed
- **THEN** the `auto_retry_skipped` payload is merged into the existing `permanently_failed` pipeline event's `details_json` (no separate event type), constructed by a single shared helper consumed by the file-journal plane (the only retry plane after the SQL retry service was deleted) so the reason literals have exactly one source

#### Scenario: the auto_retry_skipped key appears iff a recorded error code is classification-blocked

- **WHEN** a job is marked permanently failed because its TRANSIENT error code exhausted the retry budget, or because it reached permanent failure with no recorded error code
- **THEN** the `permanently_failed` event's `details_json` does NOT contain the `auto_retry_skipped` key — the key appears if and only if a recorded error code was blocked by classification; the keyless cases (no recorded code vs. retries exhausted) are distinguished from each other by the existing `failure.limit_exhausted` / `failure.reason_code` fields
- **AND** a job with a NON-TRANSIENT recorded error code carries the key even when its attempt count also exceeds the retry limit (classification blocks first)

#### Scenario: db-free scheduler plane disposition

- **WHEN** the db-free scheduler plane handles a guard-blocked failure
- **THEN** the portion flowing through `FileJournalRetryService` emits the payload via the file-journal sink
- **AND** the pure-adjudication path (`scheduler_state_failure._failure_policy_payload`) remains sink-free per its `pipeline_event_writes_proven_absent` evidence contract and is NOT required to write pipeline events
- **AND** the unknown-code warning obligation is likewise exempted on the pure-adjudication path (it is re-evaluated every scheduler pass with no append anchor; the single warning is emitted where the mark event lands, at the file-journal sink)

### Requirement: Max Retries Exhausted — Permanent Failure

When all automatic retries are exhausted, the job MUST be marked as permanently failed and an alert triggered.

#### Scenario: All retries exhausted

- **WHEN** a `pipeline_job` fails and `retry_count >= max_retries`
- **THEN** the Orchestrator SHALL:
  1. Set the job `status` to `permanently_failed`
  2. Append a `pipeline_event` with `details_json` containing `{"permanently_failed": true, "total_attempts": <N>, "final_error_code": "<code>"}`
  3. Trigger an alert notification (via configured alerting channel) with the job details, error history, and affected basin/model

#### Scenario: Permanently failed job does not block manual retry

- **WHEN** a job is in `permanently_failed` status
- **THEN** the job SHALL still be eligible for manual retry through the file-journal manual-repair marker lane (`FileJournalRetryService.record_manual_repair`, operator override)
- **THEN** the operator override SHALL reset the context but preserve the full retry history in `pipeline_event`

### Requirement: Retry Identity — Same run_id, New slurm_job_id

Retry jobs SHALL maintain continuity with the original run while obtaining fresh Slurm resources.

#### Scenario: Retry preserves run_id

- **WHEN** a retry job is created (either manual or automatic)
- **THEN** the new `pipeline_job` SHALL use the same `run_id` as the original failed job
- **THEN** the new `pipeline_job` SHALL use the same `cycle_id`, `source`, `stage`, and `model_id` as the original

#### Scenario: Retry gets new slurm_job_id

- **WHEN** a retry job is submitted to Slurm
- **THEN** a new `slurm_job_id` SHALL be assigned by Slurm and stored in the new `pipeline_job` record
- **THEN** the original failed job's `slurm_job_id` SHALL remain unchanged for audit purposes

#### Scenario: Retry gets new job_id

- **WHEN** a retry job is created
- **THEN** a new `job_id` SHALL be generated for the retry job as the deterministic string `<base>_retry_<n>`, where
  `n` is the retry attempt and is at least 1
- **THEN** the one exception to "at least 1" SHALL be the journal's non-master automatic retry, whose `n` is one more than
  the caller snapshot's `retry_count` and is not clamped (requirement "The automatic retry identity differs between the non-master and the current-master path on purpose")
- **THEN** when a `job_id` carries more than one `_retry_<n>` suffix, the last suffix SHALL be the authoritative attempt
- **THEN** the relationship between original and retry jobs SHALL be traceable via `pipeline_event.details_json.previous_job_id`

### Requirement: Missing upstream artifacts SHALL demote failure-state retries to a stable repair-eligible blocker

When a candidate carries a failure signal and the forcing package its forecast stage references does not exist in the configured object-store root, the scheduler SHALL NOT emit another forecast retry from any decision branch — including the failure fallback and the permanent-failure branch — and SHALL instead emit the stable missing-forcing blocker (reason `missing_forcing_package_uri`, stable classifier, `artifact_exists` false, forecast restart stage) that the explicit single-cycle repair authorization channel accepts. Before treating a state with no forcing package reference as missing, the scheduler SHALL attempt provenance recovery through the witnessed read tiers (journal row, journal direct file, object-store forcing-version sidecar record derived from the candidate identity); a redaction placeholder standing in for a withheld URI is not a probeable package reference and SHALL take this recovery path rather than the recorded-URI probe (the public-read redaction boundary is never bypassed and the probe itself is never taught about placeholders). For the sidecar tier the existing artifact existence probe SHALL target the package manifest file key derived from the candidate-derived sidecar key (never the directory-shaped package URI, which the object-path validator rejects, and never the record's own manifest URI taken verbatim — that recorded URI serves as corroborating evidence only), so that a physically present package never produces the missing-forcing blocker, a witnessed-absent package produces exactly the unchanged `missing_forcing_package_uri` blocker, and a sidecar record pointing at a foreign manifest cannot stand in as this candidate's witness. A probe-layer store error after a successful sidecar witness SHALL be contained fail-closed (blocked, never an escaped exception aborting the scheduler pass) and SHALL classify as no-witness rather than as a determined-missing package, because an unreadable probe object is a read fault a package rebuild cannot clear. The sidecar read limit SHALL admit the provenance records the forcing producer actually writes in production, and a record exceeding that limit SHALL be reported with its own tier detail, distinct from a permission or I/O read failure. Only when no tier yields a witness SHALL the decision block with the distinct reason `forcing_version_row_absent` (error code and stable classifier `FORCING_VERSION_ROW_ABSENT`, null artifact reference, provenance source marked absent), which carries the same structural repair-eligible contract, and the single-cycle repair authorization channel — including its stable-classifier structural check — SHALL accept both blocker reason/classifier pairs. Provenance-tier failures (unreadable, malformed, oversized sidecar, unconfigured store, incomplete identity) SHALL classify as no-witness rather than as a determined-missing package, and SHALL never fail open into a retry. Failure classification produced inside the compute task SHALL survive the DB-free path to array accounting through a durable per-task outcome receipt, with generic `NODE_FAILURE` used only as the fail-safe when no receipt is readable. The effective retry attempt SHALL derive from the durable per-stage attempt record (job-identity retry suffix) on both the in-stage retry gate and the scheduler's cross-pass failure policy, so that the configured retry limit bounds retries even for misclassified failures. The copyback leg SHALL apply the same withheld-reference ruling: a redaction placeholder standing in for a copyback source reference is not a probeable reference and SHALL never reach the artifact existence probe; when copyback is required, the decision SHALL block with the distinct reason `copyback_source_withheld` (error code and stable classifier `COPYBACK_SOURCE_WITHHELD`, the placeholder itself carried as the artifact reference) rather than the determined-missing `missing_copyback_source` blocker, and a withheld copyback reference with no copyback requirement SHALL NOT block. The withheld-copyback blocker names a reference the public-read redaction boundary withheld: existence cannot be determined on that plane, and the blocker SHALL NOT enter the missing-forcing repair-authorization channel, whose forcing-rebuild remedy cannot clear a withheld reference; defining a clearing mechanism for it is deferred until a copyback write side exists to define one. The withheld ruling SHALL apply to the reference the alias resolution actually returned: when the first non-empty resolved value is a placeholder, the leg SHALL NOT continue scanning lower-priority aliases for a probeable substitute (a surviving unredacted echo is not a trustworthy stand-in for a withheld reference).

#### Scenario: Failure-state candidate with missing forcing blocks instead of retrying

- **WHEN** a candidate has a failure signal (failed pipeline status or
  failed hydro run) and its referenced forcing package is absent from
  the object store
- **THEN** the decision is blocked with reason
  `missing_forcing_package_uri` and the full artifact-guard evidence,
  satisfying the structural contract required by the explicit
  missing-forcing repair policy, and no forecast work is submitted

#### Scenario: Null journal provenance with a physically present package recovers instead of blocking

- **WHEN** a candidate has a failure signal, its restart stage is the
  forecast stage, the journal records null forcing provenance, and the
  object-store forcing-version sidecar record derived from the
  candidate identity names a package whose witnessed manifest file the
  existence probe finds present
- **THEN** the decision does not emit any missing-forcing blocker for
  that package, the recovery evaluation proceeds past the upstream
  artifact guard, and the evidence of the decision ultimately emitted
  for the candidate records the provenance source as the object-store
  sidecar tier

#### Scenario: Null journal provenance with a witnessed-absent package keeps the missing blocker

- **WHEN** the journal records null forcing provenance, the sidecar
  record names a package, and the existence probe finds the witnessed
  package manifest file absent from the object store
- **THEN** the decision is the unchanged stable missing-forcing
  blocker (reason `missing_forcing_package_uri`), with the provenance
  source marked as the sidecar tier, preserving the fail-closed
  semantics for a determined-missing package

#### Scenario: A production-scale sidecar record still yields a witness

- **WHEN** the sidecar record carries the per-station lineage the
  forcing producer writes in production, making it multiple megabytes,
  and its package manifest file is present
- **THEN** the sidecar tier reads and parses the record, the decision
  does not emit a missing-forcing blocker, and the record size alone
  never degrades the tier into a no-witness outcome

#### Scenario: No witness at any provenance tier blocks with the distinct row-absent reason

- **WHEN** a candidate has a failure signal, its restart stage is the
  forecast stage, and no forcing provenance witness exists at any read
  tier (no journal row, no journal direct file, and the sidecar record
  is absent, unreadable, malformed, oversized beyond the read limit,
  the probe object itself is unreadable, the object store is
  unconfigured, or the candidate identity is incomplete)
- **THEN** the decision is blocked with reason
  `forcing_version_row_absent` (artifact reference null in the guard
  evidence, provenance source marked absent with the tier-unavailable
  detail), regardless of the recorded failure code — including
  permanently-classified codes such as policy or manifest failures,
  whose original cause remains visible in the per-job evidence — the
  blocker keeps the same structural repair-eligible contract, and a
  manual retry request, which is evaluated before the guard, remains
  the operator escape hatch

#### Scenario: Repair authorization accepts both blocker reasons

- **WHEN** an operator authorizes the explicit single-cycle
  missing-forcing repair for a candidate blocked with either
  `missing_forcing_package_uri` or `forcing_version_row_absent`
- **THEN** the repair authorization channel — including its
  stable-classifier structural check — accepts the blocker and
  proceeds identically for both reason/classifier pairs, and the
  re-blocking echo path re-emits the decision token paired with the
  underlying blocker reason

#### Scenario: Permanently-classified failure with missing forcing remains repair-eligible

- **WHEN** the recorded failure code is non-transient (for example
  `ARTIFACT_NOT_FOUND`) and the referenced forcing package is absent
- **THEN** the decision is the same stable missing-forcing blocker —
  not a generic permanent-failure guard — so the single-cycle repair
  channel remains usable

#### Scenario: Task-produced classifier survives the DB-free path

- **WHEN** a DB-free SHUD array task fails with a classified runtime
  error and its per-task outcome receipt is readable in the object
  store
- **THEN** array accounting records that classifier for the task and
  the aggregation, and falls back to `NODE_FAILURE` only when the
  receipt is absent or unreadable

#### Scenario: Retry limit binds through the durable attempt suffix

- **WHEN** a forecast cohort job's identity carries a retry suffix at
  or beyond the configured retry limit
- **THEN** the in-stage retry gate refuses further resubmission and
  the next scheduler pass computes an exhausted retry policy instead
  of re-issuing the failure retry

#### Scenario: Withheld copyback reference is never probed and blocks with the distinct withheld reason

- **WHEN** a failure-state candidate's state carries a copyback source reference equal to a redaction placeholder (e.g. `[object-uri]`) and copyback is required (restart stage `copyback` or the state requires a copyback source)
- **THEN** the copyback leg SHALL NOT invoke the artifact existence probe for the placeholder
- **THEN** the decision SHALL block with reason `copyback_source_withheld` and error code `COPYBACK_SOURCE_WITHHELD`, never `COPYBACK_SOURCE_MISSING`
- **THEN** the artifact guard SHALL carry `artifact_type` `copyback_source` and the withheld placeholder as its artifact reference

#### Scenario: Withheld copyback reference without a copyback requirement does not block

- **WHEN** a failure-state candidate's state carries a redaction placeholder for its copyback source but copyback is not required
- **THEN** the copyback leg SHALL NOT probe the placeholder and SHALL NOT emit any copyback blocker

#### Scenario: Withheld copyback blocker stays outside the forcing repair channel

- **WHEN** a `copyback_source_withheld` blocker is evaluated by the stable missing-forcing blocker predicate
- **THEN** it SHALL NOT classify as a stable missing-forcing blocker, because the forcing repair authorization's rebuild remedy cannot clear a withheld copyback reference

### Requirement: Strict-warm-start terminal mismatch retries SHALL respect a stage-scoped budget

When the candidate ladder would emit `retry_strict_warm_start_terminal_init_state_mismatch` for a terminal-success candidate whose recorded init-state identity mismatches the strict warm-start resolution, the scheduler SHALL first evaluate the stage-scoped retry attempt against the configured retry limit. When the attempt has reached the limit, the scheduler SHALL emit the stable blocked decision `blocked_strict_warm_start_init_state_mismatch` carrying a retry-policy block (automatic retry not allowed, manual retry required, attempt, retry limit) instead of the retry decision, and the blocked decision SHALL NOT participate in forced terminal resubmission or replacement-retry scoping. When the attempt has reached the limit and a pinned operator re-entry confirmation for this candidate and decision carries a pin equal to the model's current budget re-entry count (as defined by the operator re-entry requirement of `production-scheduler-orchestration`), the scheduler SHALL instead emit the retry decision once, carrying the confirmation block; the global retry limit SHALL NOT change. When the attempt is below the limit, the retry decision and its evidence SHALL remain unchanged.

Every explicit stage-scoped attempt read SHALL derive only from rows whose authoritative stage resolves to the requested stage, plus the existing identity-narrowed carried floor for canonical downstream stages. It SHALL NOT max the result against the candidate-level flat `retry_count`: that flat aggregate remains a window-local stage-less compatibility/evidence value, and an unrelated stage's persisted count SHALL NOT charge the requested stage's budget. A stage-less read SHALL retain its flat-first behavior and SHALL NOT consume carried stage floors.

The stage-scoped attempt SHALL bind in the production geometry where the reserved master row carries no retry count and attempts are recorded only as retry-suffixed pipeline job rows — including the reverse geometry where the maximum-attempt retry-suffixed row is older than `job_limit` fresher rows of other stages. The file-journal candidate-state path SHALL provide the shared projection with the complete job population admitted by its candidate/cycle query before the projection applies `job_limit`; the projection SHALL derive each canonical downstream stage's maximum effective retry attempt through the same authoritative-stage-field and `effective_retry_attempt` chain the budget consumers use (including the `job_type` fallback for stage-less rows and the persisted-`retry_count` half for rows without a `_retry_<n>` suffix), never job-id substring parsing and never a locally forked stage-alias table, and carry these upper bounds across truncation.

The carried upper bounds SHALL record their contributing rows' candidate-identity metadata, and candidate-identity/scope filtering SHALL narrow the carried upper bounds with the row population: a stage's upper bound survives a filtered state only while at least one of its contributing rows passes the same authority/scope predicates that filter the rows — an upper bound whose every contributor is judged non-authoritative for the candidate SHALL NOT reach that candidate's failure-policy, budget, or mint derivations. The truncated row selection itself SHALL remain the pure-freshness top-`job_limit` selection, element for element identical to the pre-change projection in every geometry — the carried upper bounds SHALL add no rows, evict no rows, and change no state key derived from the returned row population. The projection SHALL report `pipeline_jobs_total` as the true number of admitted job rows before `job_limit`, and `state_truncated` SHALL reflect that true total. The file-journal path SHALL therefore produce stage-scoped attempts from the complete admitted row geometry while returning no more than `job_limit` pipeline-job rows.

#### Scenario: Budget exhaustion demotes the retry to a stable blocked decision

- **WHEN** a completed cycle's candidate has a strict warm-start init-state mismatch and its stage-scoped retry attempt has reached the retry limit
- **THEN** the decision is `blocked_strict_warm_start_init_state_mismatch` with the retry-policy block, no forecast work is selected for resubmission, and the candidate is not re-selected on subsequent passes while the mismatch persists and no operator re-entry confirmation pinned to the current budget re-entry count exists

#### Scenario: Below-budget behavior is unchanged

- **WHEN** the same mismatch is observed while the stage-scoped attempt is below the retry limit
- **THEN** the emitted decision and evidence are byte-identical to today's `retry_strict_warm_start_terminal_init_state_mismatch` shape

#### Scenario: The blocked decision is excluded from force-resubmit whitelists

- **WHEN** orchestration evaluates forced terminal resubmission and replacement-retry scoping against a candidate carrying the blocked decision
- **THEN** neither whitelist matches — their member sets are unchanged by this change — and no replacement submission occurs

#### Scenario: The budget binds against retry-suffixed journal rows

- **WHEN** the candidate state derives from a journal containing a reserved master row with zero retry count and stage-matching `*_retry_N` pipeline job rows mirroring the production wedge geometry
- **THEN** the stage-scoped attempt evaluates to at least N and the demotion triggers once N reaches the retry limit

#### Scenario: The budget binds in the reverse truncation geometry

- **WHEN** the `*_forecast_retry_N` row carrying the stage's maximum attempt is older than `job_limit` fresher rows of other stages and `N` has reached the retry limit
- **THEN** the file-journal projection still yields stage-scoped attempt `N`, and the demotion to `blocked_strict_warm_start_init_state_mismatch` triggers instead of an unbudgeted retry

#### Scenario: Projection row selection is unchanged in every geometry

- **WHEN** any input geometry is projected — including the reverse geometry, a geometry whose only completed-stage success row sits at the old end of the freshness window, a geometry with a stale active-status row outside the window, and a geometry whose flat `retry_count` carrier sits inside the window
- **THEN** `pipeline_jobs` equals the freshness-ordered top-`job_limit` selection element for element, and every state key derived from the row population (`pipeline_status`, `failed_stage`, `restart_stage`, completed-stage evidence, active-job scanning, the flat `retry_count` aggregate, `latest_job` derivation) is identical to the pre-change projection

#### Scenario: DB projection reports true population without breaking the hard returned-row bound

- **WHEN** the file-journal candidate query admits more than `job_limit` job rows
- **THEN** `pipeline_jobs_total` equals the full admitted count, `state_truncated` is true, and the returned `pipeline_jobs` list contains exactly the pure-freshness top `job_limit` rows
- **AND** no path-local stage alias table or retry-suffix parser decides which attempts survive

#### Scenario: Friendly DB geometry remains byte-identical

- **WHEN** every stage's maximum-attempt contributor already lies inside the newest `job_limit` rows
- **THEN** the file-journal projected row list (job ids, in order) is element-for-element identical to the prior pure-freshness result

#### Scenario: Zero-attempt stages carry no upper bound

- **WHEN** a canonical stage's maximum effective attempt in the input is zero
- **THEN** the carried upper bounds contain no entry for that stage and stage-scoped derivation still returns zero

#### Scenario: Upper bounds derive through the consumer chain on degenerate row shapes

- **WHEN** the input carries an out-of-window maximum-attempt `copyback` row, out-of-window `download` rows, a row whose attempt lives only in its persisted `retry_count` (no `_retry_<n>` suffix), and a row whose stage lives only in `job_type`
- **THEN** the `copyback`, persisted-`retry_count`, and `job_type`-only upper bounds are all carried (canonical stages via the consumer chain) while `download` rows contribute no canonical upper bound, matching the consumer-side canonical-stage table rather than any locally forked alias table or job-id substring parsing

#### Scenario: Carried upper bounds narrow with identity filtering

- **WHEN** a stage's only upper-bound contributor is a row that candidate-identity filtering judges non-authoritative for the candidate (for example a model-less suffixed cohort row) and the filtered row population drops it
- **THEN** the filtered state carries no upper bound for that stage, and the candidate's own first failure classifies exactly as it did before this change — retriable, attempt zero — instead of inheriting the foreign row's attempt

#### Scenario: The strict-warm-start budget reads the narrowed upper bounds

- **WHEN** the strict-warm-start terminal-mismatch budget evaluates a candidate whose only upper-bound contributor for the forecast stage is a non-authoritative cycle-cohort row truncated out of the window with its attempt at the retry limit
- **THEN** the budget derivation sees no upper bound for that stage — the raw projected state is narrowed by the same authority predicates before the read — and the decision remains the retry decision instead of the blocked demotion

#### Scenario: Tied contributors keep the upper bound alive through filtering

- **WHEN** a stage's maximum attempt is carried by two tied contributing rows outside the window — a fresher row that identity filtering judges non-authoritative and an older candidate-authoritative row
- **THEN** the filtered state still carries the stage's upper bound at that maximum, because at least one contributor survives the predicates

#### Scenario: The failure policy binds to the carried upper bound

- **WHEN** the reverse truncation geometry carries a stage upper bound `N` at the retry limit and the candidate's own in-window row fails with a transient error code on that stage
- **THEN** the failure policy reports attempt `N` with automatic retry disallowed and permanent/limit-exhausted set — the intended decision-level consequence of truthful attempt derivation — where the pre-change projection reported attempt zero and a retriable failure

#### Scenario: Manual retry mints from the carried upper bound when the stage is nameable

- **WHEN** the failed stage is nameable from the filtered state (a candidate-authoritative failed or cancelled row sits inside the window) while the stage's maximum-attempt row `N` sits outside the window, and an adopted manual-retry marker carries no explicit attempt
- **THEN** the mint derives `previous_attempt == N` and `new_attempt == N+1` instead of the pre-change window-local value

#### Scenario: Explicit stage reads ignore an unrelated flat retry count

- **WHEN** a candidate projection's top-level flat `retry_count` is 5 solely because of a `convert` row and the state has no forecast or download retry attempt
- **THEN** explicit `forecast` and `download` attempt reads both return 0 under large and truncated windows
- **AND** a stage-less read keeps the existing flat-first result without making that value a stage budget

#### Scenario: Stage-less flat-first derivation is unaffected

- **WHEN** the stage-less attempt derivation runs against a projected state carrying non-empty stage upper bounds
- **THEN** it returns the flat-first value exactly as before — the carried upper bounds never leak into stage-less reads

### Requirement: Cycle-granularity manual retry markers require model attribution and cycle-scope markers cannot pin candidate attempts

A cycle-granularity manual retry marker SHALL be adopted by a model
candidate only with explicit model attribution: events of
`entity_type` `forecast_cycle` whose `details` (or event top level)
carry no `model_id` matching the candidate are not adopted by any
model candidate (fail-closed); an explicit matching `model_id` makes
exactly the named candidate adopt it. All other manual retry markers
— job-targeted events, events without an entity reference, and
cycle-scope job events — keep their existing adoption semantics, so
operator manual retries of cycle-level stages remain effective for
the cycle's candidates. Separately, the `retry_count` of a marker
that resolves to a cycle-scope pipeline job — a model-less job row
whose `run_id` carries the `cycle_<source>_<stamp>` grammar (a
model-less row with a candidate-run `fcst_...` id is NOT
cycle-scope) — SHALL pin the derived attempt only when that cycle
stage's failure is the repair target: the resolved job is still a
LIVE failure AND either the state's failed stage equals the
resolved job's stage or the candidate has no live candidate-scoped
failure of its own. The marker-target test and the candidate-scope
scan read the SAME row-level live-failure domain (the row-absent
arm for unresolvable marker entities reads the target row's
write-time shape off the MARKER'S OWN RECORD when the marker
carries it, reconstructing the target and running the same
resolved-row ROUTING over the reconstruction — a model-bearing
record short-circuits to a pin exactly as the router does, a
model-less record runs this row-level domain; only markers
written without that record fall back to state-level staleness
evidence alone, and only the target's POST-WRITE fate outside the
two state mappings remains a disclosed divergence — see the
record-borne scenario below): a status in the failure half of the
module's blocker STATUS domain — the failed-pipeline statuses plus
`cancelled`, a `cancelled` row being a first-class manual-retry
repair target on the marker side exactly as it is a live failure
on the candidate side — excluding ACTIVE statuses, with repaired
stage-evidence rows and unsubmitted auto-retry placeholders never
counting; the marker-target test and the candidate-scope scan
derive from one shared row predicate so the two sides cannot
drift. The candidate-side live-failure domain matches that same
failure half of the module's blocker STATUS domain, not the
narrower failed-pipeline status set alone — read from candidate-scope job
rows and the candidate's own hydro run only (the blocker scan's
state-level `pipeline_status` and pipeline-event sources are not
live-failure sources here: a top-level failed `pipeline_status`
records the cycle failure being repaired, and counting it would
make the only-failure-left arm unreachable; the module enforces
this exclusion itself with a row-identity predicate — an id-less
synthesized row (every legitimate production row carries a job id
on the journal read path) is never a live-failure source, closing the
top-level `pipeline_status` leak on job-row-less synthesized and
compacted states, while the production projections' shape
guarantee — a surviving marker proves real job rows exist beside
it — remains as defence in depth; id-bearing rows, including the
single-mapping and flattened historical state shapes that embed a
job id, derive exactly as before — a flattened state that embeds
both a job id and a failing status still reads as a live failure,
exactly as today): a
candidate-scope (non-cycle-scope) job row in a failed or
`cancelled` status counts, and so does a hydro run whose status is
`failed`, `cancelled`, or `permanently_failed`; repaired
stage-evidence rows and unsubmitted auto-retry placeholders (rows
whose status is `pending` or `submission_failed` by that
placeholder's own definition) never count as live failures — a
placeholder-shaped row in a `cancelled` status is outside the
placeholder gate and counts, exactly as the blocker scan treats
it. In every other case — a candidate-scoped live failure
(pipeline failed or cancelled, or hydro) where the failed stage
does not name the resolved job's stage, or a marker whose resolved
job is no longer a live failure (stale — resolved/succeeded, still
ACTIVE, repaired stage evidence, or an unsubmitted auto-retry
placeholder; NOT a `cancelled` row, which stays a valid marker
target) — the derived
`new_attempt` falls back to
the candidate's own `previous_attempt + 1`, and the
attempt-derivation scan is terminal at the newest adopted marker:
absent a state-level manual-retry attempt payload (a top-level
`manual_retry` — or, by the same gate, `manual_retry_marker` —
mapping's `new_attempt`/`retry_count` short-circuits ahead of the
event scan; its semantics are outside this rule and unchanged by
it), that marker alone decides, whether or not it
carries a `retry_count` — a newest adopted marker whose
`retry_count` is absent or empty makes no operator attempt claim
and SHALL yield the same fallback instead of a walk-back to any
older marker's `retry_count` — so older adopted markers are never
consulted, while a newer marker-shaped event that is NOT adopted
by the candidate neither decides nor terminates the scan. Neither a refused pin
nor an absent attempt claim re-mints a
consumed attempt number: whenever the fallback's attempt derivation
resolves no canonical failed stage, it floors `previous_attempt` at
the candidate's own stage-scoped attempt record for each stage in
the restarted-stage family — the stages of the candidate's own live
candidate-scope failures (a row the live-failure exclusions above
exclude contributes no stage to the family) plus the canonical
forecast stage when the hydro run is the live failure. Within a
family stage that is itself a canonical downstream restart stage
the floor uses the same stage-scoped derivation the
resolved-stage path uses, counting id retry suffix or recorded
retry count regardless of row status — a repaired `_retry_3` row at
a family stage still proves attempt 3 was spent — while a consumed
suffix at a stage outside the family (a cross-stage forcing row or
a cohort stage counter) never contributes to this floor (the floor
only raises the caller's value). At a family stage that is NOT a
canonical downstream restart stage the floor uses the same
stage-scoped derivation by the row's raw authoritative stage name:
non-cycle-scope rows whose stage field equals the family stage
contribute their durable attempt through the same
effective-attempt chain, while model-less cycle-scope rows at that
same raw stage name (a cohort download counter) never contribute —
the non-canonical arm carries the candidate-scope discipline from
its first day, and the canonical arm's derivation is unchanged
byte for byte. The non-canonical arm reads only the projected row
window: the truncation-carried per-stage upper bounds cover
canonical downstream stages only, so a non-canonical stage's
maximum-attempt row truncated out of the `job_limit` window is not
restored — an explicit boundary of this rule. In the
unnameable-stage case a candidate whose visible family-stage row
already consumed attempt N therefore derives at least N + 1
whether or not that family stage is canonical; with no live
failure at all the fallback stays `previous_attempt + 1`. The same
non-canonical derivation reaches the scheduler's cross-pass
failure policy, not only the fallback floor: a candidate whose own
non-canonical row consumed attempt N is classified against N
instead of the reset flat count, so at a `retry_limit` of N or
below that classification reports the limit exhausted and the
candidate is permanently blocked where it was previously retried —
the configured limit binding retries even for misclassified
failures, as this capability's effective-attempt requirement
already mandates for the cross-pass failure policy. Marker-shaped events remain excluded from
blocker scanning regardless of attribution (a foreign marker must
never be treated as an active blocker suppressing the candidate's
own manual retry), and candidate-state event-row visibility on the
journal read path is unchanged for cycle-granularity markers and
model-less cycle-scope rows — those cycle-wide events stay visible in
every candidate's raw state for diagnostics. Candidate-state
membership for pipeline job rows on the journal read path (the only
candidate-state read path; the DB read path was deleted with
`PsycopgOrchestratorRepository` in R3, #3260) SHALL follow this
predicate: a row
whose run id is the candidate's own run id belongs to the candidate;
a row whose run id carries the cycle-scope run grammar belongs to the
candidate only when its `model_id` is empty (the model-less cohort
contract — such rows stay visible to every candidate in the cycle,
including the widening to rows whose run id extends the
cycle run id with a suffix, which this rule leaves in place) or names
the candidate itself; a row naming a foreign `model_id` is excluded
from the candidate's job rows, and a `pipeline_job`-entity event
resolving to an excluded row SHALL leave the candidate's event table
in the same filtering step as its row — an orphaned marker whose row
was excluded but whose event survived would re-enter the pinning
decision through the unresolvable cycle-scope entity grammar — so a
foreign model's manual retry marker can neither report
`manual_retry_requested` nor pin the candidate's derived
`new_attempt`. The candidate-state membership exclusion and the
cycle-level gates draw different lines: the duplicate-submission
gates (the active-pipeline and active-slurm-jobs scans) keep their
wider unconditional cycle-run ROW VISIBILITY unchanged — their
active-job scans deliberately keep that width — but visibility is not terminal-completion
authority. The active-pipeline gate's hydro-active suppression
answers a candidate-scoped question ("has THIS candidate already
completed, making its ACTIVE hydro placeholder stale?") and SHALL
NOT use a foreign-model named exact cycle-run completion to suppress
the candidate's ACTIVE hydro arm. Its local terminal-completion
conjunction excludes a row whose `model_id` is non-empty and names
another model while its run id is exactly the cycle run id; the
candidate's own completion rows and model-less cycle-scope cohort
completion rows retain suppression authority. The completed-pipeline gate likewise
answers a candidate-scoped question ("has THIS candidate
completed") and SHALL NOT count the same foreign-model row as the
candidate's completion: completion is proven only by the
candidate's own rows (its own run id or its own `model_id`), by
model-less cycle-scope cohort completion rows, or by the
candidate's own completed hydro run. A model-less cohort completion
row is read by the cohort membership the row itself records, with
the classification and the member task-outcome rule the candidate
state applies to the same row: a row whose complete recorded
membership does not contain the candidate (`non_member` — a sibling
execution cohort's row, or a retry narrowed to other members) SHALL
NOT complete the candidate; a `member` row completes the candidate
when the row succeeded, and also when the row ended partially
failed (`partially_failed`, or `permanently_failed` reached from a
partial failure) while the candidate's own array task succeeded; a
row of the bare cycle run id `cycle_<source>_<stamp>`, a row that
records no membership, or a row whose recorded membership is
truncated or invalid, stays cycle-wide — every candidate it is
visible to completes through it, as before. Both
candidate-scoped exclusions live in their gate-local terminal-
completion conjunctions, not in the shared row-match predicate that
feeds the duplicate-submission scans. On the
identity-filtered
decision state, preserving the attribution predicate fields makes a
self-declared MATCHING `model_id` a retention credential for a
non-authoritative marker event under shared-cycle scoping (foreign
model ids stay excluded; within one source-cycle aggregate a model id
maps to exactly one candidate), so a candidate-own marker that
sanitization previously stripped to anonymity is now retained and can
drive the retry decision it was written to request.

#### Scenario: Foreign-model named cycle-run_id row cannot enter the candidate state or pin its attempt

- **WHEN** on the journal (db-free) read path another model's
  pipeline job row is recorded with `run_id` equal to the cycle run
  id (`cycle_<source>_<stamp>`) and a non-empty `model_id` naming
  that other model, carrying `retry_count` 5, a manual retry event of
  `entity_type` `pipeline_job` targets exactly that row, and the
  candidate's own failed forecast row carries `retry_count` 0
- **THEN** the candidate's state contains neither the foreign model's
  job row nor the event targeting it, `manual_retry_requested` stays
  false from that marker, and the derived `new_attempt` is
  `previous_attempt + 1` (1 from 0) — not the foreign marker's 5
- **AND** a model-less row with the same cycle-scope run id, or with
  a run id extending it by a suffix, remains visible to every
  candidate in the cycle
- **AND** the candidate's own row with `run_id` equal to the cycle
  run id and the candidate's own `model_id` remains visible, and a
  marker targeting it keeps its adoption and pinning semantics
- **AND** the suffix-extended model-less row stays visible, a widening
  of the cycle-scope run grammar that this change leaves in place
- **AND** with the foreign-model row and its marker in place, the
  cycle-level duplicate-submission gates (active-pipeline,
  active-slurm-jobs) answer exactly as before the exclusion — the
  row stays visible to those scans — while the completed-pipeline
  gate applies its own candidate-scoped conjunction (see the
  completion-gate scenario below)

#### Scenario: Foreign-model named cycle-run_id completion row does not complete the candidate

- **WHEN** on the journal (db-free) read path another model's
  pipeline job row is recorded with `run_id` equal to the cycle run
  id (`cycle_<source>_<stamp>`), a non-empty `model_id` naming that
  other model, `status` `succeeded`, and a completion stage —
  `state_save_qc`, `publish`, or `parse` under the default terminal
  contract, or `state_save_qc` under the production
  `forecast_state_save_qc` terminal contract
- **THEN** `has_completed_pipeline` answers `False` for every other
  candidate of the cycle in all of those stage/contract
  combinations — another model's completion is never this
  candidate's completion
- **AND** when the candidate's own hydro run is recorded with
  `status` `failed`, `cancelled`, or `created` and the candidate's
  own forecast row is `failed`, the foreign completion row still
  cannot flip the candidate's verdict to `True`
- **AND** a model-less cycle-scope cohort completion row (`run_id`
  equal to the cycle run id or extending it with a suffix, empty
  `model_id`) keeps answering `True` for every candidate of the
  cycle whenever its stage is a terminal completion stage under the
  active contract, unless it is a suffixed cohort row that records
  complete membership — such a row answers `True` only for its
  recorded members; and the candidate's own completion evidence
  keeps answering `True` on the same terms — its own named
  cycle-run row and its own-run-id rows at a terminal completion
  stage under the active contract, and its own completed hydro run
  under the default contract (the production
  `forecast_state_save_qc` contract derives completion from
  pipeline job rows alone and never consults the hydro completion
  arm)
- **AND** on the same fixture the active-pipeline and
  active-slurm-jobs answers are byte-for-byte unchanged, proving
  the shared row-match predicate was not narrowed

#### Scenario: Foreign-model completion cannot suppress the candidate's active hydro run

- **WHEN** on the journal (db-free) read path the candidate's own
  hydro run has status `created`, `staged`, `submitted`, or
  `running`, the candidate has no active pipeline-job row, and
  another model has a named exact cycle-run row (`run_id` equal to
  `cycle_<source>_<stamp>`, non-empty foreign `model_id`) with
  `status` `succeeded` at `state_save_qc`, `publish`, or `parse`
  under the default terminal contract, or at `state_save_qc` under
  the production `forecast_state_save_qc` terminal contract
- **THEN** `has_active_pipeline` answers `True` for the candidate in
  every listed hydro-status and terminal-stage combination — the
  foreign completion is visible to the wide row scan but cannot
  suppress this candidate's ACTIVE hydro arm
- **AND** replacing the foreign row with either the candidate's own
  terminal-completion row (its own `fcst_...` run id or its own
  `model_id` on the exact cycle run id) or a model-less cycle-scope
  cohort terminal-completion row (exact cycle run id or its
  model-less suffix grammar) still suppresses a stale `created` or
  `staged` hydro placeholder, so `has_active_pipeline` answers
  `False`
- **AND** a foreign named exact cycle-run row in an ACTIVE status
  such as `queued` remains visible to the active-pipeline and
  active-slurm-jobs scans exactly as before, while the same foreign
  completion row still does not complete the candidate through
  `has_completed_pipeline`; the shared row-match predicate is not
  narrowed

#### Scenario: Unattributed cycle-granularity marker is fail-closed with an explicit escape

- **WHEN** a manual retry event of `entity_type` `forecast_cycle`
  exists in a cycle shared by several model candidates and carries
  no `model_id` in its `details` or at the event top level
- **THEN** no candidate reports `manual_retry_requested` from that
  marker
- **AND** if the same event explicitly names one candidate's
  `model_id` and that candidate's state carries at least one
  model-scoped job row (the derived model set is non-empty), exactly
  that candidate adopts it
- **AND** the gate holds on the identity-filtered decision state:
  event sanitization preserves the attribution predicate fields
  (`entity_type`, top-level and details `model_id`) so the
  fail-closed test and its explicit escape behave identically on the
  raw and filtered state
- **AND** the preserved `model_id` doubles as a shared-cycle
  retention credential on the decision state: a non-authoritative
  marker event self-declaring the candidate's own `model_id` is
  retained (and may flip the candidate's decision from a terminal
  guard to the requested retry), while one declaring a foreign
  `model_id` — or none — is dropped as before

#### Scenario: Cycle-scope job marker pins only when its stage is the repair target

- **WHEN** a manual retry event targets a cycle-scope pipeline job
  (`model_id` empty and `run_id` in the `cycle_<source>_<stamp>`
  grammar) that is still a live failure — a failed-pipeline or
  `cancelled` status, not ACTIVE, and not a repaired stage-evidence
  row or unsubmitted auto-retry placeholder — and that cycle stage's failure
  is what the candidate decision repairs — the failed stage matches
  the job's stage, or the candidate has no live candidate-scoped
  failure of its own (the production cohort-download shape)
- **THEN** the derived `new_attempt` pins the marker's
  `retry_count`, so the operator's cycle-level manual retry stays
  effective and the minted retry identity does not reuse a consumed
  attempt number
- **AND** a `cancelled` cycle-scope marker target pins exactly as a
  failed one does: with the marker's `retry_count` 5 and the
  candidate's `previous_attempt` 0, both the same-stage arm (failed
  stage `download` beside the candidate's own failed forecast) and
  the only-failure-left arm (no failed stage, own jobs all
  succeeded) derive `new_attempt` 5, and the manual-retry payload
  carries `new_attempt` 5; this holds even when the `cancelled`
  target row is placeholder-SHAPED (a retry-suffixed id with no
  Slurm id) — the placeholder gate is status-bound to
  `pending`/`submission_failed`, so a cancelled or failed
  placeholder-shaped row is outside the gate and stays a valid
  pinning marker target, exactly as the candidate-side scan counts
  it
- **AND** the candidate-state projection SHALL produce the repaired
  annotations (`repair_status`/`active_blocker`) and
  `repaired_stage_evidence` over that same repair-target status
  domain — the failed-pipeline statuses plus `cancelled` — so the
  stale-target refusal above is producible for every status the
  marker-target test reads: a `cancelled` row repaired by a later
  succeeded retry carries the annotations exactly as a failed one
  does, and every projection surface the widened domain makes
  reachable for `cancelled` rows behaves exactly as its `failed`
  twin already did (cancelled↔failed parity), including the
  active-failure exposure of an unrepaired cancelled cycle row and
  the evidence-selection paths a repaired cancelled row enters
- **AND** when the candidate's own live failure is at a different
  stage, or the marker's resolved job is no longer a live failure
  (stale — resolved/succeeded, ACTIVE, repaired stage evidence, or
  an unsubmitted auto-retry placeholder),
  the derived `new_attempt` falls back to `previous_attempt + 1`;
  the pin refusal itself charges nothing, and the attempt and
  failure-policy consumers resolve the candidate's own failed stage
  through a candidate-scoped derivation whose ROW SCAN skips
  cycle-scope rows — a multi-basin cohort row's stage never becomes
  the candidate's failed-stage axis through that scan, so the
  cohort's persisted retry counter is not charged to the
  candidate's attempt or retry-limit budget through it. Two
  channels stay outside that narrowing as declared boundaries of
  this rule: the explicit top-level stage-key branch is unchanged
  and can still be cast cycle-wide (from an active source-cycle
  download failure, or a `restart_stage` minted from
  completed-stage evidence scanned over the unfiltered rows), and
  the download acceptance this capability already carries depends
  on that branch; and the canonical stage-scoped derivation keeps
  its existing count of model-less cohort rows at the same
  canonical stage byte for byte (tracked separately in #1586). The
  stage-less flat-first derivation on a state carrying no flat
  retry record likewise still maxes over every row's recorded
  count — a window-sensitive pre-existing channel outside this
  rule, tracked with the flat-component boundary in #1579; the
  projection always writes a top-level `retry_count`, but the
  identity filter's top-level strip removes it and re-attaches the
  rows afterwards, so that channel remains reachable on the
  decision path. When the candidate itself has no nameable
  live failure the candidate-scoped derivation resolves no stage
  and those consumers fall back to the flat and family-floor paths,
  while the restart-routing and downstream-evidence consumers keep
  the unscoped derivation unchanged
- **AND** the candidate's own live failure that blocks the pin
  includes a `cancelled` model-scoped job row (a cancelled forecast
  with a cross-stage cycle-download marker of `retry_count` 5
  derives `new_attempt` 1 from `previous_attempt` 0, not 5) and a
  failed, cancelled, or permanently failed hydro run beside
  all-succeeded job rows (`previous_attempt` 2 derives 3, not 5) —
  the FAILURE half of the blocker scan's status domain only: an
  ACTIVE in-flight row (`pending`/`queued`/`submitted`/`running`)
  or an ACTIVE hydro run is not a repair target and never blocks
  the pin
- **AND** the refused pin's fallback floor comes from the durable
  record of the restarted stage family whenever no canonical failed
  stage resolves: a cancelled own forecast row whose job id carries
  the consumed `_retry_2` suffix (master `retry_count` reset to 0
  by the journal's clean-reservation invariant, no usable
  `failed_stage`) derives `new_attempt` 3 — not 1 (a replay of a
  consumed identity that would silently skip submission at the
  reservation boundary) and not the marker's 5 — and a consumed
  suffix at a stage outside the family (an own forcing `_retry_7`
  row, or a single-basin cohort `download`/`convert` counter)
  leaves that derivation untouched, while the emitted
  `previous_attempt` evidence fields keep reporting the unfloored
  stage-scoped derivation (only the derived `new_attempt` carries
  the floor)
- **AND** a repaired stage-evidence row or an unsubmitted
  auto-retry placeholder is not a live failure and does not block
  the pin, while a placeholder-shaped row in a `cancelled` status
  falls outside the placeholder gate and blocks the pin exactly as
  it blocks the blocker scan (same domain, same exclusions)
- **AND** the fallback is terminal even when the candidate has an
  older own-model marker: the stale marker's `retry_count` does not
  leak into `new_attempt`
- **AND** a model-less job row carrying a candidate-run `fcst_...`
  id is not cycle-scope — a marker targeting it keeps pinning
  `new_attempt` to its `retry_count`
- **AND** the rule survives candidate-state filtering with
  equivalent evidence: a marker whose entity cannot be resolved to
  any job row but whose entity id carries the cycle-scope
  pipeline-job grammar (`job_cycle_<source>_<stamp>_...`, the shape
  left behind when a non-authoritative cohort master row is dropped
  from the decision state or truncated from the row window) and
  that does NOT carry its target's write-time record (a marker
  WITH the record decides through the record-borne routing in its
  own scenario below) pins the
  candidate's attempt exactly when the id's cycle is the candidate's
  own cycle AND the marker's recorded stage is the repair target —
  the stage evidence is the marker's own `failed_stage` detail,
  with the id's stage token (read after stripping every stacked
  `_retry_<n>` suffix) as the backstop for markers written before
  the detail existed — AND neither the state-level repaired-stage
  evidence (its original failed job id) nor the state-level
  completed-stage evidence (its job id) names the marker's target
  (exact id comparisons — the staleness refusals delivered with the
  evidence the row-absent path actually has); a surviving marker
  whose stage is NOT the repair target falls through to the
  only-failure-left arm (the same widened live-failure domain, so a
  cancelled own row or a failed hydro run blocks this pin too)
  instead of refusing outright — so an operator's manual retry of
  the candidate's own cohort cycle stage stays effective even
  though the row is invisible and even on a retry-suffixed id,
  while a foreign-cycle counter or a stale repaired target still
  never pins the candidate's attempt; markers with other
  unresolvable entity ids keep their existing pinning behavior

#### Scenario: Unresolvable cycle-grammar marker pins with marker-record evidence

- **WHEN** a manual retry marker's entity cannot be resolved to any
  job row, its entity id carries the cycle-scope pipeline-job
  grammar with one or more stacked `_retry_<n>` suffixes
  (`job_cycle_<source>_<stamp>_<stage>_retry_1`, or the three-layer
  production shape `..._retry_1_retry_2_retry_3`), the id's cycle
  is the candidate's own, and the state's failed stage equals
  `<stage>`
- **THEN** the pin holds through BOTH row-absence mechanisms
  (identity-filter cohort deletion, and row-window truncation past
  a newer same-stage row) — stacked suffixes do not defeat the
  stage evidence, whether it comes from the marker's recorded
  `failed_stage` detail or from the loop-stripped id token backstop
- **AND** every cross-arm equivalence claim in this scenario reads
  within the DELIVERED DOMAIN, which is now split by what the
  marker itself recorded: a marker carrying its target's write-time
  record (the `target_*` details below) is decided by
  reconstructing the target from that record and running the SAME
  resolved-row routing over the reconstruction — a model-bearing
  target pins unconditionally exactly as the resolved-row router
  does, and a model-less target answers through the cycle-scope pin
  rule's shared row-level live-failure domain (placeholder and
  repaired-flag exclusions included) — so on everything the record
  captures the two arms are the same rule by construction; a marker
  WITHOUT the record keeps the previous delivered domain (failed-
  status targets that are neither unsubmitted auto-retry
  placeholders nor repaired-flagged, or targets a state mapping
  names with an exact entity-id match); the divergence classes
  left OUTSIDE both are the target's POST-WRITE fate beyond the
  two state mappings and the write-time shapes the record cannot
  carry (the projection-annotation keys the current writer never
  produces, #1482), enumerated as a permanent limitation below
- **AND** the journal marker event written by a manual repair
  carries the failed job's stage as a `failed_stage` detail AND the
  target row's write-time shape as `target_status`,
  `target_repair_status`, `target_active_blocker`,
  `target_model_id`, `target_slurm_job_id`, `target_retry_count`,
  `target_manual_retry_marker`, and `target_array_task_id` details
  — a key set that closes over EVERY row field the shared
  live-failure predicate's transitive closure reads (the
  placeholder predicate alone reads six; `target_repair_status`
  and `target_active_blocker` are gate-contract keys the CURRENT
  writer never fills — those flags are projection-time annotations
  absent from the persisted rows it reads, #1482), with key names
  chosen to
  avoid the candidate-state record-stage reader's
  `stage`/`job_type` keys and the attribution reader's `model_id`
  key (the target's model is a different semantic axis from the
  marker's attributed model), zero and false being recorded values
  rather than absences — all preserved by the
  identity-filter event sanitizer on retry events — so markers
  written from now on decide by record rather than id text
  wherever their details survive to adoption (on the journal read
  path the completion-stage compaction drops those details
  wholesale for model-less cycle-scope queue events at the
  completion stages, which un-adopts the marker event entirely
  rather than falling back to id text — the pin gate's journal-path
  live domain is the submission stages)
- **AND** for a model-less target, a marker whose target the
  state-level repaired-stage evidence names as its original failed
  job — or whose target the state-level completed-stage evidence
  names as its completed job — refuses the pin with the row absent
  exactly as the resolved-row rule refuses it with the row present
  (a model-bearing record short-circuits past both mappings,
  exactly as the resolved-row router does); those two mappings,
  plus the marker's own write-time record, are the row-absent
  staleness surfaces — and the target's POST-WRITE fate outside
  the two mappings is a PERMANENT LIMITATION, disclosed rather
  than delivered: a target that succeeded after the marker was
  written and was evicted from the completed-stage evidence by a
  later-stage winner, or whose success projected through the
  repaired-copy branch (no `job_id` key), or whose stage has no
  successor in the forecast stage order (`download`,
  `state_save_qc`, `publish` queue targets), or that was repaired
  after write without the repaired-stage evidence naming it, or
  that was already ANNOTATED repaired at write time (the
  projection-time annotation never reaches the persisted rows the
  writer reads), still
  pins here where the resolved-row rule would refuse — the
  completed-stage evidence producer is not widened to those stages
  because that mapping also drives restart routing; a target
  re-activated after write (resubmitted out of a non-terminal
  failure status back into the ACTIVE domain) belongs to the same
  limitation wherever that transition is producible
- **AND** with the marker's stage differing from the candidate's
  failed stage, a marker WITHOUT the record falls through to the
  only-failure-left arm — the same arm the resolved-row rule uses
  on a stage mismatch — and, within the delivered domain, for a
  failed-status target lands on the same verdict as the
  resolved-row rule on the same state (a model-bearing record
  pins on the stage mismatch itself, router parity)
- **AND** markers with non-cycle-grammar entity ids keep the
  historical fail-open, a foreign-cycle id still never pins, and a
  stage-less marker keeps deciding through the loop-stripped id
  token — a TEXT inference, not recorded evidence, capped to the
  legacy set of markers written before the `failed_stage` detail
  existed PLUS the half records the current writer still produces
  when the target row carries no stage (the empty value is not
  written and the sanitizer does not pass empties through): the
  token's stage may not be the stage the target row actually
  carried, and that ceiling is pinned as accepted behavior, not
  closed

#### Scenario: Record-borne target evidence gives the row-absent arm resolved-row parity

- **WHEN** a manual retry marker written by `record_manual_repair`
  carries its target's write-time record (`target_status` and the
  marker's `failed_stage` detail both present — a half record
  missing either falls back to the delivered backstop arm, id-token
  inference included; the remaining `target_*` keys present when
  the target row carried them) and the marker's target row is
  absent from the decision state (identity-filter deletion or
  row-window truncation)
- **THEN** for a MODEL-LESS record the pin verdict equals the
  resolved-row router's verdict on a row of exactly the recorded
  shape: an unsubmitted auto-retry placeholder record
  (`pending`/`submission_failed` status, `_retry_<n>` id, positive
  `target_retry_count`, no marker flag, no slurm or array id)
  refuses the pin, a repaired-flagged record
  (`target_repair_status` repaired or `target_active_blocker`
  false) refuses the pin — those two flags are projection-time
  annotations that never reach the persisted rows the
  manual-repair writer reads, so like the success values below
  this is the gate's contract on the record, not a shape the
  current writer produces; a target already annotated repaired at
  write time therefore still pins through its record, a disclosed
  permanent limitation alongside the post-write fates — and a
  record whose status is not in the
  live-failure domain (a succeeded
  `download`/`state_save_qc`/`publish` queue target included —
  no dependence on the completed-stage evidence, whose producer
  never names those stages; such success values lie outside the
  manual-repair writer's own source domain and this clause is the
  gate's contract on the record, not a claim the writer produces
  them) refuses the pin — each exactly as the row-present twin
  refuses the same shape
- **AND** a model-bearing record whose `target_model_id` names the
  candidate's OWN model — read off the tail of the state's own
  candidate run id (`fcst_<source>_<stamp>_<model_id>`, everything
  after the stamp, model ids carrying underscores of their own),
  never derived from the surviving job rows, so row-window
  truncation cannot blind the comparison — pins unconditionally,
  cross-stage and same-stage alike, even when a state staleness
  mapping names the target — exactly as the resolved-row router
  short-circuits a model-bearing row to a pin — so the
  operator-pinned `retry_count` is honored on both sides, while a
  record naming any OTHER model, or a state whose run id yields no
  model, fails closed and never pins
- **AND** the verdicts hold for stacked-suffix entity ids
  (`..._retry_1` and `..._retry_1_retry_2_retry_3` alike)
- **AND** a marker without the record — a legacy marker, including
  every marker the deleted SQL retry service wrote — keeps the
  delivered backstop verdicts bit for bit
- **AND** the identity-filter event sanitizer preserves the
  `target_*` details on retry events end to end: a marker written
  by `record_manual_repair`, projected into the candidate state and
  filtered onto the decision state, still carries them at the pin
  gate

#### Scenario: Newest adopted marker without retry_count terminates the attempt scan

- **WHEN** the candidate's events contain an older adopted
  own-model marker carrying `retry_count` N whose pin would
  otherwise hold, followed by a newer adopted marker whose
  `retry_count` is absent or the empty string (a cross-stage
  cycle-granularity marker, or a marker written without the
  field), and the candidate's `previous_attempt` is N
- **THEN** the derived `new_attempt` is the fallback
  `previous_attempt + 1` — floored by the restarted-stage-family
  rule exactly as every other fallback arm — and never the older
  marker's consumed N
- **AND** the manual-retry payload reports the retry as requested
  from the newest marker and carries no `new_attempt` claim: the
  payload scan and the attempt-derivation scan terminate at the
  same newest adopted marker
- **AND** a newest adopted marker that itself carries a pinning
  `retry_count` keeps deciding with its value exactly as before,
  and a state with no adopted marker at all keeps its existing
  fallback semantics
- **AND** a marker-shaped event newer than the candidate's own
  pinning marker but NOT adopted by the candidate (for example a
  foreign-attributed marker) neither terminates the scan nor
  decides — the candidate's own newest adopted marker still pins
  its `retry_count`
- **AND** when the terminal fallback fires on the shape where no
  canonical failed stage resolves (a cancelled own row whose job id
  carries a consumed `_retry_<n>` suffix), the restarted-stage-family
  floor applies exactly as on the other fallback arms — the
  derivation returns the floored value, not a bare
  `previous_attempt + 1` replay of a consumed identity
- **AND** on a state carrying no state-level manual-retry attempt
  payload (no top-level `manual_retry` or `manual_retry_marker`
  mapping whose `new_attempt`/`retry_count` value is neither `None`
  nor `""`), absent an adopted marker whose `retry_count` pins (an
  operator's explicit attempt claim), the derivation never returns
  a value at or below `previous_attempt`

#### Scenario: Own-model markers and blocker exclusion keep their semantics

- **WHEN** a manual retry event targets one of the candidate's own
  model-scoped jobs, or a foreign marker-shaped event (e.g.
  `status_to` `pending`) coexists with the candidate's own marker
- **THEN** the own-model marker is adopted unchanged with
  `new_attempt` matching its `retry_count`, and the foreign
  marker-shaped event is not treated as an active blocker — the
  candidate's `manual_retry_requested` remains truthful

#### Scenario: A non-canonical family stage keeps its consumed attempt

- **WHEN** the candidate's only live candidate-scope failure is a
  model-scoped `cancelled` `download` row whose id carries a
  consumed `_retry_4` suffix, the state's flat `retry_count` is 0,
  and no failed stage is resolvable
- **THEN** the fallback attempt derivation floors at that row's
  stage-scoped attempt and mints `new_attempt` 5 instead of
  re-minting the consumed attempt 1

#### Scenario: The non-canonical arm never reads cycle-scope rows

- **WHEN** a model-less cycle-scope `download` row persisting
  `retry_count` 7 coexists with the candidate's own model-scoped
  `download_retry_4` row and the family resolves the `download`
  stage
- **THEN** the stage-scoped derivation reads 4 — the cohort
  counter contributes nothing to the candidate's floor

#### Scenario: A synthesized id-less row is not a live failure

- **WHEN** a state carries a failing top-level `pipeline_status`
  (`cancelled`, `failed`, or `permanently_failed`), no job rows
  (`pipeline_jobs` missing or empty), and an adopted marker whose
  `retry_count` is 5
- **THEN** the operator pin is honoured with `new_attempt` 5 —
  the synthesized row derived from the state's own top-level
  fields never closes the only-failure-left arm

#### Scenario: A cohort stage counter never charges the candidate's budget

- **WHEN** a multi-basin cycle's model-less cohort row at a
  canonical stage persists `retry_count` 7 (with or without a
  marker minted over it), the candidate's own live failure is a
  `cancelled` forecast row with a consumed `_retry_2` suffix, and
  the projected state resolves no top-level failed stage
- **THEN** the manual-retry attempt derivation yields 3 (the
  candidate's own record plus one) rather than inheriting the
  cohort's counter, and the automatic-retry policy classifies the
  candidate against its own attempt — a first-failure candidate is
  not demoted to `retry_limit_exhausted` by the cohort's counter

#### Scenario: A sibling cohort's completion row does not complete a model outside its recorded members

- **WHEN** a model-less `state_save_qc` row of a cycle succeeded and
  records `cohort_members` that do not contain model X, while X's own
  one-model cohort's `convert` row is `permanently_failed`
- **THEN** `has_completed_pipeline` answers `False` for X and `True`
  for every recorded member
- **AND** the same rows without recorded `cohort_members` answer
  `True` for X, as before

#### Scenario: A member whose own task succeeded stays complete after a retry narrowed to the failed member

- **WHEN** a model-less `state_save_qc` array row ended
  `partially_failed` with only member M's task failed, and the retry
  row that records only M succeeded
- **THEN** `has_completed_pipeline` answers `True` for every member
  of the first row, M included
- **AND** with no retry row, it answers `True` for the members whose
  own task succeeded and `False` for M

### Requirement: Forcing provenance SHALL be read through aligned witnessed tiers with a visible source

The DB-free candidate-state read SHALL resolve forcing provenance for a (source, cycle, model) through the journal tiers in order: when the journal row is absent it SHALL fall back to the journal direct file, materializing the recovered provenance into the candidate state, and the recovered forcing version identity SHALL be the one the direct file records (the separate forcing-context read that applied the same fallback was removed by #3508, so the candidate-state read is the only consumer of the direct file), with URI values in the candidate-state read subject to the public-read redaction boundary (a redacted URI is the documented placeholder, not a disagreement with the direct file, and downstream decision logic treats it as a withheld — not probeable — reference). Every consumer-visible provenance record SHALL carry a source marker naming the tier that produced it (journal row, journal direct file, or object-store sidecar; absent when no tier yielded a witness), so an operator can distinguish a missing journal row from a missing package. When no witnessed tier yields provenance, the read SHALL report the absence honestly (null provenance, absent source marker) and SHALL NOT fabricate a synthetic provenance record on the recovery path.

#### Scenario: Candidate state applies the direct-file fallback

- **WHEN** the journal has no forcing-version row for a cycle but the
  journal direct file for that (source, cycle, model) exists
- **THEN** the candidate state materializes the direct-file provenance
  (marked with the direct-file source), its forcing version identity
  is the one the direct file records, and the package URI in the
  candidate-state read is subject to the public-read redaction
  boundary (a redaction placeholder there is the documented boundary
  value, not a disagreement with the direct file)

#### Scenario: Both journal tiers empty yields honest null

- **WHEN** neither a journal forcing-version row nor a journal direct
  file exists for the (source, cycle, model)
- **THEN** the candidate state carries null forcing provenance with no
  fabricated record, and the decision layer's sidecar tier is the only
  remaining witness source

#### Scenario: Evidence exposes the provenance source tier

- **WHEN** a failure-state decision on the DB-free read path consulted
  the provenance tiers (recovered a witness from one of them, or
  exhausted them)
- **THEN** the decision evidence names the provenance source tier as
  one of journal, direct, object_store_sidecar, or absent, readable by
  an operator triaging a blocked recovery (a decision whose probed
  reference came from another state container without any tier
  consultation carries no tier marker)

### Requirement: Artifact existence probes SHALL witness directory-shaped package URIs via a derived manifest file key and SHALL fail closed with distinguishable evidence when no object-store root is configured

The failure-state artifact existence probe SHALL never hand a
package-prefix-shaped object URI to the object store directly. A recorded
forcing package URI counts as prefix-shaped whenever the closed-world
object-path validator does not admit it as a FILE key — with or without a
trailing `/` (the producer's directory URI carries one; the handoff lane's
normalized copy of the same reference does not). For the forcing package legs —
the journal and direct tiers alike, matching the sidecar tier — the probe
target SHALL then be the package manifest FILE key derived from the recorded
package URI through the single producer-isomorphic derivation helper (package
URI joined with the producer's default package-manifest filename), and a
recorded URI the validator already admits as a file key SHALL be probed as-is,
never double-derived. The emitted blocker evidence SHALL keep the recorded
package URI as the artifact reference while surfacing the derived probe key as
provenance. The copyback leg, which has no canonical witness filename, SHALL
document its exemption from witness derivation at the decision site.

When no object-store root is configured (neither the candidate resource profile
nor the environment provides one), the object-URI branch of the probe SHALL
fail closed: the artifact is reported missing with the distinguishable unsafe
reason `object_store_root_unconfigured`, and no object URI — existent or bogus
— is ever silently reported as present. A store-side probe fault (a symlinked
or non-regular probe target, a stale or unreadable filesystem handle) SHALL be
contained fail-closed and SHALL never escape the decision path as an exception
— this includes faults raised while classifying the recorded URI's shape, not
only faults from the store probe itself. On the journal and direct tiers the
contained fault carries its own distinguishable unsafe reason
(`artifact_probe_error`); on the sidecar tier the same fault keeps that tier's
established no-witness contract (`forcing_version_row_absent` with a
`tier_status` read-fault detail, repair-eligible per the #1203 ruling — the
`tier_status` field, not `unsafe_reason`, is what tells the operator the
rebuild cannot clear it). An "absent" verdict with a null unsafe reason SHALL therefore arise
only from (a) a probe that actually ran against a resolvable file key in a
configured object store and determined absence, or (b) a recorded reference
that the closed-world validator rejects as unresolvable even after witness
derivation — a known residual where re-recording the reference via the
authorized rebuild remains an effective remedy, which is why such blockers stay
repair-eligible.

#### Scenario: Prefix-shaped forcing package URI with the package physically present is not reported missing

- **GIVEN** a candidate whose recorded `forcing_package_uri` is the canonical
  package prefix (`forcing/<source>/<cycle>/<basin_version_id>/<model_id>`,
  with or without the trailing `/`, bare key or `s3://` form) and an
  object-store root configured with the package manifest file present under
  that prefix
- **WHEN** the failure-state recovery leg probes artifact existence
- **THEN** the probe targets the derived package manifest file key, reports the
  artifact as present, and the decision does not emit
  `FORCING_PACKAGE_URI_MISSING`
- **AND** with the manifest file absent the decision emits the unchanged
  `missing_forcing_package_uri` blocker with a null unsafe reason (probed,
  determined absent) and the recorded package URI as `artifact_uri`

#### Scenario: Unconfigured object-store root fails closed with a distinguishable reason

- **GIVEN** a candidate with no object-store root in its resource profile and
  no `OBJECT_STORE_ROOT` in the environment
- **WHEN** the probe evaluates any object-shaped artifact URI, including a
  nonexistent bogus key
- **THEN** the probe reports missing with unsafe reason
  `object_store_root_unconfigured` (never a silent pass), and the resulting
  blocker evidence carries that reason so an operator can distinguish "no probe
  ran" from "probed, absent"

#### Scenario: Store-side probe faults are contained fail-closed and never abort the scheduler pass

- **GIVEN** a candidate on the journal or direct tier with a configured
  object-store root whose derived witness manifest key hits a symlinked leaf, a
  symlinked ancestor, or a stale filesystem handle — or whose recorded URI is
  malformed enough to make shape classification itself raise
- **WHEN** the failure-state recovery leg probes artifact existence
- **THEN** the decision returns a fail-closed blocker (never an escaping
  exception), the scheduler pass continues evaluating other candidates, a
  store-probe fault carries the unsafe reason `artifact_probe_error`
  (distinguishable from both "probed, absent" and "store unconfigured") and is
  rejected by the authorized repair channel (a forcing rebuild cannot clear a
  filesystem fault), while a malformed unresolvable reference stays on the
  repair-eligible null-reason residual (re-recording via rebuild is its remedy)

#### Scenario: Root-unconfigured blockers are non-repairable via the authorized repair channel while probed-absent blockers stay repair-eligible

- **GIVEN** a missing-forcing blocker whose unsafe reason is
  `object_store_root_unconfigured`
- **WHEN** the operator-authorized single-cycle repair channel evaluates it
- **THEN** the repair is rejected as `forcing_artifact_reference_unsafe`
  (a forcing rebuild cannot cure a missing store configuration; the remedy is
  configuration)
- **AND** a blocker produced by a probe that ran in a configured store and
  determined the package absent (null unsafe reason) remains accepted by the
  repair channel for both existing blocker reason/classifier pairs

### Requirement: Permanent-Failure Marking Covers Master-Row Geometry

The permanent-failure mark required for non-transient failures and for exhausted retry budgets SHALL land on file-journal master-row geometry through every exit that declines automatic retry for rows whose persisted status is a markable failure source (`failed`, `submission_failed`; carve-outs below), with the same observable semantics as non-master rows, without weakening the journal's master-row write restrictions.

This extends the existing "Retry Guard — Non-Transient Error Exclusion" and
"Max Retries Exhausted — Permanent Failure" requirements to master-row
geometry; within the markable domain it does not alter their code
classification or budget semantics. Two master-row shapes are not "failed
jobs" in the sense of those base requirements and are carved out by
scenarios below: `partially_failed` masters (the cohort retains partial
success and stays governed by the partial-advance contract) and
`reservation_lost` masters (reclaim-pending, not permanently failed).

#### Scenario: Master row declined for auto-retry is marked permanently failed

- **WHEN** a file-journal `pipeline_job` row whose accepted-submit row kind
  is `master` fails and automatic retry is declined — whether because the
  error code is non-transient (e.g. `OUT_OF_MEMORY`, `INVALID_MANIFEST`),
  unknown and defaulted non-transient, or transient with the retry budget
  exhausted
- **THEN** if the row's persisted status is a markable failure source
  (`failed`, `submission_failed`), it SHALL transition
  to `status="permanently_failed"` through a typed journal authority
  transition, regardless of which decline exit ran (lost reservations and
  partially failed cohorts are carved out below)
- **THEN** the transition SHALL preserve the row's accepted-submit
  accounting evidence (reconciliation decision, submit outcome, matched
  Slurm job id) unchanged
- **THEN** a `pipeline_event` with `event_type="permanently_failed"` and the
  row's real prior status SHALL be appended exactly once per actual status
  transition
- **THEN** the decline outcome SHALL remain: no automatic retry scheduled,
  no new `pipeline_job` rows created, and the cycle's `PipelineResult`
  status remains `"failed"`
- **THEN** a journal write failure while marking SHALL NOT alter the decline
  outcome — the decline exits still return their pre-marking results, the
  failure is surfaced as an operator-visible signal rather than an exception
  escaping into the orchestration cycle, and the idempotent mark is
  re-attempted on a later pass

#### Scenario: The mark survives subsequent cohort projection passes

- **WHEN** a later orchestration pass resumes or re-projects the cohort of a
  master row already marked `permanently_failed`
- **THEN** the row SHALL remain `permanently_failed` (projection updates its
  evidence fields without reverting the terminal status) and no additional
  `permanently_failed` or reverting status-change event SHALL be appended

#### Scenario: Marking is idempotent against stale callers

- **WHEN** a decline runs again for a row already persisted as
  `permanently_failed` (including callers holding a stale job snapshot), or
  runs with a stale snapshot claiming `permanently_failed` while the
  persisted row is still `failed`
- **THEN** the idempotency decision SHALL consult the persisted row: an
  already-marked row is returned unchanged with no duplicate event, and a
  not-yet-marked row is still marked despite the stale snapshot

#### Scenario: The typed transition only accepts markable failure sources

- **WHEN** the typed permanent-failure transition is invoked on a master row
  whose persisted status is outside the markable set
  `{failed, submission_failed}` (e.g. `running`, `reserved`, `succeeded`,
  `cancelled`, `partially_failed`, `reservation_lost`)
- **THEN** the row SHALL remain unchanged, no event SHALL be appended, and
  the call SHALL report a stale/no-op outcome rather than raising

#### Scenario: Partially failed cohorts keep partial-advance semantics

- **WHEN** a mixed-outcome forecast cohort projects its master row to
  `partially_failed` and a failed member's error declines automatic retry
  through the nested partial-array-retry exit (whether non-transient or
  retry-budget exhausted)
- **THEN** the master row SHALL NOT be marked `permanently_failed` — the
  mark declines as stale with zero writes and zero events — and a subsequent
  resume pass SHALL behave exactly as before marking existed: the cohort's
  succeeded members keep advancing through downstream stages, the cycle's
  terminal status stays the partial outcome, and no failure terminal is
  written in place of the partial one

#### Scenario: Lost reservations are not mark sources

- **WHEN** a decline exit or any caller invokes the mark on a master row
  whose persisted status is `reservation_lost` (one of the three durable
  decision sub-shapes: `absence_retry_permitted`,
  `operator_verified_absence`, or `identity_mismatch_released`)
- **THEN** the mark SHALL be declined as stale with zero writes and zero
  events and SHALL NOT raise — a lost reservation is not a permanently failed
  job; the reservation reclaim predicate and reconcile-verified retry shortcut
  SHALL remain open only for the two absence decisions
  (`absence_retry_permitted` and `operator_verified_absence`) and SHALL remain
  closed for `identity_mismatch_released`

#### Scenario: Marked master rows do not resurrect via upstream refresh

- **WHEN** a master row already marked `permanently_failed` would otherwise
  qualify for the upstream-refresh resubmission path available to `failed`
  rows
- **THEN** no resubmission SHALL occur — matching the semantics non-master
  rows already receive from their permanent-failure mark, for both the
  non-transient and the exhausted-budget domains

#### Scenario: Master row with transient code and remaining budget keeps existing retry identity behavior

- **WHEN** a master row fails with a transient error code and
  `should_auto_retry` is true
- **THEN** the existing master-row retry-identity flow SHALL proceed
  unchanged and the row SHALL NOT be marked permanently failed

#### Scenario: Marking is scoped to retry services with journal capability

- **WHEN** the decline logic runs with a retry service that lacks
  file-journal persistence capability
- **THEN** the decline SHALL keep its existing behavior — no scheduling, no
  marking, and no raising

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

### Requirement: Local Artifact Allowed-Roots Normalization Survives Symlink Loops

The failure-state local artifact guard SHALL normalize its containment bases (the candidate resource-profile artifact roots and their environment fallbacks) and the probed artifact path without relying on symlink-loop-unsafe resolution, SHALL return the same verdict on every supported CPython version, and SHALL never let a fault inside that canonicalization (the strict-realpath normalization and its fallback) escape the decision path as an exception.

A root that fails strict resolution with `ENOENT` keeps its existing admitted
semantics via non-strict realpath normalization (a root may legitimately point
at a not-yet-created directory or an unmounted share). This admission is
deliberately errno-scoped, not loop-free: a root whose strict resolution hits
a missing component before any loop (such as a `<missing>/../<loop>` form)
stays admitted even though the admitted base still contains the loop — a
known, recorded residual. Such a root never raises the root-fault reason (it
is admitted, so no root fault is flagged); the resulting verdicts depend on
how the probed path itself normalizes: a path that also normalizes through
the ENOENT fallback and lands under the phantom base keeps the admitted-root
null-reason verdict, a path that resolves straight into the loop reports
`local_artifact_path_unresolvable`, and a path outside the base reports
`local_artifact_path_outside_allowed_roots`. A root that fails
for any other reason (a symlink loop, a permission fault) is excluded from the
containment bases, and when the probed artifact is not contained by any
remaining resolvable root the guard SHALL report the artifact missing with the
distinguishable unsafe reason `local_artifact_root_unresolvable` — non-null,
and therefore refused by the operator-authorized repair channel under the same
doctrine as `artifact_probe_error`: a rebuild cannot clear a filesystem fault.
The existing reasons keep their meanings, with root faults taking priority:
`local_artifact_path_outside_allowed_roots` is reserved for a candidate whose
every configured root normalized successfully (resolved, or `ENOENT`-admitted
as above) and whose path is genuinely outside them, and
`local_artifact_path_unresolvable` for a probed path that itself fails
resolution while every configured root normalized successfully — whenever any
configured root is unresolvable and no resolvable root contains the path, the
root fault reason wins, so root faults and path faults stay distinguishable.
On this local leg, an "absent" verdict with a null unsafe reason SHALL arise
only from a path contained by a successfully normalized root (resolved, or
`ENOENT`-admitted as above) after that path was actually probed for
existence — the parallel of the object-branch null-reason clause, stated here
so the two legs read as a matched pair.

#### Scenario: A symlink-loop root never aborts the scheduler pass

- **GIVEN** a candidate whose object-store, copyback, or published-artifact
  root (resource profile or environment) is a symlink loop
- **WHEN** the failure-state local artifact guard evaluates any local artifact
  URI for that candidate
- **THEN** the guard returns a fail-closed verdict without raising on any
  supported CPython version, the scheduler pass continues evaluating the
  remaining candidates, and per-tick evidence is still written

#### Scenario: Artifacts judged against a loop root carry the distinguishable root fault reason

- **GIVEN** a candidate whose only configured artifact root fails strict
  resolution with an errno other than `ENOENT` (a symlink loop reached before
  any missing component, a permission fault)
- **WHEN** the guard evaluates a local artifact path — whether lexically under
  or outside the loop root
- **THEN** the artifact is reported missing with unsafe reason
  `local_artifact_root_unresolvable` (never a null-reason absent verdict that
  would feed the authorized rebuild channel, and never
  `local_artifact_path_outside_allowed_roots`, which would route the operator
  to artifact placement instead of the faulty root), and the
  operator-authorized repair channel refuses the resulting blocker

#### Scenario: Resolvable roots keep their existing admitted and containment semantics

- **GIVEN** a candidate with a mix of resolvable roots (including a root that
  does not exist yet) and an unresolvable loop root
- **WHEN** the guard evaluates an artifact path under one of the resolvable
  roots
- **THEN** containment succeeds exactly as before this change — the
  not-yet-created root stays admitted via non-strict realpath normalization
  and the loop root does not poison the verdict; on a candidate whose every configured
  root resolves successfully, an artifact genuinely outside all of them still
  reports `local_artifact_path_outside_allowed_roots`

#### Scenario: A probed path that itself fails resolution keeps the path-fault reason

- **GIVEN** a candidate with resolvable artifact roots and a probed local
  artifact path that is itself a symlink loop
- **WHEN** the guard evaluates that path
- **THEN** the artifact is reported missing with the existing unsafe reason
  `local_artifact_path_unresolvable`, keeping path faults distinguishable from
  root faults

### Requirement: Local Artifact Path Tilde Expansion Never Raises

The failure-state local artifact guard SHALL expand a leading tilde in a
probed local artifact value without ever letting the expansion escape the
decision path as an exception: when the home directory cannot be determined
(an unknown `~user` prefix, or a plain `~` with no usable home-directory
source), the unexpanded value SHALL flow on as an ordinary path into the
existing containment verdicts and produce a deterministic missing-status
tuple under those rules instead of aborting the scheduling pass. Because
the unexpanded value is a relative path, its verdict is anchored at the
process working directory: with every configured root normalized
successfully and the working directory outside all of them the guard
reports the existing outside-allowed-roots containment reason, and with
the working directory under a configured root the existing
contained-and-probed verdicts apply unchanged. The existing root-fault
priority is untouched — when any configured root is unresolvable and no
resolvable root contains the anchored path, the root-fault reason still
wins exactly as the existing requirement reserves it. Values whose tilde does expand, and values without a tilde,
keep their existing behavior byte-for-byte, and the guard's root-side and
path-side normalization SHALL treat the same unexpandable-tilde input
consistently — neither side raises, and each side follows the existing
containment rules from the same working-directory anchor.

#### Scenario: An unknown-user tilde path fails closed instead of crashing the pass

- **GIVEN** a candidate whose probed artifact value is
  `~nosuchuser/output/summary.json`, whose configured artifact roots
  resolve normally, and a process working directory outside every
  configured root
- **WHEN** the failure-state artifact guard evaluates the value
- **THEN** no exception escapes and the guard returns the deterministic
  missing-status tuple with the existing outside-allowed-roots containment
  reason — the pass continues and evidence for the candidate is written

#### Scenario: A plain tilde with no determinable home directory fails closed

- **GIVEN** an environment where the home directory cannot be determined
  (no `HOME` and no password-database entry for the current uid), a probed
  artifact value of `~/output/summary.json`, and a process working
  directory outside every configured root
- **WHEN** the failure-state artifact guard evaluates the value
- **THEN** no exception escapes and the guard returns the same
  deterministic fail-closed missing-status shape as the unknown-user form

#### Scenario: Expandable and tilde-free values keep their behavior

- **GIVEN** a probed artifact value whose tilde expands against a real
  home directory, or a value with no tilde at all
- **WHEN** the failure-state artifact guard evaluates the value
- **THEN** the returned verdict is byte-for-byte identical to the
  pre-change behavior

#### Scenario: Root side and path side agree on the same unexpandable input

- **GIVEN** the same unexpandable `~user` string supplied both as a
  configured artifact root and as the probed artifact value
- **WHEN** the guard normalizes each side
- **THEN** neither side raises, both sides anchor the unexpanded literal
  at the same working directory, and the equal anchored paths yield the
  existing contained-but-absent verdict (a missing-status tuple with a
  null unsafe reason) rather than a containment rejection

### Requirement: Raw-Manifest Repair Legs Consult the Unified Artifact Probe

Both raw-manifest repair legs SHALL determine manifest presence through
the unified artifact probe rather than the bare object-manifest check —
this covers the missing-manifest repair channel and the downstream
retry-after-repair channel — and SHALL act only on a probe verdict whose
unsafe reason is null. When the probe reports a non-null unsafe reason
(no object-store root configured, or a contained probe fault), both legs
SHALL abstain: neither leg asserts manifest existence or absence, grants
an automatic retry, nor lets an exception escape; the candidate flows to
the remaining decision ladder, which alone determines the terminal — the
legs invent no manual channel of their own, a transient failure within
its retry budget whose state engages no higher ladder rung keeps its
automatic retry from the generic rung, and geometries the fail-open
verdict previously shielded from the ladder's own rungs take those
rungs' existing terminals (a native-SHUD restart stage whose forcing
reference the artifact guard fail-closes, a permanent failure code
including remedy-permitted ones, a cancelled run, or an exhausted retry
budget — each lands on the rung that already owned it) — and the rest
of the scheduling pass keeps running. When the probe determines
presence or absence with a null unsafe reason, both legs keep their
existing behavior byte-for-byte, including the recorded residual where
a reference the probe cannot resolve counts as absent for the repair
channel (a re-ingestion re-records it).

#### Scenario: An unconfigured store no longer vouches for manifest existence

- **GIVEN** a candidate whose resource profile carries no object-store
  root and no `OBJECT_STORE_ROOT` environment fallback, with a failure
  state that satisfies the downstream retry-after-repair structural gates
- **WHEN** the downstream leg evaluates the raw-manifest URI
- **THEN** no evidence claiming `manifest_exists: true` or granting
  `automatic_retry_allowed: true` is produced by the raw-manifest legs;
  the candidate's decision comes from the remaining ladder

#### Scenario: Abstention does not convert guard-free transient failures to manual outcomes

- **GIVEN** the same unconfigured-store geometry where the candidate's
  failure classification is transient and within its retry budget, its
  restart geometry engages no ladder guard of its own (a convert-stage
  restart with no forcing or copyback requirement), and no higher
  ladder rung (the permanent guard, the cancelled rung) claims the
  state
- **WHEN** the scheduler decides the candidate's state
- **THEN** the decision remains an automatic retry from the generic
  retry rung — the legs' abstention itself invents no manual channel

#### Scenario: Abstention un-shadows the ladder's own guards rather than overriding them

- **GIVEN** the unconfigured-store geometry where the fail-open verdict
  previously let the downstream leg claim the candidate, and either the
  restart stage is the native-SHUD forecast stage (so the artifact guard
  probes its forcing reference) or the failure code is permanent but
  remedy-permitted
- **WHEN** the scheduler decides the candidate's state
- **THEN** the terminal is whichever ladder rung owns the geometry — for
  these two pinned cases the guard's existing blocked outcome
  (`missing_forcing_package_uri` — carrying the unsafe reason when the
  fault is process-wide, an unconfigured root; a single-leaf probe fault
  leaves the guard's own probe verdict intact — or
  `permanent_failure_guard`; a cancelled run or an exhausted retry
  budget likewise keeps its own rung's terminal, the latter pinned by
  the pass-containment scenario) — the same terminal the identical
  candidate already received whenever the legs' structural gates did not
  hold, not a new terminal introduced by the legs

#### Scenario: An unconfigured store does not let the repair leg invent a verdict

- **GIVEN** the unconfigured-store geometry with a failure state that
  satisfies the missing-manifest repair structural gates and a manifest
  object that genuinely does not exist
- **WHEN** the repair leg evaluates the raw-manifest URI
- **THEN** the repair leg abstains without asserting the manifest
  present or absent; the repair channel stays untriggered until a store
  root is configured, which is the recorded limitation of the abstention
  design and identical to the pre-change outcome for this leg

#### Scenario: A probe fault degrades to abstention instead of aborting the pass

- **GIVEN** a raw-manifest probe whose object store raises the contained
  probe fault (a symlinked probe target or a stale filesystem handle)
- **WHEN** the scheduler evaluates a batch containing that candidate and
  a healthy sibling
- **THEN** no exception escapes the scheduling pass: the faulted
  candidate receives a terminal from the remaining decision ladder, and
  the sibling is still evaluated and submitted (a submitted count of
  exactly the sibling)

#### Scenario: Configured-store geometries keep their behavior

- **GIVEN** a candidate with a configured, resolvable object-store root
- **WHEN** either raw-manifest leg evaluates its URI
- **THEN** the produced evidence is byte-for-byte identical to the
  pre-change behavior for both the present and the absent manifest cases

### Requirement: Released identity-blocked reservation rows SHALL remain outside automatic retry classification

A pipeline-job row produced by identity-blocked reservation release (`status="reservation_lost"`, `identity_mismatch_released` sub-shape) SHALL carry no `error_code` — the reservation writes that seed the row, including the reclaim re-seed of a lost reservation, SHALL keep setting `error_code` to null, and the release transition SHALL NOT introduce one — and `should_auto_retry`/`classify_failure` SHALL therefore evaluate it as non-retriable. Tests SHALL pin both the written row shape (driving the real reserve-then-release sequence — and the real reserve-permit-reclaim-release sequence — not a hand-built row) and the `should_auto_retry` verdict, so that any future edit stamping a transient error code onto the reservation, reclaim, or release writes fails the pin instead of silently opening a duplicate-submission route. This requirement governs only the automatic-retry classification decision: the reservation reclaim predicate and the reconcile-verified retry shortcut (the two reclaim doors that the existing "Lost reservations are not mark sources" requirement keeps open) are explicitly unaffected.

#### Scenario: Release row shape carries no error code

- **WHEN** an identity-blocked reservation is reserved and then released through the real transition sequence
- **THEN** the resulting accounting row has `status == "reservation_lost"` and a null `error_code`

#### Scenario: Release after reclaim carries no error code

- **WHEN** a reservation is reserved, permitted for retry after an ambiguous submit (`absence_retry_permitted`), reclaimed back to reserved through the real reclaim transition, and then released as identity-blocked
- **THEN** the released row still has a null `error_code` and `should_auto_retry` is false — the reclaim re-seed did not introduce a transient code

#### Scenario: Released row is not auto-retriable

- **WHEN** automatic retry classification evaluates the released reservation row
- **THEN** `should_auto_retry` is false, and the pin fails the moment any transient error code is introduced on the reservation, reclaim, or release writes

#### Scenario: Reclaim doors stay open

- **WHEN** the reservation reclaim predicate or the reconcile-verified retry shortcut evaluates the released row
- **THEN** their existing behavior is unchanged by this requirement

### Requirement: Retry-attempt claims from persisted manual-retry markers SHALL be honoured only under an active manual-retry decision

A retry-attempt claim that originates in a candidate's persisted `manual_retry` marker SHALL reach the forecast chain's attempt targeting only when the same scheduler-emitted `state_evidence`'s decision face carries an ACTIVE manual-retry decision — the evidence `decision` is `manual_retry` or its `reason` is `manual_retry_requested`. This judgement SHALL be applied at the candidate-manifest minting boundary, where the scheduler projects `state_evidence.manual_retry` into the basin payload's `manual_retry_attempt`/`retry_attempt` fields (the production channel that otherwise shadows every downstream read), and again at the chain's own `state_evidence` read as defence in depth, both consuming ONE shared predicate. Without an active manual-retry decision the manifest SHALL NOT mint those fields from the marker and the chain SHALL fall through to deriving the next unused `_retry_<n>` suffix for the stage; each dropped claim SHALL leave queryable evidence (a structured record carrying the searchable token `MANUAL_RETRY_ATTEMPT_CLAIM_IGNORED` and stating that no active manual-retry decision accompanies the claim — the claim is not thereby asserted to be stale, since a higher-priority decision lane may lawfully preempt a live marker — naming the basin, the claimed attempt, and the decision actually present, and claiming nothing about what the stage then does, which the emitting site cannot know) rather than degrade silently. That record SHALL be emitted once per dropped claim per pass at each of the two judgement points; the repetition is this rule's own shape ("each dropped claim", a per-candidate data condition that persists while the candidate stays admitted) and SHALL NOT be collapsed into a once-per-process notice. When the evidence carries neither a `decision` nor a `reason` key the claim SHALL be treated the same way — degrading to the next free attempt still submits, while honouring a wedged claim against an occupied terminal `_retry_<n>` row blocks the stage forever. Operator-supplied direct fields passed into an invocation from outside the scheduler projection are that invocation's own input and SHALL keep being honoured without this judgement. A dropped claim SHALL leave the candidate where a markerless candidate of the same decision stands on the three faces this rule governs — the resubmit-vs-resume decision, the derived attempt value, and whether a submission actually happens — in particular, for a decision outside the forced terminal-resubmit set with a terminal failed row present, the stage resumes that row exactly as it would with no marker at all; the claim judged inactive changes nothing on those faces, and this rule neither widens nor narrows any decision lane's own resubmission policy. Equivalence is claimed on those three faces only, because the same marker keeps readers that this judgement deliberately does not gate: chain-side `_manual_retry_scoped_cycle_execution`, whose two consumers are `_candidate_scoped_cycle_execution` (it only helps choose the job set fed to the next-free-suffix derivation, and a production single-basin candidate's `orchestration_run_id` reaches the same answer there) and `_replacement_retry_scoped_cycle_execution` (its first-line short-circuit feeds the duplicate-orchestration conflict gate, where `orchestration_run_id` does NOT reach the same answer — a marker-carrying candidate can clear a conflict at which its markerless twin is held); and scheduler-side `_candidate_state_is_candidate_scoped_retry`, which widens candidate admission on the same marker triple. Those readers stay outside this requirement — they mint no attempt, job-id derivation remains run-id-namespaced, and this rule leaves their behaviour unchanged (a recorded pre-existing boundary). This rule is the chain/manifest-side complement of the cycle-granularity marker requirement's attempt-pin discipline: that rule gates EVENT-derived markers through its pin test, while the state-level `manual_retry` mapping is copied into evidence whole — this rule closes that remaining channel at its consumers.

#### Scenario: A wedged marker claim no longer blocks the stage

- **WHEN** a candidate's `state_evidence` carries a persisted `manual_retry`
  claim (`new_attempt` 1) under a non-manual-retry decision and the stage's
  `_retry_1` job id is already occupied by a terminal row bound to a
  `slurm_job_id`
- **THEN** the candidate's basin manifest carries no
  `retry_attempt`/`manual_retry_attempt` minted from the marker, the forced
  resubmission targets the next free suffix (`_retry_2`) and actually submits
  — no `skipped_duplicate_submission` — and a structured record logs the
  dropped claim with the decision actually present

#### Scenario: An active manual-retry decision keeps its precise attempt identity

- **WHEN** the evidence decision is `manual_retry` (or its reason is
  `manual_retry_requested`) with `new_attempt` N, and that decision face still
  stands when the manifest is built
- **THEN** the manifest mints the attempt fields and the chain targets exactly
  `_retry_<N>`, byte-identical to today's fresh-marker behaviour

#### Scenario: A manual-retry decision superseded in flight degrades to the derived attempt

- **WHEN** a fresh manual-retry decision (marker `allowed`, `new_attempt` N) is
  preempted by a higher-priority in-flight evidence transform that rewrites the
  decision face while keeping the marker block — e.g. the strict-warm-start
  manifest upgrade replacing it with
  `retry_strict_warm_start_retry_run_manifest_mismatch`
- **THEN** the claim is handled exactly as one with no active decision: the
  manifest mints nothing from it, a drop record is left, and the stage targets the
  superseding lane's own derived attempt (a decision inside the forced
  terminal-resubmit set still submits) — markerless equivalence governs and the
  operator's pinned attempt is not honoured on that pass

#### Scenario: Unjudgeable evidence fails safe

- **WHEN** a `manual_retry` payload appears on evidence carrying neither a
  `decision` nor a `reason` key
- **THEN** the claim is dropped exactly as one without an active decision, and
  the derivation falls through to the next free attempt

### Requirement: The single consulted permanence refusal source MUST have format-insensitive regression coverage

The single shared permanence judgement SHALL be pinned by regression coverage that survives reformatting and is not defeated by renaming.

The judgement is the one required by "Pre-Guard Evidence Channels Consult
Permanence". The coverage is two conjoined guards over
`services/orchestrator/scheduler_state_failure.py`:

- a **structural** guard asserting the module's complete
  `{module-level constant -> consuming function names}` mapping against a
  pinned expected mapping, where "module-level constant" covers both plain
  and annotated assignments (the module's two remedy tables are annotated
  assignments, and their values name other constants rather than containing
  a set literal, so neither an assignment-kind restriction nor a value-shape
  filter may narrow the subject). The subject SHALL be fail-closed **as an
  enumerated accept-set with a catch-all refusal**, not as a list of refused
  forms: any module-level statement form outside the accept-set SHALL make
  the guard refuse rather than pass over it silently. A refuse-list is not
  sufficient — an implementation refusing only the enumerated forms stays
  green, with a byte-identical mapping, while a second refusal list hides in
  a `match` body, a PEP 695 `type` alias, or an augmented assignment; each of
  those has been measured on Python 3.12+, and the `match` case has been
  measured to flip the shared judgement's verdict on a real input (the PEP 695
  alias is a parse error rather than a catch-all refusal on the 3.11
  interpreter this project's CI pins, which refuses it earlier rather than
  later). Because a syntactic subject cannot see a name bound at run time
  rather than in the module body — a `global` install being the measured
  example — the guard SHALL additionally cross-check the source inventory
  against the imported module object, in three clauses. First, every name the
  module object carries that is not a dunder SHALL have been inventoried from
  the source, where "dunder" means delimited by `__` at **both** ends: a
  `__`-prefix test instead of a dunder test silently drops an install named
  `__SECOND_REFUSAL_CODES` and reopens the channel, which has been measured.
  Second, every inventoried constant SHALL be present on the module object.
  Third, every inventoried name **not bound by an import** SHALL carry a
  runtime object of the kind its binding form declares — a `def` name a
  callable, a `class` name a class — since a `def` name resolving to a data
  value is a run-time rebind and not a definition. Import names are exempt
  because an import may bind an object of any kind, and pinning a kind to them
  would fail on unmutated source; that exemption is a declared opening, not an
  oversight. The guard SHALL also refuse a star-import, whose bound names no
  source inventory can enumerate; and
- a **behavioural** guard asserting that, on the recorded-code domain
  (`code_recorded=True`), `_downstream_failure_restartable`'s verdict is
  determined by `limit_exhausted` and `permanent` alone and is constant
  across both a reason-code axis and a classifier axis. The code axis SHALL
  include three of the five codes the retired downstream blacklist carried
  (`INVALID_MANIFEST`, `MANIFEST_SCHEMA_INVALID`, `MALFORMED_INPUT`); its
  other two, `OUT_OF_MEMORY` and `POLICY_BLOCKED`, remain live permanence
  codes in `_REMEDY_NON_CAUSAL_CODES` and lie off the axis. The classifier
  axis SHALL include every member of `_DOWNSTREAM_PLACEHOLDER_REFUSAL_CLASSIFIERS`,
  because the structural guard is constitutionally unable to see a refusal
  keyed on that constant hoisted above the `code_recorded` split: the
  reference lands inside the function the mapping already pins as its sole
  consumer, so no spelling of that recurrence changes the mapping.

The coverage obligation is bounded to what these two guards can decide: a
second refusal list introduced as a module-level constant, or as an extra
consumer of an existing one, is caught structurally on any spelling; a
second refusal list consulted inside the downstream recorded-code leg is
caught behaviourally — whether it is a module constant or a function-local
literal — when it turns on a code that lies on the guard's pinned code axis;
a dependency on a code outside that axis is not caught, and widening the
axis is the way to buy more. A refusal list that is neither a module-level constant of this
module nor consulted on that leg — for example a function-local literal on
the raw-manifest or model-package leg, or a list living in another module —
is outside this requirement (an inline literal at the head of
`_remedy_permits_permanent_failure` is caught only incidentally, by the
raw-manifest behavioural tests elsewhere in the suite, and only when it
includes a code those tests exercise; spelled with two other retired codes
it was measured to leave the whole file green). Three further bounds are stated rather than closed. First, the run-time cross-check closes installs under a name the
module body does not bind and rebinds that change a name's observed kind.
Three mechanisms are measured to survive it, and this list is **what
measurement found, not a proof that nothing else survives**. (a) A reflective
rebind of an already-inventoried **name** — constant, function or class alike,
not constants alone — to a value of the same observed kind, the name reaching
the module object only as a string literal so that no syntactic reference
exists to inventory. On the constant leg the constant-value assertions close it, and those name
all eighteen of the module's module-level constants (the thirteen that
carried no value pin before #1649 are pinned since, so a same-kind
reflective rebind or a duplicate assignment of any constant is red). On
the function and class legs an identity pin closes the plain same-kind
rebind: for every inventoried `def` and admitted `class` name the runtime
object's `__module__` SHALL equal the module's name and its `__qualname__`
SHALL equal the inventoried name, which reds a wrapper `def` defined
outside the module body, a `functools.partial`, and a subclass swap of the
admitted class. The identity pin is itself bounded by identity forgery,
and the bound is deliberate: `functools.wraps`, `functools.lru_cache` and
(since Python 3.10) `staticmethod` copy both attributes onto the wrapper,
so a rebind that carries the original's identity attributes still passes
— that is the same property that keeps decorating an existing helper from
false-redding, and the two cannot be separated by attribute comparison. (b) An install onto an
**import-bound** name, exempt from the kind clause for the reason stated
above. (c) An install under a name shaped like a **dunder**, which the first
clause's dunder filter removes from consideration before the comparison
runs; that filter is itself required, because the module object carries
interpreter-owned dunders no source inventory binds. By contrast the `global`
spelling of a constant rebind IS caught, because its assignment target is a
syntactic reference and therefore changes the constant's consumer set.
The function clause pins **callability** rather than `FunctionType`
deliberately: pinning `FunctionType` reds on an ordinary `functools.lru_cache`
decoration of an existing helper, which has been measured. The trade is real
and is also measured — a `def` rebound to a `functools.partial`, a
`staticmethod`, or an instance of a callable class defined outside the module
body goes from caught to uncaught — but no refusal list is itself callable, so
no kill this change demonstrates is lost. Second, the accept-set's catch-all
refuses any statement form the language grows next, but it cannot refuse a
form the interpreter rejects before parsing completes. Third, the
behavioural guard's two axes are bounded scales, not proofs: the code axis
carries three of the retired blacklist's five codes and deliberately leaves
`OUT_OF_MEMORY` and `POLICY_BLOCKED` — still live permanence codes in
`_REMEDY_NON_CAUSAL_CODES` — off it, so a code-keyed recurrence on either
of those two is not caught; and the classifier matrix's distinguishable
signals for a new refusal are set by its axis width (five per axis), not by
its cell count, so adding cells buys nothing. Neither axis is widened
without a real recurrence, because widening charges every legitimate change
for a hypothetical one. Source-text literal comparison against
production source SHALL NOT be used to discharge this obligation: the
retired guard's scan admitted a re-added blacklist written on one line, at a
different indent, under a different name, or reordered so that neither
pinned adjacent pair survived.

The `code_recorded=False` domain is explicitly excluded from the
constant-verdict assertion: that branch's classifier refusal list is its
legitimate single source, preserved verbatim under the placeholder ruling.

The structural guard's friction is deliberate and SHALL be treated as part
of the contract rather than as a defect: a legitimate addition or rename of
a module-level constant also fails the guard, once, until the pinned
expected mapping is updated in the same change — and so does a legitimate
rename of a **consuming function**, since the mapping's values are function
names. A guard that stayed green for legitimate additions could not fail for
a renamed refusal list either — they are structurally the same event.

#### Scenario: a re-added refusal list fails the suite regardless of spelling

- **WHEN** a second permanent-code refusal list is added to
  `scheduler_state_failure.py` as a module-level constant — on one line, at
  any indent, in any element order, under any name, as a plain or annotated
  assignment — and is consulted by any function
- **THEN** the structural guard fails, because the constant-to-consumer
  mapping no longer equals the pinned mapping
- **AND** when the list is instead introduced through a statement form
  outside the accept-set — measured examples: a tuple-unpacking target, an
  assignment nested in a conditional, loop, `with`, `try` or `match` body, an
  augmented assignment, an attribute of a class other than the one allowed by
  name, and on Python 3.12+ a PEP 695 `type` alias — the guard fails by
  refusing that form, not by a mapping difference; each of those forms leaves
  the mapping byte-identical, so silently passing over them would admit the
  recurrence
- **AND** when the list is installed at run time under a name the module body
  does not bind — the measured example being a `global` assignment executed by
  a module-level call — the guard fails on the source-versus-module
  cross-check, which is the only one of the three mechanisms that can see it:
  the syntactic subject neither inventories such a name nor refuses it, and
  consuming it changes no consumer set
- **AND** when the run-time install instead rebinds a name the module body
  already binds as a function or a class, the same cross-check fails on that
  name's kind, since the inventoried `def` no longer resolves to a function
  on the imported module object

#### Scenario: an existing refusal list gaining a second consumer fails the suite

- **WHEN** an existing remedy refusal constant is consulted by a second
  function in addition to the shared judgement
- **THEN** the structural guard fails on that constant's consumer set, which
  is the acceptance line's actual invariant — one consulted judgement source,
  not one list

#### Scenario: a code-keyed second refusal on the downstream leg fails the suite

- **WHEN** the downstream recorded-code leg's verdict is made to depend on a
  failure code that lies on the guard's pinned code axis — which includes at
  minimum three of the five codes the retired downstream blacklist carried —
  by any construct, including a function-local literal set and either
  spelling of the code key the leg could read
- **THEN** the behavioural guard fails, because the verdict is no longer
  constant across that axis for fixed `permanent` and `limit_exhausted`
- **AND** a dependency introduced on a code outside the pinned axis is
  outside this scenario: the axis bounds what the guard can decide, and
  widening it is the way to buy more

#### Scenario: a classifier-keyed second refusal on the downstream leg fails the suite

- **WHEN** the downstream recorded-code leg's verdict is made to depend on
  the failure classifier — the measured example being the
  `code_recorded=False` leg's own placeholder refusal list hoisted above the
  split, which is the shape an ordinary "check the classifier once at the
  top" simplification produces
- **THEN** the behavioural guard fails on the classifier axis, because the
  verdict is no longer constant across it for fixed `permanent` and
  `limit_exhausted`
- **AND** the structural guard does not fail and cannot be made to: the
  recurrence references a constant the pinned mapping already attributes to
  that same function, so the mapping stays byte-identical on every spelling —
  which is why the classifier axis, not a structural refinement, is the only
  oracle available for this shape

#### Scenario: reformatting production source keeps the suite green

- **WHEN** `scheduler_state_failure.py` is reformatted without semantic
  change
- **THEN** both guards stay green, so neither a false red nor a false green
  can be produced by a line-wrapping or indentation change alone

#### Scenario: a same-kind reflective rebind of a judging function or the admitted class fails the suite

- **WHEN** `_remedy_permits_permanent_failure` — or any other inventoried
  `def` — is rebound at run time through a string-named install
  (`setattr(sys.modules[__name__], "<name>", ...)` or the `globals()[...]`
  spelling) to a callable defined outside the module body that does not carry
  the original's `__module__` and `__qualname__`, or the admitted class
  `_ForcingSidecarProvenance` is replaced by a subclass
- **THEN** the identity pin fails on that name while the mapping comparison,
  the stray-name clause and the kind clause are unchanged
- **AND** a rebind that copies the original's identity attributes
  (`functools.wraps`, `functools.lru_cache`, `staticmethod`) is outside this
  scenario and is the identity pin's declared bound; decorating an existing
  helper with `functools.lru_cache` stays green

#### Scenario: a value change or duplicate assignment of any module-level constant fails the suite

- **WHEN** any of the module's eighteen module-level constants is assigned a
  second time later in the module body with a different value, or its literal
  value is changed, or it is reflectively rebound to a same-kind value
- **THEN** that constant's value assertion fails
- **AND** the friction is the contract: a legitimate value change updates one
  assertion in the same change

### Requirement: The repaired-stage-evidence predicate's admitting shapes MUST have regression coverage

Both admitting arms of `_pipeline_job_is_repaired_stage_evidence`, and the absence of both fields, SHALL be pinned by direct predicate coverage on both module copies.

The two arms are a `repair_status` of `repaired` and an `active_blocker` that
is exactly `False`; the two copies carrying the predicate verbatim are
`scheduler_state_rows` and `chain_source_cycle`.

The `active_blocker` arm's coverage SHALL include a row carrying
`active_blocker: False` and **no** `repair_status` (a shape neither of the
two annotating writers emits as of this change — `chain_repository_state`
and `chain_source_cycle` each set the two fields in one payload — so the
arm's discriminating domain is rows read back from persisted state; the
marker write face separately lacks both target keys, tracked as #1482, and a
future writer emitting only one of them would move this shape into the
in-repository domain without invalidating the coverage), and a row carrying
neither field. Together these two rows refuse
both a deletion of the arm and a widening of it to a truthy test: the
truthy form would admit an ordinary failure row that merely lacks the field,
silently converting live failures into repaired ones.

For the `scheduler_state_rows` copy, the coverage SHALL also assert the
downstream `_job_row_is_live_failure` verdict for the same rows, since that
predicate is where the admission decides whether a failed row remains a
repair target.

#### Scenario: deleting the active_blocker arm fails the suite

- **WHEN** the `active_blocker is False` arm is removed from either copy of
  the predicate
- **THEN** the row carrying `active_blocker: False` with no `repair_status`
  fails, on the copy that was changed

#### Scenario: widening the active_blocker arm to a truthy test fails the suite

- **WHEN** the arm is rewritten as a truthy test of the field
- **THEN** the row carrying neither field fails, because a missing field
  would then be read as repaired evidence

### Requirement: Released identity-blocked reservation rows SHALL be recoverable through an operator-gated path and SHALL announce themselves

A released identity-blocked reservation row SHALL be recoverable by an operator and SHALL NOT be a silent terminal.
The shape this requirement governs is `status == "reservation_lost"`,
`reconciliation_decision == "identity_mismatch_released"`, `slurm_job_id` null,
`matched_slurm_job_id` null, on a current-contract cohort master.

**Recovery is a marker, not a row.** The operator-gated recovery API SHALL record
a durable operator-recovery attestation **on the released row itself** and SHALL
NOT pre-materialize the successor pipeline-job row. Writing the successor eagerly
is forbidden because it occupies the very `job_id` and idempotency key that the
ordinary retry path would mint, and the ordinary path refuses to submit a row it
did not itself reserve — the recovery would consume the only submittable identity
and leave it inert. The recovery's only durable output SHALL be an input the
ordinary submission path already consumes.

**Liveness.** After the attestation is recorded, an ordinary scheduler pass SHALL
reach an actual submission for that cohort: the stage SHALL mint the next
`_retry_<n>` identity through the existing retry-identity derivation, and the
reservation for that identity SHALL be newly created rather than refused as
already in flight. The recovered attempt SHALL participate in ordinary candidate
selection exactly as any other retry attempt does — it SHALL NOT carry the
released row's member set forward, because the ordinary retry convention is to
build each attempt's reservation from the then-current cohort, and a stale member
set would silently re-run a superseded basin manifest.

**Attestation is required and is not a proof.** The attestation SHALL be settable
only by an explicit operator action, **and that action SHALL exist as a supported
operator entry point** — a human SHALL be able to discover a row in this shape and
act on it without source access or an interactive interpreter. A recovery
mechanism with no invocation surface does not satisfy this requirement: it is
indistinguishable, for the operator the requirement exists for, from the silent
terminal it replaces. The entry point SHALL cover both halves — discovery (which
rows are in this shape, and the values needed to act on them) and the action —
because an operator who cannot obtain the action's required inputs is stopped one
step earlier and no better off. A refusal SHALL name which precondition failed,
and SHALL be write-free. Repeating the action SHALL be idempotent. The entry point
SHALL be a command-line surface with **no automatic caller and no HTTP route** —
the node this runs on is db-free compute and the operator is on a shell there.
Its help text SHALL state, at the point of use, that no Slurm-side liveness or
absence check is performed and that invoking it is an attestation, not a proof:
the one place a human is guaranteed to read this is where they are about to act. The recovery API SHALL NOT perform any
Slurm-side liveness or absence check, and SHALL NOT be described as one: on a
cluster whose accounting does not store job comments, absence is not provable.
Invoking it places that judgement with the operator rather than with the machine.
Recording the attestation twice on the same row SHALL be idempotent.

**The lower-level predicates accept exactly two absence decisions; the
released-row disjunct is additive.** The reconcile-verified retry predicate SHALL
retain all of its non-decision gates — the accepted or ambiguous submit outcome,
the exact-comment source, the null matched Slurm job id, and the valid cohort
identity — and SHALL accept exactly two legitimate absence decisions:
`absence_retry_permitted` and `operator_verified_absence`. The file-journal
reservation reclaim predicate SHALL likewise retain all of its non-decision gates
— current-master/idempotency match, unbound, null reason class and null matched
job id, exact expected attempt and anchor, and immutable cohort identity — and
SHALL accept exactly the same two absence decisions. `absence_retry_permitted`
retains its existing byte-for-byte meaning and automatic behavior.
`operator_verified_absence` is the only second legitimate decision member and can
be authored only by the dedicated typed operator-demotion path. The released-row
geometry this requirement governs (`identity_mismatch_released` plus the
`operator_recovery_attested_at` attestation field) remains an additive, separate
disjunct at the consuming call site — neither `identity_mismatch_released` nor the
attestation field may enter, widen, weaken, or reorder either lower-level
predicate. No automatic path SHALL be able to set the attestation or reach the
recovery API.

**Signal.** The release write point SHALL emit, exactly once per release, a
queryable operator-visible record carrying the searchable token
`IDENTITY_RELEASED_RESERVATION_NEEDS_OPERATOR`, naming the job id, the cohort
digest, and the `identity_blocked_streak`. The record SHALL be emitted for a
released row regardless of which prior state it arrived in — a fresh reservation
or one re-seeded through reservation reclaim. Freezing the row without such a
record is not permitted, because the row is otherwise indistinguishable from an
ordinary in-flight reservation until a human happens to read the journal.

**The signal SHALL NOT be able to fail the release.** The release write is
durable and has no rollback, and the release path is never re-entered for an
already-released row, so a raising emission would leave the row permanently
released with no record — reproducing the very silent terminal this requirement
exists to end. The emission SHALL therefore be best-effort with respect to the
release: a failure SHALL NOT propagate out of the release call, and SHALL NOT
abort the enclosing reconcile pass. **The fallback SHALL NOT be silent**: when
the primary emission fails, the failure itself SHALL leave a durable, queryable
trace through whatever channel remains available, and only if that too fails may
it degrade to a log — never to nothing, and never to a raise. A refusal that
makes no release write SHALL remain write-free and signal-free.

#### Scenario: an ordinary pass submits after operator recovery

- **WHEN** an operator records the recovery attestation on a released
  identity-blocked reservation row, and an ordinary scheduler pass then runs the
  forecast stage for that cycle
- **THEN** the pass SHALL mint the next `_retry_<n>` identity for the stage
- **AND** the reservation for that identity SHALL be newly created, not refused
  as already in flight
- **AND** the pass SHALL reach the stage's submission call rather than skipping
  it as a duplicate submission

#### Scenario: recovery writes no successor row

- **WHEN** the recovery API is invoked on a released identity-blocked
  reservation row
- **THEN** no pipeline-job row SHALL be created by that call
- **AND** the `_retry_<n>` identity that the ordinary path would mint SHALL
  remain unoccupied

#### Scenario: recovery refuses shapes it does not own

- **WHEN** the recovery API is invoked on a row whose
  `reconciliation_decision` is not `identity_mismatch_released`, or whose
  `slurm_job_id` or `matched_slurm_job_id` is bound, or which is not a
  current-contract cohort master
- **THEN** the call SHALL be refused and no attestation SHALL be recorded

#### Scenario: repeated attestation is idempotent

- **WHEN** the recovery API is invoked twice on the same released row
- **THEN** the second call SHALL leave the row in the same state as the first
- **AND** the cohort SHALL still yield at most one recovered attempt, because the
  ordinary reservation path's own conflict gate owns that exclusion

#### Scenario: without the attestation nothing changes

- **WHEN** an ordinary scheduler pass runs the forecast stage for a released
  identity-blocked reservation row that carries no operator attestation
- **THEN** the stage SHALL behave exactly as it does today, and no submission
  SHALL occur

#### Scenario: automatic classification is unchanged by the recovery path

- **WHEN** automatic retry classification evaluates a released identity-blocked
  reservation row, before or after the recovery API exists
- **THEN** `should_auto_retry` SHALL be false and the row's `error_code` SHALL be
  null

#### Scenario: an operator can discover and act without source access

- **WHEN** a row enters the released identity-blocked shape and an operator goes
  looking for it through supported tooling
- **THEN** the operator SHALL be able to enumerate rows in that shape together
  with the values the recovery action requires
- **AND** SHALL be able to perform the attestation through the same supported
  tooling, with no interactive interpreter and no access to the source tree
- **AND** a refused attempt SHALL name the precondition that failed and SHALL
  write nothing
- **AND** after the attestation, an ordinary scheduler pass SHALL reach a real
  submission for that cohort — the operator-facing path SHALL be pinned end to
  end, not only the method behind it

#### Scenario: a failing signal does not undo or hide the release

- **WHEN** the operator-visible record cannot be written after the release write
  has already landed durably — whether the failure is a journal error or a
  filesystem/OS error
- **THEN** the release call SHALL NOT raise and the reconcile pass SHALL NOT be
  aborted
- **AND** the row SHALL remain durably released
- **AND** a durable trace of the emission failure SHALL exist, so the released
  row is not left indistinguishable from one that signalled correctly

#### Scenario: the release announces the terminal from either prior state

- **WHEN** an identity-blocked reservation is released after a fresh
  reservation, and separately when it is released after the reservation was
  re-seeded through reclaim
- **THEN** each release SHALL emit exactly one operator-visible record carrying
  the token `IDENTITY_RELEASED_RESERVATION_NEEDS_OPERATOR` and naming the job id,
  cohort digest, and `identity_blocked_streak`

### Requirement: Operator-verified absence is a distinct reclaimable file-journal decision

The file-journal reclaim predicate and the forecast-cycle reconcile-verified retry shortcut SHALL widen only their accepted decision membership to exactly two absence decisions, `absence_retry_permitted` and `operator_verified_absence`. The cycle retry door SHALL retain its existing composition: the caller requires an unbound `reservation_lost` row, while the shortcut requires an accepted or ambiguous outcome, exact-comment source, null matched job id, and valid cohort identity; existing marker-free automatic-absence rows satisfying that legacy contract SHALL remain compatible. The file-journal reclaim CAS SHALL additionally retain its current-master/idempotency match, unbound, null-reason/null-match, exact expected attempt and anchor, and immutable cohort-identity predicates. `operator_verified_absence` SHALL be an accepted accounting decision but SHALL NOT enter the generic versioned-transition whitelist, the manual-retry source-status set, or the identity-streak decision set. `identity_mismatch_released` and every other non-absence `reservation_lost` sub-shape SHALL remain non-reclaimable. A successful current-master reclaim SHALL derive the new attempt solely from durable state, increment it exactly once, and capture a fresh anchor under the lock rather than accepting either value from the lock-external request.

#### Scenario: Operator-demoted cohort follows the existing reclaim and submit path

- **WHEN** the typed operator transition has durably produced an unbound `reservation_lost/operator_verified_absence` master with a null reason class and intact cohort identity
- **THEN** the cycle retry shortcut treats the forecast stage as retryable, reservation reclaim succeeds, the next attempt number is one greater, the new attempt anchor is lock-owned, and the existing submission path can submit the cohort once

#### Scenario: Automatic absence reclaim remains unchanged

- **WHEN** a current master has the existing `reservation_lost/absence_retry_permitted` shape, or the cycle shortcut receives a marker-free automatic-absence row satisfying its pre-existing status, binding, accounting, and cohort-identity checks
- **THEN** lower-level automatic reclaim keeps its existing attempt, anchor, and identity derivation; automatic public cycles keep their retry-suffixed replacement identity, while only operator-demoted recovery reuses the old master's job id and idempotency key

#### Scenario: Identity release remains a spent non-reclaimable key

- **WHEN** a master has `reservation_lost/identity_mismatch_released` or any other non-absence decision
- **THEN** both the cycle retry shortcut and file-journal reclaim reject it, so the new operator token does not broaden the identity-release path

#### Scenario: Generic transition cannot forge operator authority

- **WHEN** a caller attempts to write `operator_verified_absence` through the generic versioned accepted-submit transition
- **THEN** the transition is rejected by the typed-authority gate and no journal evidence is changed

#### Scenario: Reclaim still rejects stale attempt identity

- **WHEN** an operator-demoted row is presented to reclaim with a stale attempt, stale anchor, mismatched immutable cohort identity, bound Slurm job id, non-null reason class, or matched job id
- **THEN** reclaim returns no reservation and writes nothing

### Requirement: Candidate-aware attempt reads SHALL apply one authority domain to rows and carried floors

When a scheduler decision has candidate identity and reads a canonical stage attempt from a raw cycle-wide candidate-state projection, the system SHALL apply the same candidate-authority predicate to both the in-window `pipeline_jobs` row scan and the carried `stage_retry_attempt_floors` contributors before spending the candidate's retry budget. A bare source-cycle run row authoritative for all candidates in that cycle SHALL remain eligible, while a suffixed execution-cohort row or foreign-model row that proves no candidate authority SHALL contribute neither its row attempt nor its carried floor. The scoped read SHALL be copy-on-read and SHALL NOT mutate the raw projected state. Candidate-agnostic consumers and the flat top-level `retry_count` channel remain unchanged.

#### Scenario: In-window execution cohort does not spend candidate budget

- **WHEN** a strict-warm-start terminal mismatch is evaluated with an in-window model-less canonical-stage row whose suffixed execution-cohort run id carries an attempt at or above the retry limit but proves no authority for the candidate
- **THEN** that row contributes no attempt, the decision remains `retry_strict_warm_start_terminal_init_state_mismatch`, and the caller's raw state is unchanged

#### Scenario: Bare cycle and candidate-owned attempts still bind

- **WHEN** the same budget reads either a bare `cycle_<source>_<stamp>` stage row authoritative for the cycle or a candidate-owned matching-stage row at or above the retry limit
- **THEN** the attempt still binds and the decision remains the existing `blocked_strict_warm_start_init_state_mismatch` shape with reason `strict_warm_start_retry_budget_exhausted`

#### Scenario: Carried and in-window authority cannot diverge

- **WHEN** the same non-authoritative contributor appears inside the row window in one projection and outside it as a carried floor source in another otherwise-equivalent projection
- **THEN** both projections produce the same candidate-scoped attempt and decision, with neither path charging the contributor

### Requirement: Top-level source-cycle download blockers SHALL bind to blocker-row identity

A shared-cycle aggregate's top-level source-cycle download failure SHALL be recognized and restored only when a concrete unrepaired download blocker row matches the candidate's expected source and cycle through the existing source-cycle identity predicate. The candidate state's top-level `run_id` SHALL NOT be treated as the blocker row's identity. When no matching blocker row is available, or the available row names another source or cycle, the top-level blocker SHALL fail closed and SHALL NOT be restored.

#### Scenario: Real projected blocker reaches the restore branch and narrows carried attempts

- **WHEN** `candidate_state_from_rows` projects an active source-cycle download failure into top-level failure fields while retaining the matching source-cycle blocker row, a non-candidate-authoritative canonical-stage row contributes a carried attempt floor, and candidate identity filtering removes the generic candidate-state source
- **THEN** the blocker predicate is true without replacing the candidate's top-level `run_id`, the restore branch preserves the stable download failure fields, and the shared-cycle aggregate branch keeps the matching blocker evidence while removing the non-authoritative carried floor through its existing narrowing rule

#### Scenario: Foreign blocker row is not restored

- **WHEN** the top-level fields look like a download failure but the concrete blocker row names a different source or cycle, or no blocker row proves the identity
- **THEN** the blocker predicate is false and candidate filtering does not restore those top-level fields

### Requirement: Geometry-B manual retry minting SHALL recover stage from exact marker-floor lineage

When candidate row truncation leaves `_candidate_failed_stage` unresolved but an adopted manual-retry marker targets a row represented by an authoritative `stage_retry_attempt_floor_sources` contributor, only the manual retry gate/evidence lane SHALL recover a canonical stage, and only from an exact target-identifier match between the newest adopted marker and a contributor. The ordinary candidate decision state SHALL retain its existing shared-cycle pipeline-surface strip; a separate manual-retry view built by the same authority filter MAY carry only a minimal lineage capsule (that newest marker plus the one matching canonical stage's already-narrowed floor and sources) across that strip. It SHALL NOT restore the truncated row, any top-level stage/status/retry field, unrelated floors/events, or an older matching marker when the newest adopted marker does not match. A recorded marker `failed_stage`, when present, SHALL agree with the contributor stage after both are interpreted through canonical downstream-stage identity; the floor-source mapping key itself SHALL use the canonical spelling emitted by the projection producer and an alias-spelled or non-canonical hand-shaped key SHALL NOT authorize recovery. Marker target identity consists of event `entity_id` and recorded `previous_job_id` / `failed_job_id`; contributor identity consists of its own `job_id` / `pipeline_job_id` / `entity_id`. Contributor predecessor/reference fields and marker `details.job_id` SHALL NOT authorize recovery. The system SHALL use that canonical stage's carried attempt as `previous_attempt` and mint `new_attempt = previous_attempt + 1`; the manual override SHALL remain allowed regardless of the automatic retry limit. The file-journal manual-repair marker writer SHALL derive its marker attempt as `effective_retry_attempt(target_job_id, target_retry_count) + 1`, so a suffix-only target cannot emit a stale attempt-one claim that overrides the recovered floor. Projection visibility SHALL remain unchanged: the failed row stays outside `pipeline_jobs`, top-level `failed_stage`/`stage`/`restart_stage` stay empty, and `_failed_stage` plus `_candidate_failed_stage` remain unresolved. If lineage is absent, foreign, stale, non-canonical, maps to multiple disagreeing stages, or belongs only to an older marker behind a newer unmatched adopted marker, the manual lane SHALL fail closed rather than guess.

#### Scenario: Geometry B mints the next durable attempt without changing visibility

- **WHEN** the failed `forecast` retry row carrying attempt `N` is outside the row window, terminal-success filler leaves all top-level stage keys empty, and the newest adopted marker exactly targets that floor contributor
- **THEN** the failed row remains outside the projection, `_failed_stage` and `_candidate_failed_stage` still return no stage, the ordinary shared-cycle decision state still strips the pipeline surface, and the dedicated manual-retry decision lane preserves only the exact narrowed lineage needed to report `previous_attempt == N` and `new_attempt == N+1`, preventing reuse of an already-consumed `_retry_1` identity

#### Scenario: Producer-shaped marker uses the durable suffix attempt

- **WHEN** the target failed job records attempt `N` only in its trailing `_retry_N` identity suffix while its persisted `retry_count` is zero
- **THEN** the manual-repair marker writer records attempt `N+1` through `effective_retry_attempt` and does not emit an attempt-one claim

#### Scenario: Ordinary shared-cycle consumers stay stripped

- **WHEN** the same geometry is evaluated outside the manual retry gate/evidence lane
- **THEN** the ordinary candidate decision state carries no stage-attempt floors or model-less manual marker, preserving the existing #1179 E13b behavior for failure-policy and other consumers

#### Scenario: Newest unmatched marker does not fall through

- **WHEN** the newest adopted marker has no exact authoritative contributor match while an older adopted marker does match
- **THEN** no manual lineage capsule is carried and the older marker SHALL NOT authorize stage recovery

#### Scenario: Legacy marker can use exact contributor lineage

- **WHEN** an adopted legacy marker lacks recorded `failed_stage` but its exact `entity_id` or recorded previous job id matches a unique canonical-stage floor contributor
- **THEN** the contributor's canonical stage is recovered without parsing stage text from the job id and the mint uses that stage's floor

#### Scenario: Recorded stage aliases agree by canonical identity

- **WHEN** an adopted marker records a valid downstream alias such as `run_shud_forecast`, its exact target matches the producer's canonical `forecast` floor contributor, and no other stage matches
- **THEN** the marker and contributor agree as canonical `forecast`, and manual retry mints from that floor rather than falling back to attempt one

#### Scenario: Ambiguous or foreign lineage does not infer a stage

- **WHEN** an adopted marker has no exact authoritative contributor match, names a foreign or stale contributor, meets an alias-spelled/non-canonical floor-source key, or its target identifiers map to disagreeing canonical stages
- **THEN** no stage is inferred, unrelated floors are not charged, and the pre-change stage-less fallback result is preserved

#### Scenario: Existing manual retry precedence is unchanged

- **WHEN** the candidate failed stage is already nameable or the newest adopted marker explicitly pins a retry attempt
- **THEN** the existing nameable-stage and explicit-marker precedence remains unchanged, including manual override of the automatic retry limit

### Requirement: Db-free committed scheduler decisions survive derived evidence failures

The file-journal scheduler SHALL treat the validated cycle-journal append as the commit point for plain reservation and reclaim writes. A failure before that append SHALL fail closed without a durable reservation transition. After the append succeeds, a direct-job, reconcile-inventory, or latest projection failure SHALL NOT escape as an uncommitted write failure, reverse submit ownership, or make a later pass submit the same attempt. The scheduler SHALL return/replay the committed row, attempt remaining independent projections, and emit bounded non-secret fault evidence that identifies the failed projection without carrying exception text, class, path, arbitrary error/reason values, or secret-derived data. Failure to emit secondary fault evidence SHALL NOT reverse the committed result.

A duplicate-submission skip established by the reservation gate SHALL likewise remain `skipped_duplicate_submission` when its optional pipeline-event emission raises either `OrchestratorError` or `FileOrchestrationJournalError`; expected evidence failure SHALL NOT invoke sbatch. Other exception families and non-reservation writer contracts SHALL remain unchanged.

#### Scenario: Automatic absence reclaim survives a post-append projection fault

- **WHEN** an `absence_retry_permitted` current master is reclaimed through the real automatic forecast-cycle path and one direct-job or reconcile-inventory projection fails after the new attempt's authority append
- **THEN** the committed attempt remains replayable from a fresh repository and the winning pass does not surface `FILE_JOURNAL_WRITE_FAILED`
- **AND** at most one Slurm submission occurs for that attempt, a subsequent public cycle submits none, and neither cycle reports `PIPELINE_ALREADY_ACTIVE` because of the fault
- **AND** one bounded non-secret fault signal identifies the failed projection without exposing the raw exception.

#### Scenario: Plain reservation distinguishes pre-commit from post-commit failure

- **WHEN** a clean plain reservation's authority append succeeds and a derived projection then fails
- **THEN** the caller receives the committed reservation and fresh replay observes the same reservation
- **AND WHEN** the authority append itself fails before commit
- **THEN** the write raises its existing typed error and authority bytes remain unchanged.

#### Scenario: Duplicate skip survives either expected evidence exception

- **WHEN** the reservation gate proves another pass owns an active candidate and duplicate-skip event emission raises `OrchestratorError` or `FileOrchestrationJournalError`
- **THEN** the stage still returns `skipped_duplicate_submission`, preserves its bounded in-memory skip evidence, and performs zero Slurm submissions.

#### Scenario: Normal and sibling reservation contracts remain compatible

- **WHEN** plain reserve, automatic reclaim, operator old-ID reclaim, bind, and duplicate-skip evidence complete without an injected fault
- **THEN** their existing identities, attempt/anchor derivation, statuses, event output, and submit counts remain unchanged
- **AND** PostgreSQL repository behavior and non-reservation file-journal writer failure semantics remain outside this containment change.

### Requirement: Projection-only repaired annotations SHALL remain outside durable manual-repair marker authority

The file-journal manual-repair writer SHALL continue to derive marker target details only from durable pipeline-job rows. Projection-only `repair_status` and `active_blocker` annotations SHALL NOT be recomputed in the marker write path, added implicitly to the closed durable pipeline-row schema, or treated as durable facts. Existing marker gate-contract keys SHALL remain readable when a synthetic or legacy marker explicitly carries them, but the production writer SHALL NOT claim to produce those values.

When a target is already annotated repaired only on a projection copy at marker-write time and neither durable `repaired_stage_evidence` nor `completed_stage_evidence` names that target, the existing row-present/row-absent divergence SHALL be an accepted permanent limitation: the row-present path refuses the pin while a later row-absent record path may conservatively pin the marker attempt. This limitation SHALL remain explicit in the retry contract and paired disclosure tests. No retry decision, marker byte shape, projection winner rule, or legacy marker behavior SHALL change as part of this disposition.

#### Scenario: Durable writer does not persist projection annotations

- **WHEN** `record_manual_repair` selects a durable failed row whose repaired status exists only on a separately constructed candidate-state projection copy
- **THEN** the durable marker does not synthesize `target_repair_status` or `target_active_blocker`, the pipeline-row schema is unchanged, and no second repair authority is created

#### Scenario: Explicit gate-contract keys remain readable

- **WHEN** a synthetic or legacy marker explicitly carries a repaired `target_repair_status` or false `target_active_blocker`
- **THEN** the existing row-absent gate continues to honor that record exactly as before

#### Scenario: Projection-only repaired target keeps the disclosed conservative residue

- **WHEN** the target is repaired only in projection at marker-write time, its durable marker lacks the projection-only keys, and no surviving state-level mapping names it after the row disappears
- **THEN** the paired disclosure contract continues to record row-present refusal and row-absent pin as the accepted conservative over-pin limitation, without claiming production write-face convergence

#### Scenario: Legacy retry behavior is unchanged

- **WHEN** existing durable or legacy manual-retry markers are evaluated without any state-index repair operation
- **THEN** their marker bytes, attempt derivation, row-present and row-absent decisions, and sanitizer behavior remain unchanged

### Requirement: Automatic public-cycle retry identity uses the selected stage snapshot

When an automatic public-cycle retry decision selects a predecessor from a jobs snapshot, the replacement retry identity SHALL be derived from that same snapshot. A later repository read SHALL NOT advance the replacement suffix independently of the selected predecessor's retry decision. Concurrent passes using the same snapshot and retry permission SHALL derive the same replacement identity so that the existing atomic reservation permits at most one gateway submission.

The explicit context retry-attempt precedence, existing stage/prefix/suffix handling and minimum attempt, retry eligibility predicates, operator-demoted recovery's reuse of its current key, and exact-key reservation/reclaim rules SHALL remain unchanged. The implementation SHALL NOT serialize gateway submission or weaken accepted-submit reconciliation evidence to achieve this property.

#### Scenario: Second worker calculates an ID after the first reservation commits

- **WHEN** two public forecast-cycle passes select the same absence-permitted attempt2 snapshot and the second computes its retry ID only after the first reserves attempt3
- **THEN** both derive the same replacement key, only one owns a reservation and enters the gateway, and all cohort projections report attempt3 without an attempt4 submission

#### Scenario: Repeated authoritative absence preserves submit-once across rounds

- **WHEN** an initial ambiguous forecast submission is followed by authoritative absence and two concurrent public passes, then a second absence decision and two more concurrent passes
- **THEN** cumulative forecast gateway calls are2 then3, each round has exactly one reserved-unbound master with clean reconciliation fields, all cohort hydro rows agree with its attempt, and no cancellation is introduced

#### Scenario: Explicit retry and sibling retry doors retain their semantics

- **WHEN** a valid explicit context retry attempt is present, or the caller retries a terminal stage after upstream refresh (the chain carries no raw-manifest download door; raw-manifest repair belongs to scheduler admission)
- **THEN** explicit attempt precedence and existing retry eligibility/suffix rules are preserved, while automatic suffix computation uses the same selected jobs snapshot
- **AND** operator-demoted recovery continues reusing its old master key through the existing reclaim transition

### Requirement: Scheme-anchored URIs containing whitespace SHALL classify whole

The public evidence scalar sanitizer SHALL classify a value that begins with a URI scheme
(`^[A-Za-z][A-Za-z0-9+.-]*://`) as a whole URI placeholder even when it contains whitespace. Values that
merely mention a scheme mid-text SHALL keep token-wise rendering.

#### Scenario: Spaced object-store URI

- **WHEN** a runtime root value is `s3://nhms prod/objects`
- **THEN** it renders `[object-uri]` with no `prod/objects` tail

#### Scenario: Prose mentioning a URI stays tokenised

- **WHEN** a value is `see s3://x for details`
- **THEN** it renders `see [object-uri] for details`

### Requirement: Strict warm-start manifest upgrade preserves pre-forecast resumes

Strict warm-start manifest reconciliation SHALL preserve an existing ordinary retry whose canonical restart stage is recognized before forecast, including convert and forcing. It SHALL retain the decision's original evidence and SHALL NOT manufacture a forecast retry merely because no forecast manifest exists yet. Stage normalization and restart_stage/restart_from_stage precedence SHALL follow existing canonical contracts.

#### Scenario: Convert-only candidate still builds forcing

- **WHEN** real candidate state decision returns resume_after_completed_stage at forcing from a succeeded convert cohort and strict warm-start evidence is ready but no forcing or forecast manifest exists
- **THEN** manifest reconciliation retains the forcing retry and the witness guard does not misclassify it as a forecast retry missing forcing
- **AND** the normal chain can submit its required forcing stage without fabricated witness or operator repair marker

#### Scenario: Aliases and precedence preserve recognized pre-forecast work

- **WHEN** a retry resolves to convert or forcing through a canonical alias or restart_from_stage fallback
- **THEN** its stage, decision and evidence remain unchanged through strict reconciliation
- **AND** a conflicting nonempty restart_stage follows existing precedence rather than the fallback

#### Scenario: Unknown stage gains no bypass

- **WHEN** restart stage is missing or not a recognized canonical pre-forecast stage
- **THEN** the new phase boundary grants no pre-forecast exemption and existing strict behavior remains intact

### Requirement: Forecast and later strict protections survive the phase boundary

Retries at forecast and later SHALL retain existing strict manifest reconciliation and per-model forcing witness enforcement. Terminal, quarantine, successor-state and explicitly authorized missing-forcing repair semantics SHALL remain unchanged.

#### Scenario: Late-stage mismatch still requires a protected forecast rerun

- **WHEN** a forecast, parse, state_save_qc, publish or copyback retry lacks a matching strict warm-start run manifest
- **THEN** existing strict forecast rerun behavior remains
- **AND** missing model-specific forcing still returns the stable FORCING_VERSION_ROW_ABSENT or missing-forcing blocker

#### Scenario: Matching manifest and specialized retry lanes retain behavior

- **WHEN** a late-stage manifest matches strict lineage, or an existing terminal/quarantine/successor/authorized-repair exception applies
- **THEN** existing action, reason, restart stage, retry-budget and force-resubmit semantics remain intact

### Requirement: Cycle-stage retry minting SHALL derive from the budgeted stage attempt across run_id prefixes

Every scheduler retry decision whose budget reads the `forecast` stage-scoped attempt — the strict warm-start terminal mismatch retry and the ordinary failure retry (`retry_failed_candidate` and the strict-lane escalation built from it) when the failed stage is `forecast` — SHALL carry that attempt to the chain as an explicit `retry_attempt_floor` in its decision evidence. Cohort-shared cycle stages (`convert`, `forcing`) carry no floor. When the chain mints a retry job id for a cycle stage, the attempt suffix SHALL be at least one greater than the stage-scoped retry attempt the scheduler's budget read has charged for that candidate. That budget attempt is derived from all candidate-authoritative rows regardless of their `run_id` prefix. The suffix SHALL also be at least the next attempt of the same prefix's own history. When the chosen id is already present in the journal, the minter SHALL keep advancing to the next free suffix instead of reusing or pinning the occupied id. The budget floor SHALL be carried explicitly to the minter and SHALL NOT be conveyed through the chain context's pinned retry attempt. A `run_id` prefix change — single-model `..._full_<model>` to `..._forecast_<model>`, or a cohort digest change — SHALL therefore not reset the charged attempt, and the budget SHALL demote the candidate on the pass where its cumulative attempt reaches the retry limit. A candidate that has never retried therefore mints `_retry_1` rather than the bare id on its first budgeted retry. When one cohort master carries members with different floors, the master id SHALL be minted above the largest member floor, and the master SHALL record each floored member's floor (`retry_attempt_floors`) at reservation, first-write frozen. Each member's per-model reconciled row SHALL then record its own charged attempt: `min(master effective attempt, own base + (master effective attempt - (largest recorded floor + 1)))`, where the own base is `own floor + 1` for a member with a recorded floor. A member without a recorded floor (a forecast restart that carries no budget floor, such as a manifest-missing or quarantine rerun, which may already have forecast history) SHALL be charged the shared attempt, fail-closed. A nested retry master of a partially failed cohort array, whose active members were narrowed to the failed subset, SHALL record the floors of the master it retries, so the charge base stays the one its id was minted from. For a floored member, the added difference carries every further attempt the master itself consumed (an inline retry of the same call, or an occupied id skipped forward), so a member's charge still advances with each of its submissions. When the master's effective attempt is not greater than the largest recorded floor (an id reused without the floored minter), every member SHALL record the master's effective attempt. A master whose recorded floors are absent or empty (legacy rows, or a cohort whose members carry no floor) SHALL keep the shared charge, every member recording the master's effective attempt; a one-member cohort therefore always records the master's effective attempt, as before. No member is ever charged more than the shared attempt, and the budget still reads the maximum over all of a candidate's authoritative rows, so a lower reconciled charge never forgets an attempt already charged under another row.

#### Scenario: A prefix switch does not reset the minted attempt
- **GIVEN** a candidate that has spent stage-scoped attempt M under the `..._full_<model>` run_id prefix
- **WHEN** a strict warm-start retry is minted under the `..._forecast_<model>` prefix through the public cycle orchestration entry
- **THEN** the minted retry suffix is greater than M
- **AND** the budget emits `blocked_strict_warm_start_init_state_mismatch` on the pass where the cumulative attempt reaches the retry limit, with no further forecast submission

#### Scenario: An occupied id keeps the minter advancing
- **WHEN** the floor-derived retry id already exists as a terminal journal row
- **THEN** the minter selects the next free suffix and the stage is not wedged

#### Scenario: Mixed-floor cohort members are charged their own floor
- **GIVEN** a cohort with member A at floor 0 and member B at floor 2, retry limit 3
- **WHEN** one cohort retry is submitted
- **THEN** the master suffix exceeds both floors, A's next stage-scoped attempt is 1 and B's is 3, so A keeps its remaining budget and B reaches the limit

#### Scenario: A low-floor member is not blocked by a high-floor member
- **GIVEN** retry limit 2, member A at floor 0 and member B at floor 1
- **WHEN** the cohort retry `..._forecast_retry_2` is submitted and reconciled
- **THEN** A's reconciled `retry_count` is 1 and its next decision is a retry, and B's is 2 and its next decision is blocked

#### Scenario: An inline retry of a mixed-floor cohort still advances every member

- **GIVEN** a cohort with member A at floor 0 and member B at floor 1
- **WHEN** `..._forecast_retry_2` fails and the same call mints and submits `..._forecast_retry_3`
- **THEN** after reconcile A's charged attempt is 2 and B's is 3, and no member's total submissions exceed the retry limit

#### Scenario: A partial nested retry keeps the low-floor member's own charge

- **GIVEN** scheduler retry limit 3, an inline retry budget that permits one more submission in the same call, member A at floor 0 and member B at floor 2, and the cohort retry `..._forecast_retry_3`
- **WHEN** only A's task fails and the same call retries the failed subset as `..._forecast_retry_4`
- **THEN** A's charged attempt is 2 (not 4) and its next decision is a retry

#### Scenario: A member without a recorded floor keeps the shared charge

- **GIVEN** a cohort whose master records a floor for member Y only, and member X joins as a forecast restart without a floor
- **WHEN** the master is reconciled
- **THEN** X's reconciled `retry_count` equals the master's effective attempt

#### Scenario: A one-member cohort keeps the master's attempt

- **WHEN** a single-model forecast master (a one-member cohort) is reconciled after an occupied id was skipped forward
- **THEN** the member's reconciled `retry_count` equals the master's effective attempt, identical to the pre-change behavior

#### Scenario: Mixed-floor cohort members are charged the shared attempt
- **GIVEN** a cohort master with member A at floor 0 and member B at floor 2 whose `retry_attempt_floors` is absent or empty (a legacy row)
- **WHEN** it is reconciled
- **THEN** both members' reconciled `retry_count` equals the master's effective attempt, identical to the pre-change behavior, so no member exceeds the retry limit

#### Scenario: An ordinary failure retry does not reset across a prefix switch
- **WHEN** `retry_failed_candidate` retries a candidate whose run_id prefix changed since its earlier attempts
- **THEN** the minted suffix exceeds the attempt already charged and total submissions do not exceed the retry limit

#### Scenario: Cohort digest changes do not escape the budget
- **WHEN** a cohort's membership changes between passes so its `..._forecast_cohort_<digest>` run_id changes
- **THEN** the per-model stage-scoped attempt still advances with each submitted retry and the budget still demotes the candidate at the retry limit

### Requirement: A held reservation SHALL block the candidate-state retry decision

The DB-free candidate-state decision SHALL return `skip` with reason `active_duplicate_pipeline` whenever any pipeline row present in the candidate's provider-filtered state is a held reservation, whatever the row's stage and whatever its cohort membership annotation (`member`, `unwitnessed`, or `incomplete`). Attribution SHALL NOT be restricted to the stages that the cohort-member attribution gate recognizes. A held reservation is a row whose status is `reserved` and which has no real Slurm binding. The block SHALL be evaluated before any hydro-placeholder supersession, completed-upstream-stage resume, terminal-success, failure-policy, or manual-retry branch. It SHALL apply regardless of the reservation's reconcile reason class, because an ambiguous submit may already have been accepted by Slurm, and resubmitting it would run the same runs twice in the same run directories. The decision evidence SHALL carry `decision: skip_active`, `active_status: reserved`, and the held rows. Rows excluded from the candidate by recorded cohort membership (`non_member`) SHALL NOT block. Once restart reconcile binds the row or releases it, the block SHALL no longer apply and the pre-existing decisions SHALL be unchanged.

#### Scenario: Ambiguous forecast submit held while forcing already succeeded
- **WHEN** a candidate's forcing stage succeeded, its forecast cohort row is `reserved` with `submit_outcome` `submit_result_ambiguous` and no Slurm id, its hydro run is `created`, and the cycle carries no failure rows
- **THEN** the decision SHALL be `skip` / `active_duplicate_pipeline` with `active_status` `reserved`
- **AND** the decision SHALL NOT be `retry_after_completed_stage`

#### Scenario: Held state_save_qc reservation
- **WHEN** a candidate's forecast stage succeeded and its state_save_qc cohort row is `reserved` with an ambiguous submit and no Slurm id
- **THEN** the decision SHALL be `skip` / `active_duplicate_pipeline`
- **AND** the decision SHALL NOT be `resume_after_completed_stage`

#### Scenario: Unwitnessed or incomplete membership still blocks
- **WHEN** the held reserved row's cohort membership annotation is `unwitnessed` or `incomplete`
- **THEN** the decision SHALL be `skip` / `active_duplicate_pipeline`

#### Scenario: Reconcile reason class does not matter
- **WHEN** the held row's reconcile outcome is transient `query_unavailable`, `comment_accounting_unproven`, or `ambiguous_fallback_match`
- **THEN** the decision SHALL be `skip` / `active_duplicate_pipeline`

#### Scenario: A manual retry marker does not override a held reservation
- **WHEN** a manual-retry marker targets a candidate that still has a held reservation
- **THEN** the decision SHALL be `skip` / `active_duplicate_pipeline`

#### Scenario: Sibling cohort reservations do not block
- **WHEN** the only reserved row in the cycle belongs to a sibling cohort whose recorded membership excludes the candidate
- **THEN** the decision SHALL be unchanged from the behavior without that row

#### Scenario: Bound or released reservations resume normal decisions
- **WHEN** restart reconcile binds the held row and its inflight projection is `succeeded`
- **THEN** the candidate SHALL resume after the completed stage as before
- **WHEN** the held row is released to `reservation_lost`
- **THEN** the decision SHALL equal the pre-change decision for that released row

### Requirement: Surviving retry-lane consumers of a read-blocked journal row SHALL refuse, never answer about the work

The file journal's query entrypoints synthesise one row for a refused read, marked by `file_journal.status == "blocked"` and carrying the fault's `reason` and `field`. That row SHALL remain PRESENT and non-terminal so the duplicate-submission and active-cycle guards keep refusing, and its shape — field set, `job_id` defaults, marker keys, reason token, status literal — SHALL NOT change.

Two retry-lane consumers SHALL identify that row by the `file_journal.status == "blocked"` marker — never by comparing `job_id`, and never by the status literal where the marker is available — and SHALL refuse with the lane's stable classified error carrying the journal's `reason` and `field`. Neither of them SHALL translate the row into a claim about the run or the job — neither "this run has nothing to retry", nor a retry/permanent-failure classification, nor an identity fault.

The two are: the manual-retry source selector (shared by the manual-repair marker lane of the compute role, `FileJournalRetryService.record_manual_repair`) and the chain stage-result retry classifier, the latter refusing with a classified `FILE_JOURNAL_READ_BLOCKED` error rather than by returning no decision. Downstream consumers reached only through those entries keep their existing indirect fail-closed behaviour and are out of scope. A consumer reading a mapping that carries no `file_journal` marker SHALL treat it as a normal row. Operator entrypoints built on the manual-retry source selector SHALL report the refusal as a decidable receipt outcome rather than an uncaught error.

#### Scenario: Manual-retry source selection on an unreadable by-run read

- **WHEN** the by-run pipeline-job read is refused by a typed journal fault while a manual repair is recorded for that run through `record_manual_repair`
- **THEN** the attempt SHALL raise the `RETRY_EVIDENCE_INVALID` family error carrying the run id and the journal `reason`/`field`, SHALL NOT raise `RETRY_NOT_FOUND`, and SHALL write no retry row and no marker event

#### Scenario: The run's durable read is refused inside the same selector

- **WHEN** the selector's durable hydro-run read raises a typed journal fault
- **THEN** the same classified `RETRY_EVIDENCE_INVALID` error SHALL surface instead of an unclassified error escaping the retry lane

#### Scenario: Genuine absence and genuine conflict stay distinguishable

- **WHEN** the same run has no retryable job at all, or has an active job, with no journal fault
- **THEN** the lane SHALL still answer `RETRY_NOT_FOUND` and `RETRY_CONFLICT` respectively, so "nothing to retry", "busy" and "unreadable" remain three distinct answers

#### Scenario: Chain stage-result retry classification on an unreadable by-id read

- **WHEN** a failed stage result's pipeline-job read is refused and the retry service is the file-journal lane
- **THEN** the classifier SHALL raise a classified `FILE_JOURNAL_READ_BLOCKED` error carrying the journal reason, SHALL NOT construct a pipeline job from the row, SHALL NOT call the failed-job handler, and the escaping error's reason SHALL be the journal's own refusal reason rather than a derived identity fault

#### Scenario: Safety does not depend on the blocked row omitting identity

- **WHEN** the same classification path receives a blocked row that carries a real `run_id` and `cycle_id`, as the by-run and by-cycle lanes mint it
- **THEN** no `permanently_failed` status, no replacement retry row and no durable change SHALL be written, and the refusal SHALL still be the classified journal-blocked error

#### Scenario: The operator CLI reports the refusal as a receipt outcome

- **WHEN** the manual-retry operator entrypoint of the compute role previews a run whose by-run read is refused
- **THEN** it SHALL emit a refused decision naming the journal read as the reason, with the journal `reason` and `field`, and SHALL NOT terminate with an uncaught error or a "no retryable failed job" verdict

#### Scenario: The blocked row keeps its load-bearing guards

- **WHEN** the unchanged blocked row reaches the duplicate-submission guard, the active-job predicate or the auto-retry reuse predicate
- **THEN** each SHALL return the same verdict it returns today — conflict, active, and not reusable — and the retry-id allocator SHALL be unreachable for a blocked read because the selector refuses first

### Requirement: Object-store probe lanes survive unexpandable tildes

The object-store probe lane SHALL never let a home-directory-determination failure escape as a bare
RuntimeError: constructing a local object store with an unexpandable tilde root SHALL raise the domain
`ObjectStoreError` from within the constructor's existing error-conversion
boundary — never a bare RuntimeError and never a literal `~…` directory
created on disk — so the unified artifact probe and the sidecar provenance
tier, which already catch `ObjectStoreError`, keep producing their existing
distinguishable fail-closed attributions instead of crashing the scheduling
pass. Expandable and tilde-free roots keep their existing behavior
byte-for-byte.

#### Scenario: unexpandable tilde object-store root converts to the domain error

WHEN a local object store is constructed with an unexpandable tilde root
THEN the constructor raises `ObjectStoreError` (not a bare RuntimeError)
and creates no directory for the literal tilde value

#### Scenario: probe lanes keep their fail-closed attributions under a tilde root

WHEN the configured object-store root is an unexpandable tilde value and a
candidate's artifact probe or forcing-sidecar provenance runs
THEN the unified artifact probe returns the existing probe-error
missing-status attribution and the sidecar tier returns its existing
unreadable attribution — the scheduling pass continues and evidence is
written

#### Scenario: expandable and tilde-free object-store roots keep their behavior

WHEN the object-store root has no tilde or expands normally
THEN constructor behavior is byte-for-byte identical to the pre-change
behavior

### Requirement: File-journal automatic retry attempts preserve durable warm-start lineage without claiming accepted-submit authority

The file-journal retry service SHALL derive every automatic retry attempt from the private durable predecessor row. An automatic retry attempt SHALL preserve that row's bounded `init_state_identities` exactly, SHALL identify the predecessor through `previous_job_id`, and SHALL NOT carry `accepted_submit_contract_version` because a retry attempt is not the authoritative accepted-submit row. Public redaction placeholders such as `[object-uri]`, `[local-path]`, and `[redacted]` MUST NOT be persisted as retry lineage.

#### Scenario: Automatic retry inherits durable predecessor lineage

- **WHEN** `schedule_auto_retry` receives either a full row or a narrow production snapshot for a failed job whose durable row has non-empty `init_state_identities`
- **THEN** the new durable retry payload and journal record SHALL inherit the durable predecessor mapping exactly
- **THEN** a predecessor that genuinely has no mapping SHALL produce `[]` without crashing

#### Scenario: Full-row and narrow-snapshot automatic retry agree

- **WHEN** automatic retry is invoked once with a full durable-row input and once with a narrow production snapshot for equivalent failed jobs whose private durable predecessors carry the same non-empty mapping
- **THEN** both retry attempts SHALL persist the same inherited mapping in their direct payload and corresponding journal record
- **THEN** a predecessor with genuinely empty lineage SHALL still persist `[]`

#### Scenario: Permanent-failure marking retains the existing mapping

- **WHEN** an existing failed row with a non-empty mapping is marked permanently failed
- **THEN** that sibling path SHALL retain its existing mapping

### Requirement: Released reservations are not a manual-retry source and recovery remains the sole attestation writer

`reservation_lost` SHALL remain outside `MANUAL_RETRY_SOURCE_STATUSES`, and the downstream operator-recovery predicate SHALL independently require the released status and exact authority tuple. `operator_recovery_attested_at` SHALL remain authority bound to the exact released source row. The dedicated typed recovery API and the attested source row SHALL remain unchanged.

#### Scenario: Released reservation is not a generic manual-retry source

- **WHEN** manual-retry source selection observes an attested row with `status=reservation_lost` and `reconciliation_decision=identity_mismatch_released`
- **THEN** it SHALL NOT select that row as a manual-retry source, because `reservation_lost` remains outside `MANUAL_RETRY_SOURCE_STATUSES`

#### Scenario: Dedicated recovery remains the sole attestation writer

- **WHEN** `recover_released_identity_blocked_reservation` receives an eligible current-contract released master and exact attempt expectations
- **THEN** it SHALL retain its existing typed behavior and remain the sole writer of `operator_recovery_attested_at`

### Requirement: Public job error messages SHALL render local paths and URIs on pipeline job payloads

The system SHALL render public job error messages through the shared renderer. Job/basin
result payloads returned by pipeline routes (job listings, stage summaries, and the cancel response) SHALL render `error_message` through the shared public
evidence renderer: secrets become `[redacted]`, absolute local paths `[local-path]`, URIs
`[uri]`/`[object-uri]`, while surrounding words are kept. Persisted job rows keep raw text.

#### Scenario: Gateway error with absolute path in a job listing

- **WHEN** a job whose recorded error is `sbatch: error: cannot open /srv/nhms/workspace/run-42/job.sbatch for writing` is returned by a pipeline job listing
- **THEN** `error_message` equals `sbatch: error: cannot open [local-path] for writing` and the body contains no workspace or object-store root

#### Scenario: Persisted job row keeps raw text

- **WHEN** the same job is read back from the store
- **THEN** its persisted `error_message` still contains the raw path

### Requirement: DB-free scheduler retry manifests preserve runtime mode

Scheduler retry submissions for the compute role's DB-free scheduler operation SHALL preserve the
same runtime repository and backend selectors as initial scheduler submissions.

#### Scenario: automatic forecast retry runs without database url

- **WHEN** a failed forecast task is automatically retried in DB-free scheduler
  mode
- **THEN** the submitted Slurm manifest MUST include
  `scheduler_db_free_required=true` and the canonical file backend selectors
  needed by the SHUD runtime
- **AND** the retry MUST be runnable without `DATABASE_URL`
- **AND** the retry's journal identity (`<prior>_retry_<N>` job id, idempotency key and
  Slurm comment) MUST identify the prior job and the retry attempt, the retry row MUST
  carry the stage, source/cycle identity, member model ids and an incremented
  `submission_attempt`, and its `submission` event MUST record the new Slurm job id;
  the DB-free runtime mode is evidenced by the submitted manifest.

#### Scenario: missing upstream forcing blocks downstream retry

- **WHEN** retry or resume targets a downstream forecast stage whose referenced
  `forcing_package_uri` no longer exists in the configured object-store root
- **THEN** the scheduler MUST block or restart from the correct upstream stage
  before submitting forecast work
- **AND** the failure MUST use a stable artifact/copyback classifier rather than
  generic `NODE_FAILURE`.

#### Scenario: operator repairs one exact cycle from verified raw input

- **GIVEN** the default missing-forcing policy remains fail-closed
- **AND** the compute role's production requires direct-grid forcing
- **AND** the node-27 NFS raw manifest and all referenced raw files are present,
  ready, and match the requested source and exact cycle
- **AND** the manifest payload URI exactly equals the configured canonical
  `s3://nhms` prefix plus that exact source/cycle manifest key
- **AND** every manifest entry `local_key` is below the exact
  `raw/<normalized-source-variant>/<YYYYMMDDHH>/` prefix for that requested
  source and cycle, with the same validation applied again before staging
- **AND** the trusted NFS raw root comes from scheduler configuration rather
  than a redacted public journal field
- **AND** every selected candidate has a complete validated warm-state identity
  containing state id, URI, checksum, valid time, and lineage
- **WHEN** an operator runs the exact-cycle wrapper with
  `--repair-missing-forcing`
- **THEN** only a candidate blocked solely by `FORCING_PACKAGE_URI_MISSING`
  SHALL be reclassified to restart at `forcing`
- **AND** planning mode SHALL record an authorized/rejected policy decision
  without submitting work
- **AND** submit mode SHALL execute the existing `ForecastOrchestrator` chain
  beginning with `produce_forcing_array`, retaining the source/cycle cohort and
  configured global Slurm array bound
- **AND** the scheduler MUST NOT invoke login-node forcing, submit forecast
  directly, fall back to cold start, or replace the selected warm-state lineage.
- **AND** a terminal forcing job from a prior attempt MUST NOT suppress the new
  versioned forcing retry reservation
- **AND** public scheduler evidence MUST redact local raw roots and paths.

#### Scenario: repair pass preserves ordinary sibling warm admission

- **GIVEN** repair mode is enabled for one exact cycle
- **WHEN** another candidate in that pass has no classified state, an ordinary
  retry or other blocker, a different target cycle, or any classification other
  than the stable `FORCING_PACKAGE_URI_MISSING` blocker
- **AND** that candidate fails strict warm-start admission
- **THEN** the candidate SHALL retain the ordinary typed warm-start blocker
- **AND** it SHALL produce no forcing, forecast, local producer, orchestrator,
  or Slurm work
- **AND** initial classification and every post-Slurm-sync reclassification
  SHALL apply this same candidate-scoped admission decision.

#### Scenario: exact-cycle forcing repair preconditions fail closed

- **WHEN** the explicit repair flag is absent, the target cycle is missing or
  malformed, the candidate is outside that exact cycle, direct-grid is not the
  required and valid model contract, the forcing reference is unsafe, or the
  raw manifest is absent, stale, unreadable, or identity-mismatched, or warm
  state is missing, partial, cold/cutover, or identity-mismatched
- **THEN** the original missing-forcing blocker SHALL remain blocked
- **AND** an explicitly requested but rejected repair SHALL record a stable
  rejection reason and SHALL NOT submit Slurm or SHUD work.

#### Scenario: exact-cycle forcing repair preserves aggregate concurrency bound

- **WHEN** GFS and IFS repair cohorts are eligible in the same scheduler pass
- **THEN** their simultaneously active Slurm array throttles MUST sum to no more
  than the configured aggregate bound, which itself MUST NOT exceed 64
- **AND** repair configuration requesting an aggregate Slurm array concurrency
  above 64 MUST be rejected before submission.

#### Scenario: downstream canonical rejection preserves the original blocker

- **WHEN** raw and warm repair preconditions pass but current canonical input is
  not ready
- **THEN** the candidate MUST retain top-level
  `missing_forcing_package_uri` / `FORCING_PACKAGE_URI_MISSING` classification
- **AND** canonical rejection details MUST be recorded only as nested repair
  evidence with zero submission.

#### Scenario: DB-free deployment supplies trusted raw authority

- **WHEN** an operator provisions the compute control host from
  `infra/env/compute.scheduler-dbfree.env.example` and the documented exact-cycle
  wrapper
- **THEN** the runtime SHALL receive the explicit trusted raw root
  `/ghdc/data/nwm/object-store`, the canonical copyback authority
  `NHMS_OBJECT_STORE_COPYBACK_ROOT=/ghdc/data/nwm/object-store`, and object
  prefix `s3://nhms`
- **AND** the root SHALL be allow-listed and use the existing canonical shared-
  NFS copyback mount rather than a duplicate mount declaration
- **AND** runtime preflight SHALL bind both the resolved trusted raw root and
  resolved copyback authority to the fixed topology identity of the compute hosts
  `/ghdc/data/nwm/object-store`, as well as require them to equal each other, so
  rebinding both mutable values to an arbitrary readable allow-listed staging
  root cannot authorize repair
- **AND** repair runtime preflight SHALL bind the configured raw-manifest
  prefix to canonical `s3://nhms`; another S3 authority or a nested prefix
  such as `s3://nhms/alternate` cannot authorize repair
- **AND** explicit repair SHALL run this fixed-topology raw-authority preflight
  before lock acquisition in both plan and submit modes even when the ordinary
  DB-free scheduler flag is absent or disabled
- **AND** missing, mismatched, relative, outside-boundary, or malformed
  authority/root/prefix values SHALL fail static/runtime preflight without
  exposing either local path in public evidence.

#### Scenario: staging revalidates exact manifest object identity before mutation

- **WHEN** trusted raw readiness is staged to a compute-visible object store
- **THEN** the manifest key MUST exactly identify
  `raw/<normalized-source-variant>/<YYYYMMDDHH>/manifest.json`
- **AND** the supplied manifest path MUST resolve within the trusted source root
  to the same containment-protected file as `<source-root>/<manifest-key>`
- **AND** the payload manifest URI MUST equal the configured source prefix plus
  that exact manifest key
- **AND** wrong-source, wrong-cycle, wrong-filename, mismatched-path, or
  cross-prefix evidence MUST fail with a stable reason before target directory
  creation, destination lock acquisition, or target mutation, including when
  source and target roots are the same.

### Requirement: Retry and attempt accounting SHALL have one owner

`services/orchestrator/retry_identity.py` SHALL be the single owner of retry
and attempt accounting. It owns:

- retry job id formatting;
- next-attempt minting on the stage-scoped, floored, inline, current-master,
  non-master and manual paths;
- stage attempt reads over already-read rows;
- the cohort restart stage;
- the default retry-limit constant;
- the manual-retryable and upstream-refresh-retryable status sets.

Other modules SHALL delegate to the owner. The operator overrides
`NHMS_SCHEDULER_RETRY_LIMIT` and `SLURM_GATEWAY_MAX_RETRIES` SHALL keep their
current readers and precedence. The owner's functions SHALL take plain data.
The only IO seam SHALL be an injected occupancy predicate for the floored
mint. Moving a computation into the owner SHALL NOT change its result for any
input.

#### Scenario: Historical retry cases are pinned in one table

- **WHEN** the owner's table-driven test runs
- **THEN** plain-data rows cover:
  - the prefix-switch and cohort-digest budget cases (#2404);
  - the sibling-model, inline-stacking and occupied-id cases (#2404, #1201);
  - mixed-floor cohorts (#2542);
  - stacked and malformed suffixes (#2254);
  - explicit context precedence (#2393);
  - suffix-over-count when the recorded count is absent;
  - the cohort restart stage (#2394, #2416);
  - the default limit with each env override.
- **AND** an index row names the existing integration test for each of these
  cases and asserts that the test exists:
  - the sibling and own model-set forcing resume (#1845);
  - the nested partial retry, spent budget and concurrent-pass cases (#1845);
  - the manual-claim gate without an active decision (#1201);
  - the selected-snapshot retry identity (#1356).
- **AND** each plain-data row's expected value equals what the pre-move code
  returns for the same input.

#### Scenario: Divergent paths are pinned as they are

- **WHEN** the table includes any of these paths:
  - the non-master automatic retry, which derives the next attempt from the
    caller snapshot's `retry_count` alone;
  - the inline-retry formula's `failure_number - 1` term;
  - the two `rsplit("_retry_", 1)` increments in the forecast cycle;
  - the difference between the chain's hard-coded retryable status sets and
    `retry.py`'s sets.
- **THEN** those rows assert today's results, divergences included
- **AND** changing any of them requires a separate behaviour-change issue that
  edits the row and this requirement.
- **AND** the first of these paths, and the content of the upstream-refresh status set
  named in the last one, are kept on purpose (#3319, decided 2026-11-26) and are stated
  by the requirements "The automatic retry identity differs between the non-master and the current-master path on purpose" and
  "An upstream refresh re-runs a terminal stage only from failed, submission_failed or partially_failed"; an issue that changes either
  edits that requirement too.
- **AND** the `failure_number - 1` term, the two `rsplit` increments, and the fact that
  `retry.py` keeps status sets of its own are pinned as they are without such a decision.

#### Scenario: A call site computes an attempt locally

- **WHEN** a module outside `retry_identity.py` builds a job id from the
  `_retry_` literal or `RETRY_JOB_ID_MARKER` in an f-string, concatenation,
  `%` or `.format`, or `join`, or splits on that marker, or adds an integer literal to
  the result of any `retry_identity` function, of any call whose name contains
  `attempt` (the scheduler-state readers such as `_state_retry_attempt` and
  `_fallback_previous_attempt`), or of a split on that marker
- **THEN** an AST guard test fails and names the module and line
- **AND** calls to the owner's parsers, regex matches and `in` membership tests on
  the marker that do not mint a new id or attempt are allowed.
- **AND** the guard is a syntactic check: every form T2 removed is caught, and
  any shape it is later found to miss is recorded in the guard and closed by
  tightening it, never by an allowlist entry.

### Requirement: The automatic retry identity differs between the non-master and the current-master path on purpose

When the journal schedules an automatic retry for a row whose durable record is not a current-contract
forecast master (forcing and the downstream stages, forecast candidate rows, and forecast rows without a
current accepted-submit contract, a legacy master row included), it SHALL take the failed row's job id as
given, without stripping a retry suffix, and append `_retry_<n>` with `n` one more than the `retry_count`
of the caller's snapshot of that row. The durable row's count and the suffix already carried by the id
SHALL NOT enter `n`, and `n` SHALL NOT be clamped.

When the journal schedules an automatic retry for a current-contract forecast master, the identity it
derives SHALL strip the last retry suffix and append `_retry_<n>` with `n` one more than the effective
attempt of the row (the larger of its last suffix and its recorded count). The cycle's inline retry of a
master strips the last suffix as well; it counts with the inline formula, whose `failure_number - 1` term
is pinned as it is and is not decided here.

The non-master and the current-master derivation give different ids for the same input. This is intended
(#3319, decided 2026-11-26): stacked ids are a produced shape of long standing, every parser takes the
LAST `_retry_<n>` suffix of an id as the attempt it carries, and journals in the field hold stacked rows.
Unifying the paths is a behaviour change that SHALL go through its own issue and SHALL show, for every
consumer of the id, that no occupied id is minted again and no stage's attempt count restarts.

#### Scenario: The non-master path stacks

- **WHEN** a non-master row `job_1_retry_1` fails and the caller's snapshot carries `retry_count` 1
- **THEN** the automatic retry is `job_1_retry_1_retry_2` with count 2

#### Scenario: The non-master count comes from the caller's snapshot alone

- **WHEN** the durable row of `job_1_retry_1` records `retry_count` 5 and the caller's snapshot carries 0
- **THEN** the automatic retry is `job_1_retry_1_retry_1` with count 1

#### Scenario: The non-master count has no lower bound

- **WHEN** the caller's snapshot of `job_1_retry_1` carries `retry_count` -1
- **THEN** the automatic retry is `job_1_retry_1_retry_0` with count 0

#### Scenario: The current-master derivation strips

- **WHEN** the identity of the next automatic retry is derived for the current master `X_retry_1` with
  recorded count 1
- **THEN** it is `X_retry_2` with count 2

#### Scenario: The two derivations differ on the same input

- **WHEN** both derivations are given the job id `X_retry_1` and the count 1
- **THEN** the non-master one gives `X_retry_1_retry_2` and the current-master one gives `X_retry_2`

#### Scenario: A stacked id parses as its last suffix

- **WHEN** a parser splits `X_retry_1_retry_2`
- **THEN** the attempt is 2 and the base is `X_retry_1`

### Requirement: An upstream refresh re-runs a terminal stage only from failed, submission_failed or partially_failed

A terminal stage row MAY be run again because its upstream stage finished again only when the row's
status is `failed`, `submission_failed` or `partially_failed`, and only when the upstream finished at or
after the row's terminal time or the row carries no terminal time. A `permanently_failed` or
`cancelled` row SHALL NOT be run again for that reason: `cancelled` records an operator's intent and
`permanently_failed` a spent retry budget or a non-transient error, and a refreshed upstream overrides
neither. Both statuses remain sources of a manual retry.

This set differs from the manual-retry source set by exactly `permanently_failed` and `cancelled`. The
difference is intended (#3319, decided 2026-11-26); widening the set is a behaviour change that SHALL go
through its own issue.

#### Scenario: A failed stage is re-run after its upstream refreshed

- **WHEN** a stage row is `failed`, `submission_failed` or `partially_failed`, and its upstream stage
  finished again at or after the row's terminal time
- **THEN** the row may be run again

#### Scenario: A row of the set without a terminal time is re-run

- **WHEN** a stage row is `failed`, `submission_failed` or `partially_failed`, carries no terminal
  time, and its upstream stage finished again
- **THEN** the row may be run again

#### Scenario: A permanently failed or cancelled stage is not

- **WHEN** a stage row is `permanently_failed` or `cancelled`, and its upstream stage finished again,
  whether after the row's terminal time or with no terminal time on the row
- **THEN** the upstream refresh does not run the row again
- **AND** a manual retry may still select it

#### Scenario: No refresh, no re-run

- **WHEN** the upstream stage has not finished again, or finished before the row's terminal time
- **THEN** the upstream refresh does not run the row again, whatever its status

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
