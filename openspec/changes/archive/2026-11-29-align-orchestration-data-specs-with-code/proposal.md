# Align the orchestration, runtime and data specs with the code (#3489)

Fixture level: light. Spec text only: no code, no test, no runbook changes. Review seats: one (spec
against code).

## Why

Issue #3489 lists places where a capability spec contradicts itself, another spec, or the code. A
read-only triage classified each one; this change applies the ten orchestration, runtime and data
items where the code decides which side is true, and replaces the `file.py:<line>` references of
one spec whose line numbers no longer point at the thing they name.

None of these changes behaviour. Each requirement below keeps what the code already does and drops
the sentence that says otherwise.

Three of the fixes change a scenario's key and cannot be carried by a delta; see "Scenario keys"
below.

## Evidence per capability

One line of code evidence per capability, re-read on `cc98ff053`.

| Capability | What the spec says today | What the code does |
|---|---|---|
| `dependency-chain-automation` | "Five-stage", "all 5 stages", but also "stages 4-7" and "all 6 stages"; `produce_forcing_array` is stage 2 in one scenario and stage 3 in two others | `services/orchestrator/chain_stages.py::M3_STAGES` has six stages: `convert_canonical`, `produce_forcing_array`, `run_shud_forecast_array`, `parse_output_array`, `save_state_snapshot_array`, `publish_tiles`; the last two both fail to `failed_publish` |
| `cross-cycle-warm-start-chaining` | Two scenarios about the not-ready-reason allowlist sit under the history-existence requirement | The allowlist is stated by the completion-verdict requirement; the history-existence requirement never mentions it |
| `shud-runtime` | The adapter "MUST create and maintain a `hydro.hydro_run` record", unconditionally | `workers/shud_runtime/runtime.py::SHUDRuntime.__init__` picks the no-op `DbFreeHydroRunRepository` and builds no state manager when `_db_free_runtime_enabled()` is true |
| `slurm-forecast-runtime-contract` | The `hydro.hydro_run` record "MUST exist or be created idempotently by the runtime" | Same code: in the DB-free runtime `create_run` and `update_status` return `{}` and write nothing |
| `qhh-model-production-bootstrap` | The scheduler discovers QHH through an instance "persisted in the registry/database" | `services/orchestrator/scheduler_core.py::_db_free_file_registry_from_config` builds a `FileSchedulerModelRegistry` over `config.scheduler_registry_manifest` (`NHMS_SCHEDULER_REGISTRY_MANIFEST`) |
| `forcing-copyback-backfill` | "the backfill command of the compute role" (title and body) | `services/tile_publisher/forcing_copyback_backfill.py::_REQUIRED_ENV` requires `DATABASE_URL`, which the compute role does not have |
| `canonical-precip-copyback` | Created directories "MUST be left group/world readable (`0o755`)", followed by a note saying the opposite | `scripts/canonical_precip_copyback_backfill.py`: `DIR_MODE = 0o2775` for every level `_ensure_target_directory` creates, `MIRROR_ROOT_MODE = 0o755` for `canonical/` in `_ensure_mirror_root`, `FILE_MODE = 0o644` |
| `timeseries-db-retention` | "a 14-day default window", two requirements below one that says 30 days | `packages/common/storage.py::DEFAULT_RETENTION_WINDOW_DAYS = 30` |
| `node27-raw-retention` | Scenario title "unset selects every lane"; its own steps say forcing is not selected | `scripts/node27_raw_retention_lanes.py::DEFAULT_LANES` is `raw`, `canonical`, `precip-cache` |
| `node27-maintenance-admission-recovery` | Eight missing spaces ("bound1", "unchanged100-minute", "target415", ...) | Text only; the archived source of the spec has the same run-together words |
| `production-scheduler-orchestration` | Ten `file.py:<line>` references in two requirements | Every one is stale: the named functions now start at `scheduler_state_failure.py` 472, 921 and 1951, the guard sits in `scheduler_state_decision.py::_candidate_state_decision_evaluated`, and `list(config.sources)` is written by `scheduler_evidence.py::base_evidence` |

## What changes

In the deltas:

- `dependency-chain-automation`: the requirement "Five-stage lazy submit orchestration" is renamed
  "Six-stage lazy submit orchestration"; the sequence gains `save_state_snapshot_array`; stage
  numbers follow the six-stage order in three requirements (`produce_forcing_array` is stage 2,
  `run_shud_forecast_array` 3, `parse_output_array` 4, `save_state_snapshot_array` 5,
  `publish_tiles` 6); the failure mapping gains the line for stage 5.
- `shud-runtime`, "Run record management": the record is required in DB-backed mode; a new paragraph
  states that the DB-free runtime writes no `hydro.hydro_run` row and opens no database connection,
  and that every clause of the capability that writes the table applies to DB-backed mode only.
- `slurm-forecast-runtime-contract`, scenario "Hydro run state exists before execution": the three
  steps are qualified the same way.
- `qhh-model-production-bootstrap`, "Active QHH model instance": the instance is the one published in
  the scheduler's model registry, which the production scheduler of the compute role reads from the
  DB-free file registry manifest.
- `forcing-copyback-backfill`: "Operator documentation of the compute role describes execution and
  recovery" is renamed "Operator documentation describes execution and recovery"; its body says "the
  backfill command".
- `canonical-precip-copyback`, the backfill requirement: the directory mode sentence states `0o2775`
  below `canonical/` and `0o755` on `canonical/`; the Supersession note is removed, and its pointer
  to `filesystem-permission-determinism` becomes the last sentence of the paragraph.
- `timeseries-db-retention`, "Window and mechanism": the default window is
  `DEFAULT_RETENTION_WINDOW_DAYS` (30 days).
- `node27-maintenance-admission-recovery`: eight spaces.
- `production-scheduler-orchestration`: the ten references become `file.py::symbol`.

## Scenario keys

openspec 1.13.2 matches a scenario by its title and refuses, at `validate` and at `archive`, a
MODIFIED block that omits a scenario name the main spec has. A retitle and a move both omit a name,
so three fixes are edits of the main specs made in the push that archives this change, after the
archive, the way a Purpose line is edited. Each is an exact-once replacement:

- `dependency-chain-automation`: scenario "All five stages are submitted lazily in sequence" is
  retitled "All six stages are submitted lazily in sequence". Until then the delta keeps the old
  title under the renamed requirement.
- `cross-cycle-warm-start-chaining`: scenarios "A not-ready reason outside the allowlist keeps the
  hard gap" and "The allowlist is closed against new reasons" move from "History-existence SHALL be
  scoped to state entries at or before the candidate's own cycle time" to the end of "Cycle
  completion verdict SHALL tolerate init-state record absence when successor states prove
  continuity", after "Legacy recorded rows are unaffected". Their text is byte-identical. This
  capability has no delta.
- `node27-raw-retention`: scenario "unset selects every lane" is retitled "unset selects the three
  legacy lanes and not forcing". This capability has no delta.

## Deviation from the triage

- `qhh-model-production-bootstrap`: the triage proposed "derived from the node-27
  `core.model_instance` state" for the file registry. The code does not support it:
  `scripts/publish_scheduler_file_registry.py` publishes the manifest from the Basins source tree and
  its docstring says the scheduler reads "a file registry, not node-27's live database". The new
  sentence names the manifest and says nothing about where its rows come from.

## Not in this change

- Any Purpose line: none of the fixes needs one.
- The class (b) items of the triage (3, 6, 7, 13-16, 19) and the Archive-status header question of
  item 17.
- The scenarios of "Active QHH model instance" that still speak of `core.model_instance` and of
  bootstrap creating it; the "s3://" upload and cold-start-only clauses of `shud-runtime`.
- Comments in code and tests that repeat the old text (listed in `tasks.md`).

## Impact

- Specs, by delta: nine capabilities, thirteen requirements modified, two of them renamed. By the
  edits after the archive: three capabilities (one of them also in the deltas), two scenario titles
  and two scenarios that change owner. No requirement or scenario is added or removed.
- Code, tests, runbooks: none.
