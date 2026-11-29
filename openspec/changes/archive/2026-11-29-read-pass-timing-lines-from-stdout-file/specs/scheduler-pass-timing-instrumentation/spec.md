## REMOVED Requirements

### Requirement: Stdout emission uses one JSON line per event, versioned

**Reason**: its scenario "journald captures live stage transitions" tells an operator to read the timing lines with `journalctl`, but the compute role's scheduler unit appends stdout to a file and the lines never reach the journal. A scenario title cannot be changed in place, so the requirement is removed and added again.

**Migration**: the requirement "Stdout emission uses one flushed JSON line per event, versioned" below carries the same two paragraphs and the scenario "No multi-line output" unchanged, adds the flush clause and the place where the lines are read, and replaces the journald scenario.

## ADDED Requirements

### Requirement: Stdout emission uses one flushed JSON line per event, versioned

At every `NHMS_SCHEDULER_TIMING_LEVEL` (including `pass`), the scheduler SHALL emit one complete JSON line to stdout per pass entry and pass exit. At levels `stage` and `candidate`, the scheduler SHALL additionally emit one complete JSON line per stage entry and stage exit. Candidate-layer events SHALL NOT reach stdout at any level. The rollback posture in design D3/rollback-note relies on `NHMS_SCHEDULER_TIMING_LEVEL=pass` preserving pass-boundary regression detection while silencing stage/candidate output.

Every stdout line SHALL be a self-delimited JSON object terminated with `\n`, containing at minimum `schema_version` (fixed string `"nhms.scheduler_pass_timing.v1"`), `ts` (UTC ISO 8601), `pass_id`, `level`, `phase`.

The scheduler SHALL flush each line when it writes it, so that a line is readable while the pass is still running whatever stdout is connected to. Where the lines can be read is decided by the unit that runs the scheduler, not by the scheduler. The compute role's scheduler unit (`infra/systemd/node22/nhms-compute-scheduler.service`) routes stdout with `StandardOutput=append:` to a file (and stderr with `StandardError=append:` to another); the lines are read from the stdout file and are not in the unit's journal.

#### Scenario: The unit's stdout file shows live stage transitions

- **WHEN** an operator follows the file named by the `StandardOutput=append:` setting of the compute role's scheduler unit (for example with `tail -f`) during an active pass
- **THEN** each stage entry is visible within one flush interval as a single-line JSON record containing `schema_version="nhms.scheduler_pass_timing.v1"`, `ts`, `pass_id`, `level`, and `phase`
- **AND** each line is independently parseable by `jq`.

#### Scenario: The journal of the unit carries no timing line

- **WHEN** the compute role's scheduler unit routes stdout and stderr with `StandardOutput=append:` and `StandardError=append:`, and an operator runs `journalctl --user -u nhms-compute-scheduler.service`
- **THEN** no line with `schema_version="nhms.scheduler_pass_timing.v1"` is shown
- **AND** the lines shown are the ones the service manager writes about the unit.

#### Scenario: No multi-line output

- **WHEN** the timing collector emits any stdout line
- **THEN** the line contains exactly one `\n` at its end
- **AND** contains no embedded newlines inside the JSON body.
