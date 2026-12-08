# Tasks — the node-27 governance audit reads its system-scope lane units too (#3598)

Issue body: `.workplans/3598/issue.md`. Builds on #3593 (PR #3599, merged).

## 1. Implementation (`scripts/node27_resource_governance.py`)

- [x] 1.1 `SYSTEM_SCOPE_SERVICES` (two names); the two names removed from `NOT_EXPECTED_UNITS`; the system alert template stays excluded, its reason becomes "Template instantiated by OnFailure=; no standing instance."; `_SYSTEM_SCOPE_REASON` is removed.
- [x] 1.2 Collector: the system-scope query runs inside `collect_systemd`, reading the module constant `SYSTEM_SCOPE_SERVICES`; `collect_systemd` keeps its signature and `build_receipt` keeps calling `collect_systemd(config.services)` (so `--service` replaces the user-scope list only). The same `show` command and property list without `--user` for the system-scope names; results under `systemd.system_services`; `systemd.services` / `systemd.timers` unchanged. One shared helper for the property parsing, no second copy of the property list.
- [x] 1.3 Rule: the existing block applied to both maps (user first, then system), system findings with `scope: "system"` in the evidence, the root-step action text, the detail line with ` scope=system` (the field list passed to the existing `_diagnostic_fields` helper gains `scope` only when the evidence has it). User-scope evidence, action texts and detail line unchanged.
- [x] 1.4 Nothing else: no new CLI option, no system-scope `list-timers`, no change to exit handling.

## 2. Tests (`tests/test_node27_resource_governance.py`)

- [x] 2.1 Collector: the recorded commands — each user-scope unit queried with `--user`, each system-scope unit without it, same property list; excluded names never queried in either scope; `systemd.services` of a run equals that of a run with `SYSTEM_SCOPE_SERVICES` monkeypatched to `()` for the same stub (shape unchanged).
- [x] 2.2 Rule, system scope: `not-found`, `masked` → `SYSTEMD_UNIT_NOT_LOADED` with `scope: "system"`; loaded timer `disabled` / empty → `SYSTEMD_TIMER_NOT_ENABLED`; loaded service `static` → nothing; loaded + enabled timer → nothing; failed / timeout / unavailable / no `LoadState` / absent `UnitFileState` key → nothing; a directly injected entry with `command.status="failed"` AND `properties={"LoadState": "not-found"}` → nothing (the status guard itself, in both maps); a receipt without `system_services` (an older receipt) → nothing and no error.
- [x] 2.3 Order and texts: a user-scope and a system-scope finding in one run → user first; the system action text contains no `--user` and names the runbook; the system detail line ends with `scope=system`; the user-scope finding's evidence has no `scope` key and its texts are byte-identical to before (assert against the literals of the existing tests, unedited).
- [x] 2.4 Through `main`: a system-scope not-loaded unit → exit 1, `RESOURCE_GOVERNANCE_CRITICAL:SYSTEMD_UNIT_NOT_LOADED` and the detail line on stderr; a healthy host in both scopes → exit code as without the systemd observation.
- [x] 2.5 Inventory: every tracked file under `infra/systemd/system/` is in the system list or excluded; a system-only name never in `DEFAULT_SERVICES`; a top-level-only name never in `SYSTEM_SCOPE_SERVICES`; no name in two tables; the two system names pinned.
- [x] 2.6 Existing tests — edited, and only these (each listed in the report with old and new expectation): `test_every_tracked_node27_unit_is_listed_or_excluded`, `test_system_scope_units_are_never_listed`, `test_inventory_check_bites_on_a_copy_of_the_unit_directory`, `test_excluded_units_are_never_queried`, `test_collect_systemd_probes_load_and_unit_file_state_for_every_unit`, and the `_inventory_problems` helper (it takes both inventories). `tests/test_node27_working_set.py` green unedited; no test reaches the real `systemctl`.
- [x] 2.7 Mutations, each red and restored: `--user` added to the system query; `--user` dropped from the user query; system results merged into `systemd.services`; the rule not applied to `system_services`; a system name removed from the list; a system name also left in the exclusion table; `scope` dropped from the evidence; the system action text naming `systemctl --user`; the status guard removed (the injected `failed` + `not-found` case turns red); the `LoadState`-absent guard removed; `scope=None` appearing on a user-scope detail line.

## 3. Evidence floor

- [x] 3.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; `openspec validate governance-audit-reads-system-scope-units --strict --no-interactive`; `openspec validate --specs --strict --no-interactive` after archive. At archive the capability's Purpose is edited by hand in four places: "systemd user units installed by hand", "one inventory of the user-scope units", "only what the audit can observe with a user-scope query", and the closing "system-scope units are outside it" — the audit now reads both scopes, each with its own query. NOTE: validate this change on a checkout that has the merged capability spec (master after #3599); on an older branch the MODIFIED block has nothing to match.
- [x] 3.2 Local: `tests/test_node27_resource_governance.py`, `tests/test_node27_working_set.py`, the tests that name the touched docs, scanner guards, entropy-audit tests.
- [ ] 3.3 node-27, temporary worktree: the two test files. Receipt on the PR and on #3598. The audit is not run by hand against production.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
- [x] 3.5 Docs (orchestrator): the places named in proposal 6 (incl. the rollback steps); spec delta; archive in the last push; markdownlint.
- [ ] 3.6 After deployment (owner go-ahead for the node-27 pull): the system units' state from the first daily receipt, posted on #3598.
