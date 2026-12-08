# Tasks — the node-27 governance audit flags a lane unit that cannot run (#3593)

Issue body: `.workplans/3593/issue.md`. Owner decisions 2026-12-08: install the residency lane (done, receipt on the issue), complete the list, severity critical.

## 1. Implementation (`scripts/node27_resource_governance.py`)

- [x] 1.1 `DEFAULT_SERVICES` complete (25 names, sorted); `NOT_EXPECTED_UNITS` with four names and reasons; excluded names never queried.
- [x] 1.2 Findings per proposal 2: `SYSTEMD_UNIT_NOT_LOADED` for any observed `LoadState` other than `loaded`; `SYSTEMD_TIMER_NOT_ENABLED` for a loaded listed timer whose observed `UnitFileState` is not `enabled`; one per unit, inventory order, critical, area `systemd`, evidence `unit` / `LoadState` / `UnitFileState`.
- [x] 1.3 Unobserved state raises no finding (proposal 3).
- [x] 1.4 The stderr detail line for both codes (proposal 4).

## 2. Tests (`tests/test_node27_resource_governance.py`)

- [x] 2.1 Inventory: every tracked `nhms-node27-*.service|timer` anywhere under `infra/systemd/` (the system-scope directory included) is listed by name or excluded; a name that exists only under `infra/systemd/system/` is never listed; no name in both; reasons non-empty; the names outside the `nhms-node27-*` glob and every `download@<model>` instance are pinned (`{nhms-display-api.service} ∪ {GFS, IFS} × {service, timer}` ⊆ list); an unregistered unit file in a copied directory turns the test red; excluded units are never queried.
- [x] 2.2 Findings: `not-found`, `masked`, `bad-setting`, `error` → `SYSTEMD_UNIT_NOT_LOADED` (service and timer); a loaded timer with `UnitFileState` `disabled`, `static`, `enabled-runtime`, or reported empty → `SYSTEMD_TIMER_NOT_ENABLED`; a loaded timer whose `UnitFileState` key is absent → nothing (unobserved); a `masked` unit → `SYSTEMD_UNIT_NOT_LOADED` only (never both codes for one unit); a loaded service with `static` / `disabled` → nothing; loaded + enabled timer → nothing (control); two units → two findings in inventory order; exit code 1 and the two stderr lines per finding.
- [x] 2.3 Unobserved: command failed / timeout / unavailable / no `LoadState` / no systemd section → no unit finding, exit code as without the systemd section. `tests/test_node27_working_set.py` (its stubbed subprocess returns output without `LoadState`; ~:537, ~:551 expect rc 0) stays green unedited.
- [x] 2.4 The test that pinned "Registration is visibility, not an alert" is rewritten to the new rule (the only existing test whose expectation changes; named in the PR).
- [x] 2.5 Mutations, each red and restored: a list entry removed (try a plain lane entry, each kind of `download@` instance entry, AND `nhms-display-api.service`); the unobserved guard removed (an absent `LoadState` counted as not loaded); an exclusion reason emptied; a name in both tables; the not-loaded branch removed; `not-found` only (a `masked` unit passes); the not-enabled branch removed; severity lowered to warning; excluded names queried; a service judged on `UnitFileState`.

## 3. Evidence floor

- [x] 3.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; `openspec validate governance-audit-flags-units-that-cannot-run --strict --no-interactive`; `openspec validate --specs --strict --no-interactive` after archive (new capability: Purpose written, not the placeholder).
- [x] 3.2 Local: `tests/test_node27_resource_governance.py`, the other `tests/test_node27_*.py` that import the script, the tests that name the touched runbooks, scanner guards, entropy-audit tests.
- [ ] 3.3 node-27, temporary worktree: `tests/test_node27_resource_governance.py` and the doc tests. Receipt on the PR and on #3593. The audit itself is not run by hand against production.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
- [x] 3.5 Docs (orchestrator): the two "not an alert" passages; `parse-failure-residency-alert.md` §13.5 (installed state, no smoke start of the unit, the audit note with the not-loaded wording); the three places that describe the audit's criticals and mail lines (proposal 6); spec deltas; archive in the last push; markdownlint.
- [ ] 3.6 After deployment (owner go-ahead for the node-27 pull): the systemd summary of the first daily receipt, posted on #3593.
