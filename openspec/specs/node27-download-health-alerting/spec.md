# node27-download-health-alerting Specification

## Purpose
Define the node-27 download health alert: a read-only, timer-driven probe that reports, per download source, a
raw download unit that has been running past a configured maximum and a raw cycle of the download runner's
continuity window that is past its deadline and not ready by the scheduler's raw-manifest readiness rule, and,
on every pass, an autopipe unit that has been running past its own maximum. It signals through a non-zero exit
that the existing unit-failure handler mails, never reports OK for what it could not see, deduplicates per
breach, and takes only the non-secret keys it needs from the download role's environment file.

## Requirements

### Requirement: node-27 SHALL alert when a raw download runs too long or a due raw cycle is incomplete

A read-only probe on node-27 SHALL check, for each configured download source (GFS, IFS), (A) whether the source's download unit has been in a running state for at least a configured maximum (default 90 minutes), whatever the reason for the long run, and (B) whether the newest raw cycle whose deadline has passed — cycle time plus a per-source number of hours, default 10 for GFS and 12 for IFS — and every older allowed cycle of the download runner's continuity window for that source are ready by the same raw-manifest readiness rule the scheduler and the download runner use. Either condition is a breach, and each cycle that is not ready is a breach of its own. A unit that is inactive or failed is not a breach of (A). The probe SHALL signal a breach by a non-zero exit so that the existing unit-failure handler mails its report, and the report SHALL end with a verdict block that names the breaches.

The window SHALL begin where the runner's begins for a pass over that one source: at the configured continuity start time when one is set, otherwise at the oldest allowed cycle that has a raw manifest file for the source within the runner's continuity lookback before the runner's latest allowed cycle; when neither exists, only the newest cycle whose deadline has passed SHALL be checked. That newest cycle SHALL be checked whatever the window's begin. The report SHALL stay within its line bound however many cycles are not ready: one line per source SHALL summarise the older cycles (how many were checked, how many are not ready, the oldest and the newest of those), and the verdict block SHALL name a bounded number of breaches and count the rest.

The probe SHALL also check, on every pass and whatever sources are configured, whether the autopipe unit (`nhms-node27-autopipe.service`) has been in a running state for at least its own configured maximum (default 180 minutes), by the same rule as (A): whatever the reason for the long run, and an inactive or failed unit is not a breach. That breach SHALL have a key of its own, SHALL be deduplicated like the others, SHALL be named first in the verdict block so that the bound on named breaches never hides it, and its line of the report SHALL name the unit, the run time and the maximum. An autopipe unit whose state cannot be determined is a case of the next requirement, not OK.

The probe SHALL NOT change the state of any unit, SHALL NOT write under the object-store root, and SHALL NOT open a database connection.

#### Scenario: Download unit stuck in a running state

- **GIVEN** the IFS download unit has been `activating` for 345 minutes, the maximum is 90, the GFS download unit is inactive and both due raw cycles are ready
- **WHEN** the probe runs
- **THEN** it exits non-zero within that one pass, and the report names IFS, the run time and the maximum, and marks GFS as ok

#### Scenario: Run within the maximum

- **GIVEN** a download unit that has been running for less than the maximum
- **WHEN** the probe runs
- **THEN** that check passes

#### Scenario: Failed unit

- **GIVEN** a download unit whose last run failed and that is not running
- **WHEN** the probe runs
- **THEN** check (A) passes for it, and only check (B) decides

#### Scenario: Due raw cycle incomplete

- **GIVEN** the newest cycle of a source whose deadline has passed has no raw manifest, or a manifest whose files are missing
- **WHEN** the probe runs
- **THEN** it exits non-zero and the report names the source, the cycle and the readiness status and reason

#### Scenario: Object-store root unreadable

- **GIVEN** the object-store root is missing or unreadable
- **WHEN** the probe runs
- **THEN** every source's due cycle is reported as incomplete, as a breach subject to the dedup below

#### Scenario: Cycle not yet due

- **GIVEN** the newest cycle of a source has not reached its deadline
- **WHEN** the probe runs
- **THEN** that cycle is not checked, and the previous cycle whose deadline has passed is the one checked

#### Scenario: The probe only reads

- **GIVEN** the probe's source and a recording stand-in for `systemctl`
- **WHEN** the probe runs
- **THEN** the only `systemctl` invocations are `--user show` of the download units and of the autopipe unit, and the source contains no unit-changing verb

#### Scenario: Older cycle in the runner's window still incomplete

- **GIVEN** a source whose newest due cycle is ready, and an older allowed cycle inside the runner's continuity window that is not ready
- **WHEN** the probe runs
- **THEN** it exits non-zero, the breach is keyed by that source and that cycle, and the report's summary line for the source gives the number of older cycles checked and names the cycle

#### Scenario: Operator moves the window past a cycle that cannot be completed

- **GIVEN** an older cycle that has been alerting, and the continuity start time then set to a time after it
- **WHEN** the probe runs
- **THEN** that cycle is not checked, its entry is removed from the state file and the probe exits zero

#### Scenario: No manifest within the lookback

- **GIVEN** no continuity start time and no raw manifest file for the source within the lookback
- **WHEN** the probe runs
- **THEN** only the newest cycle whose deadline has passed is checked, as the runner selects only its latest allowed cycle

#### Scenario: Many cycles not ready

- **GIVEN** a window in which every older cycle of both sources is not ready
- **WHEN** the probe runs
- **THEN** the report stays within its line bound and ends with the verdict block, the verdict names a bounded number of breaches and counts the rest, and the state file holds one entry per cycle

#### Scenario: Autopipe unit stuck in a running state

- **GIVEN** the autopipe unit has been `activating` for 200 minutes, its maximum is 180, both download units are inactive and every checked raw cycle is ready
- **WHEN** the probe runs
- **THEN** it exits non-zero within that one pass, the report names the autopipe unit, the run time and the maximum, marks both sources as ok, and the verdict names the autopipe breach

#### Scenario: Autopipe tick within the maximum

- **GIVEN** the autopipe unit is inactive, failed, or has been running for less than its maximum
- **WHEN** the probe runs
- **THEN** that check passes and the report has one line for the autopipe unit

#### Scenario: Autopipe unit cannot be seen

- **GIVEN** `systemctl show` for the autopipe unit fails, times out, or answers `LoadState=not-found`
- **WHEN** the probe runs
- **THEN** it exits with the error code, the verdict names the autopipe unit, the checks of the sources are still listed, and the state file is unchanged

### Requirement: The download health probe SHALL never report OK for what it could not see

When the probe cannot determine a check — `systemctl` fails, times out or returns an unusable answer, the download unit is not loaded, the configuration or the download environment file cannot be read as required, the readiness rule raises, or the probe's state file is corrupt or cannot be written — it SHALL exit with a code distinct from both OK and breach, SHALL print a verdict naming the cause, and SHALL leave its state file unchanged. The probe's unit SHALL have a bounded start timeout so that a hanging probe becomes a failed unit. A pass that finds the probe's lock held SHALL skip silently only while the lock has been held for no longer than a fixed bound; beyond it the probe SHALL exit with the error code and name the held lock, on every tick, because a holder that never returns would otherwise silence the probe for good. Output of `systemctl` that cannot be decoded, and a configured value outside its accepted range, SHALL end in the error code as well, never in an unhandled exception.

#### Scenario: systemctl cannot be queried

- **GIVEN** `systemctl show` for a download unit fails, times out, or answers `LoadState=not-found`
- **WHEN** the probe runs
- **THEN** it exits with the error code, the verdict names the unit, and the state file is unchanged

#### Scenario: Corrupt state file

- **GIVEN** a state file that does not parse
- **WHEN** the probe runs
- **THEN** it exits with the error code and does not rebuild the file

#### Scenario: Bounded unit

- **GIVEN** the probe's unit file
- **WHEN** its directives are read
- **THEN** it has a finite `TimeoutStartSec`, an `OnFailure=` naming the unit-failure handler, and no redirection of its output away from the journal

#### Scenario: Lock held beyond the bound

- **GIVEN** another pass has held the probe's lock for longer than the bound
- **WHEN** the probe runs
- **THEN** it exits with the error code, the verdict names the held lock, and the state file is unchanged

#### Scenario: Lock held briefly

- **GIVEN** another pass took the probe's lock less than the bound ago
- **WHEN** the probe runs
- **THEN** it prints that the tick is skipped and exits zero, and the state file is unchanged

#### Scenario: systemctl output cannot be decoded

- **GIVEN** `systemctl show` answers bytes that are not valid text
- **WHEN** the probe runs
- **THEN** it exits with the error code and the verdict names the unit, without an unhandled exception

### Requirement: Download health alerts SHALL be deduplicated per breach

The probe SHALL keep a state file with one entry per current breach. A breach SHALL cause a non-zero exit when it first appears and then at most once per re-alert interval (default 6 hours) while it lasts; in between the probe SHALL exit zero and say that the breach is suppressed. An entry SHALL be removed when its breach is no longer present. A state entry dated later than the current time SHALL NOT suppress its breach: the breach SHALL alert in that pass and the entry's instants that are later than the current time SHALL be set to the current time. The maximum run time, the per-source deadlines, the re-alert interval, the sources and the state path SHALL be configurable, and a deadline that is not later than the runner's start delay for that source SHALL be rejected as a configuration error.

#### Scenario: Persistent breach

- **GIVEN** a breach present on two passes thirty minutes apart
- **WHEN** the probe runs each time
- **THEN** the first pass exits non-zero and the second exits zero with the breach listed as suppressed

#### Scenario: Re-alert

- **GIVEN** a breach still present after the re-alert interval
- **WHEN** the probe runs
- **THEN** it exits non-zero again

#### Scenario: Cleared breach

- **GIVEN** a breach that is no longer present
- **WHEN** the probe runs
- **THEN** its entry is removed from the state file, and a later reappearance alerts at once

#### Scenario: State entry dated in the future

- **GIVEN** a breach whose state entry says it was last alerted at a time later than now (the clock went backwards)
- **WHEN** the probe runs
- **THEN** it exits non-zero for that breach and the entry's alert time becomes the current time

### Requirement: The download health probe SHALL not load the download role's secrets

The probe SHALL take from the download environment file only the object-store root, the object-store prefix, the allowed cycle hours, the runner's cycle-delay hours, and the runner's continuity start time and continuity lookback. No other line of that file SHALL reach the probe's process environment, its state file or its output, and the probe's unit SHALL NOT load that file. A continuity start time or lookback that the runner would reject SHALL be a configuration error that names the key and not the value.

#### Scenario: Environment file with a database URL

- **GIVEN** a download environment file that contains a database URL next to the wanted keys
- **WHEN** the probe runs
- **THEN** the URL appears neither in its output, nor in its state file, nor in its process environment

#### Scenario: Oddly shaped value

- **GIVEN** one of the wanted keys assigned in a shape the shell and a plain reader could read differently (quotes, whitespace, `export`, expansion characters)
- **WHEN** the probe runs
- **THEN** it exits with the error code, names the key and does not print the value

#### Scenario: Continuity key the runner would reject

- **GIVEN** a continuity lookback that is not a number in the runner's accepted range, or a continuity start time the runner's parser rejects
- **WHEN** the probe runs
- **THEN** it exits with the error code before observing anything, names the key and does not print the value
