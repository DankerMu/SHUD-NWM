# Tasks

## 1. Spec deltas

- [x] 1.1 `model-registration`: "Model activation and deactivation" (A2)
- [x] 1.2 `hydromet-multibasin-display`: remove "产品状态条诚实展示" (A3)
- [x] 1.3 `national-overview-page`: "Overview map displays national basin context" (A4)
- [x] 1.4 `basin-drilldown-page`: "Basin drill-down page is retired" (A4)
- [x] 1.5 `map-layer-timeline-controls`: rename and rewrite "Layer controls cover hydrology, meteorology, and
      base groups" (A4)

## 2. Edits a delta cannot carry (made by hand in the main specs after archive)

- [x] 2.1 `national-overview-page`: delete the scenario "Basin click fits the camera and stays on the overview"
      (a MODIFIED block cannot drop a scenario); Purpose no longer says "basin boundaries" or "what a basin
      click does"
- [x] 2.2 `basin-drilldown-page`: delete the scenario "Basin click does not drill in"; Purpose no longer says
      what a basin click does
- [x] 2.3 `hydromet-multibasin-display`: Purpose no longer names a status bar

- [x] 2.4 Review fixes made in the main specs: `map-layer-timeline-controls` Purpose (no base group);
      `national-overview-page` drops the sentence about a layer toggle hiding the river layer (there is no such
      toggle); `model-activation-deactivation` "Deactivate model" names the lifecycle override, since a
      `model_admin` cannot pass that preflight

## 3. Same PR, outside `openspec/`

- [x] 3.1 `docs/runbooks/scheduler-dbfree-typed-reasons.md`: the two boundaries of the recompute cap (#3493,
      owner ruling 2026-11-30: accept and document)

## Evidence Floor

- `openspec validate apply-owner-rulings-on-display-and-model-specs --strict --no-interactive`
- `openspec validate --specs --strict --no-interactive` after archive and the hand edits
- `uv run ruff check --no-cache .`
- pytest on every test file that reads the touched specs or the runbook page
- markdownlint on the runbook page
