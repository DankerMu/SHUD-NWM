#!/usr/bin/env bash
set -euo pipefail

# DIAGNOSTIC-ONLY: standalone qhh GFS backend-smoke reproduction entrypoint.
#
# This script is a developer diagnostic / reproduction fallback and is NOT the
# production path. The supported production path is the generic continuous daemon
# (`nhms-pipeline plan-production --continuous` -> services/orchestrator/scheduler.py
# `run_continuous`), which submits through the standalone Slurm gateway and carries
# multi-basin concurrency + cross-cycle warm-start that this script does not. Do not
# wire this into the daemon. Retained only as a manual bring-up/triage/reproduction
# lane and for the static reference test (tests/test_qhh_scripts_static.py).
#
# This chain may only run from a detached diagnostic worktree with its own
# virtualenv; the canonical active checkout (/scratch/frd_muziyao/NWM) must fail
# closed. Run boundary: scripts/diagnostic/qhh/README.md.
# All direct Python snippets/scripts/modules run through this detached worktree's
# exact `"$ROOT_DIR/.venv/bin/python"` interpreter; `uv run nhms-*` / dynamic
# forcing CLIs are reachable only after the detached + exact-interpreter guard.
# Bare `uv run python` / system `python` never launch this chain.

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$ROOT_DIR"

if [[ "$ROOT_DIR" == "/scratch/frd_muziyao/NWM" ]]; then
  printf '[qhh-smoke] BLOCKED: the QHH diagnostic chain cannot run from the canonical active checkout (%s).\n' "$ROOT_DIR" >&2
  printf '[qhh-smoke] Run it from an explicit detached diagnostic worktree via QHH_DIAGNOSTIC_CHECKOUT using\n' >&2
  printf "[qhh-smoke] that worktree's exact venv interpreter. See scripts/diagnostic/qhh/README.md\n" >&2
  printf '[qhh-smoke] for the authoritative run boundary.\n' >&2
  exit 2
fi

PYTHON="$ROOT_DIR/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
  printf '[qhh-smoke] BLOCKED: detached worktree has no exact .venv/bin/python interpreter (%s).\n' "$PYTHON" >&2
  printf '[qhh-smoke] The backend smoke chain refuses to start without its own virtualenv; see scripts/diagnostic/qhh/README.md.\n' >&2
  exit 2
fi

# >>> qhh object-root guard
# Kept byte-identical in scripts/run_qhh_cycle.sh and scripts/run_qhh_backend_smoke.sh;
# tests/test_qhh_object_root_guard.py compares the two copies.
qhh_physical_path() {
  # Print the physical form of $1: its nearest existing ancestor directory, taken
  # with `cd -P` + `pwd -P`, followed by the components that do not exist yet. A
  # relative path is taken from the working directory. Return 1 when the path
  # cannot be verified: a component exists but is not a directory (a regular
  # file, a dangling link, a link to a file), or the not-yet-existing part
  # contains `.` or `..`.
  local path="$1" head rest="" base phys
  [[ -n "$path" ]] || return 1
  [[ "$path" == /* ]] || path="$PWD/$path"
  head="$path"
  while [[ "$head" != "/" && "$head" == */ ]]; do head="${head%/}"; done
  while [[ ! -d "$head" ]]; do
    if [[ -e "$head" || -L "$head" ]]; then
      return 1
    fi
    base="${head##*/}"
    case "$base" in
      . | ..) return 1 ;;
    esac
    rest="/$base$rest"
    head="${head%/*}"
    [[ -n "$head" ]] || head="/"
    while [[ "$head" != "/" && "$head" == */ ]]; do head="${head%/}"; done
  done
  phys="$(cd -P -- "$head" 2>/dev/null && pwd -P)" || return 1
  if [[ "$phys" == "/" && -n "$rest" ]]; then
    phys=""
  fi
  printf '%s\n' "$phys$rest"
}

qhh_require_object_root_below_run_root() {
  # $1 log tag, $2 run root, $3 object-store root (both as the script uses them).
  # Exit 2 unless the object-store root resolves to the run root or below it.
  # The very string of the run root is the run root itself: nothing to verify, and a
  # run root this function cannot resolve behaves as it did before the guard existed.
  [[ "$3" == "$2" ]] && return 0
  local tag="$1" run_shown="$2" object_shown="$3" run_phys="" object_phys="" verified=yes
  if run_phys="$(qhh_physical_path "$2")"; then run_shown="$run_phys"; else verified=no; fi
  if object_phys="$(qhh_physical_path "$3")"; then object_shown="$object_phys"; else verified=no; fi
  if [[ "$verified" == no ]]; then
    printf '%s BLOCKED: cannot verify that the object-store root %s lies at or below the run root %s (a path component exists but is not a directory, or a part that does not exist yet contains . or ..); the object-store root of the QHH diagnostic chain must be its run root or a directory below it.\n' "$tag" "$object_shown" "$run_shown" >&2
    exit 2
  fi
  if [[ "$object_phys" == "$run_phys" || "$run_phys" == "/" || "$object_phys" == "$run_phys"/* ]]; then
    return 0
  fi
  printf '%s BLOCKED: object-store root %s is outside the run root %s; the object-store root of the QHH diagnostic chain must be its run root or a directory below it.\n' "$tag" "$object_shown" "$run_shown" >&2
  exit 2
}
# <<< qhh object-root guard
# >>> qhh database guard
# Kept byte-identical in scripts/run_qhh_cycle.sh and scripts/run_qhh_backend_smoke.sh;
# tests/test_qhh_database_guard.py compares the two copies.
qhh_require_own_database() {
  # $1 log tag, $2 checkout root. Drop the inherited publish roots, then exit 2 unless
  # DATABASE_URL is unset or empty, or a Slurm job carries the driver's
  # QHH_DATABASE_VERIFIED=1, or QHH_ALLOW_FOREIGN_DATABASE=1 is set, or it is, as a string,
  # what "$2/scripts/local_pg.sh url" prints. Neither URL is printed: the helper's
  # URL embeds its password, so its stdout is only compared and its stderr discarded.
  unset NHMS_PUBLISHED_ARTIFACT_ROOT NHMS_OBJECT_STORE_COPYBACK_ROOT NHMS_PUBLISHED_ARTIFACT_URI_PREFIX
  if [[ -z "${DATABASE_URL:-}" ]]; then
    return 0
  fi
  if [[ -n "${SLURM_JOB_ID:-}" && "${QHH_DATABASE_VERIFIED:-}" == "1" ]]; then
    return 0
  fi
  if [[ "${QHH_ALLOW_FOREIGN_DATABASE:-}" == "1" ]]; then
    printf '%s DATABASE_URL was not compared with scripts/local_pg.sh url (QHH_ALLOW_FOREIGN_DATABASE=1)\n' "$1" >&2
    return 0
  fi
  local helper_url
  if helper_url="$("$2/scripts/local_pg.sh" url 2>/dev/null)" && [[ "$DATABASE_URL" == "$helper_url" ]]; then
    return 0
  fi
  printf '%s BLOCKED: DATABASE_URL is not the database this checkout started (scripts/local_pg.sh url); set QHH_ALLOW_FOREIGN_DATABASE=1 to use it deliberately.\n' "$1" >&2
  exit 2
}
# <<< qhh database guard

RUN_ROOT="${QHH_RUN_ROOT:-$ROOT_DIR/.nhms-runs/qhh-smoke}"
OBJECT_ROOT="${OBJECT_STORE_ROOT:-$RUN_ROOT}"
qhh_require_object_root_below_run_root '[qhh-smoke]' "$RUN_ROOT" "$OBJECT_ROOT"
qhh_require_own_database '[qhh-smoke]' "$ROOT_DIR"
OBJECT_PREFIX="${OBJECT_STORE_PREFIX:-s3://nhms}"
BASINS_ROOT="${NHMS_BASINS_ROOT:-data/Basins}"
MODEL_ID="${QHH_MODEL_ID:-basins_qhh_shud}"
PACKAGE_VERSION="${QHH_PACKAGE_VERSION:-v0.0.1-qhh-smoke-lake2}"
AUTH_ACTOR_ID="${QHH_AUTH_ACTOR_ID:-qhh-smoke}"
AUTH_ROLE="${QHH_AUTH_ROLE:-model_admin}"

INVENTORY="$RUN_ROOT/basins-inventory.json"
PACKAGE_MANIFEST="$RUN_ROOT/qhh-package-manifest.json"
IMPORT_REPORT="$RUN_ROOT/qhh-registry-import-report.json"

log() {
  printf '[qhh-smoke] %s\n' "$*"
}

write_json_status() {
  local path="$1"
  local status="$2"
  local reason="$3"
  mkdir -p "$(dirname "$path")"
  "$PYTHON" - "$path" "$status" "$reason" <<'PY'
import json
import sys
from datetime import UTC, datetime

path, status, reason = sys.argv[1:4]
payload = {
    "status": status,
    "reason": reason,
    "recorded_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
}
with open(path, "w", encoding="utf-8") as handle:
    json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
    handle.write("\n")
PY
}

require_database() {
  if [[ -z "${DATABASE_URL:-}" ]]; then
    write_json_status "$RUN_ROOT/db-gate.json" "blocked" "DATABASE_URL is not set."
    log "blocked: DATABASE_URL is not set; registry import and downstream DB-backed stages skipped"
    return 1
  fi

  if ! "$PYTHON" - <<'PY'
import os
import psycopg2

conn = psycopg2.connect(os.environ["DATABASE_URL"], connect_timeout=3)
conn.close()
PY
  then
    write_json_status "$RUN_ROOT/db-gate.json" "blocked" "DATABASE_URL is set but PostgreSQL is not reachable."
    log "blocked: PostgreSQL is not reachable via DATABASE_URL"
    return 1
  fi

  write_json_status "$RUN_ROOT/db-gate.json" "ready" "DATABASE_URL is reachable."
}

require_cycle_time() {
  if [[ -z "${QHH_CYCLE_TIME:-}" ]]; then
    write_json_status "$RUN_ROOT/met-gate.json" "blocked" "QHH_CYCLE_TIME is not set."
    log "blocked: QHH_CYCLE_TIME is not set; met download/canonical/forcing/runtime stages skipped"
    return 1
  fi
}

require_shud() {
  SHUD_EXECUTABLE="${SHUD_EXECUTABLE:-$ROOT_DIR/SHUD/shud}"
  export SHUD_EXECUTABLE
  if [[ ! -x "$SHUD_EXECUTABLE" ]]; then
    write_json_status "$RUN_ROOT/shud-gate.json" "blocked" "SHUD_EXECUTABLE is not executable."
    log "blocked: SHUD_EXECUTABLE is not executable: $SHUD_EXECUTABLE"
    return 1
  fi
  write_json_status "$RUN_ROOT/shud-gate.json" "ready" "SHUD_EXECUTABLE is executable."
}

mkdir -p "$RUN_ROOT" "$OBJECT_ROOT"

export WORKSPACE_ROOT="$RUN_ROOT"
export OBJECT_STORE_ROOT="$OBJECT_ROOT"
export OBJECT_STORE_PREFIX="$OBJECT_PREFIX"
export NHMS_BASINS_ROOT="$BASINS_ROOT"
export QHH_PACKAGE_VERSION="$PACKAGE_VERSION"
export GFS_FORECAST_START_HOUR="${QHH_GFS_FORECAST_START_HOUR:-3}"
export GFS_FORECAST_END_HOUR="${QHH_GFS_FORECAST_END_HOUR:-24}"
export MODEL_OUTPUT_INTERVAL="${QHH_MODEL_OUTPUT_INTERVAL:-180}"
export SHUD_COMMAND_STYLE="${QHH_SHUD_COMMAND_STYLE:-shud_project}"
if [[ -f "$ROOT_DIR/.conda-postgres-runtime/lib/libstdc++.so.6" ]]; then
  export LD_PRELOAD="$ROOT_DIR/.conda-postgres-runtime/lib/libstdc++.so.6${LD_PRELOAD:+:$LD_PRELOAD}"
fi

log "discovering Basins inventory from $BASINS_ROOT"
uv run nhms-model discover-basins \
  --basins-root "$BASINS_ROOT" \
  --output "$INVENTORY" | tee "$RUN_ROOT/discover-basins.stdout.json"

log "publishing qhh package for $MODEL_ID@$PACKAGE_VERSION"
uv run nhms-model publish-basins \
  --inventory "$INVENTORY" \
  --model-id "$MODEL_ID" \
  --version "$PACKAGE_VERSION" \
  --output "$PACKAGE_MANIFEST" | tee "$RUN_ROOT/publish-basins.stdout.json"

if ! require_database; then
  exit 0
fi

if [[ "${QHH_USE_SMOKE_MIGRATIONS:-1}" == "1" ]]; then
  log "applying smoke database migrations without TimescaleDB"
  "$PYTHON" scripts/apply_smoke_migrations.py | tee "$RUN_ROOT/migrate.log"
else
  log "applying production database migrations"
  "$PYTHON" -m packages.common.migrate | tee "$RUN_ROOT/migrate.log"
fi

if [[ "${QHH_RESET_SMOKE_DB:-0}" == "1" ]]; then
  log "resetting qhh smoke database rows for repeatable full-chain runs"
  "$PYTHON" scripts/reset_qhh_smoke_db.py | tee "$RUN_ROOT/reset-qhh-smoke-db.stdout.json"
fi

log "importing qhh registry records"
uv run nhms-model import-basins-registry \
  --inventory "$INVENTORY" \
  --package-manifest "$PACKAGE_MANIFEST" \
  --output "$IMPORT_REPORT" \
  --auth-actor-id "$AUTH_ACTOR_ID" \
  --auth-role "$AUTH_ROLE" | tee "$RUN_ROOT/import-basins-registry.stdout.json"

log "seeding qhh standard forcing stations from qhh.tsd.forc"
"$PYTHON" scripts/seed_qhh_forcing_stations.py | tee "$RUN_ROOT/seed-qhh-forcing-stations.stdout.json"

log "seeding qhh SHUD output river identities"
"$PYTHON" scripts/seed_qhh_shud_output_segments.py | tee "$RUN_ROOT/seed-qhh-shud-output-segments.stdout.json"

if ! require_cycle_time; then
  exit 0
fi

log "downloading GFS cycle $QHH_CYCLE_TIME for forecast hours $GFS_FORECAST_START_HOUR-$GFS_FORECAST_END_HOUR"
uv run nhms-gfs download --source-id gfs --cycle-time "$QHH_CYCLE_TIME" | tee "$RUN_ROOT/gfs-download.stdout.json"

log "converting GFS cycle $QHH_CYCLE_TIME to canonical products"
uv run nhms-canonical convert --source-id gfs --cycle-time "$QHH_CYCLE_TIME" | tee "$RUN_ROOT/canonical-convert.stdout.json"

log "producing forcing for $MODEL_ID from cycle $QHH_CYCLE_TIME"
FORCING_ARGS=(nhms-forcing produce --source-id gfs --cycle-time "$QHH_CYCLE_TIME" --model-id "$MODEL_ID")
if [[ -n "${QHH_MAX_LEAD_HOURS:-}" ]]; then
  FORCING_ARGS+=(--max-lead-hours "$QHH_MAX_LEAD_HOURS")
fi
uv run "${FORCING_ARGS[@]}" | tee "$RUN_ROOT/forcing-produce.stdout.json"

if ! require_shud; then
  exit 0
fi

log "creating qhh SHUD runtime manifest"
export QHH_RUN_ID="${QHH_RUN_ID:-qhh_gfs_${QHH_CYCLE_TIME}_smoke}"
"$PYTHON" scripts/create_qhh_shud_manifest.py | tee "$RUN_ROOT/create-qhh-shud-manifest.stdout.json"
RUN_ID="$("$PYTHON" - "$RUN_ROOT/create-qhh-shud-manifest.stdout.json" <<'PY'
import json
import sys
print(json.loads(open(sys.argv[1], encoding="utf-8").read())["run_id"])
PY
)"
export QHH_RUN_ID="$RUN_ID"
MANIFEST_PATH="$RUN_ROOT/runs/$RUN_ID/input/manifest.json"

log "running SHUD for $RUN_ID using $SHUD_EXECUTABLE"
uv run nhms-shud-runtime execute --manifest "$MANIFEST_PATH" | tee "$RUN_ROOT/shud-runtime.stdout.json"

log "parsing SHUD output for $RUN_ID"
uv run nhms-parse shud-output --run-id "$RUN_ID" | tee "$RUN_ROOT/parse-shud-output.stdout.json"

log "summarizing qhh smoke results"
"$PYTHON" scripts/summarize_qhh_smoke_results.py | tee "$RUN_ROOT/qhh-result-summary.stdout.json"

log "publishing qhh display products for API/frontend consumption"
uv run nhms-orchestrator publish-qdown --cycle-id "gfs_${QHH_CYCLE_TIME}" \
  | tee "$RUN_ROOT/qhh-display-products.stdout.json"

write_json_status "$RUN_ROOT/runtime-gate.json" "ready" "SHUD runtime and output parse completed."
