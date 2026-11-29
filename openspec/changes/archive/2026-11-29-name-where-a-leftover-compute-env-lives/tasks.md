# Tasks: the env-file authority requirement names where a leftover `compute.env` can be (#3480 items 1–3)

Fixture level: `core`. Risk packs: none.

## Must preserve

- No file under `services/`, `workers/`, `packages/`, `apps/`, `scripts/`, `infra/systemd/`, `db/`, `schemas/`
  changes. Under `infra/` only `infra/env/README.md` changes, and in it only the lead and the dated verification
  sentence of the `compute.env` paragraph.
- The requirement's scenario and every other requirement of `compute-scheduler-operationalization` are unchanged.
- In the two runbook pages only the named lines change (subject and tense); no figure, receipt name, command or
  conclusion changes.
- No existing test changes its assertions; the new tests are added.
- The untracked `openspec/config.yaml` is not committed.

## 1. Spec and README (item 3)

- [x] 1.1 MODIFIED requirement as in the delta; `openspec validate name-where-a-leftover-compute-env-lives --strict
      --no-interactive` passes.
- [x] 1.2 `infra/env/README.md`: "where it is still present on the host" becomes "wherever it is still present";
      "Verified on node-22 read-only 2026-09-02" becomes a sentence that names the retired node-22 host and says it
      was the compute host on that date.
- [x] 1.3 Tests, in the new file `tests/test_env_file_authority_wording.py` (they read the main spec, so the spec
      half is red until the archive, which lands in the same push): the requirement's text and the README's
      `compute.env` bullet contain no "on the host"; the requirement names both "a compute host" and "the retired
      node-22 host"; the bullet's lead says "wherever it is still present". The dated verification is checked on
      its own sentence, not on the bullet (a later, unedited sentence of the bullet already names the retired
      host): the sentence that carries `2026-09-02` and the receipt names "the retired node-22 host", and
      "Verified on node-22" is absent. Each extraction must be found exactly once and be non-empty.
      Mutations, each shown red and reverted: the lead back to "where it is still present on the host"; the dated
      sentence back to "on node-22".

## 2. Dated blocks (item 2, docs only)

- [x] 2.1 `docs/runbooks/production-ops/operating-scope.md`, block "2026-06-22 verification found": the gateway
      line names the retired node-22 host and is in the past tense.
- [x] 2.2 `docs/runbooks/production-ops/known-issues-state-index.md`, the 2026-09-14 block: the three statements
      that use the codename as a place in the present tense (the live tree's record count, "no forked row", "this
      oneshot runs long") name the retired node-22 host and the date.

## 3. Stall probe zone test (item 1, test only)

- [x] 3.1 `tests/test_node22_scheduler_stall_health.py`: `parse_systemd_timestamp` of the stall probe, under a
      pinned `TZ` (`Asia/Shanghai`, `America/New_York`, `UTC`): a `UTC`, `GMT` and `Z` token is read as UTC on each;
      a non-UTC token (`CST`) is read as the pinned host's zone, with hardcoded instants. The host zone is restored
      after each case.
- [x] 3.2 One end-to-end case of the stall probe with `UTC`-rendered timer timestamps (what the compute control host
      prints), run under a host zone that is not UTC and under UTC. The test asserts the named verdict in both, and
      the geometry is chosen so that reading the same strings as the non-UTC host's local time gives a different
      verdict (the instants sit within the thresholds by less than the zone's offset).
- [x] 3.3 `tests/test_node22_refresh_timer_health_runbook_and_env.py`: the same for the refresh probe, with the
      same requirement on the geometry and a named verdict.
- [x] 3.4 Mutations, each shown red and reverted, with the cases that must turn red:
      - stall parser, UTC branch removed: 3.1's UTC-token cases under the two non-UTC host zones, and 3.2 under
        the non-UTC host zone (the cases under `TZ=UTC` stay green, by construction);
      - stall parser, local-zone branch replaced by UTC: 3.1's `CST` case;
      - stall parser, `Z` removed from the UTC tokens: 3.1's `Z` cases under the non-UTC host zones;
      - refresh parser, UTC branch removed: 3.3 under the non-UTC host zone.

## 4. Archive

- [x] 4.1 `openspec archive name-where-a-leftover-compute-env-lives --yes` in the final push.

## Evidence Floor

- `uv run pytest -q tests/test_node22_scheduler_stall_health.py tests/test_node22_refresh_timer_health_runbook_and_env.py
  tests/test_env_templates.py tests/test_env_file_authority_wording.py`, green locally and on node-27.
- The mutation table of 1.3 and 3.4 with the red output of each.
- `uv run ruff check --no-cache .`; `openspec validate --strict` before the archive; markdownlint on the edited pages.
- The hard gate: finding count and failing count before and after.
- `git diff --stat`: only the files named above.
