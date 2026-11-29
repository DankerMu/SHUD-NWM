# Tasks: align the orchestration, runtime and data specs with the code (#3489)

The deltas are generated, not typed: a working script (not tracked) cuts each requirement block from
the main spec and applies every edit as an exact-count string replacement.

Three fixes change a scenario's key (two retitles, one move). openspec refuses a MODIFIED block that
omits a scenario name of the main spec, so they are section 2: edits of the main specs after the
archive, in the same push.

## Must preserve

- Every requirement and every scenario of the eleven specs. Two requirement titles change by delta;
  two scenario titles change and two scenarios move to another requirement of the same spec, text
  byte-identical, by the edits of section 2.
- Every sentence the tasks below do not name.

## 1. Spec deltas

- [x] 1.1 `dependency-chain-automation`: "Five-stage lazy submit orchestration" renamed "Six-stage
  lazy submit orchestration"; the sequence lists six stages with `save_state_snapshot_array`; stage
  numbers follow `M3_STAGES` in "Six-stage lazy submit orchestration", "Stage failure handling" and
  "Crash recovery from persisted state"; the failure mapping has a line for stage 5 and one for
  stage 6. The scenario title "All five stages are submitted lazily in sequence" is task 2.2.
- [x] 1.2 `shud-runtime`, "Run record management": the record is required in DB-backed mode; the
  DB-free paragraph added; scenario "Run record is created before any work begins" says "in
  DB-backed mode".
- [x] 1.3 `slurm-forecast-runtime-contract`, scenario "Hydro run state exists before execution":
  the three steps qualified for DB-backed mode, the DB-free runtime stated.
- [x] 1.4 `qhh-model-production-bootstrap`, "Active QHH model instance": "persisted in the
  registry/database" replaced by the scheduler's model registry and the DB-free file registry
  manifest.
- [x] 1.5 `forcing-copyback-backfill`: "Operator documentation of the compute role describes
  execution and recovery" renamed "Operator documentation describes execution and recovery"; "the
  backfill command of the compute role" becomes "the backfill command".
- [x] 1.6 `canonical-precip-copyback`, the backfill requirement: directory modes `0o2775` below
  `canonical/` and `0o755` on `canonical/`; the Supersession note removed; the pointer to
  `filesystem-permission-determinism` kept as a sentence.
- [x] 1.7 `timeseries-db-retention`, "Window and mechanism": "a 14-day default window" becomes the
  default window `DEFAULT_RETENTION_WINDOW_DAYS` (30 days).
- [x] 1.8 `node27-maintenance-admission-recovery`: the eight missing spaces ("bound 1" twice,
  "unchanged 100-minute", "both 100-minute", "statement 21600000ms", "wrapper 21900s", "outer
  25842s", "target 415").
- [x] 1.9 `production-scheduler-orchestration`: the ten `file.py:<line>` references of "Operator-action
  decisions SHALL be enumerable from db-free pass evidence" (nine) and "A narrowed-scope pass SHALL
  NOT be read as evidence that nothing is pending" (one) replaced by `file.py::symbol`.

## 2. Archive, then the scenario keys

- [x] 2.1 `openspec archive align-orchestration-data-specs-with-code --yes` in the final push. No
  Purpose line to edit, no spec directory to delete.
- [x] 2.2 After the archive, `dependency-chain-automation`: scenario "All five stages are submitted
  lazily in sequence" retitled "All six stages are submitted lazily in sequence" in the main spec.
- [x] 2.3 `cross-cycle-warm-start-chaining`: scenarios "A not-ready reason outside the allowlist
  keeps the hard gap" and "The allowlist is closed against new reasons" moved in the main spec from
  the history-existence requirement to the end of the completion-verdict requirement, text
  byte-identical.
- [x] 2.4 `node27-raw-retention`: scenario "unset selects every lane" retitled "unset selects the
  three legacy lanes and not forcing" in the main spec.

- [x] 2.5 `dependency-chain-automation`, "Six-stage lazy submit orchestration": one paragraph added to the body of
  the main spec after review — a configured terminal stage cuts the chain as `stages_through` does, and the stage
  numbers name positions in the uncut chain.

Tasks 2.2 to 2.4 are applied together as exact-once replacements, and nothing is written unless all
three apply.

## Old text repeated outside the specs (not edited by this change)

No test asserts on any of the changed strings. These comments and docstrings quote them:

- `tests/test_node27_raw_retention.py:1576`: docstring `Spec scenario "unset selects every lane"`.
- `tests/test_operator_action_listing.py:2478`, `:2482`, `:2486`, `:2487`: comments with
  `scheduler_state_failure.py:514`, `scheduler_state_decision.py:385`, `scheduler_state_decision.py:373`,
  `scheduler_state_failure.py:909`.
- `tests/test_operator_action_listing.py:207`, `:1603`, `:2028` and
  `services/orchestrator/operator_action_listing.py:650`, `:718`: comments with
  `scheduler_evidence.py:268` (frozen in `scripts/governance/entropy_audit/line_reference_baseline.json`).

## Evidence Floor

- `openspec validate align-orchestration-data-specs-with-code --strict --no-interactive` before the
  archive.
- `openspec validate --specs --strict --no-interactive` after the archive and the edits of section 2.
- After section 2, `git diff` of the three main specs shows two retitled scenario lines and the ten
  moved lines of the two scenarios, and nothing else beyond what the archive wrote.
- Per modified requirement, the diff between the main-spec block and the delta block shows the lines
  of the task and no other.
- `uv run pytest -q tests/test_entropy_audit_report_contract.py tests/test_node27_raw_retention.py
  tests/test_operator_action_listing.py`. No test file reads one of the eleven specs by path; the
  first scans every file under `openspec/specs` and `openspec/changes` for the topology hard gate,
  the other two are the tests that quote the changed text.
- The hard gate (`uv run python scripts/governance/audit_repo_entropy.py --mode hard-gate --format
  json`) reports no finding under this change's directory and none new under `openspec/specs` after
  the archive.
