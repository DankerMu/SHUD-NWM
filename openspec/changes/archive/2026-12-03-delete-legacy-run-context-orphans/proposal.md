# Delete the run-context and manifest builders the legacy forecast chain left behind

Issue #3508, first of two slices (Epic #3217). PR #3509 (#3502) deleted the legacy chain `trigger_forecast` → `run_chain` → `_submit_and_wait` and declared its orphans out of scope. This slice removes the orphans on the orchestrator side. The second slice removes the repository read methods only that chain called (`load_model_context`, `find_forcing_context`, `list_stage_statuses`) and the journal code that served them.

## Why

After #3502 these have no production caller (`services apps packages workers scripts`); only tests keep them alive:

- The legacy run context and run manifest: `_build_run_context`, `_build_run_manifest`, `_write_run_manifest` on the orchestrator and their implementations, `build_forecast_run_manifest` / `write_run_manifest`, the `ForecastRunContext` type, and the repository method that took it, `create_hydro_run`. The cycle path builds runtime manifests per basin and creates runs with `create_hydro_run_from_basin`.
- Helpers only that builder reached: `_resolve_forecast_horizon_hours`, `_ifs_max_lead_hours_for_cycle`, `_elapsed_hours`, three forwarders in `chain_forecast_state.py`.
- Test-only helpers in `chain_runtime_utils.py`: `_template_export_lines`, `_python_runtime_export_lines`, `_first_nonempty`. Functions of the same names in `services/slurm_gateway/real_backend.py` and `services/orchestrator/scheduler_state_common.py` are live and stay.
- `SchedulerPassTiming.candidate_span`: candidate records are written by the stage span; nothing calls this method.
- `OrchestratorConfig.templates_dir` and `era5_area`: set at two construction sites, read by nothing. The Slurm gateway has its own template directory setting; the ERA5 adapter reads `ERA5_AREA` itself.

Deleting the M1 requirements in #3502 also exposed a gap: no requirement states what the cycle path does to a hydro run's status.

## What changes

- Delete the symbols above, their re-exports and aliases in `chain.py`, their `__all__` entries, the imports left unused, the `create_hydro_run` entries in `tests/fixtures/file_journal_class_surface.json`, and the dead fields of the test fakes that only they used.
- Tests that only exercised deleted code are deleted. Tests that used deleted code as a carrier for behaviour that is still live are kept on the live function or the cycle path (listed in tasks).
- Two tests for existing production behaviour that no test covered: a strict warm-start cycle without a state manager is refused before any write; a strict cycle whose basin has no prefilled state and no exact successor checkpoint is refused before any write.
- Spec: `slurm-job-chain` gains "Hydro run status on the cycle path", written from the code. `ifs-forecast-integration`: the scenario for the 144 h horizon of IFS 06/18 cycles named the deleted run-context builder; it now names the runtime manifest, where the horizon is the basin's `forecast_horizon_hours` — which the scheduler sets from the source's `max_lead_hours` — with `max_lead_hours` as the fallback; tests on that path pin both.
- Comments and docstrings that name `create_hydro_run` are reworded to what remains true. `pipeline-job-persistence` gave "some writer paths do not persist these fields" as the reason the cohort identity check tolerates an absent `candidate_id` / `basin_id`; the writers that remain are named instead (the historical import, and rows the removed writer left on disk).
- Three code comments that quote the frontend copy "请选择流域" (retired in #3505) are reworded.

## Must preserve

- `orchestrate_cycle` behaviour: no change. Every function on the cycle path keeps its body.
- `create_hydro_run_from_basin` and everything it calls.
- Same-name live code: `real_backend._template_export_lines`, `real_backend._python_runtime_export_lines`, `real_backend._first_nonempty`, `scheduler_state_common._first_nonempty`.
- `ModelContext` (the type of `orchestrate_cycle(basins=...)` inputs), `ForcingContext` and the repository reads `load_model_context` / `find_forcing_context` / `list_stage_statuses` (second slice).
- The strict selector's own "no state manager" guard in `chain_forecast_state.py`: the cycle path refuses earlier, so production cannot reach it, but it stays as the function's fail-closed precondition, with its selector-level test.
- `ERA5_AREA` as an environment variable and the sbatch template variable `era5_area`: untouched.
- Candidate-level timing records (`timing.candidates`) and the spec scenario "Candidate level enables candidate records in evidence only".

## Out of scope

- The repository read methods and `file_journal_context.py` (second slice of #3508).
- Zero-caller items found by the recon that this chain did not own (`query_pipeline_job_by_slurm_id`, `record_pipeline_job_reconciliation`, `query_released_identity_blocked_jobs`, `_cycle_source_ids`, three builders in `chain_manifests.py`, `FORCING_CAUSALITY_CAUSAL`): reported.
- Two direct hydro status writes that no production repository reaches, because the only repository supports accepted-submit reconcile: the stage hook's per-task write after a terminal array, and the write after a failed forecast submission in `chain_stage_execution.py`. Reported; the new requirement describes both branches.
- A defect found while writing the requirement: on a staging failure the orchestrator also sets to `failed` a run that already existed and that creation returned unchanged (possibly `succeeded`). The requirement states the rule for runs the staging call created; the defect is filed separately.

Fixture level: standard. Risk packs: `shared-code-deletion`, `same-name-live-code`.
