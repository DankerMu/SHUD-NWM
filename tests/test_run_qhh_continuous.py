from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from argparse import Namespace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scripts import run_qhh_continuous as runner


def _candidate() -> runner.CandidateCycle:
    return runner.CandidateCycle("gfs", datetime(2026, 5, 21, 6, tzinfo=UTC))


def test_detached_checkout_guard_rejects_canonical_active_root() -> None:
    """QHH chain must fail closed on the canonical active checkout of the compute hosts."""
    assert str(runner.CANONICAL_ACTIVE_ROOT) == "/scratch/frd_muziyao/NWM"
    with pytest.raises(SystemExit, match="BLOCKED: the QHH diagnostic chain cannot run"):
        runner._require_detached_diagnostic_checkout(runner.CANONICAL_ACTIVE_ROOT)


def test_detached_checkout_guard_rejects_canonically_equivalent_active_root(tmp_path: Path) -> None:
    """A symlink resolving to the canonical active root must also be rejected."""
    alias = tmp_path / "active-root-alias"
    alias.symlink_to(runner.CANONICAL_ACTIVE_ROOT)

    with pytest.raises(SystemExit, match="BLOCKED: the QHH diagnostic chain cannot run"):
        runner._require_detached_diagnostic_checkout(alias)


def test_detached_checkout_guard_accepts_detached_root(tmp_path: Path) -> None:
    """A detached diagnostic root (not the active checkout) passes the guard."""
    detached = tmp_path / "detached"
    detached.mkdir()

    runner._require_detached_diagnostic_checkout(detached)


def test_slurm_preflight_requires_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(SystemExit, match="DATABASE_URL"):
        runner._require_slurm_reachable_database()


def test_slurm_preflight_rejects_localhost_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://nhms:secret@localhost:55432/nhms")

    with pytest.raises(SystemExit, match="reachable from compute nodes"):
        runner._require_slurm_reachable_database()


def test_slurm_preflight_accepts_cluster_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    # #3580: a cluster database the checkout's helper did not start is taken only through the
    # opt-in, without asking the helper and without the job marker.
    _clear_database_guard_env(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", "postgresql://nhms:secret@10.0.2.100:55432/nhms")
    monkeypatch.setenv("QHH_ALLOW_FOREIGN_DATABASE", "1")
    monkeypatch.setattr(runner.subprocess, "run", _FakeSubprocess())

    assert runner._require_slurm_reachable_database() == {}


def test_slurm_exports_filters_continuous_and_comma_values(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("QHH_CONTINUOUS_SOURCES", "gfs,IFS")
    monkeypatch.setenv("QHH_MAX_LEAD_HOURS", "144")
    monkeypatch.setenv("QHH_UNSAFE_LIST", "a,b")
    monkeypatch.setenv("QHH_SECRET_TOKEN", "do-not-export")
    monkeypatch.setenv("QHH-BAD-NAME", "do-not-export")
    monkeypatch.setenv("DATABASE_URL", "postgresql://nhms:secret@10.0.2.100:55432/nhms")

    exports = runner._slurm_exports(_candidate(), tmp_path)
    formatted = runner._format_slurm_export(exports)

    assert "QHH_CONTINUOUS_SOURCES" not in exports
    assert "QHH_UNSAFE_LIST" not in exports
    assert "QHH_SECRET_TOKEN" not in exports
    assert "QHH-BAD-NAME" not in exports
    assert exports["QHH_MAX_LEAD_HOURS"] == "144"
    assert exports["QHH_SOURCE_ID"] == "gfs"
    assert exports["QHH_CYCLE_TIME"] == "2026052106"
    assert formatted.startswith("QHH_MAX_LEAD_HOURS=144,") or ",QHH_MAX_LEAD_HOURS=144," in formatted
    assert "ALL" not in formatted
    assert ",QHH_CONTINUOUS_SOURCES=" not in formatted


def test_slurm_exports_excludes_extra_database_and_credential_urls(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://nhms:required@10.0.2.100:55432/nhms")
    monkeypatch.setenv("NHMS_INTEGRATION_DATABASE_URL", "postgresql://nhms:other-secret@db.example/integration")
    monkeypatch.setenv("PIPELINE_DATABASE_URL", "postgresql://nhms:pipeline-secret@db.example/pipeline")
    monkeypatch.setenv("QHH_AUX_DATABASE_URL", "postgresql://nhms:qhh-secret@db.example/qhh")
    monkeypatch.setenv("OBJECT_STORE_SECRET_ACCESS_KEY", "do-not-export")
    monkeypatch.setenv("OBJECT_STORE_SESSION_TOKEN", "do-not-export")
    monkeypatch.setenv("SHUD_LICENSE_TOKEN", "do-not-export")
    monkeypatch.setenv("SHUD_EXECUTABLE", "/opt/shud/bin/shud")
    monkeypatch.setenv("NHMS_BASINS_ROOT", "/data/Basins")
    monkeypatch.setenv("QHH_PACKAGE_VERSION", "v0.0.1-qhh-smoke-lake2")

    exports = runner._slurm_exports(_candidate(), tmp_path)

    assert "DATABASE_URL" not in exports
    assert exports["SHUD_EXECUTABLE"] == "/opt/shud/bin/shud"
    assert exports["NHMS_BASINS_ROOT"] == "/data/Basins"
    assert exports["QHH_PACKAGE_VERSION"] == "v0.0.1-qhh-smoke-lake2"
    assert "NHMS_INTEGRATION_DATABASE_URL" not in exports
    assert "PIPELINE_DATABASE_URL" not in exports
    assert "QHH_AUX_DATABASE_URL" not in exports
    assert "OBJECT_STORE_SECRET_ACCESS_KEY" not in exports
    assert "OBJECT_STORE_SESSION_TOKEN" not in exports
    assert "SHUD_LICENSE_TOKEN" not in exports


def test_slurm_exports_passes_through_force_upstream(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://nhms:secret@10.0.2.100:55432/nhms")
    monkeypatch.setenv("QHH_FORCE_UPSTREAM", "1")

    exports = runner._slurm_exports(_candidate(), tmp_path)

    assert exports["QHH_FORCE_UPSTREAM"] == "1"


def test_slurm_exports_omits_force_upstream_when_unset(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://nhms:secret@10.0.2.100:55432/nhms")
    monkeypatch.delenv("QHH_FORCE_UPSTREAM", raising=False)

    exports = runner._slurm_exports(_candidate(), tmp_path)

    assert "QHH_FORCE_UPSTREAM" not in exports


def test_slurm_submit_uses_env_file_not_full_submit_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    commands: list[list[str]] = []

    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="5743\n", stderr="")

    monkeypatch.setenv("DATABASE_URL", "postgresql://nhms:secret@10.0.2.100:55432/nhms")
    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    args = Namespace(
        slurm_partition="CPU",
        slurm_cpus=2,
        slurm_mem="4G",
        slurm_time="00:30:00",
        slurm_wait=False,
    )

    result = runner._submit_slurm_cycle(_candidate(), run_root=tmp_path, state_file=tmp_path / "state.json", args=args)

    submit_command = commands[0]
    export_arg = submit_command[submit_command.index("--export") + 1]
    assert result["status"] == "submitted"
    assert export_arg.startswith("QHH_SLURM_ENV_FILE=")
    assert ",DATABASE_URL" in export_arg
    assert "ALL" not in export_arg
    assert "postgresql://nhms:secret" not in export_arg
    env_file = tmp_path / "slurm-logs" / "gfs" / "2026052106" / "qhh-cycle.env"
    assert env_file.exists()
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert env_file.parent.stat().st_mode & 0o777 == 0o700
    assert env_file.parent.parent.stat().st_mode & 0o777 == 0o700
    env_content = env_file.read_text(encoding="utf-8")
    assert "DATABASE_URL=" not in env_content
    assert "postgresql://nhms:secret" not in env_content


def test_slurm_submit_rejects_non_numeric_sbatch_job_id(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, stdout="warning: retrying\nSubmitted batch job abc\n", stderr="")

    monkeypatch.setenv("DATABASE_URL", "postgresql://nhms:secret@10.0.2.100:55432/nhms")
    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    args = Namespace(
        slurm_partition="CPU",
        slurm_cpus=2,
        slurm_mem="4G",
        slurm_time="00:30:00",
        slurm_wait=False,
    )
    state_file = tmp_path / "state.json"

    result = runner._submit_slurm_cycle(_candidate(), run_root=tmp_path, state_file=state_file, args=args)

    assert result["status"] == "failed"
    assert result["reason"] == "invalid sbatch job id"
    assert runner._read_json(state_file)["finished_at"]


def test_slurm_env_file_rejects_symlink_target_without_modifying_it(tmp_path: Path) -> None:
    target = tmp_path / "target.env"
    target.write_text("unchanged\n", encoding="utf-8")
    env_file = tmp_path / "slurm-logs" / "gfs" / "2026052106" / "qhh-cycle.env"
    env_file.parent.mkdir(parents=True)
    env_file.symlink_to(target)

    with pytest.raises(RuntimeError, match="symlink"):
        runner._write_slurm_env_file(env_file, {"QHH_RUN_ID": "fcst_gfs_2026052106_basins_qhh_shud"})

    assert target.read_text(encoding="utf-8") == "unchanged\n"
    assert env_file.is_symlink()


def test_slurm_env_file_helper_does_not_use_write_text_chmod_secret_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def forbidden_write_text(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("Path.write_text must not be used for Slurm credential files")

    def forbidden_chmod(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("Path.chmod must not be used after writing Slurm credential files")

    monkeypatch.setattr(Path, "write_text", forbidden_write_text)
    monkeypatch.setattr(Path, "chmod", forbidden_chmod)
    env_file = tmp_path / "slurm-logs" / "gfs" / "2026052106" / "qhh-cycle.env"

    runner._write_slurm_env_file(env_file, {"QHH_RUN_ID": "fcst_gfs_2026052106_basins_qhh_shud"})

    assert env_file.read_text(encoding="utf-8").startswith("export QHH_RUN_ID=")
    assert env_file.stat().st_mode & 0o777 == 0o600


def test_slurm_wait_returns_unknown_when_accounting_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if command[0] == "squeue":
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="sacct disabled")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    status = runner._wait_for_slurm_job("5743", wait_timeout_seconds=1, accounting_timeout_seconds=1)

    assert status == runner.SLURM_ACCOUNTING_UNKNOWN


def test_slurm_wait_is_bounded_when_sacct_has_no_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []

    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if command[0] == "squeue":
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: sleeps.append(seconds))

    status = runner._wait_for_slurm_job(
        "5743",
        wait_timeout_seconds=5,
        accounting_timeout_seconds=1,
        accounting_poll_seconds=1,
    )

    assert status == runner.SLURM_ACCOUNTING_UNKNOWN
    assert sleeps


def test_slurm_wait_timeout_while_job_active_returns_nonterminal_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    monotonic_values = iter([0.0, 0.0, 0.0, 2.0])

    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        assert command[0] == "squeue"
        return subprocess.CompletedProcess(command, 0, stdout="RUNNING\n", stderr="")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    monkeypatch.setattr(runner.time, "monotonic", lambda: next(monotonic_values, float("inf")))
    monkeypatch.setattr(runner.time, "sleep", lambda _seconds: None)

    status = runner._wait_for_slurm_job("5743", wait_timeout_seconds=1, accounting_timeout_seconds=1)

    assert status == "RUNNING"
    assert calls == [["squeue", "-h", "-j", "5743", "-o", "%T"]]


@pytest.mark.parametrize("slurm_state", ["RUNNING", "PENDING"])
def test_slurm_wait_preserves_sacct_nonterminal_state(
    monkeypatch: pytest.MonkeyPatch,
    slurm_state: str,
) -> None:
    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if command[0] == "squeue":
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(command, 0, stdout=f"{slurm_state}|\n", stderr="")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    status = runner._wait_for_slurm_job("5743", wait_timeout_seconds=1, accounting_timeout_seconds=1)

    assert status == slurm_state


def test_slurm_submit_wait_timeout_keeps_submitted_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, stdout="5743\n", stderr="")

    monkeypatch.setenv("DATABASE_URL", "postgresql://nhms:secret@10.0.2.100:55432/nhms")
    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    monkeypatch.setattr(runner, "_wait_for_slurm_job", lambda *_args, **_kwargs: runner.SLURM_WAIT_TIMEOUT)
    args = Namespace(
        slurm_partition="CPU",
        slurm_cpus=2,
        slurm_mem="4G",
        slurm_time="00:30:00",
        slurm_wait=True,
        slurm_wait_timeout_seconds=1,
        slurm_accounting_timeout_seconds=1,
    )
    state_file = tmp_path / "state.json"

    result = runner._submit_slurm_cycle(_candidate(), run_root=tmp_path, state_file=state_file, args=args)
    state = runner._read_json(state_file)

    assert result["status"] == "submitted"
    assert result["slurm_status"] == runner.SLURM_WAIT_TIMEOUT
    assert state["status"] == "submitted"
    assert state["slurm_job_id"] == "5743"
    assert "finished_at" not in state


def test_slurm_submit_accounting_unknown_keeps_submitted_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, stdout="5743\n", stderr="")

    monkeypatch.setenv("DATABASE_URL", "postgresql://nhms:secret@10.0.2.100:55432/nhms")
    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    monkeypatch.setattr(runner, "_wait_for_slurm_job", lambda *_args, **_kwargs: runner.SLURM_ACCOUNTING_UNKNOWN)
    args = Namespace(
        slurm_partition="CPU",
        slurm_cpus=2,
        slurm_mem="4G",
        slurm_time="00:30:00",
        slurm_wait=True,
        slurm_wait_timeout_seconds=1,
        slurm_accounting_timeout_seconds=1,
    )
    state_file = tmp_path / "state.json"

    result = runner._submit_slurm_cycle(_candidate(), run_root=tmp_path, state_file=state_file, args=args)
    state = runner._read_json(state_file)

    assert result["status"] == "submitted"
    assert result["slurm_status"] == runner.SLURM_ACCOUNTING_UNKNOWN
    assert state["status"] == "submitted"
    assert "finished_at" not in state


def test_slurm_submit_deadline_marks_failed_with_finished_at(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, stdout="5743\n", stderr="")

    monkeypatch.setenv("DATABASE_URL", "postgresql://nhms:secret@10.0.2.100:55432/nhms")
    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    monkeypatch.setattr(runner, "_wait_for_slurm_job", lambda *_args, **_kwargs: "DEADLINE")
    args = Namespace(
        slurm_partition="CPU",
        slurm_cpus=2,
        slurm_mem="4G",
        slurm_time="00:30:00",
        slurm_wait=True,
        slurm_wait_timeout_seconds=1,
        slurm_accounting_timeout_seconds=1,
    )
    state_file = tmp_path / "state.json"

    result = runner._submit_slurm_cycle(_candidate(), run_root=tmp_path, state_file=state_file, args=args)
    state = runner._read_json(state_file)

    assert result["status"] == "failed"
    assert result["slurm_status"] == "DEADLINE"
    assert state["status"] == "failed"
    assert state["slurm_status"] == "DEADLINE"
    assert state["finished_at"]


def test_slurm_wait_signal_cancels_job(monkeypatch: pytest.MonkeyPatch) -> None:
    handlers: dict[int, Any] = {}
    calls: list[list[str]] = []

    def fake_signal(signum: int, handler: Any) -> Any:
        previous = handlers.get(signum, signal.SIG_DFL)
        handlers[signum] = handler
        return previous

    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        if command[0] == "squeue":
            return subprocess.CompletedProcess(command, 0, stdout="RUNNING\n", stderr="")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    def fake_sleep(_seconds: float) -> None:
        handlers[signal.SIGTERM](signal.SIGTERM, None)

    monkeypatch.setattr(runner.signal, "signal", fake_signal)
    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    monkeypatch.setattr(runner.time, "sleep", fake_sleep)

    with pytest.raises(SystemExit):
        runner._wait_for_slurm_job("5743", wait_timeout_seconds=1, accounting_timeout_seconds=1)

    assert ["scancel", "5743"] in calls


def test_active_submitted_slurm_state_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        if command[0] == "squeue":
            return subprocess.CompletedProcess(command, 0, stdout="RUNNING\n", stderr="")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    state = {"status": "submitted", "source_id": "gfs", "cycle_time": "2026052106", "slurm_job_id": "5743"}

    reason = runner._skip_reason(_candidate(), state, executor="slurm")

    assert reason == "slurm job 5743 status is active (RUNNING)"
    assert calls == [["squeue", "-h", "-j", "5743", "-o", "%T"]]


def test_finished_submitted_slurm_state_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if command[0] == "squeue":
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(command, 0, stdout="COMPLETED|\n", stderr="")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    state = {"status": "submitted", "source_id": "gfs", "cycle_time": "2026052106", "slurm_job_id": "5743"}

    assert runner._skip_reason(_candidate(), state, executor="slurm") is None


def test_deadline_submitted_slurm_state_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "_slurm_job_status", lambda _job_id: "DEADLINE")
    state = {"status": "submitted", "source_id": "gfs", "cycle_time": "2026052106", "slurm_job_id": "5743"}

    assert runner._skip_reason(_candidate(), state, executor="slurm") is None


def test_terminal_failed_slurm_state_is_not_skipped_after_unknown_active_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner, "_slurm_job_status", lambda _job_id: "FAILED")
    state = {
        "status": "submitted",
        "source_id": "gfs",
        "cycle_time": "2026052106",
        "slurm_job_id": "5743",
        "slurm_status": runner.SLURM_ACCOUNTING_UNKNOWN,
    }

    assert runner._skip_reason(_candidate(), state, executor="slurm") is None


def test_unknown_submitted_slurm_state_is_retried_without_controller_visibility(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner, "_slurm_job_status", lambda _job_id: runner.SLURM_ACCOUNTING_UNKNOWN)
    state = {
        "status": "submitted",
        "source_id": "gfs",
        "cycle_time": "2026052106",
        "slurm_job_id": "5743",
        "slurm_status": runner.SLURM_ACCOUNTING_UNKNOWN,
    }

    assert runner._skip_reason(_candidate(), state, executor="slurm") is None


def test_run_pass_does_not_resubmit_active_slurm_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state_root = tmp_path / "state"
    state_file = runner._state_file(state_root, _candidate())
    runner._write_state(
        state_file,
        {"status": "submitted", "source_id": "gfs", "cycle_time": "2026052106", "slurm_job_id": "5743"},
    )
    monkeypatch.setattr(
        runner,
        "_candidate_cycles",
        lambda **_: [_candidate()],
    )
    monkeypatch.setattr(runner, "_slurm_job_status", lambda job_id: "RUNNING" if job_id == "5743" else "COMPLETED")
    monkeypatch.setattr(
        runner,
        "_submit_slurm_cycle",
        lambda *_args, **_kwargs: pytest.fail("active job should not be resubmitted"),
    )
    args = Namespace(
        sources="gfs",
        lookback_hours=24,
        max_cycles_per_source=1,
        cycle_lag_hours=6,
        dry_run=False,
        executor="slurm",
    )

    summary = runner.run_pass(args=args, run_root=tmp_path, state_root=state_root)

    assert summary["status"] == "completed"
    assert summary["results"][0]["reason"] == "slurm job 5743 status is active (RUNNING)"


def test_run_pass_resubmits_unknown_slurm_job_after_controller_loses_visibility(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "state"
    state_file = runner._state_file(state_root, _candidate())
    runner._write_state(
        state_file,
        {
            "status": "submitted",
            "source_id": "gfs",
            "cycle_time": "2026052106",
            "slurm_job_id": "5743",
            "slurm_status": runner.SLURM_ACCOUNTING_UNKNOWN,
        },
    )
    monkeypatch.setattr(runner, "_candidate_cycles", lambda **_: [_candidate()])
    monkeypatch.setattr(runner, "_slurm_job_status", lambda _job_id: runner.SLURM_ACCOUNTING_UNKNOWN)
    submissions: list[str] = []

    def fake_submit(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        submissions.append("submitted")
        return {
            "source_id": "gfs",
            "cycle_time": "2026052106",
            "run_id": _candidate().run_id,
            "status": "submitted",
            "slurm_job_id": "6000",
        }

    monkeypatch.setattr(runner, "_submit_slurm_cycle", fake_submit)
    args = Namespace(
        sources="gfs",
        lookback_hours=24,
        max_cycles_per_source=1,
        cycle_lag_hours=6,
        dry_run=False,
        executor="slurm",
    )

    summary = runner.run_pass(args=args, run_root=tmp_path, state_root=state_root)

    assert submissions == ["submitted"]
    assert summary["status"] == "completed"
    assert summary["results"][0]["status"] == "submitted"
    assert summary["results"][0]["slurm_job_id"] == "6000"


def test_run_pass_does_not_resubmit_wait_timeout_slurm_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state_root = tmp_path / "state"
    state_file = runner._state_file(state_root, _candidate())
    runner._write_state(
        state_file,
        {
            "status": "submitted",
            "source_id": "gfs",
            "cycle_time": "2026052106",
            "slurm_job_id": "5743",
            "slurm_status": runner.SLURM_WAIT_TIMEOUT,
        },
    )
    monkeypatch.setattr(runner, "_candidate_cycles", lambda **_: [_candidate()])
    monkeypatch.setattr(runner, "_slurm_job_status", lambda job_id: "RUNNING" if job_id == "5743" else "COMPLETED")
    monkeypatch.setattr(
        runner,
        "_submit_slurm_cycle",
        lambda *_args, **_kwargs: pytest.fail("wait-timeout job should not be resubmitted while active"),
    )
    args = Namespace(
        sources="gfs",
        lookback_hours=24,
        max_cycles_per_source=1,
        cycle_lag_hours=6,
        dry_run=False,
        executor="slurm",
    )

    summary = runner.run_pass(args=args, run_root=tmp_path, state_root=state_root)

    assert summary["status"] == "completed"
    assert summary["results"][0]["status"] == "submitted"
    assert summary["results"][0]["reason"] == "slurm job 5743 status is active (RUNNING)"


def test_run_pass_resubmits_deadline_slurm_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state_root = tmp_path / "state"
    state_file = runner._state_file(state_root, _candidate())
    runner._write_state(
        state_file,
        {
            "status": "submitted",
            "source_id": "gfs",
            "cycle_time": "2026052106",
            "slurm_job_id": "5743",
            "slurm_status": runner.SLURM_ACCOUNTING_UNKNOWN,
        },
    )
    submissions: list[str] = []
    monkeypatch.setattr(runner, "_candidate_cycles", lambda **_: [_candidate()])
    monkeypatch.setattr(runner, "_slurm_job_status", lambda _job_id: "DEADLINE")

    def fake_submit(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        submissions.append("submitted")
        return {
            "source_id": "gfs",
            "cycle_time": "2026052106",
            "run_id": _candidate().run_id,
            "status": "submitted",
            "slurm_job_id": "6000",
        }

    monkeypatch.setattr(runner, "_submit_slurm_cycle", fake_submit)
    args = Namespace(
        sources="gfs",
        lookback_hours=24,
        max_cycles_per_source=1,
        cycle_lag_hours=6,
        dry_run=False,
        executor="slurm",
    )

    summary = runner.run_pass(args=args, run_root=tmp_path, state_root=state_root)

    assert submissions == ["submitted"]
    assert summary["results"][0]["slurm_job_id"] == "6000"


def test_local_runner_preserves_typed_probe_failed_state_on_nonzero_cycle_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = runner.CandidateCycle("IFS", datetime(2026, 6, 8, 0, tzinfo=UTC))
    state_file = runner._state_file(tmp_path / "state", candidate)

    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        assert command[-1].endswith("run_qhh_cycle.sh")
        runner._write_state(
            state_file,
            {
                "status": "probe_failed",
                "reason": "source_cycle_probe_failed",
                "classifier": "network_error",
                "retryable": True,
                "source_id": "IFS",
                "cycle_time": "2026060800",
                "run_id": candidate.run_id,
            },
        )
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    result = runner._run_cycle(candidate, run_root=tmp_path, state_file=state_file)
    state = runner._read_json(state_file)

    assert result["status"] == "probe_failed"
    assert result["reason"] == "source_cycle_probe_failed"
    assert result["classifier"] == "network_error"
    assert result["retryable"] is True
    assert result["returncode"] == 1
    assert state["status"] == "probe_failed"
    assert state["reason"] == "source_cycle_probe_failed"
    assert state["classifier"] == "network_error"
    assert state["retryable"] is True
    assert state["finished_at"]


@pytest.mark.parametrize(
    ("status", "reason", "classifier"),
    [
        ("probe_failed", "source_cycle_probe_failed", "network_error"),
        ("rate_limited", "source_cycle_rate_limited", "rate_limited"),
    ],
)
def test_run_qhh_cycle_exits_zero_and_preserves_typed_ifs_download_blocker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    reason: str,
    classifier: str,
) -> None:
    run_root = tmp_path / "run-root"
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    uv_stub = stub_bin / "uv"
    command_log = tmp_path / "uv-commands.jsonl"
    cycle_token = "2026060800"
    run_id = "fcst_ifs_2026060800_basins_qhh_shud"
    uv_stub.write_text(
        f"#!{sys.executable}\n"
        "import json\n"
        "import os\n"
        "import subprocess\n"
        "import sys\n"
        "from pathlib import Path\n"
        "\n"
        "args = sys.argv[1:]\n"
        "log_path = Path(os.environ['UV_STUB_COMMAND_LOG'])\n"
        "with log_path.open('a', encoding='utf-8') as handle:\n"
        "    handle.write(json.dumps(args) + '\\n')\n"
        "if args[:2] != ['run', 'python']:\n"
        "    if args[:3] == ['run', 'nhms-model', 'discover-basins']:\n"
        "        output = Path(args[args.index('--output') + 1])\n"
        "        output.parent.mkdir(parents=True, exist_ok=True)\n"
        "        output.write_text('{\"basins\": []}\\n', encoding='utf-8')\n"
        "        print('{\"status\":\"ok\",\"command\":\"discover-basins\"}')\n"
        "        raise SystemExit(0)\n"
        "    if args[:3] == ['run', 'nhms-model', 'publish-basins']:\n"
        "        output = Path(args[args.index('--output') + 1])\n"
        "        output.parent.mkdir(parents=True, exist_ok=True)\n"
        "        output.write_text(\n"
        "            '{\"model_package_uri\":\"s3://nhms/qhh/package\",\"package_checksum\":\"stub\"}\\n',\n"
        "            encoding='utf-8',\n"
        "        )\n"
        "        print('{\"status\":\"ok\",\"command\":\"publish-basins\"}')\n"
        "        raise SystemExit(0)\n"
        "    if args[:3] == ['run', 'nhms-model', 'import-basins-registry']:\n"
        "        output = Path(args[args.index('--output') + 1])\n"
        "        output.parent.mkdir(parents=True, exist_ok=True)\n"
        "        output.write_text('{\"status\":\"ok\"}\\n', encoding='utf-8')\n"
        "        print('{\"status\":\"ok\",\"command\":\"import-basins-registry\"}')\n"
        "        raise SystemExit(0)\n"
        "    if args[:3] == ['run', 'nhms-ifs', 'download']:\n"
        "        print(json.dumps({\n"
        "            'status': os.environ['IFS_DOWNLOAD_STATUS'],\n"
        "            'reason': os.environ['IFS_DOWNLOAD_REASON'],\n"
        "            'classifier': os.environ['IFS_DOWNLOAD_CLASSIFIER'],\n"
        "            'retryable': True,\n"
        "            'source_id': 'IFS',\n"
        "            'cycle_time': os.environ['QHH_CYCLE_TIME'],\n"
        "            'files': 0,\n"
        "            'total_bytes_written': 0,\n"
        "        }, sort_keys=True))\n"
        "        raise SystemExit(9)\n"
        "    print(json.dumps({'status': 'unexpected_command', 'args': args}), file=sys.stderr)\n"
        "    raise SystemExit(17)\n"
        "\n"
        "script_index = 2\n"
        "script_args = args[script_index:]\n"
        "if script_args and script_args[0] == '-':\n"
        "    code = sys.stdin.read()\n"
        "    if 'normalize_source_id' in code:\n"
        "        source = script_args[1]\n"
        "        print('IFS' if source.lower() == 'ifs' else source.lower())\n"
        "        raise SystemExit(0)\n"
        "    if 'print(sys.argv[1].lower())' in code:\n"
        "        print(script_args[1].lower())\n"
        "        raise SystemExit(0)\n"
        "    if 'psycopg2.connect' in code:\n"
        "        if 'SELECT status FROM hydro.hydro_run' in code:\n"
        "            print('')\n"
        "        elif 'SELECT model_package_uri, resource_profile' in code:\n"
        "            print('1')\n"
        "        elif 'SELECT 1 FROM met.canonical_met_product' in code:\n"
        "            print('0')\n"
        "        elif 'SELECT 1 FROM met.forcing_version' in code:\n"
        "            print('0')\n"
        "        raise SystemExit(0)\n"
        "    raise SystemExit(subprocess.run([sys.executable, *script_args], input=code, text=True).returncode)\n"
        "script = script_args[0]\n"
        "if script.endswith('apply_smoke_migrations.py'):\n"
        "    print('{\"status\":\"ok\",\"command\":\"apply_smoke_migrations\"}')\n"
        "elif script.endswith('seed_qhh_forcing_stations.py'):\n"
        "    print('{\"status\":\"ok\",\"command\":\"seed_qhh_forcing_stations\"}')\n"
        "elif script.endswith('seed_qhh_shud_output_segments.py'):\n"
        "    print('{\"status\":\"ok\",\"command\":\"seed_qhh_shud_output_segments\"}')\n"
        "else:\n"
        "    print(json.dumps({'status': 'unexpected_python_script', 'args': args}), file=sys.stderr)\n"
        "    raise SystemExit(18)\n"
        "\n",
        encoding="utf-8",
    )
    uv_stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stub_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("UV_STUB_COMMAND_LOG", str(command_log))
    monkeypatch.setenv("IFS_DOWNLOAD_STATUS", status)
    monkeypatch.setenv("IFS_DOWNLOAD_REASON", reason)
    monkeypatch.setenv("IFS_DOWNLOAD_CLASSIFIER", classifier)

    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": "postgresql://nhms:secret@db.example/nhms",
            "NHMS_BASINS_ROOT": str(tmp_path / "Basins"),
            "OBJECT_STORE_PREFIX": "s3://nhms",
            "OBJECT_STORE_ROOT": str(run_root / "object-store"),
            # #3580: the foreign stub URL is taken through the opt-in, so the checkout's own
            # scripts/local_pg.sh is never run by this test.
            "QHH_ALLOW_FOREIGN_DATABASE": "1",
            "QHH_AUTO_START_PG": "0",
            "QHH_CYCLE_TIME": cycle_token,
            "QHH_IFS_FORECAST_END_HOUR": "9",
            "QHH_IFS_FORECAST_START_HOUR": "3",
            "QHH_MODEL_OUTPUT_INTERVAL": "10",
            "QHH_RUN_ID": run_id,
            "QHH_RUN_ROOT": str(run_root),
            "QHH_SKIP_COMPLETED": "1",
            "QHH_SOURCE_ID": "IFS",
            "QHH_USE_SMOKE_MIGRATIONS": "1",
        }
    )

    completed = subprocess.run(
        [str(runner.ROOT / "scripts" / "run_qhh_cycle.sh")],
        cwd=runner.ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )

    state_file = run_root / "state" / "cycles" / "ifs" / f"{cycle_token}.json"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    commands = [
        json.loads(line)
        for line in command_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    assert completed.returncode == 0, completed.stderr
    assert state["status"] == status
    assert state["reason"] == reason
    assert state["classifier"] == classifier
    assert state["retryable"] == "true"
    assert state["source_id"] == "IFS"
    assert state["cycle_time"] == cycle_token
    assert state["run_id"] == run_id
    assert any(command[:3] == ["run", "nhms-ifs", "download"] for command in commands)
    assert not any(command[:2] == ["run", "nhms-canonical"] for command in commands)
    assert not any(command[:2] == ["run", "nhms-forcing"] for command in commands)
    assert not any(command[:2] == ["run", "nhms-shud-runtime"] for command in commands)
    assert not any(command[:2] == ["run", "nhms-parse"] for command in commands)
    assert "downstream stages skipped" in completed.stdout


def test_probe_failed_state_is_known_retryable_and_not_skipped_when_retry_enabled() -> None:
    state = {
        "status": "probe_failed",
        "reason": "source_cycle_probe_failed",
        "classifier": "network_error",
        "retryable": True,
        "source_id": "gfs",
        "cycle_time": "2026052106",
    }

    assert runner._skip_reason(_candidate(), state, executor="local") is None


# --------------------------------------------------------------------------- #3580 database preflight
# Expectations: openspec/changes/archive/2026-12-08-qhh-diagnostic-uses-only-its-own-database/proposal.md
# ("What changes" 4) and tasks.md 2.6. The helper is faked at the subprocess boundary.

_GUARD_SECRET = "FAKE-PW-3580"
_GUARD_HELPER_URL = f"postgresql://stub:{_GUARD_SECRET}@10.0.2.100:9/stub"
_GUARD_FOREIGN_URL = f"postgresql://stub:{_GUARD_SECRET}@10.0.2.101:9/foreign"
_GUARD_HELPER_COMMAND = [str(runner.ROOT / "scripts" / "local_pg.sh"), "url"]
_GUARD_ENV_FILE = Path("slurm-logs") / "gfs" / "2026052106" / "qhh-cycle.env"


def _clear_database_guard_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SLURM_JOB_ID", "QHH_DATABASE_VERIFIED", "QHH_ALLOW_FOREIGN_DATABASE"):
        monkeypatch.delenv(name, raising=False)


class _FakeSubprocess:
    """Answers the helper's ``url`` and ``sbatch``; any other command fails the test."""

    def __init__(
        self,
        *,
        helper_stdout: str | None = None,
        helper_returncode: int = 0,
        helper_error: OSError | None = None,
    ) -> None:
        self.helper_stdout = helper_stdout
        self.helper_returncode = helper_returncode
        self.helper_error = helper_error
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        self.calls.append((list(command), kwargs))
        if list(command) == _GUARD_HELPER_COMMAND:
            if self.helper_stdout is None and self.helper_error is None:
                pytest.fail("the helper must not be called here")
            if self.helper_error is not None:
                raise self.helper_error
            # Raw bytes, as a subprocess without text mode returns them.
            return subprocess.CompletedProcess(
                command,
                self.helper_returncode,
                stdout=self.helper_stdout.encode("utf-8"),
                stderr=f"{_GUARD_HELPER_URL} helper-stderr\n".encode("utf-8"),
            )
        if command and command[0] == "sbatch":
            return subprocess.CompletedProcess(command, 0, stdout="5743\n", stderr="")
        pytest.fail(f"unexpected subprocess call: {command!r}")

    def helper_calls(self) -> list[tuple[list[str], dict[str, Any]]]:
        return [call for call in self.calls if call[0] == _GUARD_HELPER_COMMAND]

    def sbatch_calls(self) -> list[list[str]]:
        return [call[0] for call in self.calls if call[0] and call[0][0] == "sbatch"]


def _assert_no_database_url(*texts: str) -> None:
    for text in texts:
        assert _GUARD_SECRET not in text
        assert _GUARD_HELPER_URL not in text
        assert _GUARD_FOREIGN_URL not in text
        assert "postgresql://" not in text


def _run_slurm_main(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake: _FakeSubprocess,
    *extra: str,
) -> int:
    monkeypatch.setattr(runner.subprocess, "run", fake)
    monkeypatch.setattr(runner, "_candidate_cycles", lambda **_: [_candidate()])
    monkeypatch.setenv("QHH_SLURM_WAIT", "0")
    monkeypatch.delenv("QHH_CONTINUOUS_DRY_RUN", raising=False)
    return runner.main(
        ["--executor", "slurm", "--once", "--sources", "gfs", "--run-root", str(tmp_path / "run"), *extra]
    )


def test_slurm_main_with_the_helpers_url_marks_the_job_verified(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _clear_database_guard_env(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", _GUARD_HELPER_URL)
    fake = _FakeSubprocess(helper_stdout=_GUARD_HELPER_URL + "\n")

    assert _run_slurm_main(monkeypatch, tmp_path, fake) == 0

    helper_calls = fake.helper_calls()
    assert len(helper_calls) == 1
    # Run once on the submit host with the driver's own environment, output captured.
    assert helper_calls[0][1].get("env") is None
    assert helper_calls[0][1].get("capture_output") is True
    assert len(fake.sbatch_calls()) == 1
    env_content = (tmp_path / "run" / _GUARD_ENV_FILE).read_text(encoding="utf-8")
    assert "export QHH_DATABASE_VERIFIED=1\n" in env_content
    assert "QHH_ALLOW_FOREIGN_DATABASE" not in env_content
    assert "DATABASE_URL=" not in env_content
    captured = capsys.readouterr()
    _assert_no_database_url(env_content, captured.out, captured.err)


@pytest.mark.parametrize(
    "helper_stdout",
    [_GUARD_HELPER_URL + "\n", _GUARD_HELPER_URL, _GUARD_HELPER_URL + "\n\n"],
    ids=["one-newline", "no-newline", "two-newlines"],
)
def test_slurm_preflight_compares_with_the_helper_output_minus_trailing_newlines(
    monkeypatch: pytest.MonkeyPatch,
    helper_stdout: str,
) -> None:
    _clear_database_guard_env(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", _GUARD_HELPER_URL)
    fake = _FakeSubprocess(helper_stdout=helper_stdout)
    monkeypatch.setattr(runner.subprocess, "run", fake)

    assert runner._require_slurm_reachable_database() == {"QHH_DATABASE_VERIFIED": "1"}
    assert len(fake.helper_calls()) == 1


@pytest.mark.parametrize(
    ("database_url", "fake_kwargs"),
    [
        (_GUARD_FOREIGN_URL, {"helper_stdout": _GUARD_HELPER_URL + "\n"}),
        (_GUARD_HELPER_URL, {"helper_stdout": _GUARD_HELPER_URL + "\n", "helper_returncode": 1}),
        (_GUARD_HELPER_URL, {"helper_stdout": "", "helper_returncode": 1}),
        (_GUARD_HELPER_URL, {"helper_stdout": ""}),
        (_GUARD_HELPER_URL, {"helper_stdout": _GUARD_HELPER_URL + " \n"}),
        (_GUARD_HELPER_URL, {"helper_stdout": _GUARD_HELPER_URL + "\nsecond\n"}),
        (_GUARD_HELPER_URL, {"helper_stdout": _GUARD_HELPER_URL + "\r\n"}),
        (_GUARD_HELPER_URL + " ", {"helper_stdout": _GUARD_HELPER_URL + "\n"}),
        (_GUARD_HELPER_URL, {"helper_error": FileNotFoundError(2, "No such file or directory")}),
        (_GUARD_HELPER_URL, {"helper_error": PermissionError(13, "Permission denied")}),
    ],
    ids=[
        "foreign-url",
        "helper-prints-same-url-and-exits-1",
        "helper-exits-1",
        "helper-prints-nothing",
        "helper-trailing-space",
        "helper-second-line",
        "helper-carriage-return",
        "raw-url-with-trailing-space",
        "helper-missing",
        "helper-not-executable",
    ],
)
def test_slurm_preflight_refuses_a_database_the_helper_did_not_start(
    monkeypatch: pytest.MonkeyPatch,
    database_url: str,
    fake_kwargs: dict[str, Any],
) -> None:
    _clear_database_guard_env(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", database_url)
    fake = _FakeSubprocess(**fake_kwargs)
    monkeypatch.setattr(runner.subprocess, "run", fake)

    with pytest.raises(SystemExit) as refused:
        runner._require_slurm_reachable_database()

    message = str(refused.value.code)
    assert len(fake.helper_calls()) == 1
    assert "not the database this checkout started" in message
    assert "QHH_LOCAL_PG_ALLOW_REMOTE=1" in message
    assert "QHH_ALLOW_FOREIGN_DATABASE=1" in message
    assert "production" not in message.lower()
    _assert_no_database_url(message)


def test_slurm_main_refuses_a_foreign_database_before_submitting(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _clear_database_guard_env(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", _GUARD_FOREIGN_URL)
    fake = _FakeSubprocess(helper_stdout=_GUARD_HELPER_URL + "\n")

    with pytest.raises(SystemExit) as refused:
        _run_slurm_main(monkeypatch, tmp_path, fake)

    assert len(fake.helper_calls()) == 1
    assert fake.sbatch_calls() == []
    assert not (tmp_path / "run").exists()
    captured = capsys.readouterr()
    _assert_no_database_url(str(refused.value.code), captured.out, captured.err)


def test_slurm_main_with_the_opt_in_skips_the_helper_and_passes_the_opt_in_without_marker(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _clear_database_guard_env(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", _GUARD_FOREIGN_URL)
    monkeypatch.setenv("QHH_ALLOW_FOREIGN_DATABASE", "1")
    fake = _FakeSubprocess()

    assert _run_slurm_main(monkeypatch, tmp_path, fake) == 0

    assert fake.helper_calls() == []
    assert len(fake.sbatch_calls()) == 1
    env_content = (tmp_path / "run" / _GUARD_ENV_FILE).read_text(encoding="utf-8")
    assert "export QHH_ALLOW_FOREIGN_DATABASE=1\n" in env_content
    assert "QHH_DATABASE_VERIFIED" not in env_content
    _assert_no_database_url(env_content)


def test_an_inherited_marker_reaches_neither_the_job_nor_the_local_child(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _clear_database_guard_env(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", _GUARD_FOREIGN_URL)
    monkeypatch.setenv("QHH_ALLOW_FOREIGN_DATABASE", "1")
    monkeypatch.setenv("QHH_DATABASE_VERIFIED", "1")
    fake = _FakeSubprocess()

    assert _run_slurm_main(monkeypatch, tmp_path, fake) == 0

    assert fake.helper_calls() == []
    sbatch = fake.sbatch_calls()
    assert len(sbatch) == 1
    export_arg = sbatch[0][sbatch[0].index("--export") + 1]
    assert "QHH_DATABASE_VERIFIED" not in export_arg
    env_content = (tmp_path / "run" / _GUARD_ENV_FILE).read_text(encoding="utf-8")
    assert "QHH_DATABASE_VERIFIED" not in env_content
    assert "export QHH_ALLOW_FOREIGN_DATABASE=1\n" in env_content

    child_envs: list[dict[str, str]] = []

    def fake_local_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert command[-1].endswith("run_qhh_cycle.sh")
        child_envs.append(dict(kwargs["env"]))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(runner.subprocess, "run", fake_local_run)
    state_file = runner._state_file(tmp_path / "local-state", _candidate())
    runner._run_cycle(_candidate(), run_root=tmp_path / "local-run", state_file=state_file)

    assert len(child_envs) == 1
    assert "QHH_DATABASE_VERIFIED" not in child_envs[0]
    assert child_envs[0]["QHH_ALLOW_FOREIGN_DATABASE"] == "1"


def test_slurm_dry_run_does_not_ask_the_helper(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _clear_database_guard_env(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", _GUARD_FOREIGN_URL)
    fake = _FakeSubprocess()

    assert _run_slurm_main(monkeypatch, tmp_path, fake, "--dry-run") == 0

    assert fake.calls == []


@pytest.mark.parametrize("database_url", [None, f"postgresql://stub:{_GUARD_SECRET}@127.0.0.1:9/stub"])
def test_slurm_preflight_still_refuses_a_missing_or_loopback_url_with_the_opt_in(
    monkeypatch: pytest.MonkeyPatch,
    database_url: str | None,
) -> None:
    _clear_database_guard_env(monkeypatch)
    if database_url is None:
        monkeypatch.delenv("DATABASE_URL", raising=False)
    else:
        monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("QHH_ALLOW_FOREIGN_DATABASE", "1")
    fake = _FakeSubprocess()
    monkeypatch.setattr(runner.subprocess, "run", fake)

    with pytest.raises(SystemExit) as refused:
        runner._require_slurm_reachable_database()

    message = str(refused.value.code)
    assert "DATABASE_URL" in message
    assert "production" not in message.lower()
    assert fake.calls == []
    _assert_no_database_url(message)


@pytest.mark.parametrize(
    "database_url",
    [f"mysql://stub:{_GUARD_SECRET}@10.0.2.100:9/stub", f"postgresql:///stub?password={_GUARD_SECRET}"],
    ids=["wrong-scheme", "no-host"],
)
def test_slurm_preflight_invalid_url_refusal_does_not_echo_the_url(
    monkeypatch: pytest.MonkeyPatch,
    database_url: str,
) -> None:
    _clear_database_guard_env(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", database_url)
    fake = _FakeSubprocess()
    monkeypatch.setattr(runner.subprocess, "run", fake)

    with pytest.raises(SystemExit) as refused:
        runner._require_slurm_reachable_database()

    message = str(refused.value.code)
    assert "valid PostgreSQL DATABASE_URL" in message
    assert "mysql" not in message
    assert fake.calls == []
    _assert_no_database_url(message)


def test_slurm_explicit_env_names_carry_the_opt_in_but_never_the_marker() -> None:
    assert "QHH_ALLOW_FOREIGN_DATABASE" in runner.SLURM_EXPLICIT_ENV_NAMES
    assert "QHH_DATABASE_VERIFIED" not in runner.SLURM_EXPLICIT_ENV_NAMES
