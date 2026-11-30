# Apply the owner rulings of 2026-11-30 to the display and model specs

## Why

Issue #3495 section A listed places where code and spec disagree and the owner picks the side. Three of the
rulings of 2026-11-30 are "the code is right, change the spec":

- A2: deactivating the current active model through `PUT /active` is refused with `MISSING_ACTIVE_RISK` unless
  an override is given. The spec said it deactivates directly.
- A3: the single-map page has no product status bar. The spec required one.
- A4: the national map does not draw basin boundaries (`m11BasinBoundaryOverlayEnabled = false`, with the
  product note "全国地图不展示流域边界，也不展示依附该边界的流域名称标记"). Two specs required boundaries,
  labels, a base-layer group and a basin click.

## What Changes

Spec text only.

- `model-registration`: "Deactivate an active model instance" states the `blocked` answer and where the
  override lives (`POST /models/{model_id}/lifecycle`).
- `hydromet-multibasin-display`: requirement "产品状态条诚实展示" removed.
- `national-overview-page`: no basin boundaries, no basin labels; the basin-click scenario goes.
- `basin-drilldown-page`: the sentence and scenario about a basin click go; the legacy redirect stays.
- `map-layer-timeline-controls`: the layer control has two groups, hydrology (discharge) and meteorology; no
  base group. The requirement is renamed to match.

## Impact

- Affected specs: the five above. No code.
- Follow-ups filed separately (code): delete the unreachable basin-click branch, the overlay switch and the
  unrendered `LayerGroupControls` panel; the other section A rulings (A1, A5, A6) and the two retirements.
