# Tasks

## 1. Deletion (implementer)

- [x] 1.1 Legacy run context / manifest: the three orchestrator methods and their implementations, `build_forecast_run_manifest`, `write_run_manifest`, `ForecastRunContext`, the protocol method `create_hydro_run` and its journal implementation, with re-exports, `__all__` entries, the class-surface fixture entries, and the comments and docstrings that name `create_hydro_run` (journal module, two test files).
- [x] 1.2 Helpers left without a caller: `_resolve_forecast_horizon_hours`, `_ifs_max_lead_hours_for_cycle`, `_elapsed_hours`, the forwarders in `chain_forecast_state.py`; `_template_export_lines`, `_python_runtime_export_lines`, `_first_nonempty` in `chain_runtime_utils.py` only; their aliases in `chain.py`; unused imports.
- [x] 1.3 `SchedulerPassTiming.candidate_span` and the comments that name it.
- [x] 1.4 `OrchestratorConfig.templates_dir` and `era5_area`, with the `__post_init__` branch, the two construction sites in `scheduler_core.py` and the `from_env` line, in the same commit.
- [x] 1.5 Second-order closure: after the deletions no module-level private function, constant or import in the touched modules is left without a referrer, except the items the proposal keeps for the second slice.

## 2. Tests (implementer)

- [x] 2.1 Dead-only tests deleted; carrier tests kept on live code: scenario-id selection on `_forecast_scenario_id`; candidate-level timing records through the stage span; the manifest compat / forwarder tests trimmed to their live legs; the sbatch-template mapping test keeps every assertion except the one on `templates_dir`; the `_template_export_lines` tests: three have twins on the live `real_backend` code, two are ported to `tests/test_real_slurm_gateway.py`; the type-export, re-export and repository-method name-list tests lose only the rows of deleted names; `test_e2e.py` degraded-initial-state markers and `test_e2e_ifs.py` 144 h manifest: each assertion either has a named twin on the runtime-manifest path or is ported there. The IFS 06/18 144 h horizon is pinned on the runtime manifest and on the created hydro run's `end_time`. Dead members of the shared test fakes (`active=`, `fail_stage`, the fake `create_hydro_run`) removed.
- [x] 2.2 New: strict warm-start cycle with no state manager → `WARM_START_SUCCESSOR_CHECKPOINT_MISSING`, raised by `orchestrate_cycle`, with no repository write, no submission, no run directory.
- [x] 2.3 New: strict cycle, basin not prefilled, exact successor checkpoint missing → same error code through `orchestrate_cycle`, same no-mutation assertions.
- [x] 2.4 The shared fake repository records `create_hydro_run_from_basin`, so the no-mutation assertions that read `created_runs` are not vacuous.
- [x] 2.5 Test counts per file before and after, every difference explained.
- [x] 2.6 The scenarios of "Hydro run status on the cycle path" are pinned: created status and attempt at staging; a part-way staging failure; the error code of a proven rejection; an ambiguous submit failure leaving the runs unchanged; the set of statuses written by a full cycle.

## 3. Evidence floor

- [x] 3.1 `git grep -n -w` for each deleted symbol over `services apps packages workers scripts tests` has no hit; each remaining same-name hit is named with its owning module.
- [x] 3.2 `uv run ruff check --no-cache .` clean; hard gate finding count not above 212, failing 0; `openspec validate --specs --strict --no-interactive` passes after archive.
- [x] 3.3 Local: the touched test files and the static-scan tests (`test_facade_name_resolution`, `test_file_journal_cluster_map`, `test_file_journal_mixin_seams`, `test_orchestrator_first_import`, `test_status_literal_scan`, `test_retry_accounting_ast_guard`, entropy-audit tests) green.
- [ ] 3.4 node-27: every test file that imports the touched modules, green, including the `e2e`-marked tests of `test_e2e.py`, `test_e2e_ifs.py`, `test_e2e_m3.py` (`NHMS_RUN_E2E=1`); receipt posted on the PR.
- [ ] 3.5 CI: every shard of Unit Tests (full) green.
- [ ] 3.6 The compute role takes this change only with a separately authorised deployment; not part of this PR.
