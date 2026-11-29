# basins-registry-import Specification

## Purpose
Define how validated Basins inventory records are imported into the model registry: deterministic, idempotent
version-chain rows, basin geometry from GIS sidecars, reach-level river rows sourced only from `gis/river.shp` with
the segment crosswalk from `gis/seg.shp`, and models inactive until explicitly activated. It fixes the fail-closed
checks, per-basin transactionality, lock order, output-river backfill scope and two-row-class counting invariant that
keep registry identity and river geometry trustworthy.

## Requirements

### Requirement: Basins inventory imports into model registry

The system SHALL import validated Basins inventory records into the existing model registry tables using deterministic IDs and idempotent writes.

#### Scenario: Import creates registry version chain

- **WHEN** a valid Basins inventory record is imported
- **THEN** the system creates or reuses `core.basin`, `core.basin_version`, `core.river_network_version`, `core.mesh_version`, and `core.model_instance` rows linked by consistent IDs

#### Scenario: Import is idempotent for unchanged assets

- **WHEN** the same inventory and package checksum are imported more than once
- **THEN** the second import does not duplicate rows or change active model selection

#### Scenario: Changed package checksum is not silently overwritten

- **WHEN** an import targets an existing model/version with a different package checksum
- **THEN** the import fails with a structured conflict error or requires an explicit new version ID

#### Scenario: Deterministic IDs preserve source path identity

- **WHEN** inventory includes nested or aliased inputs such as `zhaochen/WEM/input/WEM` or `kashigeer/input/ksge`
- **THEN** generated IDs normalize source path components to lower-case stable identifiers while preserving original path and `shud_input_name` in metadata

### Requirement: Basin domain geometry is imported from GIS sidecars

The system SHALL import basin version geometry from `input_dir/gis/domain.{shp,shx,dbf,prj}` and SHALL fail when required shapefile sidecars are missing.

#### Scenario: Domain geometry becomes basin version geometry

- **WHEN** a Basins model has complete `domain` shapefile sidecars
- **THEN** `core.basin_version.geom` stores non-empty PostGIS geometry with the expected SRID and source URI/checksum metadata

#### Scenario: Missing domain sidecar fails import

- **WHEN** `domain.shp`, `domain.shx`, `domain.dbf`, or `domain.prj` is missing for a model selected for registry import
- **THEN** the import fails before writing partial registry rows and reports the missing sidecar file

### Requirement: Imported models remain inactive until explicitly activated

The system SHALL default imported Basins models to inactive unless an explicit activation command or payload is supplied.

#### Scenario: Safe default import

- **WHEN** Basins registry import completes without an activation flag
- **THEN** all imported `core.model_instance.active_flag` values are false and existing active models remain unchanged

#### Scenario: Explicit activation is audited

- **WHEN** an operator activates a Basins-backed model after import
- **THEN** the active switch uses `PUT /api/v1/models/{model_id}/active`
- **AND** the system records durable audit evidence for the successful state transition, preferably in `ops.audit_log` when that table is available
- **AND** duplicate activation conflicts do not create additional audit evidence

#### Scenario: Inactive import is not used for default forecast staging

- **WHEN** a Basins model has been imported but not explicitly activated
- **THEN** active-model discovery and default forecast staging do not select that model

### Requirement: Imported river segment IDs follow the reach-level naming convention

The system SHALL generate `core.river_segment.river_segment_id` values of the form `<model_id>_reach_<iRiv:06d>` where `iRiv` is the reach `Index` from `gis/river.shp` / `.sp.riv`, zero-padded to 6 digits, replacing the legacy `<model_id>_seg_<segment_order>_ord_<iRiv>_rec_<iEle>` segment-level convention. This is a **BREAKING** semantic change: ID strings change from segment granularity to reach granularity. The `crosswalk_id` ↔ `(iRiv, iEle)` mapping in `core.river_segment_crosswalk.external_id` stores the un-padded `"<iRiv>:<iEle>"` form to preserve fidelity with the raw `seg.shp` attribute values.

#### Scenario: Reach IDs are stable across re-ingest

- **WHEN** the same SHUD model package is ingested twice with unchanged checksum
- **THEN** all imported `river_segment_id` values are byte-identical between the two ingest runs

#### Scenario: Reach IDs are zero-padded

- **WHEN** a reach has `Index = 1` (or any single-digit / multi-digit Index up to 999_999)
- **THEN** the generated `river_segment_id` ends with `_reach_000001` (or correspondingly zero-padded), guaranteeing lexicographic order matches numeric order

#### Scenario: Reach IDs survive `core.river_segment_crosswalk` joins

- **WHEN** a downstream consumer joins `core.river_segment.river_segment_id = core.river_segment_crosswalk.river_segment_id`
- **THEN** every imported reach row matches at least one crosswalk row (assuming `gis/seg.shp` is present)
- **AND** the join uses the existing PRIMARY KEY composite index on `(river_segment_id, river_network_version_id)` plus the existing `river_segment_crosswalk_lookup_idx (river_network_version_id, source, river_segment_id)`

### Requirement: Segment-to-reach crosswalk is preserved from gis/seg.shp

The system SHALL parse `input_dir/gis/seg.shp` during ingestion and write per-segment rows into the existing `core.river_segment_crosswalk` table (schema defined in `db/migrations/000004_core.sql:56-69`) using existing columns only:

- `river_network_version_id` = the importing river network version's ID
- `river_segment_id` = `<model_id>_reach_<iRiv:06d>` (the parent reach this segment belongs to)
- `source` = the literal string `'basins_seg_shp'`
- `external_id` = `"<iRiv>:<iEle>"` (un-padded, preserves seg.shp attribute values verbatim)
- `properties_json` = JSON object `{"iRiv": <int>, "iEle": <int>, "segment_order": <int>, "length_m": <float|null>}`; `segment_order` is the segment's row offset within the source shapefile; `length_m` comes from the `Length` field if present, else `null`

The crosswalk SHALL allow frontend and analytics consumers to recover the SHUD-internal segment granularity (3738 segments for qhh) on top of the reach-level (`core.river_segment`) geometry (1633 reaches for qhh). No new migration is added; no new column is added; no existing column is repurposed.

#### Scenario: Crosswalk write count matches seg.shp record count

- **WHEN** a SHUD input package contains `gis/seg.shp` with N records
- **THEN** the import writes exactly N rows into `core.river_segment_crosswalk` for that basin version's `river_network_version_id` filtered by `source='basins_seg_shp'`
- **AND** each crosswalk row carries `(river_network_version_id, river_segment_id, source='basins_seg_shp', external_id, properties_json)` with `river_segment_id` resolved from the segment's `iRiv` to the matching `<model_id>_reach_<iRiv:06d>` reach ID and `external_id` formatted as `"<iRiv>:<iEle>"`
- **AND** the import fails with `BASINS_REGISTRY_CROSSWALK_REACH_MISSING` if any segment's `iRiv` does not match an imported reach

#### Scenario: Crosswalk is idempotent under re-ingest

- **WHEN** the same SHUD model package is ingested twice
- **THEN** the second ingest does not duplicate crosswalk rows: the existing `UNIQUE (river_network_version_id, river_segment_id, source)` constraint plus the `create_crosswalk_entries` upsert path (`ON CONFLICT ... DO UPDATE`) keeps row count equal to the seg.shp record count
- **AND** `external_id` and `properties_json` values are overwritten to the freshly-parsed values

#### Scenario: Crosswalk has indexed lookups for hover/click queries

- **WHEN** a basin version's crosswalk rows are queried by `(river_network_version_id, source='basins_seg_shp', external_id)` or by `(river_network_version_id, river_segment_id)`
- **THEN** the query plan uses the existing `river_segment_crosswalk_lookup_idx` index (no sequential scan over the full crosswalk table)
- **AND** the query returns results within frontend interaction latency budgets (< 50 ms p95 on cached data)

### Requirement: Required input files are validated for presence

The system SHALL validate the presence of `gis/river.shp` (with its `.dbf`, `.shx` sidecars) and `gis/seg.shp` (with its sidecars) at the start of ingestion. Missing files SHALL cause structured failure before any registry write.

#### Scenario: river.shp is missing

- **WHEN** `gis/river.shp` (or any of its `.dbf` / `.shx` sidecars) is not present in the SHUD input package
- **THEN** the import fails with `BASINS_REGISTRY_RIVER_SHP_MISSING` before any registry write
- **AND** the error payload includes the basin name and the missing file path
- **AND** the import does NOT silently fall back to `gis/seg.shp` (the legacy fallback is removed)

#### Scenario: seg.shp is missing

- **WHEN** `gis/seg.shp` (or any of its sidecars) is not present in the SHUD input package
- **THEN** the import fails with `BASINS_REGISTRY_SEG_SHP_MISSING` before writing the crosswalk rows
- **AND** the error payload includes the basin name and missing file path
- **AND** no partial crosswalk rows are written

#### Scenario: Per-basin ingest is transactional

- **WHEN** any failure occurs while ingesting a single basin's river segments or crosswalk rows
- **THEN** all writes performed for that basin's `river_segment` and `river_segment_crosswalk` rows are rolled back in a single transaction
- **AND** previously-ingested basins are unaffected
- **AND** the next basin in the queue (if any) proceeds independently from a clean state

#### Scenario: river_segment is written before river_segment_crosswalk within the same transaction

- **WHEN** ingestion writes both `core.river_segment` (with new `<model_id>_reach_<iRiv:06d>` IDs) and `core.river_segment_crosswalk` rows for the same basin
- **THEN** within the single per-basin transaction, all `core.river_segment` insert/upsert statements complete before any `core.river_segment_crosswalk` insert/upsert statement runs
- **AND** the FOREIGN KEY constraint on `core.river_segment_crosswalk (river_segment_id, river_network_version_id)` referencing `core.river_segment (river_segment_id, river_network_version_id)` ([db/migrations/000004_core.sql:64-65](../../../db/migrations/000004_core.sql:64)) is satisfied at every statement boundary

#### Scenario: Legacy seg-level rows are removed before reach-level rows are written

- **WHEN** a basin that previously had `core.river_segment` rows using the legacy `<model>_seg_<segment_order>_ord_<iRiv>_rec_<iEle>` ID format is re-ingested under the new contract
- **THEN** the same transaction first runs `DELETE FROM core.river_segment_crosswalk WHERE river_segment_id LIKE '<old_model_id>_seg_%'` (to clear FK-dependent crosswalk rows) followed by `DELETE FROM core.river_segment WHERE river_segment_id LIKE '<old_model_id>_seg_%'`
- **AND** then inserts the new `_reach_<iRiv:06d>` rows and matching crosswalk rows
- **AND** no FK orphans exist at transaction commit; no legacy `_seg_*` IDs remain in either table for the basin's `river_network_version_id`

### Requirement: Deprecated cross-gap fallback paths are removed from the codebase

The system SHALL NOT carry "defensive" cross-gap stitching, gap-splitting, or MultiLineString-rebuild logic on the ingestion, write, output-river backfill, or frontend paths once reach-level ingestion is in place. The SHUD output river family in `workers/model_registry/basins_registry_import.py` — `_ensure_output_river_segments`, `_output_river_segment_rows`, and `_backfill_output_segment_geometry` — is NOT on the removal list below: it shares no stitching path, reads no `gis/seg.shp` geometry, and remains the default-on import and bootstrap path whose write contract is the requirement "Output-river geometry backfill writes only the target network version" and `mvt-tile-contract`. The following code paths SHALL be removed in the same change, not merely deprecated, so that no caller can re-introduce them as a "safety net":

- `workers/model_registry/basins_geometry.py`: `_merge_polyline_parts`, `gap_split_multilinestring_wkt`, `gap_split_positions`, `_nearest_attachment`, `_edge_meters`, `_median_edge`, the module-level constants `RIVER_GAP_ABSOLUTE_M` / `RIVER_GAP_RELATIVE` / `_EARTH_RADIUS_M`, and the `seg.shp` branch of `_river_segments_from_layer`; the generic WKT vertex formatter `_point_wkt` and `_shud_count_header` (which still reads the `.sp.riv` / `.sp.rivseg` count headers as import evidence and network-checksum input) are not stitching code and are retained
- `packages/common/model_registry.py`: `line_or_multiline_to_wkt` and `_multilinestring_to_wkt` (write path reverts to `geometry_to_wkt(..., "LineString")` plus SQL-side `ST_Multi`)
- `scripts/backfill_river_segment_multilinestring.py`: entire file
- `tests/test_backfill_river_segment_multilinestring.py`: entire file
- `tests/test_river_segment_gap_split.py`: entire file
- `apps/frontend/src/lib/m11/gapAwareGeometry.ts`: entire file plus its `__tests__` entry and the two call sites in `apps/frontend/src/components/map/M11MapLibreSurface.tsx` (`gapAwareLineGeometry` invocations + unused imports)

#### Scenario: No reachable call site for legacy stitching code

- **WHEN** the change is fully applied
- **THEN** a repository-wide grep for any of the following tokens returns zero matches outside of `openspec/**` (spec text and archived change audit logs) and the historical header comment of the already-applied migration `db/migrations/000037_river_segment_multilinestring.sql`: `_merge_polyline_parts`, `gap_split_multilinestring`, `gap_split_positions`, `line_or_multiline_to_wkt`, `_multilinestring_to_wkt`, `gapAwareLineGeometry`, `splitPositionsAtGaps`, `backfill_river_segment_multilinestring`, `rebackfill_river_segment`
- **AND** the list does not include the live SHUD output river tokens `_backfill_output_segment_geometry`, `_ensure_output_river_segments`, `_output_river_segment_rows`, or the `_shud_riv_` row-id infix (`<model_id>_shud_riv_<N:06d>`)

#### Scenario: Output-river geometry comes from the reach row, not seg.shp

- **WHEN** `_backfill_output_segment_geometry(cursor, river_network_version_id, *, only_missing)` fills a SHUD output river row (`shud_output_river='true'`)
- **THEN** its only geometry source is the sibling SHUD input reach row in `core.river_segment` under the same `river_network_version_id` whose `iRiv` equals the output row's `shud_riv_index` (reach geometry derived from `gis/river.shp`), and it copies that row's `geom`, `length_m`, and source `Type`
- **AND** with `only_missing` it only touches output rows whose `geom` is NULL or whose `properties_json` lacks `Type`
- **AND** it increments `core.river_network_version.geometry_generation` once, only when at least one row was updated, as specified by "Output-river geometry backfill writes only the target network version" and `mvt-tile-contract`
- **AND** a future change that adds a backfill reading `gis/seg.shp` (or other seg-level display geometry) for `shud_output_river=true` rows SHALL be rejected in code review with reference to this requirement

#### Scenario: No silent re-introduction via fallback

- **WHEN** future code attempts to add a defensive "split a MultiLineString into single-line parts based on cross-gap distance" helper at any layer (ingestion, API, frontend)
- **THEN** code review SHALL reject the change with reference to this requirement; the source-level invariant on `gis/river.shp` makes such helpers unnecessary by construction

### Requirement: All basin packages are re-ingested under the reach-source contract

The system SHALL re-ingest all 10 currently-tracked SHUD basin packages (`qhh`, `heihe`, `hetianhe`, `kashigeer`, `keliya`, `qinyijiang`, `tailanhe`, `weiganhe`, `xinanjiang_upstream`, `zhaochen`) under the new reach-source contract before the change is considered deployed. Each basin's re-ingest SHALL produce a structured receipt and SHALL pass the no-fabricated-bridge invariant. Per-basin failures do not block other basins (see "Per-basin ingest is transactional" scenario).

#### Scenario: Per-basin re-ingest produces a structured receipt

- **WHEN** a basin is re-ingested under the new contract
- **THEN** the ingest emits a JSON receipt recording: `basin_id`, `old_model_id`, `new_model_id`, `river_shp_record_count`, `sp_riv_reach_count`, `imported_reach_count`, `crosswalk_row_count`, `seg_shp_record_count`, `geom_null_count`, `max_edge_meters_observed`, `multi_part_violation_count` (must be 0), `tile_cache_purged_count`
- **AND** the receipt is appended to a basin-import audit log location agreed in tasks.md

#### Scenario: Map tile cache is purged per basin after re-ingest

- **WHEN** any basin's reach geometry rows are rewritten
- **THEN** the corresponding `map.tile_cache` rows are deleted with a per-basin `DELETE FROM map.tile_cache WHERE basin_version_id IN (<old basin_version_id>, <new basin_version_id>)` (NOT a full table `TRUNCATE`)
- **AND** the deletion is recorded in the receipt as `tile_cache_purged_count`
- **AND** unchanged basins' tile cache rows remain intact

#### Scenario: Live frontend verification covers at least 3 basins

- **WHEN** the change is being verified for production deployment
- **THEN** at minimum `qhh` (the original assault case), `heihe`, and one additional basin chosen from the remaining 8 are loaded in the node-27 display frontend
- **AND** a browser screenshot or live receipt is produced confirming no visible cross-gap straight bridges in the river layer
- **AND** each screenshot's metadata (zoom level, centre lng/lat) is recorded alongside the file
- **AND** segment-level hover/popup interactions still resolve to a non-empty payload via the crosswalk table

<!-- Note: the seg.shp-as-fallback behaviour was a scenario nested inside the
"River segments are imported with geometry and topology metadata" requirement (since #2866 named "River reaches are imported with geometry and topology metadata")
in the live spec (`openspec/specs/basins-registry-import/spec.md`), not a
standalone requirement. The MODIFIED block above already supersedes that
scenario by mandating `gis/river.shp` as the sole authoritative geometry
source and forbidding `seg.shp` for geometry. No standalone REMOVED entry is
needed (and would not match any live requirement header). -->

### Requirement: Import refusal payloads carry the model's cause keys

The registry import refusal SHALL carry the refused model's health causes
in its structured payload: when a model is refused as not importable, the
error payload includes the model's status and its missing, invalid, and
unreadable required-file collections, copied from the inventory model
record (empty when a caller-supplied inventory predates a key) — the
first three key names match the scheduler registry publish channel, the
fourth matches the discovery payload. The refusal predicate, error code, and
message text stay byte-for-byte unchanged, pre-existing payload keys keep
their values, and the reingest passthrough (which already forwards
upstream details verbatim) surfaces the same cause keys in its own
payload without modification.

#### Scenario: an ineligible model's import refusal carries causes

WHEN a model whose status is not valid (or whose default import
eligibility is false) is refused for import
THEN the refusal payload carries status, missing-, invalid-, and
unreadable-required-files copied from the inventory model record

#### Scenario: the reingest passthrough surfaces the same causes

WHEN a reingest run wraps an import or package refusal
THEN the reingest error payload carries the same cause keys forwarded
verbatim through the existing details passthrough

### Requirement: Registry import accepts every supported package manifest schema version

Basins registry import SHALL validate a package manifest's `schema_version` against the declared set of supported package schema versions rather than against a single hardcoded literal, and that set SHALL retain versions published before a packaging migration for as long as manifests carrying them can still be presented. Import SHALL reject only a version outside that set, with `BASINS_REGISTRY_PACKAGE_MANIFEST_INVALID`.

#### Scenario: Freshly published manifest imports after a packaging schema bump

- **WHEN** the packager publishes a model at the current package schema version and that manifest is imported
- **THEN** import proceeds, because the current version is a supported version

#### Scenario: Pre-migration manifest still imports

- **WHEN** a manifest published before the packaging migration is presented, including through the relocation path that re-imports an already-verified package
- **THEN** import proceeds, because the previous version remains supported

#### Scenario: Unknown version is refused

- **WHEN** a manifest carries a `schema_version` outside the supported set
- **THEN** import fails with `BASINS_REGISTRY_PACKAGE_MANIFEST_INVALID`

### Requirement: River segment row classes and counting invariant are documented and pinned

The repository SHALL define, in `openspec/glossary.md`, the two row classes `core.river_segment` stores under one `river_network_version_id`: the SHUD input reach row (`<model_id>_reach_<iRiv:06d>`, from `gis/river.shp`, `shud_output_river` absent or `'false'`, carries hydraulic parameters and is the only row class the importer points `core.river_segment_crosswalk` at — the FK itself is table-wide) and the SHUD output river row (`<model_id>_shud_riv_<N:06d>`, from `.sp.riv`, `shud_output_river='true'`, carries output-series identity, geometry backfilled from the matching reach row). The repository SHALL state in the same glossary entry and in `docs/runbooks/current-production-ops.md` that `core.river_network_version.segment_count` counts reach rows only, that the two classes are equal in number because `river.shp` record count is validated equal to the `.sp.riv` reach count at import, that `count(*) == 2 × segment_count` for an rnv is therefore a design fact, and that `output_segment_count` is not a `core.river_network_version` column: it lands in the import receipt and `model_instance.resource_profile` and is re-read from there into scheduler manifest fields.

#### Scenario: Hygiene query compares the right class

- **WHEN** an operator follows the runbook's river-segment count check for one `river_network_version_id`
- **THEN** the query filters with `COALESCE(properties_json->>'shud_output_river','false')` before comparing against `segment_count`
- **AND** the runbook states that an unfiltered `count(*)` equal to `2 × segment_count` is the expected value, citing #1122 and #1123 as the precedents

#### Scenario: Import test pins the invariant

- **WHEN** the real-DB import test `tests/test_basins_registry_import_qhh.py::test_pr2_contract_reach_rows_single_part_and_crosswalk_count` imports a fixture package and reads the resulting rnv
- **THEN** it asserts the physical `core.river_segment` row count equals `2 × river_network_version.segment_count`
- **AND** it asserts the `shud_output_river='true'` row count equals the reach row count

#### Scenario: Code comments point at the definition

- **WHEN** a reader opens the two-row-class comment in `workers/model_registry/basins_reingest.py` or the `output_segment_count` comment in `workers/model_registry/basins_geometry.py`
- **THEN** the `basins_geometry.py` comment states that `segment_count` counts `gis/river.shp` reach records (post-PR-2), not `seg.shp`/`.sp.rivseg` display geometry
- **AND** the `basins_reingest.py` comment names the glossary terms
- **AND** no import, parser, or backfill behavior changes

### Requirement: Output-river geometry backfill writes only the target network version

`_backfill_output_segment_geometry(cursor, river_network_version_id, *, only_missing)` SHALL match its `UPDATE core.river_segment` on the full composite primary key `(river_segment_id, river_network_version_id)`, binding the function's `river_network_version_id` argument on the write side exactly as both candidate SELECTs already bind it on the read side. `core.river_segment.river_segment_id` carries no single-column uniqueness and its prefix is the `model_id`, not the network version, so the same id text MAY legitimately exist under several `river_network_version_id` values; a backfill for one network SHALL leave every other network's rows byte-identical (`geom`, `length_m`, `properties_json`, and the STORED `stream_type` derived from it), SHALL return a count that includes only the target network's updated rows, and SHALL increment `geometry_generation` only on the target network.

#### Scenario: A same-id output row in a sibling network is untouched

- **WHEN** two `core.river_network_version` rows A and B each hold an output row (`shud_output_river='true'`, `shud_riv_index='1'`, `geom IS NULL`) with the identical `river_segment_id` text, and each holds its own reach source row (`iRiv='1'`, distinct `geom`, `length_m`, and `Type`)
- **AND** `_backfill_output_segment_geometry(cursor, A)` is called
- **THEN** A's output row carries A's reach geometry, `length_m`, `Type`, and `stream_type`
- **AND** B's output row `geom`, `length_m`, `properties_json`, and `stream_type` are unchanged (`geom` and `stream_type` still NULL)

#### Scenario: The returned count and the generation bump describe only the target network

- **WHEN** the backfill above updates exactly one row in A
- **THEN** the call returns 1, not the number of same-id rows across all networks
- **AND** A's `core.river_network_version.geometry_generation` increments by one while B's is unchanged

### Requirement: Registry imports lock parent rows basin-version first

Every transaction that calls `import_basin_into_registry_core` SHALL lock the target
`core.basin_version` row with `FOR NO KEY UPDATE` before it writes or inserts any row
that references it, so that parent-table row locks are always taken in the order
`basin_version → river_network_version`, the same order the QHH production
bootstrap uses. Row-level INSERT/DELETE of `core.river_segment` rows (such as the
legacy-segment cleanup) stays outside this parent-lock invariant, as the #2157
river-segment lock-order boundary already states.

#### Scenario: bootstrap and generic import interleave on an existing basin

- **WHEN** a QHH bootstrap transaction holds its basin-version scope lock and a
  concurrent generic import of the same existing basin reaches
  `import_basin_into_registry_core`
- **THEN** the generic import waits for the bootstrap to finish, neither session
  fails with `deadlock detected`, and both complete within a bounded time.

#### Scenario: first import of a new basin

- **WHEN** the target basin version row does not exist yet
- **THEN** the lock statement returns no row and the import proceeds unchanged.

### Requirement: River reaches are imported with geometry and topology metadata

The system SHALL import river reach records from `input_dir/gis/river.shp` as the authoritative geometry source, one row per reach matching the row count of `input_dir/<basin>.sp.riv`, with reach-level topology (downstream reach ID, length, slope, type, boundary-condition flag) and physical parameters (depth, bank slope, width, sinuosity, Manning, Cwr, KsatH, bed thickness) preserved from the river shapefile attribute table.

The system SHALL NOT use `input_dir/gis/seg.shp` as a geometry source. The system SHALL NOT read `input_dir/<basin>.sp.rivseg` for geometry, vertex, or topology purposes; that file has no coordinate columns (only `Index`, `iRiv`, `iEle`, `Length`) and is only retained as historical cross-check evidence on the segment count.

Each imported reach geometry SHALL be a single-part `MULTILINESTRING` (a `LINESTRING` wrapped via `ST_Multi` at write time) so that `core.river_segment.geom` column type `geometry(MultiLineString, 4490)` is preserved without schema change. This single-part invariant applies to every row written by the `basins-registry-import` ingestion path; no other write path may persist multi-part values into `core.river_segment.geom` (the retained output-river geometry backfill `_backfill_output_segment_geometry` does not introduce multi-part values: it copies the already single-part `geom` of the matching reach row onto the SHUD output river row through `ST_Multi`, so the invariant holds for those rows too — see "Output-river geometry backfill writes only the target network version" below).

#### Scenario: Reach count matches SHUD `.sp.riv` evidence

- **WHEN** `gis/river.shp` and `.sp.riv` are present in a SHUD input package
- **THEN** `core.river_network_version.segment_count` equals the `.sp.riv` reach count
- **AND** `core.river_segment` row count for the basin version equals that same value
- **AND** the import fails with a structured `BASINS_REGISTRY_REACH_COUNT_MISMATCH` error if the counts diverge

#### Scenario: river.shp single-part invariant is enforced

- **WHEN** `gis/river.shp` contains any record with more than one Polyline part, or with a part whose vertex count is less than 2, or with a record count not equal to the `.sp.riv` reach count, or missing any of the required dbf fields (`Index`, `Down`, `Type`, `Slope`, `Length`, `BC`, `Depth`, `BankSlope`, `Width`, `Sinuosity`, `Manning`, `Cwr`, `KsatH`, `BedThick`)
- **THEN** the import fails with `BASINS_REGISTRY_RIVER_SHP_INVARIANT_VIOLATED` before any registry write
- **AND** the error payload includes the offending `Index` value, part count, and (where applicable) the list of missing dbf fields
- **AND** the failure is isolated to the offending basin: previously-ingested basins retain their data, and the next basin in the queue (if any) proceeds independently

#### Scenario: Reach geometry has no fabricated cross-gap straight bridges

- **WHEN** ingestion writes a `core.river_segment.geom` value derived from `gis/river.shp`
- **THEN** for every imported row the maximum edge length between consecutive vertices is less than or equal to `max(300.0 metres, 4 × median_edge_length_in_that_reach)` measured by an equirectangular metre approximation against EPSG:4490 longitude/latitude (the same metric the legacy frontend `splitPositionsAtGaps` used); the numeric thresholds `300.0` and `4×` SHALL be hardcoded inline in the import path, not imported from any module-level constant
- **AND** no ingestion-time stitching, gap-splitting, or cross-gap straight-link insertion takes place; the polyline vertices come verbatim from the shapefile in stored order

#### Scenario: Reach topology metadata is persisted from river.shp + .sp.riv

- **WHEN** `gis/river.shp` and `.sp.riv` provide reach-level attributes (Down / Type / Slope / Length / BC / Depth / BankSlope / Width / Sinuosity / Manning / Cwr / KsatH / BedThick)
- **THEN** imported `core.river_segment` rows preserve these fields under `properties_json` (or dedicated columns where they already exist), and `downstream_segment_id` is resolved from the `Down` reach index to the corresponding `<model_id>_reach_<Down:06d>` ID
- **AND** unresolved `Down` references (e.g. terminal reach with `Down=0` or `Down=-1`) are stored as `NULL` with a `terminal_reach=true` property flag

#### Scenario: The river segment list endpoint is retired

- **WHEN** a client requests `GET /api/v1/basin-versions/{basin_version_id}/river-segments`
- **THEN** no route serves it: the response status is `404` and the body is not the API's `ok` / `data` envelope; the path is absent from the published OpenAPI document (`openapi/nhms.v1.yaml` and the runtime schema alike) and from the generated frontend types, and so are the `RiverSegmentFeature` and `RiverSegmentFeatureCollection` components that only the list used
- **AND** no API response exposes the derived segment-level id form `<model_id>_seg_<iRiv>_<iEle>`; the only river segment ids the API accepts or returns are `core.river_segment.river_segment_id` values (reach rows `<model_id>_reach_<iRiv:06d>` and SHUD output rows)
- **AND** `GET /api/v1/basin-versions/{basin_version_id}/river-segments/{segment_id}` and `.../river-segments/{segment_id}/forecast-series` are unchanged: both still answer 200 for a reach id and for a SHUD output-river id of a renderable segment
- **AND** `core.river_segment_crosswalk` rows are still written by import and still joinable; retiring the list endpoint removes a reader, not the data

### Requirement: The basins geometry parser SHALL stay within the large-file guard without changing its import surface

`workers/model_registry/basins_geometry.py` and every module split from it SHALL each be under the large-file guard's 1000-line limit without a guard exclusion. Every public symbol of `workers.model_registry.basins_geometry`, and every name an existing importer or test uses from it, SHALL remain importable from it, except the two deleted helpers; and exception and dataclass types SHALL be single class objects regardless of the import path. Resource-limit and safe-open globals patched on the `basins_geometry` module SHALL keep governing parsing. The caller-less segment-id producers `_stable_segment_id` and `_deduplicate_pending_segment_ids` SHALL NOT exist.

#### Scenario: Importers after the split
- **WHEN** any existing importer imports `BasinsGeometryError`, `CrosswalkRow`, `ParsedBasinsGeometry`, `TrustedBasinsRoot`, `parse_basins_geometry`, `parse_seg_shp_crosswalk`, `safe_basins_file_sha256`, `trusted_basins_root`, the suffix sets or `RIVER_SHP_REQUIRED_DBF_FIELDS` from `workers.model_registry.basins_geometry`
- **THEN** the import succeeds and exception and dataclass types are identical to those used by the parser

#### Scenario: A patched feature limit
- **WHEN** a test sets `basins_geometry.MAX_BASINS_GIS_FEATURES` to 1 and parses a basin with more features
- **THEN** parsing fails with the resource-limit error, as before the split

#### Scenario: No `_seg_` id producer
- **WHEN** the repository is searched for `_stable_segment_id` or `_deduplicate_pending_segment_ids`
- **THEN** there is no match

#### Scenario: A patched point limit
- **WHEN** a test sets `basins_geometry.MAX_BASINS_GIS_POINTS` below the domain's or the river's point count and parses the basin
- **THEN** parsing fails with the resource-limit error for `points`, as before the split
