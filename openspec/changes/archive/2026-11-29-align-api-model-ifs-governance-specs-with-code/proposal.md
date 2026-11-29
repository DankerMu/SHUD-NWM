# Align the API, model lifecycle, IFS and governance specs with the code (#3489)

Fixture level: light. Risk packs: none (spec text only; no code, test or
doc outside this change directory). Review seats: one (spec against code).

## Why

Issue #3489 lists places where a capability spec contradicts itself,
another spec, or the code. A read-only triage classified every item. This
change applies the class (a) items of one family (API, model lifecycle,
IFS, governance): the code is right and the spec text is stale. Nothing in
the system changes; each edit makes a sentence true of the tree at
`cc98ff053`.

## What Changes

One line of evidence per capability. Symbols, not line numbers.

| # | Capability | Edit | Evidence |
|---|---|---|---|
| 20 | `basins-runtime-consumption` | The requirement no longer says river segments "can be listed"; the map scenario requests the per-basin river-network vector tile and gets MVT features with `river_segment_id`, not a paginated list | No river-segment list route: `openapi/nhms.v1.yaml` has only `/api/v1/basin-versions/{basin_version_id}/river-segments/{segment_id}` and its `/forecast-series`. Tile route `river_network_mvt_tile` in `apps/api/routes/hydro_display.py`; `postgis_tile_sql("river-network")` in `services/tiles/mvt.py` requires `river_segment_id` on every feature |
| 21 | `forecast-api` | No delta. Scenario title "Query for non-existent source returns 404" becomes "Query for non-existent basin version returns 404" by hand after archive; body unchanged | `ForecastStore._validate_series_target` in `packages/common/forecast_store.py` raises 404 `SOURCE_NOT_FOUND` for an unknown `basin_version_id` |
| 22 | `api-openspec-traceability-contract` | Two requirements removed: "M4 OpenSpec strict validation passes", "GitHub issues trace this remediation" | `openspec/changes/m4-ifs-multi-source/` does not exist (archived as `2026-06-18-m4-ifs-multi-source`); no test or gate reads either requirement. Strict headings are enforced for all specs by the CI job `openspec-validate` |
| 24 | `mvt-tile-contract` | "WHEN this change is implemented" becomes "WHEN the tile routes are registered"; the clause "it is `0` today and MUST be corrected by this change" is dropped | `dischargeMetadata.min_zoom` is `3` in `apps/frontend/src/pages/__tests__/M11Shell.test.tsx`; `_NATIONAL_DISCHARGE_METADATA["min_zoom"]` is `3` in `services/tiles/mvt.py` |
| 26 | `model-registration` | The scenario "Reject activation of already active model" states HTTP 200, `data.status` = `already_current`, `active_flag` stays `true` instead of HTTP 409; its title becomes "Activation of an already active model is idempotent" by hand after archive | `_apply_model_lifecycle_transition` in `packages/common/model_registry_lifecycle.py` returns `already_current`; `test_model_lifecycle_and_active_routes_carry_no_raw_mesh_properties` in `tests/test_model_registration.py` asserts 200 and `already_current` on `PUT /active` |
| 27 | `ifs-data-adapter` | The numeric precipitation scenario gives 24.0 mm/day with unit `mm/day`, not 3.0 mm/step with unit `mm` | `convert_ifs_precipitation_with_metadata` in `workers/canonical_converter/converter.py` returns `max(0, delta_mm) * 24 / step_hours`; the canonical unit of `prcp_rate_or_amount` is `mm/day` |
| 27 | `ifs-forecast-integration` | The scenario "IFS 降水 mm/step 转 mm/day" states that the producer passes mm/day through and rejects any other unit; its title becomes "IFS 降水 canonical mm/day 直通" by hand after archive | `ForcingProducer._precip_to_timestep_factor` in `workers/forcing_producer/producer.py` returns `1.0` for `mm/day` and raises otherwise; `EXPECTED_CANONICAL_UNITS["prcp_rate_or_amount"]` is `("mm/day",)` |
| 28 | `ifs-forecast-integration` | "Slurm 模板多源支持": no template downloads IFS. Convert routes by `NHMS_SOURCE_ID` and `NHMS_CYCLE_TIME`, forcing routes by the manifest index entry, download is `nhms-ifs download` on node-27 | `infra/sbatch/convert_canonical.sbatch`, `infra/sbatch/produce_forcing_array.sbatch`, `M3_STAGES` in `services/orchestrator/chain_stages.py` (first stage is convert), `_download_command` in `scripts/node27_download_cycles.py`; no file under `infra/sbatch/` names `nhms-ifs` or `nhms-gfs` |
| 45 | `entropy-automation` | The two `### Future Requirement:` blocks become requirements (added here; the old blocks are deleted by hand after archive, see below); the "owned by Governance-4C/4D" sentences are dropped | `.github/workflows/governance.yml` runs job `entropy-audit` (report-only) and job `production-topology-hard-gate` (`--mode hard-gate`); `HARD_GATE_CHECK_IDS` in `scripts/governance/entropy_audit/constants.py` lists the gated checks |
| E1 | `legacy-store-reference-retirement` | The scenario's validation command is the strict one; the remark that 201 specs fail `--strict` is dropped | `openspec validate --specs --strict --no-interactive` passes on this tree and is the command of the CI job `openspec-validate` in `.github/workflows/ci.yml` |

## Scenario titles cannot be renamed by a delta

A MODIFIED block that omits a scenario name the main spec still has is
refused by `openspec validate` ("omits scenario(s) the current spec still
has") and again by `openspec archive`; a renamed scenario counts as an
omitted one. RENAMED applies to requirement titles only, and REMOVED plus
ADDED under one requirement name is a cross-section error. So the three
scenario-title renames of this family (items 21, 26, 27) are hand edits
after archive, listed below. Until they are made, the deltas of items 26
and 27 carry the corrected body under the stale title. The alternative,
removing each requirement and adding it back under a new requirement
title, was not taken: it changes the requirement's identity and moves the
block to the end of the spec for a one-line title fix.

## Deviations from the triage table

- Item 20: the triage wording had the frontend request the per-basin
  route. The display map draws the national layer
  (`M11MapLibreSurface.tsx` accepts only a `/river-network-national/`
  template), whose features are merged per stream class below zoom 9. The
  scenario therefore names "a map client" and the per-basin route, where
  every feature is one segment.
- Item 26: the triage wording said "outcome `already_current` and change
  no state". The response field is `data.status`, and the call still
  writes an audit row, so the scenario states only that `active_flag`
  stays `true`. The WHEN is scoped to "activation preflight reports no
  blocker", because an already active model with a preflight blocker (for
  example a missing package checksum) answers `blocked`.
- Item 28: the triage cited `analysis_produce_forcing.sbatch` for the
  forcing stage. That template belongs to `ANALYSIS_STAGES`. The forecast
  chain's forcing stage is `produce_forcing_array.sbatch`, which takes the
  source from the manifest index entry, not from `NHMS_SOURCE_ID`.

## After archive (by hand, orchestrator)

- `openspec/specs/entropy-automation/spec.md`: delete the two blocks that
  start at `### Future Requirement: Initial governance CI is non-blocking`
  and `### Future Requirement: Stable role-boundary violations can become hard gates`
  (each up to the next `### ` line). A delta cannot address them: the
  validator does not treat that heading as a requirement.
- `openspec/specs/api-openspec-traceability-contract/spec.md`, Purpose:
  drop "OpenSpec requirement headings parse under strict validation,"
  and ", with issue links recorded", the two clauses that describe the
  removed requirements.
- Scenario titles, one line each:
  - `openspec/specs/forecast-api/spec.md`:
    `#### Scenario: Query for non-existent source returns 404` becomes
    `#### Scenario: Query for non-existent basin version returns 404`.
  - `openspec/specs/model-registration/spec.md`:
    `#### Scenario: Reject activation of already active model` becomes
    `#### Scenario: Activation of an already active model is idempotent`.
  - `openspec/specs/ifs-forecast-integration/spec.md`:
    `#### Scenario: IFS 降水 mm/step 转 mm/day` becomes
    `#### Scenario: IFS 降水 canonical mm/day 直通`.

## Impact

- Specs with a delta: `basins-runtime-consumption`,
  `api-openspec-traceability-contract`, `mvt-tile-contract`,
  `model-registration`, `ifs-data-adapter`, `ifs-forecast-integration`,
  `entropy-automation`, `legacy-store-reference-retirement`.
- Spec edited by hand only: `forecast-api`.
- Code, tests, docs: none.
- No test, script or doc pins any removed or changed string (searched
  `tests`, `scripts`, `docs` for every old string).
