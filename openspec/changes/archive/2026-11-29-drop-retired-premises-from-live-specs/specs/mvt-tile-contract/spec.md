## MODIFIED Requirements

### Requirement: Frontend M11Shell mock fixture mirrors canonical discharge shape
The default-discharge mock metadata in `apps/frontend/src/pages/__tests__/M11Shell.test.tsx` is the `dischargeMetadata` constant declared at the top of that file and consumed by `dischargeLayer.metadata` (and by the `m11VectorSourceKey` case). It SHALL carry the national source/cycle shape: `url_template = "/api/v1/tiles/hydro-national/{source}/{cycle}/q_down/{valid_time}/{z}/{x}/{y}.pbf"` (the frontend metadata field is `url_template`, per `apps/frontend/src/lib/mvtLayerMetadata.ts`; the backend emits the same string under both `url_template` and `tile_url_template`, so if the fixture also sets `tile_url_template` the two MUST be equal), `required_placeholders = ["source", "cycle", "valid_time", "z", "x", "y"]`, no `run_id` key in `source_refs`, and `default_source = "gfs"` plus a `default_cycle`. The fixture's `min_zoom` SHALL equal the real backend `_NATIONAL_DISCHARGE_METADATA.min_zoom` (currently `3`).

There is no `m11MvtMetadataByLayer` map and no `dischargeNationalMvtMetadata` / `dischargeMvtMetadata` constant in this test file — the single `dischargeMetadata` constant is the whole fixture surface, and this requirement is written against it. A separate legacy single-run fixture MAY be introduced for the `/api/v1/tiles/hydro/{run_id}/...` deeplink route, but it MUST NOT be the constant that `dischargeLayer.metadata` consumes.

#### Scenario: M11Shell unit-test default-discharge fixture uses national shape
WHEN the frontend M11Shell unit tests build an overlay from `dischargeLayer` (whose `metadata` is `dischargeMetadata`)
THEN `dischargeMetadata.url_template` MUST contain `/api/v1/tiles/hydro-national/{source}/{cycle}/` and MUST NOT contain a `{run_id}` placeholder
AND `required_placeholders` MUST equal `['source', 'cycle', 'valid_time', 'z', 'x', 'y']`
AND `source_refs` MUST NOT contain a `run_id` key
AND `min_zoom` MUST equal the real backend `_NATIONAL_DISCHARGE_METADATA.min_zoom` value (currently `3`)

#### Scenario: Existing assertions against the legacy single-run URL are updated with the fixture
WHEN the M11Shell unit tests build the discharge overlay from `dischargeLayer`
THEN the assertion on the built tile URL MUST expect `/api/v1/tiles/hydro-national/gfs/<cycle>/q_down/<valid_time>/` for the fixture's `(source, cycle, validTime)` and MUST NOT expect the single-run `/api/v1/tiles/hydro/` path
AND the `m11VectorSourceKey` case MUST assert a key that distinguishes `(source, cycle, valid_time)` rather than `run_id`
