# Tasks

## 1. Spec deltas

- [x] 1.1 `shud-runtime`: "Config generation", "SHUD execution", "Result upload to object storage", "Run record management"
- [x] 1.2 `qhh-model-production-bootstrap`: "Active QHH model instance" (scenario about a registry with no active model)
- [x] 1.3 `scheduler-pass-timing-instrumentation`: four requirements, line references to symbols, terminal-stage note
- [x] 1.4 `slurm-job-chain`: "Dependency chain orchestration" (scenario "Chain halts when a stage fails")
- [x] 1.5 `map-layer-timeline-controls`: "Layer controls cover hydrology, meteorology, and base groups"
- [x] 1.6 `state-and-accessibility-conformance`: "State and accessibility conformance"
- [x] 1.7 `visual-token-alignment`: remove "Deterministic visual evidence"

## 2. Edits a delta cannot carry (made by hand in the main specs after archive)

- [x] 2.1 `qhh-model-production-bootstrap`: retitle the scenario "No active model is explicit blocker" to
      "No active model leaves the pass with nothing to evaluate" (a MODIFIED block cannot rename a scenario)
- [x] 2.2 `visual-token-alignment`: Purpose, last sentence — the workflow checks out the commit named by
      `evidence_sha`, and at HEAD the spec it runs is one smoke test; drop "stubbed external map hosts"

## 3. Same PR, outside `openspec/`

- [x] 3.1 `apps/frontend/e2e/m15-visual-evidence.md`: `Archive status:` block (historical baseline, whole document)
- [x] 3.2 `docs/plans/2026-09-03-display-v2-header-river-precip-timeline.md`: `M11Controls.tsx:318` to `::M11Timeline`
- [x] 3.3 `services/orchestrator/operator_action_listing.py`: remaining `file.py:<line>` references in comments
      and docstrings to `file.py::symbol`; shrink `line_reference_baseline.json` accordingly

## Evidence Floor

- `openspec validate drop-remaining-stale-premises-from-live-specs --strict --no-interactive`
- `openspec validate --specs --strict --no-interactive` after archive
- `uv run ruff check --no-cache .`
- pytest on every test file that reads the touched specs, the touched module, or the line-reference baseline
- hard gate finding count unchanged (213 / 0 failing)
