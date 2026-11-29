# scheduler-stall-alerting

## ADDED Requirements

### Requirement: An instant ahead of the stall probe's clock SHALL be untrustworthy evidence

The stall probe SHALL treat the scheduler timer's last trigger, and the recorded start time of the newest pass
artifact in the graded window, as untrustworthy evidence when the instant lies more than five minutes after the
probe's own `now`: it SHALL return the probe-failed verdict and exit non-zero, and the healthy verdict SHALL NOT be
reachable on that tick. The check SHALL apply whether or not the scheduler service is running. An instant that is
ahead of `now` by five minutes or less SHALL be graded exactly as an instant in the past is; the comparison is
made on the time difference itself, not on a rounded age. The tolerance SHALL be
a constant of the probe, not a tunable. The receipt SHALL name the instant, the number of minutes it is ahead, and
the tolerance.

An age is graded against an upper bound only, and an instant in the future gives a negative age that no upper bound
can fail on; the probe's clock and the clock or zone behind the instant then disagree, which is the state in which
the age checks can no longer detect a lane that has died.

#### Scenario: A last trigger far ahead of now is not graded healthy

- **WHEN** the scheduler timer is enabled and active, the service's last result is success and it is not running,
  the pass artifacts are healthy, and the timer's last trigger is 238 minutes after `now`
- **THEN** the probe returns the probe-failed verdict and exits non-zero
- **AND** the receipt carries the last trigger, the minutes it is ahead and the five-minute tolerance

#### Scenario: The check is not skipped while a pass is running

- **WHEN** the scheduler service is running and the timer's last trigger is 30 minutes after `now`
- **THEN** the probe returns the probe-failed verdict and exits non-zero
- **AND** the same holds when the service is running and it is the newest pass artifact's start time that is
  more than five minutes after `now`

#### Scenario: A newest pass that starts in the future is not graded healthy

- **WHEN** the units are healthy and the newest pass artifact in the graded window records a start time more than
  five minutes after `now`
- **THEN** the probe returns the probe-failed verdict and exits non-zero

#### Scenario: An instant inside the tolerance is graded as before

- **WHEN** the timer's last trigger, or the newest pass artifact's start time, is ahead of `now` by five minutes or
  less and every other signal is healthy
- **THEN** the probe returns the healthy verdict and exits zero
