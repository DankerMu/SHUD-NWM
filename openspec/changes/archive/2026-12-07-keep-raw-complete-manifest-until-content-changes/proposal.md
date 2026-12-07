# A `raw_complete` cycle keeps its manifest until its content changes

Issue #3551, second of two PRs (owner decision 2026-12-07: the adapter does not rewrite the manifest of a `raw_complete` cycle; the trust check compares against the previous manifest; IFS and GFS). The first PR (#3566) made the node-27 runner skip sources that are already ready, so the download command now reaches a `raw_complete` cycle only on an explicit run or when the cycle is `raw_complete` in the database while a raw file is missing on disk.

## Why

`build_manifest` writes `manifest.json` unconditionally, and the manifest carries the observed checksum and size of every raw file as they are on disk at that moment. `download_plan` then decides whether a `raw_complete` cycle's files can be trusted by comparing them with the observations in the stored manifest — the one `build_manifest` wrote a moment earlier from the same bytes. The check "these bytes are the ones recorded when the cycle completed" is therefore always true for any file whose size is within bounds: a raw file replaced by different bytes of the same size is accepted and written into the manifest's identity (reproduced by the issue's probe). The same order also means the stored manifest silently takes on a changed policy without any file being looked at.

## What changes

IFS (`workers/data_adapters/ifs_adapter.py`) and GFS (`workers/data_adapters/gfs_adapter.py`), the same two rules:

- `build_manifest` builds and returns the manifest as today but does not write it when the cycle row is exactly `raw_complete`, the row's `manifest_uri` is the URI it would write, and the object is there. Every other case writes as today.
- `_refresh_manifest_source_object_identity` writes only when the recomputed source object identity differs from the one in the stored manifest (or there is no readable stored manifest).

The trust functions are not edited; they become meaningful because the manifest they read is the one from before this pass. `design.md` has the rules, the consequences by case, and the review focus.

- Specs: `ifs-data-adapter` (「IFS 下载清单构建」,「IFS GRIB2 下载」) and `gfs-data-acquisition` ("Manifest generation", "Idempotent execution").
- Two stale comments corrected: `ifs_adapter.py` above `IFS_SOURCE_POLICY_MAX_WAIT_SECONDS` ("the node-27 runner rewrites the manifest of the latest complete cycle on every tick") and the same sentence in `tests/test_ifs_adapter_http_status.py` above `test_source_policy_identity_and_manifest_digest_are_unchanged`.

## Behaviour that changes on purpose

On a cycle that is `raw_complete` with a stored manifest, when the download command runs:

- **Nothing changed** → `already_done`, and the manifest file is not replaced (same inode, mtime, bytes). Today it is replaced twice.
- **A raw file was changed** (any bytes, same size or not) → that file is not trusted and is fetched again; the others stay. Today a same-size change is accepted.
- **A raw file is missing** → that file is fetched, as today.
- **The source policy differs from the stored manifest's** (configuration or code changed: mirrors, bbox, variables, forecast hours, …) → no file is trusted; every file is fetched again and the manifest is written with the new policy; the next run is `already_done`. Today the manifest takes the new policy and no file is fetched (for added forecast hours: only the added files). The rule that decides this is the existing policy comparison in `_trusted_prior_source_object_identity`; this PR only stops defeating it.
- **The stored manifest is unreadable** → no file is trusted; every file is fetched again and a valid manifest is written. Today it is overwritten and every file trusted.
- **The stored manifest is gone** → it is written again from the files on disk, which are then trusted against it, as today (there is nothing earlier to compare with).

## Must preserve

- A new cycle, and every cycle whose row is not exactly `raw_complete` (`discovered`, `downloading`, `failed_download`, and the other statuses the upsert preserves, such as `canonical_ready`): `build_manifest` persists the manifest as today.
- `build_manifest`'s return value, the upsert it performs, and the row's `manifest_uri`.
- `source_policy_identity`, `source_object_identity`, `manifest_digest` — values and pinned digests (`test_source_policy_identity_and_manifest_digest_are_unchanged` is not edited).
- The first completion of a cycle: the manifest stored at the end describes the bytes on disk.
- IFS: the progress file of #3533, the delivery record of #3553, `verify_manifest`, the CLI's JSON. GFS: the idx selector metadata the completing pass stored stays in the stored manifest when nothing is written.
- Adapters without a repository (`repository is None`): unchanged.
- Every existing adapter test with its assertions unchanged.

## Out of scope

- The runner (#3566); the readiness rule; removing `max_wait_seconds` from the IFS policy identity (this PR removes what blocked it; the removal needs its own issue and rollout plan).
- Widening the rule to the other preserved statuses: on node-27 the download rows never leave `raw_complete` (41 + 41 rows of the last 21 days, measured 2026-12-07), and `download_plan` trusts only `raw_complete`.
- ERA5 (`era5_adapter.py` has its own `raw_complete` handling; not named by the issue).
- The IFS CLI calling `verify_manifest` again after `already_done` (reported in #3566, unchanged).
- GFS: a manifest written after a partial re-download carries `idx_selectors` only for the bundles fetched in that pass, because every pass builds its entries from scratch — today's behaviour; no code reads that key in production today. Tracked with the selector problem as a whole in #3567.
- Deploying to node-27.

## Triage

```text
Issue type: bugfix (trust check that cannot fail) + write avoidance
Fixture level: expanded
Upstream suggested level: expanded (agree)
Blast radius: a cycle's first manifest is not written, or is left describing bytes that are not on disk (the compute scheduler reads the stored manifest's identity and policy and compares them as whole mappings); a completed cycle is re-downloaded on every run (a write skipped that should have happened); a changed file is still trusted; an existing cycle's manifest loses content on a write.
Selected risk packs: State / idempotency; File IO / storage; Error handling / partial outputs; Legacy compatibility; Schema / identity; Documentation (reasons in tasks.md)
Evidence floor: tasks.md section 4
```
