# Design

Change surface: `FileOrchestrationJournalRepository.create_hydro_run_from_basin` (return type), its declaration on the orchestrator's repository protocol (`services/orchestrator/chain.py`), and its one production caller, the staging loop of `prepare_forecast_runtime_manifests` (`services/orchestrator/chain_manifests.py`).

Must preserve: the row creation writes and returns (an existing row that is neither `failed` nor `cancelled` is returned without a write; a `failed` / `cancelled` row is replaced by a new `created` row); the rollback of runs this call created, with the error's code or `RUNTIME_MANIFEST_STAGING_FAILED`; the rollback list is appended right after creation and before the manifest path, assembly payload and output URIs are attached, so a failure while attaching still rolls back the run just created; `update_hydro_run_status`; the rejection batch and the two other release entrypoints.

Must add/change: creation returns `(row, created)`. `created` is false exactly when the retriable-only write refused because a non-retriable row exists. It is decided inside `_write_hydro_run`'s cycle lock (append, or `HYDRO_RUN_NOT_RETRIABLE`); it is never derived from the returned row's status, because an existing row can itself be `created`. The staging loop appends a run id to its rollback list only when `created` is true.

Governing invariant: a staging failure writes `failed` only to hydro runs that this staging call wrote as `created`.

Sibling surfaces:
- `submit_and_wait_cycle_stage`'s write after a failed forecast submission (`_mark_staged_hydro_runs_failed` over every active basin's run id): same lack of distinction, reached only on a repository without accepted-submit reconcile, i.e. test doubles. Not changed; pinned by `test_forecast_submission_failure_marks_staged_hydro_runs_failed`.
- The rejection batch (`reject_pipeline_job_submit_attempt`), the absence retry permit and the operator demotion: already guarded by attempt and active status. Not changed. The rejection batch runs after the staging rollback and must still leave a `succeeded` row of an older attempt alone.
- Other implementations of the method: `FakeCycleRepository`, the doubles in `tests/test_orchestrator.py` and `tests/test_e2e_m3.py`, the `_SecondCreateFails` subclass. All return the pair; a two-key dict would unpack silently, so none may be missed.
- `tests/fixtures/file_journal_class_surface.json`: one signature line.
- No other producer or consumer of the return value in `services/`, `packages/`, `apps/`, `scripts/`, `docs/`; CI runs no type checker.

Seams under test: `orchestrate_cycle` over the real file journal (staging failure during a same-run-id rerun); the journal method itself (what `created` says for no row, an active row, a `succeeded` row, a `failed` row); the direct staging seam on the real journal (`prepare_forecast_runtime_manifests`: an existing `created` run, and a failure while attaching).

Required evidence: rerun over two `succeeded` runs, creating the second raises → the first is unchanged row for row, the forecast stage is a failed submission. New cohort, creating the second raises → the first is `failed` with `RUNTIME_MANIFEST_STAGING_FAILED`. Creation over an existing `created` row → `created` false, no write.

Non-goals: a guard inside `update_hydro_run_status`; the sibling write on repositories without accepted-submit reconcile; the append-then-raise gap inside creation; #3506.

Review focus:
1. `created` comes from the write decision, not from the row's status.
2. Every implementation and every caller that reads the result was converted; nothing unpacks a dict.
3. The append to the rollback list stays before the attach lines.
4. The rejection batch after a staging failure leaves the existing `succeeded` row alone.
