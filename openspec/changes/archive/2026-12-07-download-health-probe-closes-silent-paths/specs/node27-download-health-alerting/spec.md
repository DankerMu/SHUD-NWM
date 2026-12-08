## MODIFIED Requirements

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
