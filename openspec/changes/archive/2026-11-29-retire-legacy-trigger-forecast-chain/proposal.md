# Retire the legacy `trigger_forecast` chain and the requirements that only constrain it

Issue #3502 (Epic #3217). Owner ruling 2026-11-30 on #3495: retire the M1-era entry `trigger_forecast` → `run_chain` → `_submit_and_wait` together with the requirements that constrain nothing else.

## Why

`ForecastOrchestrator` carries two chain executors. Production (the scheduler on the compute role) runs `orchestrate_cycle` → `chain_stage_execution.py`. The older one — `trigger_forecast` / `trigger_ready_forecasts` → `run_chain` → `_submit_and_wait` — has no caller in `services/`, `apps/`, `packages/`, `workers/` or `scripts/`: no console script, API route or worker reaches it, and its stage definitions (`LEGACY_FORECAST_STAGES`) name job types the Slurm gateway has no template for, so it cannot submit to a real gateway. Only tests call it.

It still costs: a second poll / terminal-handling / event-writing implementation to keep in step, timing wraps that never recorded anything (#3498), spec requirements that describe a five-stage chain starting at `download_gfs`, and a sentence in `slurm-job-chain` that has to say which requirements do not apply to the real executor.

## What changes

- Code (deletion only): the module `chain_forecast_trigger.py`; the runtime-mixin forwarders to it and the legacy executor methods (`run_chain`, `_submit_and_wait`, `_poll_until_terminal`, `_record_stage_poll_timeout`, `_build_stage_submission_manifest`, `_before_stage_submit`, `_after_stage_success`, `_after_stage_failure`, `_after_stage_status_change`, the mixin `_pipeline_event_target`, `render_stage_template`); the module `chain_forecast_templates.py`; `LEGACY_FORECAST_STAGES`; the auto-trigger helpers in `chain_runtime_utils.py` that only the trigger reached; module-level forwarders left without a user.
- Tests: tests of the legacy chain's own behaviour are deleted. Tests that used the legacy chain as a vehicle for behaviour production also uses (warm-start state selection, log publication) are deleted only where a test on the production path or on the shared function already asserts the same outcome; otherwise they are ported.
- `slurm-job-chain`: the requirements "Stage template definition" and "End-to-end cycle trigger" are removed. "Dependency chain orchestration" loses the sentence that exempted `orchestrate_cycle` from the M1 requirements. "Pipeline job tracking", "Pipeline event logging" and "Mock gateway integration" are removed too, and three requirements are added that state the same subjects for the cycle executor: "Pipeline job records", "Pipeline events" and "Slurm gateway HTTP integration".
- `scheduler-pass-timing-instrumentation`: the sentence about wraps on `_submit_and_wait` is removed.
- `production-scheduler-orchestration`: the requirement on shared hydro-run status sets no longer names the forecast trigger's completion check or `chain_forecast_trigger._completed_hydro_statuses()`.
- `docs/governance/STRUCTURAL_FILE_DISPOSITION_INVENTORY.md`: the two deleted modules leave the replay command, the table and the `chain.py` owner list.

## Must preserve

- Everything on the `orchestrate_cycle` path: no function body it reaches changes, apart from removing imports and aliases that lost their last user and correcting comments that named the deleted path.
- `ForecastOrchestratorRuntimeMixin` stays as a class and in the MRO (state-selection, workspace and log wrappers).
- `chain.COMPLETED_HYDRO_STATUSES` stays importable and stays the same object as `scheduler_state_types.DURABLE_HYDRO_SUCCESS_STATUSES`.
- Coverage of shared behaviour: every strict warm-start blocking error code and every state-quality outcome the deleted vehicle tests asserted is still asserted by a surviving test.
- The hard gate's finding count does not rise; `file.py:<line>` references into edited files are converted to symbols.

## Out of scope (follow-up)

Left without a production caller by this change, removed separately: `_build_run_context`, `_build_run_manifest`, `_write_run_manifest`, `build_forecast_run_manifest`, `ForecastRunContext`, and the repository port methods only the trigger called (`load_model_context`, `find_forcing_context`, `create_hydro_run`, `list_stage_statuses` and the canonical-ready listing methods) across the `chain.OrchestratorRepository` protocol, `FileOrchestrationJournalRepository`, the test fakes and the journal class-surface fixture; and the helpers this change leaves with tests as their only callers (`_template_export_lines`, `_python_runtime_export_lines`, `_first_nonempty`, `SchedulerPassTiming.candidate_span`, `OrchestratorConfig.templates_dir` / `era5_area`).

## Fixture level and risk packs

`standard`, deletion-only. Risk pack `shared-code-deletion`: a helper shared with `orchestrate_cycle` must not be deleted; a test must not be deleted when it is the only assertion of shared behaviour.

## Takes effect

On the compute role only with a separately authorised deployment. Nothing outside tests calls the deleted code, so there is no live behaviour to observe on node-27; the affected test files are run there as usual.
