## ADDED Requirements

### Requirement: The two work-stalled verdicts SHALL name the stuck cycles on the probe's error output

When the verdict is `submission_stalled` or `no_progress_circuit_open`, the probe SHALL write, before its verdict line, a bounded summary of the no-progress tracker's open subjects grouped by cycle and reason, so that the alert built from the unit's last journal lines says which cycle is stuck. For `no_progress_circuit_open` the subjects SHALL be exactly the entries that made the verdict; for `submission_stalled` they SHALL be the entries the same suppression rules leave open from one pass on. Each group line SHALL give the cycle, the reason, the number of subjects, the range of their consecutive passes and at most three example subjects. The summary SHALL be at most seven lines, the verdict line SHALL remain the last line the probe writes for its verdict, and no character outside printable ASCII SHALL be copied from a subject id or a reason into a line. When no subject can be named and the frontier pass names cycles, the probe SHALL write one line naming those cycles instead. The verdict, the exit code, the receipt and the error output of every other verdict SHALL NOT change.

#### Scenario: A cycle whose candidates are all blocked is named once

- **WHEN** the tracker holds 132 candidate subjects of one cycle with the reason `blocked:permanent_failure_guard` at or above the circuit threshold and the verdict is `no_progress_circuit_open`
- **THEN** the error output has one line naming that cycle, that reason and `subjects=132` with three example models, followed by the verdict line

#### Scenario: The earliest stuck cycle is listed first

- **WHEN** the open subjects belong to two cycles
- **THEN** the line of the cycle with the earlier cycle time comes first

#### Scenario: The summary stays within its bound

- **WHEN** the open subjects form more than six groups
- **THEN** six group lines are written and one line gives the number of groups and subjects not listed

#### Scenario: A stalled submission names what the tracker holds so far

- **WHEN** the verdict is `submission_stalled` and the tracker holds unsuppressed subjects that are below the circuit threshold
- **THEN** those subjects are summarized before the verdict line

#### Scenario: A suppressed reason stays out of the summary

- **WHEN** a tracker entry's reason is suppressed by configuration and the entry is not on the frontier
- **THEN** no line counts it

#### Scenario: Nothing to name falls back to the frontier

- **WHEN** the verdict is `submission_stalled`, no tracker subject is open and the frontier pass worked on two cycles
- **THEN** one line names those two cycles before the verdict line

#### Scenario: A subject id cannot add a line

- **WHEN** a tracker subject id or reason contains a line break or another character outside printable ASCII
- **THEN** each such character is written as `?` and the number of lines is unchanged

#### Scenario: Other verdicts are untouched

- **WHEN** the verdict is any other one, `ok` included
- **THEN** the error output is the same as without this requirement
