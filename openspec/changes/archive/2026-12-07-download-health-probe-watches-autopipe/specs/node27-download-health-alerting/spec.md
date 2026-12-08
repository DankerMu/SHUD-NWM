## MODIFIED Requirements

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

