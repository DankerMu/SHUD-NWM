# Design

One script, `scripts/node27_download_health_alert.py`, run by a oneshot unit every 30 minutes. Structure, state file, lock, dedup and `main()` seams follow `scripts/node27_parse_failure_residency_alert.py`; the report's closing `VERDICT` block follows `scripts/node27_coverage_freshness_alert.py`. It has no database part and no mail part.

`main(argv=None, *, now=None, monotonic=None, systemctl=None, readiness=None, env=None) -> int` — the four injected callables/values are the test seams: wall clock (UTC), monotonic clock (seconds), the function that runs `systemctl show` for one unit and returns its properties, and the readiness function.

## Rules

1. **Sources.** `NHMS_DOWNLOAD_HEALTH_SOURCES`, default `GFS,IFS`; every name must be `GFS` or `IFS`, at least one. Anything else is a configuration error.

2. **What the probe needs from the download configuration.** The download env file (`NHMS_DOWNLOAD_HEALTH_DOWNLOAD_ENV_FILE`, default `/home/nwm/NWM/infra/env/node27-download.env`) also holds the download role's database URL, so it is not handed to the process: the unit has no `EnvironmentFile=` for it, and the script reads the file as text and keeps only the assignments of these keys:

   | key | use | absent |
   |---|---|---|
   | `OBJECT_STORE_ROOT` | readiness root | configuration error |
   | `NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC` | cycle hours | configuration error |
   | `OBJECT_STORE_PREFIX` | readiness prefix | empty string — what the runner passes then |
   | `NODE27_DOWNLOAD_CYCLE_DELAY_HOURS`, `NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_<SRC>` | the runner's start delay, for the check below | the runner's default (8 h); the per-source key wins |

   Line grammar: a line whose first non-blank character is `#`, and a line that does not mention a wanted key at all, is skipped without being stored. A line mentions a key when the key's name occurs in it as a whole identifier — not directly preceded or followed by a letter, digit or underscore — so `NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_GFS=6` does not mention the shared delay key, and `XOBJECT_STORE_ROOT=…` or `OBJECT_STORE_ROOT_BACKUP=…` do not mention `OBJECT_STORE_ROOT`, while `export KEY=…`, `unset KEY`, `KEY+=…` and a value containing `${KEY}` do, and are errors. A line assigns a wanted key only in the exact form `KEY=value`, starting in column one, with a value made of `A-Z a-z 0-9 _ . / : , @ % + -` only. A wanted key that appears in any other shape — leading whitespace, `export `, a carriage return, quotes, any other character — or that is assigned twice is a configuration error that names the key and never the value: with such a line the wrapper's shell and this reader could disagree about the value. An empty value (`KEY=`) means what it means to the runner: an empty prefix is the empty string, an empty per-source delay falls back to the shared key, an empty shared delay to the default, an empty root or empty hours is a configuration error. The allowed hours and the delay are parsed with the runner's rules, including what they reject (`nan`, values outside 0..72); tests pin that the probe agrees with `scripts/node27_download_cycles.py::_allowed_cycle_hours` and `::_automatic_cycle_delay` on a table of inputs. A source whose deadline (rule 4) is not later than its delay is a configuration error: (B) would breach on every cycle.

3. **(A) Run too long.** For each source: `systemctl --user show nhms-node27-download@<SRC>.service -p LoadState,ActiveState,SubState,InactiveExitTimestampMonotonic` (argument list, no shell; subprocess timeout 30 s; binary `/usr/bin/systemctl`, overridable by `NHMS_DOWNLOAD_HEALTH_SYSTEMCTL` to an absolute path). The seam is `systemctl(unit, properties) -> dict[str, str]`; it raises one typed error for everything that keeps it from answering, and the default implementation maps `OSError`, a timeout and a non-zero exit to that error.
   - `LoadState` other than `loaded` → cannot see (an unknown unit answers exit 0 with `LoadState=not-found`, `ActiveState=inactive`; measured on node-27).
   - `ActiveState` `inactive` or `failed` → not running, check passes.
   - `ActiveState` `activating`, `active`, `deactivating` or `reloading` → running. Its start is `InactiveExitTimestampMonotonic` (microseconds on the monotonic clock; a oneshot never gets an `ActiveEnterTimestamp`). Run time = monotonic now − start. A start of 0, a non-integer, or a negative run time → cannot see. Run time ≥ the source's maximum → breach `run_too_long:<SRC>`.
   - Any other `ActiveState`, a missing property, a non-zero exit, a timeout or an `OSError` → cannot see.

4. **(B) Cycle incomplete.** For each source: the due cycle is the newest cycle time `C` at one of the allowed hours with `C + deadline hours(<SRC>) ≤ now` — found the way the runner finds its latest allowed cycle: reference = now − deadline, candidates on the reference's UTC date and the day before, the newest one not later than the reference (there always is one). Its readiness is `services.orchestrator.source_cycle_raw_manifest.nfs_raw_manifest_readiness(source_id=<SRC>, cycle_time=C, object_store_root=<root>, object_store_prefix=<prefix>)` — the call the runner makes in `_raw_cycle_readiness`. `status == "ready"` passes. Every other returned status — a missing manifest, a manifest whose files are missing or empty, a missing or unreadable object-store root — is the breach `cycle_incomplete:<SRC>:<YYYYMMDDHH>`, reported with the returned `status` and `reason`. An exception out of the call → cannot see. Only the due cycle is looked at. The runner tries the newest cycle first and the oldest unfinished one after it, so an older cycle that never completes is seen by (B) only while it is the due cycle; this limit is stated in the proposal and the runbook.

5. **Dedup.** State file `NHMS_DOWNLOAD_HEALTH_STATE_PATH` (absolute; default `/home/nwm/node27-download-health-alert/state.json`): `{"schema_version": 1, "breaches": {"<key>": {"first_observed_at": "<UTC ISO>", "last_alerted_at": "<UTC ISO>"}}}`. A breach present now is **due** when it has no entry or `now − last_alerted_at ≥` the re-alert interval; a due breach gets `last_alerted_at = now` (and `first_observed_at = now` when new). Entries whose breach is not present now are dropped. A missing file is an empty state; the file is written atomically (temporary file, mode 0600, `fsync`, `os.replace`); a file that does not parse or has another shape is a state error and is not rebuilt. A non-blocking `flock` on `<state>.lock` keeps two passes apart; the one that does not get it prints one line and exits 0.

6. **Exit code and state.**

   | situation | exit | state file |
   |---|---|---|
   | configuration error, state error (unreadable, corrupt, the lock cannot be opened, or the write fails), or any "cannot see" | 2 | not written |
   | else at least one due breach | 1 | written |
   | else (no breach, or only breaches already alerted within the interval) | 0 | written |

   Exit 2 mails on every tick while it lasts, as in the parse-residency lane: a probe that cannot see must not go quiet. That is why an unreadable object-store root is a (B) breach with dedup and not an exit-2 error: it is something the probe did see.

7. **Report.** Plain lines on stdout, at most 24, the `VERDICT` block last so that it is inside the 30 journal lines the handler mails:

   ```text
   download-health: source=IFS check=run state=activating run_minutes=345 max_minutes=90 result=BREACH
   download-health: source=IFS check=cycle cycle=2026120600 deadline_hours=12 readiness=missing reason=manifest_not_found result=BREACH
   download-health: source=GFS check=run state=inactive result=ok
   download-health: source=GFS check=cycle cycle=2026120612 deadline_hours=10 readiness=ready result=ok
   VERDICT: FAIL breaching=run_too_long:IFS,cycle_incomplete:IFS:2026120600 due=run_too_long:IFS,cycle_incomplete:IFS:2026120600
   VERDICT: runbook=docs/runbooks/production-ops/download-health-alert.md
   ```

   `VERDICT: OK` when nothing breaches; `VERDICT: OK suppressed=<keys> realert_hours=<n>` when breaches exist but none is due; `VERDICT: ERROR code=<CODE> …` for exit 2, with a stable code per cause (`CONFIG`, `DOWNLOAD_ENV`, `STATE`, `SYSTEMCTL`, `READINESS`) and the key or unit concerned. Values printed are unit states, numbers, cycle ids, the readiness function's `status` / `reason`, exception class names and paths the operator configured. No line of the download env file and no exception message is printed.

8. **Knobs** (process environment; the unit reads an optional `infra/env/node27-download-health-alert.env`):

   | key | default | rule |
   |---|---|---|
   | `NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES` and `…_<SRC>` | 90 | finite, ≥ 0; the per-source key wins |
   | `NHMS_DOWNLOAD_HEALTH_CYCLE_DEADLINE_HOURS_GFS` / `_IFS` | 10 / 12 | finite, > 0, ≤ 72 |
   | `NHMS_DOWNLOAD_HEALTH_REALERT_HOURS` | 6 | finite, > 0 |
   | `NHMS_DOWNLOAD_HEALTH_SOURCES` | `GFS,IFS` | rule 1 |
   | `NHMS_DOWNLOAD_HEALTH_STATE_PATH` | see rule 5 | absolute |
   | `NHMS_DOWNLOAD_HEALTH_DOWNLOAD_ENV_FILE` | see rule 2 | absolute |
   | `NHMS_DOWNLOAD_HEALTH_SYSTEMCTL` | `/usr/bin/systemctl` | absolute |

   A run maximum of 0 makes every running unit a breach, and is the setting of the hand-run receipt.

9. **Units.**
   - `nhms-node27-download-health-alert.service`: `[Unit] OnFailure=nhms-node27-unit-failure-alert@%n.service`; `Type=oneshot`; `WorkingDirectory=/home/nwm/NWM`; `Environment=PYTHONPATH=/home/nwm/NWM`; `EnvironmentFile=-%h/NWM/infra/env/node27-download-health-alert.env`; `ExecStart=/home/nwm/NWM/.venv/bin/python /home/nwm/NWM/scripts/node27_download_health_alert.py`; `TimeoutStartSec=120`; no `StandardOutput=` / `StandardError=` (the journal is the mail body); no `EnvironmentFile=` for the download env or the frontier env.
   - `nhms-node27-download-health-alert.timer`: `OnCalendar=*:10/30`, `Persistent=true` (the frontier lane has `:00/:30`, the parse lane `:15/:45`).
   - `infra/env/node27-download-health-alert.example`: every knob as a commented line.
   - `nhms-node27-unit-failure-alert@.service`: one more line in the comment that lists the consumers.

## Fail-safe direction

| what goes wrong | result |
|---|---|
| `systemctl` missing, failing, timing out, or the unit not loaded | exit 2, mail every tick |
| download env file missing, a wanted key missing or oddly shaped | exit 2 |
| state file corrupt | exit 2, file left for the operator |
| state file cannot be written, or the lock file cannot be opened | exit 2 (`STATE`) |
| a breach and a "cannot see" in the same pass | exit 2 with the breach in the report; the state is not touched, so a breach that had no entry yet mails once more on the first pass after the error, and one that had an entry stays suppressed until its interval |
| object-store root missing or unreadable | (B) breach for every source, deduped |
| readiness function raises | exit 2 |
| the probe itself hangs | `TimeoutStartSec=120` fails the unit → handler mails |
| two passes at once | the second exits 0 with one line |
| monotonic clock and unit timestamp disagree (negative run time) | exit 2 |
| download timer paused on purpose | nothing until the next deadline, then (B) |

A unit that is `failed` is not a breach of (A): a failing download is the runner's ordinary retry path, and what matters — the cycle not arriving — is (B).

## Measurements (node-27, read-only, 2026-12-07)

- `systemctl --user show` for an unknown unit: exit 0, `LoadState=not-found`, `ActiveState=inactive`. For a bogus instance of the download template: `LoadState=loaded`, `ActiveState=inactive`, `InactiveExitTimestampMonotonic=0` — hence rule 1 fixes the source names.
- Inactive download unit: `InactiveExitTimestampMonotonic=3614177106732` while `/proc/uptime` read 3614609 s — the property counts microseconds on the clock `time.monotonic()` reads. Three samples of a unit in mid-run (2026-12-07, GFS and IFS) all read `ActiveState=activating`, `InactiveExitTimestampMonotonic` equal to the uptime at which the run began (to the microsecond scale of the read), and `ActiveEnterTimestampMonotonic=0`. The `SubState` of a running oneshot is the bare word that the source scan of test 2.9 forbids, so the script requests the property but never spells its values.
- Run times from the wrapper logs, 2026-11-25 … 12-07 (runs that ended; the 2026-12-06 stall was killed and is not in the pairs): IFS, 24 real downloads — median 34.5 min, p90 79.3, max 150.4; two ran past 90 minutes (131.0 and 150.4) and finished with rc 0. GFS, 24 real downloads — median 17.2, p90 23.0, max 118.5 (one past 90).
- So at the decided default (A) would have mailed about three times in twelve days for runs that were slow and finished. All of these runs predate the read-timeout fix (#3531, deployed 2026-12-06) and the fail-fast and mirror changes (#3536, #3535). The default stays as decided; the runbook says what such a mail means, and the request to enable the timer carries a fresh measurement.
- (B): downloads begin at cycle time + 6 h (GFS) and + 8 h (IFS); the slowest finished IFS run of the period ended at about cycle time + 10.5 h, inside the 12 h deadline.

## Review focus

- Any path on which the probe reports OK without having seen both checks for every source.
- Any way the download env file's other lines (the database URL) reach the process environment, the state file, stdout or an exception message.
- The due-cycle arithmetic at the edges: exactly at the deadline, around midnight UTC, allowed hours `0,12` and `0,6,12,18`, a deadline longer than the cycle spacing.
- Dedup across ticks: appear → mail; persist → silent until the interval; clear → entry gone; reappear → mail; (B) moving from one due cycle to the next.
- The source scan: no unit-changing `systemctl` verb as a word anywhere in the script (prose included).
- The unit: bounded start timeout, `OnFailure=` in `[Unit]`, journal stdio, and nothing that loads a secret-bearing env file.
