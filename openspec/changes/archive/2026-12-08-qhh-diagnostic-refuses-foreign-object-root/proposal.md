# The QHH diagnostic scripts refuse an object-store root outside their own run root (#3546)

(The rule is about the object-store root only; what else the scripts can be pointed at is listed under residuals.)

## Why

The lock that keeps two download passes off the same raw cycle lives in the node-27 download runner, not in `nhms-ifs` / `nhms-gfs download`. `scripts/run_qhh_cycle.sh` and `scripts/run_qhh_backend_smoke.sh` call those commands directly. Their object-store root defaults to their own run root, but it is taken from `OBJECT_STORE_ROOT` without any check: pointed at the production raw store (the same NFS tree on node-27 and the compute hosts), a diagnostic run writes the same cycle the runner is writing — manifest and progress file rewritten from two sides, mirror quota spent twice — and nothing stops it.

Owner decision (2026-12-07): refuse. The two scripts require `OBJECT_STORE_ROOT` to resolve to a place under their own run root; no runner lock is taken and no lock moves into the download command.

## What changes

Both scripts, same guard (the scripts source nothing and stay self-contained: the function is written out in each, and a test holds the two copies byte-identical):

1. **Where:** immediately after `RUN_ROOT` and `OBJECT_ROOT` are assigned — before the first `mkdir` of either root, before the first `uv run`, and unconditionally (the cycle script can skip its download section and still writes state under the object root).
2. **Resolution, in bash only** (no `uv`, no Python, no `realpath -m` — the scripts' inventory tests allow no new interpreter call, and macOS has no GNU `realpath`): a path is resolved by walking up to its nearest existing ancestor directory, taking that directory's physical path (`cd -P` + `pwd -P`), and re-appending the components that do not exist yet. A path cannot be verified, and is refused, when its not-yet-existing remainder contains `..` or `.`, or when a component on the way exists but is not a directory (a regular file, a dangling symbolic link, a link to a file). An existing part may contain `..` — the physical path of the existing ancestor settles it. A relative path is taken from the script's working directory (the repository root), as the script itself would use it.
3. **Rule:** both sides are resolved the same way (the run root usually does not exist yet either). The resolved object root must equal the resolved run root or lie below it (compared on whole path components: `/a/run2` is not under `/a/run`). The default — `OBJECT_STORE_ROOT` unset or empty — is the run root itself and passes: when the object root the script will use is the very string of the run root, the guard passes without resolving either, so a run root that cannot be verified (a not-yet-existing part with `..`, a path through a file) fails or works exactly as it did before this change. An object root that differs as a string is resolved and judged, and is refused when either side cannot be verified. A run root that resolves to `/` contains everything and passes (see residuals: the run root itself is not judged). The scripts go on using the strings they were given, not the resolved ones — exported values and default behaviour do not change; a link swapped after the check is outside what a diagnostic tool guards against.
4. **Refusal:** one line on stderr, `[qhh-cycle] BLOCKED: …` / `[qhh-smoke] BLOCKED: …`, naming both paths — resolved where resolution succeeded, as given where it did not — and saying that the object-store root of the diagnostic chain must be its run root or below it; exit code 2 (the code of the scripts' existing boundary guards). The script itself has created nothing and called nothing at that point (under Slurm the batch wrapper has already made `slurm-logs` below the run root).
5. **Shape in the file:** the two functions sit between the marker comments `# >>> qhh object-root guard` and `# <<< qhh object-root guard`; the call is outside the markers. Tests cut the text between the markers.

`scripts/diagnostic/qhh/README.md`, "Run Boundary": one sentence with the rule (about the object-store root, not about every write).

## Must preserve

- Default behaviour of both scripts (nothing set, or an object root below the run root such as the one the continuous driver's test uses).
- The existing boundary guards and their exact lines (tests replace those lines textually), their order relative to the first `mkdir` and the first `uv run`, and the `prepare_database_url` / `require_database` order.
- No new `uv run` or interpreter line in either script.
- `scripts/run_qhh_continuous.py` and `scripts/run_qhh_cycle.sbatch` unchanged: both pass an ambient `OBJECT_STORE_ROOT` through; with an outside value the cycle script now refuses — which is the point.
- Existing tests pass unedited.

## Consequences and residuals to state in the PR

- **Lost use:** letting the diagnostic chain read raw data the production runner already downloaded, by pointing it at the production store. No code or document depends on it.
- **Not covered (review note): a path with a newline.** Command substitution drops trailing newlines, so an object root that is the run root's string plus a newline (or a link resolving to such a sibling directory) passes. It reaches only a sibling whose name is the run root's name plus a newline — never an existing production path — and needs the operator to create it; not worth a rule in a diagnostic tool.
- **Not covered: `QHH_RUN_ROOT` itself.** A run root placed inside the production store passes the rule (the object root is "under its own run root"). That is a different, deliberate act — the run root also receives run products and logs — and it is not what the issue or the decision is about. Named, not fixed.
- **Not covered: `DATABASE_URL`.** Both scripts use a given `DATABASE_URL` as it is. The status row of a cycle (`met.forecast_cycle`) being changed by an overlapping diagnostic pass needs only a shared database, not a shared object store — a failed pass writes `failed_download`, and a successful one sets `raw_complete` over a later state, because the store protects only `published` / `cancelled`; the cycle script also applies its smoke migrations to that database, and the smoke script can delete rows when asked to reset. The default is the worktree's local PostgreSQL; refusing a foreign database is a separate decision and is filed as its own issue.
- **Not covered: other inherited roots.** `NHMS_PUBLISHED_ARTIFACT_ROOT` and `NHMS_OBJECT_STORE_COPYBACK_ROOT` are taken from the environment by the publish step and neither script sets them (`WORKSPACE_ROOT` is forced to the run root by both). Named with the follow-up.
- Deviation from the issue: it says no capability spec is involved; this change adds one requirement to `diagnostic-script-production-retirement`, the capability that already states what the retained diagnostic scripts may do.
- Other direct callers of the download commands outside the runner: `infra/sbatch/analysis_download_source_cycle.sbatch` (`nhms-era5 download`, a production template with no scheduler entry). Not touched.

## Out of scope

The runner's locks; a lock in the download commands; the adapters' state machine; making the diagnostic chain safe against production storage; retiring the diagnostic chain.

## Triage

Fixture level: compact (the issue's suggestion). Risk packs: Filesystem safety (path resolution, symbolic links, containment); Legacy compatibility (default runs, text-pinned guards). Not selected: Data correctness, Concurrency, Secrets, Config, Public API.
