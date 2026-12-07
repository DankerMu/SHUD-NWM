# Design

The two adapters get the same rules; the code is near-identical in both and stays duplicated (the `build_manifest` bodies differ; a shared helper is not part of this change).

## Rules

1. **`build_manifest` skips the write, and only the write, when all three hold**: the cycle row read through the adapter's `_get_cycle` has `status == "raw_complete"`; that row's `manifest_uri` equals the `manifest_uri` of the manifest just built; `object_store.exists(<manifest key>)` is true. In every other case — no repository, no row, any other status, a different or empty `manifest_uri`, no object, `exists` raising one of the errors the write already handles — it writes exactly as today. An error from `_get_cycle` propagates (`initialize_data_source`, called earlier in `build_manifest`, already raises on the same kind of repository error).
2. Whether it wrote or not, `build_manifest` performs the same upsert and returns the same in-memory manifest as today (including `metadata.source_object_identity`, observed from the bytes on disk now).
3. **`_refresh_manifest_source_object_identity` recomputes the identity and sets it on the in-memory manifest as today, then writes only when the stored manifest does not already carry it**: it loads the manifest at `manifest.manifest_uri` with the adapter's `load_manifest`; when that succeeds, its `metadata["source_object_identity"]` is a mapping, and the adapter's `_stable_digest` of that mapping equals the `_stable_digest` of the recomputed one, nothing is written. Otherwise (no object, unreadable, no such key, different) it writes exactly as today. The comparison is of the identity only — not of the whole manifest (a stored GFS manifest carries idx selector metadata the in-memory one of a later pass does not) and not of bytes.
4. The identity comparison covers the policy: `manifest_digest`, a member of the identity, is a digest over the entries and the source policy in both adapters (`source_object_identity` in each file). A policy change therefore always leads to a write once the files have been fetched again.
5. `_trusted_prior_source_object_identity`, `_trusted_raw_observation_matches`, `_entry_already_done`, `download_plan`'s branches, `verify_manifest`, the CLI: not edited. GFS `download_plan` also persists the in-memory manifest after every file it downloads (`_persist_manifest_metadata`, called from the download loop): that call and `_persist_manifest_metadata` itself stay unconditional — rule 3's comparison lives in `_refresh_manifest_source_object_identity` only. A GFS pass that downloads at least one file therefore always replaces the stored manifest during the pass, and the refresh at the end writes the final identity.
6. The two stale comments named in proposal.md are rewritten to say what is true after #3566 and this change: complete cycles are not rewritten by automatic passes; an explicit run of a complete cycle after a policy change fetches the cycle again and writes the new identity.

## What follows from the rules, by case

Row `raw_complete`, stored manifest present, command runs (`build_manifest` → `download_plan`):

| Case | `build_manifest` | Trust (`_trusted_prior…`, unchanged) | `download_plan` | Refresh |
|---|---|---|---|---|
| nothing changed | no write | prior identity | `already_done` | equal → no write |
| one file changed (any size) | no write | prior identity; that file's checksum differs | that file fetched | IFS: differs if the new bytes differ from the recorded ones → write; equal if the fetch restored the recorded bytes → no write. GFS: the per-file write of rule 5 has already replaced the stored manifest with the build-time identity, so the refresh finds a difference and writes |
| one file missing | no write | prior identity | that file fetched | as above |
| policy differs | no write | `None` (policy digests differ) | every file fetched | differs (`manifest_digest`) → write (GFS: already written per file, then the final identity) |
| stored manifest unreadable | no write | `None` | every file fetched | IFS: unreadable → write. GFS: replaced by the per-file write during the pass; the refresh writes the final identity |
| stored manifest gone | **write** (rule 1) | the manifest just written: self-comparison, as today | `already_done` | equal → no write |

Row not `raw_complete` (new cycle, `discovered`, `downloading`, `failed_download`, `canonical_ready`, …): `build_manifest` writes as today; at the end of a pass that fetched files the refresh finds a different identity and writes; in the "all files already present" branch it finds the identity `build_manifest` just stored and does not write a second time.

"Unreadable" means what `load_manifest` reports as an adapter error (no object, bytes that are not JSON). A stored manifest that is valid JSON but that `DownloadManifest.from_dict` rejects with a `KeyError` / `TypeError` (a JSON value that is not an object included) is not handled by the trust function today (the error escapes `download_plan`); with rule 1 that file is no longer overwritten by the next `build_manifest`, so the error would repeat until the file is removed. The adapters cannot write such a file; not handled here.

## Why the write is skipped in `build_manifest` rather than deferred

The issue's option: skip the write for a complete cycle, or move persistence after `download_plan` has read the prior manifest. Skipping touches one statement per adapter and leaves "a new cycle's manifest is persisted by `build_manifest`" (spec, and what readiness on the compute side sees for a cycle in progress) as it is.

## Sibling surfaces

- The compute scheduler reads `source_policy` and `source_object_identity` from the stored manifest and compares them as whole mappings with its canonical readiness index (`services/orchestrator/scheduler_file_providers.py`, `source_cycle_raw_manifest.py`). After this change a complete cycle's stored manifest changes only when its files or policy do.
- `stage_nfs_raw_manifest_to_object_store` compares the staged copy with the stored bytes: fewer differences, not more.
- GFS idx selectors: see proposal.md "Out of scope". When rule 3 does write on an already-complete cycle (a file was fetched again), the stored manifest gets the in-memory entries, as today.
- Callers of `build_manifest`: `workers/data_adapters/cli.py` only (GFS download, ERA5, IFS download). None reads the stored manifest back in the same command except through `download_plan`'s trust check.

## Review focus

- Seat A (correctness / integration): no path on which a manifest that should be written is not (first completion; policy change; manifest gone); no path on which the stored manifest ends up describing bytes that are not on disk; the loop "policy changed → fetched → not written → fetched again next run" cannot occur; errors from the added `exists` / `load_manifest` calls do not change a result that is fine today; both adapters equivalent.
- Seat B (test evidence / spec): each row of the table has a test in production order with a repository that preserves `raw_complete` on upsert, for IFS and for GFS; the inode / mtime test is killed by either write coming back; existing tests untouched; spec deltas carry every existing scenario.
