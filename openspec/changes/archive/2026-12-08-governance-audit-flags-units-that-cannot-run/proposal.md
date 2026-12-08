# The node-27 governance audit flags a lane unit that cannot run (#3593)

## Why

The parse-failure residency alert lane (#2529) was merged on 2026-09-23 with "deployment is a separate operator action" and was never installed on node-27; nobody noticed until #3576 looked for its state file (#3593; installed and enabled on 2026-12-08 by owner decision). Two gaps let that happen:

1. The daily resource-governance audit (`scripts/node27_resource_governance.py`) reads `LoadState` / `UnitFileState` only for the units in its `DEFAULT_SERVICES` tuple, and four tracked lanes were not in it (download-health alert, MVT cache retention, parse-failure residency alert, the audit itself).
2. What the audit reads it only copies into the receipt. `display-coverage-freshness` says so on purpose (#2473): "Registration makes that state visible for periodic human reading; it is not an alert", and its scenario requires that a disabled registered timer changes neither exit code nor recommendations. #3593 is the evidence that periodic human reading does not happen.

Owner decision (2026-12-08): complete the list and make a missing or not-enabled lane a **critical** finding — the audit exits non-zero and the existing `OnFailure=` mail goes out daily until the unit is installed, enabled or excluded with a reason. That reverses the #2473 sentence; this change rewrites it.

## What changes

1. **Inventory.** `DEFAULT_SERVICES` lists the service and the timer of every node-27 lane (25 units: `nhms-display-api.service` and twelve service + timer pairs, the two download instances `@GFS` / `@IFS` included). A table `NOT_EXPECTED_UNITS` (name → reason) holds the tracked unit files that are deliberately not expected as a loaded user unit: the system-scope files under `infra/systemd/system/` (not visible to `systemctl --user`), the two `nhms-node27-download@.*` templates (audited through their instances), `nhms-node27-unit-failure-alert@.service` (instantiated by `OnFailure=`), `nhms-node27-timeseries-compression-replay.service` (manual, no timer). Excluded names are never queried. A test compares both with the tracked files `nhms-node27-*.service|timer` anywhere under `infra/systemd/`: every file is listed by name or excluded with a non-empty reason, no name is in both, and `nhms-display-api.service` (outside the `nhms-node27-*` glob) and the four download instances (`{GFS, IFS} × {service, timer}`) are pinned as listed (the template files themselves are excluded, so removing an instance would otherwise go unnoticed).
2. **Findings**, from the state the audit already collects, one per unit, in inventory order, severity `critical`, area `systemd`:
   - `SYSTEMD_UNIT_NOT_LOADED`: a listed unit whose observed `LoadState` is anything but `loaded` (`not-found` = never installed, `masked`, `bad-setting`, `error`, …) — in none of them can the lane run;
   - `SYSTEMD_TIMER_NOT_ENABLED`: a listed `*.timer` whose `LoadState` is `loaded` and whose observed `UnitFileState` is anything but `enabled`. Services are not judged on `UnitFileState` (`static` is their normal state; the display API's enablement is out of scope here).
   - Evidence: `unit`, `LoadState`, `UnitFileState`. The action text names the two ways out (install / enable, or the exclusion table).
3. **Unobserved is not a finding.** When the `systemctl show` call for a unit did not succeed (failed, timed out, unavailable), did not report `LoadState`, or — for a loaded timer — did not report `UnitFileState` at all, or the receipt has no systemd section, no unit finding is raised — as today, the audit does not turn "could not look" into "is missing". A reported empty `UnitFileState=` is observed and is not `enabled` (`systemctl show -p` prints empty properties).
4. **Mail.** Like every critical, each finding prints `RESOURCE_GOVERNANCE_CRITICAL:<code>` on stderr and the audit exits 1; one extra stderr line per finding, `systemd unit: unit=<…> LoadState=<…> UnitFileState=<…>`, so the `OnFailure=` mail names the unit.
5. **Spec.** `display-coverage-freshness`: the registration requirement is replaced (REMOVED + ADDED under a new name — the tool does not let a MODIFIED block drop the scenario "Registration is visibility, not an alert"); new capability `node27-governance-unit-inventory` holds the inventory and finding rules.
6. **Docs.** `docs/runbooks/production-ops/coverage-freshness-alert.md` ~:641-649 and `frontier-stall-alert.md` ~:298-303 (the "these are not alerts / not automatic discovery" passages); `parse-failure-residency-alert.md` §13.5 (the audit note: not loaded — not-found / masked / bad-setting / error — or timer not enabled); the places that describe the audit's criticals and their mail lines: `docs/runbooks/tier-node27-timeseries-storage.md` ~:8786-8803, `docs/runbooks/production-ops/artifacts-and-storage.md` ~:88-100 and ~:127-134, `docs/runbooks/node-27-bringup-checklist.md` ~:727-731.

## Must preserve

- Receipt keys and their meaning; the systemd section is unchanged (collection is untouched).
- Every existing recommendation, its severity and the exit-code rule ("any critical exits nonzero").
- No new systemd call, no new privilege, nothing started or stopped by the audit.

## Consequences and residuals to state in the PR

- A timer that is disabled when the audit ticks (04:10 UTC) mails that day, and every day until it is enabled again or excluded. Intended; the rollback steps in three runbooks that say `disable --now` now say so.
- A timer that is only stopped (`systemctl --user stop`) stays `enabled` and is not reported: the rule reads `LoadState` / `UnitFileState`, not `ActiveState`. That is the quiet way to pause — and a stopped lane the audit does not see.
- System-scope node-27 unit files (`infra/systemd/system/`: canonical retention and its failure-alert template) are in the exclusion table: the audit queries `systemctl --user`, which cannot see them. Auditing them needs a system-scope query — filed separately.
- A new instance of an existing template (`download@<X>`) is not forced into the list by the inventory test.
- node-27, read-only on 2026-12-08: all 25 units `loaded`, all twelve timers and the display API `enabled` — nothing fires at deployment.
- If `systemctl --user` cannot be queried at all, the audit raises no unit finding (rule 3); that blindness is as before. Nor can the audit report its own timer being disabled — it does not run then.
- A lane whose unit file is added under `infra/systemd/` without a list entry fails the inventory test in CI — that is the mechanism that keeps the list complete; a lane that is listed but never deployed fails the next daily audit.
- The audit runs from the node-27 production checkout: it takes effect with the next pull there (owner go-ahead), and the issue's last acceptance item (the first daily receipt after deployment) follows that.

## Out of scope

Units of the compute role; system-scope units on node-27; the unit-failure alert lane itself; who reads receipts; the display API's enablement state.

## Triage

Fixture level: compact. Risk packs: Alerting semantics (a recorded decision reversed, by owner); Legacy compatibility (receipt consumers, the existing "visibility" test). Not selected: Data correctness, Concurrency, Secrets.
Suggested fixture level: compact. Minimal mergeable slice: atomic.
