# Delete the journal's cross-surface source discovery and its segment-override branches

Issue #3518 (Epic #3217). Deletion only.

## Why

After #3508 removed the all-sources stage-status read, three things in the file journal have no production caller:

- the cross-surface source discovery (`_cycle_source_ids` → `_cycle_source_discoveries`, with `_CycleSourceDiscovery`, `_cycle_source_discovery_from_segment`, `_merge_cycle_source_discovery`), which walks `latest/`, `journal/` and `pipeline-events/` for every source;
- the plural `source_segment_overrides` parameter of `_cycle_rows` / `_cycle_read_source_segments` and its branch: nothing passes it;
- the singular `source_segment_override` parameter: all eight production call sites that name it pass the literal `None` (and `_cycle_rows` forwards its own default), so the non-`None` branch of `_cycle_read_source_segment` never runs. That function is then one line and has one caller.

Only tests reach them. They keep a second and third way to choose which directories a cycle read opens, next to the one production uses (the primary alias list).

## What changes

- Delete the methods, the type, the two helpers, both parameters and their branches; inline `_cycle_read_source_segment`; drop the constant `None` argument at the call sites; drop the facade imports and `__all__` entries that only the deleted code used (`_split_journal_segment_stem` and `_require_journal_segment_lineage` stay defined in `file_journal_paths`, where they are still used).
- Tests that cover only deleted code go. Tests that cover live behaviour through a deleted parameter are rewritten to drive the live path.
- Class-surface fixture and cluster map follow.
- Spec `pipeline-job-persistence`: the dedup requirement is restated for the primary alias list alone (old requirement removed, new one added, because its title and one scenario described the deleted paths); the enumeration-reader scenario no longer lists cycle source discovery.

## Must preserve

- `_cycle_read_source_segments`' primary alias branch: the alias list, string dedup, identity dedup by `(st_dev, st_ino)`, a symlinked alias kept and failing closed.
- Read-cache keys and segment fingerprints (they are built from the resolved segments, not from the override arguments).
- `_CycleRows.model_context`: the latest-view materialisation still writes it and uses it to choose which models to materialise. Not touched.
- Replay's identity validation of model-context records.
- `file_journal_source_mismatch` and the other reason codes, wherever else they are raised.
- Every journal write path.

## Out of scope

- `_CycleRows.model_context` (see above; deleting it would change what the journal writes).
- The primary alias branch itself, the read cache.

`design.md` carries the change surface, sibling surfaces and review focus.

Fixture level: expanded (override of the issue's "standard", which the fixture-level contract does not define: the change alters the signature of the journal's shared cycle reader). Risk packs: `shared-code-deletion`, `signature-change-on-live-read`, `filesystem-dependent-tests`.
