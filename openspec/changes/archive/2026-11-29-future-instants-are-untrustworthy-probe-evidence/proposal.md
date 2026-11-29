# Proposal: an instant ahead of the probe's clock is untrustworthy evidence (#3484)

## Why

Both watchdog probes of the compute role grade an age only against an upper bound. An instant that lies in the
future gives a negative age, and no upper bound can fail on a negative number, so the probe reports health in exactly
the state in which it can no longer see a dead lane: its clock and the clock (or zone) behind the instant disagree.

- Stall probe (`scripts/node22_scheduler_stall_health.py`): `_age_minutes` returns `now - moment` unclamped. The
  trigger-age verdict fails only on `age >= max_trigger_age_minutes`, and the artifact-age verdict has the same shape
  for the newest pass. Measured while writing the zone tests of #3480: with the parser's UTC branch removed and
  `TZ=America/New_York`, the receipt carried `last_trigger_age_minutes = -238.0` and the verdict stayed `ok`, exit 0.
- Refresh timer-health probe (`scripts/node22_refresh_timer_health.py`): the stopped-timer verdict fails only on
  `now - became_inactive > dwell`, and both manifest-age verdicts only on `age >= threshold`.

`scheduler-stall-alerting` says the last trigger is graded when it is "older than the configured bound" and says
nothing about an instant in the future; `scheduler-registry-refresh` likewise. No test covers one.

Owner ruling of 2026-11-29 on #3484: fix both probes in one change; tolerance five minutes; the instant is reported
as `probe_failed` (untrustworthy evidence, non-zero exit), no new verdict; the check also applies while a pass is
running.

## What changes

- Stall probe: the scheduler timer's last trigger, and the start time of the newest pass artifact in the graded
  window, are untrustworthy when more than five minutes after `now`. The probe returns `probe_failed`, also while the
  scheduler service is running (the in-flight gate of the trigger-age and artifact-age verdicts does not skip it).
- Refresh timer-health probe: the time at which the timer became inactive (read when the timer is not active), and
  the instant the manifest age is computed from, are untrustworthy when more than five minutes after `now`. The
  probe returns `probe_failed`, first in its precedence order and before every timer verdict. The requirement is
  MODIFIED, not added to: its precedence list is enumerated and it says an unresolvable manifest age does not
  mask a timer verdict. A future-dated manifest is not an unresolvable age: the timer verdicts are measured on
  the same clock that is then in doubt, and a future-dated latest receipt is not replaced by an older instant
  from the history (which would grade fresh and hide the problem). The 13 existing scenarios are carried over
  byte for byte.
- The tolerance is a constant of each probe (the two probes are standalone scripts and share no module), not a
  tunable. An instant ahead by five minutes or less is graded exactly as before.
- Each receipt names the instant, how far ahead it is, and the tolerance, so the verdict can be re-derived.
- Runbooks: the `probe_failed` disposal of each probe gains the new cause and what to check (host clock, zone).

## What does not change

- No verdict is added, removed or reordered; `probe_failed` keeps precedence 1 in both probes. No threshold, env key,
  unit file or installer changes. The probes stay read-only.
- The refresh probe's next-elapse check. A next elapse in the past is the opposite direction and is not what the
  ruling covers; what systemd shows there while a timer is waiting was not measured, and a wrong rule would mail
  every hour. A dead timer is still caught by manifest age. The exclusion and its reason are posted on #3484
  for the owner (task 6.1).
- The parsers and their zone handling (#3480).

## Why five minutes cannot fire on a healthy host

Read on the compute control host on 2026-11-29 (read-only): every graded instant is written by that host's own clock
(systemd for the two timers, the scheduler for pass artifacts, the refresh for the manifest); the host is NTP
synchronised (`NTPSynchronized=yes`, chrony offset below one millisecond); the two probes' latest receipts carried a
trigger age of 0.0113 minutes, a newest-pass age of 5.44 minutes and a manifest age of 5.35 hours. Each probe keeps
only its latest receipt, so there is no history to scan. A zone misread is at least fifteen minutes (the smallest
zone offset step) and a clock step that matters is larger than five minutes; sub-second negative ages (the probe and the scheduler timer fire in the same
second) stay inside the tolerance.

## Deployment

The probes run from the production checkout of the compute role. The change takes effect there only after that
checkout is fast-forwarded, which is a separate production action with its own go-ahead.
