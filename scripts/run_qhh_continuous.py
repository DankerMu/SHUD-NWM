"""DIAGNOSTIC-ONLY: standalone qhh continuous full-chain runner.

This script is a developer diagnostic / bring-up fallback and is NOT the production
path. The supported production path is the generic continuous daemon
(``nhms-pipeline plan-production --continuous`` -> ``services/orchestrator/scheduler.py``
``run_continuous``), which submits through the standalone Slurm gateway and carries
multi-basin concurrency + durable two-phase reservation + cross-cycle warm-start that
this script does not. Do not wire this into the daemon; full retirement is tracked under
M24 §5 / #293. Retained only as a manual bring-up/triage lane and for the static
reference test (``tests/test_qhh_scripts_static.py``).

This chain must run from a detached diagnostic worktree with its own virtualenv,
never from the canonical active checkout (``/scratch/frd_muziyao/NWM``) — see
``scripts/diagnostic/qhh/README.md`` for the authoritative boundary.

Smoke (manual debugging) — run a single pass and exit from an explicit detached
diagnostic root:

    export QHH_DIAGNOSTIC_CHECKOUT=/path/to/detached/qhh-diagnostic-worktree
    "$QHH_DIAGNOSTIC_CHECKOUT/.venv/bin/python" \
      "$QHH_DIAGNOSTIC_CHECKOUT/scripts/run_qhh_continuous.py" --once --executor slurm

The interpreter must be the detached root's exact ``.venv/bin/python``; the chain is
BLOCKED if the checkout is the canonical active root, and fails closed if that exact
interpreter does not exist. Bare ``uv run`` never launches this chain.

Minimal PASS condition: process exits 0 and the printed pass summary contains no failed
candidate (``run_pass`` -> ``_has_failed`` is false), i.e. each discovered cycle reaches
the terminal ``parsed``/``published`` status. Current invocation authority is
``scripts/diagnostic/qhh/README.md`` (Run Boundary).
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from packages.common import status_vocab as _vocab
from packages.common.contracts.time_normalization import format_iso_utc, utc_now
from packages.common.safe_fs import SafeFilesystemError, ensure_directory_no_follow
from packages.common.source_identity import normalize_source_id

ROOT = Path(__file__).resolve().parents[1]
# Canonical active checkout of the compute hosts. The diagnostic chain may only run from a
# detached diagnostic worktree with its own virtualenv; this root must fail closed.
CANONICAL_ACTIVE_ROOT = Path("/scratch/frd_muziyao/NWM").resolve()
DETACHED_CHECKOUT_ENV_NAME = "QHH_DIAGNOSTIC_CHECKOUT"
# The checkout's own database helper; the Slurm lane compares DATABASE_URL with its `url`.
LOCAL_PG_HELPER = ROOT / "scripts" / "local_pg.sh"
FOREIGN_DATABASE_OPT_IN_NAME = "QHH_ALLOW_FOREIGN_DATABASE"
# Written into a job's environment by the driver itself, only after the comparison held;
# never inherited (not in SLURM_EXPLICIT_ENV_NAMES, removed from the local child).
DATABASE_VERIFIED_MARKER_NAME = "QHH_DATABASE_VERIFIED"
DEFAULT_RUN_ROOT = ROOT / ".nhms-runs" / "qhh-continuous"
MODEL_ID = "basins_qhh_shud"
TERMINAL_SUCCESS = {"parsed", "published", "already_done"}
KNOWN_RETRYABLE_DOWNLOAD_STATE = {"probe_failed", "rate_limited", "unavailable"}
RETRYABLE_STATE = {"failed", *KNOWN_RETRYABLE_DOWNLOAD_STATE}
ACTIVE_STATE = {"submitted", "running"}
SLURM_TERMINAL_SUCCESS = set(_vocab.SLURM_TERMINAL_SUCCESS)
SLURM_TERMINAL_FAILURE = set(_vocab.SLURM_TERMINAL_FAILURE)
SLURM_ACCOUNTING_UNKNOWN = "UNKNOWN_ACCOUNTING_UNAVAILABLE"
SLURM_WAIT_TIMEOUT = "UNKNOWN_WAIT_TIMEOUT"
SLURM_UNKNOWN_ACTIVE = {SLURM_ACCOUNTING_UNKNOWN, SLURM_WAIT_TIMEOUT}
DEFAULT_SLURM_WAIT_TIMEOUT_SECONDS = 12 * 60 * 60
DEFAULT_SLURM_SQUEUE_POLL_SECONDS = 30
DEFAULT_SLURM_ACCOUNTING_TIMEOUT_SECONDS = 300
DEFAULT_SLURM_ACCOUNTING_POLL_SECONDS = 10
SLURM_EXPORT_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SLURM_JOB_ID_RE = re.compile(r"^\d+$")
PRIVATE_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
PRIVATE_FILE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
SLURM_EXPLICIT_ENV_NAMES = {
    "FORCING_MIN_LEAD_HOURS",
    "GFS_FORECAST_END_HOUR",
    "GFS_FORECAST_RESOLUTION_SEGMENTS",
    "GFS_FORECAST_START_HOUR",
    "IFS_FORECAST_END_HOUR",
    "IFS_FORECAST_RESOLUTION_SEGMENTS",
    "IFS_FORECAST_START_HOUR",
    "NHMS_BASINS_ROOT",
    "OBJECT_STORE_PREFIX",
    "OBJECT_STORE_ROOT",
    "PATH",
    "QHH_ALLOW_FOREIGN_DATABASE",
    "QHH_AUTH_ACTOR_ID",
    "QHH_AUTH_ROLE",
    "QHH_ECCODES_RUNTIME",
    "QHH_FORCE_UPSTREAM",
    "QHH_FORCING_MIN_LEAD_HOURS",
    "QHH_GFS_FORECAST_END_HOUR",
    "QHH_GFS_FORECAST_RESOLUTION_SEGMENTS",
    "QHH_GFS_FORECAST_START_HOUR",
    "QHH_IFS_FORECAST_END_HOUR",
    "QHH_IFS_FORECAST_RESOLUTION_SEGMENTS",
    "QHH_IFS_FORECAST_START_HOUR",
    "QHH_MAX_LEAD_HOURS",
    "QHH_MODEL_ID",
    "QHH_MODEL_OUTPUT_INTERVAL",
    "QHH_PACKAGE_VERSION",
    "QHH_PROJECT_NAME",
    "QHH_SHUD_COMMAND_STYLE",
    "QHH_SHUD_THREADS",
    "QHH_SKIP_COMPLETED",
    "QHH_USE_SMOKE_MIGRATIONS",
    "SHUD_EXECUTABLE",
}


@dataclass(frozen=True)
class CandidateCycle:
    source_id: str
    cycle_time: datetime

    @property
    def token(self) -> str:
        return self.cycle_time.strftime("%Y%m%d%H")

    @property
    def source_segment(self) -> str:
        return self.source_id.lower()

    @property
    def run_id(self) -> str:
        return f"fcst_{self.source_segment}_{self.token}_{MODEL_ID}"


def _require_detached_diagnostic_checkout(root: Path = ROOT) -> None:
    """Fail closed unless the chain runs from a detached diagnostic worktree.

    The canonical active checkout of the compute hosts must never execute the QHH diagnostic
    chain (its shared ``.venv`` is owned by the online services). Only a detached
    diagnostic worktree with its own virtualenv may run it.
    """
    resolved = Path(root).expanduser().resolve()
    if resolved == CANONICAL_ACTIVE_ROOT:
        raise SystemExit(
            "BLOCKED: the QHH diagnostic chain cannot run from the canonical active checkout "
            f"({resolved}). Run it from an explicit detached diagnostic worktree via "
            f"{DETACHED_CHECKOUT_ENV_NAME} using that worktree's exact .venv/bin/python "
            "interpreter. See scripts/diagnostic/qhh/README.md for the authoritative run boundary."
        )


def main(argv: list[str] | None = None) -> int:
    _require_detached_diagnostic_checkout()
    parser = argparse.ArgumentParser(description="Run qhh full chain continuously for GFS and IFS cycles.")
    parser.add_argument("--once", action="store_true", default=_env_bool("QHH_CONTINUOUS_ONCE", True))
    parser.add_argument("--dry-run", action="store_true", default=_env_bool("QHH_CONTINUOUS_DRY_RUN", False))
    parser.add_argument("--sources", default=os.getenv("QHH_CONTINUOUS_SOURCES", "gfs,IFS"))
    parser.add_argument("--lookback-hours", type=int, default=int(os.getenv("QHH_CONTINUOUS_LOOKBACK_HOURS", "48")))
    parser.add_argument(
        "--max-cycles-per-source",
        type=int,
        default=int(os.getenv("QHH_CONTINUOUS_MAX_CYCLES_PER_SOURCE", "2")),
    )
    parser.add_argument("--cycle-lag-hours", type=int, default=int(os.getenv("QHH_CONTINUOUS_CYCLE_LAG_HOURS", "6")))
    parser.add_argument("--poll-seconds", type=int, default=int(os.getenv("QHH_CONTINUOUS_POLL_SECONDS", "1800")))
    parser.add_argument("--run-root", default=os.getenv("QHH_RUN_ROOT", str(DEFAULT_RUN_ROOT)))
    parser.add_argument("--executor", choices=("local", "slurm"), default=os.getenv("QHH_CONTINUOUS_EXECUTOR", "local"))
    parser.add_argument("--slurm-partition", default=os.getenv("QHH_SLURM_PARTITION", "CPU"))
    parser.add_argument("--slurm-cpus", type=int, default=int(os.getenv("QHH_SLURM_CPUS", "8")))
    parser.add_argument("--slurm-mem", default=os.getenv("QHH_SLURM_MEM", "128G"))
    parser.add_argument("--slurm-time", default=os.getenv("QHH_SLURM_TIME", "08:00:00"))
    parser.add_argument("--slurm-wait", action="store_true", default=_env_bool("QHH_SLURM_WAIT", True))
    parser.add_argument(
        "--slurm-wait-timeout-seconds",
        type=int,
        default=int(os.getenv("QHH_SLURM_WAIT_TIMEOUT_SECONDS", str(DEFAULT_SLURM_WAIT_TIMEOUT_SECONDS))),
    )
    parser.add_argument(
        "--slurm-accounting-timeout-seconds",
        type=int,
        default=int(os.getenv("QHH_SLURM_ACCOUNTING_TIMEOUT_SECONDS", str(DEFAULT_SLURM_ACCOUNTING_TIMEOUT_SECONDS))),
    )
    args = parser.parse_args(argv)

    job_exports: dict[str, str] = {}
    if args.executor == "slurm" and not args.dry_run:
        job_exports = _require_slurm_reachable_database()

    run_root = Path(args.run_root).expanduser().resolve()
    run_root.mkdir(parents=True, exist_ok=True)
    state_root = run_root / "state"
    state_root.mkdir(parents=True, exist_ok=True)

    with _exclusive_lock(state_root / "qhh-continuous.lock"):
        while True:
            summary = run_pass(args=args, run_root=run_root, state_root=state_root, job_exports=job_exports)
            print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
            if args.once:
                return 0 if not _has_failed(summary) else 1
            time.sleep(max(args.poll_seconds, 60))


def run_pass(
    *,
    args: argparse.Namespace,
    run_root: Path,
    state_root: Path,
    job_exports: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    sources = [normalize_source_id(item.strip()) for item in args.sources.split(",") if item.strip()]
    candidates = _candidate_cycles(
        sources=sources,
        lookback_hours=args.lookback_hours,
        max_cycles_per_source=args.max_cycles_per_source,
        cycle_lag_hours=args.cycle_lag_hours,
    )
    pass_started_at = format_iso_utc(utc_now())
    results: list[dict[str, Any]] = []
    for candidate in candidates:
        state_file = _state_file(state_root, candidate)
        current_state = _read_json(state_file)
        skip_reason = _skip_reason(candidate, current_state, executor=args.executor)
        if skip_reason is not None:
            result = {
                "source_id": candidate.source_id,
                "cycle_time": candidate.token,
                "run_id": candidate.run_id,
                "status": current_state.get("status", "already_done"),
                "reason": skip_reason,
            }
            if current_state.get("slurm_job_id"):
                result["slurm_job_id"] = current_state["slurm_job_id"]
            results.append(result)
            continue
        if args.dry_run:
            result = {
                "source_id": candidate.source_id,
                "cycle_time": candidate.token,
                "run_id": candidate.run_id,
                "status": "planned",
                "reason": "dry run",
            }
            results.append(result)
            continue
        if args.executor == "slurm":
            result = _submit_slurm_cycle(
                candidate, run_root=run_root, state_file=state_file, args=args, job_exports=job_exports
            )
        else:
            result = _run_cycle(candidate, run_root=run_root, state_file=state_file)
        results.append(result)

    summary = {
        "status": "completed_with_failures" if any(item["status"] == "failed" for item in results) else "completed",
        "pass_started_at": pass_started_at,
        "pass_finished_at": format_iso_utc(utc_now()),
        "run_root": str(run_root),
        "candidate_count": len(candidates),
        "results": results,
    }
    (state_root / "qhh-continuous-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return summary


def _candidate_cycles(
    *,
    sources: list[str],
    lookback_hours: int,
    max_cycles_per_source: int,
    cycle_lag_hours: int,
) -> list[CandidateCycle]:
    latest = datetime.now(UTC) - timedelta(hours=max(cycle_lag_hours, 0))
    earliest = latest - timedelta(hours=max(lookback_hours, 0))
    cycles: list[CandidateCycle] = []
    cycle_hours = (0, 6, 12, 18)
    for source_id in sources:
        source_cycles: list[CandidateCycle] = []
        cursor = datetime(latest.year, latest.month, latest.day, tzinfo=UTC)
        while cursor >= earliest - timedelta(days=1):
            for hour in cycle_hours:
                cycle_time = cursor.replace(hour=hour)
                if earliest <= cycle_time <= latest:
                    source_cycles.append(CandidateCycle(source_id=source_id, cycle_time=cycle_time))
            cursor -= timedelta(days=1)
        source_cycles.sort(key=lambda item: item.cycle_time, reverse=True)
        cycles.extend(source_cycles[: max(max_cycles_per_source, 1)])
    return cycles


def _run_cycle(candidate: CandidateCycle, *, run_root: Path, state_file: Path) -> dict[str, Any]:
    _write_state(
        state_file,
        {
            "status": "running",
            "source_id": candidate.source_id,
            "cycle_time": candidate.token,
            "run_id": candidate.run_id,
            "started_at": format_iso_utc(utc_now()),
        },
    )
    env = os.environ.copy()
    env.pop(DATABASE_VERIFIED_MARKER_NAME, None)
    env.update(
        {
            "QHH_RUN_ROOT": str(run_root),
            "QHH_SOURCE_ID": candidate.source_id,
            "QHH_CYCLE_TIME": candidate.token,
            "QHH_RUN_ID": candidate.run_id,
            "QHH_SKIP_COMPLETED": env.get("QHH_SKIP_COMPLETED", "1"),
        }
    )
    command = [str(ROOT / "scripts" / "run_qhh_cycle.sh")]
    started = time.monotonic()
    completed = subprocess.run(command, cwd=ROOT, env=env, check=False)
    elapsed_seconds = round(time.monotonic() - started, 3)
    state = _read_json(state_file)
    if completed.returncode == 0:
        status = str(state.get("status") or "completed")
        result = {
            "source_id": candidate.source_id,
            "cycle_time": candidate.token,
            "run_id": candidate.run_id,
            "status": status,
            "returncode": completed.returncode,
            "elapsed_seconds": elapsed_seconds,
        }
        if not state:
            _write_state(state_file, {**result, "finished_at": format_iso_utc(utc_now())})
        return result

    typed_state = _known_retryable_download_state(candidate, state)
    if typed_state is not None:
        result = {
            "source_id": candidate.source_id,
            "cycle_time": candidate.token,
            "run_id": candidate.run_id,
            "status": typed_state["status"],
            "returncode": completed.returncode,
            "elapsed_seconds": elapsed_seconds,
        }
        for key in ("reason", "classifier", "retryable"):
            if key in typed_state:
                result[key] = typed_state[key]
        _write_state(state_file, {**state, **result, "finished_at": format_iso_utc(utc_now())})
        return result

    result = {
        "source_id": candidate.source_id,
        "cycle_time": candidate.token,
        "run_id": candidate.run_id,
        "status": "failed",
        "returncode": completed.returncode,
        "elapsed_seconds": elapsed_seconds,
    }
    _write_state(state_file, {**result, "finished_at": format_iso_utc(utc_now())})
    return result


def _known_retryable_download_state(candidate: CandidateCycle, state: Mapping[str, Any]) -> dict[str, Any] | None:
    status = str(state.get("status") or "")
    if status not in KNOWN_RETRYABLE_DOWNLOAD_STATE:
        return None
    if state.get("source_id") != candidate.source_id or state.get("cycle_time") != candidate.token:
        return None
    retryable = state.get("retryable")
    if isinstance(retryable, str) and retryable.strip().lower() in {"0", "false", "no", "off"}:
        return None
    return dict(state)


def _submit_slurm_cycle(
    candidate: CandidateCycle,
    *,
    run_root: Path,
    state_file: Path,
    args: argparse.Namespace,
    job_exports: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    slurm_root = run_root / "slurm-logs" / candidate.source_segment / candidate.token
    _ensure_private_slurm_log_dir(slurm_root, run_root=run_root)
    env_exports = {**_slurm_exports(candidate, run_root), **(job_exports or {})}
    env_file = _write_slurm_env_file(slurm_root / "qhh-cycle.env", env_exports)
    inherited_submit_names = ("DATABASE_URL",) if os.environ.get("DATABASE_URL") else ()
    command = [
        "sbatch",
        "--parsable",
        "--partition",
        str(args.slurm_partition),
        "--cpus-per-task",
        str(args.slurm_cpus),
        "--mem",
        str(args.slurm_mem),
        "--time",
        str(args.slurm_time),
        "--job-name",
        f"qhh_{candidate.source_segment}_{candidate.token}",
        "--output",
        str(slurm_root / "%j.out"),
        "--error",
        str(slurm_root / "%j.err"),
        "--export",
        _format_slurm_export({"QHH_SLURM_ENV_FILE": str(env_file)}, inherit_names=inherited_submit_names),
        str(ROOT / "scripts" / "run_qhh_cycle.sbatch"),
    ]
    started = time.monotonic()
    submitted = subprocess.run(command, cwd=ROOT, check=False, capture_output=True, text=True)
    if submitted.returncode != 0:
        result = {
            "source_id": candidate.source_id,
            "cycle_time": candidate.token,
            "run_id": candidate.run_id,
            "status": "failed",
            "reason": "sbatch submission failed",
            "returncode": submitted.returncode,
            "stderr": submitted.stderr.strip(),
        }
        _write_state(state_file, {**result, "finished_at": format_iso_utc(utc_now())})
        return result

    try:
        job_id = _parse_sbatch_job_id(submitted.stdout)
    except RuntimeError as error:
        result = {
            "source_id": candidate.source_id,
            "cycle_time": candidate.token,
            "run_id": candidate.run_id,
            "status": "failed",
            "reason": "invalid sbatch job id",
            "returncode": submitted.returncode,
            "stdout": submitted.stdout.strip(),
            "stderr": submitted.stderr.strip(),
            "error": str(error),
        }
        _write_state(state_file, {**result, "finished_at": format_iso_utc(utc_now())})
        return result

    _write_state(
        state_file,
        {
            "status": "submitted",
            "source_id": candidate.source_id,
            "cycle_time": candidate.token,
            "run_id": candidate.run_id,
            "slurm_job_id": job_id,
            "submitted_at": format_iso_utc(utc_now()),
            "slurm_log_dir": str(slurm_root),
        },
    )
    if not args.slurm_wait:
        return {
            "source_id": candidate.source_id,
            "cycle_time": candidate.token,
            "run_id": candidate.run_id,
            "status": "submitted",
            "slurm_job_id": job_id,
        }

    status = _wait_for_slurm_job(
        job_id,
        wait_timeout_seconds=args.slurm_wait_timeout_seconds,
        accounting_timeout_seconds=args.slurm_accounting_timeout_seconds,
    )
    elapsed_seconds = round(time.monotonic() - started, 3)
    state = _read_json(state_file)
    if status == "COMPLETED":
        result_status = str(state.get("status") or "completed")
        return {
            "source_id": candidate.source_id,
            "cycle_time": candidate.token,
            "run_id": candidate.run_id,
            "status": result_status,
            "slurm_status": status,
            "slurm_job_id": job_id,
            "elapsed_seconds": elapsed_seconds,
        }
    if _slurm_status_is_unknown_active(status):
        result = {
            "source_id": candidate.source_id,
            "cycle_time": candidate.token,
            "run_id": candidate.run_id,
            "status": "submitted",
            "slurm_status": status,
            "slurm_job_id": job_id,
            "elapsed_seconds": elapsed_seconds,
            "reason": f"slurm status {status} is nonterminal or unknown",
        }
        _write_state(state_file, {**state, **result, "last_checked_at": format_iso_utc(utc_now())})
        return result
    result = {
        "source_id": candidate.source_id,
        "cycle_time": candidate.token,
        "run_id": candidate.run_id,
        "status": "failed",
        "slurm_status": status,
        "slurm_job_id": job_id,
        "elapsed_seconds": elapsed_seconds,
    }
    _write_state(state_file, {**result, "finished_at": format_iso_utc(utc_now())})
    return result


def _slurm_exports(candidate: CandidateCycle, run_root: Path) -> dict[str, str]:
    inherited = {
        key: value
        for key, value in os.environ.items()
        if _slurm_env_allowed(key)
        and not _slurm_env_sensitive(key)
        and _slurm_export_value_allowed(value)
    }
    inherited.update(
        {
            "QHH_REPO_ROOT": str(ROOT),
            "QHH_RUN_ROOT": str(run_root),
            "WORKSPACE_ROOT": str(run_root),
            "OBJECT_STORE_ROOT": os.getenv("OBJECT_STORE_ROOT", str(run_root)),
            "OBJECT_STORE_PREFIX": os.getenv("OBJECT_STORE_PREFIX", "s3://nhms"),
            "QHH_SOURCE_ID": candidate.source_id,
            "QHH_CYCLE_TIME": candidate.token,
            "QHH_RUN_ID": candidate.run_id,
            "QHH_AUTO_START_PG": "0",
            "PATH": os.environ.get("PATH", ""),
        }
    )
    return {key: value for key, value in inherited.items() if value != ""}


def _format_slurm_export(values: Mapping[str, str], *, inherit_names: tuple[str, ...] = ()) -> str:
    assignments: list[str] = []
    for key, value in values.items():
        if SLURM_EXPORT_NAME_RE.fullmatch(key) is None:
            raise RuntimeError(f"Invalid Slurm export variable name: {key!r}")
        if not _slurm_export_value_allowed(value):
            raise RuntimeError(f"Invalid Slurm export value for {key}: value contains a comma or newline.")
        assignments.append(f"{key}={value}")
    for key in inherit_names:
        if SLURM_EXPORT_NAME_RE.fullmatch(key) is None:
            raise RuntimeError(f"Invalid Slurm inherited export variable name: {key!r}")
        assignments.append(key)
    return ",".join(assignments)


def _parse_sbatch_job_id(stdout: str) -> str:
    job_ids: list[str] = []
    for line in stdout.splitlines():
        candidate = line.strip().split(";", 1)[0].strip()
        if SLURM_JOB_ID_RE.fullmatch(candidate):
            job_ids.append(candidate)
    if len(job_ids) == 1:
        return job_ids[0]
    raise RuntimeError(f"sbatch did not return exactly one numeric job id: {stdout.strip()!r}")


def _write_slurm_env_file(path: Path, values: Mapping[str, str]) -> Path:
    _ensure_private_directory(path.parent)
    lines = [f"export {key}={shlex.quote(value)}" for key, value in sorted(values.items())]
    content = ("\n".join(lines) + "\n").encode("utf-8")
    parent_fd = _open_private_directory(path.parent)
    temp_name = f".{path.name}.{uuid.uuid4().hex}.tmp"
    file_fd: int | None = None
    try:
        _reject_existing_symlink(parent_fd, path.name, path)
        file_fd = os.open(temp_name, PRIVATE_FILE_FLAGS, 0o600, dir_fd=parent_fd)
        os.fchmod(file_fd, 0o600)
        view = memoryview(content)
        while view:
            written = os.write(file_fd, view)
            view = view[written:]
        os.fsync(file_fd)
        os.close(file_fd)
        file_fd = None
        _reject_existing_symlink(parent_fd, path.name, path)
        os.replace(temp_name, path.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        try:
            os.fsync(parent_fd)
        except OSError:
            pass
    except OSError as error:
        if file_fd is not None:
            os.close(file_fd)
        try:
            os.unlink(temp_name, dir_fd=parent_fd)
        except FileNotFoundError:
            pass
        raise RuntimeError(f"Failed to write private Slurm env file {path}: {error}") from error
    finally:
        os.close(parent_fd)
    return path


def _ensure_private_slurm_log_dir(slurm_root: Path, *, run_root: Path) -> None:
    slurm_logs_root = run_root / "slurm-logs"
    relative = slurm_root.relative_to(slurm_logs_root)
    current = slurm_logs_root
    _ensure_private_directory(current)
    for part in relative.parts:
        current = current / part
        _ensure_private_directory(current)


def _ensure_private_directory(path: Path) -> None:
    try:
        ensure_directory_no_follow(path)
    except SafeFilesystemError as error:
        raise RuntimeError(f"Slurm credential directory is unsafe: {path}: {error}") from error
    fd = _open_private_directory(path)
    try:
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)


def _open_private_directory(path: Path) -> int:
    try:
        fd = os.open(path, PRIVATE_DIR_FLAGS)
    except OSError as error:
        raise RuntimeError(f"Slurm credential directory is unsafe: {path}: {error}") from error
    try:
        opened = os.fstat(fd)
        if not stat.S_ISDIR(opened.st_mode):
            raise RuntimeError(f"Slurm credential directory is not a directory: {path}")
        return fd
    except Exception:
        os.close(fd)
        raise


def _reject_existing_symlink(parent_fd: int, name: str, path: Path) -> None:
    try:
        existing = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(existing.st_mode):
        raise RuntimeError(f"Refusing to write Slurm env file through symlink: {path}")


def _wait_for_slurm_job(
    job_id: str,
    *,
    wait_timeout_seconds: int = DEFAULT_SLURM_WAIT_TIMEOUT_SECONDS,
    accounting_timeout_seconds: int = DEFAULT_SLURM_ACCOUNTING_TIMEOUT_SECONDS,
    squeue_poll_seconds: int = DEFAULT_SLURM_SQUEUE_POLL_SECONDS,
    accounting_poll_seconds: int = DEFAULT_SLURM_ACCOUNTING_POLL_SECONDS,
) -> str:
    wait_deadline = time.monotonic() + max(wait_timeout_seconds, 1)
    accounting_deadline: float | None = None
    last_active_status: str | None = None
    signals = (signal.SIGINT, signal.SIGTERM)
    previous_handlers = {signum: signal.getsignal(signum) for signum in signals}

    def cancel_and_raise(signum: int, _frame: Any) -> None:
        _cancel_slurm_job(job_id)
        raise SystemExit(f"cancelled by signal {signum}; requested scancel for Slurm job {job_id}")

    for signum in signals:
        signal.signal(signum, cancel_and_raise)
    try:
        while time.monotonic() < wait_deadline:
            running = subprocess.run(
                ["squeue", "-h", "-j", job_id, "-o", "%T"],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
            )
            squeue_states = _parse_slurm_states(running.stdout)
            if running.returncode == 0 and squeue_states:
                squeue_status = _classify_slurm_states(squeue_states)
                if not _slurm_status_is_unknown_active(squeue_status):
                    return squeue_status
                last_active_status = squeue_status
                time.sleep(min(max(squeue_poll_seconds, 1), max(wait_deadline - time.monotonic(), 0.0)))
                continue
            accounting = subprocess.run(
                ["sacct", "-n", "-P", "-j", job_id, "-o", "State"],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
            )
            if accounting.returncode != 0:
                return SLURM_ACCOUNTING_UNKNOWN
            states = _parse_slurm_states(accounting.stdout)
            if states:
                return _classify_slurm_states(states)
            if accounting_deadline is None:
                accounting_deadline = time.monotonic() + max(accounting_timeout_seconds, 1)
            if time.monotonic() >= accounting_deadline:
                return SLURM_ACCOUNTING_UNKNOWN
            time.sleep(min(max(accounting_poll_seconds, 1), max(accounting_deadline - time.monotonic(), 0.0)))
        return last_active_status or SLURM_WAIT_TIMEOUT
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)


def _cancel_slurm_job(job_id: str) -> None:
    subprocess.run(["scancel", job_id], cwd=ROOT, check=False, capture_output=True, text=True)


def _slurm_env_allowed(key: str) -> bool:
    if SLURM_EXPORT_NAME_RE.fullmatch(key) is None:
        return False
    if key == "DATABASE_URL":
        return False
    if key.upper().endswith("_DATABASE_URL"):
        return False
    if "URL" in key.upper() and key != "DATABASE_URL":
        return False
    return key in SLURM_EXPLICIT_ENV_NAMES


def _slurm_env_sensitive(key: str) -> bool:
    upper = key.upper()
    return any(token in upper for token in ("PASSWORD", "SECRET", "TOKEN", "KEY", "CREDENTIAL"))


def _slurm_export_value_allowed(value: str) -> bool:
    return "," not in value and "\n" not in value and "\r" not in value


_SLURM_DATABASE_REMEDY = (
    "Start scripts/local_pg.sh in its remote mode (QHH_LOCAL_PG_ALLOW_REMOTE=1 with a non-default "
    "APP_PASSWORD) and use its url, or set QHH_ALLOW_FOREIGN_DATABASE=1 to use another, cluster-reachable "
    "database deliberately."
)


def _require_slurm_reachable_database() -> dict[str, str]:
    """Slurm lane preflight on the submit host; return the extra exports for the job.

    The shape checks run first, also under the opt-in. Then, in the order of the scripts'
    database guard: QHH_ALLOW_FOREIGN_DATABASE=1 is taken without asking the helper (the job
    inherits the opt-in by name); otherwise DATABASE_URL must equal what the checkout's own
    ``scripts/local_pg.sh url`` prints, and the job is given QHH_DATABASE_VERIFIED=1. No
    message carries the URL.
    """
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        raise SystemExit(
            "QHH_CONTINUOUS_EXECUTOR=slurm requires DATABASE_URL to be set to a compute-node reachable endpoint."
        )
    parsed = urlparse(database_url)
    host = parsed.hostname or ""
    scheme_ok = parsed.scheme in {"postgresql", "postgres"}
    if not scheme_ok or not host:
        # Validity only: the value itself may carry a password.
        raise SystemExit(
            "QHH_CONTINUOUS_EXECUTOR=slurm requires a valid PostgreSQL DATABASE_URL reachable from compute nodes; "
            f"scheme postgresql/postgres: {'yes' if scheme_ok else 'no'}, host present: {'yes' if host else 'no'}."
        )
    if host in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit(
            "QHH_CONTINUOUS_EXECUTOR=slurm requires DATABASE_URL reachable from compute nodes; "
            f"got host {host!r}. {_SLURM_DATABASE_REMEDY}"
        )
    if os.environ.get(FOREIGN_DATABASE_OPT_IN_NAME) == "1":
        return {}
    if not _is_local_pg_helper_url(os.environ.get("DATABASE_URL", "")):
        raise SystemExit(
            "QHH_CONTINUOUS_EXECUTOR=slurm refuses DATABASE_URL: it is not the database this checkout started "
            f"(scripts/local_pg.sh url). {_SLURM_DATABASE_REMEDY}"
        )
    return {DATABASE_VERIFIED_MARKER_NAME: "1"}


def _is_local_pg_helper_url(database_url: str) -> bool:
    """True when ``database_url`` is, byte for byte, the helper's ``url`` output minus trailing newlines.

    The helper runs once, with the driver's environment; its output embeds a password and is
    only compared, never logged. Bytes, as bash's ``$(...)`` compares them (no newline
    translation). A helper that cannot be run or exits non-zero is a mismatch.
    """
    try:
        completed = subprocess.run([str(LOCAL_PG_HELPER), "url"], cwd=ROOT, check=False, capture_output=True)
    except OSError:
        return False
    return completed.returncode == 0 and os.fsencode(database_url) == completed.stdout.rstrip(b"\n")


def _skip_reason(candidate: CandidateCycle, state: dict[str, Any], *, executor: str) -> str | None:
    status = str(state.get("status") or "")
    if status in TERMINAL_SUCCESS:
        return "state file already terminal"
    if status in ACTIVE_STATE and executor == "slurm":
        job_id = str(state.get("slurm_job_id") or "")
        slurm_status = str(state.get("slurm_status") or "")
        if job_id:
            slurm_status = _slurm_job_status(job_id)
        if _slurm_status_is_active(slurm_status):
            return f"slurm job {job_id or '<unknown>'} status is active ({slurm_status})"
    if status in RETRYABLE_STATE and os.getenv("QHH_CONTINUOUS_RETRY_FAILED", "1") != "1":
        return "state file retry disabled"
    if not state:
        return None
    if state.get("source_id") == candidate.source_id and state.get("cycle_time") == candidate.token:
        return "state file already terminal" if status in TERMINAL_SUCCESS else None
    return None


def _slurm_job_status(job_id: str) -> str:
    running = subprocess.run(
        ["squeue", "-h", "-j", job_id, "-o", "%T"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    squeue_states = _parse_slurm_states(running.stdout)
    if running.returncode == 0 and squeue_states:
        return _classify_slurm_states(squeue_states)
    accounting = subprocess.run(
        ["sacct", "-n", "-P", "-j", job_id, "-o", "State"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    if accounting.returncode != 0:
        return SLURM_ACCOUNTING_UNKNOWN
    states = _parse_slurm_states(accounting.stdout)
    if not states:
        return SLURM_ACCOUNTING_UNKNOWN
    return _classify_slurm_states(states)


def _parse_slurm_states(output: str) -> list[str]:
    states: list[str] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        state = line.split("|", 1)[0].strip().split()[0].upper()
        if state:
            states.append(state)
    return states


def _classify_slurm_states(states: list[str]) -> str:
    normalized = [state.upper() for state in states if state]
    for state in normalized:
        if state in SLURM_TERMINAL_FAILURE:
            return state
    if normalized and all(state in SLURM_TERMINAL_SUCCESS for state in normalized):
        return "COMPLETED"
    for state in normalized:
        if state not in SLURM_TERMINAL_SUCCESS:
            return state
    return SLURM_ACCOUNTING_UNKNOWN


def _slurm_status_is_unknown_active(status: str) -> bool:
    normalized = status.strip().upper()
    if not normalized:
        return False
    return normalized in SLURM_UNKNOWN_ACTIVE or (
        normalized not in SLURM_TERMINAL_SUCCESS and normalized not in SLURM_TERMINAL_FAILURE
    )


def _slurm_status_is_active(status: str) -> bool:
    normalized = status.strip().upper()
    if not normalized or normalized in SLURM_UNKNOWN_ACTIVE:
        return False
    return normalized not in SLURM_TERMINAL_SUCCESS and normalized not in SLURM_TERMINAL_FAILURE


def _state_file(state_root: Path, candidate: CandidateCycle) -> Path:
    return state_root / "cycles" / candidate.source_segment / f"{candidate.token}.json"


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"status": "failed", "reason": "state json is invalid", "state_path": str(path)}


def _write_state(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _exclusive_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("w", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"qhh continuous runner is already active: {path}", file=sys.stderr)
        raise SystemExit(1)
    return handle


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _has_failed(summary: dict[str, Any]) -> bool:
    return any(item.get("status") == "failed" for item in summary.get("results", []))


if __name__ == "__main__":
    raise SystemExit(main())
