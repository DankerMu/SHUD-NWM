## ADDED Requirements

### Requirement: The predecessor emitter SHALL NOT emit a predecessor that its state decision blocks

Before admitting a predecessor candidate — after its strict gate has passed — the predecessor emitter SHALL obtain the predecessor's state decision from the same state read and state decider the main candidate loop uses. When that decision's action is `blocked`, the predecessor SHALL NOT be emitted: it SHALL be added to the pass's blocked candidates with the decision's reason and evidence and the predecessor-backfill marker, and the emission record SHALL be `status` `blocked` with the decision's reason and `blocked_by` `state_decision`. Such a record SHALL NOT set `predecessor_emission_blocked` on the successor row.

When the decision is a manual-retry request (action `retry`, reason `manual_retry_requested`), the predecessor SHALL NOT be emitted and the record SHALL be `skipped` with reason `predecessor_manual_retry_not_emittable`, which is not a transient skip reason. An absent decision, and every decision whose action is neither `blocked` nor a manual-retry request, SHALL leave the emission unchanged. The checks that precede admission (lineage scope, duplicate, active pipeline, raw manifest, the strict gate) SHALL keep their precedence and their records. When the state decision cannot be obtained because the read raises, the predecessor SHALL NOT be emitted and the record SHALL be `skipped` with reason `predecessor_state_decision_failed`, which is not a transient skip reason. When no state provider is available the emitter SHALL behave as without this requirement.

#### Scenario: A permanently failed predecessor outside the window is not re-run

- **WHEN** a selected cycle is held for its missing exact predecessor checkpoint, the predecessor cycle has left the scheduler's window, its raw manifest is present, and its convert row is `permanently_failed`
- **THEN** no candidate of the predecessor cycle is emitted and no job is submitted for it in any pass
- **AND** each of its members is a blocked candidate with reason `permanent_failure_guard` and decision `permanent_failure`, and the emission record is `blocked` / `permanent_failure_guard` with `blocked_by` `state_decision`

#### Scenario: The operator surfaces name the failed predecessor

- **WHEN** passes of that shape are read by the no-progress tracker, the stall probe and `list-operator-actions`
- **THEN** the tracker counts `blocked:permanent_failure_guard` for the predecessor's members, the probe's verdict is `submission_stalled` with a stuck line for the predecessor cycle, and the listing lists the predecessor's `permanent_failure` rows

#### Scenario: Earlier checks keep their precedence

- **WHEN** the predecessor's raw manifest is not ready, or its strict gate is not ready, or it has an active pipeline
- **THEN** the record is the one that check writes today and the state decision is not read

#### Scenario: A predecessor that is not blocked is emitted as before

- **WHEN** the predecessor's state decision is absent, an automatic retry, a skip, or a terminal decision whose state entry has not landed
- **THEN** the predecessor is emitted exactly as without this requirement

#### Scenario: A marked predecessor outside the window is not emitted

- **WHEN** the operator has marked the failed predecessor for a manual retry after it left the window, so that its state decision is a manual-retry request
- **THEN** the predecessor is not emitted, the record is `skipped` / `predecessor_manual_retry_not_emittable`, and the successor row's `predecessor_emission_blocked` is true

#### Scenario: A failing state read does not emit

- **WHEN** reading the predecessor's state decision raises
- **THEN** the predecessor is not emitted, the record is `skipped` / `predecessor_state_decision_failed`, and the successor row's `predecessor_emission_blocked` is true
