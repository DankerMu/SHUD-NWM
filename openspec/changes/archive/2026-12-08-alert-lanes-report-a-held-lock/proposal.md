# The residency and frontier alert lanes report a lock that is held too long (#3576)

## Why

Both lanes take a non-blocking `flock` on `<state>.lock` and treat "lock held" as "another tick is running": the residency lane prints one line and exits 0, the frontier lane prints a `skipped` JSON and exits 0. Neither looks at how long the lock has been held. A holder that never returns — the one trigger found is a manual run from the runbook (it uses the production state path, hence the production lock) that is suspended or left open — silences every later tick, and the unit looks healthy. #3543 fixed the same shape in the download health probe; these are the two sibling lanes it named.

Owner decision (2026-12-08, on the issue): change the code of both scripts. Residency: #3543's rule — beyond the bound, exit 2 with a typed line, mailed by the unit's existing `OnFailure=`. Frontier: beyond the bound the script itself mails a lock-held notice on every tick through its existing sendmail path; the unit file and its "rc=2 sends no mail" meaning stay; no state write on that path. The helper is copied per script.

## What changes

Both scripts, same lock rule (the #3543 rule, `scripts/node27_download_health_alert.py::acquire_lock` is the model):

1. **Stamp.** `acquire_lock(path, now)`: a pass that gets the lock sets the lock file's mtime to its own `now` through the lock's descriptor. When the stamp cannot be written the lock is released and the pass ends with the error the script already gives for an unusable lock file (residency: `PARSE_FAILURE_RESIDENCY_CONFIG_INVALID`, exit 2; frontier: the `FRONTIER_ALERT_CONFIG_INVALID` JSON on stderr, exit 2 — its documented no-mail blind spot, not widened and not narrowed here).
2. **Age.** A pass that finds the lock held reads the lock file's mtime through its own descriptor: `held = now - mtime` in seconds. `held <= bound` — including a negative age (a stamp in the future) — is today's skip, unchanged byte for byte. `held > bound` is the new outcome below. The age is reported in whole minutes (`int(held // 60)`). A blocked pass never stamps: the lock file's mtime is the holder's. As in the model, `acquire_lock` still returns the descriptor or `None`, and the beyond-the-bound signal is raised after its catch-all `try` (inside it, it would be turned into the script's lock-file error).
3. **Bounds**, one constant per script, derived in a comment from the script's own unit: a oneshot that reaches `TimeoutStartSec` gets SIGTERM, SIGKILL after the default 90 s stop timeout, and is failed after another 90 s — `TimeoutStartSec + 180` is the longest a pass started by the unit can hold the lock. Residency: 300 + 180 = 480 → **900 s**. Frontier: 900 + 180 = 1080 → **1500 s** (below the 30-minute tick, so the first tick blocked by a stuck holder already reports).
4. **Residency, beyond the bound:** one typed line through the script's `_fail` — new code `PARSE_FAILURE_RESIDENCY_LOCK_HELD`, the reason names the lock path and the minutes — exit 2 (`EXIT_ERROR`). Nothing is observed, the state file is not read or written. The unit's `OnFailure=` mails it, on every tick, without deduplication (the dedup clock lives in the state file the lock protects).
5. **Frontier, beyond the bound:** the pass sends ONE mail through the existing outbox (`_Outbox.send`, the existing message builder; the runner is the one `main` was given, else `default_sendmail_runner` — the fallback `run_tick` applies today, which this path does not go through): event `monitoring-degraded`, new kind `lock-held`, subject in the existing degraded form (`[NHMS] monitoring-degraded: lock-held on node-27 frontier alerter`), body naming the lock path, the minutes held, the bound, what it means (no stall observation is being made while the lock is held) and what to do (find the process holding the lock; a manual run left open is the usual cause), then the existing `Now:` and `Runbook:` lines; `detail` is the kind, as for the other degraded mails. It prints one JSON line on stdout — `status` `degraded`, new code `FRONTIER_ALERT_LOCK_HELD`, `generated_at`, `lock_path`, `held_minutes`, `bound_seconds`, and the outbox records under `emails` without `recipient` and `at` (with `returncode` and `evidence`: on this path stdout is the only record of the mail; stdout goes to `frontier-alert.log`, so the address stays out of it as on a normal tick) — and returns **1** (the code the script already returns for a tick that is neither ok nor stalled). It does not observe, and it does not read or write the state file, the receipt or the events file. No deduplication: every tick, as long as the lock stays held. With `--dry-run` the mail is recorded and not sent, as everywhere else in the script. A failed send changes nothing else: same JSON (the record carries the error), same return code; nothing is persisted for a retry — a later tick sends a notice only while the lock is still held beyond the bound.

Docstrings of both scripts and the comment in `scripts/node27_frontier_stall_alert_once.sh` that describe the contended tick say the new rule. A `--dry-run` pass of the frontier script takes the lock and therefore stamps it; its help text ("zero side effects") excepts the lock stamp.

## Must preserve

- Held within the bound: residency — the one line `parse-failure-residency: another instance holds the lock; tick skipped`, exit 0, state untouched; frontier — the `skipped` / `FRONTIER_ALERT_CONCURRENT_INVOCATION` JSON, exit 0, no mail, no state / receipt / events write.
- Every other path of both scripts: observation, evaluation, state, receipt, events, mails, exit codes, the lock-file error paths, `--dry-run` taking the lock.
- The unit files and timers (no `OnFailure=` added to the frontier unit, no timeout changed); the env templates; the mail shim.
- Standard-library-only imports in both scripts; no shared module.
- The download health probe.

## Consequences and residuals to state in the PR

- A manual run from the runbook now stamps the production lock as well; one left open for longer than the bound turns the timer's ticks into reports (residency: a failure mail per tick; frontier: a lock-held mail per tick) instead of silence. The runbooks say so next to the manual commands.
- Frontier: a stamp that cannot be written, like a lock file that cannot be opened, is still exit 2 with no mail (the blind spot the runbook already names). Not changed: the owner decision keeps the unit's "rc=2 sends no mail" meaning.
- Frontier: the lock-held mail needs the mail path to work; when sendmail fails too, the only traces are the log line and the unit's exit status 1.
- A pass that is not started by the unit can hold the lock for up to the bound without a report (15 / 25 minutes): by design, the bound has to cover a legitimate pass. A manual run that stamped less than the bound before a tick is therefore reported one tick later (worst case the bound plus one tick: about 45 / 55 minutes).
- A false report is possible once in two narrow cases, both needing a manual run concurrent with a tick: a pass of the new version blocked by a holder of the old version (which never stamped, so the lock file's mtime is its creation time), and a blocked pass that reads the lock between the holder's `flock` and its stamp (it sees the previous tick's stamp). Cost: one extra mail. The download health probe (#3543) has the same shape.
- A holder stuck in uninterruptible I/O is not released by SIGKILL; no path to that was found in these two scripts (they read no NFS), and if it happens this change is what reports it.
- No deployment step: both units run the scripts from the production checkout; live with the next pull.

## Out of scope

The download health probe (#3543, done); unit timeouts; watchers without a lock (coverage freshness, the compute-plane health probes); non-watcher flock users; a shared lock helper in `packages/common`.

## Triage

Fixture level: compact (the issue's suggestion; a copy of a merged rule into two scripts). Risk packs: Alerting semantics (a new mail and a new exit path; no dedup by decision); Legacy compatibility (the within-bound skip byte-identical; `acquire_lock` signature used by tests). Not selected: Data correctness, Secrets (the mail names a lock path and a duration only), Concurrency beyond the lock rule itself, Public API.
