# Delete the journal context and stage-status reads the legacy forecast chain left behind

Issue #3508, second of two slices (Epic #3217). PR #3509 (#3502) deleted the legacy chain `trigger_forecast` → `run_chain` → `_submit_and_wait`; the first slice (PR #3515) removed its orphans on the orchestrator side. This slice removes the repository read methods only that chain called, and the journal code that only those methods reached.

## Why

Three methods of the orchestrator repository port have no production caller (`services apps packages workers scripts`) since #3502; only tests and test fakes call them:

- `load_model_context` and `find_forcing_context`: the legacy chain read a model and a forcing context from the journal before it built its run context. The cycle path receives its basins as `ModelContext` values from the scheduler and never asks the journal for them.
- `list_stage_statuses`: the legacy chain's resume logic read it. The cycle path reads cohort tasks and pipeline jobs.

Once they go, the following have no referrer left:

- `services/orchestrator/file_journal_context.py`, the whole module (the mapping-to-context converters and their field helpers).
- `ForcingContext` (`chain_types.py`): nothing constructs it at run time.
- In the journal facade: `_model_context`, `_validated_direct_model_context_record`.
- In the journal siblings: `_list_stage_statuses_for_source` (`file_journal_events.py`), `_blocked_stage_status` (`file_journal_candidates.py`), `_db_compatible_stage_status_order_key`, `_STAGE_STATUS_ORDER`, `_UNKNOWN_STAGE_STATUS_ORDER` (`file_journal_replay.py`), `_explicit_record_model_id` (`file_journal_paths.py`).

## What changes

- Delete the three port methods (protocol and journal implementation), the module `file_journal_context.py`, `ForcingContext`, and the helpers above, with their re-exports, `__all__` entries and the imports left unused. Stop at the fixed point: nothing in a touched module is left without a referrer because of this slice.
- The cluster map loses the `context` cluster: `tests/test_file_journal_cluster_map.py` (`CLUSTERS`, its docstring) and `tests/fixtures/file_journal_cluster_map.json`; `tests/fixtures/file_journal_class_surface.json` loses the three methods, the two facade helpers and `_list_stage_statuses_for_source`.
- Tests that only exercised deleted code are deleted. Tests that used a deleted read as a probe or oracle for behaviour that is still live are kept on a live read:
  - parent-symlink containment, genuine absence, and the warm / cold cache tamper pair: the public `candidate_state` (a fault is the blocked candidate state carrying reason `file_journal_unreadable`; a legal empty read is `None`);
  - the other read-cache tests: the private `_cycle_rows`, on both the model-scoped and the cross-model lane (outside a retention window no public read exposes the reason token on the cross-model lane, and a retention window clears the caches on entry and exit, so it cannot observe a cache warmed outside it; `candidate_state` reads the direct forcing file on every call, which would defeat the "second read does not touch the disk" assertions). By-cycle job queries use a different cache and `has_active_*` drops the token, so neither is the oracle;
  - the validation of the direct forcing record (schema binding, content identity, path identity, non-object payload): the private `_forcing_context`, asserted by the error's reason token, because its only production caller degrades the fault to "no forcing version";
  - the forcing-fallback tests of the candidate-state projection: same assertions, `_forcing_context` as the comparison oracle;
  - the alias-discovery read-count test: the public source-scoped `candidate_state` for the read count, and the private `_cycle_source_discoveries` for the merged segments (see Out of scope).
- The identity check of a model-context record on the replay path had no test of its own (the deleted public read covered it): one parameter is added to the existing latest-identity-mismatch test.
- The blocked-sentinel vocabulary test covers the two sentinels that remain: the blocked candidate-state projection, and — newly asserted — the row the active scheduler-job listing returns on an unreadable tree.
- Spec: `orchestrator-structural-burndown` no longer registers a `context` cluster; `pipeline-job-persistence` no longer names `list_stage_statuses` as the read that reports a tampered tree, nor a blocked stage-status projection among the blocked-read sentinels; `job-retry-mechanism` described the candidate-state forcing fallback as agreeing with "the forcing-context read" — it now states the fallback on its own terms (the identity is the one the direct file records); `file-orchestration-journal` no longer lists "model/forcing context reads" among what the contract fixtures cover. The scenario title "Candidate state applies the direct-file fallback the context read already has" is shortened by hand after archive (a delta cannot rename a scenario).

## Must preserve

- `orchestrate_cycle` behaviour and every journal write: no change.
- `ModelContext`: the input type of `orchestrate_cycle(basins=...)`. `chain.py` keeps re-exporting it although the protocol method that used it there is gone: `chain_forecast_orchestrator_cycle.py` reads it as `_chain.ModelContext`.
- `_forcing_context` in the journal facade and `_candidate_state_forcing_version`: the candidate-state projection uses them, including the direct-file forcing fallback and its degradation on a corrupt file.
- `_validate_model_context_identity` (`file_journal_paths.py`) and the schema / identity binding of direct context records on the replay path.
- `_cycle_rows` and the containment and read-cache behaviour the re-pointed tests pin: the same faults must still be detected, with the same reason token (`file_journal_unreadable`), by the live read each test moves to.
- `_validated_direct_forcing_context_record` and the checks it makes on the direct forcing file.
- The two remaining blocked-read sentinels and their vocabularies.
- `has_active_pipeline` and every other port method.

## Out of scope

- The cross-surface source discovery (`_cycle_source_discoveries`, `_cycle_source_ids`, the discovery merge helpers) and the segment-override arguments of `_cycle_rows` / `_cycle_read_source_segments`: `list_stage_statuses(source_id=None)` was their last production caller, so this slice leaves them implemented but unreachable from production. Their tests are what remains after the stage-status tests went: the merged segments and source id of a mixed-spelling tree on `_cycle_source_discoveries`, the override list on `_cycle_read_source_segments` directly, and `_cycle_source_ids`; nothing drives an override list through `_cycle_rows` any more. Deleting them changes the signature of live reads and the requirement "Source-segment discovery SHALL deduplicate…", which still describes them; that is #3518. Until then that requirement and the "cycle source discovery" reader named in "Existing enumeration readers tolerate continuation segments" describe code that exists, not a production path.
- `_CycleRows.model_context`: filled during replay and still carried through latest-view materialization (`_materialize_latest_unlocked` writes it back, `_cycle_materialization_model_ids_unlocked` counts its model id); no read projection consumes it any more. Untouched here; whether it can go is for #3518 to establish, and removing it would change a journal write.
- Zero-caller items the recon found that this chain did not own (`query_pipeline_job_by_slurm_id`, `record_pipeline_job_reconciliation`, `query_released_identity_blocked_jobs`, `_cycle_source_ids`, three builders in `chain_manifests.py`, `FORCING_CAUSALITY_CAUSAL`, `chain_runtime_utils._format_time_or_none`): reported on the issue.
- #3514 (a staging failure also fails a run that already existed) and #3507.

Fixture level: standard. Risk packs: `shared-code-deletion`, `test-probe-repointing`.
