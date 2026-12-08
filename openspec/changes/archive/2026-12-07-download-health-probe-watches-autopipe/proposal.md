# The download health probe also watches the autopipe unit (#3557)

## Why

`nhms-node27-autopipe.service` is a oneshot with `TimeoutStartSec=0` and, on purpose, no `OnFailure=` (#2529 D5: a mail for every transient rc=1 tick, with an empty body because its output goes to files). A tick that hangs therefore stays `activating` for ever, the timer's later starts do nothing, and everything the display plane gets from it — publish, coverage, MVT — freezes silently. The only lane that notices is the frontier lane (§10), after its stall threshold: 48 hours in production. The parse-failure residency lane (§13) even goes quiet after about 6 hours, because its watch set is kept alive by autopipe ticks.

The probe of #3534 already has the check that fits — "this unit has been in a running state for at least its maximum" — but only applies it to the two download units.

Owner decisions (2026-12-07): extend the probe to the autopipe unit; default maximum 180 minutes, an env knob. The default rests on a read-only measurement on node-27: 2789 ticks over 25 days (2026-11-13 … 2026-12-07, as far as the log rotation reaches), all rc=0, longest 5394 s (89.9 min), p99 2986 s, none at 90 minutes or more; 180 = twice the longest healthy tick.

## What changes

- `scripts/node27_download_health_alert.py`
  - One more check on every pass, independent of the configured sources: `nhms-node27-autopipe.service` in a running state for at least `NHMS_DOWNLOAD_HEALTH_AUTOPIPE_RUN_MAX_MINUTES` (default 180; finite, `0 <= m <= 4320`) is the breach `run_too_long:autopipe`. Same rule as check (A): whatever the reason; `inactive` and `failed` pass; what cannot be seen (unit not loaded, `show` failing or timing out, unusable timestamp) is exit 2 `code=SYSTEMCTL unit=nhms-node27-autopipe.service`, with the other checks still listed.
  - The run-time logic exists once: the autopipe check and the per-source check call the same code.
  - Report: one more line, `download-health: unit=autopipe check=run state=… [run_minutes=… max_minutes=…] result=…`, after the sources' lines (first when it is the one in trouble, by the existing "troubled first" ordering). In the `VERDICT` lists `run_too_long:autopipe` is named first, so the 8-key cap of #3545 can never hide it.
- `tests/test_node27_download_health_alert.py`, `infra/env/node27-download-health-alert.example` (the knob), comments of `infra/systemd/nhms-node27-download-health-alert.service` (what exit 1 means, the time budget).
- Runbook §14 (intro, criterion, mail example, what to do — hung versus catching up —, the knob, the name), `infra/env/README.md` if it lists the knobs.
- Spec `node27-download-health-alerting`: the first requirement gains the autopipe check and three scenarios, "The probe only reads" names the third unit; the Purpose is rewritten in the same push (it is outside what a delta can change).

Rules and the exact list of existing test functions whose expectations change are in design.md.

## Must preserve

- `infra/systemd/nhms-node27-autopipe.service` and its timer: byte-identical — `TimeoutStartSec=0` stays, no `OnFailure=` is added (`tests/test_node27_parse_failure_residency_alert.py::test_the_autopipe_unit_still_has_no_on_failure` pins the latter; the former is shown by `git diff --exit-code master -- infra/systemd/nhms-node27-autopipe.service infra/systemd/nhms-node27-autopipe.timer`).
- The probe's own unit directives (`TimeoutStartSec=120`, `OnFailure=`, the timer): unchanged. Three `show` calls of at most 30 s each plus the readiness reads stay inside 120 s; a test ties the unit's `TimeoutStartSec` to three times the script's `show` bound.
- Checks (A) and (B) per source, the window of #3545, `dedup`, the lock, the exit codes, "exit 2 never writes the state file", the state file's shape, the source-text promises (only `--user show`, no unit-changing verb, no database, no mail, no runner import).
- Every existing line of a report and every existing key; the only differences in existing expectations are the ones design.md lists (one more line, one more call, one more count).
- No self-healing: the probe does not restart or kill anything.
- No off switch for the autopipe check (a very large maximum is the way to quieten it); no knob for the unit's name.

## Consequences to state in the PR

- **A long healthy tick mails.** The maximum measures one tick. A catch-up or seed tick may legitimately exceed 180 minutes: that is one mail, and at most one more per re-alert interval (6 h) while it lasts — the same over-reporting direction as "slow but moving" for downloads. The runbook says how to tell it from a hang and that the knob may be raised for a deliberate catch-up.
- **First tick after deployment:** the autopipe unit is loaded and inactive between ticks on node-27 (checked read-only), so the new line reads `state=inactive result=ok` or a short running tick; nothing mails. If the unit were ever unloaded, every tick would be exit 2 — intended.
- **Names.** Script, unit, state path and capability keep `download-health`; the runbook says the name is historical and the scope now includes autopipe.

## Out of scope

- The autopipe unit and its wrapper (tick size, `--limit`, timeouts); a progress criterion read from the autopipe log.
- The five other `TimeoutStartSec=0` units of node-27 (the download template is already watched; resource governance and the three retention units are only named here).
- Thresholds and criteria of the frontier, coverage and parse-failure lanes.
- Deployment (second rollout batch).

## Triage

Fixture level: expanded (the issue's suggestion) — a capability's requirement and Purpose change, and the expectations of ten existing test functions change in a controlled way.
Risk packs: Legacy compatibility (existing reports and tests); Error handling (exit 2 paths for a third unit); Config (one knob); Documentation. Not selected: Data correctness, Concurrency, Secrets, Public API.
