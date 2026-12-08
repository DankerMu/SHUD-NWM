# The QHH diagnostic chain uses only the database its own helper started

Issue: #3580 (follow-up of #3546). Owner decision 2026-12-08: option A plus clearing the publish roots.

## Why

`scripts/run_qhh_cycle.sh` and `scripts/run_qhh_backend_smoke.sh` — retained diagnostic scripts — use whatever `DATABASE_URL` the environment carries. Pointed at a shared database they apply every migration the worktree has and the database has not, delete rows by model id (`QHH_RESET_SMOKE_DB=1`), seed, and write cycle status rows: a production cycle can be set back to `downloading` / `raw_complete`. No shared object store is needed for that. The Slurm lane of `scripts/run_qhh_continuous.py` structurally requires a non-loopback database, and its refusal text recommends "a cluster-reachable production PostgreSQL endpoint". The scripts also inherit `NHMS_PUBLISHED_ARTIFACT_ROOT`, `NHMS_OBJECT_STORE_COPYBACK_ROOT` and `NHMS_PUBLISHED_ARTIFACT_URI_PREFIX`, which make the publisher write outside the run root.

## What changes

1. **One more guard block in both scripts**, between `# >>> qhh database guard` and `# <<< qhh database guard`, byte-identical in the two files (they source nothing), called once right after the object-root guard's call — before the first `mkdir` of a root and before the first `uv run`. The block is bash; the only program it runs is `scripts/local_pg.sh url` of the same checkout.
2. **The rule**, in this order, for the `DATABASE_URL` the script was started with:
   1. First statement of the guard, on every path: `unset NHMS_PUBLISHED_ARTIFACT_ROOT NHMS_OBJECT_STORE_COPYBACK_ROOT NHMS_PUBLISHED_ARTIFACT_URI_PREFIX` (rule 3).
   2. `DATABASE_URL` unset or empty → nothing more is checked, nothing is printed. The cycle script goes on to start its helper and take the helper's URL (the helper's by construction); the smoke script keeps its "blocked database gate, exit 0" path.
   3. Inside a Slurm job (`SLURM_JOB_ID` non-empty) with `QHH_DATABASE_VERIFIED` exactly `1` → accepted silently: the driver made the comparison on the submit host (rule 4). A compute node cannot make it: the helper's `url` checks a local process, and the job does not have the helper's settings.
   4. `QHH_ALLOW_FOREIGN_DATABASE` exactly `1` → accepted without calling the helper, with one line on stderr: `<tag> DATABASE_URL was not compared with scripts/local_pg.sh url (QHH_ALLOW_FOREIGN_DATABASE=1)`. Any other value of that variable does not count.
   5. Otherwise the helper is asked: `"<root>/scripts/local_pg.sh" url`, stderr discarded, inside an `if` (the scripts run under `set -euo pipefail`; a failing helper must end in the BLOCKED line, not in a bare exit 1). The comparison is string equality between `DATABASE_URL` and the helper's whole standard output minus its trailing newlines (what `$(…)` keeps). Equal → accepted silently. A helper that is missing, not executable, exits non-zero, prints nothing, prints a second line or a trailing space → mismatch.
   6. Mismatch → **refusal:** one line on stderr, `<tag> BLOCKED: DATABASE_URL is not the database this checkout started (scripts/local_pg.sh url); set QHH_ALLOW_FOREIGN_DATABASE=1 to use it deliberately.`, exit 2 (the code of the scripts' other boundary guards). Nothing has been created and no interpreter has been called at that point.
   - The helper prints a URL only while its own instance is running on its configured address and port (#3438); its remote mode (`QHH_LOCAL_PG_ALLOW_REMOTE=1`) is the helper's own instance too. The script's environment must carry the helper's settings as they were for `start` (`PGPORT`, `PGLISTEN`, `PGDATA`, `APP_*`), or the helper prints a different URL or none.
   - **Neither URL is ever printed** — the helper's URL embeds its password. Not in the refusal, not in the accept line; the helper's own stderr is discarded. The scripts never turn on xtrace; under an operator's `bash -x` the URL is printed today already (out of scope).
3. **The publish roots:** the three variables are removed as the guard's first statement, so that neither the helper nor any `uv` or interpreter call the script makes can read them. With the roots unset the publisher writes only the object store (which #3546 keeps below the run root). The prefix goes too: alone it would only label URIs for a root that is no longer written. This matters for runs by hand and for the driver's local executor; a job submitted by the driver never received them (it gets only the names on the driver's explicit list).
4. **`scripts/run_qhh_continuous.py`, Slurm lane preflight** (the existing loopback / missing / invalid-scheme refusals stay and run first, also when the opt-in is set — the opt-in skips only the comparison; `--dry-run` stays as it is: no helper call):
   - same order as the scripts: `QHH_ALLOW_FOREIGN_DATABASE=1` → accepted without calling the helper; else the driver runs `scripts/local_pg.sh url` once on the submit host (its own environment, output captured, never logged) and compares the raw `DATABASE_URL` with the output minus trailing newlines; a helper that cannot be run or exits non-zero is a mismatch; mismatch → refused before anything is submitted.
   - the preflight returns the extra job exports and `main` passes them down; `_submit_slurm_cycle` merges them after `_slurm_exports`, which stays unchanged. Comparison held → `QHH_DATABASE_VERIFIED=1` is written into the job's environment by the driver itself. Opt-in → nothing extra: `QHH_ALLOW_FOREIGN_DATABASE` joins `SLURM_EXPLICIT_ENV_NAMES` and reaches the job like the other inherited names, where rule 2.4 prints its line into the job's log.
   - `QHH_DATABASE_VERIFIED` never joins `SLURM_EXPLICIT_ENV_NAMES`: a value in the operator's shell must not reach a job, and the driver removes it from the environment of the local executor's child as well.
   - the refusal text no longer recommends a production endpoint; it names the helper's remote mode and the opt-in, and contains no URL. The invalid-scheme refusal stops echoing the URL.
5. **Docs:** `scripts/diagnostic/qhh/README.md` (Run Boundary sentence; the Slurm recipe says where its database comes from; the marker is not a security boundary), `docs/runbooks/tier-node27-timeseries-storage.md` (the row that cites these scripts by line and says an ambient `DATABASE_URL` is used as it is).

## Must preserve

- `DATABASE_URL` unset: both scripts behave exactly as today (cycle: helper started when `QHH_AUTO_START_PG=1`; smoke: `db-gate.json` blocked, exit 0).
- The object-root guard block and its tests' pins (position, purity, byte-identity); the other boundary guards and their order; `prepare_database_url` / `require_database`; `scripts/local_pg.sh`.
- The Slurm lane still refuses a loopback or missing URL.
- The driver never writes `DATABASE_URL` into the job's env file (it is passed by name, as today).

## Consequences and residuals to state in the PR

- Lost use: handing the chain "a cluster-reachable database" without saying so. It now takes `QHH_ALLOW_FOREIGN_DATABASE=1`. No code depends on the silent form; an operator's habit might.
- String equality fails closed: the same database spelled differently (`postgres://`, an added query string, an encoded password) is refused.
- `QHH_DATABASE_VERIFIED=1` can be set by hand inside a Slurm job: it is a routing aid between the driver and its job, not a security boundary. So can the opt-in — that is what it is for.
- `scripts/run_qhh_cycle.sbatch` submitted by hand (not through the driver) inherits the whole shell and has no marker: the comparison on the compute node fails, so that path needs the opt-in.
- With the opt-in set, the helper's own URL is accepted through the opt-in too (the line says "not compared"): one rule order for scripts and driver, and no helper call on a compute node.
- The guard does not judge WHICH foreign database is used once opted in; the production postmaster is not specially refused (option B was not chosen). The README says what the chain does to a database.
- Not covered: the adapter state machine letting an outside download pass move a cycle back (out of scope in the issue); `QHH_RUN_ROOT` placement.
- Diagnostic scripts are not part of any production unit: nothing to deploy.

## Out of scope

`scripts/local_pg.sh`; `workers/data_adapters/**`; `packages/common/**`; `scripts/reset_qhh_smoke_db.py`; the migration runners.

## Triage

Fixture level: compact. Risk packs: Boundary / fail-closed; Secrets (the URL embeds a password: no output path may carry it); Legacy compatibility (existing recipes and tests that pass a URL). Not selected: Data correctness, Concurrency, Public API.
Suggested fixture level: compact. Minimal mergeable slice: atomic (scripts, driver and the tests that run the scripts with a URL change together).
