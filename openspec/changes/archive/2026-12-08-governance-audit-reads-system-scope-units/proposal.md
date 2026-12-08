# The node-27 governance audit reads its system-scope lane units too (#3598)

## Why

#3593 made the daily resource-governance audit fail when a listed user unit is not loaded or a listed timer is not enabled. node-27 also has a system-scope lane, installed by root: canonical retention (`infra/systemd/system/nhms-node27-canonical-retention.service` + `.timer`, #2360 / #3087). The audit queries `systemctl --user`, which cannot see system units, so #3593 put those names into `NOT_EXPECTED_UNITS` ("not audited here"). If that timer is never installed, disabled or masked, nobody is told: its `OnFailure=` fires only when the service runs and fails, and nothing reads the lane's summary for freshness.

Owner decision (2026-12-08): the audit gets a second, system-scope query. Checked read-only on node-27 the same day: `systemctl show nhms-node27-canonical-retention.timer -p LoadState -p UnitFileState` (no `--user`, no privilege) returns `loaded` / `enabled`; the service `loaded` / `static`.

## What changes (`scripts/node27_resource_governance.py`)

1. **A second inventory.** `SYSTEM_SCOPE_SERVICES = ("nhms-node27-canonical-retention.service", "nhms-node27-canonical-retention.timer")`. The two names leave `NOT_EXPECTED_UNITS`; `nhms-node27-system-unit-failure-alert@.service` stays excluded; its reason becomes the one its user-scope twin has ("Template instantiated by OnFailure=; no standing instance.") and the shared "not audited here" reason constant is removed.
2. **Collection.** Inside `collect_systemd` (which keeps its one-argument signature; `build_receipt` keeps calling `collect_systemd(config.services)`, so every existing stub of it and of `_run_command` still covers the new call), for each name of the module constant `SYSTEM_SCOPE_SERVICES` the collector runs the same `systemctl … show <unit> -p …` command it runs today, with the same property list, **without `--user`**. The results go into a new receipt key `systemd.system_services` (same per-unit shape as `systemd.services`: `command` + `properties`). `systemd.services` and `systemd.timers` are byte-for-byte what they are today; no system-scope `list-timers` is added.
3. **Findings.** The two rules of `node27-governance-unit-inventory` apply to `systemd.system_services` exactly as to `systemd.services` — same codes (`SYSTEMD_UNIT_NOT_LOADED`, `SYSTEMD_TIMER_NOT_ENABLED`), same severity, same unobserved rule — after the user-scope findings, in inventory order. Differences for a system-scope finding:
   - evidence carries `scope: "system"` besides `unit`, `LoadState`, `UnitFileState` (user-scope evidence is unchanged — no `scope` key);
   - the action text does not name a `systemctl --user` command: it says the unit is installed / enabled by root on node-27 and points to the canonical-retention section of `docs/runbooks/production-ops/artifacts-and-storage.md`;
   - the stderr detail line is `systemd unit: unit=<…> LoadState=<…> UnitFileState=<…> scope=system` (the user-scope line is unchanged: the `scope` field is added to the line only when the evidence has it — never `scope=None`).
4. **Inventory test.** Every tracked `nhms-node27-*.service|timer` under `infra/systemd/system/` is in `SYSTEM_SCOPE_SERVICES` or excluded with a reason; a name that exists only there is never in `DEFAULT_SERVICES`; a name that exists only at the top level is never in `SYSTEM_SCOPE_SERVICES`; no name is in two of the three tables. The system-scope command is pinned not to contain `--user`, the user-scope command to contain it.
5. **`--service` override.** The CLI's existing `--service` option replaces the user-scope list only, as today; the system-scope list is not configurable (two fixed names).
6. **Docs:** `docs/runbooks/production-ops/artifacts-and-storage.md` — the unit paragraph added by #3593 (~:123-129), the canonical-retention section (the audit now reports a missing / disabled timer), and its rollback steps (~:626-634: they remove both system units, after which the audit mails `SYSTEMD_UNIT_NOT_LOADED` for each every day — a lasting rollback goes with a PR that moves both names back to `NOT_EXPECTED_UNITS` with the reason); `docs/runbooks/tier-node27-timeseries-storage.md` ~:8791-8794 (the audit's unit criticals: both scopes, the new receipt key `systemd.system_services`); `docs/runbooks/node-27-bringup-checklist.md` ~:750-752.

## Must preserve

- `systemd.services`, `systemd.timers` and every other receipt key; every existing recommendation; the exit-code rule; the user-scope finding texts and detail line.
- No privilege, no write, nothing started or stopped: the new call is a read of unit properties.
- A system-scope query that fails, times out, is unavailable or reports no `LoadState` raises nothing.

## Consequences and residuals to state in the PR

- **Deviation from the issue's acceptance item 5** ("the service account's output in a user-unit context"): the read-only confirmation was taken from an interactive shell of the service account, not from inside a user unit — doing that would mean starting a transient unit on the production host. What the unit context can read is shown by the first receipt after deployment (acceptance item 6): the audit unit has no sandboxing directive, its wrapper sets no `DBUS_*` / `XDG_*` / `SYSTEMD_*` variable and the env template `infra/env/node27-resource-governance.example` defines none (the deployed env file is not inspected), and a system-scope `systemctl show` needs no session bus. If that receipt shows the system query failed, no finding is raised and nothing is mailed (user scope is unaffected, so there is nothing to roll back): #3598 then stays open and the two names go back to the exclusion table with that receipt as the reason.
- A system timer that is enabled but whose service silently produces nothing is a different failure (summary freshness); not covered.
- node-27 today: both units loaded, timer enabled — nothing fires at deployment.
- Takes effect with a pull of the node-27 production checkout (owner go-ahead); the acceptance item "first daily receipt shows the system units' state" follows it.
- Two wordings beyond this proposal's text, both kept: the system-scope action texts end with "or move it from SYSTEM_SCOPE_SERVICES to NOT_EXPECTED_UNITS with a reason" (the rollback path; "list it in NOT_EXPECTED_UNITS" alone would leave the name in two tables, which the inventory test refuses), and the MODIFIED requirement's template sentence gained "or that it has no standing instance" (the reason the `OnFailure=` alert templates already carried). The action texts cite "the canonical-retention section" of `artifacts-and-storage.md`; the section's heading is "node-27 canonical 删除持锁" (the runbooks cite it by that heading).
- `--service` on the command line replaces the user-scope list only; no test pins that sentence.

## Out of scope

Installing, enabling or unmasking anything on node-27; compute-role units; summary freshness of the system lane; a system-scope `list-timers`.

## Triage

Fixture level: compact. Risk packs: Alerting semantics (a new daily-mail source; must not false-fire); Legacy compatibility (receipt consumers). Not selected: Data correctness, Concurrency, Secrets.
Suggested fixture level: compact. Minimal mergeable slice: atomic.
