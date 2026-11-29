## MODIFIED Requirements

### Requirement: One-shot backfill mirrors retained cycles without touching the environment
A script `scripts/canonical_precip_copyback_backfill.py` SHALL mirror every `canonical/<storage_source>/<cycle_token>/prcp_rate_or_amount/` directory present under `--source-root` and each source's `canonical/<storage_source>/grid/*/grid.json` using only the standard library plus one named in-tree exception (it MUST NOT import `services`, `workers`, or any third-party module, and of `packages` it MAY import only `packages.common.copyback_guard` and that module's own transitive closure, which is the standard library plus `packages.common.safe_fs` — the keyspace rule is still not shared with the publisher; the script copies the on-disk directory names verbatim and never normalizes a source id. The exception exists because #2035 makes this script share the publisher's copyback batch mutex, and a mutex is identified by the path constant that names its lock file: re-declaring that constant here rather than importing it is the classic way two writers end up flocking different files. The property the original ban protected — the frozen checkout of the compute hosts never needs an environment built — is preserved, and is now enforced by a transitive-closure assertion rather than by a blanket ban), runnable on the compute control host **from the repo root** as `cd /scratch/frd_muziyao/NWM && /scratch/frd_muziyao/NWM/.venv/bin/python -m scripts.canonical_precip_copyback_backfill --source-root <root> --copyback-root <root>` (the `cd` is mandatory: from any other cwd the launch fails with `ModuleNotFoundError` and exit `1` — the same code as clause "completed but something failed", told apart only by the absent JSON summary); it MUST print a JSON summary (per cycle: copied/skipped/failed) to stdout. It writes by default and only `--dry-run` suppresses writes — the inverse of `services/tile_publisher/forcing_copyback_backfill.py`, because the operation in this change's tasks (run on the retired node-22 host, 2026-09-06) invoked it without a flag. Exit code: `0` when the run completes with no failure, `1` when the run completes but any cycle or grid reports `failed > 0` (the summary is still printed), `2` for unusable arguments or roots. A `canonical/` directory that exists under `--source-root` but is unreadable, is not a directory, or is a symlink IS an unusable root and exits `2` (the summary, carrying `root_error`, is still printed) — not `1`, because no cycle or grid entry exists for clause 1's predicate to be true of. An **absent** `canonical/` is not an error at all: there is nothing to mirror and the run exits `0`. Per file it skips a destination of identical size and otherwise copies through a temp name plus `os.replace`.

The script MUST NOT follow a symlinked tree **root**: `canonical/`, `canonical/<storage_source>/grid/` and `canonical/<storage_source>/<cycle_token>/prcp_rate_or_amount/` are built as paths and are therefore `lstat`ed before being descended into, so a symlink there is recorded as a failure ("refusing to mirror a symlinked directory") rather than deep-copied out of `--source-root` into the shared copyback root. That refusal is one of three distinct rules and the spec claims no more than each enforces: (a) the three built tree roots above are `lstat`-rejected; (b) entries *inside* a tree are rejected as failures by the per-entry `S_ISLNK` check; (c) the directory names the script *discovers* by listing — `<storage_source>`, `<cycle_token>` and `<grid_id>` — are filtered by `entry.is_dir(follow_symlinks=False)`, so a symlink there is silently **skipped** and never appears in the summary at all. Destination-side path *components* under `--copyback-root` are NOT checked and ARE followed: the script `mkdir -p`s into the destination with no `lstat` or `O_NOFOLLOW` walk. That is a deliberate, recorded gap relative to the publisher (which walks its destination with an `O_NOFOLLOW` fd-walk plus a root component check, a rule a stdlib `lstat`-then-`mkdir` walk cannot match without a race) and not a privilege boundary, because `--copyback-root` is operator-supplied and anyone who can plant such a link already has write access to it. The per-file *leaf* is outside that gap and MUST stay so: the temp name `.<name>.backfill.<pid>.tmp` is opened `O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW`, so a symlink planted at it is refused and counted `failed` rather than followed out of the root (which would overwrite and widen an arbitrary outside file while still reporting the copy as `copied`), and a regular file already present at this run's own temp name is likewise refused, counted `failed` and unlinked. A temp left by a crashed run under a *different* pid does not collide with this run's temp name: it is neither refused nor swept, and the run reports it nowhere. A destination component that already exists under a name that is not a directory — a dangling symlink is enough, since the `exists()` probe follows it and reports absence — is likewise re-raised and recorded, never written through. Every directory the script creates below `canonical/` MUST be left `0o2775` (shared group plus setgid, so that the node-27 retention account can prune a mirrored cycle), `canonical/` itself MUST be left `0o755` when the script creates it, and every file it promotes there MUST be left group/world readable (`0o644`), each applied with an explicit `chmod`/`fchmod` because `mkdir` and `O_CREAT` alike mask their mode argument with the process umask and `shutil.copyfile` does not carry permissions over, because the compute role writes as one account and node-27 reads the same NFS as another; directories the script did not create and files it did not write — an identical-size destination is skipped — are left alone with the mode they already had. The modes the publisher writes on the same canonical precipitation mirror trees are stated by `openspec/specs/filesystem-permission-determinism/spec.md`.

#### Scenario: Backfill summary
- **WHEN** the script runs against a source root with two sources and N cycles each
- **THEN** it exits 0 and prints a JSON summary listing every cycle with `copied`, `skipped`, and `failed` counts

#### Scenario: Dry run
- **WHEN** `--dry-run` is passed
- **THEN** no file and no directory is created under the copyback root and the summary reports the planned copies

#### Scenario: Failed cycle is signalled by the exit code
- **WHEN** one cycle cannot be mirrored (its source directory is unreadable) while others succeed
- **THEN** the summary is still printed with that cycle's `failed` count non-zero and the process exits 1

#### Scenario: A symlinked tree root is refused, not followed
- **WHEN** `canonical/`, `canonical/<storage_source>/grid/` or `canonical/<storage_source>/<cycle_token>/prcp_rate_or_amount/` is a symlink to a directory outside `--source-root`
- **THEN** the run exits non-zero (2 for `canonical/`, 1 for the other two), the summary reports the refusal with `failed > 0`, and no file from outside `--source-root` exists under `--copyback-root`

#### Scenario: Created directories and promoted files stay readable under a restrictive umask
- **WHEN** the script runs with a process umask of `0o077`
- **THEN** every directory it created under `--copyback-root`, intermediates included, is group/world readable and traversable
- **AND** every file it promoted there is group/world readable (`0o644`), so the reading account can open the products and not merely traverse to them
- **AND** a destination file the script did not write — skipped because its size already matches — keeps the mode it already had

#### Scenario: A partially created directory chain is still readable
- **WHEN** the `mkdir` of the leaf destination directory fails under a process umask of `0o077` after its ancestors have been created
- **THEN** those ancestors are already group/world readable in that same run (a single `mkdir(parents=True)` followed by a trailing `chmod` loop leaves them at the umask, because the loop is never reached)
- **AND** they are still group/world readable after a later clean rerun, which no longer counts them as newly created

#### Scenario: A dangling symlink at a precipitation tree root is refused, not read as "no products"
- **WHEN** `canonical/<storage_source>/<cycle_token>/prcp_rate_or_amount` is a symlink whose target does not exist
- **THEN** that cycle reports `status == "failed"` with the refusal message and the run exits 1 — never `status == "no_precip_products"` with exit 0

#### Scenario: A symlinked discovered directory name is skipped, not followed
- **WHEN** one of the directory names the script discovers by listing — `<storage_source>`, `<cycle_token>` or `<grid_id>` — is a symlink to a directory outside `--source-root`
- **THEN** that name is silently skipped: it appears in no cycle or grid entry of the summary, the run's `failed` total is unchanged, and no file from outside `--source-root` exists under `--copyback-root`

#### Scenario: A symlink planted at the per-file temp name is refused
- **WHEN** `.<name>.backfill.<pid>.tmp` in a destination directory is a symlink to a file outside `--copyback-root`
- **THEN** that file is recorded `failed` and not `copied`, the outside file keeps its bytes and its mode, and no symlink is promoted into the mirror

#### Scenario: Unusable canonical root exits 2 while an absent one exits 0
- **WHEN** `canonical/` under `--source-root` is a regular file or is unreadable
- **THEN** the summary is printed with `root_error` and the process exits 2
- **AND** when `canonical/` is simply absent the run exits 0 with empty `cycles` and `grids`

#### Scenario: Standard library only apart from the named copyback-guard import
- **WHEN** the script's imports are inspected, or it is run as `python -m scripts.canonical_precip_copyback_backfill` in a subprocess
- **THEN** it imports no `services`, no `workers`, and no third-party module, and the only `packages` import is `packages.common.copyback_guard`
- **AND** that module's own transitive import closure is the standard library plus `packages.common.safe_fs`, so the frozen checkout of the compute hosts still needs no environment built
- **AND** it runs to completion
