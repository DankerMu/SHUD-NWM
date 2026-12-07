# A node-27 probe that says when a raw download is stuck or late

Issue #3534 (follow-up of #3531). Owner decision 2026-12-07: a new read-only timer-driven probe on node-27 that checks two things per source — the download unit has been running longer than a threshold (default 90 minutes), and the raw cycle that should be complete by now is not (default GFS cycle time + 10 h, IFS + 12 h) — mailing through the existing channel, with its own dedup and configurable thresholds. Tests and smoke runs send no real mail. Enabling it on node-27 needs a separate go-ahead.

## Why

On 2026-12-06 `nhms-node27-download@IFS.service` sat in `activating` for 5 h 45 min on a connection that no longer delivered data. Nothing alerted: the unit is a oneshot without a start timeout and without `OnFailure=`; `activating` is not `failed`; the frontier lane's stall clock is reset by the other source's progress; the coverage and parse lanes look at other things. The stall was noticed by accident. #3531 removed that cause; the next stall of a different kind would be just as silent.

## What changes

- New script `scripts/node27_download_health_alert.py`: one short read-only pass per timer tick. Per source it reads the state of `nhms-node27-download@<SRC>.service` with `systemctl --user show` and the readiness of one raw cycle with the scheduler's own rule (`nfs_raw_manifest_readiness`). It changes no unit, writes nothing but its own state file, and opens no database connection.
  - **(A) run too long**: the unit is in a running state and its current run began at least `run max` minutes ago.
  - **(B) cycle incomplete**: the newest cycle whose deadline (cycle time + per-source hours) has passed is not `ready`.
  - **Cannot see**: `systemctl` fails or answers something unusable, the unit is not loaded, the configuration cannot be read, the state file is corrupt → never "ok".
- The alert is the non-zero exit: the unit carries `OnFailure=nhms-node27-unit-failure-alert@%n.service`, the existing handler mails the journal tail. The script prints a report whose last lines are a `VERDICT` block.
- Dedup in a state file: a breach mails when it appears and then at most once per re-alert interval while it lasts; a cleared breach leaves the state.
- New units `infra/systemd/nhms-node27-download-health-alert.{service,timer}` (every 30 minutes at `:10` / `:40`, bounded `TimeoutStartSec`), a commented env template, a runbook page, and a new capability spec `node27-download-health-alerting`.

## Deviations from the issue text

- (B) is a wall-clock deadline per source, as the owner decided; the issue's design notes spoke of "cycles behind".
- Install and enable steps go into the lane's own runbook page, like the two existing lanes; `service-bringup.md` does not carry them for any lane.
- The compute-side probe's "standard library only / no `services` import" tests are not copied: this probe imports the scheduler's readiness rule on purpose. The source scan for unit-changing `systemctl` verbs is copied.
- The `VERDICT` block follows the coverage-freshness lane; the parse-residency lane (whose state and dedup this copies) has none.
- Acceptance bullet 3 of the issue ("a legitimate long wait for the upstream is not a false alarm") is not met as written: (A) is a plain run-time limit, as the owner decided, and a run past it is a breach whatever its cause. For IFS the in-command wait is removed by #3536. The GFS adapter still polls for an unpublished file (up to its own `max_wait_seconds`), so a GFS run that waits for NOMADS past the limit mails; the runbook says how to read that mail. One GFS run in the measured twelve days was past 90 minutes.
- (B) looks at one cycle per source, the newest whose deadline has passed. The runner tries the newest cycle first and the oldest unfinished one after it, so an older cycle that never completes alerts only while it is that newest due cycle — at most one cycle spacing — and is silent afterwards.
- No timer-state check. A download timer that is not running shows up through (B) at the next deadline; a third signal would also mail whenever an operator pauses the timer on purpose.
- The issue asks for defaults derived from node-27's logs. The owner fixed the defaults (90 min; +10 h; +12 h); the measurement is recorded in design.md and goes into the enable request: in the twelve days before 2026-12-07, 2 of 24 real IFS downloads ran past 90 minutes and finished normally.

## Must preserve

- `nhms-node27-download@.service` / `.timer`, the runner (`scripts/node27_download_cycles.py`), the wrapper and the adapters are not touched. The three existing alert lanes and the failure handler script are not touched (the handler unit's comment list of consumers gains one line).
- The probe never runs a `systemctl` verb other than `show`, never writes under the object-store root, never reads `DATABASE_URL` or any other secret into its environment.
- No test and no smoke run sends mail: the script has no mail path of its own, and nothing in the PR starts the unit.

## Out of scope

- Self-healing (restarting a stuck unit); a start timeout on the download unit; `OnFailure=` on the download unit.
- The autopipe unit's same shape (`TimeoutStartSec=0`, no `OnFailure=`): reported in the issue, not done here.
- Installing the units and enabling the timer on node-27: a manual production step that needs the owner's go-ahead.

`design.md` carries the rules, the measurements, the failure directions and the review focus.

## Triage

```text
Issue type: feature (production alert lane)
Fixture level: expanded
Upstream suggested level: expanded
Blast radius: a stuck or late download stays silent (missed alert); a healthy pipeline mails every tick (alert fatigue, real mail to the owner); the probe hangs or changes a unit; the writer DSN leaks into the probe's environment or its journal; the probe disagrees with the runner about which cycle is due or what "complete" means.
Selected risk packs: Error handling / fail-safe direction; Config / env; Concurrency / shared state; File IO / path safety; Auth / secrets; Time / clocks; Public API / CLI (exit codes, report format); Documentation; Release / deployment (reasons in tasks.md)
Evidence floor: tasks.md section 4
```
