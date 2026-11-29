# scheduler-registry-refresh

## MODIFIED Requirements

### Requirement: The refresh timer's liveness is observable from independent signals before the freshness bound expires

The system SHALL provide a read-only, database-free health probe for the
file-provider refresh lane of the compute role that records the timer's unit-file state, active
state, next-elapse time, and the published manifest's age as four independent
signals, grades them into exactly one verdict, writes a bounded receipt, and
exits non-zero for every verdict other than healthy. The verdicts SHALL be
evaluated in a fixed precedence order — unreadable systemd evidence or an
instant ahead of the probe's clock, then
expired manifest, then stopped timer, then not-enabled timer, then unscheduled
timer, then stale manifest, then unresolvable manifest — with the first matching
condition winning and the healthy verdict reachable only when no other condition
matches. An unresolvable manifest age SHALL NOT mask any timer verdict, and the
two manifest-age comparisons SHALL be skipped rather than defaulted when no age
could be resolved. The probe SHALL NOT
enable, disable, start, stop, restart, or reload any systemd unit, and SHALL NOT
write any file under the provider store.

An instant ahead of the probe's clock is untrustworthy evidence, not an unresolvable age. When the time at which
the timer became inactive (read when the timer is not active), or the instant from which the published manifest's
age is computed (from whichever source resolved it), lies more than five minutes after the probe's own `now`, the
probe SHALL return the verdict it returns for unreadable systemd evidence, first in the precedence order and before
every timer verdict: the timer verdicts are measured on the same clock that is then in doubt. A manifest instant
ahead of the clock SHALL NOT be replaced by an older instant from the receipt history. An instant ahead of `now` by
five minutes or less SHALL be graded exactly as an instant in the past is; the comparison is made on the time
difference itself, not on a rounded age. The tolerance SHALL be a constant of the probe, not a tunable, and the
receipt SHALL carry the tolerance beside the values the rule is read from — the inactive-enter timestamp, the
manifest age (negative for an instant ahead of the clock) and the probe's own `now` — so the verdict can be
re-derived from the receipt alone. The next-elapse time is not covered by this rule.

#### Scenario: A stopped but still-enabled timer is detected

- **WHEN** the refresh timer reports an `ActiveState` other than `active`, the
  elapsed time since it became inactive exceeds the configured stopped-dwell,
  and the published manifest has not yet reached the consumer's 168-hour bound
- **THEN** the probe returns the `timer_stopped` verdict and a non-zero exit status
- **AND** the receipt records the unit-file state and active state as separate
  fields, so `enabled` alone can never be read as proof of liveness
- **AND** no systemd unit state is modified by the probe

#### Scenario: A deliberately stopped timer inside the operator dwell does not alarm

- **WHEN** the refresh timer reports `UnitFileState=enabled` with an
  `ActiveState` other than `active`, but the elapsed time since it became
  inactive is within the configured stopped-dwell threshold — the geometry of a
  live manual-publisher window, where the documented procedure stops the timer,
  runs the publisher, and starts it again
- **THEN** the probe does not return the `timer_stopped` verdict
- **AND** the remaining signals are still graded, so a stale or expired manifest
  in the same tick still produces a non-healthy verdict and a non-zero exit

#### Scenario: A timer left un-enabled is detected rather than graded healthy

- **WHEN** the refresh timer reports a `UnitFileState` other than `enabled` —
  including the `disabled` state the refresh installer deliberately leaves
  behind after an install or a rollback — and no higher-precedence condition
  matches
- **THEN** the probe returns the `timer_not_enabled` verdict and a non-zero exit status
- **AND** the healthy verdict is not reachable for such a timer, whether or not
  it happens to be active at that moment

#### Scenario: An enabled and active timer with no scheduled tick is detected

- **WHEN** the refresh timer is `active` with a `SubState` other than `running`
  but reports no next-elapse time, or a next-elapse time further away than the
  configured next-dwell threshold, and no higher-precedence condition matches
- **THEN** the probe returns the `timer_not_scheduled` verdict and a non-zero exit status

#### Scenario: A timer whose triggered refresh is still running is not graded unscheduled

- **WHEN** the refresh timer is `active` with `SubState=running` (systemd leaves
  the next elapse empty until the triggered refresh service finishes) and no
  next-elapse time is reported
- **THEN** the probe does not return the `timer_not_scheduled` verdict
- **AND** the remaining signals are still graded, so an expired or stale manifest
  or a timer that is not `enabled` still produces its non-healthy verdict

#### Scenario: Manifest age is graded independently of systemd state

- **WHEN** the most recent published provider manifest's generation time is older
  at or beyond the configured manifest-age threshold but not yet at the
  consumer's 168-hour bound, and no higher-precedence condition matches
- **THEN** the probe returns the `manifest_stale` verdict and a non-zero exit status
- **AND** when that age reaches or exceeds 168 hours the probe returns the
  distinct `manifest_expired` verdict
- **AND** every configurable threshold is range-checked so that it always leaves
  at least one full refresh cadence of margin below the consumer's 168-hour
  bound, and the stopped-dwell is additionally capped at one cadence; a
  configuration outside those ranges is rejected before any evidence is
  collected, and no accepted combination of thresholds grades a lane healthy
  once its timer has been enabled-but-inactive for longer than one cadence.
  This is deliberately scoped to the stopped-timer geometry: a timer that is
  active and due to tick shortly, whose manifest is merely older than one
  cadence, is healthy by design — the manifest-age threshold exists precisely to
  tolerate a slow-but-alive lane, and capping it at one cadence would defeat it

#### Scenario: The probe fails closed

- **WHEN** the systemd query cannot be executed or returns an error, or the
  timer is not active while reporting no parseable time at which it became
  inactive — leaving the stopped-dwell comparison undefined
- **THEN** the probe returns a non-healthy verdict and a non-zero exit status
- **AND** the healthy verdict is never produced as a fallback for missing evidence

#### Scenario: A failed refresh receipt does not mask a dead timer

- **WHEN** the latest refresh receipt cannot yield a published manifest's
  generation time — it is missing, unreadable, schema-invalid, or carries no
  registry provider, which is the shape a refresh run that fails before it
  assembles its provider list leaves behind — and the refresh timer is in a
  state that would otherwise grade as stopped or not enabled
- **THEN** the probe returns the timer verdict, not an evidence verdict, so the
  actionable fact is the one reported
- **AND** the manifest-age comparisons are skipped rather than treated as
  satisfied or violated

#### Scenario: The manifest age falls back to receipt history

- **WHEN** the latest refresh receipt cannot yield a generation time, but an
  earlier receipt in the runner's bounded history directory can
- **THEN** the probe resolves the manifest age from the most recent such
  receipt, ordered by the fixed-width UTC timestamp their filenames carry
- **AND** a candidate receipt reports the registry generation time the consumer
  would read: the post-publish time only when its outcome guarantees those bytes
  are on disk (published, published with a failed primary receipt, or dry-run),
  and otherwise the pre-run time, so a run that rolled the registry back can never
  make the manifest look fresher than it is
- **AND** the receipt records which source answered, distinguishing the latest
  receipt, a named history receipt, and no available source
- **AND** the scan is bounded in both the number of directory entries considered
  and the number of receipts opened, and each read refuses symlinks and is size-limited

#### Scenario: No resolvable manifest age is its own verdict

- **WHEN** neither the latest refresh receipt nor any receipt in the bounded
  history scan yields a registry generation time it can trust, and no
  higher-precedence condition matches
- **THEN** the probe returns a distinct unresolvable-manifest verdict and a
  non-zero exit status
- **AND** the healthy verdict is not reachable, and the recorded source is the
  no-source value

#### Scenario: The compute scheduler units are untouched

- **WHEN** the probe or its installer runs in any mode
- **THEN** the compute scheduler's timer is identical before and after the run in
  both its unit-file state and its active state
- **AND** the compute scheduler's service — a oneshot activated by that timer on
  its own cadence, and therefore not a unit whose active state any installer can
  hold still — is identical before and after the run in its unit-file state
- **AND** the comparison is performed per unit type for this reason, so that a
  oneshot activating on schedule mid-run is never mistaken for an installer
  having touched it
- **AND** the installer's protected-state baseline is captured at the start of
  every invocation, so the comparison always describes that one invocation and
  no on-disk baseline is ever interpreted across versions of the installer

#### Scenario: The probe installer reports a disarmed probe only when it really is

- **WHEN** the probe installer's install has placed the unit files and reloaded
  systemd and the probe timer or service then reads back as enabled or active,
  or its rollback runs and systemd refuses to disable or stop the probe timer or
  service
- **THEN** the run exits non-zero and does not report an installed-stopped or
  rolled-back status
- **AND** success is reported only after re-reading each probe unit on its own
  shows neither is enabled nor active, where a failed probe service left behind
  by a non-healthy verdict counts as disarmed and an unreachable user manager
  does not
- **AND** disarmed means inert rather than removed: rollback restores the unit
  files that preceded the first install recorded in the installer's restore
  baseline and never re-arms them

#### Scenario: The probe installer never disarms an armed probe or rewrites its baseline

- **WHEN** the probe installer's install runs while the probe timer or service
  is enabled or active
- **THEN** it exits non-zero, tells the operator to roll back first, and leaves
  every unit, unit file, and file under the installer's state root unchanged,
  including the per-invocation protected-state capture
- **AND** when it runs against a disarmed probe whose restore baseline is already
  marked complete, it keeps that baseline, so installing twice and then rolling
  back restores the unit files that preceded the first install
- **AND** a baseline whose completion marker is absent is captured afresh, so an
  interrupted first install never leaves a partial baseline in force

#### Scenario: A timer that became inactive in the future is not graded on its dwell

- **WHEN** the refresh timer is not active and the time at which it became inactive is two hours after `now`
- **THEN** the probe returns the unreadable-evidence verdict and exits non-zero
- **AND** neither the stopped-timer verdict nor the healthy verdict is returned on that tick

#### Scenario: A manifest dated in the future is not graded fresh

- **WHEN** the timer signals are healthy and the published manifest's instant is more than five minutes after `now`
- **THEN** the probe returns the unreadable-evidence verdict and exits non-zero

#### Scenario: A manifest dated in the future outranks a stopped timer

- **WHEN** the refresh timer has been inactive for longer than the stopped dwell and the published manifest's instant
  is more than five minutes after `now`
- **THEN** the probe returns the unreadable-evidence verdict, not the stopped-timer verdict, and exits non-zero

#### Scenario: A future-dated instant from the receipt history is not graded fresh

- **WHEN** the latest refresh receipt yields no generation time and the receipt history yields one that is more than
  five minutes after `now`
- **THEN** the probe returns the unreadable-evidence verdict and exits non-zero

#### Scenario: An instant inside the tolerance is graded as an instant in the past

- **WHEN** the timer is enabled and active with a scheduled tick, and the published manifest's instant is ahead of
  `now` by five minutes or less
- **THEN** the probe returns the healthy verdict and exits zero
