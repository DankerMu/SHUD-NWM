# The node-27 download runner gives each download command its own temporary directory (#3548)

## Why

The IFS adapter downloads each uncropped global GRIB into a `NamedTemporaryFile` and crops it with cdo into a second one; the GFS adapter writes two such files around cdo. None passes `dir=`, the unit and the wrapper set no `TMPDIR`, so the files are in the host's `/tmp` — the root volume. They are removed only when the `with` block exits: a command killed by the runner's timeout (SIGKILL) or by a unit stop (unhandled SIGTERM) leaves them, and nothing in the repository ever removes them. The root volume has been filled by temporary files before (#1765).

(The `.part` files inside a raw cycle directory are a different case and already have an exit: raw retention removes the whole cycle directory. Not touched here.)

## What changes

`scripts/node27_download_cycles.py`, in the pass's per-source loop (the per-source lock is held there), for a source whose command is about to run:

1. **The directory** is `<WORKSPACE_ROOT resolved>/tmp/<source in lower case>` (the root is the value the preflight accepted, stripped and resolved as the preflight does) (`tmp/gfs`, `tmp/ifs` — the spelling the lock file and the log file use).
2. **Before the command:** the directory is made sure to be a real directory reached without following a symbolic link below the resolved workspace root (`ensure_directory_no_follow`, contained in that root), its tree is removed without following links (`remove_tree_allow_symlinks`: a link found inside is unlinked itself, never followed), and it is created again, empty.
3. **The command** gets a copy of the pass's environment with `TMPDIR` set to that directory (an ambient `TMPDIR` is replaced). `run_source_download(source, cycle_time, env)` keeps its signature and behaviour.
4. **After the command**, however it ended (downloaded, failed, timed out, or an exception leaving `run_source_download`): the directory is emptied again in a `finally`. A failure of this second emptying does not change the pass's result; the next pass's step 2 is the gate.
5. **Fail closed:** when step 2 cannot be done — `tmp` or `tmp/<source>` is a symbolic link or not a directory, or an I/O error — the command is NOT started (it would silently fall back to `/tmp`: `tempfile` skips an unusable `TMPDIR`). That source's detail is `status=failed`, `return_code=126`, `result={"error_code": "DOWNLOAD_TMPDIR_UNAVAILABLE", "reason": "<the safe-filesystem error's kind>"}`, empty command and tails; the pass ends `completed_with_failures` with return code 1 as for any failed source — also when no command was started at all — and the loop goes on to the next source. A fault at `tmp/<source>` therefore stops one source; a fault at the shared `tmp` stops every source of the pass, each with its own failed detail.

Nothing is created or removed for a source that is `skipped_ready`, on `lock_blocked`, on a preflight blocker, or with `--preflight-only`.

## Must preserve

- `run_source_download`'s signature, its timeout handling (`DOWNLOAD_TIMEOUT`, return code 124) and everything it returns; a direct call with an environment that has no `WORKSPACE_ROOT` works as today.
- The summary's shape and the meaning of every existing field; the detail of a source that ran has the keys it has today.
- The rest of the child environment: equal to today's except for `TMPDIR`; the pass's own environment mapping is not mutated.
- Locks, cycle selection, readiness skipping, preflight blockers and their order.
- Nothing outside `<WORKSPACE_ROOT>/tmp/<source>` is ever removed; nothing is removed through a symbolic link.
- Existing tests of `tests/test_node27_download_cycles.py` pass unedited.

## Consequences and residuals to state in the PR

- The temporary files move from the root volume to the workspace root's volume. The template's value (`/home/nwm/node27-download-work`) is on the `/home` volume, which also holds the database's data directory; at most one global GRIB plus one cdo output per running source exist at a time, and they are removed when the command ends, or at the latest by the next pass that starts that source's command. The node-27 receipt reads the configured value of that one key and the volume it is on.
- A runner killed outright (SIGKILL) leaves its directory populated until the next pass that actually starts that source's command — a pass that skips the source as ready, or is lock-blocked, does not touch it. That is the design, not a gap. The runner's timeout kills the command itself, not its children: an orphaned cdo may write its output after the second emptying, or keep an unlinked file open; the next started command removes what it left.
- A symbolic link planted at `tmp/<source>` stops that source's downloads, one at `tmp` stops both sources', until an operator removes it (fail closed, by the issue's acceptance); the download health alert reports the cycle as incomplete after its deadline. Links *inside* the directory are just removed. The same holds for an entry the runner cannot remove (a read-only or foreign-owned subdirectory): `reason=io`, every pass, until an operator removes it — the adapters create only plain files there, so this needs something else to have written into the directory.
- New dependency (review): the workspace root must be writable by the service user. The preflight checks that it is a directory, and nothing wrote there before; a root that is not writable fails every pass closed with `reason=io`. The node-27 receipt checks owner and writability of the configured root before deployment.
- Review note, not changed: the pass resolves the workspace root again after the locks are held instead of reusing the preflight's resolved path; swapping the root for a link in between needs write access to its parent, i.e. the service user itself. The removal never follows a link in either case.
- Review note: the second emptying, unlike the preparation, removes a link it finds at `tmp/<source>` itself (the link, not its target) and creates the real directory again.
- Deviation from the issue: it says no capability spec changes; this change adds one requirement to `node27-download-orchestration` because the runner's observable behaviour changes (a new failed outcome, a directory it owns).
- Residue already in the host's `/tmp` from before this change is not touched by code; the receipt counts it (names matching `tmp*.grib2` owned by the service user) so the operator can remove it.
- Goes live with the next pull of the production checkout (the runner runs from it); no unit or env change.

## Out of scope

Adapters (`dir=`, signal handlers); `PrivateTmp`; the command timeout; `.part` files in raw directories; other workers that use temporary files; cleaning the host's `/tmp`.

## Triage

Fixture level: compact (the issue's suggestion). Risk packs: Filesystem safety (deleting a tree: containment, symbolic links); Error handling (fail closed); Legacy compatibility (summary, child environment). Not selected: Data correctness, Concurrency (the per-source lock already serialises a source; sources use different directories), Secrets, Public API.
