# pipeline-job-persistence Specification

## Purpose
Define the durable record of pipeline jobs and events in the file orchestration journal: the fields and identity of a record, how Slurm accounting is reconciled into it, and the bounds, containment, concurrency and convergence rules its reads and writes follow.

## Requirements

### Requirement: pipeline_job Record Creation

The scheduler SHALL record every stage job it submits to Slurm in the
file orchestration journal of the compute role, and that journal record SHALL be the authoritative
job record at submission. DB-free is the scheduler's only mode: no scheduler
path builds a PostgreSQL orchestration repository or writes `ops.pipeline_job`
(`ProductionSchedulerConfig` pins `scheduler_db_free_required` to `true`;
`services/orchestrator/scheduler_core.py` `ProductionScheduler.__init__` and
`_default_orchestrator_for` take the file journal repository and refuse with
`SchedulerModeInvariantError` when there is none). Node-27's `ops.pipeline_job`
SHALL be a derived projection created from a validated published job-provenance
record (`services/orchestrator/pipeline_job_provenance.py`). Under no deployment
SHALL node-27 display or ingest fabricate a job solely to satisfy evidence
collection.

#### Scenario: PostgreSQL orchestrator submits a single-basin stage job

- **WHEN** the scheduler submits a stage job (e.g., `run_shud_forecast_array`)
  for a single basin via `sbatch`
- **THEN** no PostgreSQL orchestrator inserts an `ops.pipeline_job` row for it,
  because the scheduler has no PostgreSQL orchestration repository to call
  (`tests/test_production_scheduler.py`
  `test_db_free_scheduler_fake_slurm_submission_writes_file_journal_without_database_url`)
- **AND** the file journal reserves the job record, with its `job_id`,
  `job_type`, `stage`, `cycle_id`, `run_id` and `model_id`, before the Gateway
  call, and binds the Slurm-assigned `slurm_job_id` after `sbatch` returns
  (`FileOrchestrationJournalRepository.reserve_pipeline_job` /
  `bind_pipeline_job_reservation`; `tests/test_file_orchestration_journal.py`
  `test_file_orchestration_journal_pipeline_reservation_bind_event_and_terminal_guards`)
- **AND** a node-27 `ops.pipeline_job` row for that job, when one exists, is the
  projection of the published job-provenance record and has the columns of
  "pipeline_job Schema and Fields".

#### Scenario: DB-free orchestrator submits a stage job

- **WHEN** the compute role's DB-free Orchestrator submits a stage job
- **THEN** the authoritative job record SHALL be created in the file orchestration journal with the same identity and lifecycle fields
- **AND** `ops.pipeline_job` SHALL not be populated by the journal lane of the compute role
- **AND** a node-27 projection SHALL be created only from the validated published job-provenance record
- **AND** forecast-scoped rows SHALL match source, cycle, run, model, and job identity
- **AND** cycle-scoped rows SHALL keep null `model_id` and their original cycle `run_id` rather than inherit an enclosing forecast identity

#### Scenario: PostgreSQL orchestrator submits a cycle-level stage job (no per-basin scope)

- **WHEN** the scheduler submits a cycle-level stage job (e.g.,
  `convert_canonical`, `publish_tiles`) that is not scoped to a specific basin
- **THEN** no PostgreSQL orchestrator inserts an `ops.pipeline_job` row for it
- **AND** for a multi-basin cycle the file journal record and any node-27
  projection of it keep a null `model_id` and the cycle's own `run_id`
  (`cycle_<source>_<cycle>` unless the basins carry exactly one distinct
  non-empty `orchestration_run_id`)
- **AND** for a single-basin cycle the record carries the sole basin's
  `model_id` and, when that basin has one, its `orchestration_run_id`, so the
  row counts as candidate scope rather than cycle scope (stamp:
  `services/orchestrator/chain_runtime_utils.py` `_cycle_pipeline_job_model_id`
  / `_cycle_orchestration_run_id`; candidate scope of a stamped row:
  `tests/test_production_scheduler.py`
  `test_gate_open_fallback_floor_is_scoped_to_the_restarted_stage_family`,
  `test_non_canonical_family_stage_fallback_floor_mints_the_next_attempt`).

#### Scenario: sbatch submission fails

- **WHEN** `sbatch` returns a non-zero exit code during submission
- **THEN** the file journal job record SHALL still be kept, with `status` set to
  `submission_failed`, no `slurm_job_id`, and the bounded sbatch error recorded
  as its error code and message
  (`FileOrchestrationJournalRepository.reject_pipeline_job_submit_attempt` for
  accepted-submit cohorts; `tests/test_forcing_submit_ambiguity_reservation.py`
  `test_real_http_forcing_rejection_keeps_rejected_semantics_without_ambiguity`)
- **AND** no `ops.pipeline_job` row is written by the scheduler for it.

### Requirement: pipeline_job Schema and Fields

The `ops.pipeline_job` table MUST match the upstream schema (`docs/appendices/C_database_schema_draft.md` §5) with `model_id` as an M3 addition.

#### Scenario: Table schema validation

- **WHEN** the `ops.pipeline_job` table is created or migrated
- **THEN** the table MUST contain exactly these columns:
  - `job_id` — TEXT, PRIMARY KEY
  - `job_type` — TEXT, NOT NULL
  - `slurm_job_id` — TEXT, NULLABLE (NULL when submission fails)
  - `cycle_id` — TEXT, NULLABLE (no FK constraint — upstream has no FK)
  - `stage` — TEXT, NULLABLE
  - `run_id` — TEXT, NULLABLE (NULL for cycle-level stages)
  - `model_id` — TEXT, NULLABLE (M3 addition, NULL for cycle-level stages)
  - `status` — TEXT, NOT NULL, DEFAULT `pending`
  - `submitted_at` — TIMESTAMPTZ, NULLABLE (NULL until job is submitted to Slurm)
  - `started_at` — TIMESTAMPTZ, NULLABLE
  - `finished_at` — TIMESTAMPTZ, NULLABLE
  - `exit_code` — INTEGER, NULLABLE
  - `error_code` — TEXT, NULLABLE
  - `error_message` — TEXT, NULLABLE
  - `log_uri` — TEXT, NULLABLE
  - `retry_count` — INTEGER, NOT NULL, DEFAULT 0
  - `created_at` — TIMESTAMPTZ, NOT NULL, DEFAULT NOW()
  - `updated_at` — TIMESTAMPTZ, NOT NULL, DEFAULT NOW()

---

### Requirement: Status Synchronization via sacct

The scheduler SHALL update the file journal job record when `sacct` returns a
new status for the corresponding Slurm job; the file journal is the only
store the scheduler synchronizes (DB-free is its only mode). All status writes
go through `FileOrchestrationJournalRepository.update_pipeline_job_status`;
a field a caller does not pass is left unchanged, except that a success status
clears an unpassed `error_code` / `error_message`. The in-pass Gateway poll
(`services/orchestrator/chain_stage_execution.py` `_update_runtime_pipeline_status`)
records, with the status, each of `started_at`, `finished_at`, `exit_code`,
`error_code`, `error_message` and `log_uri` that the Gateway reports. The
terminal status of a non-cohort array stage is written from its task
aggregation instead (`services/orchestrator/chain_array_accounting.py`), with
the aggregation's error code and message, and with `finished_at` falling back
to the write time when the Gateway reports none. Restart reconcile
(`services/orchestrator/reconcile_inflight.py` `reconcile_inflight_jobs`) goes
through `update_job_status` and records the status and, for a failure, the
mapped `error_code` only; it does not record timestamps, exit codes or
`log_uri`. An accepted-submit forecast
cohort instead takes the typed runtime transition and exact task accounting of
the file-orchestration-journal requirement "Accepted forecast cohort
submission is reconciled exactly once". The node-27 derived projection SHALL
advance only from validated published provenance whose source authority and
ordering match the journal record (`services/orchestrator/pipeline_job_provenance.py`;
`tests/test_pipeline_job_provenance_importer.py`
`test_importer_older_snapshot_cannot_roll_back_existing_job`).

#### Scenario: Slurm job transitions to RUNNING

- **WHEN** `sacct` reports status `RUNNING` for a `slurm_job_id` whose journal job record is still in flight (`pending` or `submitted`)
- **THEN** the scheduler SHALL set the journal job record's `status` to `running` (status transition: `tests/test_file_orchestration_journal.py` `test_file_orchestration_journal_exposes_restart_reconcile_store_interface`) and advance `updated_at`; on the Gateway-poll path it also records the Gateway-reported start time as `started_at`

#### Scenario: Slurm job completes successfully

- **WHEN** `sacct` reports status `COMPLETED` with exit code 0 for a `slurm_job_id`
- **THEN** the scheduler SHALL set the journal job record's `status` to `succeeded` (status transition: `tests/test_file_orchestration_journal.py` `test_file_orchestration_journal_pipeline_reservation_bind_event_and_terminal_guards`); on the Gateway-poll path it also records the Gateway-reported `finished_at` and exit code 0

#### Scenario: Slurm job fails

- **WHEN** `sacct` reports status `FAILED`, `TIMEOUT`, or `NODE_FAIL` for a `slurm_job_id`
- **THEN** the scheduler SHALL set the journal job record's `status` to `failed` with the mapped error code (e.g., `SLURM_TIMEOUT`, `NODE_FAILURE`); on the Gateway-poll path it also records the Gateway-reported end time, exit code and error message
- **AND** on the accepted-submit cohort route the same mapping comes from exact task accounting (`tests/test_gateway_reconcile_file_cohort_projection.py` `test_file_cohort_boot_fail_task_projects_failed_with_node_failure`)

#### Scenario: Slurm job cancelled

- **WHEN** `sacct` reports status `CANCELLED` for a `slurm_job_id`
- **THEN** the scheduler SHALL set the journal job record's `status` to `cancelled` and advance `updated_at`; on the Gateway-poll path it also records the Gateway-reported `finished_at`

#### Scenario: log_uri populated on job completion

- **WHEN** a Slurm job reaches a terminal status (`succeeded`, `failed`, `cancelled`)
- **THEN** on the Gateway-poll path the scheduler SHALL record the Slurm output log location reported for the job (derived from the sbatch `--output` directive) as the journal job record's `log_uri`, and a placeholder SHALL NOT displace a real `log_uri` already recorded (`tests/test_file_orchestration_journal.py` `test_update_pipeline_job_status_placeholder_does_not_displace_a_real_log_uri`)
- **AND** in the DB-free display projection, a previously null `log_uri` MAY be enriched monotonically only when the source journal proves that exact task/log binding and the published artifact verifies (`tests/test_pipeline_job_provenance_importer.py` `test_importer_enriches_null_log_at_equal_source_version`).

### Requirement: pipeline_event Append-Only Event Log

The system SHALL maintain an append-only `ops.pipeline_event` table that records every status transition for a `pipeline_job`, matching upstream schema. In the DB-free scheduler lane the file journal's own append-only events SHALL remain the authority; node-27 SHALL not fabricate historical status-transition events merely to reconstruct unavailable authority history.

#### Scenario: Status transition event recorded

- **WHEN** a `pipeline_job` status changes from one value to another (e.g., `pending` to `running`)
- **THEN** a new row SHALL be appended to `ops.pipeline_event` with:
  - `event_id` — BIGSERIAL, PRIMARY KEY
  - `entity_type` — TEXT, set to `'pipeline_job'`
  - `entity_id` — TEXT, referencing the `pipeline_job.job_id`
  - `event_type` — TEXT, set to `'status_change'`
  - `status_from` — TEXT (the previous status)
  - `status_to` — TEXT (the new status)
  - `message` — TEXT, optional human-readable description
  - `details` — JSONB, containing contextual data (e.g., `{"exit_code": 1, "slurm_state": "FAILED", "error_code": "SLURM_TIMEOUT"}`)
  - `created_at` — TIMESTAMPTZ, set to the current UTC timestamp

#### Scenario: Initial submission event

- **WHEN** a `pipeline_job` is first created with status `pending`
- **THEN** an event SHALL be appended with `event_type` set to `'submission'`, `status_from` set to NULL, and `status_to` set to `'pending'`

#### Scenario: Retry event

- **WHEN** a `pipeline_job` is retried after a failure
- **THEN** an event SHALL be appended with `event_type` set to `'retry'`, `status_from` set to `'failed'`, and `status_to` set to `'pending'`

#### Scenario: Event table is immutable

- **WHEN** any attempt is made to UPDATE or DELETE a row in `ops.pipeline_event`
- **THEN** the operation MUST be rejected (the table is append-only by application-level constraint)

### Requirement: Database Indexes

The `ops.pipeline_job` and `ops.pipeline_event` tables MUST have indexes matching upstream schema to support efficient query patterns.

#### Scenario: Index definitions

- **WHEN** the `ops.pipeline_job` table is created or migrated
- **THEN** the following indexes MUST exist:
  - `pipeline_job_run_idx` on `(run_id)` — supports run-to-job lookup
  - `pipeline_job_cycle_idx` on `(cycle_id)` — supports cycle-to-job lookup

- **WHEN** the `ops.pipeline_event` table is created or migrated
- **THEN** the following index MUST exist:
  - `pipeline_event_entity_idx` on `(entity_type, entity_id, created_at DESC)` — supports entity event history queries

---

### Requirement: Bidirectional Queryability

The system SHALL support bidirectional lookup between Slurm job IDs and internal run IDs.

#### Scenario: Query by slurm_job_id

- **WHEN** a user or system queries `ops.pipeline_job` by `slurm_job_id`
- **THEN** the query SHALL return the corresponding `job_id`, `run_id`, `cycle_id`, `stage`, and `status`

#### Scenario: Query by run_id

- **WHEN** a user or system queries `ops.pipeline_job` by `run_id`
- **THEN** the query SHALL return all `pipeline_job` records for that run across all stages, ordered by `submitted_at ASC`

### Requirement: Per-cycle journal event logs SHALL rotate into bounded segments and journal capacity faults SHALL NOT fail-close unrelated scheduler work

When appending a record (or record batch) to a per-cycle journal event log would exceed the configured per-file byte limit, the journal SHALL roll the write over to a new continuation segment of the same cycle instead of failing, keeping every segment within the limit; readers SHALL replay all segments of a cycle in segment order with a globally monotonic replay order equivalent to a single concatenated log. A record or batch that exceeds the byte limit by itself SHALL still fail exactly as before. During restart reconciliation, a journal capacity or integrity error raised while resolving one reserved-unbound row SHALL quarantine that row with recorded evidence (reason and offending file) and SHALL NOT abort resolution of the remaining rows or the scheduler pass.

#### Scenario: Append near the byte limit rolls over to a continuation segment

- **WHEN** a cycle's newest journal segment cannot fit the next event
  line within the per-file byte limit
- **THEN** the line is written to a new continuation segment of the same
  cycle, both segments remain within the limit, and a subsequent replay
  of the cycle yields the same rows and ordering as if all lines lived
  in one file

#### Scenario: Single-segment cycles read byte-identically to today

- **WHEN** a cycle's event log never overflowed
- **THEN** reads, replay order, and computed event ids are identical to
  the pre-rotation behavior

#### Scenario: Oversized single record still fails closed

- **WHEN** one record (or one batch) alone exceeds the per-file byte
  limit
- **THEN** the append fails with the existing byte-limit error and no
  partial content is written

#### Scenario: Reconcile quarantines a poisoned cycle instead of aborting the pass

- **WHEN** restart reconciliation hits a journal error while resolving
  one reserved-unbound row
- **THEN** that row is recorded as quarantined in the reconcile evidence
  with the error reason and offending file, the remaining reserved rows
  are still resolved, and the scheduler pass proceeds past restart
  reconcile

#### Scenario: Journal error evidence names the offending file

- **WHEN** a journal byte-limit or integrity error surfaces in
  restart-reconcile evidence
- **THEN** the evidence message includes the redacted offending file
  reference, not only the bare reason string

#### Scenario: Existing enumeration readers tolerate continuation segments

- **WHEN** a cycle has continuation segments and a journal-wide
  enumeration reader (pipeline-job queries by cycle/run/slurm-id,
  rollback-scope iteration, reconcile-inventory backfill, cycle source
  discovery) walks the journal surface
- **THEN** continuation segments resolve to their base cycle — no
  invalid-cycle-time error and no silently skipped segment records —
  replay and inventory backfill arbitrate records in segment order
  (never lexicographic path order), genuinely unparseable file names
  keep today's behavior, and an orphan (gapped) segment WITHIN the
  bounded probe window (indices up to the segment cap) fails closed
  with the same answer from every reader; an orphan BEYOND the probe
  window — unreachable by the writer, producible only by external
  corruption — still fails closed in the enumeration walkers and
  inventory backfill, while the cycle-level exact-path reader cannot
  observe it (no-globbing hot-path constraint), an asymmetry that is
  pinned by test and documented where operators diagnose it

#### Scenario: Latest-view precedence survives segmented replay order

- **WHEN** a latest-view row and a continuation-segment journal record
  tie on the same sequence
- **THEN** the latest view still wins, exactly as it does for
  single-segment cycles

#### Scenario: Segments per cycle are bounded

- **WHEN** a cycle has reached the configured maximum number of
  segments and another rollover would be required
- **THEN** the append fails closed with a distinct
  segment-limit-exceeded reason naming the cycle file, bounding a
  cycle's total journal capacity and keeping segment exhaustion
  distinguishable from an oversized single record

### Requirement: Reserved-unbound identity-mismatch outcomes SHALL converge instead of wedging the pipeline

The journal SHALL persist, on each versioned accepted-submit master row, a consecutive-outcome counter that increments each time restart reconciliation durably records the exact-comment accounting transition `reconciliation_source=slurm_exact_comment` / `reconciliation_decision=identity_mismatch_blocked` for that reserved-unbound row, saturates once it reaches the configured limit (and does not increment while the exit is disabled), and resets to zero whenever the row's accounting state is replaced by any other durable transition — including a bind, an accounting-unavailable held tuple, an absence-path release, or the start of a new submission attempt after a reclaim. A pass-evidence action named `identity_mismatch_blocked` SHALL NOT increment the counter when the durable row instead remains `reconciliation_decision=accounting_unavailable` / `reconciliation_reason_class=comment_accounting_unproven`, as it does for an unsuccessful comment-less fallback.

When the counter reaches the configured limit and the row is past the accepted-submit grace period — anchored to the submission attempt start time, never to a timestamp refreshed by the counter's own writes — reconciliation SHALL migrate the row out of `reserved` into `reservation_lost` through a dedicated compare-and-swap journal transition (expected attempt, attempt anchor, expected `reserved` status, unbound required) recording the typed decision `identity_mismatch_released` and preserving the counter's final value. The released row is a deliberately non-reclaimable terminal: its idempotency key SHALL NOT be revivable through reservation reclaim; liveness is preserved because, when the retry budget still allows, new attempts mint new retry-suffixed keys. A disabled or non-positive limit SHALL preserve today's behavior (no release). The closed master-status vocabulary SHALL NOT gain new members for this exit, and the generic evidence-transition API's decision whitelist SHALL NOT be widened.

#### Scenario: Consecutive durable identity-mismatch transitions release the reservation

- **WHEN** a reserved-unbound row durably records the exact-comment `identity_mismatch_blocked` transition on N consecutive reconcile passes, N reaches the configured limit, and the row is past the accepted-submit grace
- **THEN** the row transitions `reserved` → `reservation_lost` with reconciliation decision `identity_mismatch_released`, the counter's final value is preserved on the row, and subsequent passes no longer surface the row as reserved-unbound

#### Scenario: Fallback pass-only identity blocks never enter the release ladder

- **WHEN** an explicitly comment-less fallback repeatedly emits pass action `identity_mismatch_blocked` while preserving durable `accounting_unavailable` / `comment_accounting_unproven`
- **THEN** `identity_blocked_streak` remains zero, no `identity_mismatch_released` transition occurs, and the guarded operator-demotion tuple stays valid

#### Scenario: A non-blocked durable outcome resets the streak

- **WHEN** a reserved-unbound row durably records exact-comment `identity_mismatch_blocked` transitions followed by any different durable reconcile transition before the limit is reached
- **THEN** the counter resets to zero and the release exit does not trigger until a fresh consecutive durable run reaches the limit

#### Scenario: A reclaimed reservation starts a fresh streak

- **WHEN** a row accumulates blocked transitions, exits through the absence path, is reclaimed into a new submission attempt, and then durably records its first exact-comment `identity_mismatch_blocked` transition
- **THEN** the counter has restarted from zero — the stale pre-reclaim streak does not make the first post-reclaim blocked transition trigger the release

#### Scenario: Guards hold the release closed

- **WHEN** the counter reaches the limit but the row is within the accepted-submit grace, or the limit is disabled (unset, zero, or negative), or the release compare-and-swap fails because the row's attempt state moved concurrently
- **THEN** no status migration occurs and the pass records the ordinary exact-comment `identity_mismatch_blocked` outcome

#### Scenario: The streak and release invariants are test-anchored

- **WHEN** the invariant guards for this counter and this decision are exercised — a negative or non-integer streak, a pre-outcome transition carrying a non-zero streak, an `identity_mismatch_released` decision whose status is not `reservation_lost`, and a non-identity-mismatch decision carrying a non-zero streak
- **THEN** each guard rejects the transition with its typed error and leaves the journal row unchanged, and each guard has a negative test that fails when that guard alone is removed

### Requirement: Accepted-submit cohort forecast terminal rows SHALL record init-state identity forward-only

The accepted-submit cohort forecast path SHALL persist the init-state identity (`init_state_id`, `checksum`, `uri`, `valid_time`) **at reservation time**, where the planning context is available, as a per-model identity mapping keyed by `array_task_id`/`model_id` on the cohort master row, outside the cohort-digest input set; terminal per-model row construction SHALL read each row's identity from the master-row mapping by its own `array_task_id` rather than from cohort-member projection, and a scalar single-identity field SHALL NOT be used. The recording SHALL NOT alter the ordinary-upsert frozen-field semantics and SHALL NOT enter the cohort-digest member field set — historical rows' `forecast_cohort_digest` validation results SHALL be unchanged. The identity's value SHALL be stable from the **first** reservation onward: reclaiming a dead reservation into a new submission attempt SHALL NOT refresh the mapping, and derived per-model rows SHALL reject a divergent ordinary-upsert write to the mapping exactly as the master row does. That rejection SHALL apply only to writes that explicitly carry the mapping — an ordinary upsert that omits the field SHALL continue to keep the persisted value silently, as it does today. The keep-first reclaim boundary SHALL be re-adjudicated if this mapping ever becomes an input to completion verdicts: while it stays invisible to them, a stale first-attempt mapping can only make a reader refuse to skip work, never permit a wrong skip. Invalid or partial identity payloads SHALL be rejected by accepted-submit normalization. Existing journal rows without these fields SHALL remain readable unchanged — no migration, no backfill, no rewrite of historical rows.

#### Scenario: New cohort terminal rows carry the identity

- **WHEN** a cohort forecast job reserved after this change reaches a terminal status through the accepted-submit path
- **THEN** its journal row records the init-state identity captured at reservation time

#### Scenario: Historical cohort digests are untouched

- **WHEN** normalization validates a pre-change cohort row's `forecast_cohort_digest` after this change is deployed
- **THEN** the validation result is identical to before this change

#### Scenario: Legacy rows stay untouched and readable

- **WHEN** the journal contains pre-change cohort rows without init-state fields
- **THEN** readers treat the record as absent without error and no writer mutates those rows

#### Scenario: Invalid identity is rejected by the invariant gates

- **WHEN** an upsert presents an init-state identity payload with a malformed or partial field set
- **THEN** accepted-submit normalization rejects the transition rather than persisting a partial record

#### Scenario: An upsert that omits the mapping keeps the persisted value

- **WHEN** an ordinary upsert targets a derived per-model accepted-submit row without carrying an
  init-state identity mapping at all
- **THEN** the write succeeds and the persisted mapping is kept unchanged — the freeze SHALL NOT
  fail closed on the row-constructor's default empty value.

#### Scenario: Derived per-model rows freeze the mapping like the master row

- **WHEN** an ordinary upsert targets a derived per-model accepted-submit row and carries an
  init-state identity mapping that differs from the persisted one — including a public-view
  round-trip whose object URI has been replaced by a display placeholder, an explicitly empty
  mapping, and a structurally valid mapping with different content
- **THEN** the write is rejected with an evidence-invariant error and the durable journal payload
  retains the value captured at reservation time.

#### Scenario: A reclaimed reservation keeps the first attempt's mapping

- **WHEN** a dead reservation is reclaimed into a new submission attempt and the reclaim request
  row carries a freshly recomputed init-state identity mapping that differs from the persisted one
- **THEN** the persisted mapping remains the first attempt's value, the reclaim still succeeds with
  its submission attempt incremented and its attempt anchor restamped, and terminal per-model rows
  projected afterwards carry that same first-attempt mapping.

#### Scenario: A public-view snapshot is not a valid write payload

- **WHEN** a caller replays an unmodified public-view snapshot of an accepted-submit master row
  back through the ordinary upsert path, where the public view has replaced object URIs with
  display placeholders
- **THEN** the write is rejected rather than laundering the placeholder into durable state.

### Requirement: Reconcile sacct scan windows are rendered in the host's local wall clock

The restart-reconciliation comment scan SHALL render its sacct page
boundaries in the host's local wall-clock representation of the
UTC-computed instants, because sacct interprets bare timestamps in the
host's local timezone: page arithmetic stays on the monotonic UTC axis,
and only the rendered `--starttime`/`--endtime` strings are converted, so
the scanned interval equals the intended interval on every host timezone
instead of being silently translated by the host offset (which on an
east-of-UTC host shifted the whole window into the past and made every
absence verdict for a job younger than the offset vacuous). The
per-session page freeze and the page-cache identity keyed by the rendered
strings keep their existing semantics, and on a UTC host the rendered
strings are byte-for-byte what they were before. On DST-observing hosts
the once-yearly fall-back hour renders an ambiguous local timestamp that
sacct's timezone-less interface may resolve up to an hour off, so the
coverage-complete gate can over-claim its scanned interval by at most one
hour once a year (inherent to sacct, not to this conversion;
spring-forward is safe because a UTC-to-local conversion never emits a
skipped wall clock, and adjacent page boundaries sit twelve hours apart
so rendered page keys can never collide).

#### Scenario: an east-of-UTC host scans the intended window

WHEN the reconcile comment scan runs on a host east of UTC
THEN the rendered page boundaries are the local wall-clock forms of the
UTC page instants, so a job submitted minutes ago falls inside the newest
page instead of beyond it

#### Scenario: a UTC host renders the same strings as before

WHEN the host timezone is UTC
THEN every rendered page boundary string is byte-for-byte identical to
the pre-change output

#### Scenario: page freeze and cache identity are unchanged

WHEN a querier session renders its pages under any host timezone that
stays stable for the session's duration
THEN the page set is frozen once per session and the page-cache keys
deduplicate exactly as before (a mid-session timezone change re-renders
the same frozen UTC page to a different key, costing only a redundant
sacct re-query — never a wrong verdict)

### Requirement: Comment-based absence proof requires proven comment accounting capability

The restart-reconciliation comment capability probe SHALL classify one querier instance as comment-storing, explicitly comment-less, or unknown. A present `AccountingStoreFlags` line containing `job_comment` is comment-storing; a present line explicitly lacking that token, including `(null)`, is explicitly comment-less; probe execution failure or an absent `AccountingStoreFlags` line is unknown. The probe SHALL log execution failure differently from an explicit missing flag. The accepted-submit contract-version check SHALL still run before capability classification.

For a comment-storing cluster, exact-comment owner/global queries, coverage proof, confirmed absence, and retry-permission behavior SHALL remain unchanged. The global-visibility gate SHALL continue to apply to every exact-comment query scope it guarded before this change, and the existing raise-priority order after the contract-version check SHALL remain unchanged.

For an unknown cluster, and for legacy or non-forecast queries on an explicitly comment-less cluster, the querier SHALL raise its transient query-unavailable error with reason class `comment_accounting_unproven` before issuing any `sacct` command. Restart reconcile SHALL emit `action=query_unavailable`, keep the row reserved and unbound, and never record an absence conclusion.

Only an explicitly comment-less cluster and a current accepted-submit forecast cohort with a strict UTC `submission_attempt_started_at` plus non-empty expected Slurm user and account MAY enter the conservative fallback. The fallback SHALL issue one name-scoped accounting query for `nhms_forecast`, exact user/account, and the interval from the immutable attempt anchor through one frozen query-end instant. It SHALL render `--starttime` and `--endtime` in host-local wall-clock strings using the same rule as the existing comment query, request `JobID,JobName,State,ExitCode,Comment,User,Account,Submit,SubmitLine` (`SubmitLine` last, parsed as the rejoined remainder of the `|`-split row because a command line may itself contain `|`), and use the existing shared byte, logical-row, and whole-query timeout budget. The parser SHALL interpret a timezone-less Slurm `Submit` value in the same host-local timezone before converting it to UTC, reject a missing or unparsable Submit value on an otherwise eligible forecast/owner row as transient query-unavailable evidence, reject a submit instant outside the closed attempt window, validate exact owner/account and forecast-family job name before candidate classification, normalize accepted forecast array and step ids to a bare numeric master id, apply the submit-line key rule below, and retain at most two distinct counted masters because only zero, unique, and ambiguous classifications are required. Forcing, batch/extern, and unrelated job names SHALL be ineligible and SHALL NOT become identity-mismatch candidates or malformed-Submit evidence.

An eligible row's submit-line key SHALL be the single distinct value of the whitespace-delimited `--comment=<value>` tokens in its `SubmitLine`; a missing or empty `SubmitLine`, no such token, or two or more distinct values yield no key. A master's key SHALL be known only when every eligible row of that master yields the same key; otherwise the master's key is unknown. Match basis `submitline_exact` SHALL apply only when every eligible master in the window has a known key; the parser SHALL read every row of the bounded result set and SHALL decide the basis over all eligible masters (it SHALL NOT stop early), so an unknown-key master anywhere in the output forces `name_window_count`; the two-master cap bounds only the retained masters. Under `submitline_exact`, a master whose key differs from the reservation's `nhms_idem:<idempotency_key>` comment is provably another submission and SHALL be excluded before the two-master cap: it SHALL NOT count toward ambiguity or identity-mismatch evidence. Exclusion applies only to eligible rows whose Submit parsed, because the key is read after Submit: a missing or unparsable Submit on an owned forecast-family row remains malformed-Submit transient denial regardless of that row's submit-line key; exactly one remaining master is a unique candidate, and two or more remaining masters are a genuine duplicate submission that SHALL stay `ambiguous_fallback_match`. When any eligible master's key is unknown, no master SHALL be excluded and the pre-existing count-only classification SHALL apply to all eligible masters with match basis `name_window_count`, so a known-foreign master plus an unknown-key master remains `ambiguous_fallback_match`. The submit-line key SHALL NOT be consulted on comment-storing or unknown-capability clusters.

Exactly one fallback master MAY bind only after all remaining durable/runtime/ownership identity gates pass and durable claimant exclusivity is proven atomically. A bare Slurm master id already bound to any other active current accepted-submit master SHALL NOT bind. Every newly bound attempt SHALL persist immutable `slurm_binding_source`: `gateway_submit` for an ordinary successful submit commit, `slurm_exact_comment` for exact-comment recovery, or `slurm_name_window_unique` for name-window fallback recovery. Only accounting evidence MAY populate `slurm_accounting_submitted_at`; a successful name-window fallback bind SHALL require and persist its parsed strict-UTC sacct `Submit`. These attempt-scoped binding fields SHALL survive defer and terminal projection transitions and SHALL clear only when reclaim starts a new attempt. Existing `submitted_at` SHALL retain its gateway acceptance/commit-time semantics and SHALL NOT be used as canonical Slurm accounting `Submit` evidence.

A settled sibling master with the same numeric id SHALL be treated as recycled only when it has provenance-compatible strict-UTC `slurm_accounting_submitted_at` and that canonical instant differs from the new candidate. Equal canonical Submit, missing/malformed canonical Submit, `gateway_submit`, or exact-comment history without canonical accounting Submit SHALL block fail-closed. A later transition that reasserts `matched_bound` SHALL restore the legal current `reconciliation_source` from immutable `slurm_binding_source` and SHALL NOT replace fallback provenance with a factory-default exact-comment source.

Direct master projections MAY identify bounded source/cycle candidates, but canonical cycle authority SHALL decide occupancy so a stale, damaged, missing, or valid-but-wrong-kind projection cannot fabricate or hide an owner. Source/cycle discovery SHALL derive from the safe master filename before payload-kind checks; a decoded payload MAY assist no-lineage compatibility but SHALL NOT suppress canonical replay. Inventory cleanup SHALL restore a missing bounded flat locator from canonical authority before pruning a terminal anchor; first-migration backfill SHALL preserve a handoff anchor until that restore completes. Under concurrent cleanup, migration, and bind attempts, a fallback SHALL therefore observe either the canonical anchor or the bounded locator, never vacancy caused only by a derived-projection crash. For a candidate with match basis `name_window_count`, a candidate whose submit instant falls inside another current reserved-unbound forecast attempt's window for the same expected Slurm user/account SHALL have more than one durable claimant and SHALL NOT bind for any claimant; every claimant stays fail-closed regardless of reconcile iteration order or concurrent source/cycle writers. For a candidate with match basis `submitline_exact`, the durable claimants SHALL be only the current reserved-unbound forecast attempts whose own idempotency comment equals the candidate's submit-line key; an overlapping-window attempt with a different idempotency comment SHALL NOT be a claimant for that candidate. The typed commit SHALL receive the proven submit-line key and SHALL refuse, with zero journal bytes written, a commit whose key differs from the committing reservation's own idempotency comment. Active-owner and same-accounting-incarnation occupancy gates apply unchanged to both bases. Only a candidate with one current reserved claimant, no other durable owner of the same accounting incarnation, and all remaining identity gates passing MAY bind. The two reserved comment gates SHALL treat an empty accounting comment as not stored on this fallback path; a present comment different from the reservation's idempotency comment remains fatal at both gates. A successful fallback bind of either match basis SHALL atomically persist `reconciliation_source=slurm_name_window_unique`, `reconciliation_decision=matched_bound`, the matched bare Slurm id, `slurm_binding_source=slurm_name_window_unique`, and canonical `slurm_accounting_submitted_at`. `slurm_name_window_unique` SHALL be accepted only for `matched_bound`; every other current durable accounting decision remains `slurm_exact_comment` sourced without erasing immutable binding provenance.

Every unsuccessful fallback SHALL remain fail-closed and SHALL preserve the durable #1564 held authority tuple byte-for-byte: `status=reserved`, no `slurm_job_id`, `reconciliation_source=slurm_exact_comment`, `reconciliation_decision=accounting_unavailable`, and `reconciliation_reason_class=comment_accounting_unproven`. If that tuple is not yet present on the first pass, the only permitted durable write is its attempt-scoped establishment; no unsuccessful fallback may write a bind, status demotion, retry permission, identity-mismatch transition, or identity-blocked streak. Pass evidence SHALL distinguish the cases as follows:

- zero eligible masters: `action=fallback_no_match`, `match_count=0`;
- two or more distinct eligible masters: `action=ambiguous_fallback_match`, `match_count=2` (the bounded “at least two” value);
- one eligible master that fails a remaining identity gate: `action=identity_mismatch_blocked`, `match_count=1`;
- process/timeout/byte/row failure: `action=query_unavailable` with the existing bounded-query reason class;
- missing or unparsable Submit evidence: `action=query_unavailable`, `reconciliation_reason_class=fallback_submit_unparsable` in pass evidence only.

Every fallback outcome that classified at least one remaining master SHALL additionally carry the pass-evidence-only key `fallback_match_basis` (`submitline_exact` or `name_window_count`) on its `restart_reconcile.reserved_unbound.outcomes[]` entry, including a successful bind; the key SHALL NOT be persisted on the durable row.

The comment-unproven and unsuccessful-fallback outcome family deliberately SHALL NOT converge automatically: it SHALL NOT increment `identity_blocked_streak`, SHALL NOT enter the identity-mismatch release ladder, and SHALL NOT create any automatic absence/release exit. On a comment-less cluster, only a uniquely proven live job binds; row-scoped confirmed-dead disposal remains the documented guarded operator action.

#### Scenario: an explicitly comment-less cluster binds one unique owned candidate

- **WHEN** `AccountingStoreFlags=(null)`, a current forecast reservation has an immutable attempt anchor and exact expected user/account, and the bounded name-window query yields one in-window master with an empty comment that passes every remaining identity gate
- **THEN** the reservation binds that master exactly once with source `slurm_name_window_unique`, decision `matched_bound`, and the matched bare Slurm id

#### Scenario: ambiguity never binds or changes disposal authority

- **WHEN** the fallback query yields at least two distinct owned in-window forecast masters
- **THEN** pass evidence reports `ambiguous_fallback_match` and `match_count=2`, the row stays reserved and unbound, and the durable comment-unproven held tuple remains byte-for-byte valid for guarded operator demotion

#### Scenario: overlapping reserved attempts cannot claim one master

- **WHEN** one otherwise eligible master has a submit instant inside the attempt windows of two current reserved-unbound forecast masters with the same expected Slurm user/account
- **THEN** neither claimant binds the master, both rows stay reserved and unbound under the durable held tuple with streak zero, and the result is independent of row iteration or source/cycle lock order

#### Scenario: an already-bound master cannot be claimed again

- **WHEN** an otherwise eligible fallback master id is already bound to another active current accepted-submit master in any source or cycle
- **THEN** the reserved claimant cannot bind that id and stays under the durable held tuple, even when its own accounting query contains no second master

#### Scenario: terminal history distinguishes accounting incarnations only with canonical provenance

- **WHEN** a settled sibling carries the same numeric Slurm id and a provenance-compatible canonical `slurm_accounting_submitted_at`
- **THEN** canonical cycle authority blocks the fallback when that instant equals the candidate Submit and permits a recycled id only when the two canonical instants differ

#### Scenario: gateway time or missing accounting Submit cannot prove recycle

- **WHEN** a settled same-id sibling was bound by an ordinary gateway submit or exact-comment recovery without canonical `slurm_accounting_submitted_at`, even if its legacy `submitted_at` differs from the candidate Submit
- **THEN** the candidate stays held fail-closed; gateway acceptance time, microsecond formatting, absent provenance, and mixed provenance SHALL NOT be interpreted as numeric-id recycling

#### Scenario: terminal projection preserves original fallback bind provenance

- **WHEN** a name-window fallback-bound row passes through incomplete coverage, defer, and later complete terminal `matched_bound` projection
- **THEN** its immutable `slurm_binding_source` and canonical `slurm_accounting_submitted_at` survive, and the current matched-bound source is restored to `slurm_name_window_unique`; an exact-comment/gateway sibling remains exact-comment sourced

#### Scenario: derived projection failure cannot erase an accounting incarnation

- **WHEN** a terminal canonical master owns the candidate's exact `(Slurm id, canonical accounting Submit)` incarnation but its derived flat projection is stale, damaged, missing, or replaced by a valid legacy/candidate payload during steady-state cleanup, first migration, crash-resume, or a concurrent bind
- **THEN** safe filename identity still triggers canonical cycle replay, cleanup/migration preserves an anchor-to-flat locator handoff under journal-global serialization, canonical authority blocks the fallback, and no payload kind or ordering may bind the same incarnation twice

#### Scenario: concurrent sibling-source submissions bind by exact submit-line key

- **WHEN** an explicitly comment-less cluster holds the gfs and IFS reservations of one pass whose attempt windows both contain the two accepted forecast arrays, each array's `SubmitLine` carries `--comment=nhms_idem:<that source's key>`, and every remaining identity gate passes
- **THEN** each reservation excludes the other source's array, binds its own array exactly once with `reconciliation_source=slurm_name_window_unique`, `reconciliation_decision=matched_bound`, and pass evidence `fallback_match_basis=submitline_exact`, independent of reconcile iteration order

#### Scenario: a wide window with many foreign masters still binds the exact key

- **WHEN** the attempt window contains many other owned `nhms_forecast` masters whose submit-line keys all differ from the reservation comment and exactly one master whose key equals it
- **THEN** the foreign masters are excluded before the two-master cap and the equal master binds with basis `submitline_exact`

#### Scenario: two masters carrying the same key stay ambiguous

- **WHEN** two distinct in-window masters both carry a submit-line key equal to the reservation comment
- **THEN** pass evidence reports `ambiguous_fallback_match`, `match_count=2`, `fallback_match_basis=submitline_exact`, nothing binds, and the durable held tuple is preserved byte-for-byte

#### Scenario: an unknown submit-line key keeps count-only semantics

- **WHEN** at least one eligible in-window master has a missing, empty, key-less, internally inconsistent, or multi-valued `SubmitLine`, including a window holding one known-foreign-key master and one unknown-key master
- **THEN** no master is excluded, classification (except that a missing or unparsable Submit on any owned forecast-family row now yields transient `fallback_submit_unparsable` because every eligible row is read), durable claimant exclusivity, and the durable held tuple behave as before this change, and pass evidence only gains `fallback_match_basis=name_window_count`, so two eligible masters stay `ambiguous_fallback_match` and an overlapping reserved sibling still blocks the bind

#### Scenario: the typed commit refuses a key that is not the reservation's own

- **WHEN** a `submitline_exact` commit is attempted with a submit-line key different from the committing reservation's idempotency comment
- **THEN** the commit is refused and zero journal bytes are written

#### Scenario: an exclusive claimant still binds

- **WHEN** one in-window master has exactly one current reserved claimant, no other current accepted-submit master owns its id, and every remaining identity gate passes
- **THEN** that claimant alone binds the master with source `slurm_name_window_unique`

#### Scenario: no fallback match is not an absence proof

- **WHEN** the explicitly comment-less fallback yields zero eligible masters, including a result set containing only forcing, batch/extern, or unrelated job names
- **THEN** pass evidence reports `fallback_no_match` and `match_count=0`, the row stays reserved and unbound, and no retry permission, identity-mismatch transition, or reservation-lost transition is written

#### Scenario: present-but-different comment remains fatal at both gates

- **WHEN** the unique name-window candidate carries a non-empty comment that differs from the reservation comment
- **THEN** both the reserved identity check and final bind guard refuse it, pass evidence reports `identity_mismatch_blocked` with `match_count=1`, and no bind/status/retry/streak write occurs beyond establishing the held tuple if needed

#### Scenario: fallback runtime identity failure stays held

- **WHEN** an explicitly comment-less query yields one exclusive candidate but the reservation's genuine runtime identity is missing or present-but-different
- **THEN** the candidate does not bind, pass evidence reports `identity_mismatch_blocked` with `match_count=1`, the durable held tuple remains valid, and repeated passes keep `identity_blocked_streak=0` without automatic release

#### Scenario: incomplete ownership cannot enter fallback

- **WHEN** the current reservation lacks expected user or account, or the candidate lacks or disagrees with either value
- **THEN** no name-window candidate binds and the row remains reserved and unbound under the durable held tuple

#### Scenario: malformed Submit evidence is transient denial

- **WHEN** an otherwise eligible name-window row has missing, unparsable, or out-of-window Submit evidence
- **THEN** it cannot bind or prove absence; unparsable evidence reports pass-only reason `fallback_submit_unparsable`, and the durable held tuple remains unchanged

#### Scenario: the attempt window is closed at both endpoints

- **WHEN** an otherwise eligible candidate's host-local Submit instant converts exactly to the immutable attempt anchor or frozen query-end
- **THEN** the instant is in-window, while an instant before the anchor or after the query-end is ineligible and cannot bind

#### Scenario: bounded query failure is transient denial

- **WHEN** fallback accounting exceeds the existing byte, logical-row, or whole-query timeout bound, or the subprocess fails
- **THEN** pass evidence reports `query_unavailable` with the applicable existing bounded-query reason, and no bind or absence transition occurs

#### Scenario: unknown capability remains query-free

- **WHEN** `scontrol` fails or its output omits `AccountingStoreFlags`
- **THEN** pass evidence reports `query_unavailable` / `comment_accounting_unproven` before any `sacct`, and name-window fallback is not attempted

#### Scenario: a comment-storing cluster is unchanged

- **WHEN** the probe proves `AccountingStoreFlags` includes `job_comment`
- **THEN** owner/global exact-comment queries page `sacct` exactly as before, owned matches bind with source `slurm_exact_comment`, and a coverage-complete confirmed absence past grace may still permit retry

#### Scenario: the probe runs once per querier instance

- **WHEN** one querier instance serves multiple queries in a session
- **THEN** capability classification executes at most once and its verdict is reused; rebuilding the querier on the next pass re-probes transient unknown state

### Requirement: Journal existence probes SHALL enforce filesystem containment before declaring absence

Every existence probe over the file orchestration journal tree (segment slot probes, sequence-floor file probes, and latest-directory probes) SHALL resolve the probed path with the same no-follow containment discipline as the hardened readers: a symlink in any parent component, or a symlink occupying the probed slot itself, SHALL fail loud as `file_journal_unreadable` instead of being reported as "absent" (or being silently skipped) — on every public surface, read or write, that reaches the probes, with exactly the exception type and fate that a hardened-reader fault (such as a corrupt journal file) already has on that same lane: a probe-detected containment fault is never softer than a reader fault and never introduces a new exception type at any public boundary. Genuine absence — the probed entry missing under a chain of real directories, including a wholly uninitialized journal tree — SHALL still be reported as absent, and failed writes SHALL leave zero bytes written. Every cache the cycle-rows recompute consults SHALL judge the identity of its source files under this same discipline — the cycle-rows cache and the direct-jobs cycle cache alike: every stat that feeds either fingerprint — segment slots, event-log slots, the latest-directory listing, the by-cycle direct partition, the flat direct root, and the direct-jobs cache's own stats of the flat root and the by-cycle partition — SHALL resolve through the containment-aware probe, so that a real empty directory and a symlinked parent no longer fingerprint alike in any cache. A containment fault observed while fingerprinting SHALL yield a fingerprint that can neither match a cached entry nor be stored, in whichever cache observed it, and, for a parent component swapped for a symlink on a path the recompute reads, the recompute SHALL reach the same containment fault, the same reason and the same lane fate a cold instance reports on that leg (a transient stat fault the recompute does not reproduce yields uncached rows, not a new token). The token is the one raised by whichever hardened reader first reaches the tampered path, not a property of the leg alone: `file_journal_unreadable` for the segment and event-log legs in every lane and for the latest-directory leg of a model-scoped read; `file_journal_unsafe_scanned_entry` for the latest-directory leg of a cross-model read (`model_id` unset, which lists the directory through the scanned-entry discipline) and for the by-cycle direct partition and the flat direct root in every lane. A warm instance SHALL NOT keep serving a previously legal empty read after a parent component is swapped for a symlink — including when the swap leaves no child for the recompute to find, so that a bare absence stat would have compared equal before and after — and a cold instance, a warm instance and — for a parent component swapped for a symlink, the directory granularity its containment probe covers — the write-window owner SHALL give one answer for one tree; the directories-only limit stated in the cycle-write-window ownership requirement — any leaf-level change during the window, a symlink swap included — is unchanged by this. Genuine absence SHALL still fingerprint as absence, so an untouched empty directory remains a cacheable legal empty read in every cache.

#### Scenario: Symlinked parent with missing cycle file fails loud on read

- **WHEN** `journal/<source>` (or any parent component) is a symlink whose
  target directory does not contain the requested cycle's segment files
- **THEN** the public cycle read raises `file_journal_unreadable` instead of
  returning an empty record list

#### Scenario: Sequence floor probe under a symlinked parent fails loud

- **WHEN** the next-sequence computation probes segment or latest paths whose
  parent component is a symlink
- **THEN** the enclosing public write method fails loud with
  `file_journal_unreadable` instead of silently skipping the slot and
  underestimating the sequence floor

#### Scenario: Symlink occupying a probed slot fails loud

- **WHEN** a segment slot or sequence-floor path is itself a symlink
- **THEN** the operation fails loud with `file_journal_unreadable` (the error
  may originate in the probe or the hardened reader — the reason token, not
  the origin or message, is the contract)

#### Scenario: A write that silently no-opped under a symlinked parent now fails loud

- **WHEN** a public journal write method whose empty probe result previously
  made it succeed as a silent no-op (for example marking a job permanently
  failed) runs against a symlinked journal parent
- **THEN** it fails loud with `file_journal_unreadable` instead of reporting
  success

#### Scenario: Probe faults are exactly as loud as reader faults on swallow lanes

- **WHEN** an internal lane that already absorbs hardened-reader journal
  errors (returning a partial or empty result) encounters a probe-detected
  containment fault
- **THEN** the observable result is identical to that lane's existing
  behavior for an unreadable journal file — the fault is neither swallowed
  earlier than a reader fault would be, nor does it introduce a new silent
  hole

#### Scenario: Genuine absence under real directories stays a legal empty read

- **WHEN** every path component up to the missing entry is a real directory,
  or the journal tree for the source is wholly uninitialized (cold start)
- **THEN** the cycle read returns an empty list and the next-sequence
  computation returns the base sequence, exactly as before

#### Scenario: Write surfaces fail in parity with reader faults, writing nothing

- **WHEN** an append or any other public journal write targets a path whose
  parent component is a symlink (the probes now detect the fault upstream of
  the actual write)
- **THEN** the write fails closed with `file_journal_unreadable`, carried by
  the same exception type a reader fault already surfaces on that lane, with
  zero bytes written — and pre-existing reader-raised errors on the write
  path keep their current propagation unchanged

#### Scenario: A warm cache entry does not survive a parent-symlink tamper

- **WHEN** a long-lived repository instance has cached a legal empty read for a
  cycle, and afterwards `journal/<source>` or `pipeline-events/<source>` is
  replaced by a symlink to an empty decoy directory (the latest-directory and
  direct-partition legs have their own token scenarios below)
- **THEN** the same instance's next cycle-rows read for that cycle raises
  `file_journal_unreadable` instead of serving the cached empty result, and
  each public read built on it takes that fault's existing lane fate (for
  example `candidate_state` returns the blocked candidate state carrying
  reason `file_journal_unreadable`)

#### Scenario: A cold and a warm instance agree on a tampered tree

- **WHEN** one instance cached the cycle before the tamper, another instance
  is created after it, and the recompute for that read reads the tampered
  path
- **THEN** both report the same fail-loud outcome — the same containment token,
  reason and lane fate — for the same public read, whichever cache the
  recompute would otherwise have been served from

#### Scenario: Direct-partition legs fail loud with their own containment token

- **WHEN** a warm instance cached a cycle and the by-cycle direct partition's
  per-source directory, or the flat direct root itself, is then replaced by a
  symlink to a decoy that the recompute reads
- **THEN** the next read reports `file_journal_unsafe_scanned_entry`, exactly
  as a cold instance does on the same tree

#### Scenario: The direct-jobs cycle cache does not serve across a by-cycle partition swap that leaves no child

- **WHEN** a warm instance cached a legal empty direct listing for a cycle and
  `pipeline-jobs/by-cycle/<source>` is then replaced by a symlink to a decoy
  directory that, like the original, holds no `<cycle>` child — so a bare
  absence stat of `<cycle>` would compare equal before and after
- **THEN** the next public read on that instance reports
  `file_journal_unsafe_scanned_entry` exactly as a cold instance does, for a
  model-scoped read, a cross-model read (`model_id` unset) and a read by the
  thread that owns the cycle write window alike, and the direct-jobs cache
  holds no entry computed under the tamper

#### Scenario: The latest-directory leg reports the token of the reader that reaches it

- **WHEN** a warm instance cached a cycle and the `latest/<source>/<cycle>`
  directory is then replaced by a symlink to a decoy
- **THEN** a model-scoped read reports `file_journal_unreadable` and a
  cross-model read (`model_id` unset) reports
  `file_journal_unsafe_scanned_entry`, each exactly as a cold instance does for
  the same read

#### Scenario: A fingerprint that observed a containment fault is never stored

- **WHEN** fingerprinting a cycle observes a containment fault on any path it
  stats, in the cycle-rows cache or in the direct-jobs cycle cache
- **THEN** no entry is stored in that cache for that read, so a later identical
  fingerprint cannot compare equal to it and serve rows computed under the
  tamper

#### Scenario: An untouched empty directory stays a cacheable legal empty read

- **WHEN** the cycle's directories are real and simply hold no records,
  including a real by-cycle partition with no `<cycle>` child
- **THEN** the read returns an empty result and a second read is served from
  the cache — the direct-jobs cycle cache included — without re-reading disk,
  exactly as before

### Requirement: Cohort terminal projection receives the master Slurm identity explicitly from its caller

The forecast-cohort terminal projection SHALL receive the master Slurm
identity as an explicit caller-supplied argument — the submit/poll leg
supplies the gateway job's Slurm id and the resume leg supplies the
pipeline row's recorded `slurm_job_id` — never by sniffing an id off
whatever dictionary shape the caller happens to hold, because the resume
leg's terminal dictionary is a pipeline row whose `job_id` is the
pipeline job id, and sniffing it fed the identity-mismatch guard a value
that can never equal the stored Slurm id: every already-terminal
resume-path projection was silently skipped (an idempotent no-op) or
mis-recorded as an identity-pollution event (the non-terminal resume
sub-path polls first and already produced the correct value — the poll
echoes the requested id back, so the sniffed value equalled the bound id;
the fix unifies that sub-path onto the same explicit bound argument with
identical results). An empty or non-numeric
supplied identity on the projection path SHALL fail closed with a
distinct, attributable error instead of degrading into an
unattributable failure. The identity-mismatch guard itself is
unchanged — it was correct and was being fed the wrong value.

#### Scenario: resume reconciles with the real Slurm identity

WHEN an already-terminal forecast-cohort pipeline row that still owes
its projection is resumed
THEN the projection receives the row's recorded Slurm id (not the
pipeline job id) and reconciles as matched-bound against the stored
identity — no identity-mismatch defer, no pollution event

#### Scenario: a settled master is never re-projected

WHEN a resumed forecast-cohort master is already terminal and its
recorded projections fully cover the cohort with terminal outcomes
THEN the resume pass does not re-enter the projection at all: the
durable row's outcome prevails over whatever this pass re-aggregates,
and the row's semantic fields stay byte-identical even when the fresh
aggregation disagrees with the stored one — and when the settled row has
no published log, the pass still publishes the log file to its
deterministic location (the row's log pointer stays unset until a typed
write for it exists)

#### Scenario: the submit leg is unchanged

WHEN the submit/poll leg records a cohort terminal outcome
THEN the projection receives the same gateway Slurm id as before the
change

#### Scenario: a missing identity fails loudly

WHEN the projection path is entered with an empty or non-numeric master
Slurm identity
THEN the call raises a distinct attributable error naming the pipeline
job and stage, rather than degrading into an unattributable downstream
failure

### Requirement: Journal read caches are safe under concurrent orchestration threads sharing one repository instance

The file journal repository's read-side caches SHALL tolerate concurrent
readers and writers on a single shared repository instance without
raising or corrupting cached values, because the production scheduler
hands one repository instance to every per-cohort orchestrator and fans
them out across a thread pool: cache population, lookup, and eviction
are mutually exclusive critical sections, and taking the cache mutex
never acquires the journal write mutex inside it (single lock order).
Single-threaded cache semantics are unchanged: identical keys observe
identical values and the eviction policy is untouched — only mutual
exclusion is added.

#### Scenario: concurrent cohorts hammer the shared caches

WHEN multiple orchestration threads concurrently read cycle rows and
journal files through one repository instance — including a concurrent
journal writer applying records — while cache eviction is continuously
triggered
THEN no thread observes a runtime iteration error or a torn cache
entry (a value not produced by any single store), and single-threaded
cache semantics are unchanged; cross-thread read freshness beyond this
is explicitly out of scope (the pre-existing ownership-blind
write-window staleness is declared, not fixed, by this change)

#### Scenario: single-threaded behavior is unchanged

WHEN the repository is used from a single thread
THEN cache hits, misses, and evictions behave byte-for-byte as before
the change

### Requirement: Display redaction placeholders SHALL NOT reach durable journal state through any write path

Object-URI display placeholders (`[object-uri]`, `[uri]`) are produced by public query projection so that callers never see raw object URIs, and a caller that round-trips a public row back into a write SHALL NOT launder those placeholders into durable state. The anti-laundering strip SHALL therefore be applied inside the single function through which journal records are constructed, rather than at individual write call sites, so that a write path added later inherits the guarantee instead of having to re-declare it. The strip SHALL act only on payloads supplied by a caller and SHALL NOT re-process the journal's own public rendering: the pipeline-event lane deliberately renders real paths and URIs into display placeholders as the durable public value, so that lane is stripped at its caller boundary — before the rendering — and the record constructor SHALL leave its already-rendered output intact. Consequently the event lane's structural guarantee is the weaker one, and an event write path that bypasses the caller boundary would carry no strip; that is a declared limit, not a covered case. A placeholder SHALL never be persisted as the literal placeholder text. Where the write path can decline — a guard that only overwrites when the caller supplied a value — a withheld value SHALL leave the persisted value untouched; where the write is unconditional, a withheld value SHALL resolve to the value already persisted on the row; and only where no value was previously persisted SHALL the durable result be `None`. The governing rule is single and uniform: **a withheld value never changes durable state**. The strip SHALL match a placeholder only as a whole value, never as a substring, so that placeholder text embedded inside a longer message survives. The strip SHALL remain narrowly scoped to the object-URI placeholder set: `[local-path]` and `[redacted]` are deliberately persisted evidence for runtime-root and secret redaction and SHALL continue to be stored verbatim. Where a durable write is already governed by a stricter remedy — the accepted-submit master row's frozen identity evidence, which rejects a divergent write loudly — that remedy SHALL continue to take precedence; silent withholding applies to the non-frozen evidence fields. Because the strip is idempotent, applying it both inside the record constructor and at a pre-existing outer call site is permitted and SHALL NOT change semantics — this mirrors the existing placement of the sibling durable-error-message sanitizer.

#### Scenario: A cohort projection write cannot launder a placeholder

- **WHEN** the accepted-submit cohort terminal projection writes a row whose evidence field carries an object-URI placeholder, through either the batched projection path or the deferred single-row path
- **THEN** the durable journal record and the direct row file store `None` for that field — the row held no real value for it beforehand — and no literal placeholder text is persisted by either path. Where the row did already hold a real value, the withheld-value rule below governs and the real value survives instead, whether the write path declines the overwrite or resolves the withheld value against the row

#### Scenario: Deliberately persisted placeholders survive

- **WHEN** a durable payload carries `[local-path]` or `[redacted]`
- **THEN** those values are persisted verbatim, unchanged by the anti-laundering strip

#### Scenario: Stored literals are normalized only by ordinary writes, never by a sweep

- **WHEN** the journal already contains rows in which a literal placeholder was persisted before this change
- **THEN** no migration, backfill, or sweep rewrites them, and reading them is unchanged; a later ordinary write to such a row normalizes the stored literal to `None`, which is the intended remedy rather than a rewrite pass

#### Scenario: The journal's own public rendering is not stripped away

- **WHEN** the pipeline-event lane deliberately renders a real object URI into a display placeholder as the durable public value of an event record
- **THEN** that rendered placeholder is persisted intact, because the strip runs on the caller's payload upstream of the rendering and never re-processes the rendering's output

#### Scenario: Placeholder text inside a longer message survives

- **WHEN** a durable field's value merely contains placeholder text as a substring of a longer message
- **THEN** the value is stored verbatim, because the strip matches whole values only

### Requirement: A cohort master's explicit terminal mark SHALL keep its attribution while observational evidence keeps refreshing

`permanently_failed` and `cancelled` are externally assigned terminal truths, not values the cohort task projection can derive. When the projection encounters a master already carrying either status, it SHALL preserve that status instead of overwriting it with `succeeded`, `partially_failed`, or `failed`. For a `permanently_failed` row, the projection SHALL also preserve the error code and error message the row already carries; a row whose status says "permanently failed" while its attribution is rewritten on every reconcile pass is self-contradictory and SHALL NOT be produced. A `cancelled` row receives status stickiness only: its per-task projection and currently derived error family SHALL continue to update, because this requirement must not turn status preservation into a whole-row freeze or invent a new cancellation-attribution contract.

Observational evidence about the master Slurm job — completion time, exit code, log location — and `candidate_projections` SHALL continue to refresh under either sticky status. The projection-owned terminal domain SHALL remain exactly `succeeded`, `partially_failed`, and `failed`; pinning any of those values on its first computation would disable the projection rather than protect external truth. `submission_failed` and `reservation_lost` SHALL remain outside this projection through their existing submit-outcome, accounting-tuple, and reconcile-inventory gates: in particular a released reservation whose decision is valid only with `reservation_lost` SHALL NOT be rewritten through a `matched_bound` projection.

An evidence field SHALL be treated as supplied by the caller only when it carries a real value: a display placeholder is a withheld value, not an instruction to overwrite, and SHALL NOT displace a real value already persisted on the row. That rule SHALL hold on every durable write path that admits caller-supplied evidence — not only the cohort projection paths — because a placeholder that displaces a real value and is then withheld destroys evidence that survived before. A write path MAY be exempt only where the rule does not apply to it — where it never reads the persisted row, where its outcome comparison does not consider the field, or where the caller's value is by contract the authoritative one — and each such exemption SHALL be enumerated with its reason at the resolution helper, so that the exempt set is readable in one place rather than inferred from omissions.

#### Scenario: Attribution survives a later reprojection

- **WHEN** a cohort master marked `permanently_failed` is reprojected by a later resume or reconcile pass that derives a different error code
- **THEN** the persisted status, error code, and error message are all unchanged

#### Scenario: A cancelled master keeps cancellation while evidence refreshes

- **WHEN** a schema-valid accepted-submit master already persisted as `cancelled` is reprojected with complete task accounting
- **THEN** its durable status remains `cancelled`, while `candidate_projections`, completion time, exit code, log URI, and the currently derived error family update exactly as they do for the same unmarked projection

#### Scenario: Observational evidence still refreshes under the mark

- **WHEN** a reprojection of a `permanently_failed` master carries a real completion time, exit code, or log URI
- **THEN** those fields are updated on the durable row

#### Scenario: A withheld value does not displace a real one

- **WHEN** a reprojection carries an object-URI placeholder for a field whose durable row already holds a real object URI
- **THEN** the durable row still holds the real object URI afterwards — neither the placeholder nor `None` replaces it

#### Scenario: The deferred path protects a real value the same way

- **WHEN** a deferred cohort projection has already recorded a real log URI on a non-terminal row, and a later deferred pass for the same row carries an object-URI placeholder
- **THEN** the durable row still holds the real log URI, because the deferred path guards its evidence overwrite by the same rule as the batched path

#### Scenario: Derived terminal statuses are not made sticky

- **WHEN** a cohort master whose status is any of the three projection-derived terminal values is reprojected with a different task outcome and error code
- **THEN** its status and error family are overwritten as before, because those values remain owned by task projection

#### Scenario: Restart reconcile reports preserved cancellation truth

- **WHEN** complete restart accounting projects a supported historical accepted-submit master whose durable status is `cancelled`
- **THEN** the durable/public master and the operator-facing reconcile outcome both report `cancelled`, and no resubmission is triggered

#### Scenario: Projection-excluded terminal states keep their routing guards

- **WHEN** a current-contract master is `submission_failed` or `reservation_lost`
- **THEN** its existing submit-outcome/accounting and reconcile-inventory gates keep it out of complete task projection, so no `matched_bound` rewrite is attempted

#### Scenario: Stickiness produces no empty write

- **WHEN** stickiness suppresses the only field that would otherwise have changed — a unit-constructed geometry, since a production row reaching this path always carries a changed per-task projection alongside
- **THEN** the projection detects no change and writes no record

### Requirement: A write path SHALL compare the same value it persists, so replaying an identical call converges

Several durable write paths decide their outcome by comparing the row they are about to write against the row already persisted, answering "already recorded" when the two agree. That comparison is only meaningful if the value compared is the value that will be persisted. Because caller-supplied evidence is normalized on its way to durable state, the normalization SHALL be applied before the comparison, not only before the write — otherwise an unchanged replay compares a raw caller value against a normalized durable value, the two can never agree, and the path reports a change on every call.

Replaying an identical call SHALL therefore converge: the second and later calls SHALL report that the state is already recorded, SHALL NOT append a further durable record, and SHALL NOT consume a further sequence number. A path that reports an applied change on every replay grows the journal without bound and drives it toward its segment and size limits. A path whose caller treats "already recorded" as success SHALL NOT instead report a conflict on replay, because a caller that reads a conflict as "not committed" will skip the follow-on work the first call earned.

#### Scenario: An identical replay carrying a withheld value converges

- **WHEN** a durable write path **that decides its outcome by comparison** is called twice with identical arguments in which an evidence field carries a display placeholder
- **THEN** the second call reports the state as already recorded, appends no further durable record, and consumes no further sequence number. A path that deliberately has no such comparison and appends on every call is outside this scenario

#### Scenario: A cancellation receipt replay stays committed

- **WHEN** a cancellation completion receipt carrying a withheld log location is delivered a second time for a row that already recorded it
- **THEN** the path answers "already recorded" rather than "conflict", so the caller still treats the cancellation as committed and does not drop its follow-on event

### Requirement: The journal's cache fast path SHALL be granted by cycle-write-window ownership, never by the mere fact that some thread holds the write lock

The cycle-rows cache serves a hit without revalidating its source files only inside a cycle write window. That fast path is safe because two rules hold **only for the thread that owns the window, and only for the cycle that window covers**: the cycle flock excludes other writers for that cycle, and every append invalidates every reachable cache key for that source/cycle so the next read recomputes from the newly committed journal bytes. The append hook SHALL NOT be understood as updating a reachable base cache entry in place; no such base key is produced by current readers, and invalidation followed by recomputation is the governing mechanism. The fast-path predicate SHALL therefore be true when and only when the calling thread is itself inside a write window for the very cycle being read, so that a thread which merely observes another thread's write in progress — or which reads a different cycle from inside a window — falls back to full source-file revalidation, exactly as it would in a single-threaded run. The predicate SHALL NOT be satisfied by holding a write lock taken for work that is not a cycle write: a lock held for reconcile-inventory maintenance takes no cycle flock and performs no cycle-cache invalidation, so it establishes neither rule and SHALL grant no fast path. Because the ownership marker is what grants the fast path, its lifetime SHALL be bounded by the same construct that opens the window and SHALL be cleared on every exit path including exceptions — including a failure raised while the window is being established, not only one raised from the work inside it — because a marker leaked past the window would hand a fast path to whatever unrelated task next reuses that thread identity. Only one construct SHALL set the marker, so that pairing is a structural property of that construct rather than a convention repeated across call sites. The window-entry wipe SHALL be treated as a correctness precondition rather than as a performance measure: the owner bypasses fingerprint validation for every hit, so without the wipe it could serve a pre-window entry that another process has already invalidated. Reads after the wipe may cache fingerprint-free entries during the window; a subsequent append invalidates them before the next read. The owner's fast path SHALL NOT be a tamper hole either: an owner hit skips the source-file fingerprint but SHALL still probe, under the containment discipline, the directories that feed its cycle rows, so a parent component swapped for a symlink during the window turns the hit into a recompute that fails loud with the containment token a cold read reports for that directory on that lane (`file_journal_unreadable` for the journal and event-log directories in every lane and for the latest directory of a model-scoped read; `file_journal_unsafe_scanned_entry` for the latest directory of a cross-model read with `model_id` unset, and for the by-cycle partition and the flat direct root in every lane). The probe detects containment faults on the probed directories only: any other change beneath them during the window — a leaf file added, replaced, removed or swapped for a symlink — is a stated limit of the fingerprint-free owner path, not a promise of this requirement; for a change that moves a probed directory's own stat identity — an entry added, removed, replaced by rename, or swapped for a symlink — the exposure is bounded to the window, because the owner's next append invalidates every reachable key for the pair and the first read after the window recomputes from disk; an in-place rewrite of an existing leaf's bytes under the flat `pipeline-jobs` root or the by-cycle partition is not detected by the direct-jobs cycle cache's directory-granular signature inside or after the window — the pre-existing granularity of that cache, not a promise of this requirement. The window-exit wipe, by contrast, is a performance measure and SHALL be scoped to the window's own `(source_id, cycle)` keys — every derived key for that pair, the base key included — so that entries other cycles populated during the window survive its exit; the window-entry wipe stays global.

#### Scenario: A non-owner thread revalidates instead of trusting a hit

- **WHEN** one thread is inside a cycle write window and another thread, sharing the same repository instance, reads cycle rows for a different cohort whose cached entry is stale
- **THEN** the reading thread revalidates the source files and returns freshly recomputed rows, never the stale cached rows

#### Scenario: The owner keeps its fast path

- **WHEN** the thread that owns a cycle write window reads cycle rows inside that window
- **THEN** the cached rows are served without computing a source-file fingerprint; only the containment probe of the directories that feed the cycle runs

#### Scenario: A window for one cycle grants nothing for another

- **WHEN** the thread that owns a write window for one cycle reads cycle rows for a different cycle
- **THEN** the read revalidates its source files, because the window's flock protects only its own cycle

#### Scenario: A lock held for non-cycle work grants nothing

- **WHEN** a thread holds the repository write lock for work that takes no cycle flock and runs no append hook
- **THEN** cycle-rows reads on any thread, including that one, still revalidate their source files

#### Scenario: The marker does not survive an exception in the window's body

- **WHEN** the body of a cycle write window raises
- **THEN** the ownership marker is cleared before the exception propagates, so a later task reusing the same thread identity gets no fast path

#### Scenario: The marker does not survive a failure while the window is opening

- **WHEN** establishing the window fails before its body is ever entered
- **THEN** the ownership marker is cleared just the same, because the thread identity is released back to the pool either way

#### Scenario: A non-owner read does not depend on cache-clearing granularity

- **WHEN** the cycle write window's cache clearing is disabled entirely and a thread that owns no window reads a different cycle
- **THEN** that read still returns correct values, because a non-owner read rests on revalidation rather than on eviction

#### Scenario: An owner read does depend on the window-entry wipe

- **WHEN** the same clearing is disabled and the window owner reads its own cycle, for which a pre-window entry was cached and then invalidated by another process
- **THEN** the owner would serve that stale entry — which is why the window-entry wipe is a correctness precondition and not a tunable

#### Scenario: An owner hit under a tampered parent fails loud

- **WHEN** the window owner has a cached entry for its own cycle and, between
  two of its in-window reads, a parent directory feeding that cycle is replaced
  by a symlink
- **THEN** the second read does not serve the cached rows; it recomputes and
  fails with the containment token a cold read reports for that directory

#### Scenario: The window-exit wipe leaves other cycles' entries intact

- **WHEN** cohort X's write window is open and, during it, an entry for a
  different cycle Y is populated on the same repository instance
- **THEN** after X's window exits, Y's entry is still cached and Y's next read
  makes no disk read, while every key for X's own `(source_id, cycle)` —
  including the base key — is gone

#### Scenario: The window-entry wipe is not narrowed

- **WHEN** a write window opens
- **THEN** the whole cycle-rows cache is cleared, regardless of which cycle the
  window covers, because the owner's fast path trusts any hit it finds

### Requirement: A journal read SHALL absorb a concurrent atomic replacement of the file it is reading, within a bounded number of attempts

The journal's durable writes replace files atomically, which changes the target inode; the hardened reader rejects an inode change observed between its pre-open stat and its post-open fstat. Those are the same event at that layer, so a perfectly normal concurrent write is otherwise reported as a containment failure and then fans out into inconsistent outcomes — a silently skipped submission on one read path, a fabricated running status on another, a whole-source submission failure on a third. A read issued through the repository's cached read chokepoint — the single helper every journal document and event-log read passes through — SHALL therefore retry when it fails solely because the target was replaced mid-open, because an inode change means a writer just finished and re-reading yields the newly committed content. The guarantee is scoped to that chokepoint deliberately, and SHALL NOT be read as a promise about a journal read that bypasses it: the retry is inherited by routing through the chokepoint, not by being a journal read, and a future read path that opens the primitive directly carries no retry. The retry SHALL be bounded by a named constant and SHALL carry no sleep, and once the attempts are exhausted the read SHALL fail exactly as it does today rather than degrading to an empty or default result. The retry SHALL be selected on a structured discriminator carried by the error, never by matching its message text. Every other refusal the hardened reader can raise — symlinked target, non-regular target, containment violation, a symlink appearing inside the open window — SHALL NOT be retried even once, so the reader's fail-closed behavior is unchanged for every case except the one that was never an attack signal.

#### Scenario: A replacement landing inside the open window is absorbed

- **WHEN** the target file is atomically replaced between the reader's pre-open stat and its open
- **THEN** the read retries and returns the content committed by the replacement

#### Scenario: A relentless writer still fails closed

- **WHEN** every attempt observes a fresh replacement
- **THEN** the read makes exactly the bounded number of attempts and then raises, rather than retrying without limit or returning a default

#### Scenario: Safety refusals are never retried

- **WHEN** the read fails because the target is a symlink, is not a regular file, escapes the containment root, or becomes a symlink inside the open window
- **THEN** exactly one attempt is made and the refusal propagates unchanged

#### Scenario: Retry selection reads a field, not a message

- **WHEN** a read failure carries the same human-readable message but not the structured replacement discriminator
- **THEN** it is not retried

#### Scenario: Two threads read and write the same cycle

- **WHEN** two threads share one repository instance and concurrently read and write the same cycle
- **THEN** the reads complete without a containment failure, so an end-to-end test no longer has to separate reader and writer onto different cycles to stay green

### Requirement: Cycle-scoped single-row journal lookups with fall-open on underivable keys

A single-row journal lookup SHALL read only the cycle that owns the row.
Concretely: the file journal's single-row lookup entrypoints whose argument
carries a derivable `(source_id, cycle)` — lookup by cycle id, by run id, by
idempotency key, and by job id — SHALL resolve that pair from the argument and
read only that cycle's record sources: that cycle's `latest/<source>/<cycle>` views, that
cycle's `journal/<source>/<cycle>` segments, and the direct records. That
narrowed replay SHALL NOT read any other cycle's files.

This requirement is scoped to that narrowed replay deliberately, and SHALL NOT
be read as a promise about every read reachable from these entrypoints. It does
bind every reader of the unpartitioned flat direct directory: the filename rule
stated below SHALL have exactly one definition, shared by reference, so that a
second reader of that directory cannot be corrected independently of the first
or left uncorrected. A reader that establishes a row's identity from record
**content** SHALL retain that content check; the filename rule is a prefilter
ahead of it, not a replacement for it.

The narrowed read SHALL be a restriction of the input set only. Its result
SHALL be identical to the result of the whole-tree scan filtered by the same
key: the same rows, resolved by the same last-write-wins merge, in the same
order, and raising the same error for a blocked or unreadable row. Any flag
that governs whether direct records participate SHALL retain its meaning
unchanged in the narrowed read.

The narrowing SHALL derive the on-disk source directory by normalising the
source token parsed from the key, because run identifiers spell the source in
lower case while the on-disk directory casing is the normalised casing and
differs per source. A lookup whose key spells the source in a different case
from its directory SHALL still resolve the row.

When the `(source_id, cycle)` pair cannot be derived with certainty — an
unrecognised identifier shape, an unparseable cycle token, or an unknown source
— the entrypoint SHALL fall back to the whole-tree scan and return its answer.
It SHALL NOT return "not found" on a derivation failure. A narrowed lookup that
misses an existing row is silent and unsafe, whereas the fallback is merely as
slow as the prior behaviour.

That fallback is bounded by the journal's aggregate record budget, and on a
production-sized tree the budget is reached before the scan completes, so the
fallback SHALL be treated as a lane that can refuse rather than as one that is
merely slow. A whole-tree replay that exhausts the budget SHALL carry evidence
naming the read lane it was refused on, so that a whole-tree refusal is
distinguishable from a cycle-scoped refusal that reports the same reason token
and the same field. The refusal SHALL NOT be avoided by raising the aggregate
record budget: the budget bounds read work rather than result size, and a
larger default only moves the point at which a larger tree reaches it.

The single-row and by-cycle/by-run query entrypoints named by this requirement
— lookup by idempotency key, by job id, by cycle id, by run id and by scheduler
job id — convert such a refusal into a synthetic row, and that row SHALL NOT be
presented as an ordinary running job. (Blocked-read sentinels produced by other
surfaces — the active scheduler-job listing and the blocked candidate-state
projection — are outside this
requirement and keep their own vocabulary, because their consumers adjudicate
on different allowlists.) The synthetic row SHALL remain
present (never absent, never an empty result) and SHALL remain non-terminal, so
that every caller which treats a non-terminal row as an in-flight job keeps
refusing to schedule, reserve or reuse against an unread journal; and its
status SHALL name the blocked read rather than borrow the vocabulary of a job
that is actually running. The blocked read SHALL stay identifiable by the
structured marker the readers already key on, and the identifiers the row
carries SHALL be unchanged by this requirement.

An entrypoint whose argument carries no derivable cycle SHALL keep the
whole-tree scan, with its semantics unchanged.

The by-cycle direct partition SHALL NOT be used as the sole record source for
any of these lookups, because it holds only the subset of rows that are current
accepted-submit candidate rows; every other row, including cohort master rows
and rows from non-forecast stages, is written outside it, in an unpartitioned
flat directory.

When a cycle-scoped read of that flat direct directory happens, it SHALL filter
by file name rather than read the directory in full, because the directory
retains a row per job for all retained history and reading it whole would leave
the lookup's cost growing without bound. This obligation binds every
cycle-scoped reader of that directory, not only the narrowed replay, and the
filter SHALL be a single shared definition rather than a per-reader copy. The
comparison SHALL normalise the source token before comparing, because the
callers spell the source in both the run-identifier casing and the on-disk
casing, and a raw comparison would skip every file of a source passed in the
other case. A file SHALL be skipped only when its name resolves to a
`(source_id, cycle)` other than the one being looked up. A file whose name does not resolve to a `(source_id,
cycle)` at all SHALL be read, so that the filename filter fails toward reading
too much rather than toward missing a row.

The filename rule above and the whole-tree parity guarantee stated earlier are
in tension for exactly one input: a flat direct file whose name resolves to a
`(source_id, cycle)` that contradicts the row's own content. The filename rule
governs that case — such a file SHALL be skipped — and the parity guarantee is
correspondingly read as holding for rows whose file name agrees with their
content. That agreement SHALL be enforced at the write boundary: when a row's job
identifier resolves to a `(source_id, cycle)`, a pipeline-job write whose row
carries a different source or a different cycle SHALL be rejected with
`file_journal_job_id_scope_mismatch` before any byte of that write — journal
record or direct file — reaches disk, with evidence naming the expected and the
actual pair. The comparison SHALL normalise the source on both sides and compare
the cycle in its canonical segment form. A job identifier that does not resolve
to a pair SHALL be accepted exactly as before, so the fall-open rule above is
unchanged. The read-side identity validation SHALL NOT decompose the job
identifier, so a historical row that pre-dates the gate is not turned into a
replay fault. A file introduced onto disk by any means other than these writers
remains outside the parity guarantee, with the whole-tree scan as the recovery
path.

#### Scenario: A lookup by cycle id reads only that cycle's files

- **WHEN** a single-row lookup is issued with a key from which
  `(source_id, cycle)` is derivable, against a journal holding records for many
  cycles and both sources
- **THEN** the lookup opens no file belonging to any other cycle
- **THEN** the rows it returns are identical — in content, merge resolution, and
  order — to those the whole-tree scan returns when filtered by that key.

#### Scenario: A cohort master row is still found after narrowing

- **WHEN** the row that answers the lookup is a cohort master row or a row from
  a non-forecast stage, which is not written into the by-cycle direct partition
- **THEN** the narrowed lookup still returns it, because it reads that cycle's
  view and journal record sources and not the direct partition alone.

#### Scenario: A lookup by job id reads only that cycle's files

- **WHEN** a lookup is issued by a job id whose shape encodes a source and a
  cycle, and the direct record for it is absent so the lookup must fall through
  to a record replay
- **THEN** the replay reads only that cycle's record sources
- **THEN** it returns the same row the whole-tree replay would have returned
- **THEN** whether direct records participate in that replay is governed by the
  same flag, with the same meaning, as before this change.

#### Scenario: An unrecognised flat direct file name is read, not skipped

- **WHEN** the flat direct directory holds a file whose name does not resolve to
  any `(source_id, cycle)`
- **THEN** the lookup reads that file rather than skipping it
- **THEN** a file whose name resolves to a different `(source_id, cycle)` than
  the one being looked up is skipped.

#### Scenario: A malformed flat direct file of another cycle does not block this one

- **WHEN** the flat direct directory holds an unreadable or malformed file whose
  name resolves to a `(source_id, cycle)` other than the one being looked up
- **THEN** no cycle-scoped reader of that directory opens it, so the lookup for
  this cycle succeeds
- **THEN** a malformed file whose name resolves to the cycle being looked up
  still fails the lookup closed, with its existing error.

#### Scenario: A source spelled in the other case still resolves

- **WHEN** the key spells the source in lower case while the journal's directory
  for that source is normalised to upper case
- **THEN** the lookup resolves the correct directory and returns the row.

#### Scenario: An underivable key falls open to the whole-tree scan

- **WHEN** the key does not match any recognised identifier shape, or its cycle
  token is not a valid cycle time, or its source is unknown
- **THEN** the entrypoint performs the whole-tree scan and returns that answer
- **THEN** it does not report the row as absent on account of the derivation
  having failed.

#### Scenario: A lookup whose argument carries no cycle is unchanged

- **WHEN** a single-row lookup is issued by an identifier that carries no
  derivable cycle
- **THEN** the entrypoint behaves exactly as it did before this change,
  returning the same row for the same journal state.

#### Scenario: A row whose job id contradicts its own cycle is rejected with nothing written

- **WHEN** a pipeline-job write carries a `job_id` that resolves to a cycle
  different from the row's own `cycle_time`
- **THEN** the write fails with `file_journal_job_id_scope_mismatch`, its
  evidence names the expected and actual `(source, cycle)`, and afterwards no
  journal record for that row exists in any segment and no direct file for that
  `job_id` exists in the flat directory or the by-cycle partition

#### Scenario: A row whose job id contradicts its own source is rejected the same way

- **WHEN** the `job_id` resolves to a source different from the row's own
  `source_id`
- **THEN** the write fails with the same reason and the same zero-bytes-written
  guarantee

#### Scenario: A job id that resolves to no pair is still accepted

- **WHEN** the `job_id` matches neither recognised identifier shape
- **THEN** the write is accepted and the row is readable afterwards, so the
  fall-open rule is unchanged at the write boundary

#### Scenario: A whole-tree refusal is distinguishable from a cycle-scoped refusal

- **WHEN** a whole-tree replay exhausts the aggregate record budget
- **THEN** the raised fault carries evidence naming the whole-tree read lane
- **THEN** a cycle-scoped replay that exhausts the same budget carries the
  cycle-scoped lane instead, so the two are distinguishable even though the
  reason token and field are the same

#### Scenario: A blocked read stays in-flight for every scheduling guard

- **WHEN** a single-row or by-cycle/by-run lookup refuses because the journal
  could not be read within the budget
- **THEN** the entrypoint returns a row (or a one-row list), never `None` and
  never an empty list, so the duplicate-submission guards that key on presence
  keep refusing
- **THEN** that row's status is not a terminal status, so the active-job guards
  keep treating the cycle or run as occupied
- **THEN** that row is not reusable as an auto-retry target

#### Scenario: A blocked read does not claim the job is running

- **WHEN** a caller inspects the row produced by a blocked read
- **THEN** the row's status names the blocked read rather than reporting the
  job as running
- **THEN** the structured blocked marker, the reason token and the job
  identifiers the row carries are unchanged, so readers that key on the marker
  behave exactly as before

### Requirement: The cycle-scoped replay is memoized with a cycle-scoped invalidation signature

The cycle-scoped replay SHALL be memoized per `(source_id, cycle)` and per the
flag governing whether direct records participate, so that repeated lookups of
the same cycle within one orchestration pass do not re-read that cycle's files
once per lookup.

The memo's invalidation signature SHALL be derived exclusively from the files
that cycle's replay would itself open. Where a record source lives in a
directory shared across cycles, the signature SHALL be taken over the matched
file set rather than over the shared directory, so that a write belonging to a
different cycle does not invalidate this cycle's entry. A record source that
cannot be scoped to the cycle SHALL be recorded as a stated limitation of the
memo rather than covered by a shared directory's stat.

The memo SHALL be bounded in entry count and SHALL be safe under concurrent
orchestration threads sharing one repository instance, preserving the existing
single lock order: the signature is computed outside the cache mutex, and no
code holding the cache mutex acquires the write mutex.

#### Scenario: A write to another cycle does not evict this cycle's memo entry

- **WHEN** a cycle's replay has been memoized, and a row belonging to a
  different cycle is then written — into the same shared flat direct directory
  and the same shared per-source journal directory
- **THEN** a repeat replay of the first cycle opens no file at all
- **THEN** it returns the same rows as the first replay.

#### Scenario: A write to this cycle invalidates its memo entry

- **WHEN** a row belonging to the memoized cycle is written
- **THEN** the next replay of that cycle re-reads its files
- **THEN** it returns the newly written row rather than the stale one.

### Requirement: Journal reads are attributed to their entrypoint in pass evidence

Every read the file journal performs SHALL be counted against the entrypoint
and the reader lane that drove it, and the per-pass totals SHALL be merged into
the scheduler pass evidence artifact.

The counter SHALL be always on and SHALL ship in the repository, because the
production node from which the measurement is taken deploys by pulling the
repository and has no local-patch path, and because a probe that only runs on a
planning pass would not observe the writes that drive cache invalidation.

The counter SHALL distinguish bytes actually read from the filesystem from
reads satisfied by an in-process byte cache, so that its totals can be
reconciled against the operating system's own read accounting. It SHALL be safe
under concurrent orchestration threads sharing one repository instance, and it
SHALL NOT introduce a new lock ordering: its own mutex guards only counter
increments and is never held while any other lock is acquired.

The counters SHALL be reset at pass entry so their totals are per-pass, and the
merge into evidence SHALL be idempotent with respect to being invoked more than
once on a return path.

#### Scenario: A pass artifact carries the per-entrypoint read totals

- **WHEN** a scheduler pass completes, by any return path that writes an
  evidence artifact
- **THEN** the artifact carries a read attribution block naming, per
  entrypoint and reader lane, the number of reads and the number of bytes read
- **THEN** the totals reconcile against the sum of the per-tag rows.

#### Scenario: The counter is proven accurate, not merely self-consistent

- **WHEN** concurrent orchestration threads sharing one repository instance
  each perform a known number of reads
- **THEN** the recorded call count SHALL equal that independently known number,
  and SHALL NOT be asserted only against a total derived from the same rows it
  is being compared with — an assertion of the form
  `totals == sum(per_tag_rows)` is satisfied by construction for any counter
  content, including one that has silently lost updates under a race, and
  therefore SHALL NOT stand as the concurrency oracle for this requirement.

#### Scenario: No read escapes attribution

- **WHEN** a pass performs reads through any public journal API, including the
  cycle-status predicates and the write-path methods that read before they write
- **THEN** every counted byte SHALL carry both an entrypoint and a lane; a
  residual bucket for reads that reached no entrypoint SHALL NOT carry a
  material share of a pass's bytes, because a residual that dominates cannot
  separate baseline cost from the growth this change exists to measure.

#### Scenario: The by-cycle partition is not attributed to the flat directory

- **WHEN** a direct-record read for one cycle draws from both the unpartitioned
  flat directory and the already-partitioned by-cycle directory
- **THEN** the two SHALL be attributed to distinct lanes, so that bytes read
  from the partitioned tree are never graded against the flat directory's size.

#### Scenario: A narrowed lookup and a whole-tree lookup are told apart

- **WHEN** one lookup is answered by the cycle-scoped replay and another falls
  open to the whole-tree replay
- **THEN** the two are attributed to distinct tags, so the cost of the
  fall-open path is separable from the cost of the narrowed path.

### Requirement: Cohort runtime identity cross-check SHALL treat absent hydro_run identity fields as not-stored, not as mismatched

The file-journal runtime identity cross-check SHALL, for accepted-submit forecast cohorts (`forecast_cohort_runtime_identity_matches`) and for each cohort member, continue to require a per-model `hydro_run` row in the same source and cycle that strictly matches on `run_id`, `model_id`, `scenario_id`, `source_id`, and `cycle_time`. For `candidate_id` and `basin_id` the check SHALL compare strictly when the `hydro_run` row carries a value, and SHALL skip the field — without failing the check — when the row's value is absent (`None`), because not every row carries them: the historical import (`append_historical_hydro_run`, driven by the state-migration tool) does not write these two fields, and rows written before #3508 by the removed legacy writer may lack them, while the cycle path's writer (`create_hydro_run_from_basin`) always persists both; a present-but-different value SHALL remain fatal for these two fields.

The check SHALL NOT compare `array_task_id` or `submission_attempt` at all. An array task id is the index a member occupied within a single array submission and is frozen on the `hydro_run` row at the submission that created it, so it is not stable across submissions when membership changes. The attempt number is likewise frozen on a successful per-model row while reclaim advances the accepted-submit master to a new attempt. Both fields SHALL remain persisted as lineage evidence for the submission that wrote the row, but neither is cross-submission equality identity.

The cohort-member side SHALL remain fully strict, and the reconcile-side gates (exact master Slurm id, ownership user/account, stage-family job name, comment-when-stored, and the task-id mapping against current `cohort_members`) SHALL be unchanged. Those gates draw their submission identity from the current durable master and live accounting rather than from frozen per-model lineage.

#### Scenario: A renumbered member set no longer fails the cohort

- **WHEN** a cohort is submitted whose member set differs from an earlier submission for the same source and cycle, so that members' array task indices are renumbered, and each member's per-model `hydro_run` row still carries the array task id written by that earlier submission, and every stable identity field agrees
- **THEN** the runtime identity cross-check SHALL pass, and restart reconcile SHALL NOT record `identity_mismatch_blocked` or `identity_mismatch_released` on the basis of the array task id

#### Scenario: A reclaimed cohort accepts frozen prior-attempt rows

- **WHEN** the current accepted-submit master is on submission attempt 2 and every otherwise matching successful per-model `hydro_run` row remains frozen at submission attempt 1
- **THEN** the runtime identity cross-check SHALL pass and SHALL NOT block the cohort on the attempt number alone

#### Scenario: Present-but-different sibling fields still block

- **WHEN** a per-model `hydro_run` row carries a non-absent `candidate_id` or `basin_id` that differs from the cohort member's value
- **THEN** the runtime identity cross-check SHALL fail and terminal restart reconcile SHALL record `identity_mismatch_blocked` with reason `runtime_identity_mismatch` and zero durable writes

#### Scenario: Strict fields stay strict when degradable fields are absent

- **WHEN** a per-model `hydro_run` row has absent `candidate_id` and `basin_id` but disagrees with the cohort member on `run_id`, `model_id`, `scenario_id`, `source_id`, or `cycle_time` — or the row is missing entirely
- **THEN** the runtime identity cross-check SHALL fail; tolerating frozen array/attempt lineage SHALL NOT weaken any stable identity field

#### Scenario: Production-shaped hydro_run rows reconcile to matched_bound

- **WHEN** an inflight forecast cohort's per-model `hydro_run` rows carry `None` for `candidate_id` and `basin_id` and `sacct` returns a terminal master record passing all reconcile-side identity gates with complete task accounting
- **THEN** restart reconcile SHALL record a `terminal` outcome with reconciliation decision `matched_bound` and project the per-task outcomes, instead of recording `identity_mismatch_blocked`

### Requirement: Preservation writes SHALL merge from durable truth and render only at public boundaries

A private repository lookup used as the base of a durable update SHALL return the exact durable row, not a public projection whose paths or object URIs have already been replaced by display placeholders. Public redaction SHALL remain at explicit query and return boundaries, so internal preservation logic never treats redacted display text as persisted truth and callers still never receive raw protected paths or URIs.

A hydro-run status update in a non-clearing state SHALL preserve the durable error code and message when the caller omits them. The existing clearing states (`pending`, `created`, `succeeded`, `complete`, `parsed`, and `published`) SHALL continue to clear an omitted error family. The public return value SHALL describe the same row that was written, with its protected values rendered through the public projection.

When the file-journal retry service marks an accepted-submit master permanently failed from a public job snapshot, an `error_message` identical to the freshly read current public message SHALL be treated as round-tripped display evidence, not as a new durable override. The typed transition SHALL receive no message override and SHALL preserve the current durable message. A non-empty source message that differs from the current public message SHALL remain an explicit new override and SHALL be persisted through the existing durable sanitizer. The service SHALL NOT attempt to reverse redaction or reconstruct hidden paths.

#### Scenario: A non-clearing hydro status update preserves a whole object URI

- **WHEN** a hydro run durably records `error_message="s3://nhms/logs/run.log"` and a later `staged`, `submitted`, `running`, or `failed` status update supplies no error arguments
- **THEN** the durable error message remains exactly `s3://nhms/logs/run.log`, while the returned public row contains only the existing redacted projection

#### Scenario: A non-clearing hydro status update preserves an embedded URI

- **WHEN** a hydro run durably records `error_message="SHUD aborted; see s3://nhms/logs/run.log for detail"` and a later non-clearing status update supplies no error arguments
- **THEN** the complete durable message remains byte-for-byte unchanged and no `[object-uri]` substring is written into it

#### Scenario: A successful hydro state still clears stale errors

- **WHEN** a hydro run with a durable error code and message is updated to `succeeded` without error arguments
- **THEN** both durable error fields are `None`, preserving the existing successful-state clearing contract

#### Scenario: A public retry snapshot cannot overwrite richer durable attribution

- **WHEN** an accepted-submit master has a durable message containing a real local path or object URI and permanent-failure handling receives the public projection of that same message
- **THEN** the durable message remains exact after the typed permanent-failure transition and is not replaced by `[local-path]` or `[object-uri]`

#### Scenario: A genuinely new permanent-failure message still overrides

- **WHEN** permanent-failure handling receives a non-empty source message different from the freshly read current public message
- **THEN** that new message is persisted through the existing durable sanitizer while status, error code, completion time, event details, and transition outcome semantics remain unchanged

### Requirement: Terminal cohort identity blocks SHALL expose stable clause-level reasons

The terminal accepted-submit file-cohort identity validator SHALL return a stable reason for every failure site while preserving its match verdict. The folded cohort-valid/runtime condition SHALL be separated. The exact reason vocabulary SHALL be `cohort_identity_invalid`, `runtime_identity_mismatch`, `master_id_mismatch`, `comment_mismatch`, `stage_family_mismatch`, `ownership_unproven`, `ownership_user_mismatch`, `ownership_account_mismatch`, `cohort_members_unparsable`, `task_identity_values_mismatch`, `task_identity_values_unparsable`, `task_id_unparsable`, `task_mapping_mismatch`, `task_job_name_mismatch`, and `task_comment_mismatch`.

A terminal failure SHALL continue to emit `action=identity_mismatch_blocked`, preserve the existing status, and perform zero durable/status/event writes. `ReconcileOutcome` SHALL add optional `reconciliation_reason_class`; scheduler `restart_reconcile.inflight.outcomes[]` SHALL serialize it without changing any existing key or value. The reason is pass evidence only and SHALL NOT be written into the accepted-submit durable accounting tuple by this inflight leg.

#### Scenario: each failure site is distinguishable

- **WHEN** each terminal validator failure site is exercised independently
- **THEN** the unchanged blocking action carries the corresponding reason token, including distinct `cohort_identity_invalid` and `runtime_identity_mismatch` results for the formerly folded predicates

#### Scenario: task-accounting failures do not masquerade as runtime identity

- **WHEN** live task identity values, Slurm ids, job names, or comments fail their respective terminal gates
- **THEN** evidence names the matching task-level token rather than `runtime_identity_mismatch`

#### Scenario: existing inflight evidence remains compatible

- **WHEN** scheduler restart reconcile serializes a blocked or successful inflight outcome
- **THEN** every pre-existing action, status, and write-count value remains unchanged and the optional reason field is the only additive key

### Requirement: Expired file-journal cycles SHALL be archived only as complete, inactive, recoverable authority slices

The file-journal retention entrypoint of the compute role SHALL derive age from a cycle's `%Y%m%d%H` identity and SHALL use a 90-day default hot-retention window. Its candidate set SHALL be the complete union discovered from exactly the hot `latest/`, `journal/`, and `pipeline-events/` roots under one aggregate existing journal file-count bound and the existing journal depth bound. A failed root walk or exhausted bound SHALL block the entire enforce invocation rather than return a partial candidate set. For one normalized `(source_id, cycle_time)` slice it SHALL consider only that cycle's recognized `latest` views, bounded `journal` segments, and bounded `pipeline-events` segments. It SHALL NOT scan for candidates in, remove, or rewrite `pipeline-jobs`, reconcile inventory, cycle lock files, archives, or the scheduler state index.

Before enforcement the entrypoint SHALL validate that the configured retention window exceeds scheduler lookback plus cycle lag plus twice the largest allowed-cycle gap. It SHALL require a fresh pipeline frontier and SHALL exempt every cycle at or after a non-null active lower bound. Missing, stale, malformed, or retention-disabled frontier evidence, and invalid or missing safety-window configuration, SHALL prevent all hot-file removal rather than degrade to wall-clock deletion.

For each candidate the entrypoint SHALL acquire the same cross-process cycle lock used by journal writers without waiting indefinitely, inspect the canonical cycle replay, and apply the journal owner's existing rollback/reconcile and released-identity-blocked predicates. Any live row, lock contention, malformed or unrecognized member, symlink or non-regular member, source/cycle mismatch, segment gap/overflow, disappearing file, or unreadable input SHALL leave the entire cycle untouched with a stable reason in the receipt. Retention SHALL NOT rely on reconcile inventory alone because a released identity-blocked row is intentionally absent from that inventory.

An eligible cycle SHALL be written as one `tar.zst` archive plus a versioned manifest that binds the normalized source/cycle, frontier evidence, archive SHA-256, and every member's relative path, size, and SHA-256. The implementation SHALL write and verify a temporary archive, atomically publish it without clobbering a conflicting bundle, and only then unlink the exact recognized hot members while still holding the cycle lock. Dry-run SHALL be the default, enforcement SHALL require explicit enablement and `dry_run=false`, and every invocation SHALL emit a bounded receipt. A matching existing archive and a partially removed hot slice SHALL be safely retryable; a conflicting archive SHALL block the cycle.

Cold archives SHALL NOT become a transparent read tier. Recovery SHALL be an explicit, documented operation that verifies archive and member identities, rejects path escape and overwrite, restores the original relative paths while the selected cycle has no writers, and proves cycle-query parity before normal operation resumes. Future retention of the scheduler state index is outside this capability and MUST preserve at least one usable state-index history anchor at or before relevant candidate cutoffs for each existing `(model_id, source_id)`; this retention entrypoint SHALL leave the index byte-identical.

#### Scenario: Dry-run plans an eligible complete cycle without mutation

- **WHEN** a recognized `gfs` or `IFS` cycle is older than 90 days, precedes a fresh active frontier, contains only quiescent terminal rows, and retention is in its default dry-run mode
- **THEN** the receipt lists the complete `latest`, `journal`, and `pipeline-events` member plan and byte count
- **THEN** no archive or hot-authority member is created, removed, or rewritten

#### Scenario: Enforce archives before removing only the hot cycle slice

- **WHEN** the same eligible cycle is processed with retention explicitly enabled and dry-run disabled
- **THEN** one verified `tar.zst` bundle and manifest are atomically published before any hot member is unlinked
- **THEN** only that cycle's recognized hot members are removed, while `pipeline-jobs`, reconcile inventory, locks, and state index remain byte-identical

#### Scenario: A recoverable row retains the whole cycle

- **WHEN** canonical replay contains an unbound reservation, a current accepted master with incomplete terminal projections, a rollback-blocking row, or a released identity-blocked reservation even though reconcile inventory has no anchor for it
- **THEN** retention records `live_row` for the candidate and leaves every member of the cycle untouched

#### Scenario: Candidate discovery is complete or enforcement stops

- **WHEN** all three hot roots contain a large-but-valid candidate set at the aggregate file/depth bounds
- **THEN** every normalized candidate is discovered exactly once regardless of which hot surface introduced it
- **WHEN** one more entry exceeds the aggregate bound or any root walk fails
- **THEN** enforcement archives and removes nothing rather than operating on a truncated candidate set

#### Scenario: Active or unprovable scheduler windows fail closed

- **WHEN** the candidate is at or after the fresh pipeline frontier, the configured hot window violates the lookback/lag/cycle-gap inequality, or frontier evidence is missing, stale, malformed, or from a pass whose retention did not run
- **THEN** enforcement removes no hot member and records the precise exemption or blocker
- **THEN** there is no override that falls back to pure wall-clock deletion

#### Scenario: Concurrent or malformed cycle authority is not partially archived

- **WHEN** the cycle lock is busy or any recognized slot is symlinked, non-regular, unreadable, gapped, over the segment cap, mismatched, replaced during inspection, or accompanied by an unrecognized cycle-shaped member
- **THEN** retention skips or blocks the entire cycle without waiting indefinitely
- **THEN** no archive is published and no hot member is removed

#### Scenario: Archive publication and cleanup are idempotent

- **WHEN** a prior attempt published a byte-identical verified archive but removed only a subset of its hot members
- **THEN** a retry verifies the existing archive and removes only remaining manifest-bound members
- **THEN** a pre-existing archive with a different manifest or digest blocks the cycle without overwriting either copy

#### Scenario: Restore reproduces the archived cycle without clobbering authority

- **WHEN** an operator verifies a cold bundle, stages every member under containment, and restores it while the selected cycle has no writers
- **THEN** path traversal, symlinks, unexpected members, digest mismatches, and existing destination files fail closed
- **THEN** a successful restore reproduces every member digest and the captured cycle-scoped query result

#### Scenario: State history semantics are unchanged

- **WHEN** retention dry-run, enforce, or restore is executed
- **THEN** the scheduler state-index file and its usable entries remain byte-identical
- **THEN** an existing model cannot be reclassified as `cold_new_model` because journal retention removed a state-index history anchor

### Requirement: Source-segment discovery SHALL deduplicate per-source directories by filesystem identity on every path that offers more than one spelling

Source-segment discovery SHALL collapse two spellings of a per-source directory segment into one only when some surface proves, by `(st_dev, st_ino)` under a no-follow stat, that they name one directory — on every path that offers more than one spelling for one cycle read: the primary alias list, an explicit list of segment overrides, and the merge of segments discovered across the `latest`, `journal`, `pipeline-events` and by-cycle surfaces. On a case-insensitive filesystem
this guarantees every per-source directory is enumerated once per cycle read,
so record and file budgets are not silently doubled; on a case-sensitive
filesystem no surface can prove identity, so both spellings are kept and both
directories are read, unchanged. A symlinked alias keeps its own inode under the
no-follow stat and SHALL therefore stay in the list, where the read path's
containment discipline fails it closed. Collapsing SHALL NOT weaken the existing
checks on an override list: each override is still validated against the
requested source, and an override list that dedupes to nothing still fails
closed as a missing identity.

#### Scenario: Mixed spellings discovered across surfaces read one directory once

- **WHEN** on a case-insensitive filesystem the cycle's source is discovered
  as `latest/IFS` on one surface and `journal/ifs` on another
- **THEN** a public read for that cycle opens no `(st_dev, st_ino)` under two
  spellings, so every record is read exactly once

#### Scenario: Two real directories on a case-sensitive filesystem are both read

- **WHEN** `journal/gfs` and `journal/GFS` are distinct real directories each
  holding records
- **THEN** the read enumerates both and returns rows from both

#### Scenario: An override list with both spellings collapses only when proven identical

- **WHEN** a cycle read is given segment overrides `("IFS", "ifs")`
- **THEN** on a case-insensitive filesystem one segment is read; on a
  case-sensitive filesystem both are; an override naming a different source is
  still rejected as a source mismatch; and an override list left empty after
  collapsing still fails closed as a missing identity

#### Scenario: A symlinked alias is kept and fails closed

- **WHEN** one spelling of the segment is a symlink to a directory elsewhere
- **THEN** it is not collapsed into the real directory's entry, and the read
  through it fails closed under the containment discipline

### Requirement: A read-only census SHALL report job-id scope divergence on every surface the reconcile scan and the canonical lookup read, using the write gate's own predicate

The file journal SHALL offer a read-only census command that classifies every
persisted pipeline-job row by whether its job identifier's derivable
`(source, cycle)` contradicts the row's own `(source_id, cycle_time)`. The
classification SHALL be made by invoking the same write-boundary gate that
raises `file_journal_job_id_scope_mismatch`, once per row, and reading its
verdict — the census SHALL NOT carry a second comparison of the identifier
against the row, so that a row the census reports as legal is one the gate
accepts and a row the gate rejects is one the census counts. The census SHALL
read the flat direct directory, the by-cycle direct partition, the journal
replay (latest views and journal segments), the reconcile-inventory anchors,
and the legacy active-reconcile directory when present, reporting an absent
directory as absent rather than omitting it; it SHALL count each divergent
job identifier once across surfaces and, for each, report on which
row-bearing surfaces it appears (anchors are not rows and are reported on
their own surface, an anchor of a divergent row being itself divergent since
it carries the row's own pair), whether an anchor exists for it and whether a
flat direct file exists for it, and SHALL name the combination "anchor present and flat direct
missing" as the reconcile-abort trigger, because that is the shape whose
repair inside the reconcile scan trips the gate and stops the scan. The
census SHALL write nothing under the journal root — it SHALL enumerate
anchors through the no-follow directory listing and the pure anchor
validator, SHALL NOT enter the reconcile scan, the inventory migration, the
direct-file restore or the anchor prune, SHALL leave temporary residue in the
inventory in place and report it — and SHALL refuse to write its own receipt
to a location inside the root. It SHALL construct the repository through the
journal-root verification seam, so an invalid root is refused typed before
any read. Any reader fault other than a scope mismatch — including an inventory
entry that is neither a well-formed anchor name nor temporary residue — SHALL
fail the census loud with its existing reason, never be skipped. The census
SHALL exit zero when no divergent row exists, with a distinct non-zero code
when one or more exist, and with a third, distinct code on a typed failure
(printing the error's code or reason without a traceback), and SHALL emit one JSON
receipt carrying the configured and verified root, the time, the per-surface
counts, the divergent rows, the trigger count and its own `exit_code`. The
receipt SHALL be emitted before any optional receipt file is written, and a
typed failure raised after the receipt has been emitted (an unwritable receipt
path) SHALL take exit-code precedence over the divergence verdict — the
process exits with the typed-failure code while the emitted receipt's
`exit_code` still carries the verdict, which is why the receipt, not the shell
status alone, is the operator's authority. The gate itself, the
reconcile scan's exception propagation and every write lane SHALL be
unchanged by this requirement.

#### Scenario: A segment-resident divergent row with an anchor is counted as the abort trigger

- **WHEN** a journal holds a pipeline-job row whose job identifier resolves
  to a cycle different from the row's own, present only in journal segments
  and latest views, with an anchor for that identifier in the
  reconcile-inventory directory and no flat direct file for it
- **THEN** the census counts that identifier once, attributes it to the
  journal replay surface only, reports the anchor present and the flat direct
  file missing, flags it as a reconcile-abort trigger, and exits with the
  "divergent rows found" code

#### Scenario: A divergent row present on several surfaces counts once and is not a trigger

- **WHEN** the same divergent identifier has a flat direct file, a by-cycle
  direct file and journal records
- **THEN** the census reports it once, lists all three surfaces, and does not
  flag it as a reconcile-abort trigger

#### Scenario: An anchor with no row is still a divergent id and a trigger

- **WHEN** the reconcile-inventory directory holds an anchor whose job
  identifier contradicts the anchor's own pair, and no row for that
  identifier exists on any row-bearing surface
- **THEN** the census counts that identifier once with an empty list of
  row-bearing surfaces, reports the anchor present and the flat direct file
  missing, flags it as a reconcile-abort trigger, and counts it on the
  inventory surface

#### Scenario: A legal tree censuses to zero

- **WHEN** every row's identifier agrees with its own scope, or does not
  resolve to a pair
- **THEN** the census reports zero divergent rows on every surface and exits
  zero, while still reporting each surface's row and file counts and the
  presence of each directory

#### Scenario: The census writes nothing

- **WHEN** the census runs over a tree containing divergent rows, anchors and
  temporary residue in the inventory directory
- **THEN** every directory and file under the root is byte-for-byte and
  entry-for-entry identical afterwards, the residue is reported and still
  present, and no reconcile lock, migration, restore or prune path was
  entered

#### Scenario: The census uses the gate's predicate and nothing else

- **WHEN** the identifier-scope derivation the gate relies on is made to
  return "no pair" for every identifier
- **THEN** the census over a tree that previously reported divergent rows
  reports zero, because it has no comparison of its own

#### Scenario: An invalid root or an in-root receipt path is refused typed

- **WHEN** the census is pointed at a root reached through a symlinked
  ancestor, or asked to write its receipt to a path inside the root
- **THEN** it exits with the error code, prints `<code>: <message>` without a
  traceback, and writes nothing

### Requirement: Cycle-scope derivation from a run id recognises only the shapes a pipeline_job row can carry

The file journal's derivation of `(source_id, cycle)` from a run id, used by the run-id and idempotency-key single-row lookups, SHALL recognise exactly the forecast shape `fcst_{source}_{cycle}_{model}` and the cohort shape `cycle_{source}_{cycle}[_suffix]`. It SHALL NOT carry a derivation for the analysis shape `analysis_{source}_{start}_{end}_{model}`, because `pipeline_job` row identity validation rejects an analysis run id on both of its branches (with and without a model id) on every write and read path, so no such row can exist for the lookup to find. An analysis run id SHALL derive to "not derivable" and take the fall-open whole-tree scan, never "not found". The canonical analysis regex and `parse_run_cycle` in `run_identity` SHALL be unchanged, because retention consumes them for analysis workspaces.

The batch per-model row reducer SHALL have no flag governing direct-record participation: it never includes direct records and never stores into the cycle-rows cache, and its signature SHALL be exactly the keyword-only parameters `source_id`, `cycle_time` and `model_ids`, pinned by a signature test so that a re-added flag turns the suite red. The "any flag that governs whether direct records participate SHALL retain its meaning unchanged in the narrowed read" clause of the cycle-scoped lookup requirement binds the narrowed single-row replay, not the batch reducer; the reducer's only ever-executed meaning (no direct records) is what remains. The latest-view materialiser's own routing flag SHALL keep its meaning (`True`, the default, reads through the fingerprinted cycle-rows path; `False` reads through the batch reducer); the materialiser callers that pass `False` today SHALL keep passing it, and the callers that take the default `True` SHALL be unchanged. The sequence-floor computation SHALL be exposed only as the unlocked variant that write lanes call while holding the write lock; no lock-taking wrapper SHALL exist for it.

#### Scenario: Analysis run id rejected by identity validation on both branches

- **WHEN** `_validate_pipeline_job_identity` is applied to a row whose `run_id` is `analysis_era5_2026010100_2026010200_model_qhh.v1`, once with `model_id="model_qhh.v1"` and once with `model_id=None`
- **THEN** both calls raise `file_journal_run_mismatch`

#### Scenario: Analysis run id falls open

- **WHEN** `_cycle_scope_from_file_run_id("analysis_era5_2026010100_2026010200_model_x")` or `_cycle_scope_from_idempotency_key("analysis_era5_2026010100_2026010200_model_x:forecast")` is evaluated
- **THEN** the result is `None`, and `parse_run_cycle("analysis_era5_2026010100_2026010200_model_x")` still returns 2026-01-01T00:00Z

#### Scenario: Forecast and cohort derivations unchanged

- **WHEN** the existing narrowing tests derive from `cycle_ifs_<stamp>` and `fcst_<source>_<stamp>_<model>` run ids and the matching idempotency keys
- **THEN** they resolve the same `(source_id, cycle)` pairs as before

#### Scenario: Batch reducer rows unchanged and sequence floor reachable only unlocked

- **WHEN** the reconcile accounting and cohort-identity tests call the batch reducer without a direct-record flag, and the containment tests compute the sequence floor through the unlocked variant
- **THEN** every existing assertion passes verbatim and `FileOrchestrationJournalRepository` has no `_next_sequence` attribute

#### Scenario: Reducer signature carries no flag

- **WHEN** `inspect.signature(FileOrchestrationJournalRepository._cycle_rows_by_model_unlocked)` is read
- **THEN** its parameters are exactly `self` and the keyword-only `source_id`, `cycle_time`, `model_ids`; a re-added `include_direct_jobs` parameter fails the pin

### Requirement: The job-id scope census SHALL refuse an unresolvable `--output` with its own typed code before the census runs

When canonicalising the receipt path or the verified journal root raises — an `OSError` such as `FileNotFoundError` for a relative `--output` whose working directory has been removed, or a `ValueError` for a value carrying an embedded NUL — the census command SHALL fail with the typed code `CENSUS_OUTPUT_UNRESOLVABLE` before any census work, on both the click and the argparse entrypoint: exit status 1, empty stdout, and exactly one `<code>: <message>` line on stderr with no traceback. The code SHALL be distinct from `CENSUS_OUTPUT_UNWRITABLE`, which denotes a failure after the receipt reached stdout, and SHALL be listed in the command's help beside the other output codes. The refusal SHALL write nothing under the journal root.

#### Scenario: A relative output under a deleted working directory is a typed refusal

- **GIVEN** a verified journal root and a process whose working directory has been removed
- **WHEN** an operator runs the census with `--output receipt.json` through either entrypoint
- **THEN** the command exits 1 with empty stdout, stderr is exactly `CENSUS_OUTPUT_UNRESOLVABLE: <message>`, no traceback is printed, and the journal root is byte-identical

### Requirement: No journal writer persists a reserved unversioned forecast cohort master

The file-journal store SHALL refuse to persist a `pipeline_job` row that is `reserved`, has a forecast cohort stage (`stage`, or `job_type` when `stage` is empty, is `forecast`, `run_shud_forecast`, or `run_shud_forecast_array`), carries non-empty `cohort_members`, and does not carry the current accepted-submit contract version. The refusal SHALL be the named error `file_journal_legacy_unversioned_reserved_forecast_master` and SHALL leave the journal byte-identical. It SHALL be checked before any side effect of the write (including a reconcile-inventory anchor) and at the record-level append funnel that every durable `pipeline_job` append passes through, so it applies to upsert, reservation, reservation reclaim (of a dead legacy forecast master or of an auto-retry clone of one), batch appends, and historical append. The historical scheduler-state import SHALL check its job rows before creating the journal root or writing any record. Rows that differ in any of the four properties SHALL be written as before. A matching row that already exists in the journal SHALL stay readable, and SHALL keep its fail-closed reconcile (`legacy_unversioned_read_only`), operator-bind refusal (`legacy_unversioned_unsupported`), and `escalate` listing.

#### Scenario: A reclaim of a dead legacy forecast master is refused
- **WHEN** `reclaim_pipeline_job_reservation` is asked to move a dead legacy unversioned forecast cohort master with `cohort_members` back to `reserved`
- **THEN** it SHALL raise `file_journal_legacy_unversioned_reserved_forecast_master`
- **AND** the journal SHALL be byte-identical

#### Scenario: The historical import fails closed on a reserved legacy forecast master
- **WHEN** the historical scheduler-state import meets a reserved unversioned forecast cohort master
- **THEN** it SHALL fail with `file_journal_legacy_unversioned_reserved_forecast_master` before creating the journal root or writing any record

#### Scenario: Legitimate writes are unchanged
- **WHEN** a versioned forecast cohort master is reserved, or a legacy forecast row is written in a non-`reserved` status, or a forcing or non-forecast legacy row is reserved
- **THEN** the write SHALL succeed exactly as before

### Requirement: Journal directory scans SHALL stat entries relative to one no-follow directory descriptor
A non-strict file-journal directory scan SHALL open each visited directory once through the no-follow descriptor chain and SHALL stat every entry of that directory relative to the held descriptor without following symlinks, so the number of directory opens is bounded by the number of directories visited rather than by the number of entries. Error codes and evidence, disappearance handling under strict and non-strict walks, path-segment validation, entry and depth limits, sorted yield order and the strict-authority before/after directory checks SHALL be unchanged. Strict-disappearance scans SHALL keep their per-entry no-follow stat behavior unchanged.

#### Scenario: Directory opens do not grow with entry count
- **WHEN** a directory holding N regular journal files under a root nested D levels deep is scanned, for two different values of N
- **THEN** the count of `os.open` calls is the same bounded per-directory constant for both values of N

#### Scenario: A symlink entry is still refused
- **WHEN** a scanned directory contains a symlink whose name matches the scanned suffix
- **THEN** the scan raises `file_journal_unsafe_scanned_entry` and does not follow the link, for matching and non-matching names and for links to directories

#### Scenario: An entry vanishing mid-scan keeps today's outcome
- **WHEN** an entry listed by the scan is removed before it is stat'd
- **THEN** a strict-disappearance walk raises the same code it raises today and a non-strict walk skips the entry

### Requirement: The cycle-rows fingerprint SHALL open its containment root once per computation without changing its value

One computation of the cycle-rows source fingerprint SHALL resolve the
journal root's no-follow chain once and stat every source path from that
handle. The fingerprint SHALL still be computed on every read outside a
write window, SHALL still route every stat through the containment-aware
signature helper, one call per path, and SHALL have the same value, or the
same containment-fault marker, as a computation that opens the root chain
for every path. No handle SHALL survive the computation.

#### Scenario: equal value on every tree

- **WHEN** the fingerprint of a cycle is computed for an empty root, a
  populated cycle under one and under both source spellings, a cycle with
  rollover segments, and a cycle with one surface absent
- **THEN** it equals the fingerprint computed with the root chain opened per
  path

#### Scenario: a containment fault is still the marker

- **WHEN** a surface directory, a segment slot, the latest directory, the
  `pipeline-jobs` root, or the journal root itself is a symlink
- **THEN** the fingerprint is the containment-fault marker, which is neither
  a hit nor stored

#### Scenario: the per-path seams are unchanged

- **WHEN** one fingerprint is computed
- **THEN** the signature helper and the module's `stat_no_follow` are each
  called once per source path with the arguments they receive today, and the
  root chain is opened once

#### Scenario: a swap after a stored read fails loud

- **WHEN** a read has stored rows and a surface directory is then replaced
  by a symlink
- **THEN** the next read raises what a cold repository raises on that tree

### Requirement: Model-scoped cycle reads SHALL share a cycle's decoded segment records only under the reading call's own fingerprint

A cycle read outside a write window MAY take the decoded records of the
cycle's journal and pipeline-event segments from a bounded per-repository
cache instead of decoding them again, and SHALL do so only when the entry was
stored under a fingerprint equal to the one the same call computed. A call
whose fingerprint observed a containment fault SHALL neither take nor store
an entry. The write-window owner SHALL neither take nor store an entry. A
segment directory whose decode raises SHALL leave no entry for that
directory. Every model's read SHALL still apply the records itself, so its
rows and its errors equal those of a repository that shares nothing.

#### Scenario: one decode per cycle and surface

- **WHEN** several models of one cycle are read while the cycle's files do
  not change
- **THEN** each segment directory of the cycle is decoded once, every read
  computes its fingerprint, and every model's rows equal a cold repository's

#### Scenario: a changed file is decoded again

- **WHEN** a record is appended to the cycle's journal between two models'
  reads
- **THEN** the second read decodes the segments again and its rows contain
  the record

#### Scenario: a containment fault is never served from the shared records

- **WHEN** a segment directory is replaced by a symlink after an entry was
  stored
- **THEN** the next read raises what a cold repository raises, and no entry
  is stored under the fault

#### Scenario: the window owner reads for itself

- **WHEN** a thread reads models of a cycle inside that cycle's write window
- **THEN** it decodes the segments on each read and the shared cache is
  left as it was

#### Scenario: an unreadable cycle fails for every model

- **WHEN** a cycle log has a segment gap, a segment past the limit, or a
  malformed line
- **THEN** every model's read raises the same error and no entry exists for
  the failing segment directory, also when an entry had been stored for it
  before the log became unreadable

#### Scenario: the shared records are not modified by scoring

- **WHEN** completion scoring runs over a cycle whose records are shared
- **THEN** the shared records are, afterwards, deep-equal to what was decoded
