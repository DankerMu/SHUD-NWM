## ADDED Requirements

### Requirement: A parse-failure residency pass SHALL report a lock that is held beyond a bound

A parse-failure residency pass that finds its lock held by another pass SHALL skip without alerting only while the lock has been held for no longer than a fixed bound, measured from the time the holding pass stamped on the lock when it acquired it. Beyond the bound the pass SHALL exit with the typed error status and a line that names the held lock and how long it has been held, on every tick, without reading or writing the state file, because a holder that never returns would otherwise silence the lane for good. The bound SHALL be longer than the longest time a pass started by the lane's unit can hold the lock.

#### Scenario: Lock held beyond the bound

- **GIVEN** another pass has held the lock for longer than the bound
- **WHEN** a pass starts
- **THEN** it exits with the typed error status, its line names the held lock and the minutes held, and the state file is unchanged
