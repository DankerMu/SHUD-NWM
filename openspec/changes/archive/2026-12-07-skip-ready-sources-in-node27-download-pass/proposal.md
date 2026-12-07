# The node-27 download pass does not start the command of a source that is already ready

Issue #3551, first of two PRs (owner decision 2026-12-07: the runner skips ready sources, the pass stays `completed` / return code 0, each skipped source is recorded as `skipped_ready`; the adapter side — no manifest rewrite for a `raw_complete` cycle, trust judged against the previous manifest — is the second PR).

## Why

With automatic selection and a complete chain the runner selects the latest allowed cycle and starts the download command for it on every 30-minute tick. For a cycle that is already complete that command probes the upstream (IFS), rewrites `manifest.json` twice and hashes every raw file about three times, and changes nothing. The rewrite is also why #3536 had to keep a dead key in `source_policy_identity`: any change to the identity would be written into the latest complete cycle's manifest on the next tick.

## What changes

- `scripts/node27_download_cycles.py`: with automatic selection, a source that the pass's own readiness judgement found `ready` for the selected cycle is not handed to `run_source_download`. Its entry in `downloads.details` is `{"source", "cycle_time", "status": "skipped_ready", "reason": "raw_cycle_ready"}`; `downloads.skipped_ready` counts such entries and `downloads.processed` counts the commands that ran.
- The pass status and return code follow the commands that ran, as today: `completed` / 0 when none failed — including when none ran.
- Spec `node27-download-orchestration`: the requirement on automatic selection states the skip; "Complete chain" gains its consequence; three scenarios are added.
- Docs: `docs/runbooks/production-ops/service-bringup.md` §3.1, `infra/env/README.md`, the comment block of `infra/env/node27-download.example`, the header comment of `scripts/node27_download_once.sh`.

`design.md` carries the rules, what the every-tick re-run did that is now gone, and the review focus.

## Behaviour that changes on purpose

- Complete chain, automatic selection: no command, no upstream request, no write under the object-store root, no database write. The pass takes about as long as the readiness judgement.
- A pass with several sources whose selected cycle is ready for some of them runs the command for the others only.
- What the re-run of a ready cycle did besides nothing — design.md "What the skip takes away" (six items: the row heal, the re-verification, the manifest refresh after a policy or plan change, the `met.data_source` upsert, the IFS `discovered` rows, the return code with the upstream unreachable).

## Must preserve

- Which cycle is selected, in every case; the content of `cycle_time_selection_detail`.
- Explicit cycle time (`--cycle-time`, `NODE27_DOWNLOAD_CYCLE_TIME`): the command of every selected source starts whatever the readiness. This is the operator's way to re-run a ready cycle.
- A source whose readiness for the selected cycle was not judged in this pass gets its command: no raw seed (the first pass on an empty store must download), empty `OBJECT_STORE_ROOT`, a continuity start later than the latest allowed cycle, a readiness judgement that answered anything other than `ready` (`invalid`, `missing`, `error`, …).
- Locks: taken for every selected source before anything else, as today; a held lock gives `lock_blocked` / 2 whether or not the sources would have been skipped.
- `--preflight-only`, `preflight_blocked` and `lock_blocked` summaries: unchanged, key for key.
- `run_source_download`, the command line, the timeout, the wrapper's log lines and summary files; the summary schema id.
- The readiness rule (`nfs_raw_manifest_readiness`) and its arguments.

## Out of scope

- The adapter side of #3551 (second PR): `build_manifest` / `_refresh_manifest_source_object_identity` / the trust check, IFS and GFS. The comment at `workers/data_adapters/ifs_adapter.py:72-78` ("the node-27 runner rewrites the manifest of the latest complete cycle on every tick") becomes untrue for automatic passes with this PR and is corrected in the second one, which edits that file.
- Removing `max_wait_seconds` from the identity; the readiness rule; the health probe of #3534; deploying to node-27.

## Triage

```text
Issue type: behaviour change (runner), first slice of #3551
Fixture level: expanded
Upstream suggested level: expanded for the whole issue; minimal mergeable slice = this PR (agree)
Blast radius: a cycle that is not complete is skipped and never downloaded (production stops acquiring data without any unit failing); the first pass on an empty store downloads nothing; an operator's explicit re-run is skipped; a failed source is hidden behind a skipped one.
Selected risk packs: State / idempotency; Error handling / partial outputs; Public API / CLI (summary document); Legacy compatibility; Documentation (reasons in tasks.md)
Evidence floor: tasks.md section 4
```
