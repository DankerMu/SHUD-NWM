# Tasks: the pass-timing lines are read from the unit's stdout file (#3473)

Fixture level: `core`. Risk packs: none.

## Must preserve

- No file under `workers/`, `packages/`, `apps/`, `scripts/`, `infra/`, `docs/` changes. Under `services/` only
  docstrings and a comment of `services/orchestrator/scheduler_timing.py` change — the module docstring, the
  docstring of `candidate_span`, and the docstring and comment of `_emit_stdout`, which said journald reads
  stdout; no code token changes (token streams compared with comments dropped and the three docstrings blanked).
- Paragraphs 1 and 2 of the removed requirement and its scenario "No multi-line output" are carried into the
  added requirement byte for byte.
- No other requirement or scenario of `scheduler-pass-timing-instrumentation` changes; no existing test changes.
- The new spec text uses the codename only inside the path of the unit file (`infra/systemd/node22/`).
- The untracked `openspec/config.yaml` is not committed.

## 1. Tests

- [x] 1.1 Static, the unit: `infra/systemd/node22/nhms-compute-scheduler.service` has exactly one
      `StandardOutput=` line and exactly one `StandardError=` line, each value is `append:` followed by an
      absolute path, the two paths differ, and neither is `journal`.
- [x] 1.2 Static, the spec. The test reads the main spec `openspec/specs/scheduler-pass-timing-instrumentation/spec.md`,
      so it is red until the archive (3.1), which lands in the same push. The requirement "Stdout emission uses one flushed JSON line per event, versioned"
      has a scenario whose WHEN names `StandardOutput=append:`; no scenario of the capability whose text contains
      `journal` (any case: `journalctl`, `journald`) has a THEN or AND that shows a timing line. Two scenarios
      name the journal after this change, and both deny: the new "The journal of the unit carries no timing
      line", and "Candidate level enables candidate records in evidence only" (zero `level="candidate"` lines).
      The check is structural: a scenario that names the journal must carry a denying THEN/AND and no THEN/AND
      that shows a timing line; the requirement must have a scenario whose WHEN names `StandardOutput=append:`
      and whose text does not name the journal. The spec names the unit file that 1.1 reads.
- [x] 1.3 Behavioural, the flush: a child process whose stdout is a file opened for append emits one stage
      event through the timing collector, signals the parent over a pipe that it has done so, and blocks on
      stdin until the parent releases it; the parent reads the complete JSON line from the file while the child
      is still alive. No sleep is used as synchronisation. The child runs without `-u` and without
      `PYTHONUNBUFFERED` in its environment, so that a collector without the flush leaves the line in the
      child's buffer.
- [x] 1.4 Each test is shown red under a mutation and the mutation reverted: the unit's `StandardOutput=` set to
      `journal`; the spec scenario's WHEN back to `journalctl … -f`; `flush=True` removed from the collector's
      stdout write. Also: `StandardError=journal`; a second `StandardOutput=` line; the denying scenario's THEN
      inverted; the requirement renamed back; a scenario that only says "journald shows each stage entry" added
      to another requirement. The spec mutations run on a simulated post-archive spec (the main spec with the
      requirement's block replaced by the ADDED block), because the delta file also carries the old name in its
      REMOVED block.

## 2. Specification

- [x] 2.1 Delta: the requirement removed and added again under its new name (one paragraph added, one scenario
      replaced, one scenario added). A MODIFIED block cannot drop a scenario title.
- [x] 2.2 `openspec validate read-pass-timing-lines-from-stdout-file --strict --no-interactive` passes.

## 3. Archive

- [x] 3.1 `openspec archive read-pass-timing-lines-from-stdout-file --yes` in the PR's last push; the diff of
      the main spec is the requirement's new name, the added paragraph, the replaced scenario and the added
      scenario, nothing else (the requirement may move to the end of the file).

## Evidence Floor

| Clause | Evidence |
|---|---|
| the scheduler flushes each line | 1.3 |
| the compute role's unit routes stdout with `append:` to a file | 1.1 |
| the scenario names the file, and no scenario sends an operator to the journal for timing lines | 1.2 |
| the lines are in the file and not in the journal on the compute control host | read-only observation of 2026-11-29, `docs/runbooks/receipts/2026-11-29-issue-3443-no-progress-token-location.md` |
| nothing else changed | `git diff --stat master` lists only the change, the main spec after the archive, the new test file, and `services/orchestrator/scheduler_timing.py` (docstrings and one comment; token streams identical) |
