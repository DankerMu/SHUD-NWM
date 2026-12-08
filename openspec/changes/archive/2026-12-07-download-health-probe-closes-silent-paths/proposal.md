# The download health probe closes four paths that are silent or untyped (#3543)

## Why

`scripts/node27_download_health_alert.py` (#3534) promises: what it cannot see is never OK and always exit 2. Four paths break that promise.

1. **A lock that is never released silences the probe for good.** A pass stuck in an uninterruptible NFS read keeps the `flock` on `<state>.lock`; systemd fails that one unit run (one mail), cannot kill the process, and every later tick prints `another pass holds the lock; tick skipped` and exits 0. The watchdog is mute while looking healthy.
2. **A clock that went backwards suppresses alerts.** `dedup` treats a `last_alerted_at` in the future as "alerted recently" for the size of the jump plus the re-alert interval. `run_too_long:<SRC>` has a fixed key and is suppressed for the whole time.
3. **A naive `now` is read as host-local time.** Only callers that inject `now` are affected (tests, manual use); production passes none.
4. **Two paths end in a traceback and exit 1** — the alert code — instead of a typed exit 2: `systemctl` output that is not UTF-8 (`UnicodeDecodeError` out of `subprocess.run(text=True)`), and a run maximum so large that its microsecond value overflows (`OverflowError` in `check_run`).

## What changes

- `scripts/node27_download_health_alert.py`
  - **Lock age.** The pass that takes the lock stamps the lock file's mtime with its own `now`. A pass that cannot take the lock reads that mtime: age above `LOCK_HELD_MAX_SECONDS = 600` → exit 2, `VERDICT: ERROR code=STATE … reason=lock_held`, state file untouched; otherwise (including a negative age) the existing one line and exit 0. 600 s is above the unit's `TimeoutStartSec=120` plus systemd's default stop timeouts with margin. A constant, not a knob. While the lock stays held every tick exits 2 and the unit's `OnFailure=` sends one mail per tick (intended: the watchdog is blind); the mails end when the stuck process is gone or the timer is stopped. Accepted residual: between a new holder's `flock` and its stamp (microseconds) the mtime is still the previous pass's, so a second pass arriving in exactly that window reports `lock_held` once. The oneshot unit never overlaps itself and the runbook's manual command uses its own state path, so this needs a manual run on the default state path colliding with a timer tick; no re-read or sleep is added for it. Likewise a clock that jumps forward by more than the bound while a healthy pass holds the lock makes a second pass report `lock_held` once; it needs the same overlap.
  - **Future instants.** A state entry whose `last_alerted_at` or `first_observed_at` is later than `now` is due: the breach alerts in this pass and the entry is re-stamped (`last_alerted_at = now`; `first_observed_at = now` if it was in the future, kept otherwise). Self-healing; one mail too many rather than silence.
  - **Naive `now`.** `main(now=<naive datetime>)` raises `ValueError` before anything is read.
  - **Undecodable `systemctl` output** → `SystemctlUnavailable("undecodable_output")` → exit 2, `code=SYSTEMCTL`.
  - **Run maximum bounded.** `NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES[_<SRC>]` above `MAX_RUN_MAX_MINUTES = 4320` (72 h, the bound the deadlines already have) → exit 2, `code=CONFIG … reason=out_of_range`, before anything is observed.
- Tests for each; runbook (the dedup paragraph, the exit-code table, the lock lines, the `STATE` / `SYSTEMCTL` rows, the run-maximum row of the knob table); the env template's comment on the range; spec `node27-download-health-alerting`: the "never report OK" and "deduplicated per breach" requirements each gain a sentence and a scenario.

## Must preserve

- A pass that finds the lock held for less than the bound: one line, exit 0, state file unchanged (the existing test's assertions unedited).
- Every existing verdict, exit code, dedup decision and state-file byte for inputs without a future instant; the re-alert interval arithmetic; removal of cleared breaches.
- The probe only reads: no new `systemctl` verb, nothing written besides its state file and the lock file's timestamps (`os.utime` sets atime and mtime together).
- Exit 2 never writes the state file. What the report may print (no env line, no exception message).
- Unit files unchanged (`TimeoutStartSec`, `OnFailure=`).

## Out of scope

- The same lock-skip pattern in `scripts/node27_parse_failure_residency_alert.py` and `scripts/node27_frontier_stall_alert.py` (named in the PR; own issue if wanted).
- Unit-file timeouts; deployment (the probe runs from the production checkout, so this goes live with the next pull of that checkout (the second rollout batch) — no unit change).
- A stale-cycle lane (#3545) and watching the autopipe unit (#3557).

## Triage

Fixture level: compact — one script and its test file; no schema, no migration; the spec gains two scenarios.
Risk packs: Error handling (exit codes are the contract); File IO (lock file mtime, state file never written on exit 2); Config (a new upper bound rejects values that were accepted before); Documentation. Not selected: Concurrency beyond the lock itself, Secrets, Public API.
