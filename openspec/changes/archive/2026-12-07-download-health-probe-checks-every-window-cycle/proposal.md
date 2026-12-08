# The download health probe checks every cycle of the runner's window, not only the due one (#3545)

## Why

Check (B) of `scripts/node27_download_health_alert.py` looks at one cycle per source: the newest allowed cycle whose deadline has passed. With allowed hours `0,12` a cycle is "the due cycle" for 12 hours; after that nothing looks at it again.

The download runner does keep looking: when the newest allowed cycle is ready it selects the **oldest** not-ready cycle of its continuity window, on every tick. A cycle that can never be completed (upstream no longer serves it) is retried every 30 minutes, blocks the back-fill of every other old cycle behind it, and after at most two mails nobody is told — for up to 14 days, until the cycle leaves the lookback and raw retention removes what is left. No other lane covers it: the coverage lane (§11) and the frontier lane (§10) compare frontiers (maxima), and a missing old cycle moves neither. The runbook's pointer "旧 cycle 的缺口看 §11 覆盖车道" is wrong.

Owner decision (2026-12-07): one alert key per cycle, existing 6 h re-alert.

## What changes

- `scripts/node27_download_health_alert.py`
  - (B) checks, per source, the due cycle (as today) **and every older allowed cycle of the runner's continuity window**. Each not-ready cycle is a breach with the existing key shape `cycle_incomplete:<SRC>:<YYYYMMDDHH>`; dedup is unchanged (one clock per key).
  - The window start is computed by the runner's own rule for a single-source pass (the production units are `nhms-node27-download@<SRC>`): the explicit `NODE27_DOWNLOAD_CONTINUITY_START_TIME` when set; otherwise the oldest allowed cycle that has a raw manifest file for that source within `NODE27_DOWNLOAD_CONTINUITY_LOOKBACK_DAYS` (default 14) before the runner's latest allowed cycle; with neither, there is no older cycle to check. Moving the start past a dead cycle — the first step of the remedy the env template documents — therefore stops the runner's retries and the probe's alert together. The template's second step matters as much afterwards: an explicit start ignores the lookback, so it has to be unset once that cycle has left it; otherwise, when raw retention removes cycles after the start, the runner goes back to them and the probe reports each one (runbook §14.3 says so).
  - The two keys are read from the download env file through the existing plain-text reader (shape validation included); invalid values are exit 2 `code=CONFIG`, naming the key and not the value.
  - Report: the two existing lines per source are unchanged; a third line `check=backlog` appears for a source only when older cycles were checked, with their count, the number not ready and the oldest / newest not-ready cycle. The `VERDICT` lists (`breaching=`, `due=`, `suppressed=`) name at most 8 keys each and then `+<n>` — a deviation from the issue's acceptance line "`breaching=` lists every key": 29 keys make a line of about 1 kB, beyond the 998 characters a mail line may have; the state file holds every key and the backlog line gives the range.
- `tests/test_node27_download_health_alert.py`: new tests, parity with the runner's functions included.
- `infra/env/node27-download-health-alert.example` (the definition of (B), the keys read from the download env file), the comments of `infra/systemd/nhms-node27-download-health-alert.service` ("four keys", "two manifest reads"; no directive changes), `infra/env/README.md` (the key list).
- Runbook `docs/runbooks/production-ops/download-health-alert.md` §14.1–§14.3: the criterion, the new line, what to do with a cycle that can never be completed; the "盲区" paragraph and the wrong §11 pointer go.
- Spec `node27-download-health-alerting`: requirement (B) and the secrets requirement (two more keys).

Rules, order of evaluation and the facts the tests must respect are in design.md.

## Must preserve

- With no older cycle to check (no explicit start and no manifest in the lookback, or the oldest manifest is the due cycle or newer): the same readiness calls, the same report bytes, the same state file and exit code as today. Every existing test passes unedited, except one expectation that pins the set of keys read from the shipped download template (`test_the_shipped_download_template_is_accepted_as_it_is`: the template assigns `NODE27_DOWNLOAD_CONTINUITY_LOOKBACK_DAYS=14`, which is now one of the keys read) — tasks.md 2.10a.
- The due cycle is always checked, whatever the window start (an explicit start later than the due cycle does not switch (B) off).
- Check (A), the lock, dedup, the exit codes, "exit 2 never writes the state file", what a report may print (no env line, no value of a key, no exception message).
- The probe only reads: no write under the object-store root, no `systemctl` verb but `show`, no database, no mail, no import of the runner module.
- The runner (`scripts/node27_download_cycles.py`), raw retention, §10 / §11 lanes: untouched.

## Consequences to state in the PR

- **First tick after deployment.** Any allowed cycle of the last 14 days that is not ready today becomes a breach at once (one mail, then every 6 h). Before the rollout the probe is run by hand on node-27 against the production store with a temporary state path (runbook §14.5; no unit is started, nothing is mailed) and its verdict is posted — the rollout does not happen blind.
- **Mail volume.** A dead cycle mails at once and then about four times a day until the operator moves the window start or the cycle leaves the lookback. Several keys due in one tick are one mail. A back-fill in progress after an outage is a backlog too and is reported as one.
- **Cost.** Up to (allowed cycles in the window) readiness evaluations per source per tick — about 29 with `0,12` and 14 days; each reads one manifest and stats its files. An explicit start has no bound, in the runner as in the probe. The node-27 receipt gives the wall time of a real pass against the unit's `TimeoutStartSec=120`.
- A `NODE27_DOWNLOAD_CONTINUITY_START_TIME` written in quotes (`"2026-12-01T00:00:00Z"`) reaches the runner without them (its wrapper sources the file with bash) and is rejected by the probe's existing shape rule (exit 2, `code=DOWNLOAD_ENV`), like every other key the probe reads; the unquoted compact and `T…Z` forms the template shows are accepted by both.
- A transient error on a manifest path (e.g. a stale NFS handle on the oldest manifest of the lookback) can make the window begin later for one tick: the keys of the cycles before it leave the state file and alert again on the next tick. A persistent error makes the runner itself fail on the same path.

## Out of scope

- The runner's selection order and its head-of-line behaviour; raw retention; the §10 / §11 lanes.
- Reading the runner's summary file (optional path, freshness, 20-entry cap).
- A multi-source runner pass (window start and delay taken over several sources at once): production runs one source per unit, and the probe watches exactly those units.
- Deployment (second rollout batch).

## Triage

Fixture level: expanded (the issue's suggestion) — an existing requirement's meaning changes, a second implementation must match the runner's window, and the first production tick can mail.
Risk packs: Legacy compatibility (reports, state keys and tests of #3534 / #3543); Data correctness (the window must be the runner's); Config (two new keys, typed errors); Error handling (exit 2 paths); Documentation. Not selected: Concurrency, Secrets beyond the key allow-list, Public API.
