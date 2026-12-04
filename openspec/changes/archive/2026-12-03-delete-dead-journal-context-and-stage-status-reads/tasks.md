# Tasks

## 1. Deletion (implementer)

- [x] 1.1 Port methods `load_model_context`, `find_forcing_context`, `list_stage_statuses`: protocol declarations in `chain.py`, journal implementations (`file_orchestration_journal.py`, `file_journal_events.py`), the methods of those names on test fakes.
- [x] 1.2 `services/orchestrator/file_journal_context.py` (whole module) and its import in the facade; `ForcingContext` (class, `__all__` entry, re-export in `chain.py`, imports).
- [x] 1.3 Helpers left without a referrer: `_model_context`, `_validated_direct_model_context_record`, `_list_stage_statuses_for_source`, `_blocked_stage_status`, `_db_compatible_stage_status_order_key`, `_STAGE_STATUS_ORDER`, `_UNKNOWN_STAGE_STATUS_ORDER`, `_explicit_record_model_id`, with their facade imports and `__all__` entries.
- [x] 1.4 Second-order closure: no module-level private function, constant or import in a touched module is left without a referrer because of this slice.
- [x] 1.5 Cluster map: `CLUSTERS` and its docstring in `tests/test_file_journal_cluster_map.py`, the synthetic tests there that used the `context` cluster as their stand-in, `tests/fixtures/file_journal_cluster_map.json`, `tests/fixtures/file_journal_class_surface.json` regenerated or edited to match; the protocol-member and type re-export lists in `tests/test_orchestration_chain.py`.
- [x] 1.6 `chain.py` still re-exports `ModelContext`.

## 2. Tests (implementer)

- [x] 2.1 Dead-only tests deleted: the `list_stage_statuses` result-shape tests; the context-read tests whose contract lived only in the deleted converters (invalid-field rejection, the lineage-JSON fallback) or on the direct model-context file that nothing reads any more. Each embedded assertion that is still live has a named twin.
- [x] 2.2 Probe tests re-pointed, each still failing when the behaviour it pins is broken. Oracles: `candidate_state` for parent-symlink containment, genuine absence and the warm / cold tamper pair; `_cycle_rows` (model-scoped and cross-model lanes) for the other read-cache tests. A by-cycle job query or `has_active_*` is not used as the only oracle.
- [x] 2.3 Direct forcing record validation (schema binding, content identity ×4, path identity, non-object payload) asserted on `_forcing_context` by reason token; the forcing-fallback tests of the candidate-state projection keep their assertions with `_forcing_context` as the comparison oracle.
- [x] 2.4 The blocked-sentinel vocabulary test asserts both remaining sentinels: the blocked candidate state and the row `active_slurm_jobs` returns on an unreadable tree.
- [x] 2.5 The replay-path identity check of a model-context record has a test (`nested_model_context` parameter of the latest-identity-mismatch test).
- [x] 2.6 The alias-discovery test reads through the public source-scoped `candidate_state` and checks the merged segments on `_cycle_source_discoveries` directly.
- [x] 2.7 Test counts per file before and after, every difference explained; for each re-pointed probe test a red run (the guarded behaviour neutralised → the test fails).

## 3. Evidence floor

- [x] 3.1 `git grep -n -w` for each deleted symbol over `services apps packages workers scripts tests` has no hit; each remaining same-name hit is named with its owner.
- [x] 3.2 `uv run ruff check --no-cache .` clean; hard gate finding count not above the count on master, failing 0; `openspec validate --specs --strict --no-interactive` passes after archive.
- [x] 3.3 Local: the touched test files and the static-scan tests (`test_facade_name_resolution`, `test_file_journal_cluster_map`, `test_file_journal_mixin_seams`, `test_orchestrator_first_import`, `test_status_literal_scan`, `test_retry_accounting_ast_guard`, entropy-audit tests) green.
- [ ] 3.4 node-27: every test file that imports the touched modules, green, including the `e2e`-marked tests of `test_e2e_m3.py` (`NHMS_RUN_E2E=1`); receipt posted on the PR.
- [ ] 3.5 CI: every shard of Unit Tests (full) green.
- [ ] 3.6 The compute role takes this change only with a separately authorised deployment; not part of this PR.
