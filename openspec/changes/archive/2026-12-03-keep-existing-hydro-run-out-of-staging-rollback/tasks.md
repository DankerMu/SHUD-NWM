# Tasks

## 1. Implementation (implementer)

- [x] 1.1 File journal `create_hydro_run_from_basin` returns `(row, created)`; `created` is false exactly on the branch that returns an existing non-retriable row, and is not derived from the row's status. The row half is what it returned before.
- [x] 1.2 Protocol declaration in `services/orchestrator/chain.py` follows.
- [x] 1.3 `prepare_forecast_runtime_manifests` adds a run id to its rollback list only when `created` is true; the append stays right after creation, before the manifest path, assembly payload and output URIs are attached.
- [x] 1.4 Every other implementation returns the pair with its own existing-row rule: `FakeCycleRepository` (`tests/test_orchestration_chain.py`), the `_SecondCreateFails` subclass there, the double in `tests/test_orchestrator.py`, the one in `tests/test_e2e_m3.py`. Callers that read the result take the row half: `tests/test_file_orchestration_journal.py` (four), `tests/test_ifs_forecast_integration.py`, `tests/test_quarantine_identity_authority.py`, `tests/test_orchestration_chain.py` (the two consecutive creations).
- [x] 1.5 `tests/fixtures/file_journal_class_surface.json`: the signature line of `create_hydro_run_from_basin` changes and nothing else; regenerated with the test's own switch, diff listed in the report.

## 2. Tests (implementer)

New behaviour — shown red against the unmodified code first:

- [x] 2.1 `tests/test_hydro_run_attempt_triage.py`, through `orchestrate_cycle`: `_pass` takes the repository to use. First pass on the real journal, `["ok"]`: both models `("succeeded", 1)`. Second pass, a whitelisted forced resubmit (`retry_terminal_run_manifest_missing`), on a subclass of the real journal whose creation raises for `model_1` and otherwise calls the real method. Afterwards both stored hydro rows equal, field for field, the rows read before the second pass (status, error code, error message, attempt), and the forecast stage of the second pass is a failed submission.
- [x] 2.2 Journal unit, what `created` says: no row → true and a `created` row; an existing `created` row and an existing `running` row → false, row not written; an existing `succeeded` row → false, row not written; an existing `failed` row → true and a new `created` row. The existing-`created` case kills the mutation "derive `created` from the returned row's status" in the journal.
- [x] 2.2b Staging over an existing `created` run, at the direct staging seam on the real journal: creating the second basin's run raises → the existing run's stored row is unchanged and the second basin has no row. Kills the same mutation in the staging loop.

Must-preserve controls — green before and after; each shown to fail under a named mutation of the new code:

- [x] 2.3 `test_forecast_staging_failure_fails_the_runs_this_call_created`: a run this call created is `failed` with `RUNTIME_MANIFEST_STAGING_FAILED`. Mutation: never add to the rollback list.
- [x] 2.4 A failure while attaching to the basin, after its run was created, still fails that run. Seam: `chain_manifests.prepare_forecast_runtime_manifests` on the file-journal staging helper, with an `assembly_payload_from_runtime_manifest` that raises an error without an error code; the run is `failed` with `RUNTIME_MANIFEST_STAGING_FAILED`. Not through `orchestrate_cycle`: there the rejection batch would release the run anyway and hide the mutation. Mutation: move the append after the attach lines.

Unchanged and green:

- [x] 2.5 `test_terminal_success_rerun_lags_only_on_a_row_no_release_may_touch`, `test_another_attempts_active_row_is_never_released`, `test_forecast_submission_failure_marks_staged_hydro_runs_failed`, `tests/test_file_journal_class_surface.py`.

## 3. Evidence floor

- [x] 3.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; `openspec validate --specs --strict --no-interactive` passes after archive.
- [x] 3.2 Local: `tests/test_hydro_run_attempt_triage.py tests/test_orchestration_chain.py tests/test_warm_start_chaining.py tests/test_file_orchestration_journal.py tests/test_file_journal_class_surface.py` and every other test file that calls `create_hydro_run_from_basin`, green.
- [ ] 3.3 node-27: the same files plus the e2e files, green; receipt posted on the PR.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
- [ ] 3.5 The compute role takes this change only with a separately authorised deployment; not part of this PR.
