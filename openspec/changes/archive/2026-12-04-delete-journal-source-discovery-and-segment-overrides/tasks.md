# Tasks

## 1. Deletion (implementer)

- [x] 1.1 Confirm first, with a repo-wide search including keyword forwarding: no production call passes `source_segment_overrides`, and every production call passes `source_segment_override=None` or omits it. If any does not, stop and report.
- [x] 1.2 `file_journal_paths.py`: delete `_CycleSourceDiscovery`, `_cycle_source_discovery_from_segment`, `_merge_cycle_source_discovery`, `_cycle_read_source_segment`; `_cycle_read_source_segments` takes `source_id` and `root` only (`root` keeps its `None` default) and keeps the primary alias branch unchanged; the `dataclass` import goes with its only user.
- [x] 1.3 `file_orchestration_journal.py`: delete `_cycle_source_ids`, `_cycle_source_discoveries`; `_cycle_rows` loses both override parameters; facade imports and `__all__` entries used only by deleted code go.
- [x] 1.4 Call sites drop the constant `None` argument (`file_journal_cohort.py`, `file_journal_retention.py`, `file_orchestration_journal.py`).
- [x] 1.5 Fixtures: `tests/fixtures/file_journal_class_surface.json` regenerated with the test's switch; `tests/fixtures/file_journal_cluster_map.json` edited; the diff of each is only the removed or shrunk entries.

## 2. Tests (implementer)

- [x] 2.1 Deleted, because they cover only deleted code: `test_merge_cycle_source_discovery_without_root_keeps_string_dedup`, `test_source_segment_overrides_keep_the_source_mismatch_check`, `test_source_segment_overrides_empty_after_dedup_fail_closed`; the `_cycle_source_ids` assertions inside `test_file_journal_enumeration_readers_tolerate_continuation_segments` and `test_file_journal_segment_containment_and_foreign_names` (the rest of both tests stays). Comments and docstrings that narrate the deleted discovery go with them.
- [x] 2.2 Rewritten to the live path, same oracle:
  - `test_cross_surface_alias_discovery_reads_each_source_directory_once`: keeps the "no inode opened under two spellings" half; the segment-count half is kept through the live call on the same tree (`_cycle_read_source_segments(source_id, root)`: one segment where the filesystem folds case, two where it does not); renamed to say what it now covers.
  - `test_source_segment_overrides_dedupe_by_identity`: same body without the override argument, expectations for both filesystem kinds, renamed.
  - `test_symlinked_source_segment_alias_is_kept_and_fails_closed`: segments from `_cycle_read_source_segments(source_id, root)`, read without an override, same failure reason; its identity assertions through `_names_same_directory` stay.
- [x] 2.3 `test_the_cache_keeps_the_newest_eight_entries`: no override, and no dependence on how many segments a source resolves to. The recorded reads are the cache keys in insertion order: the test asserts they are distinct and more than eight, and that the cache holds exactly the last eight of them, in order; its closing assertions stay.
- [x] 2.4 Call sites in tests that passed `source_segment_override=None` drop it; nothing else in those tests changes.
- [x] 2.5 Unchanged and green: the narrowed-lookup and case-alias tests, the `nested_model_context` cases, `tests/test_file_journal_late_lookup_seams.py`, `tests/test_file_orchestration_journal_facade.py`, `tests/test_file_journal_mixin_seams.py`.

## 3. Evidence floor

- [x] 3.1 `git grep -n -w` for each deleted symbol and both parameter names: zero matches in `services apps packages workers scripts tests`.
- [x] 3.2 `uv run ruff check --no-cache .` clean; hard gate failing 0 and findings not above master; `openspec validate --specs --strict --no-interactive` passes after archive.
- [x] 3.3 Local: the touched test files, `tests/test_file_journal_cluster_map.py`, `tests/test_file_journal_class_surface.py`, `tests/test_file_journal_mixin_seams.py`, `tests/test_file_orchestration_journal_facade.py`, `tests/test_file_journal_late_lookup_seams.py`, the entropy-audit tests, green.
- [ ] 3.4 node-27 (case-sensitive filesystem): the test files that import the journal and its sibling modules, green, with `tests/test_cycle_segment_records_sharing.py` reported on its own and the symlink-alias test, `test_narrowed_journal_lookup_still_reads_distinct_case_source_directories` and the `both_spellings` case of `test_every_model_reads_what_a_cold_repository_reads` shown as PASSED there, not skipped (all three skip where the filesystem folds case); receipt posted on the PR.
- [ ] 3.5 CI: every shard of Unit Tests (full) green.
- [ ] 3.6 The compute role takes this change only with a separately authorised deployment; not part of this PR.
