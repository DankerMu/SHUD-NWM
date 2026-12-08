# frontier-stall-alerting Specification

## Purpose
Define the periodic node-27 check that watches the published frontier by progress against a persisted snapshot, not by
wall-clock lag, and emails a stall alert, bounded resends and one recovery notice. Guarantee that internal failures of
the check, such as corrupt state, failed queries and failed or slow sends, only increase alerting, that every blocking
call is time-bounded, and that connection strings are redacted.

## Requirements

### Requirement: The published frontier SHALL be watched progress-based and stalls SHALL alert by email

A periodic node-27 check (default cadence every 30 minutes) SHALL observe the published frontier from `hydro.hydro_run` restricted to post-ingest lifecycle rows (succeeded, parsed, published — lifecycle transitions inside that set do not alter the observation), taking per `source_id` the frontier (max `cycle_time`), the distinct `cycle_time` count, and the latest-arrival high-water (max `created_at`), null cycles excluded, and SHALL compare each observation against the persisted previous snapshot — never against wall-clock lag, because a backfilling frontier is legitimately days behind. Progress SHALL be directional: only a new source or a strict increase in one of a source's markers counts, while decreases (a row leaving the lifecycle set, manual deletion) SHALL NOT reset the stall clock and SHALL NOT lower the persisted per-source baseline (markers are high-water). When no source shows progress for at least the configured stall window (default 4 hours), the check SHALL send a stall alert email to the configured recipient; while the stall persists it SHALL resend at most once per resend window (default 6 hours), and when progress resumes it SHALL attempt exactly one recovery email (a failed recovery send is recorded but not retried and does not re-arm the alert — a stall that no longer exists must not be re-announced; the failure remains visible via the non-zero run status). The recipient address SHALL be explicit configuration with no default: a missing recipient or database URL SHALL fail the run as a structured configuration error before any observation.

#### Scenario: Stalled frontier alerts once and dedups

- **WHEN** the observation shows no directional progress against the
  persisted snapshot continuously for at least the stall window
- **THEN** exactly one stall alert email is sent at the threshold
  crossing, no resend occurs before the resend window elapses, and one
  resend occurs after it while the stall persists

#### Scenario: Any progress resets the clock and closes the loop

- **WHEN** the observation shows directional progress (a source's
  frontier advanced, its distinct-cycle count grew, its latest-arrival
  high-water rose, or a new source appeared)
- **THEN** no stall alert is sent, the persisted last-change timestamp
  resets, and if an alert was active exactly one recovery email is
  sent and the alert state clears

#### Scenario: Missing configuration fails closed

- **WHEN** the database URL or the recipient address is absent from
  the environment
- **THEN** the run exits non-zero with a structured configuration
  error and no email send is attempted

### Requirement: Alerting internal failures SHALL only increase alerting, never suppress it

The stall clock and the alert channel SHALL be fail-safe in the over-reporting direction: a corrupt or schema-mismatched state file — including byte-level (non-UTF-8) and parser-resource corruption, with no exception class escaping the run — SHALL immediately produce a monitoring-degraded alert and an honestly recorded baseline rebuild (never a silent clock reset), while a missing state file SHALL bootstrap the baseline silently with the bootstrap recorded (a fresh installation is not a degradation); a baseline SHALL only ever be established from a real observation — when a rebuild or bootstrap coincides with a failed observation the baseline stays pending and the next successful observation fills it without counting as progress; every blocking call in a tick (database connect and statement, sendmail) SHALL be time-bounded so a hang becomes a visible failure; an observation query failure SHALL never reset the stall clock and consecutive failures beyond the configured tick budget SHALL produce an observability alert; a failed email send SHALL NOT be recorded as delivered, so the next tick retries (exceptions: the recovery email, whose send failure is recorded but not retried, and the lock-held notice, which is never persisted: a later tick sends one only while the lock is still held beyond its bound). Error text emitted to any outlet (email body, log, receipt, state) SHALL have database connection strings redacted, and recipient/sender configuration containing header-breaking control characters SHALL be rejected before any send.

The email shim's SMTP session SHALL additionally be bounded by an explicit session budget (default 45 s, env-overridable at a single alignment point) strictly below the lane's sendmail wall: on budget expiry the shim SHALL exit on its own with the structured line `SMTP-FAILED stage=<stage> ... reason=session-budget` (exit 69) so that stage attribution survives every timeout path — including a peer that keeps resetting the per-operation socket timeout mid-operation — and the lane's SIGKILL wall is demoted to a fallback for a shim that itself hung.

#### Scenario: Corrupt state over-reports instead of silently resetting

- **WHEN** the persisted state file is unparsable (including non-UTF-8
  bytes or pathological nesting) or carries an unknown schema version
- **THEN** a monitoring-degraded alert email is sent, the baseline is
  rebuilt from the current observation with the reset recorded (or
  left pending when no observation is obtainable, so the next
  successful observation cannot masquerade as progress), and no
  exception escapes the run

#### Scenario: A missing state file bootstraps silently

- **WHEN** no state file exists at the configured path (first
  installation or a relocated state path)
- **THEN** the baseline is established from the current observation
  with the bootstrap recorded in the receipt and no alert email is
  sent

#### Scenario: Query failures keep the stall clock honest

- **WHEN** observation queries fail on consecutive ticks spanning the
  stall window
- **THEN** the stall clock continues from the last recorded change (a
  stall alert still fires on time) and an observability alert is sent
  after the configured consecutive-failure budget

#### Scenario: Send failure is retried, credentials never leak

- **WHEN** the sendmail invocation exits non-zero, or any failure path
  formats an error containing the database connection string
- **THEN** the alert is not recorded as delivered and is retried on
  the next tick, and every emitted text outlet carries the redacted
  form of the connection string

#### Scenario: Session budget expires before the lane wall with stage attribution

- **WHEN** the SMTP peer is slow enough that cumulative per-operation
  waits would exceed the lane's sendmail wall
- **THEN** the shim exits 69 before the wall with
  `SMTP-FAILED stage=<current stage> reason=session-budget` on stderr,
  the lane records the failure with the stage line (not a bare
  rc=124), and the failed send is not recorded as delivered

#### Scenario: A dribbling peer cannot escape the budget

- **WHEN** the peer trickles data so every per-operation timeout is
  reset and no single socket operation ever times out
- **THEN** the shim is interrupted by its own session budget within
  the budget window and exits 69 with stage attribution, without
  relying on the lane's SIGKILL

#### Scenario: rc=124 without a stage line means the shim itself hung

- **WHEN** the lane's sendmail wall kills the shim and the receipt
  carries rc=124 with no `SMTP-FAILED stage=` line
- **THEN** the runbook directs the operator to read this as a
  shim-self-hang, to treat the message as possibly already delivered
  (final-dot responsibility may have transferred), and to expect the
  next tick's retry to potentially duplicate the alert by design

### Requirement: A frontier alerter pass SHALL mail a notice when its lock is held beyond a bound

A frontier alerter pass that finds its lock held by another pass SHALL remain a structured no-op only while the lock has been held for no longer than a fixed bound, measured from the time the holding pass stamped on the lock when it acquired it. Beyond the bound the pass SHALL send a `monitoring-degraded` notice of kind `lock-held` through the alerter's own mail path on every tick, naming the held lock and how long it has been held, and SHALL NOT observe the frontier nor read or write the alerter's state, receipt or event files, because a holder that never returns would otherwise silence the lane for good. A lock-held notice whose send fails is not persisted for a retry; a later tick sends one only while the lock is still held beyond the bound. The bound SHALL be longer than the longest time a pass started by the lane's unit can hold the lock.

#### Scenario: Lock held beyond the bound

- **GIVEN** another pass has held the lock for longer than the bound
- **WHEN** a pass starts
- **THEN** it sends one `monitoring-degraded` notice of kind `lock-held` that names the lock and the minutes held, writes no state, receipt or event file, and ends with a non-zero status
