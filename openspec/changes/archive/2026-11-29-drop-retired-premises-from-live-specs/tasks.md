# Tasks: drop retired premises from live specs (#3495, section B)

The deltas are generated, not typed: a working script (not tracked) cuts each requirement block from
the main spec, applies every edit as an exact-count string replacement, and refuses to write a
MODIFIED block whose scenario titles differ from the main spec's.

Four fixes change a scenario's key. openspec refuses a MODIFIED block that omits a scenario name of
the main spec, so they are section 2: edits of the main specs after the archive, in the same push.

## Must preserve

- Every requirement and scenario the tasks below do not name, byte for byte.
- In `meteorology-station-contract`: what the two station routes do today (identity and location,
  search, pagination, the five served variables, `Press` omitted, no synthetic samples, bounded
  responses).

## 1. Spec deltas

- [x] 1.1 (B7) `meteorology-grid-layer-contract`: "Meteorology grid metadata contract" removed; the
  capability is retired.
- [x] 1.2 (B8) `meteorology-station-contract`: "Meteorology station contract" removed; "Station
  inventory and forcing-series contract" added with scenarios "Station inventory", "Forcing
  unavailable" and "Bounded station inventory and series".
- [x] 1.3 (B9) `ops-display-downgrade`: "/meteorology 合同门控保持不变" removed.
- [x] 1.4 (B10) `state-and-accessibility-conformance`, scenario "Extended state matrix": the model
  asset route and its three states; the segment detail and meteorology routes named as redirects.
- [x] 1.5 (B11) `met-station-cluster-layer`: "代站数据按选中流域严格身份取数，分页至 client cap 且诚实标注
  truncation" renamed "代站数据按可见流域上下文严格身份取数，分页至 client cap 且诚实标注 truncation". The
  scenario title is task 2.3.
- [x] 1.6 (B12) `map-layer-timeline-controls`: "selected segment data" leaves scenario "Timeline
  slider is dragged" and "selected segment forecast data" leaves scenario "Source changes data
  requests and URL state"; each gains one line saying the river curve window is not refreshed.
- [x] 1.7 (B14) `slurm-job-chain`, "Dependency chain orchestration": the body names the stage list
  of `dependency-chain-automation` and says the download is not a stage; scenario "Stages are
  submitted lazily in correct order" lists the six stages of `M3_STAGES` and the
  `forecast_state_save_qc` cut; scenario "No parallel fan-out or job arrays in M1" states at most
  one submission per stage, four of them job arrays, and `publish` without a submission when
  `NHMS_PUBLISHED_ARTIFACT_ROOT` is set. Its title is task 2.4.
- [x] 1.8 (B15) `qhh-model-production-bootstrap`, "Active QHH model instance": scenarios "Active
  model contains scheduler-required fields", "Active model candidate exists", "Plan production
  discovers bootstrapped QHH" and "No active model is explicit blocker" take the registry manifest
  as their premise; "Duplicate active model rejected" names `duplicate_active_model_identity` and
  `registry_duplicate_model_id`. The title of the third is task 2.5.
- [x] 1.9 (B16) `shud-runtime`: the `hydro.hydro_run` steps of "Config generation", "SHUD
  execution", "Output completeness verification" and "Result upload to object storage" say "in
  DB-backed mode"; the upload target is the object-store key under `OBJECT_STORE_ROOT`; the recorded
  URI is `OBJECT_STORE_PREFIX` plus the key.
- [x] 1.10 (B17) `mvt-tile-contract`, scenario "Existing assertions against the legacy single-run
  URL are updated with the fixture": the body states what the test file asserts. Its title is task
  2.6.
- [x] 1.11 (B18) `legacy-store-reference-retirement`, scenario "Governance gate accepts the
  markers": migration `000066` is applied; the steps of runbook §4.12 that read the dropped column
  are its record. The ADR amendment is no longer named.
- [x] 1.12 (B19) `map-feature-popups`, scenario "代站曲线的质量标记如实显示": the capped badge shows
  when the reported point count exceeds `HYDRO_MET_STATION_SERIES_DISPLAY_LIMIT`.

## 2. Archive-time edits (orchestrator)

- [x] 2.1 Before the archive, in `openspec/specs/meteorology-grid-layer-contract/spec.md` rewrite the
  ten scenario lines `WHEN …` / `THEN …` as bullets (`- **WHEN** …` / `- **THEN** …`). The archive
  refuses to retire a capability while a line of it is unaccounted for (#3489, decision D3 of
  `retire-pre-single-map-detail-and-meteorology-page-specs`). `meteorology-station-contract` keeps a
  requirement and is not retired, but its removed requirement has the same bare lines: if the
  archive refuses it for that reason, bulletize the ten scenario lines of that spec too.
- [x] 2.2 `openspec archive drop-retired-premises-from-live-specs --yes` in the final push; confirm
  `openspec/specs/meteorology-grid-layer-contract/` is gone.
- [x] 2.3 `met-station-cluster-layer`: `#### Scenario: 按选中流域身份加载代站` becomes
  `#### Scenario: 按可见流域上下文身份加载代站`.
- [x] 2.4 `slurm-job-chain`: `#### Scenario: No parallel fan-out or job arrays in M1` becomes
  `#### Scenario: Array stages fan out inside one submission per stage`.
- [x] 2.5 `qhh-model-production-bootstrap`: `#### Scenario: Plan production discovers bootstrapped QHH`
  becomes `#### Scenario: Plan production discovers published QHH`.
- [x] 2.6 `mvt-tile-contract`: `#### Scenario: Existing assertions against the legacy single-run URL are updated with the fixture`
  becomes `#### Scenario: Tile URL and source-key assertions use the national source and cycle`, and
  the comment at `apps/frontend/src/pages/__tests__/M11Shell.test.tsx:101` that quotes the old title
  follows it.
- [x] 2.7 Purpose of `meteorology-station-contract`: the sentence pair that lists completeness, QC
  status, latest data time, missing or anomalous intervals and adjacent-station relationships is
  replaced by one that lists inventory identity and location and the per-variable series with the
  model, source and cycle it was read for.
- [x] 2.8 Purpose of `visual-token-alignment`: the last sentence says the M15 screenshot evidence is
  a historical baseline run only by the manual `m15-visual-evidence` workflow.
- [x] 2.9 Purpose of `c4-live-display-evidence`: the stray line `after archive.` is deleted.

## Old text repeated outside the specs (not edited by this change)

No test, script or doc asserts on any of the changed strings. One comment quotes one:

- `apps/frontend/src/pages/__tests__/M11Shell.test.tsx:101`: the scenario title of task 2.6.

- [x] 2.10 After review, by hand in the main spec: `slurm-job-chain` "Dependency chain orchestration" is scoped
  to the per-stage cycle executor (`orchestrate_cycle`) and says that the M1 requirements of the capability that
  count five stages or name `download_gfs` do not constrain it.

## Evidence Floor

- `openspec validate drop-retired-premises-from-live-specs --strict --no-interactive` before the
  archive.
- `openspec validate --specs --strict --no-interactive` after the archive and the edits of section 2.
- Per modified requirement, the diff between the main-spec block and the delta block shows the lines
  of the task and no other.
- `uv run pytest -q tests/test_entropy_audit_report_contract.py tests/test_scheduler_pass_timing_stdout_route.py`.
  No test file reads one of the twelve touched specs by path: the first scans every file under
  `openspec/specs` and `openspec/changes` for the topology hard gate and is named by the scenario of
  task 1.11; the second reads `scheduler-pass-timing-instrumentation`, which this change leaves as it
  is.
- The hard gate (`uv run python scripts/governance/audit_repo_entropy.py --mode hard-gate --format
  json`) reports no finding under this change's directory and none new under `openspec/specs` after
  the archive.
