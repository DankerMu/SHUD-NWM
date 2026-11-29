# Drop retired premises from live specs (#3495, section B)

Fixture level: light. Spec text only: no code, no test, no runbook changes. Review seats: one (spec
against code).

## Why

Issue #3495 section B lists capability specs that still state a premise the code retired: a grid
page and a station page that are redirects, a navigation gate whose function is gone, a five-stage
Slurm chain that starts with a download, a scheduler that finds a model in a database it does not
read, `hydro.hydro_run` writes the DB-free runtime does not make, and three sentences written for
the moment of a change that has long since landed. For each item the code was read first; this
change applies the fix where the code is unambiguous and leaves the rest for the report.

None of this changes behaviour. Each requirement keeps what the code does and drops or corrects the
sentence that says otherwise.

## Evidence per capability

One line of code evidence per capability, re-read on `77c4b398a`.

| Item | Capability | What the spec says today | What the code does |
|---|---|---|---|
| B7 | `meteorology-grid-layer-contract` | A metadata contract with tile URL templates, grid-cell query URLs, area statistics, comparison support and restricted reasons, read by "the grid page" | `openapi/nhms.v1.yaml` has no such route; no file under `apps/api`, `services`, `packages`, `apps/frontend/src` names a grid-cell query, an area statistic, a restricted reason or a maximum area; `apps/frontend/src/App.tsx` redirects `/meteorology` to `/` |
| B8 | `meteorology-station-contract` | The inventory exposes completeness, QC status and latest data time; the detail response marks missing periods and per-variable QC and carries adjacent-station relationships; the UI sorts by latest data time | `packages/common/forecast_store.py::list_met_stations` selects identity, location and `properties_json`, orders by `station_id`, and reports the `qc_status` filter unavailable; `packages/common/object_store_forcing.py::_station_series_response` writes `quality_flag` `"ok"` on every point and drops a variable that has no point; nothing has adjacency |
| B9 | `ops-display-downgrade` | `hasMinimumMeteorologyContracts()` gates `/meteorology` and must be kept | The function has no hit in `apps/frontend/src`; `/meteorology` is `LegacyRedirect` with `metStations=1` (`App.tsx`); the station toggle is never disabled (`components/map/M11FloatingControls.tsx`) |
| B10 | `state-and-accessibility-conformance` | The extended state matrix covers segment detail and meteorology routes | `App.tsx`: `/segments/:segmentId` and `/meteorology` are `LegacyRedirect`; `/system/model-assets` is a page |
| B11 | `met-station-cluster-layer` | Title: stations load "按选中流域" | `apps/frontend/src/pages/OverviewPage.tsx::stationLayerBasinContexts` maps every basin of the overview; there is no basin selection |
| B12 | `map-layer-timeline-controls` | "selected segment forecast data" refreshes on a source change; "selected segment data" on a timeline drag | `components/map/M11RiverForecastPanel.tsx` takes `basinId` and `segment` only and loads `DUAL_SOURCES = ['GFS', 'IFS']`; its effect depends on `basinId`, `identity`, `selectedCycle` |
| B14 | `slurm-job-chain` | Five stages, `download_gfs` first, no job arrays, exactly five submissions | `services/orchestrator/chain_stages.py::M3_STAGES`: six stages from `convert`, four of them `is_array=True`; `stages_through` returns `convert`, `forcing`, `forecast`, `state_save_qc` for `forecast_state_save_qc`; `services/slurm_gateway/real_backend.py` submits an array stage with `--array=0-{n-1}%{max}`; `chain_stage_execution.py` runs `publish` in process (`_run_local_publish_stage`) when `NHMS_PUBLISHED_ARTIFACT_ROOT` is set |
| B15 | `qhh-model-production-bootstrap` | The scheduler discovers QHH once the bootstrap wrote `core.model_instance`; a duplicate is one of "the same basin/project identity" and makes discovery fail | `services/orchestrator/scheduler_core.py`: the registry is `_db_free_file_registry_from_config` (`FileSchedulerModelRegistry` over `NHMS_SCHEDULER_REGISTRY_MANIFEST`); `scripts/publish_scheduler_file_registry.py` publishes it from the Basins source tree; `scheduler_models.py::active_model_duplicate_exclusions` excludes rows that share `model_id`, `model_package_uri` or `package_checksum` with reason `duplicate_active_model_identity`; `scheduler_file_providers.py::_validate_registry_manifest` refuses a repeated `model_id` with `registry_duplicate_model_id` |
| B16 | `shud-runtime` | Four requirements write `hydro.hydro_run` unconditionally; outputs go to `s3://nhms-runs/...` in "MinIO/S3" | `workers/shud_runtime/runtime.py`: with `_db_free_runtime_enabled()` the repository is the no-op `DbFreeHydroRunRepository`; `_upload_directory` writes through `LocalObjectStore` under `OBJECT_STORE_ROOT`; `_directory_uri` returns `OBJECT_STORE_PREFIX` + `/runs/{run_id}/...`; no code names a bucket `nhms-runs` |
| B17 | `mvt-tile-contract` | "WHEN the fixture is switched ... the assertions MUST be updated" | `apps/frontend/src/pages/__tests__/M11Shell.test.tsx` asserts the `hydro-national` tile path and a source key that changes with source, cycle and valid time |
| B18 | `legacy-store-reference-retirement` | Runbook §4.12 and ADR 0002's amendment "stay unchanged until migration `000066` is applied" | `db/migrations/000066_forcing_timeseries_contract.sql` drops `met.forcing_version.timeseries_store`; it is the newest applied version in the production `public.schema_migrations`; runbook §4.12 is headed "EXECUTED" |
| B19 | `map-feature-popups` | The capped badge shows when fewer points are rendered than reported | `apps/frontend/src/lib/hydroMet/stationSeries.ts`: `capped: reportedPointCount > HYDRO_MET_STATION_SERIES_DISPLAY_LIMIT` |

## What changes

- `meteorology-grid-layer-contract`: "Meteorology grid metadata contract" removed. It is the only
  requirement, so the capability is retired (`.openspec.yaml` declares `retire_capabilities: true`).
- `meteorology-station-contract`: "Meteorology station contract" removed and "Station inventory and
  forcing-series contract" added. The new requirement keeps what the two station routes and their two
  readers do (identity and location, search, pagination, the five served variables, `Press` omitted,
  no synthetic samples, bounded responses) and drops completeness and QC status, latest data time,
  missing or anomalous intervals and adjacency. A MODIFIED block could not carry this: three of the
  five scenarios describe nothing that exists.
- `ops-display-downgrade`: "/meteorology 合同门控保持不变" removed. Nothing replaces the gate.
- `state-and-accessibility-conformance`, scenario "Extended state matrix": the model asset route
  only; the two redirects are named as redirects.
- `met-station-cluster-layer`: the requirement title says "按可见流域上下文" instead of "按选中流域".
  The body already does.
- `map-layer-timeline-controls`, scenarios "Timeline slider is dragged" and "Source changes data
  requests and URL state": the river curve window leaves both lists, and each scenario says why.
- `slurm-job-chain`, "Dependency chain orchestration": the body points at the stage list of
  `dependency-chain-automation` and says the download is not a stage; the first scenario lists the
  six stages and the production cut; the third states at most one submission per stage, four of
  them job arrays, and `publish` without a submission when a published artifact root is set.
- `qhh-model-production-bootstrap`, "Active QHH model instance": four scenarios take the registry
  manifest as their premise; the duplicate scenario names the two refusals the code has.
- `shud-runtime`, "Config generation", "SHUD execution", "Output completeness verification" and
  "Result upload to object storage": every `hydro.hydro_run` step says "in DB-backed mode"; the
  upload target is the object-store key and the recorded URI is built from `OBJECT_STORE_PREFIX`.
- `mvt-tile-contract`, scenario "Existing assertions against the legacy single-run URL are updated
  with the fixture": a standing statement of what the test file asserts.
- `legacy-store-reference-retirement`, scenario "Governance gate accepts the markers": migration
  `000066` is applied; the steps of runbook §4.12 that read the dropped column are its record. The
  scenario no longer excuses ADR 0002's Amendment (2026-10-11).
- `map-feature-popups`, scenario "代站曲线的质量标记如实显示": the capped condition is the one the
  code tests.

## Scenario keys

openspec 1.13.2 matches a scenario by its title and refuses, at `validate` and at `archive`, a
MODIFIED block that omits a scenario name the main spec has. Four scenario titles are therefore kept
in the deltas with a new body, and retitled in the main specs after the archive (tasks section 2):

- `met-station-cluster-layer`: "按选中流域身份加载代站" becomes "按可见流域上下文身份加载代站".
- `slurm-job-chain`: "No parallel fan-out or job arrays in M1" becomes "Array stages fan out inside
  one submission per stage".
- `qhh-model-production-bootstrap`: "Plan production discovers bootstrapped QHH" becomes "Plan
  production discovers published QHH".
- `mvt-tile-contract`: "Existing assertions against the legacy single-run URL are updated with the
  fixture" becomes "Tile URL and source-key assertions use the national source and cycle". A comment
  in `apps/frontend/src/pages/__tests__/M11Shell.test.tsx` quotes the old title.

## Purposes

A delta cannot carry a Purpose. Three are edited by hand after the archive (tasks section 2):
`meteorology-station-contract` (it lists the dropped fields), `visual-token-alignment` (its
screenshot evidence is a historical baseline) and `c4-live-display-evidence` (a stray line).

## Not applied

- `scheduler-pass-timing-instrumentation` ("5 stages"): not false. The `stage_name` domain is five
  names in the code (`services/orchestrator/chain_forecast_execution.py::_CANONICAL_TIMING_STAGES`;
  `publish` opens no span), the scenario "a pass executes all five stages across 2 sources" is a true
  conditional for an uncut chain, and the 130-record scenario already says it describes a workload
  recorded in the past. Under `forecast_state_save_qc` a pass times four stages; the spec does not
  say so, and does not say otherwise.
- `shud-runtime`, the cold-start clauses of "Config generation": scoped to cold-start runs, which
  the runtime still has (`_init_mode` returns `1` without an initial state). Not false; not changed.

## Not in this change

- Issue #3495 section A (owner rulings) and section C (comments, docstrings, one doc).
- The other M1 requirements of `slurm-job-chain` that also count five stages or name the mock
  gateway ("Stage template definition", "Pipeline job tracking", "Pipeline event logging",
  "End-to-end cycle trigger", "Mock gateway integration").
- The stale `file.py:<line>` references of `scheduler-pass-timing-instrumentation`.
- ADR 0002's Amendment (2026-10-11), which still says migration `000066` has not been applied. The
  old scenario excused it "until migration `000066` is applied"; that condition is met, so the ADR
  text now falls under the requirement and needs its own edit.

## Impact

- Specs, by delta: twelve capabilities. Three requirements removed (one retires its capability),
  one added, one renamed, twelve modified. By the edits after the archive: four scenario titles and
  three Purposes.
- Code, tests, runbooks: none.
