## MODIFIED Requirements

### Requirement: The live lane MUST resolve current identity and time one warmup plus twenty complete dual-source clicks

The lane SHALL accept only these configuration values:
`PLAYWRIGHT_LIVE_BASE_URL`, `PLAYWRIGHT_LIVE_API_BASE_URL`,
`PLAYWRIGHT_LIVE_RIVER_BASIN_ID`, `PLAYWRIGHT_LIVE_RIVER_SEGMENT_ID`, and
`PLAYWRIGHT_LIVE_RIVER_CLICK_RECEIPT_PATH`. Both URLs SHALL be bare HTTP(S)
origins with root pathname and no userinfo/query/fragment. Pins SHALL match the
existing M11 identifier grammar `[A-Za-z0-9._:-]{1,96}`. The receipt path SHALL
obey the publication requirement below. The parser SHALL reject any supplied
river run/model/basin-version/network-version/cycle/scenario override.

Before browser sampling, a bounded Node request owner SHALL issue, without
redirects or credentials:

1. exactly one current identity-only request for each of GFS and IFS at
   `/api/v1/mvp/qhh/latest-product`, with exactly `source`,
   `identity_only=true`, and `basin_id=<pin>`; and
2. one exact segment-detail request at
   `/api/v1/basin-versions/{basin_version_id}/river-segments/{segment_id}` with
   exactly `river_network_version_id=<current value>`.

Each SHALL be 2xx, request `Accept-Encoding: identity`, reject a non-identity
response encoding, stream no more than 262,144 UTF-8 bytes, and parse the
shipping `{status:"ok",data:{...}}` envelope within depth 12, object width 64,
array length 10,000, and total node count 50,000. Both products SHALL have
`status=ready`, `availability.ready !== false`, exact source and basin, valid
nonempty run/model/cycle/version identity, and the same current basin and river-
network versions; GFS and IFS MAY have different run/model/cycle identities. The
segment payload SHALL match the path/network pin. Its payload-root `geom` SHALL
pass `getM11SelectedSegmentGeometryBudgetStatus` (LineString/MultiLineString,
finite WGS84, at most 10,000 coordinates, at most three dimensions and 250,000
serialized bytes). Bbox SHALL cover all sanitized coordinates and anchor SHALL
be flattened-source coordinate index `floor((count - 1) / 2)`. No configured,
historical, basin-bbox, static, smaller-basin, or first-result fallback is legal.

The spec SHALL set the hook flag with `page.addInitScript` before navigating to
exactly `/`, leaving shipping defaults `source=gfs` and `layer=discharge` and no
identity query parameters. It SHALL run one complete discarded warmup followed
by exactly 20 serial accepted samples. For every attempt it SHALL arm response
observation, arm the pointer capture, locate the river through
`locateRenderedRiver`, and then click the returned viewport point with the
browser automation's real mouse input (`page.mouse.click`), which the browser
delivers as trusted input through the map's own click handling. t0 SHALL be the
captured trusted pointer-down `timeStamp`; a capture error, or a captured point
more than 2 CSS pixels from the located point on either axis, SHALL fail the
attempt with `CLICK_DISPATCH_INVALID`. Locating happens before t0 and is not
part of a sample. t1 SHALL be browser `performance.now()` in that page, read only
after:

- exactly one GFS and one IFS `forecast-series` response finish without network
  error and have HTTP status 200..299;
- `m11-river-panel-chart` is visible; and
- `m11-river-panel-partial` and `m11-river-panel-empty` are absent.

A matching series request SHALL be GET to the exact configured API origin and
exact decoded path for the preflight basin-version/segment. It SHALL have exactly
one value for each of `river_network_version_id`, `run_id`, `model_id`,
`issue_time`, `variables=q_down`, `scenarios`, and `include_analysis=false`.
Identity values SHALL equal the appropriate current source product and scenario
SHALL be `forecast_gfs_deterministic` or `forecast_ifs_deterministic`. Unknown or
duplicate query keys, `run_types`, another series identity, and extra/duplicate
series requests in the attempt window SHALL fail. Latest-product, segment detail,
runtime config, tiles, and unrelated read requests SHALL not count as series
requests. Series bodies and headers SHALL never be read or retained as evidence.

Each attempt SHALL reach t1 within 15,000 ms. One internal 360,000-ms deadline
SHALL begin before preflight and cover page load, warmup, all 20 samples, and
receipt construction; the Playwright test timeout SHALL be exactly 390,000 ms to
leave publication/cleanup margin. Workers SHALL be exactly 1 and retries exactly
0. After each t1, the response observer SHALL remain armed while the existing
`关闭面板` button scoped to `m11-river-forecast-panel` closes that panel, the panel
unmounts, and no series request appears for a 250-ms quiet interval. The same
`m11-map-surface` and hook object SHALL stay mounted. The observer SHALL then be
removed and a fresh one armed before the next click.

P95 SHALL sort all 20 finite non-negative warm durations and select nearest-rank
index `ceil(0.95 * 20) - 1`, exactly index 18. PASS requires `p95_ms < 2000`;
2000 exactly fails. The terminal classifier SHALL be closed:

- absent required frontend/API URL or receipt-path env, unavailable supported
  POSIX Node/Playwright/browser runtime, or inability to install the pre-start
  flag is BLOCKED;
- missing/invalid pin, supplied malformed URL/path, a registered hook still
  absent after gated readiness, current product/detail/geometry absence or
  incompatibility, any hook rejection (reported as `HOOK_SELECTION_FAILED` with the
  closed hook code in its bounded message), any invalid click dispatch, warmup/sample source/request/network/
  chart/timing/identity error, per-attempt or whole-run timeout, skipped sample,
  internal unexpected error, or `p95_ms >= 2000` is FAIL; and
- Playwright `skip`, `fixme`, retry, discarded outlier, API-only timing, partial
  sample, or historical result SHALL never become PASS.

The closed BLOCKED failure codes SHALL be `REQUIRED_ENV_MISSING`,
`RUNTIME_UNAVAILABLE`, and `HOOK_PREREQUISITE_MISSING`. The closed FAIL codes
SHALL be `CONFIG_INVALID`, `PREFLIGHT_HTTP_ERROR`,
`PREFLIGHT_RESPONSE_INVALID`, `PRODUCT_UNAVAILABLE`, `IDENTITY_MISMATCH`,
`SEGMENT_GEOMETRY_INVALID`, `HOOK_SELECTION_FAILED`, `CLICK_DISPATCH_INVALID`,
`SERIES_REQUEST_INVALID`, `SERIES_RESPONSE_ERROR`, `SAMPLE_TIMEOUT`,
`WHOLE_RUN_TIMEOUT`, `CHART_INCOMPLETE`, `TIMING_INVALID`, `IDENTITY_DRIFT`,
`THRESHOLD_EXCEEDED`, and `INTERNAL_ERROR`.

#### Scenario: Twenty complete warm clicks pass below threshold

- **WHEN** one complete warmup is discarded and all 20 serial attempts each observe exactly the two current matching 2xx series plus a complete chart, with nearest-rank P95 below 2000 ms
- **THEN** the lane returns PASS with every duration retained and stable source/feature identity

#### Scenario: Warmup, one source, or chart completion fails

- **WHEN** warmup or any accepted attempt has a missing/extra/unexpected/non-2xx series, network error, timeout, drift, invalid timing, or empty/partial chart
- **THEN** the lane returns FAIL at index 0 or 1..20 without dropping the attempt, substituting API latency, or computing a passing percentile

#### Scenario: Environment prerequisite is absent

- **WHEN** a required value/runtime or the pre-start hook prerequisite is absent
- **THEN** the lane reports BLOCKED and cannot reuse a mocked, local, skipped, retried, or historical PASS

#### Scenario: Threshold equality fails

- **WHEN** all 20 samples complete and nearest-rank index 18 is 2000 ms or greater
- **THEN** the lane returns `THRESHOLD_EXCEEDED` FAIL with the exact recomputed non-passing P95
