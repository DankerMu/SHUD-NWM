# Tasks

## 1. Code and tests (implementer)

- [x] 1.1 Delete `chain_forecast_trigger.py`, its import in `chain.py` and its per-file lint entry.
- [x] 1.2 Delete the runtime-mixin methods that forward to the trigger or belong to the legacy executor; keep `ForecastOrchestratorRuntimeMixin`.
- [x] 1.3 Delete `chain_forecast_templates.py` and its per-file lint entry.
- [x] 1.4 Delete `_submit_and_wait`, `_build_stage_submission_manifest`, `_poll_until_terminal`, `_record_stage_poll_timeout`, `_null_candidate_span` and the forwarders, aliases and imports left without a user in `chain_forecast_execution.py`.
- [x] 1.5 Delete `LEGACY_FORECAST_STAGES` and its re-export; delete the auto-trigger helpers in `chain_runtime_utils.py` and their `chain.py` aliases.
- [x] 1.6 Delete tests of the legacy chain's own behaviour; for vehicle tests, delete where a surviving test asserts the same outcome, else port. Record every row (deleted / twin / ported).
- [x] 1.7 Correct comments that named the deleted path; convert `file.py:<line>` references into edited files to symbols; update the line-reference baseline and the time-helper allowlist.
- [x] 1.8 (orchestrator) Update `docs/governance/STRUCTURAL_FILE_DISPOSITION_INVENTORY.md`: replay command, table rows, `chain.py` owner list.

## 2. Spec edits a delta cannot carry (orchestrator, after archive)

- [x] 2.1 `slurm-job-chain` Purpose: drop "stage templates" and "the end-to-end trigger"; name the gateway HTTP contract.

## 3. Evidence floor

- [x] 3.1 `git grep -n -w -e trigger_forecast -e run_chain -e LEGACY_FORECAST_STAGES -e trigger_ready_forecasts -e chain_forecast_trigger -e chain_forecast_templates -- services apps packages workers scripts tests pyproject.toml` has no hit; `_submit_and_wait` remains only as the unrelated local closure in `scheduler_execution.py`.
- [x] 3.2 Second closure pass: no module-level private helper in the edited modules is left without a caller, other than those listed under "Out of scope" in the proposal.
- [x] 3.3 Affected test files green against the pre-change baseline (4860 passed, 5 platform skips on the same file list); every dropped test accounted for; no new skip.
- [x] 3.4 `uv run ruff check --no-cache .` clean; hard gate at the pre-change count (212 findings / 0 failing) or fewer.
- [x] 3.5 `openspec validate --specs --strict --no-interactive` passes after archive.
- [x] 3.6 node-27: the affected test files pass on the PR head.
- [x] 3.7 CI: every shard of "Unit Tests (full)" green.
