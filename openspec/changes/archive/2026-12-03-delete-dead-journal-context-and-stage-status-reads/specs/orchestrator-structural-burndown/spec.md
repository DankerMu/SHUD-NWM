## MODIFIED Requirements

### Requirement: The journal cluster map SHALL be a checked-in artifact before any extraction
`tests/fixtures/file_journal_cluster_map.json` SHALL assign every top-level definition of `services/orchestrator/file_orchestration_journal.py` and of every `services/orchestrator/file_journal_*.py` sibling to exactly one registered cluster. The registered clusters are `facade`, the six extraction clusters `read_attribution`, `primitives`, `replay`, `candidates`, `paths`, `retry_helpers` (a seventh, `context` in `file_journal_context.py`, was deleted by #3508 together with the `load_model_context` and `find_forcing_context` port methods, the only code that reached it), and the repository-mixin clusters `retention`, `events`, `release`, `reclaim`, `operator`, `cohort`, `submit`, `reconcile_inventory`; a later mixin module SHALL be registered as a further cluster before it can exist on disk. The map SHALL list, for every name that any test monkeypatches on the facade (found by searching `tests/` for `file_orchestration_journal.<name>` patch targets and for `setattr(<alias>, "<name>"`), its cluster and the clusters of all its call sites. A test SHALL fail when a top-level definition is unassigned, assigned twice, or when a patched name is assigned to a cluster other than `facade` while one of its call sites is assigned elsewhere without the late-lookup rule below.

#### Scenario: Map covers the file
- **WHEN** the map test runs at the commit that introduces the map
- **THEN** every top-level `def`/`class`/assignment name in the facade is assigned exactly once and every patched name is listed with its call-site clusters

### Requirement: Journal responsibility clusters SHALL be extracted behind a stable facade
`services/orchestrator/file_orchestration_journal.py` SHALL be reduced by moving, in the order `read_attribution` (`file_journal_read_attribution.py`), `primitives` (`file_journal_primitives.py`), `replay` (`file_journal_replay.py`), `candidates` (`file_journal_candidates.py`), `paths` (`file_journal_paths.py`), `retry_helpers` (`file_journal_retry_helpers.py`), and then the repository-mixin clusters `retention`, `events`, `release`, `reclaim`, `operator`, `cohort`, `submit`, `reconcile_inventory` (each in `file_journal_<cluster>.py`, as one mixin class that `FileOrchestrationJournalRepository` composes as a base), the definitions the map assigns to that cluster. After each step the facade SHALL re-export (listed in `__all__`, `# noqa: F401` where needed) every moved name that any non-test module **imports** and every moved name a test **imports**; a name whose only test references are monkeypatches SHALL NOT be re-exported (base requirement "Relocated monkeypatch seams keep their negative oracles live"). Every existing test file that references the journal module SHALL pass with no edits other than patch-target repointing listed for that step and, for a repository-mixin step, the cluster registration that the cluster-map requirement obliges (the cluster list and its docstring in the cluster-map test, and the map fixture).

Patched seams follow three rules:
- A patched name moves only together with **all** its call sites; the tests' patch targets move to the new owner in the same PR and the facade does not re-export it.
- A patched name that the cluster map's `patched` table assigns to `facade` stays in the facade wherever its call sites live (the `FileOrchestrationJournalRepository` and `FileJournalRetryService` classes stay; today every name in the table is facade-resident, including `_utcnow`, `read_bytes_limited_no_follow`, `list_directory_no_follow_limited`, `unlink_no_follow`, `stat_no_follow`, `_stat_signature`, `_iter_regular_json_files`, `_iter_jsonl_files`, `_released_candidate_cycle_scope`, `_cycle_scope_from_job_id`; `_next_file_manual_retry_job_id_for_run` left the table when #3157 deleted the manual-retry pending-row allocator). A moved function that calls it SHALL resolve it at call time as an attribute of the facade module (late import inside the function body), never by binding the name at import time, so a patch on the facade still reaches every call.
- A sibling module SHALL NOT read the origin of a patched name that the facade binds by import. A static test SHALL fail, naming the sibling and the facade name, on a from-import of the origin name from any module under any alias, and on an attribute read `<base>.<origin name>` whose base is not a name that the enclosing top-level unit binds to the facade module by import. The rule is decided by name: it also rejects a reassigned facade alias and the same attribute name on an unrelated object. It does not see `getattr` or `__dict__` reads, a star import followed by a bare-name call (ruff rejects that form), or an alias that one method of a unit imports as the facade and another method of the same unit rebinds. A patched name that the facade defines itself has no origin; every read of it in a repository mixin SHALL be covered by a behavioural seam test (scenario "Repository-mixin callers reach the facade seam").

#### Scenario: Extraction step keeps importers and patches working
- **WHEN** a cluster is moved
- **THEN** every test under `tests/` that imports or patches `services.orchestrator.file_orchestration_journal` passes, with test edits limited to the patch-target strings of names the map marks as moving with all their call sites

#### Scenario: Facade-resident seam still intercepts a moved caller
- **WHEN** a test patches `file_orchestration_journal._stat_signature` with a counting stub and exercises a function that moved to `file_journal_paths.py`
- **THEN** the stub's call count is greater than zero

#### Scenario: Paths-cluster walkers reach facade-resident IO names
- **WHEN** a test patches `file_orchestration_journal.stat_no_follow` and `file_orchestration_journal.list_directory_no_follow_limited` with counting stubs and iterates the moved `_iter_discovered_files` or `_iter_retention_surface_files` in `file_journal_paths.py`
- **THEN** each stub's call count is greater than zero

#### Scenario: Candidates-cluster callers of facade-resident patched names
- **WHEN** a test patches `file_orchestration_journal.read_bytes_limited_no_follow` or `file_orchestration_journal.accepted_submit_candidate_immutable_evidence` with a counting stub and calls the moved `_run_manifest_model_package_identity` or `_candidate_row_self_bound_identity` in `file_journal_candidates.py`
- **THEN** the stub's call count is greater than zero

#### Scenario: Retry-helper callers of the facade clock
- **WHEN** a test patches `file_orchestration_journal._utcnow` with a counting stub and calls the moved `_journal_record_for_write` in `file_journal_retry_helpers.py` (`_private_runtime_root_recovery_record` was deleted with its write-only lane by #3183)
- **THEN** the stub's call count is greater than zero and the record's `created_at` is the stub's value

#### Scenario: Annotation-only back references
- **WHEN** a moved module needs a facade-resident name (e.g. `FileOrchestrationJournalRepository`, `FileOrchestrationJournalError`) only in annotations
- **THEN** it imports it under `TYPE_CHECKING` and no import cycle is introduced

#### Scenario: Repository-mixin callers reach the facade seam
- **WHEN** a test patches a facade-resident patched name on `file_orchestration_journal` with a stub that records its caller's module and drives a method of a repository mixin whose cluster the map lists among that name's callers
- **THEN** the stub is called from that mixin's module
- **AND** a test fails when the set of (patched name, mixin cluster) pairs that have a seam test differs from the pairs in the map
- **AND** for a patched name that the facade defines itself, the lines from which the stub is called in that mixin's module equal the call sites of that name in the module

#### Scenario: Origin bypass in a sibling is rejected
- **WHEN** one call site in a sibling reads `utc_now` imported from `packages.common.contracts.time_normalization`, or `safe_fs.stat_no_follow` through a module alias, while the other sites of that sibling still read the facade attribute
- **THEN** the late-lookup lint fails and names the sibling and the facade name
