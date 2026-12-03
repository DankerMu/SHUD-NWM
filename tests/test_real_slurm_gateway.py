from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from jinja2.exceptions import SecurityError

from packages.common.manifest_index import MAX_MANIFEST_INDEX_ENTRIES
from services.orchestrator.chain import ANALYSIS_STAGES, M3_STAGES
from services.orchestrator.retry import NON_TRANSIENT_ERROR_CODES, TRANSIENT_ERROR_CODES
from services.slurm_gateway import real_backend
from services.slurm_gateway.config import DEFAULT_JOB_TYPE_TEMPLATES, SlurmGatewaySettings
from services.slurm_gateway.gateway import (
    ConfigurationError,
    ManifestValidationError,
    SlurmGatewayError,
    SlurmJobNotFoundError,
    SlurmParseError,
    SlurmTimeoutError,
    SlurmValidationError,
    TemplateNotFoundError,
    TemplateSecurityError,
    create_gateway,
)
from services.slurm_gateway.mock_backend import MockSlurmGateway
from services.slurm_gateway.models import SlurmJobRecord, SlurmJobStatus, SubmitJobRequest
from services.slurm_gateway.real_backend import (
    ARRAY_LOGS_DIRNAME,
    LOG_TRUNCATION_MARKER,
    MANIFESTS_DIRNAME,
    MAX_ARRAY_TASK_LOGS,
    MAX_SLURM_COMMAND_OUTPUT_BYTES,
    PRODUCTION_ARRAY_TEMPLATE_NAMES,
    RealSlurmGateway,
    _normalize_slurm_state,
    array_log_dir,
    map_slurm_error_code,
)

# The production array job types the single-submit endpoint must refuse.  Spelled
# out from the default mapping rather than copied, so a fifth array template is
# parametrized here without a second edit; tests/test_slurm_array_contract.py
# pins this same set against the gateway's own derivation and its hand list.
_PRODUCTION_ARRAY_JOB_TYPES = tuple(
    sorted(
        job_type
        for job_type, template_name in DEFAULT_JOB_TYPE_TEMPLATES.items()
        if template_name in PRODUCTION_ARRAY_TEMPLATE_NAMES
    )
)


def _assert_slurm_state_error_code(monkeypatch, tmp_path: Path, slurm_state: str, expected_error_code: str) -> None:
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del kwargs
        stdout = f"12345|{slurm_state}|1:0|2026-05-08T12:00:00|2026-05-08T12:05:00\n"
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    record = gateway.get_job_status("12345")

    assert record.status == SlurmJobStatus.FAILED
    assert record.error_code == expected_error_code
    assert record.manifest["slurm_raw_state"] == slurm_state


def _write_resource_profiles(tmp_path: Path) -> Path:
    path = tmp_path / "resource_profiles.yaml"
    path.write_text(
        """
resource_profiles:
  default:
    partition: compute
    nodes: 1
    ntasks: 1
    cpus_per_task: 32
    memory_gb: 128
    walltime: "06:00:00"
    max_concurrent: 4
    shud_threads: 32
  overrides: {}
""".lstrip(),
        encoding="utf-8",
    )
    return path


def _write_resource_profiles_with_update(tmp_path: Path, update: dict[str, object]) -> Path:
    path = _write_resource_profiles(tmp_path)
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    payload["resource_profiles"]["default"].update(update)
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")
    return path


def _write_template(tmp_path: Path, name: str = "run.sbatch", content: str | None = None) -> Path:
    template_dir = tmp_path / "sbatch"
    template_dir.mkdir()
    (template_dir / name).write_text(
        content
        or """
#!/usr/bin/env bash
#SBATCH --partition={{partition}}
#SBATCH --cpus-per-task={{cpus_per_task}}
echo "{{run_id}} {{model_id}} {{shud_threads}}"
""".lstrip(),
        encoding="utf-8",
    )
    return template_dir


def _gateway(tmp_path: Path, template_name: str = "run.sbatch") -> RealSlurmGateway:
    return RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir=str(_write_template(tmp_path, template_name)),
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            job_type_templates={"run_shud_analysis": template_name, "run_shud_forecast_array": template_name},
            workspace_dir=str(tmp_path / "workspace"),
        )
    )


def test_real_slurm_gateway_fake_binaries_cover_command_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    command_log = tmp_path / "slurm-commands.jsonl"
    _write_fake_slurm_binary(bin_dir / "sbatch", command_log)
    _write_fake_slurm_binary(bin_dir / "squeue", command_log)
    _write_fake_slurm_binary(bin_dir / "sacct", command_log)
    _write_fake_slurm_binary(bin_dir / "scancel", command_log)
    _write_fake_slurm_binary(bin_dir / "sinfo", command_log)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    gateway = _gateway(tmp_path)
    binding_captures: list[Path] = []
    real_capture = gateway._capture_active_rollback_binding

    def capture_once(workspace_root: Path):
        binding_captures.append(workspace_root)
        return real_capture(workspace_root)

    monkeypatch.setattr(gateway, "_capture_active_rollback_binding", capture_once)
    request = SubmitJobRequest(
        run_id="run_001",
        model_id="model_001",
        job_type="run_shud_analysis",
        manifest={"run_id": "run_001", "model_id": "model_001", "job_type": "run_shud_analysis"},
    )
    submitted = gateway.submit_job(request)
    assert submitted.job_id == "12345"

    array = gateway.submit_job_array(
        job_type="run_shud_forecast_array",
        cycle_id="cycle_001",
        stage_name="forecast",
        tasks=[
            _fake_array_task("run_001", "model_001"),
            _fake_array_task("run_002", "model_002"),
        ],
    )
    assert array.job_id == "12345"
    assert array.manifest["array_task_count"] == 2
    assert array.manifest["max_concurrent"] == 2
    assert binding_captures == [tmp_path / "workspace", tmp_path / "workspace"]

    status = gateway.get_job_status("12345")
    assert status.status == SlurmJobStatus.FAILED
    assert status.elapsed == "00:05:00"
    assert status.max_rss == "1024K"
    assert status.resource_metrics == {
        "elapsed": "00:05:00",
        "max_rss": "1024K",
        "ave_rss": "512K",
        "alloc_tres": "cpu=2,mem=4G",
    }
    tasks = gateway.get_array_task_results("12345")
    assert tasks == [
        {
            "task_id": 0,
            "job_id": "12345_0",
            "state": "COMPLETED",
            "status": "succeeded",
            "exit_code": 0,
            "elapsed": "00:04:30",
            "max_rss": "900K",
            "resource_metrics": {
                "elapsed": "00:04:30",
                "max_rss": "900K",
                "ave_rss": "450K",
                "alloc_tres": "cpu=1,mem=2G",
            },
            "accounting": {
                "elapsed": "00:04:30",
                "max_rss": "900K",
                "ave_rss": "450K",
                "alloc_tres": "cpu=1,mem=2G",
            },
        },
        {
            "task_id": 1,
            "job_id": "12345_1",
            "state": "FAILED",
            "status": "failed",
            "exit_code": 1,
            "elapsed": "00:03:30",
            "max_rss": "800K",
            "resource_metrics": {
                "elapsed": "00:03:30",
                "max_rss": "800K",
                "ave_rss": "400K",
                "alloc_tres": "cpu=1,mem=2G",
            },
            "accounting": {
                "elapsed": "00:03:30",
                "max_rss": "800K",
                "ave_rss": "400K",
                "alloc_tres": "cpu=1,mem=2G",
            },
        },
    ]
    jobs = gateway.list_jobs(limit=10, offset=0)
    assert [job.job_id for job in jobs] == ["12345", "12346"]
    assert gateway.health().status == "healthy"
    with pytest.raises(SlurmGatewayError) as cancellation:
        gateway.cancel_job("12345")
    assert cancellation.value.code == "SLURM_CANCELLATION_PENDING"

    log_dir = tmp_path / "workspace" / "run_001" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "12345.out").write_text("master stdout\n", encoding="utf-8")
    (log_dir / "12345_0.out").write_text("task zero stdout\n", encoding="utf-8")
    (log_dir / "12345_1.err").write_text("task one stderr\n", encoding="utf-8")
    logs = gateway.fetch_logs("12345")
    assert logs.logs == "master stdout\n"
    assert logs.array_task_logs is not None
    assert logs.array_task_logs[0]["stdout"] == "task zero stdout\n"
    assert logs.array_task_logs[1]["stderr"] == "task one stderr\n"

    command_records = [
        json.loads(line) for line in command_log.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    assert {record["program"] for record in command_records} == {"sbatch", "squeue", "sacct", "scancel"}
    assert all(isinstance(arg, str) and "\n" not in arg for record in command_records for arg in record["argv"])
    assert any("--array=0-1%2" in record["argv"] for record in command_records if record["program"] == "sbatch")


class _ExitedProcessOverPipes:
    """Popen stand-in over real pipe read ends whose process has already exited (#2583)."""

    def __init__(self, stdout_fd: int, stderr_fd: int, on_poll=None) -> None:
        self.args = ["sbatch"]
        self.returncode = 0
        self.stdout = os.fdopen(stdout_fd, "rb")
        self.stderr = os.fdopen(stderr_fd, "rb")
        self._on_poll = on_poll

    def poll(self) -> int:
        if self._on_poll is not None:
            self._on_poll()
        return 0

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        return 0

    def kill(self) -> None:
        pass

    def close(self) -> None:
        self.stdout.close()
        self.stderr.close()


def test_communicate_bounded_drains_pipe_after_process_exit(tmp_path: Path) -> None:
    # Shape B of #2583: the child already exited with >1 read chunk still in the pipe.
    out_r, out_w = os.pipe()
    err_r, err_w = os.pipe()
    process = _ExitedProcessOverPipes(out_r, err_r)
    try:
        # One write into an empty pipe; split writes would block on macOS's 16 KiB default pipe.
        assert os.write(out_w, b"x" * 20000) == 20000
        assert os.write(err_w, b"sbatch: warning\n") == len(b"sbatch: warning\n")
        os.close(out_w)
        os.close(err_w)

        stdout, stderr, truncated = _gateway(tmp_path)._communicate_bounded(process, timeout_seconds=10)
    finally:
        process.close()

    assert len(stdout) == 20000
    assert stderr == b"sbatch: warning\n"
    assert truncated == {"stdout": False, "stderr": False}


def test_communicate_bounded_keeps_output_written_during_idle_wait(tmp_path: Path) -> None:
    # Shape A of #2583: sbatch prints its only line and exits while the reader's select is idle.
    out_r, out_w = os.pipe()
    err_r, err_w = os.pipe()
    lock = threading.Lock()
    done = False

    def write_and_close() -> None:
        nonlocal done
        with lock:
            if done:
                return
            done = True
            os.write(out_w, b"Submitted batch job 4242\n")
            os.write(err_w, b"sbatch: warning\n")
            os.close(out_w)
            os.close(err_w)

    # poll() reproduces the pre-fix window; the fixed reader never polls, so the Timer delivers.
    process = _ExitedProcessOverPipes(out_r, err_r, on_poll=write_and_close)
    timer = threading.Timer(1.0, write_and_close)
    timer.start()
    gateway = _gateway(tmp_path)
    try:
        stdout, stderr, truncated = gateway._communicate_bounded(process, timeout_seconds=10)
    finally:
        timer.cancel()
        timer.join()
        write_and_close()
        process.close()

    assert stdout == b"Submitted batch job 4242\n"
    assert stderr == b"sbatch: warning\n"
    assert truncated == {"stdout": False, "stderr": False}
    assert gateway._parse_sbatch_job_id(stdout.decode()) == "4242"


def test_communicate_bounded_deadline_kills_silent_process(tmp_path: Path) -> None:
    with subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as process:
        started = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            _gateway(tmp_path)._communicate_bounded(process, timeout_seconds=1)
        elapsed = time.monotonic() - started
        assert process.returncode is not None

    assert elapsed < 5


def test_communicate_bounded_truncates_at_capture_limit(tmp_path: Path) -> None:
    size = MAX_SLURM_COMMAND_OUTPUT_BYTES + 10000
    with subprocess.Popen(
        [sys.executable, "-c", f"import sys; sys.stdout.buffer.write(b'x' * {size}); sys.stdout.flush()"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as process:
        started = time.monotonic()
        stdout, _stderr, truncated = _gateway(tmp_path)._communicate_bounded(process, timeout_seconds=30)
        elapsed = time.monotonic() - started
        assert process.returncode is not None

    assert len(stdout) == MAX_SLURM_COMMAND_OUTPUT_BYTES
    assert truncated["stdout"] is True
    # The killed child's pipes hit EOF, so the reader returns well before the deadline.
    assert elapsed < 5


def test_communicate_bounded_run_command_returns_full_output_via_popen(tmp_path: Path) -> None:
    # Guard: a patched subprocess.run would route through _run_command_via_subprocess_run instead.
    assert subprocess.run is real_backend._ORIGINAL_SUBPROCESS_RUN
    gateway = _gateway(tmp_path)

    large = gateway._run_command([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'x' * 20000)"])
    assert large.returncode == 0
    assert len(large.stdout) == 20000

    submitted = gateway._run_command([sys.executable, "-c", "print('Submitted batch job 4242')"])
    assert gateway._parse_sbatch_job_id(submitted.stdout) == "4242"


def test_single_task_array_submits_real_array_and_parses_task_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        commands.append(command)
        executable = Path(command[0]).name
        if executable == "sbatch":
            return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 12345\n", stderr="")
        if executable == "sacct":
            return subprocess.CompletedProcess(
                command,
                0,
                stdout="12345_0|COMPLETED|0:0|00:01:00|256K|128K|cpu=1,mem=1G\n",
                stderr="",
            )
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    gateway = _gateway(tmp_path)

    record = gateway.submit_job_array(
        job_type="run_shud_forecast_array",
        cycle_id="cycle_001",
        stage_name="forecast",
        tasks=[_fake_array_task("run_001", "model_001")],
    )
    tasks = gateway.get_array_task_results(record.job_id)

    assert any("--array=0-0%1" in command for command in commands if Path(command[0]).name == "sbatch")
    assert tasks[0]["task_id"] == 0
    assert tasks[0]["status"] == "succeeded"


def _write_fake_slurm_binary(path: Path, command_log: Path) -> None:
    path.write_text(
        f"""#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path

program = Path(sys.argv[0]).name
argv = sys.argv[1:]
Path({str(command_log)!r}).open("a", encoding="utf-8").write(json.dumps({{"program": program, "argv": argv}}) + "\\n")
if argv == ["--version"]:
    print("slurm 24.05.0")
    sys.exit(0)
if program == "sbatch":
    print("Submitted batch job 12345")
elif program == "sacct" and "--format=JobID,State,ExitCode,Start,End,Elapsed,MaxRSS,AveRSS,AllocTRES" in argv:
    print("12345|CANCELLED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00|00:05:00|1024K|512K|cpu=2,mem=4G")
    print("12345_0|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00|00:04:30|900K|450K|cpu=1,mem=2G")
    print("12345_1|FAILED|1:0|2026-05-08T12:00:00|2026-05-08T12:04:00|00:03:30|800K|400K|cpu=1,mem=2G")
elif program == "sacct" and "--format=JobID,State,ExitCode,Start,End" in argv:
    print("12345|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00")
    print("12345_0|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00")
    print("12345_1|FAILED|1:0|2026-05-08T12:00:00|2026-05-08T12:04:00")
elif program == "sacct" and "--format=JobID,State,ExitCode,Elapsed,MaxRSS,AveRSS,AllocTRES" in argv:
    print("12345|COMPLETED|0:0|00:05:00|1024K|512K|cpu=2,mem=4G")
    print("12345_0|COMPLETED|0:0|00:04:30|900K|450K|cpu=1,mem=2G")
    print("12345_1|FAILED|1:0|00:03:30|800K|400K|cpu=1,mem=2G")
elif program == "sacct" and "--format=JobID,State,ExitCode" in argv:
    print("12345|COMPLETED|0:0")
    print("12345_0|COMPLETED|0:0")
    print("12345_1|FAILED|1:0")
elif program == "sacct":
    print("12345|run_001|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00")
    print("12346|run_002|RUNNING|0:0|2026-05-08T12:00:00|")
elif program == "sinfo":
    print("slurm 24.05.0")
elif program == "squeue":
    sys.exit(0)
elif program == "scancel":
    sys.exit(0)
else:
    sys.exit(2)
""",
        encoding="utf-8",
    )
    path.chmod(0o755)


def _fake_array_task(run_id: str, model_id: str) -> dict[str, str]:
    return {
        "run_id": run_id,
        "model_id": model_id,
        "basin_version_id": "basin_v1",
        "river_network_version_id": "rnv_v1",
        "source_id": "GFS",
        "cycle_time": "2026-05-08T12:00:00Z",
    }


def test_submit_job_array_honors_scheduler_budget_below_resource_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 12345\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    gateway = _gateway(tmp_path)
    tasks = [_fake_array_task(f"run_{index}", f"model_{index}") for index in range(4)]

    record = gateway.submit_job_array(
        job_type="run_shud_forecast_array",
        cycle_id="cycle_001",
        stage_name="forecast",
        tasks=tasks,
        manifest={"max_concurrent": 2},
    )

    assert record.manifest["max_concurrent"] == 2
    assert any("--array=0-3%2" in command for command in commands)


@pytest.mark.parametrize("value", [0, True, "2", "2 --array=0-999"])
def test_submit_job_array_rejects_invalid_scheduler_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    value: object,
) -> None:
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 12345\n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    gateway = _gateway(tmp_path)

    with pytest.raises(SlurmValidationError, match="max_concurrent"):
        gateway.submit_job_array(
            job_type="run_shud_forecast_array",
            cycle_id="cycle_001",
            stage_name="forecast",
            tasks=[_fake_array_task("run_001", "model_001")],
            manifest={"max_concurrent": value},
        )
    assert commands == []


def _production_gateway(tmp_path: Path) -> RealSlurmGateway:
    return RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir="infra/sbatch",
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            job_type_templates=dict(DEFAULT_JOB_TYPE_TEMPLATES),
            workspace_dir=str(tmp_path / "workspace"),
        )
    )


def _production_manifest(tmp_path: Path, job_type: str) -> dict[str, object]:
    analysis_job_types = {
        "run_shud_analysis",
        "parse_analysis_output",
        "save_state_snapshot",
    }
    return {
        "run_id": "run_001",
        "model_id": "model_001",
        "basin_id": "basin_001",
        "basin_version_id": "basin_001",
        "river_network_version_id": "river_001",
        "job_type": job_type,
        "stage": job_type,
        "stage_name": job_type,
        "cycle_id": "cycle_001",
        "source_id": "ERA5" if job_type.startswith("analysis") or job_type in analysis_job_types else "GFS",
        "cycle_time": "2026-05-12T00:00:00Z",
        "start_time": "2026-05-12T00:00:00Z",
        "end_time": "2026-05-13T00:00:00Z",
        "segment_count": 2,
        "model_package_uri": "models/model_001/package",
        "forcing_version_id": "forcing_001",
        "forcing_package_uri": "forcing/package",
        "run_manifest_uri": "runs/run_001/input/manifest.json",
        "output_uri": "runs/run_001/output/",
        "log_uri": "runs/run_001/logs/",
        "workspace_dir": str(tmp_path / "workspace"),
        "object_store_root": str(tmp_path / "object-store"),
        "object_store_prefix": "prod",
        "year": 1993,
        "manifest_index_path": str(tmp_path / "manifest_index.json"),
    }


def _write_active_rollback_binding(tmp_path: Path) -> dict[str, object]:
    import hashlib
    import sys

    from packages.common.rollback_execution_binding import (
        ROLLBACK_EXECUTION_BINDING_SCHEMA_VERSION,
        binding_id_for,
        rollback_execution_artifact_root,
        seal_rollback_python_source_tree,
        write_rollback_execution_binding,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    journal = tmp_path / "journal"
    journal.mkdir(exist_ok=True)
    receipt_id = "a" * 64
    generation = "d" * 40
    retained = rollback_execution_artifact_root(workspace, receipt_id, generation)
    retained.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    retained.parent.chmod(0o700)
    source = retained / "source"
    source.mkdir(parents=True)
    (source / "bound_sentinel.py").write_text("GENERATION = 'A'\n", encoding="utf-8")
    seal_rollback_python_source_tree(source)
    runtime = retained / "runtime" / "bin" / "python"
    runtime.parent.mkdir(parents=True)
    runtime.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} \"$@\"\n", encoding="utf-8")
    runtime.chmod(0o500)
    runtime_library = retained / "runtime" / "lib" / "python-test" / "site.py"
    runtime_library.parent.mkdir(parents=True)
    runtime_library.write_text("VALUE = 'retained'\n", encoding="utf-8")
    runtime_library.chmod(0o400)
    for directory in (
        runtime_library.parent,
        runtime_library.parent.parent,
        runtime.parent,
        runtime.parent.parent,
    ):
        directory.chmod(0o500)
    retained.chmod(0o500)
    metadata = journal.stat()
    now = "2026-07-23T12:00:00Z"
    binding: dict[str, object] = {
        "schema_version": ROLLBACK_EXECUTION_BINDING_SCHEMA_VERSION,
        "binding_id": "",
        "status": "active",
        "preparation_receipt_id": receipt_id,
        "journal_root_identity": {
            "path_digest": hashlib.sha256(str(journal).encode()).hexdigest(),
            "device": metadata.st_dev,
            "inode": metadata.st_ino,
        },
        "scheduler_lease_identity": {
            "backend": "file",
            "lock_path_digest": "b" * 64,
            "workspace_root_digest": "c" * 64,
        },
        "workspace_root": str(workspace),
        "lock_path": str(workspace / "scheduler" / "production-scheduler.lock"),
        "target_writer_generation": generation,
        "target_python_runtime": str(runtime),
        "target_python_source_root": str(source),
        "writer_repository_root": str(tmp_path / "rollback-checkout"),
        "created_at": now,
        "updated_at": now,
    }
    binding["binding_id"] = binding_id_for(binding)
    return write_rollback_execution_binding(workspace, binding)


def _count_active_binding_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, int]:
    from services.slurm_gateway import real_backend as real_backend_module

    calls = {"read": 0, "validate": 0}
    real_read = real_backend_module.read_rollback_execution_binding
    real_validate = real_backend_module.validate_rollback_execution_binding

    def counted_read(*args, **kwargs):
        calls["read"] += 1
        return real_read(*args, **kwargs)

    def counted_validate(*args, **kwargs):
        calls["validate"] += 1
        return real_validate(*args, **kwargs)

    monkeypatch.setattr(real_backend_module, "read_rollback_execution_binding", counted_read)
    monkeypatch.setattr(real_backend_module, "validate_rollback_execution_binding", counted_validate)
    return calls


def test_round22_active_binding_rejects_owner_writable_retention_generation(
    tmp_path: Path,
) -> None:
    from packages.common.rollback_execution_binding import (
        RollbackExecutionBindingError,
        read_rollback_execution_binding,
    )

    binding = _write_active_rollback_binding(tmp_path)
    retention_generation = Path(str(binding["target_python_source_root"])).parent
    retention_generation.chmod(0o700)

    with pytest.raises(
        RollbackExecutionBindingError,
        match="artifact has unsafe ownership or mode",
    ):
        read_rollback_execution_binding(tmp_path / "workspace", required=True)


@pytest.mark.parametrize(
    "tamper",
    ["nested_file_writable", "nested_directory_writable", "nested_symlink", "nested_fifo"],
)
def test_round23_active_binding_nested_runtime_tamper_is_zero_submit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tamper: str,
) -> None:
    binding = _write_active_rollback_binding(tmp_path)
    runtime_root = Path(str(binding["target_python_runtime"])).parent.parent
    library_directory = runtime_root / "lib" / "python-test"
    library_file = library_directory / "site.py"
    if tamper == "nested_file_writable":
        library_file.chmod(0o600)
    elif tamper == "nested_directory_writable":
        library_directory.chmod(0o700)
    else:
        library_directory.chmod(0o700)
        tampered_entry = library_directory / ("alias.py" if tamper == "nested_symlink" else "pipe")
        if tamper == "nested_symlink":
            tampered_entry.symlink_to(library_file)
        else:
            if not hasattr(os, "mkfifo"):
                pytest.skip("FIFO creation is unavailable on this platform")
            os.mkfifo(tampered_entry)
        library_directory.chmod(0o500)
    commands: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda command, **_kwargs: commands.append(command))
    gateway = _production_gateway(tmp_path)

    with pytest.raises(ManifestValidationError, match="Active rollback execution binding is invalid"):
        gateway.submit_job(
            SubmitJobRequest(
                run_id="run_001",
                model_id="model_001",
                job_type="run_shud_analysis",
                manifest=_production_manifest(tmp_path, "run_shud_analysis"),
            )
        )
    assert commands == []


def test_round21_active_binding_real_submit_job_captures_and_validates_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    binding = _write_active_rollback_binding(tmp_path)
    for key, value in {
        "PATH": str(tmp_path / "hostile-path"),
        "PYTHONPATH": str(tmp_path / "hostile-pythonpath"),
        "PYTHONHOME": str(tmp_path / "hostile-pythonhome"),
        "VIRTUAL_ENV": str(tmp_path / "hostile-venv"),
    }.items():
        monkeypatch.setenv(key, value)
    calls = _count_active_binding_validation(monkeypatch)
    commands: list[list[str]] = []
    scripts: list[str] = []

    def fake_run(command, **kwargs):
        del kwargs
        commands.append(command)
        scripts.append(Path(command[-1]).read_text(encoding="utf-8"))
        return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 12345\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    gateway = _production_gateway(tmp_path)
    manifest = _production_manifest(tmp_path, "run_shud_analysis")
    record = gateway.submit_job(
        SubmitJobRequest(
            run_id="run_001",
            model_id="model_001",
            job_type="run_shud_analysis",
            manifest=manifest,
        )
    )

    assert calls == {"read": 1, "validate": 1}
    assert len(commands) == 1 and Path(commands[0][0]).name == "sbatch"
    assert record.job_id == "12345"
    for field in ("target_python_runtime", "target_python_source_root"):
        assert record.manifest[field] == binding[field]
        assert str(binding[field]) in scripts[0]
    assert "unset PYTHONHOME" in scripts[0]
    assert "unset VIRTUAL_ENV" in scripts[0]
    expected_path = Path(str(binding["target_python_runtime"])).parent
    assert f"export PATH={expected_path}:/usr/local/bin:/usr/bin:/bin" in scripts[0]
    assert ":$PATH" not in scripts[0]
    assert "hostile-" not in scripts[0]


def test_round21_active_binding_real_submit_array_is_one_capture_and_exact_everywhere(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    binding = _write_active_rollback_binding(tmp_path)
    for key, value in {
        "PATH": str(tmp_path / "hostile-path"),
        "PYTHONPATH": str(tmp_path / "hostile-pythonpath"),
        "PYTHONHOME": str(tmp_path / "hostile-pythonhome"),
        "VIRTUAL_ENV": str(tmp_path / "hostile-venv"),
    }.items():
        monkeypatch.setenv(key, value)
    calls = _count_active_binding_validation(monkeypatch)
    commands: list[list[str]] = []
    scripts: list[str] = []

    def fake_run(command, **kwargs):
        del kwargs
        commands.append(command)
        scripts.append(Path(command[-1]).read_text(encoding="utf-8"))
        return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 22345\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    gateway = _production_gateway(tmp_path)
    tasks = [_fake_array_task("run_001", "model_001"), _fake_array_task("run_002", "model_002")]
    record = gateway.submit_job_array(
        job_type="run_shud_forecast_array",
        cycle_id="cycle_001",
        stage_name="forecast",
        tasks=tasks,
        manifest=_production_manifest(tmp_path, "run_shud_forecast_array"),
    )

    assert calls == {"read": 1, "validate": 1}
    assert len(commands) == 1
    assert commands[0][1] == "--array=0-1%2"
    assert record.job_id == "22345"
    persisted_tasks = json.loads(Path(record.manifest["manifest_index_path"]).read_text(encoding="utf-8"))
    assert len(persisted_tasks) == 2
    for field in ("target_python_runtime", "target_python_source_root"):
        assert record.manifest[field] == binding[field]
        assert all(task[field] == binding[field] for task in persisted_tasks)
        assert str(binding[field]) in scripts[0]
    assert "unset PYTHONHOME" in scripts[0]
    assert "unset VIRTUAL_ENV" in scripts[0]
    expected_path = Path(str(binding["target_python_runtime"])).parent
    assert f"export PATH={expected_path}:/usr/local/bin:/usr/bin:/bin" in scripts[0]
    assert ":$PATH" not in scripts[0]
    assert "hostile-" not in scripts[0]
    assert scripts[0].count('"$NHMS_TARGET_PYTHON_RUNTIME" - <<\'PY\'') == 2


@pytest.mark.parametrize("endpoint", ["single", "array"])
@pytest.mark.parametrize("field", ["target_python_runtime", "target_python_source_root"])
def test_round21_active_binding_submit_conflict_is_zero_sbatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    field: str,
) -> None:
    _write_active_rollback_binding(tmp_path)
    commands: list[list[str]] = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **_kwargs: commands.append(command),
    )
    gateway = _production_gateway(tmp_path)
    job_type = "run_shud_analysis" if endpoint == "single" else "run_shud_forecast_array"
    manifest = {**_production_manifest(tmp_path, job_type), field: str(tmp_path / "hostile")}

    with pytest.raises(ManifestValidationError, match="conflicts with the active rollback"):
        if endpoint == "single":
            gateway.submit_job(
                SubmitJobRequest(
                    run_id="run_001",
                    model_id="model_001",
                    job_type=job_type,
                    manifest=manifest,
                )
            )
        else:
            gateway.submit_job_array(
                job_type=job_type,
                cycle_id="cycle_001",
                stage_name="forecast",
                tasks=[_fake_array_task("run_001", "model_001")],
                manifest=manifest,
            )
    assert commands == []


@pytest.mark.parametrize("endpoint", ["single", "array"])
@pytest.mark.parametrize("key", ["PATH", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"])
def test_round21_active_binding_real_submit_rejects_hostile_bootstrap_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    key: str,
) -> None:
    _write_active_rollback_binding(tmp_path)
    commands: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda command, **_kwargs: commands.append(command))
    gateway = _production_gateway(tmp_path)
    job_type = "run_shud_analysis" if endpoint == "single" else "run_shud_forecast_array"
    manifest = {**_production_manifest(tmp_path, job_type), "slurm_env": {key: "/tmp/hostile"}}

    with pytest.raises(ManifestValidationError, match="protects Python bootstrap"):
        if endpoint == "single":
            gateway.submit_job(
                SubmitJobRequest(
                    run_id="run_001",
                    model_id="model_001",
                    job_type=job_type,
                    manifest=manifest,
                )
            )
        else:
            gateway.submit_job_array(
                job_type=job_type,
                cycle_id="cycle_001",
                stage_name="forecast",
                tasks=[_fake_array_task("run_001", "model_001")],
                manifest=manifest,
            )
    assert commands == []


@pytest.mark.parametrize("endpoint", ["single", "array"])
@pytest.mark.parametrize("key", ["PATH", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"])
def test_round21_no_binding_real_submit_preserves_bootstrap_env_compatibility(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    key: str,
) -> None:
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 32345\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    gateway = _production_gateway(tmp_path)
    job_type = "run_shud_analysis" if endpoint == "single" else "run_shud_forecast_array"
    manifest = {**_production_manifest(tmp_path, job_type), "slurm_env": {key: "/tmp/ordinary"}}
    if endpoint == "single":
        record = gateway.submit_job(
            SubmitJobRequest(
                run_id="run_001",
                model_id="model_001",
                job_type=job_type,
                manifest=manifest,
            )
        )
    else:
        record = gateway.submit_job_array(
            job_type=job_type,
            cycle_id="cycle_001",
            stage_name="forecast",
            tasks=[_fake_array_task("run_001", "model_001")],
            manifest=manifest,
        )
    assert record.job_id == "32345"
    assert record.manifest["slurm_env"][key] == "/tmp/ordinary"
    assert len(commands) == 1


def test_submit_job_parses_sbatch_stdout(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)
    calls: list[tuple[list[str], dict]] = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 12345\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    record = gateway.submit_job(
        SubmitJobRequest(run_id="run_001", model_id="model_001", job_type="run_shud_analysis")
    )

    assert record.job_id == "12345"
    assert record.status == SlurmJobStatus.SUBMITTED
    assert calls[0][0][0] == "sbatch"
    assert calls[0][1]["shell"] is False


@pytest.mark.parametrize("stage", ANALYSIS_STAGES)
def test_analysis_production_templates_submit_without_script_payload(monkeypatch, tmp_path, stage) -> None:
    gateway = _production_gateway(tmp_path)
    captured: dict[str, str] = {}

    def fake_run(command, **kwargs):
        del kwargs
        captured["script"] = Path(command[-1]).read_text(encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 12345\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    record = gateway.submit_job(
        SubmitJobRequest(
            run_id="run_001",
            model_id="model_001",
            job_type=stage.job_type,
            manifest={**_production_manifest(tmp_path, stage.job_type), "script": "echo ignored"},
        )
    )

    assert record.job_id == "12345"
    assert record.manifest["script"] == "echo ignored"
    assert "echo ignored" not in captured["script"]
    assert f"export NHMS_JOB_TYPE={stage.job_type}" in captured["script"]


def test_analysis_download_template_uses_configured_area(monkeypatch, tmp_path) -> None:
    gateway = _production_gateway(tmp_path)
    captured: dict[str, str] = {}

    def fake_run(command, **kwargs):
        del kwargs
        captured["script"] = Path(command[-1]).read_text(encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 12345\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    manifest = {
        **_production_manifest(tmp_path, "analysis_download_source_cycle"),
        "analysis_date": "2026-05-12",
        "analysis_start_time": "2026-05-12T00:00:00Z",
        "analysis_end_time": "2026-05-13T00:00:00Z",
        "analysis_date_range": "2026-05-12T00:00:00Z/2026-05-13T00:00:00Z",
        "era5_area": "45,80,5,135",
    }
    gateway.submit_job(
        SubmitJobRequest(
            run_id="run_001",
            model_id="model_001",
            job_type="analysis_download_source_cycle",
            manifest=manifest,
        )
    )

    assert 'nhms-era5 download --date "2026-05-12" --area "45,80,5,135"' in captured["script"]


def test_production_mapping_file_defaults_and_templates_are_complete() -> None:
    template_dir = Path("infra/sbatch")
    production_job_types = {stage.job_type for stage in (*M3_STAGES, *ANALYSIS_STAGES)}

    assert SlurmGatewaySettings().job_type_templates == DEFAULT_JOB_TYPE_TEMPLATES
    assert production_job_types.issubset(DEFAULT_JOB_TYPE_TEMPLATES)
    assert all((template_dir / DEFAULT_JOB_TYPE_TEMPLATES[job_type]).is_file() for job_type in production_job_types)


def test_job_type_template_mapping_file_matches_defaults_and_templates_exist() -> None:
    template_dir = Path("infra/sbatch")
    production_job_types = {stage.job_type for stage in (*M3_STAGES, *ANALYSIS_STAGES)}
    mapping = yaml.safe_load(Path("config/job_type_templates.yaml").read_text(encoding="utf-8"))

    assert DEFAULT_JOB_TYPE_TEMPLATES.items() <= mapping["job_type_templates"].items()
    assert production_job_types.issubset(mapping["job_type_templates"])
    assert all((template_dir / mapping["job_type_templates"][job_type]).is_file() for job_type in production_job_types)


def test_submit_job_accepts_nested_model_id_and_script_manifest(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        return subprocess.CompletedProcess([], 0, stdout="Submitted batch job 12345\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    record = gateway.submit_job(
        SubmitJobRequest(
            manifest={
                "run_id": "run_001",
                "stage": "run_shud_analysis",
                "model": {"model_id": "model_001"},
                "script": "#!/usr/bin/env bash\necho ok\n",
            }
        )
    )

    assert record.job_id == "12345"
    assert record.model_id == "model_001"
    assert record.manifest["model"]["model_id"] == "model_001"


@pytest.mark.parametrize(
    ("slurm_state", "expected"),
    [
        ("PENDING", SlurmJobStatus.SUBMITTED),
        ("REQUEUED", SlurmJobStatus.SUBMITTED),
        ("RUNNING", SlurmJobStatus.RUNNING),
        ("COMPLETED", SlurmJobStatus.SUCCEEDED),
        ("FAILED", SlurmJobStatus.FAILED),
        ("TIMEOUT", SlurmJobStatus.FAILED),
        ("NODE_FAIL", SlurmJobStatus.FAILED),
        ("OUT_OF_MEMORY", SlurmJobStatus.FAILED),
        ("CANCELLED", SlurmJobStatus.CANCELLED),
    ],
)
def test_sacct_state_parsing(monkeypatch, tmp_path, slurm_state, expected):
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del kwargs
        stdout = (
            "12345.batch|FAILED|1:0|2026-05-08T12:00:00|2026-05-08T12:01:00\n"
            f"12345|{slurm_state}|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00\n"
        )
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert gateway.get_job_status("12345").status == expected


@pytest.mark.parametrize(
    ("slurm_state", "expected_error_code"),
    [
        ("TIMEOUT", "SLURM_TIMEOUT"),
        ("NODE_FAIL", "NODE_FAILURE"),
        ("PREEMPTED", "NODE_FAILURE"),
        ("OUT_OF_MEMORY", "OUT_OF_MEMORY"),
        ("BOOT_FAIL", "NODE_FAILURE"),
        ("DEADLINE", "SLURM_DEADLINE"),
    ],
)
def test_failed_sacct_states_produce_stable_error_codes(
    monkeypatch,
    tmp_path,
    slurm_state: str,
    expected_error_code: str,
) -> None:
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del kwargs
        stdout = f"12345|{slurm_state}|1:0|2026-05-08T12:00:00|2026-05-08T12:05:00\n"
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    record = gateway.get_job_status("12345")

    assert record.status == SlurmJobStatus.FAILED
    assert record.error_code == expected_error_code
    assert record.manifest["slurm_raw_state"] == slurm_state


def test_timeout_produces_slurm_timeout_error_code(monkeypatch, tmp_path) -> None:
    _assert_slurm_state_error_code(monkeypatch, tmp_path, "TIMEOUT", "SLURM_TIMEOUT")


def test_node_fail_produces_node_failure_error_code(monkeypatch, tmp_path) -> None:
    _assert_slurm_state_error_code(monkeypatch, tmp_path, "NODE_FAIL", "NODE_FAILURE")


def test_preempted_produces_node_failure_error_code(monkeypatch, tmp_path) -> None:
    _assert_slurm_state_error_code(monkeypatch, tmp_path, "PREEMPTED", "NODE_FAILURE")


def test_out_of_memory_produces_out_of_memory_error_code(monkeypatch, tmp_path) -> None:
    _assert_slurm_state_error_code(monkeypatch, tmp_path, "OUT_OF_MEMORY", "OUT_OF_MEMORY")


def test_unknown_terminal_produces_slurm_job_failed_error_code(monkeypatch, tmp_path) -> None:
    # REVOKED is federation-only and deliberately unmapped, so it witnesses the
    # generic unknown code now that BOOT_FAIL maps to NODE_FAILURE.
    _assert_slurm_state_error_code(monkeypatch, tmp_path, "REVOKED", "SLURM_JOB_FAILED")


def test_cancelled_state_does_not_produce_error_code(monkeypatch, tmp_path) -> None:
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del kwargs
        stdout = "12345|CANCELLED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00\n"
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    record = gateway.get_job_status("12345")

    assert record.status == SlurmJobStatus.CANCELLED
    assert record.error_code is None
    assert record.manifest["slurm_raw_state"] == "CANCELLED"


def test_slurm_error_codes_align_with_retry_sets() -> None:
    assert "SLURM_TIMEOUT" in TRANSIENT_ERROR_CODES
    assert "NODE_FAILURE" in TRANSIENT_ERROR_CODES
    assert "SLURM_DEADLINE" in TRANSIENT_ERROR_CODES
    assert "OUT_OF_MEMORY" in NON_TRANSIENT_ERROR_CODES
    assert "OUT_OF_MEMORY" not in TRANSIENT_ERROR_CODES
    assert "SLURM_JOB_FAILED" not in TRANSIENT_ERROR_CODES
    assert "SLURM_JOB_FAILED" not in NON_TRANSIENT_ERROR_CODES
    # Transient membership has a second surface (scheduler_state_types
    # .TRANSIENT_RETRY_REASON_CODES); it is pinned in tests/test_retry.py, which
    # already owns that import, so this file stays scoped to retry.py.


@pytest.mark.parametrize(
    ("raw_state", "expected_error_code"),
    [
        ("TIMEOUT", "SLURM_TIMEOUT"),
        ("NODE_FAIL", "NODE_FAILURE"),
        ("PREEMPTED", "NODE_FAILURE"),
        ("BOOT_FAIL", "NODE_FAILURE"),
        ("OUT_OF_MEMORY", "OUT_OF_MEMORY"),
        ("DEADLINE", "SLURM_DEADLINE"),
        # Deliberately unmapped terminal forms: REVOKED is federation-only and
        # SPECIAL_EXIT is unobserved on this control plane, so both fall through to
        # the generic unknown code that waits for operator adjudication.
        ("REVOKED", "SLURM_JOB_FAILED"),
        ("SPECIAL_EXIT", "SLURM_JOB_FAILED"),
        ("FAILED", "SLURM_JOB_FAILED"),
        ("!! not a state", "SLURM_JOB_FAILED"),
        # An empty or whitespace-only State field is the same "unrecognisable state"
        # class as illegal characters: it normalizes to UNKNOWN and takes the
        # fallback code instead of raising out of the parse legs.
        ("", "SLURM_JOB_FAILED"),
        ("   ", "SLURM_JOB_FAILED"),
    ],
)
def test_map_slurm_error_code_maps_every_terminal_state(raw_state: str, expected_error_code: str) -> None:
    assert map_slurm_error_code(raw_state) == expected_error_code


@pytest.mark.parametrize("raw_state", ["", "   "])
def test_normalize_slurm_state_treats_empty_state_as_unknown(raw_state: str) -> None:
    assert _normalize_slurm_state(raw_state) == "UNKNOWN"


def test_parse_sacct_status_empty_state_converges_to_unknown(tmp_path) -> None:
    gateway = _gateway(tmp_path)

    record = gateway._parse_sacct_status(
        "12345||1:0|2026-05-08T12:00:00|2026-05-08T12:05:00\n",
        "12345",
    )

    assert record.manifest["slurm_raw_state"] == "UNKNOWN"
    assert record.status == SlurmJobStatus.FAILED


def test_parse_sacct_list_empty_state_converges_to_unknown(tmp_path) -> None:
    gateway = _gateway(tmp_path)

    records = gateway._parse_sacct_list(
        "12345|nhms_forecast|   |1:0|2026-05-08T12:00:00|2026-05-08T12:05:00\n",
    )

    assert [record.manifest["slurm_raw_state"] for record in records] == ["UNKNOWN"]
    assert records[0].status == SlurmJobStatus.FAILED


def test_array_member_aggregation_empty_state_converges_to_unknown(tmp_path) -> None:
    gateway = _gateway(tmp_path)

    record = gateway._parse_sacct_status(
        "12345_0||1:0|2026-05-08T12:00:00|2026-05-08T12:05:00\n"
        "12345_1|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:04:00\n",
        "12345",
    )

    assert record.manifest["slurm_raw_state"] == "UNKNOWN"
    assert record.status == SlurmJobStatus.FAILED


def test_boot_fail_maps_to_failed_without_unmapped_warning(tmp_path, caplog) -> None:
    gateway = _gateway(tmp_path)

    with caplog.at_level(logging.WARNING, logger="services.slurm_gateway.real_backend"):
        status = gateway._map_slurm_state("BOOT_FAIL")

    assert status == SlurmJobStatus.FAILED
    assert [record for record in caplog.records if "Unmapped Slurm state" in record.getMessage()] == []


def test_array_task_results_parse_task_lines_only(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        calls.append(command)
        stdout = "\n".join(
            [
                "12345|COMPLETED|0:0|00:02:00|1024K|512K|cpu=2,mem=4G",
                "12345.batch|COMPLETED|0:0|00:02:00|1024K|512K|cpu=2,mem=4G",
                "12345_0|COMPLETED|0:0|00:01:00|256K|128K|cpu=1,mem=1G",
                "12345_1|FAILED|1:0|00:01:30|512K|256K|cpu=1,mem=1G",
                "12345_1.batch|FAILED|1:0|00:01:30|512K|256K|cpu=1,mem=1G",
                "12345.extern|COMPLETED|0:0|00:02:00|1024K|512K|cpu=2,mem=4G",
            ]
        )
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert gateway.get_array_task_results("12345") == [
        {
            "task_id": 0,
            "job_id": "12345_0",
            "state": "COMPLETED",
            "status": "succeeded",
            "exit_code": 0,
            "elapsed": "00:01:00",
            "max_rss": "256K",
            "resource_metrics": {
                "elapsed": "00:01:00",
                "max_rss": "256K",
                "ave_rss": "128K",
                "alloc_tres": "cpu=1,mem=1G",
            },
            "accounting": {
                "elapsed": "00:01:00",
                "max_rss": "256K",
                "ave_rss": "128K",
                "alloc_tres": "cpu=1,mem=1G",
            },
        },
        {
            "task_id": 1,
            "job_id": "12345_1",
            "state": "FAILED",
            "status": "failed",
            "exit_code": 1,
            "elapsed": "00:01:30",
            "max_rss": "512K",
            "resource_metrics": {
                "elapsed": "00:01:30",
                "max_rss": "512K",
                "ave_rss": "256K",
                "alloc_tres": "cpu=1,mem=1G",
            },
            "accounting": {
                "elapsed": "00:01:30",
                "max_rss": "512K",
                "ave_rss": "256K",
                "alloc_tres": "cpu=1,mem=1G",
            },
        },
    ]
    assert "--format=JobID,State,ExitCode,Elapsed,MaxRSS,AveRSS,AllocTRES" in calls[0]
    assert "--jobs=12345" in calls[0]


def _array_status_gateway(monkeypatch, tmp_path, stdout: str) -> RealSlurmGateway:
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return gateway


def test_get_job_status_array_all_completed_aggregates_to_succeeded(monkeypatch, tmp_path):
    stdout = "\n".join(
        [
            "6031_0|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00|00:05:00",
            "6031_0.batch|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00|00:05:00",
            "6031_1|COMPLETED|0:0|2026-05-08T12:01:00|2026-05-08T12:06:00|00:05:00",
            "6031_1.batch|COMPLETED|0:0|2026-05-08T12:01:00|2026-05-08T12:06:00|00:05:00",
        ]
    )
    gateway = _array_status_gateway(monkeypatch, tmp_path, stdout)
    assert gateway.get_job_status("6031").status == SlurmJobStatus.SUCCEEDED


def test_get_job_status_array_partial_failure_aggregates_to_failed(monkeypatch, tmp_path):
    stdout = "\n".join(
        [
            "6031_0|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00|00:05:00",
            "6031_1|FAILED|1:0|2026-05-08T12:01:00|2026-05-08T12:03:00|00:02:00",
        ]
    )
    gateway = _array_status_gateway(monkeypatch, tmp_path, stdout)
    record = gateway.get_job_status("6031")
    assert record.status == SlurmJobStatus.FAILED


def test_get_job_status_array_running_member_keeps_parent_running(monkeypatch, tmp_path):
    stdout = "\n".join(
        [
            "6031_0|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00|00:05:00",
            "6031_1|RUNNING|0:0|2026-05-08T12:01:00||",
        ]
    )
    gateway = _array_status_gateway(monkeypatch, tmp_path, stdout)
    assert gateway.get_job_status("6031").status == SlurmJobStatus.RUNNING


def test_get_job_status_array_terminal_parent_does_not_hide_running_member(monkeypatch, tmp_path):
    stdout = "\n".join(
        [
            "6031|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00|00:05:00",
            "6031_0|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00|00:05:00",
            "6031_1|RUNNING|0:0|2026-05-08T12:01:00||",
        ]
    )
    gateway = _array_status_gateway(monkeypatch, tmp_path, stdout)
    assert gateway.get_job_status("6031").status == SlurmJobStatus.RUNNING


def test_get_job_status_array_waits_for_all_expected_member_rows(monkeypatch, tmp_path):
    stdout = "\n".join(
        [
            "6031|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00|00:05:00",
            "6031_0|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00|00:05:00",
        ]
    )
    gateway = _array_status_gateway(monkeypatch, tmp_path, stdout)
    now = datetime.now(UTC)
    gateway._jobs["6031"] = SlurmJobRecord(
        job_id="6031",
        run_id="array-run",
        model_id="shud",
        status=SlurmJobStatus.RUNNING,
        submitted_at=now,
        updated_at=now,
        manifest={"array_task_count": 2},
    )
    assert gateway.get_job_status("6031").status == SlurmJobStatus.RUNNING


def test_get_job_status_array_pending_master_is_submitted(monkeypatch, tmp_path):
    stdout = "6031_[0-1]|PENDING|0:0|||\n"
    gateway = _array_status_gateway(monkeypatch, tmp_path, stdout)
    assert gateway.get_job_status("6031").status == SlurmJobStatus.SUBMITTED


def test_get_job_status_array_all_cancelled_aggregates_to_cancelled(monkeypatch, tmp_path):
    stdout = "\n".join(
        [
            "6031_0|CANCELLED|0:0|2026-05-08T12:00:00|2026-05-08T12:02:00|00:02:00",
            "6031_1|CANCELLED|0:0|2026-05-08T12:00:00|2026-05-08T12:02:00|00:02:00",
        ]
    )
    gateway = _array_status_gateway(monkeypatch, tmp_path, stdout)
    assert gateway.get_job_status("6031").status == SlurmJobStatus.CANCELLED


def test_get_job_status_missing_job_still_raises_not_found(monkeypatch, tmp_path):
    gateway = _array_status_gateway(monkeypatch, tmp_path, "")
    with pytest.raises(SlurmJobNotFoundError):
        gateway.get_job_status("6031")


def test_get_job_status_non_array_exact_match_unchanged(monkeypatch, tmp_path):
    stdout = "\n".join(
        [
            "6029|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00|00:05:00",
            "6029.batch|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00|00:05:00",
        ]
    )
    gateway = _array_status_gateway(monkeypatch, tmp_path, stdout)
    assert gateway.get_job_status("6029").status == SlurmJobStatus.SUCCEEDED


@pytest.mark.parametrize(
    "manifest_update",
    [
        {"object_store_prefix": "safe;rm"},
        {"object_store_prefix": "x" * 4097},
    ],
)
def test_manifest_export_values_reject_shell_meta_and_unbounded_strings(
    monkeypatch,
    tmp_path,
    manifest_update,
):
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for unsafe manifests")

    monkeypatch.setattr(subprocess, "run", fake_run)

    manifest = {"run_id": "run_001", "model_id": "model_001", "job_type": "run_shud_analysis"}
    manifest.update(manifest_update)
    with pytest.raises(ManifestValidationError):
        gateway.submit_job(SubmitJobRequest(**manifest))


def test_manifest_export_quote_breakout_is_shell_quoted_before_sbatch(monkeypatch, tmp_path):
    gateway = _production_gateway(tmp_path)
    captured: dict[str, str] = {}

    def fake_run(command, **kwargs):
        del kwargs
        captured["script"] = Path(command[-1]).read_text(encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 12345\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    record = gateway.submit_job(
        SubmitJobRequest(
            run_id="run_001",
            model_id="model_001",
            job_type="convert_canonical",
            manifest={
                **_production_manifest(tmp_path, "convert_canonical"),
                "object_store_prefix": 'prod" PYTHONPATH=/tmp/evil #',
                "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
            },
        )
    )

    assert record.job_id == "12345"
    assert "PYTHONPATH=/tmp/evil #" in captured["script"]
    assert 'export OBJECT_STORE_PREFIX="prod" PYTHONPATH=/tmp/evil #' not in captured["script"]
    assert 'export OBJECT_STORE_PREFIX=\'prod" PYTHONPATH=/tmp/evil #\'' in captured["script"]


def test_submit_job_rejects_secret_quote_breakout_before_sbatch(monkeypatch, tmp_path):
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for secret breakout values")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.submit_job(
            SubmitJobRequest(
                run_id="run_001",
                model_id="model_001",
                job_type="convert_canonical",
                manifest={
                    **_production_manifest(tmp_path, "convert_canonical"),
                    "object_store_prefix": 'prod" SECRET_TOKEN=supersecret #',
                    "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
                },
            )
        )

    details = json.dumps(exc_info.value.details)
    assert "supersecret" not in details
    assert "SECRET_TOKEN" not in details


@pytest.mark.parametrize(
    "resource_update",
    [
        {"partition": "compute --account=vip"},
        {"partition": "-compute"},
        {"partition": 'compute"breakout'},
        {"partition": "compute#debug"},
        {"partition": "compute\\debug"},
        {"account": "friends --qos=high"},
        {"nodes": "1 --exclusive"},
        {"nodes": 0},
        {"nodes": 129},
        {"ntasks": "1 --exclusive"},
        {"ntasks": 0},
        {"ntasks": 4097},
        {"cpus_per_task": "1 --hint=nomultithread"},
        {"cpus_per_task": 0},
        {"cpus_per_task": 257},
        {"memory_gb": "8 --mem-per-cpu=8G"},
        {"memory_gb": 0},
        {"memory_gb": 4097},
        {"walltime": "01:00:00 --qos=high"},
        {"walltime": "01:61:00"},
        {"walltime": '01:00:00"'},
        {"walltime": "31-00:00:00"},
        {"walltime": "00:00:00"},
        {"max_concurrent": "2 --array=0-999"},
        {"max_concurrent": 0},
        {"max_concurrent": 10001},
        {"shud_threads": "8 --export=ALL"},
        {"shud_threads": 0},
        {"shud_threads": 257},
    ],
)
def test_resource_profile_directive_values_reject_injection_before_sbatch(
    monkeypatch,
    tmp_path,
    resource_update,
):
    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir="infra/sbatch",
            resource_profiles_path=str(_write_resource_profiles_with_update(tmp_path, resource_update)),
            job_type_templates=dict(DEFAULT_JOB_TYPE_TEMPLATES),
            workspace_dir=str(tmp_path / "workspace"),
        )
    )

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for invalid resource profiles")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ConfigurationError) as exc_info:
        gateway.submit_job(
            SubmitJobRequest(
                run_id="run_001",
                model_id="model_001",
                job_type="convert_canonical",
                manifest={
                    **_production_manifest(tmp_path, "convert_canonical"),
                    "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
                },
            )
        )

    details = json.dumps(exc_info.value.details)
    assert "--" not in details
    assert "exclusive" not in details
    assert "breakout" not in details


@pytest.mark.parametrize(
    "collision_key",
    [
        "run_id",
        "workspace_dir",
        "stage_name",
        "cycle_id",
        "object_store_root",
        "object_store_prefix",
        "manifest_index_path",
        "custom_metadata",
    ],
)
def test_resource_profile_closed_schema_rejects_manifest_context_collision_before_sbatch(
    monkeypatch,
    tmp_path,
    collision_key,
):
    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir="infra/sbatch",
            resource_profiles_path=str(_write_resource_profiles_with_update(tmp_path, {collision_key: "override"})),
            job_type_templates=dict(DEFAULT_JOB_TYPE_TEMPLATES),
            workspace_dir=str(tmp_path / "workspace"),
        )
    )

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for invalid resource profiles")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ConfigurationError) as exc_info:
        gateway.render_template(
            "run_shud_forecast_array",
            {
                **_production_manifest(tmp_path, "run_shud_forecast_array"),
                "run_id": "manifest_run",
                "stage_name": "forecast",
                "cycle_id": "cycle_001",
                "workspace_dir": str(tmp_path / "workspace"),
            },
            str(tmp_path / "workspace" / "cycle_001" / "manifests" / "index.json"),
        )

    assert exc_info.value.details["reason"] == "unsupported_resource_profile_fields"
    assert collision_key in exc_info.value.details["unsupported_fields"]


def test_resource_profile_context_collision_rejects_array_submit_before_manifest_index_or_sbatch(
    monkeypatch,
    tmp_path,
):
    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir="infra/sbatch",
            resource_profiles_path=str(_write_resource_profiles_with_update(tmp_path, {"run_id": "profile_run"})),
            job_type_templates=dict(DEFAULT_JOB_TYPE_TEMPLATES),
            workspace_dir=str(tmp_path / "workspace"),
        )
    )

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for invalid resource profiles")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ConfigurationError) as exc_info:
        gateway.submit_job_array(
            job_type="run_shud_forecast_array",
            cycle_id="cycle_001",
            stage_name="forecast",
            tasks=[{**_fake_array_task("run_001", "model_001"), "workspace_dir": str(tmp_path / "workspace")}],
            manifest={
                "run_id": "cycle_001",
                "model_id": "model_001",
                "workspace_dir": str(tmp_path / "workspace"),
                "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
            },
        )

    assert exc_info.value.details["reason"] == "unsupported_resource_profile_fields"
    assert "run_id" in exc_info.value.details["unsupported_fields"]
    assert not list((tmp_path / "workspace").glob("cycle_001/manifests/*.json"))


def test_safe_resource_profile_renders_manifest_identity_unchanged(monkeypatch, tmp_path):
    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir="infra/sbatch",
            resource_profiles_path=str(
                _write_resource_profiles_with_update(
                    tmp_path,
                    {"partition": "compute-gpu.1", "account": "friends.team-1", "walltime": "2-01:00:00"},
                )
            ),
            job_type_templates=dict(DEFAULT_JOB_TYPE_TEMPLATES),
            workspace_dir=str(tmp_path / "workspace"),
        )
    )
    captured: dict[str, str] = {}

    def fake_run(command, **kwargs):
        del kwargs
        captured["script"] = Path(command[-1]).read_text(encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 12345\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    record = gateway.submit_job_array(
        job_type="run_shud_forecast_array",
        cycle_id="cycle_manifest",
        stage_name="forecast",
        tasks=[{**_fake_array_task("run_manifest", "model_001"), "workspace_dir": str(tmp_path / "workspace")}],
        manifest={
            "run_id": "cycle_manifest",
            "model_id": "model_001",
            "workspace_dir": str(tmp_path / "workspace"),
            "object_store_root": "/durable/object-store",
            "object_store_prefix": "prod/gfs",
            "published_artifact_root": "/published",
            "published_artifact_uri_prefix": "published://",
            "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
        },
    )

    index_stem = Path(record.manifest["manifest_index_path"]).stem
    expected_log_dir = tmp_path / "workspace" / "cycle_manifest" / "array_logs" / index_stem
    assert record.run_id == "run_manifest"
    assert "#SBATCH --job-name=nhms_forecast" in captured["script"]
    assert f"#SBATCH --output={expected_log_dir}/%A_%a.out" in captured["script"]
    assert "run_manifest/logs" not in captured["script"]
    assert expected_log_dir.is_dir()
    assert "export WORKSPACE_ROOT=" + shlex.quote(str(tmp_path / "workspace")) in captured["script"]
    assert "export NHMS_RUN_ID=run_manifest" in captured["script"]
    assert "export NHMS_CYCLE_ID=cycle_manifest" in captured["script"]
    assert "export OBJECT_STORE_ROOT=/durable/object-store" in captured["script"]
    assert "export OBJECT_STORE_PREFIX=prod/gfs" in captured["script"]
    assert "export NHMS_PUBLISHED_ARTIFACT_ROOT=/published" in captured["script"]
    assert "export NHMS_PUBLISHED_ARTIFACT_URI_PREFIX=published://" in captured["script"]


def test_resource_profile_safe_account_and_day_walltime_render(monkeypatch, tmp_path):
    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir="infra/sbatch",
            resource_profiles_path=str(
                _write_resource_profiles_with_update(
                    tmp_path,
                    {"partition": "compute-gpu.1", "account": "friends.team-1", "walltime": "2-01:00:00"},
                )
            ),
            job_type_templates=dict(DEFAULT_JOB_TYPE_TEMPLATES),
            workspace_dir=str(tmp_path / "workspace"),
        )
    )
    captured: dict[str, str] = {}

    def fake_run(command, **kwargs):
        del kwargs
        captured["script"] = Path(command[-1]).read_text(encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 12345\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    gateway.submit_job_array(
        job_type="run_shud_forecast_array",
        cycle_id="cycle_001",
        stage_name="forecast",
        tasks=[{**_fake_array_task("run_001", "model_001"), "workspace_dir": str(tmp_path / "workspace")}],
        manifest={
            "run_id": "cycle_001",
            "model_id": "model_001",
            "workspace_dir": str(tmp_path / "workspace"),
            "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
        },
    )

    assert "#SBATCH --partition=compute-gpu.1" in captured["script"]
    assert "#SBATCH --account=friends.team-1" in captured["script"]
    assert "#SBATCH --time=2-01:00:00" in captured["script"]


def test_scancel_invocation(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        calls.append(command)
        executable = Path(command[0]).name
        if executable == "scancel":
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        if executable == "sacct":
            return subprocess.CompletedProcess(
                command,
                0,
                stdout="12345|CANCELLED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00\n",
                stderr="",
            )
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr(subprocess, "run", fake_run)

    record = gateway.cancel_job("12345")

    assert calls == [
        ["scancel", "12345"],
        [
            "sacct",
            "--parsable2",
            "--noheader",
            "--format=JobID,State,ExitCode,Start,End,Elapsed,MaxRSS,AveRSS,AllocTRES",
            "--jobs=12345",
        ],
    ]
    assert record.status == SlurmJobStatus.CANCELLED
    assert record.manifest["cancellation_proven"] is True


def test_scancel_success_requires_authoritative_cancelled_state(monkeypatch, tmp_path) -> None:
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del kwargs
        executable = Path(command[0]).name
        if executable == "scancel":
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        if executable == "sacct":
            return subprocess.CompletedProcess(
                command,
                0,
                stdout="12345|RUNNING|0:0|2026-05-08T12:00:00|\n",
                stderr="",
            )
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(SlurmGatewayError) as exc_info:
        gateway.cancel_job("12345")

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "SLURM_CANCELLATION_PENDING"
    assert exc_info.value.details["cancellation_proven"] is False


def test_scancel_success_with_missing_accounting_reports_gap(monkeypatch, tmp_path) -> None:
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del kwargs
        executable = Path(command[0]).name
        if executable == "scancel":
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        if executable == "sacct":
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(SlurmGatewayError) as exc_info:
        gateway.cancel_job("12345")

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "SLURM_CANCELLATION_GAP"


@pytest.mark.parametrize("operation", ["cancel_job", "get_job_status"])
def test_job_id_option_injection_rejected(monkeypatch, tmp_path, operation):
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for invalid job_id")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(SlurmGatewayError) as exc_info:
        getattr(gateway, operation)("--user=root")

    assert exc_info.value.status_code == 400
    assert exc_info.value.code == "INVALID_JOB_ID"


def test_template_whitelist_rejects_path_traversal(tmp_path):
    template_dir = _write_template(tmp_path)
    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir=str(template_dir),
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            job_type_templates={"bad": "../bad.sbatch"},
        )
    )

    with pytest.raises(TemplateSecurityError):
        gateway.render_template("bad", {"run_id": "run_001", "model_id": "model_001", "job_type": "bad"})


def test_array_template_contract_rejects_swapped_allowlisted_template(tmp_path: Path) -> None:
    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir="infra/sbatch",
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            job_type_templates=dict(DEFAULT_JOB_TYPE_TEMPLATES),
            workspace_dir=str(tmp_path / "workspace"),
        )
    )

    with pytest.raises(TemplateSecurityError):
        gateway.submit_job_array(
            job_type="produce_forcing_array",
            cycle_id="cycle_001",
            stage_name="forcing",
            tasks=[_fake_array_task("run_001", "model_001")],
            manifest={
                "slurm_job_type_templates": {
                    **DEFAULT_JOB_TYPE_TEMPLATES,
                    "produce_forcing_array": "run_shud_forecast_array.sbatch",
                }
            },
        )


def test_non_array_template_contract_rejects_swapped_allowlisted_template_before_sbatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for mismatched non-array template contract")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(TemplateSecurityError):
        gateway.submit_job(
            SubmitJobRequest(
                run_id="run_001",
                model_id="model_001",
                job_type="convert_canonical",
                manifest={
                    **_production_manifest(tmp_path, "convert_canonical"),
                    "slurm_job_type_templates": {
                        **DEFAULT_JOB_TYPE_TEMPLATES,
                        "convert_canonical": "publish_tiles.sbatch",
                    },
                },
            )
        )


@pytest.mark.parametrize(
    "secret_template",
    [
        "s3://bucket/template.sbatch?token=supersecret",
        "https://user:supersecret@example.com/template.sbatch",
    ],
)
def test_submit_job_rejects_secret_template_mapping_before_contract_or_sbatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    secret_template: str,
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for secret template mappings")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.submit_job(
            SubmitJobRequest(
                run_id="run_001",
                model_id="model_001",
                job_type="convert_canonical",
                manifest={
                    **_production_manifest(tmp_path, "convert_canonical"),
                    "slurm_job_type_templates": {
                        **DEFAULT_JOB_TYPE_TEMPLATES,
                        "convert_canonical": secret_template,
                    },
                },
            )
        )

    details = json.dumps(exc_info.value.details)
    assert secret_template not in details
    assert "supersecret" not in details


@pytest.mark.parametrize(
    "secret_job_type",
    [
        "s3://bucket/template.sbatch?token=supersecret",
        "https://user:supersecret@example.com/template.sbatch",
    ],
)
def test_submit_job_rejects_secret_top_level_job_type_before_template_lookup_or_sbatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    secret_job_type: str,
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for secret job_type")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.submit_job(
            SubmitJobRequest(
                run_id="run_001",
                model_id="model_001",
                job_type=secret_job_type,
            )
        )

    details = json.dumps(exc_info.value.details)
    assert secret_job_type not in details
    assert "supersecret" not in details


@pytest.mark.parametrize(
    "secret_template",
    [
        "s3://bucket/template.sbatch?token=supersecret",
        "https://user:supersecret@example.com/template.sbatch",
    ],
)
def test_submit_job_array_rejects_secret_template_mapping_before_contract_manifest_or_sbatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    secret_template: str,
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for secret template mappings")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.submit_job_array(
            job_type="run_shud_forecast_array",
            cycle_id="cycle_001",
            stage_name="forecast",
            tasks=[_fake_array_task("run_001", "model_001")],
            manifest={
                "run_id": "cycle_001",
                "model_id": "model_001",
                "workspace_dir": str(tmp_path / "workspace"),
                "slurm_job_type_templates": {
                    **DEFAULT_JOB_TYPE_TEMPLATES,
                    "run_shud_forecast_array": secret_template,
                },
            },
        )

    details = json.dumps(exc_info.value.details)
    assert secret_template not in details
    assert "supersecret" not in details
    assert not list((tmp_path / "workspace").glob("cycle_001/manifests/*.json"))


@pytest.mark.parametrize(
    "secret_job_type",
    [
        "s3://bucket/template.sbatch?token=supersecret",
        "https://user:supersecret@example.com/template.sbatch",
    ],
)
def test_submit_job_array_rejects_secret_direct_job_type_before_manifest_index_or_sbatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    secret_job_type: str,
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_write_manifest_index(*args, **kwargs):
        del args, kwargs
        raise AssertionError("write_manifest_index must not be called for secret job_type")

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for secret job_type")

    monkeypatch.setattr(gateway, "write_manifest_index", fake_write_manifest_index)
    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.submit_job_array(
            job_type=secret_job_type,
            cycle_id="cycle_001",
            stage_name="forecast",
            tasks=[_fake_array_task("run_001", "model_001")],
            manifest={
                "run_id": "cycle_001",
                "model_id": "model_001",
                "workspace_dir": str(tmp_path / "workspace"),
                "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
            },
        )

    details = json.dumps(exc_info.value.details)
    assert secret_job_type not in details
    assert "supersecret" not in details
    assert not list((tmp_path / "workspace").glob("cycle_001/manifests/*.json"))


@pytest.mark.parametrize(
    "secret_job_type",
    [
        "s3://bucket/template.sbatch?token=supersecret",
        "https://user:supersecret@example.com/template.sbatch",
    ],
)
def test_render_template_rejects_secret_direct_job_type_before_template_lookup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    secret_job_type: str,
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_resolve_template_path(job_type: str):
        del job_type
        raise AssertionError("_resolve_template_path must not be called for secret job_type")

    monkeypatch.setattr(gateway, "_resolve_template_path", fake_resolve_template_path)

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.render_template(
            secret_job_type,
            _production_manifest(tmp_path, "convert_canonical"),
        )

    details = json.dumps(exc_info.value.details)
    assert secret_job_type not in details
    assert "supersecret" not in details


@pytest.mark.parametrize("unusable", ("missing", "symlink_loop"))
def test_rendered_template_skips_an_unresolvable_venv_bin_candidate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    unusable: str,
) -> None:
    # #2452: the gateway's own copy of the runtime export-line generator resolves
    # each candidate strictly, and strict Path.resolve() raises an errno-less
    # RuntimeError on a symlink loop up to 3.12 (OSError ELOOP on 3.13+). A loop
    # candidate must be skipped like a missing one, not abort template rendering.
    bad_bin = tmp_path / "bad-bin"
    if unusable == "symlink_loop":
        bad_bin.symlink_to(bad_bin)
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    monkeypatch.setenv("NHMS_PYTHON_VENV_BIN", str(bad_bin))
    monkeypatch.setenv("VIRTUAL_ENV", str(venv_bin.parent))
    gateway = _production_gateway(tmp_path)

    rendered = gateway.render_template("convert_canonical", _production_manifest(tmp_path, "convert_canonical"))

    assert f"export PATH={shlex.quote(os.path.realpath(venv_bin))}:$PATH" in rendered
    assert str(bad_bin) not in rendered


def test_safe_slurm_env_reaches_rendered_non_array_template_and_secret_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Environment-independent: pin the runtime venv-bin to an existing tmp dir via
    # the explicit override, so the PATH assertion holds with or without cwd/.venv.
    venv_bin = tmp_path / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    monkeypatch.setenv("NHMS_PYTHON_VENV_BIN", str(venv_bin))
    gateway = _production_gateway(tmp_path)
    manifest = {
        **_production_manifest(tmp_path, "convert_canonical"),
        "slurm_env": {"NHMS_PROFILE": "prod/gfs_00", "NHMS_RUN_LABEL": "prod_gfs_00"},
    }

    rendered = gateway.render_template("convert_canonical", manifest)

    assert f"export PATH={shlex.quote(str(venv_bin.resolve()))}:$PATH" in rendered
    assert "export NHMS_PROFILE=prod/gfs_00" in rendered
    assert "export NHMS_RUN_LABEL=prod_gfs_00" in rendered
    with pytest.raises(ManifestValidationError):
        gateway.render_template(
            "convert_canonical",
            {**manifest, "slurm_env": {"AWS_SECRET_ACCESS_KEY": "supersecret"}},
        )
    with pytest.raises(ManifestValidationError):
        gateway.render_template(
            "convert_canonical",
            {**manifest, "slurm_env": {"DATABASE_URL": "postgresql://nhms:supersecret@db.prod.example/nhms"}},
        )
    with pytest.raises(ManifestValidationError):
        gateway.render_template(
            "convert_canonical",
            {**manifest, "slurm_env": {"OBJECT_STORE_PREFIX": "s3://bucket/prod?X-Amz-Signature=supersecret"}},
        )
    with pytest.raises(ManifestValidationError):
        gateway.render_template(
            "convert_canonical",
            {**manifest, "slurm_env": {"NHMS_PROFILE": "https://user:supersecret@example.com/profile"}},
        )


def test_standalone_gateway_injects_grib_runtime_env_for_download_tools(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = "/scratch/frd_muziyao/nhms-grib"
    monkeypatch.setenv("NHMS_GRIB_ENV_ROOT", root)
    gateway = _production_gateway(tmp_path)

    rendered = gateway.render_template("convert_canonical", _production_manifest(tmp_path, "convert_canonical"))

    quoted = shlex.quote(root)
    assert f"export PATH={quoted}/bin:$PATH" in rendered
    assert f"export LD_LIBRARY_PATH={quoted}/lib:${{LD_LIBRARY_PATH:-}}" in rendered


def test_standalone_gateway_omits_grib_runtime_env_when_unset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NHMS_GRIB_ENV_ROOT", raising=False)
    gateway = _production_gateway(tmp_path)

    rendered = gateway.render_template("convert_canonical", _production_manifest(tmp_path, "convert_canonical"))

    assert "export LD_LIBRARY_PATH=" not in rendered


def test_standalone_gateway_quotes_grib_runtime_env_with_special_chars(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = "/scratch/with space/$(touch pwn)/grib"
    monkeypatch.setenv("NHMS_GRIB_ENV_ROOT", root)
    gateway = _production_gateway(tmp_path)

    rendered = gateway.render_template("convert_canonical", _production_manifest(tmp_path, "convert_canonical"))

    quoted = shlex.quote(root)
    assert f"export PATH={quoted}/bin:$PATH" in rendered
    assert f"export LD_LIBRARY_PATH={quoted}/lib:${{LD_LIBRARY_PATH:-}}" in rendered
    # The command substitution only ever appears inside the single-quoted root.
    assert "$(touch pwn)" not in rendered.replace(quoted, "")


def test_safe_slurm_env_reaches_rendered_array_template_and_secret_is_rejected(tmp_path: Path) -> None:
    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir="infra/sbatch",
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            job_type_templates=dict(DEFAULT_JOB_TYPE_TEMPLATES),
            workspace_dir=str(tmp_path / "workspace"),
        )
    )
    manifest = {
        "run_id": "run_001",
        "model_id": "model_001",
        "job_type": "run_shud_forecast_array",
        "cycle_id": "cycle_001",
        "stage_name": "forecast",
        "manifest_index_path": str(tmp_path / "index.json"),
        "workspace_dir": str(tmp_path / "workspace"),
        "object_store_root": str(tmp_path / "object-store"),
        "slurm_env": {"NHMS_PROFILE": "prod/gfs_00", "NHMS_RUN_LABEL": "prod_gfs_00"},
    }

    rendered = gateway.render_template("run_shud_forecast_array", manifest, str(tmp_path / "index.json"))

    assert "export NHMS_PROFILE=prod/gfs_00" in rendered
    assert "export NHMS_RUN_LABEL=prod_gfs_00" in rendered
    with pytest.raises(ManifestValidationError):
        gateway.render_template(
            "run_shud_forecast_array",
            {**manifest, "slurm_env": {"AWS_SECRET_ACCESS_KEY": "supersecret"}},
            str(tmp_path / "index.json"),
        )
    with pytest.raises(ManifestValidationError):
        gateway.render_template(
            "run_shud_forecast_array",
            {**manifest, "slurm_env": {"DATABASE_URL": "postgresql://nhms:supersecret@db.prod.example/nhms"}},
            str(tmp_path / "index.json"),
        )
    with pytest.raises(ManifestValidationError):
        gateway.render_template(
            "run_shud_forecast_array",
            {**manifest, "slurm_env": {"OBJECT_STORE_PREFIX": "s3://bucket/prod?signature=supersecret"}},
            str(tmp_path / "index.json"),
        )


@pytest.mark.parametrize(
    ("job_type", "worker_module", "console_entrypoint"),
    [
        ("produce_forcing_array", "workers.forcing_producer.cli", "nhms-forcing produce"),
        ("run_shud_forecast_array", "workers.shud_runtime.cli", "nhms-shud-runtime execute"),
        ("save_state_snapshot_array", "packages.common.state_cli", "nhms-state save"),
    ],
)
def test_round18_http_gateway_renders_only_explicit_target_runtime_for_worker_stages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    job_type: str,
    worker_module: str,
    console_entrypoint: str,
) -> None:
    target_runtime = tmp_path / "target" / ".venv" / "bin" / ".nhms-rollback-python-test"
    target_runtime.parent.mkdir(parents=True)
    target_runtime.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    target_runtime.chmod(0o700)
    target_source = tmp_path / "target" / ".venv" / ".nhms-rollback-source-test"
    target_source.mkdir()
    target_source.chmod(0o500)
    ambient_venv = tmp_path / "ambient-controller" / ".venv"
    ambient_bin = ambient_venv / "bin"
    ambient_bin.mkdir(parents=True)
    monkeypatch.setenv("VIRTUAL_ENV", str(ambient_venv))
    monkeypatch.setenv("NHMS_PYTHON_VENV_BIN", str(ambient_bin))
    gateway = _production_gateway(tmp_path)
    manifest_index = tmp_path / "workspace" / "cycle_001" / "manifests" / "index.json"
    manifest = {
        **_production_manifest(tmp_path, job_type),
        "target_python_runtime": str(target_runtime),
        "target_python_source_root": str(target_source),
        "manifest_index_path": str(manifest_index),
    }

    rendered = gateway.render_template(job_type, manifest, str(manifest_index))

    assert f"export NHMS_TARGET_PYTHON_RUNTIME={shlex.quote(str(target_runtime))}" in rendered
    assert f"export PATH={shlex.quote(str(target_runtime.parent))}:$PATH" in rendered
    assert f"export NHMS_TARGET_PYTHON_SOURCE_ROOT={shlex.quote(str(target_source))}" in rendered
    assert f"export PYTHONPATH={shlex.quote(str(target_source))}" in rendered
    assert 'cd "$NHMS_TARGET_PYTHON_SOURCE_ROOT"' in rendered
    assert str(ambient_venv) not in rendered
    assert str(ambient_bin) not in rendered
    assert f'"$NHMS_TARGET_PYTHON_RUNTIME" -m {worker_module}' in rendered
    assert console_entrypoint not in rendered


@pytest.mark.parametrize(
    ("job_type", "worker_module", "console_entrypoint"),
    [
        ("produce_forcing_array", "workers.forcing_producer.cli", "nhms-forcing produce"),
        ("run_shud_forecast_array", "workers.shud_runtime.cli", "nhms-shud-runtime execute"),
        ("save_state_snapshot_array", "packages.common.state_cli", "nhms-state save"),
    ],
)
def test_round18_http_gateway_preserves_console_entrypoint_without_target_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    job_type: str,
    worker_module: str,
    console_entrypoint: str,
) -> None:
    ambient_venv = tmp_path / "ambient-controller" / ".venv"
    ambient_bin = ambient_venv / "bin"
    ambient_bin.mkdir(parents=True)
    monkeypatch.setenv("VIRTUAL_ENV", str(ambient_venv))
    monkeypatch.setenv("NHMS_PYTHON_VENV_BIN", str(ambient_bin))
    gateway = _production_gateway(tmp_path)
    manifest_index = tmp_path / "workspace" / "cycle_001" / "manifests" / "index.json"
    manifest = {
        **_production_manifest(tmp_path, job_type),
        "manifest_index_path": str(manifest_index),
    }

    rendered = gateway.render_template(job_type, manifest, str(manifest_index))

    assert "NHMS_TARGET_PYTHON_RUNTIME" not in rendered
    assert f'"$NHMS_TARGET_PYTHON_RUNTIME" -m {worker_module}' not in rendered
    assert console_entrypoint in rendered
    assert f"export PATH={shlex.quote(str(ambient_bin))}:$PATH" in rendered


def test_round18_http_gateway_rejects_mutable_target_runtime_symlink(tmp_path: Path) -> None:
    runtime_target = tmp_path / "python-target"
    runtime_target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    runtime_target.chmod(0o700)
    runtime_symlink = tmp_path / "python"
    runtime_symlink.symlink_to(runtime_target)
    gateway = _production_gateway(tmp_path)
    manifest = {
        **_production_manifest(tmp_path, "run_shud_forecast_array"),
        "target_python_runtime": str(runtime_symlink),
    }

    with pytest.raises(ManifestValidationError, match="target_python_runtime"):
        gateway.render_template("run_shud_forecast_array", manifest)


@pytest.mark.parametrize(
    ("job_type", "worker_module"),
    [
        ("produce_forcing_array", "workers.forcing_producer.cli"),
        ("run_shud_forecast_array", "workers.shud_runtime.cli"),
        ("save_state_snapshot_array", "packages.common.state_cli"),
    ],
)
def test_round20_old_manifest_uses_durable_active_binding_source_and_runtime_from_a(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    job_type: str,
    worker_module: str,
) -> None:
    import shutil
    import sys

    from packages.common.rollback_execution_binding import (
        ROLLBACK_EXECUTION_BINDING_SCHEMA_VERSION,
        binding_id_for,
        rollback_execution_artifact_root,
        seal_rollback_python_source_tree,
        write_rollback_execution_binding,
    )
    from services.slurm_gateway import real_backend as real_backend_module

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    journal = tmp_path / "journal"
    journal.mkdir()
    receipt_id = "a" * 64
    generation = "09a0cfb8" + "d" * 32
    checkout = tmp_path / "rollback-checkout"
    checkout.mkdir()
    (checkout / "checkout-only.txt").write_text("must disappear\n", encoding="utf-8")
    retained = rollback_execution_artifact_root(workspace, receipt_id, generation)
    retained.parent.mkdir(mode=0o700, parents=True)
    retained.parent.chmod(0o700)
    source_a = retained / "source"
    for package in (
        source_a / "workers",
        source_a / "workers" / "forcing_producer",
        source_a / "workers" / "shud_runtime",
        source_a / "packages",
        source_a / "packages" / "common",
    ):
        package.mkdir(parents=True, exist_ok=True)
        (package / "__init__.py").write_text("", encoding="utf-8")
    (source_a / "packages" / "common" / "manifest_index.py").write_text(
        "def resolve_task_id(value): return 0\n"
        "def load_manifest_entry(path, task_id): return {}\n",
        encoding="utf-8",
    )
    for module_path, sentinel in (
        (source_a / "workers" / "forcing_producer" / "cli.py", "A:forcing"),
        (source_a / "workers" / "shud_runtime" / "cli.py", "A:forecast"),
        (source_a / "packages" / "common" / "state_cli.py", "A:state"),
    ):
        module_path.write_text(
            "import os\nfrom pathlib import Path\n"
            f"Path(os.environ['SENTINEL_OUT']).write_text('{sentinel}', encoding='utf-8')\n",
            encoding="utf-8",
        )
    source_a.chmod(0o500)
    seal_rollback_python_source_tree(source_a)
    runtime_a = retained / "runtime" / "bin" / "python"
    runtime_a.parent.mkdir(parents=True)
    runtime_a.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} \"$@\"\n", encoding="utf-8")
    runtime_a.chmod(0o500)
    runtime_a.parent.chmod(0o500)
    runtime_a.parent.parent.chmod(0o500)
    retained.chmod(0o500)
    journal_stat = journal.stat()
    now = "2026-07-23T12:00:00Z"
    binding: dict[str, object] = {
        "schema_version": ROLLBACK_EXECUTION_BINDING_SCHEMA_VERSION,
        "binding_id": "",
        "status": "active",
        "preparation_receipt_id": receipt_id,
        "journal_root_identity": {
            "path_digest": __import__("hashlib").sha256(str(journal).encode()).hexdigest(),
            "device": journal_stat.st_dev,
            "inode": journal_stat.st_ino,
        },
        "scheduler_lease_identity": {
            "backend": "file",
            "lock_path_digest": "b" * 64,
            "workspace_root_digest": "c" * 64,
        },
        "workspace_root": str(workspace),
        "lock_path": str(workspace / "scheduler" / "production-scheduler.lock"),
        "target_writer_generation": generation,
        "target_python_runtime": str(runtime_a),
        "target_python_source_root": str(source_a),
        "writer_repository_root": str(checkout),
        "created_at": now,
        "updated_at": now,
    }
    binding["binding_id"] = binding_id_for(binding)
    prepared_binding = {
        **binding,
        "binding_id": "",
        "status": "prepared",
        "target_python_runtime": None,
        "target_python_source_root": None,
        "writer_repository_root": None,
    }
    prepared_binding["binding_id"] = binding_id_for(prepared_binding)
    write_rollback_execution_binding(workspace, prepared_binding)

    gateway = _production_gateway(tmp_path)
    gateway.settings.template_dir = str(Path(__file__).resolve().parents[1] / "infra" / "sbatch")
    gateway_cwd_b = tmp_path / "gateway-current-source-b"
    gateway_cwd_b.mkdir()
    monkeypatch.chdir(gateway_cwd_b)
    manifest_index = workspace / "cycle_001" / "manifests" / "old-09a0cfb8.json"
    old_manifest = {
        **_production_manifest(tmp_path, job_type),
        "workspace_dir": str(workspace),
        "manifest_index_path": str(manifest_index),
    }
    assert "target_python_runtime" not in old_manifest
    assert "target_python_source_root" not in old_manifest

    rendered_while_prepared = gateway.render_template(job_type, old_manifest, str(manifest_index))
    assert "NHMS_TARGET_PYTHON_RUNTIME" not in rendered_while_prepared
    assert "NHMS_TARGET_PYTHON_SOURCE_ROOT" not in rendered_while_prepared
    write_rollback_execution_binding(workspace, binding)
    shutil.rmtree(checkout)
    assert not checkout.exists()
    assert source_a.is_dir() and runtime_a.is_file()

    binding_calls = {"read": 0, "validate": 0}
    real_read_binding = real_backend_module.read_rollback_execution_binding
    real_validate_binding = real_backend_module.validate_rollback_execution_binding

    def counted_read_binding(*args, **kwargs):
        binding_calls["read"] += 1
        return real_read_binding(*args, **kwargs)

    def counted_validate_binding(*args, **kwargs):
        binding_calls["validate"] += 1
        return real_validate_binding(*args, **kwargs)

    monkeypatch.setattr(real_backend_module, "read_rollback_execution_binding", counted_read_binding)
    monkeypatch.setattr(real_backend_module, "validate_rollback_execution_binding", counted_validate_binding)

    rendered = gateway.render_template(job_type, old_manifest, str(manifest_index))
    assert binding_calls == {"read": 1, "validate": 1}

    assert f"export NHMS_TARGET_PYTHON_RUNTIME={shlex.quote(str(runtime_a))}" in rendered
    assert f"export NHMS_TARGET_PYTHON_SOURCE_ROOT={shlex.quote(str(source_a))}" in rendered
    assert "unset PYTHONHOME" in rendered
    assert "unset VIRTUAL_ENV" in rendered
    assert f"export PATH={runtime_a.parent}:/usr/local/bin:/usr/bin:/bin" in rendered
    assert ":$PATH" not in rendered
    assert 'cd "$NHMS_TARGET_PYTHON_SOURCE_ROOT"' in rendered
    marker = tmp_path / f"{job_type}-sentinel"
    hostile_bin = tmp_path / "hostile-bin"
    hostile_bin.mkdir()
    hostile_python_marker = tmp_path / "hostile-python-ran"
    hostile_python = hostile_bin / "python"
    hostile_python.write_text(
        f"#!/bin/sh\necho hostile > {shlex.quote(str(hostile_python_marker))}\nexit 97\n",
        encoding="utf-8",
    )
    hostile_python.chmod(0o700)
    execution_env = {
        **os.environ,
        "PATH": str(hostile_bin),
        "PYTHONPATH": str(tmp_path / "hostile-pythonpath"),
        "PYTHONHOME": str(tmp_path / "hostile-pythonhome"),
        "VIRTUAL_ENV": str(tmp_path / "hostile-venv"),
        "SENTINEL_OUT": str(marker),
        "SLURM_ARRAY_TASK_ID": "0",
    }
    subprocess.run(("/bin/bash", "-c", rendered), check=True, env=execution_env)
    expected = {
        "workers.forcing_producer.cli": "A:forcing",
        "workers.shud_runtime.cli": "A:forecast",
        "packages.common.state_cli": "A:state",
    }
    assert marker.read_text(encoding="utf-8") == expected[worker_module]
    assert not hostile_python_marker.exists()
    assert source_a.is_dir()
    if job_type == "run_shud_forecast_array":
        assert rendered.count('"$NHMS_TARGET_PYTHON_RUNTIME" - <<\'PY\'') == 2
        assert "$(python - <<'PY'" not in rendered
        assert "  python - <<'PY'" not in rendered

    for hostile_key in ("PATH", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
        with pytest.raises(ManifestValidationError, match="protects Python bootstrap"):
            gateway.render_template(
                job_type,
                {**old_manifest, "slurm_env": {hostile_key: "/tmp/hostile"}},
                str(manifest_index),
            )

    other_workspace = workspace / "other"
    other_workspace.mkdir()
    other_manifest = {
        **old_manifest,
        "workspace_dir": str(other_workspace),
        "manifest_index_path": str(other_workspace / "manifests" / "old-09a0cfb8.json"),
    }
    rendered_for_other_workspace = gateway.render_template(
        job_type,
        other_manifest,
        str(other_manifest["manifest_index_path"]),
    )
    assert "NHMS_TARGET_PYTHON_RUNTIME" not in rendered_for_other_workspace

    conflicting_runtime = tmp_path / "runtime-b"
    conflicting_runtime.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    conflicting_runtime.chmod(0o500)
    with pytest.raises(ManifestValidationError, match="conflicts with the active rollback"):
        gateway.render_template(
            job_type,
            {**old_manifest, "target_python_runtime": str(conflicting_runtime)},
            str(manifest_index),
        )

    binding["status"] = "rolling_forward"
    binding["updated_at"] = "2026-07-23T12:01:00Z"
    write_rollback_execution_binding(workspace, binding)
    rendered_after_cut = gateway.render_template(job_type, old_manifest, str(manifest_index))
    assert "NHMS_TARGET_PYTHON_RUNTIME" not in rendered_after_cut
    console_entrypoint = {
        "produce_forcing_array": "nhms-forcing produce",
        "run_shud_forecast_array": "nhms-shud-runtime execute",
        "save_state_snapshot_array": "nhms-state save",
    }
    assert console_entrypoint[job_type] in rendered_after_cut

    binding["status"] = "completed"
    binding["updated_at"] = "2026-07-23T12:02:00Z"
    write_rollback_execution_binding(workspace, binding)
    retained.chmod(0o700)
    source_a.chmod(0o700)
    for retained_path in source_a.rglob("*"):
        if retained_path.is_dir():
            retained_path.chmod(0o700)
        elif retained_path.is_file():
            retained_path.chmod(0o600)
    shutil.rmtree(source_a)
    runtime_a.parent.chmod(0o700)
    runtime_a.unlink()
    rendered_after_cleanup = gateway.render_template(job_type, old_manifest, str(manifest_index))
    assert "NHMS_TARGET_PYTHON_RUNTIME" not in rendered_after_cleanup
    assert console_entrypoint[job_type] in rendered_after_cleanup


def test_render_template_preserves_safe_url_query_execution_input(tmp_path: Path) -> None:
    safe_url = "https://example.com/notify?run=run_001&source=GFS"
    template_dir = _write_template(
        tmp_path,
        name="safe_url.sbatch",
        content='#!/usr/bin/env bash\necho "callback={{metadata.callback_uri}}"\n',
    )
    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir=str(template_dir),
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            job_type_templates={"run_shud_analysis": "safe_url.sbatch"},
            workspace_dir=str(tmp_path / "workspace"),
        )
    )

    rendered = gateway.render_template(
        "run_shud_analysis",
        {
            **_production_manifest(tmp_path, "run_shud_analysis"),
            "metadata": {"callback_uri": safe_url},
        },
    )

    assert f'echo "callback={safe_url}"' in rendered
    assert "[redacted]" not in rendered


def test_render_template_rejects_secret_url_value_before_render(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    secret_url = "https://user:supersecret@example.com/notify?token=secret-token"
    template_dir = _write_template(
        tmp_path,
        name="secret_url.sbatch",
        content='#!/usr/bin/env bash\necho "callback={{metadata.callback_uri}}"\n',
    )
    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir=str(template_dir),
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            job_type_templates={"run_shud_analysis": "secret_url.sbatch"},
            workspace_dir=str(tmp_path / "workspace"),
        )
    )

    def fake_resolve_template_path(job_type: str):
        del job_type
        raise AssertionError("_resolve_template_path must not be called for secret URL values")

    monkeypatch.setattr(gateway, "_resolve_template_path", fake_resolve_template_path)

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.render_template(
            "run_shud_analysis",
            {
                **_production_manifest(tmp_path, "run_shud_analysis"),
                "metadata": {"callback_uri": secret_url},
            },
        )

    details = json.dumps(exc_info.value.details)
    assert secret_url not in details
    assert "supersecret" not in details
    assert "secret-token" not in details


@pytest.mark.parametrize(
    "slurm_env",
    [
        {"DATABASE_URL": "postgresql://nhms:supersecret@db.prod.example/nhms"},
        {"NHMS_PROFILE": "https://user:supersecret@example.com/profile"},
        {"OBJECT_STORE_PREFIX": "s3://bucket/prod?token=supersecret"},
    ],
)
def test_submit_job_rejects_secret_slurm_env_before_sbatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    slurm_env: dict[str, str],
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for rejected slurm_env")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ManifestValidationError):
        gateway.submit_job(
            SubmitJobRequest(
                run_id="run_001",
                model_id="model_001",
                job_type="convert_canonical",
                manifest={
                    **_production_manifest(tmp_path, "convert_canonical"),
                    "slurm_env": slurm_env,
                    "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
                },
            )
        )


@pytest.mark.parametrize(
    "slurm_env",
    [
        {"DATABASE_URL": "postgresql://nhms:supersecret@db.prod.example/nhms"},
        {"NHMS_PROFILE": "https://user:supersecret@example.com/profile"},
        {"OBJECT_STORE_PREFIX": "s3://bucket/prod?password=supersecret"},
    ],
)
def test_submit_job_array_rejects_secret_slurm_env_before_manifest_or_sbatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    slurm_env: dict[str, str],
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for rejected slurm_env")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ManifestValidationError):
        gateway.submit_job_array(
            job_type="run_shud_forecast_array",
            cycle_id="cycle_001",
            stage_name="forecast",
            tasks=[_fake_array_task("run_001", "model_001")],
            manifest={
                "run_id": "cycle_001",
                "model_id": "model_001",
                "workspace_dir": str(tmp_path / "workspace"),
                "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
                "slurm_env": slurm_env,
            },
        )
    assert not list((tmp_path / "workspace").glob("cycle_001/manifests/*.json"))


@pytest.mark.parametrize(
    "reserved_key",
    [
        "NHMS_MANIFEST_INDEX",
        "WORKSPACE_ROOT",
        "OBJECT_STORE_ROOT",
        "NHMS_RUN_ID",
        "NHMS_MODEL_ID",
        "NHMS_CYCLE_ID",
        "NHMS_JOB_TYPE",
        "SHUD_THREADS",
        "OMP_NUM_THREADS",
        "SLURM_ARRAY_TASK_ID",
        "OBJECT_STORE_PREFIX",
    ],
)
def test_submit_job_rejects_reserved_slurm_env_before_sbatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    reserved_key: str,
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for reserved slurm_env")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.submit_job(
            SubmitJobRequest(
                run_id="run_001",
                model_id="model_001",
                job_type="convert_canonical",
                manifest={
                    **_production_manifest(tmp_path, "convert_canonical"),
                    "slurm_env": {reserved_key: "override"},
                    "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
                },
            )
        )

    assert exc_info.value.details["field"] == f"slurm_env.{reserved_key}"


def test_submit_job_array_rejects_reserved_slurm_env_before_manifest_or_sbatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for reserved slurm_env")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.submit_job_array(
            job_type="run_shud_forecast_array",
            cycle_id="cycle_001",
            stage_name="forecast",
            tasks=[_fake_array_task("run_001", "model_001")],
            manifest={
                "run_id": "cycle_001",
                "model_id": "model_001",
                "workspace_dir": str(tmp_path / "workspace"),
                "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
                "slurm_env": {"NHMS_MANIFEST_INDEX": "/tmp/evil.json"},
            },
        )

    assert exc_info.value.details["field"] == "slurm_env.NHMS_MANIFEST_INDEX"
    assert not list((tmp_path / "workspace").glob("cycle_001/manifests/*.json"))


@pytest.mark.parametrize(
    ("manifest_update", "secret_text"),
    [
        (
            {"DATABASE_URL": "postgresql://nhms:supersecret@db.prod.example/nhms"},
            "supersecret",
        ),
        ({"database_dsn": "postgresql://nhms@db.prod.example/nhms"}, "database_dsn"),
        ({"metadata": {"callback_uri": "https://user:supersecret@example.com/notify"}}, "supersecret"),
        ({"output_uri": "s3://bucket/prod?token=supersecret"}, "supersecret"),
    ],
)
def test_submit_job_rejects_secret_manifest_fields_before_sbatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    manifest_update: dict[str, object],
    secret_text: str,
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for secret manifest fields")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.submit_job(
            SubmitJobRequest(
                run_id="run_001",
                model_id="model_001",
                job_type="convert_canonical",
                manifest={
                    **_production_manifest(tmp_path, "convert_canonical"),
                    **manifest_update,
                    "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
                },
            )
        )

    assert secret_text not in json.dumps(exc_info.value.details)


@pytest.mark.parametrize(
    ("manifest_update", "secret_text"),
    [
        (
            {"https://user:supersecret@example.com/callback": "notify"},
            "https://user:supersecret@example.com/callback",
        ),
        (
            {"metadata": {"s3://bucket/path?token=supersecret": "signed"}},
            "s3://bucket/path?token=supersecret",
        ),
        ({"metadata": {"database_dsn": "postgresql://nhms@db.prod.example/nhms"}}, "database_dsn"),
        ({"metadata": {"request_signature": "signed"}}, "request_signature"),
    ],
)
def test_submit_job_rejects_secret_manifest_keys_without_raw_error_or_sbatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    manifest_update: dict[str, object],
    secret_text: str,
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for secret manifest keys")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.submit_job(
            SubmitJobRequest(
                run_id="run_001",
                model_id="model_001",
                job_type="convert_canonical",
                manifest={
                    **_production_manifest(tmp_path, "convert_canonical"),
                    **manifest_update,
                    "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
                },
            )
        )

    details = json.dumps(exc_info.value.details)
    assert exc_info.value.details["findings"][0]["field"].endswith("[redacted]")
    assert secret_text not in details
    assert "supersecret" not in details


def test_submit_job_rejects_secret_unsafe_manifest_key_before_unsafe_field_echo(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    gateway = _production_gateway(tmp_path)
    raw_key = "https://user:supersecret@example.com/callback"

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for secret unsafe manifest keys")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.submit_job(
            SubmitJobRequest(
                run_id="run_001",
                model_id="model_001",
                job_type="convert_canonical",
                manifest={
                    **_production_manifest(tmp_path, "convert_canonical"),
                    raw_key: "notify",
                    "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
                },
            )
        )

    assert exc_info.value.message == "Manifest rejects secret-bearing fields and URL values."
    details = json.dumps(exc_info.value.details)
    assert raw_key not in details
    assert "supersecret" not in details
    assert exc_info.value.details["findings"][0] == {"field": "manifest.[redacted]", "reason": "url_userinfo"}


def test_submit_job_allows_safe_nested_metadata_keys_and_values(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del kwargs
        assert Path(command[0]).name == "sbatch"
        return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 12345\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    record = gateway.submit_job(
        SubmitJobRequest(
            run_id="run_001",
            model_id="model_001",
            job_type="convert_canonical",
            manifest={
                **_production_manifest(tmp_path, "convert_canonical"),
                "metadata": {
                    "callback_uri": "https://example.com/notify",
                    "safe_key": "safe/value",
                    "grid_signature": "sha256:" + "a" * 64,
                },
                "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
            },
        )
    )

    assert record.job_id == "12345"
    assert record.manifest["metadata"]["callback_uri"] == "https://example.com/notify"
    assert record.manifest["metadata"]["grid_signature"] == "sha256:" + "a" * 64


@pytest.mark.parametrize(
    ("manifest_update", "secret_text"),
    [
        (
            {"DATABASE_URL": "postgresql://nhms:supersecret@db.prod.example/nhms"},
            "supersecret",
        ),
        ({"database_uri": "postgresql://nhms@db.prod.example/nhms"}, "database_uri"),
        ({"metadata": {"callback_uri": "https://user:supersecret@example.com/notify"}}, "supersecret"),
        ({"object_store_root": "s3://bucket/prod?signature=supersecret"}, "supersecret"),
    ],
)
def test_submit_job_array_rejects_secret_manifest_fields_before_manifest_or_sbatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    manifest_update: dict[str, object],
    secret_text: str,
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for secret manifest fields")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.submit_job_array(
            job_type="run_shud_forecast_array",
            cycle_id="cycle_001",
            stage_name="forecast",
            tasks=[_fake_array_task("run_001", "model_001")],
            manifest={
                "run_id": "cycle_001",
                "model_id": "model_001",
                "workspace_dir": str(tmp_path / "workspace"),
                "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
                **manifest_update,
            },
        )

    assert secret_text not in json.dumps(exc_info.value.details)
    assert not list((tmp_path / "workspace").glob("cycle_001/manifests/*.json"))


@pytest.mark.parametrize(
    ("manifest_update", "secret_text"),
    [
        (
            {"https://user:supersecret@example.com/callback": "notify"},
            "https://user:supersecret@example.com/callback",
        ),
        (
            {"metadata": {"s3://bucket/path?token=supersecret": "signed"}},
            "s3://bucket/path?token=supersecret",
        ),
        ({"metadata": {"database_uri": "postgresql://nhms@db.prod.example/nhms"}}, "database_uri"),
    ],
)
def test_submit_job_array_rejects_secret_manifest_keys_before_manifest_or_sbatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    manifest_update: dict[str, object],
    secret_text: str,
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for secret manifest keys")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.submit_job_array(
            job_type="run_shud_forecast_array",
            cycle_id="cycle_001",
            stage_name="forecast",
            tasks=[_fake_array_task("run_001", "model_001")],
            manifest={
                "run_id": "cycle_001",
                "model_id": "model_001",
                "workspace_dir": str(tmp_path / "workspace"),
                "slurm_job_type_templates": dict(DEFAULT_JOB_TYPE_TEMPLATES),
                **manifest_update,
            },
        )

    details = json.dumps(exc_info.value.details)
    assert secret_text not in details
    assert "supersecret" not in details
    assert exc_info.value.details["findings"][0]["field"].endswith("[redacted]")
    assert not list((tmp_path / "workspace").glob("cycle_001/manifests/*.json"))


def test_mock_gateway_rejects_secret_manifest_keys_without_recording_job(tmp_path: Path) -> None:
    gateway = MockSlurmGateway(SlurmGatewaySettings(backend="mock", workspace_dir=str(tmp_path / "workspace")))
    raw_key = "s3://bucket/path?token=supersecret"

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.submit_job(
            SubmitJobRequest(
                run_id="run_001",
                model_id="model_001",
                job_type="run_shud_analysis",
                manifest={"run_id": "run_001", "model_id": "model_001", raw_key: "signed"},
            )
        )

    details = json.dumps(exc_info.value.details)
    assert raw_key not in details
    assert "supersecret" not in details
    assert gateway._jobs == {}


def test_mock_gateway_rejects_array_secret_manifest_keys_without_recording_job(tmp_path: Path) -> None:
    gateway = MockSlurmGateway(SlurmGatewaySettings(backend="mock", workspace_dir=str(tmp_path / "workspace")))
    raw_key = "https://user:supersecret@example.com/callback"

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.submit_job_array(
            {
                "job_type": "run_shud_forecast_array",
                "cycle_id": "cycle_001",
                "stage_name": "forecast",
                "tasks": [_fake_array_task("run_001", "model_001")],
                "manifest": {"run_id": "cycle_001", "model_id": "model_001", "metadata": {raw_key: "notify"}},
            }
        )

    details = json.dumps(exc_info.value.details)
    assert raw_key not in details
    assert "supersecret" not in details
    assert gateway._jobs == {}


def test_mock_gateway_rejects_array_over_entry_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from packages.common import manifest_index as manifest_index_module

    gateway = MockSlurmGateway(SlurmGatewaySettings(backend="mock", workspace_dir=str(tmp_path / "workspace")))
    monkeypatch.setattr(manifest_index_module, "MAX_MANIFEST_INDEX_ENTRIES", 1)

    with pytest.raises(ManifestValidationError) as exc_info:
        gateway.submit_job_array(
            {
                "job_type": "run_shud_forecast_array",
                "cycle_id": "cycle_001",
                "stage_name": "forecast",
                "tasks": [
                    _fake_array_task("run_001", "model_001"),
                    _fake_array_task("run_002", "model_002"),
                ],
            }
        )

    assert exc_info.value.details["entry_limit"] == 1


def test_manifest_injection_rejected(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for invalid manifests")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ManifestValidationError):
        gateway.submit_job(
            SubmitJobRequest(run_id="run_001;rm", model_id="model_001", job_type="run_shud_analysis")
        )


def _refuse_sbatch(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for array-capable single submit")

    monkeypatch.setattr(subprocess, "run", fake_run)


def _authorized_array_manifest(tmp_path: Path, job_type: str) -> dict[str, object]:
    """A single-submit manifest carrying everything an array template needs.

    The refusal must not be an accident of some later validation failing first:
    this manifest names a real manifest index inside the workspace under the
    cycle's manifests directory plus the matching cohort-neutral array log dir,
    so ``_bound_production_array_log_dir`` resolves instead of raising.
    """

    workspace = tmp_path / "workspace"
    index_path = workspace / "cycle_001" / MANIFESTS_DIRNAME / f"{job_type}_index_20260512T000000.json"
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(
        json.dumps([{**_fake_array_task("run_001", "model_001"), "task_id": 0, "workspace_dir": str(workspace)}]),
        encoding="utf-8",
    )
    manifest = dict(_production_manifest(tmp_path, job_type))
    manifest["manifest_index_path"] = str(index_path)
    manifest["array_log_dir"] = str(workspace / "cycle_001" / ARRAY_LOGS_DIRNAME / index_path.stem)
    return manifest


@pytest.mark.parametrize("job_type", _PRODUCTION_ARRAY_JOB_TYPES)
def test_array_capable_job_type_rejected_from_single_submit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    job_type: str,
) -> None:
    gateway = _production_gateway(tmp_path)
    _refuse_sbatch(monkeypatch)

    with pytest.raises(SlurmValidationError) as exc_info:
        gateway.submit_job(SubmitJobRequest(manifest=_authorized_array_manifest(tmp_path, job_type)))

    assert exc_info.value.details["endpoint"] == "/api/v1/slurm/job-arrays"
    assert exc_info.value.details["job_type"] == job_type


class _SbatchReached(Exception):
    """Raised by the stub when a submit actually gets as far as calling sbatch."""


@pytest.mark.parametrize("job_type", _PRODUCTION_ARRAY_JOB_TYPES)
def test_authorized_array_manifest_reaches_sbatch_once_the_refusal_is_removed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    job_type: str,
) -> None:
    """The mutation control for the refusal test above.

    The array refusal sits before every other validation, so "no sbatch call"
    alone cannot tell a refusal apart from a manifest that some later check
    would have rejected anyway. Removing only the refusal must let the very same
    request reach the scheduler: that is what proves `_authorized_array_manifest`
    is authorizable and that the refusal -- not a downstream failure -- is what
    stopped it.
    """

    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr("services.slurm_gateway.real_backend.array_capable_job_types", lambda *_: frozenset())
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        calls.append(command)
        if Path(command[0]).name == "sbatch":
            raise _SbatchReached(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(_SbatchReached):
        gateway.submit_job(SubmitJobRequest(manifest=_authorized_array_manifest(tmp_path, job_type)))

    assert any(Path(command[0]).name == "sbatch" for command in calls)


def test_array_capable_job_type_rejected_from_single_submit_despite_template_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A deployment override cannot narrow the refused set.

    Remapping a production array job type to a non-array template must not
    un-refuse it: the default mapping still binds it to an array template.
    """

    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir="infra/sbatch",
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            job_type_templates={
                **DEFAULT_JOB_TYPE_TEMPLATES,
                "save_state_snapshot_array": "save_state_snapshot.sbatch",
            },
            workspace_dir=str(tmp_path / "workspace"),
        )
    )
    _refuse_sbatch(monkeypatch)

    with pytest.raises(SlurmValidationError) as exc_info:
        gateway.submit_job(
            SubmitJobRequest(manifest=_authorized_array_manifest(tmp_path, "save_state_snapshot_array"))
        )

    assert exc_info.value.details["endpoint"] == "/api/v1/slurm/job-arrays"


def test_deployment_mapped_array_template_is_refused_from_single_submit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A deployment override can only widen the refused set.

    A job type the defaults never mention is refused as soon as the deployment
    points it at a production array template.
    """

    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir="infra/sbatch",
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            job_type_templates={**DEFAULT_JOB_TYPE_TEMPLATES, "custom_array": "run_shud_forecast_array.sbatch"},
            workspace_dir=str(tmp_path / "workspace"),
        )
    )
    _refuse_sbatch(monkeypatch)
    manifest = {**_authorized_array_manifest(tmp_path, "run_shud_forecast_array"), "job_type": "custom_array"}

    with pytest.raises(SlurmValidationError) as exc_info:
        gateway.submit_job(SubmitJobRequest(manifest=manifest))

    assert exc_info.value.details["endpoint"] == "/api/v1/slurm/job-arrays"
    assert exc_info.value.details["job_type"] == "custom_array"


def test_submit_job_array_still_submits_save_state_snapshot_array(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The array entrypoint keeps accepting the job type the single one refuses."""

    gateway = _production_gateway(tmp_path)
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        commands.append(list(command))
        return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 12345\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    tasks = [
        {**_fake_array_task("run_001", "model_001"), "workspace_dir": str(tmp_path / "workspace")},
        {**_fake_array_task("run_002", "model_002"), "workspace_dir": str(tmp_path / "workspace")},
    ]

    record = gateway.submit_job_array(
        job_type="save_state_snapshot_array",
        cycle_id="cycle_001",
        stage_name="save_state",
        tasks=tasks,
        manifest=_production_manifest(tmp_path, "save_state_snapshot_array"),
    )

    sbatch_commands = [command for command in commands if Path(command[0]).name == "sbatch"]
    assert len(sbatch_commands) == 1
    assert any(argument.startswith("--array=0-1%") for argument in sbatch_commands[0])
    assert record.manifest["array_task_count"] == 2


def test_unsupported_legacy_job_type_rejected_before_submission(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        raise AssertionError("subprocess.run must not be called for unsupported job_type")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(TemplateNotFoundError):
        gateway.submit_job(SubmitJobRequest(run_id="run_001", model_id="model_001", job_type="legacy_unsupported"))


def test_retired_smoke_job_type_is_refused_by_the_default_mapping(monkeypatch, tmp_path):
    """#3233 D2: ``smoke`` has no template any more; a manual submit gets TEMPLATE_NOT_FOUND.

    The gateway is built on the shipped default mapping (no ``job_type_templates``
    passed) and the production template directory, so the refusal comes from the
    mapping itself, not from a test-local one.
    """

    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir="infra/sbatch",
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            workspace_dir=str(tmp_path / "workspace"),
        )
    )
    calls: list[object] = []

    def fake_run(command, **kwargs):
        del kwargs
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 12345\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(TemplateNotFoundError) as exc_info:
        gateway.submit_job(SubmitJobRequest(manifest=_production_manifest(tmp_path, "smoke")))

    assert exc_info.value.code == "TEMPLATE_NOT_FOUND"
    assert exc_info.value.status_code == 404
    assert calls == []


def test_sandboxed_environment_restricts_template_access(tmp_path):
    template_dir = _write_template(
        tmp_path,
        content="{{ cycler.__init__.__globals__.os.system('echo unsafe') }}",
    )
    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir=str(template_dir),
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            job_type_templates={"run_shud_forecast_array": "run.sbatch"},
        )
    )

    with pytest.raises(SecurityError):
        gateway.render_template(
            "run_shud_forecast_array",
            {"run_id": "run_001", "model_id": "model_001", "job_type": "run_shud_forecast_array"},
        )


def test_subprocess_timeout_handling(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del kwargs
        raise subprocess.TimeoutExpired(command, 30)

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(SlurmTimeoutError):
        gateway.submit_job(SubmitJobRequest(run_id="run_001", model_id="model_001", job_type="run_shud_analysis"))


def test_factory_returns_real_gateway_for_slurm_backend(tmp_path):
    gateway = create_gateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir=str(_write_template(tmp_path)),
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
        )
    )

    assert isinstance(gateway, RealSlurmGateway)


def test_health_check_success_and_failure(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)

    def success(command, **kwargs):
        del kwargs
        return subprocess.CompletedProcess(command, 0, stdout="slurm 24.05.1\n", stderr="")

    monkeypatch.setattr(subprocess, "run", success)
    healthy = gateway.health()
    assert healthy.backend == "slurm"
    assert healthy.status == "healthy"
    assert healthy.healthy is True
    assert healthy.version == "slurm 24.05.1"
    assert healthy.error is None
    assert set(healthy.binaries) == {"sbatch", "squeue", "sacct", "scancel"}
    assert all(probe.resolved and probe.executable for probe in healthy.binaries.values())

    def failure(command, **kwargs):
        del kwargs
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="missing binary")

    monkeypatch.setattr(subprocess, "run", failure)
    response = gateway.health()
    assert response.backend == "slurm"
    assert response.status == "unhealthy"
    assert response.healthy is False
    assert response.version == ""
    assert response.error
    assert all(not probe.executable for probe in response.binaries.values())


def test_health_survives_non_slurm_probe_exception(monkeypatch, tmp_path):
    # A probe failure that is NOT a SlurmGatewayError (e.g. PermissionError raised
    # below the wrapping layer) must still degrade to a structured healthy=false
    # response so /api/v1/slurm/health never returns a 500.
    gateway = _gateway(tmp_path)

    def boom(command, **kwargs):
        del kwargs
        raise PermissionError("secret-token leaked in message")

    monkeypatch.setattr(subprocess, "run", boom)
    response = gateway.health()
    assert response.status == "unhealthy"
    assert response.healthy is False
    assert all(not probe.executable for probe in response.binaries.values())


def test_fetch_logs_refuses_symlink(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_001",
        model_id="model_001",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
    )
    secret_path = tmp_path / "secret.txt"
    secret_path.write_text("secret", encoding="utf-8")
    log_dir = tmp_path / "workspace" / "run_001" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "12345.out").symlink_to(secret_path)

    response = gateway.fetch_logs("12345")

    assert response.logs == ""
    assert response.truncated is False


def test_fetch_logs_refuses_symlink_swap_between_validation_and_open(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_001",
        model_id="model_001",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
    )
    secret_path = tmp_path / "secret.txt"
    secret_path.write_text("target-secret", encoding="utf-8")
    log_dir = tmp_path / "workspace" / "run_001" / "logs"
    log_dir.mkdir(parents=True)
    log_path = log_dir / "12345.out"
    log_path.write_text("safe log", encoding="utf-8")

    original_stat = os.stat
    swapped = False

    def swapping_stat(path, *args, **kwargs):
        nonlocal swapped
        result = original_stat(path, *args, **kwargs)
        if not swapped and path == log_path.name and kwargs.get("dir_fd") is not None:
            swapped = True
            log_path.unlink()
            log_path.symlink_to(secret_path)
        return result

    monkeypatch.setattr(os, "stat", swapping_stat)

    response = gateway.fetch_logs("12345")

    assert swapped is True
    assert response.logs == ""
    assert response.truncated is False
    assert "target-secret" not in response.model_dump_json()


def test_fetch_logs_regular_file_is_bounded_and_marked_truncated(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    monkeypatch.setattr("services.slurm_gateway.real_backend.MAX_LOG_BYTES", 8)
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_001",
        model_id="model_001",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
    )
    log_dir = tmp_path / "workspace" / "run_001" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "12345.out").write_text("0123456789abcdef", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.logs == "01234567" + LOG_TRUNCATION_MARKER
    assert response.truncated is True


def test_fetch_logs_after_restart_uses_durable_workspace_path(monkeypatch, tmp_path) -> None:
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        return subprocess.CompletedProcess([], 1, stdout="", stderr="sacct unavailable")

    monkeypatch.setattr(subprocess, "run", fake_run)
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_001",
        model_id="model_001",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
    )
    log_dir = tmp_path / "workspace" / "run_001" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "12345.out").write_text("durable stdout", encoding="utf-8")

    gateway._jobs.clear()
    response = gateway.fetch_logs("12345")

    assert response.run_id == "12345"
    assert response.logs == "durable stdout"
    assert response.metadata_complete is False


def test_fetch_logs_restart_without_record_reports_incomplete_metadata(monkeypatch, tmp_path) -> None:
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        return subprocess.CompletedProcess([], 1, stdout="", stderr="sacct unavailable")

    monkeypatch.setattr(subprocess, "run", fake_run)
    log_dir = tmp_path / "workspace" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "12345.out").write_text("root stdout", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.logs == "root stdout"
    assert response.metadata_complete is False


def test_array_master_log_aggregates_task_logs(monkeypatch, tmp_path) -> None:
    gateway = _gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_001",
        model_id="model_001",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
    )
    log_dir = tmp_path / "workspace" / "run_001" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("task 0 stdout", encoding="utf-8")
    (log_dir / "12345_0.err").write_text("task 0 stderr", encoding="utf-8")
    (log_dir / "12345_1.out").write_text("task 1 stdout", encoding="utf-8")
    (log_dir / "12345_1.err").write_text("task 1 stderr", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "task 0 stdout",
            "stderr": "task 0 stderr",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": False,
            "identity_complete": False,
        },
        {
            "task_id": 1,
            "stdout": "task 1 stdout",
            "stderr": "task 1 stderr",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": False,
            "identity_complete": False,
        },
    ]
    assert "model_id" not in response.array_task_logs[0]
    assert "run_id" not in response.array_task_logs[0]


def test_missing_task_log_does_not_discard_existing(monkeypatch, tmp_path) -> None:
    gateway = _gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_001",
        model_id="model_001",
        status=SlurmJobStatus.FAILED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
    )
    log_dir = tmp_path / "workspace" / "run_001" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("task 0 stdout", encoding="utf-8")
    (log_dir / "12345_1.err").write_text("task 1 stderr", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "task 0 stdout",
            "stderr": "",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": True,
            "identity_complete": False,
        },
        {
            "task_id": 1,
            "stdout": "",
            "stderr": "task 1 stderr",
            "truncated": False,
            "missing_stdout": True,
            "missing_stderr": False,
            "identity_complete": False,
        },
    ]


def _write_array_manifest_index(path: Path, *members: tuple[str, str]) -> Path:
    entries = [
        {
            "task_id": index,
            "model_id": model_id,
            "basin_version_id": f"basin_{index}",
            "river_network_version_id": f"river_{index}",
            "run_id": run_id,
            "source_id": "GFS",
            "cycle_time": "2026-05-08T12:00:00Z",
            "workspace_dir": str(path.parent),
        }
        for index, (run_id, model_id) in enumerate(members)
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def test_array_log_dir_helper_binds_workspace_cycle_and_safe_index_stem(tmp_path: Path) -> None:
    workspace_root = tmp_path / "workspace"
    index_path = workspace_root / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json"
    expected = workspace_root / "cycle_001" / ARRAY_LOGS_DIRNAME / index_path.stem

    assert array_log_dir(workspace_root, "cycle_001", index_path) == expected
    assert array_log_dir(workspace_root, "cycle_001", str(index_path)) == expected
    gateway = _production_gateway(tmp_path)
    assert gateway._array_log_dir(workspace_root, "cycle_001", index_path) == expected


def test_array_log_dir_helper_rejects_unsafe_index_stem_and_escape(tmp_path: Path) -> None:
    workspace_root = tmp_path / "workspace"
    with pytest.raises(SlurmValidationError, match="not a safe array log directory component"):
        array_log_dir(workspace_root, "cycle_001", "bad stem.json")
    with pytest.raises(SlurmValidationError, match="not a safe array log directory component"):
        array_log_dir(workspace_root, "cycle_001", "..")
    with pytest.raises(SlurmValidationError, match="outside the configured workspace directory"):
        array_log_dir(workspace_root, "..", "manifest_index.json")


def test_submit_job_array_creates_cohort_neutral_log_directory_before_sbatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    gateway = _production_gateway(tmp_path)
    observed: dict[str, object] = {}

    def fake_run(command, **kwargs):
        del kwargs
        script = Path(command[-1]).read_text(encoding="utf-8")
        observed["script"] = script
        output_line = next(line for line in script.splitlines() if line.startswith("#SBATCH --output="))
        log_dir = Path(output_line.split("=", maxsplit=1)[1]).parent
        observed["log_dir"] = log_dir
        observed["log_dir_exists_at_sbatch"] = log_dir.is_dir()
        return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 12345\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    tasks = [
        {**_fake_array_task("leader_run", "model_001"), "workspace_dir": str(tmp_path / "workspace")},
        {**_fake_array_task("member_run", "model_002"), "workspace_dir": str(tmp_path / "workspace")},
    ]
    record = gateway.submit_job_array(
        job_type="run_shud_forecast_array",
        cycle_id="cycle_001",
        stage_name="forecast",
        tasks=tasks,
        manifest=_production_manifest(tmp_path, "run_shud_forecast_array"),
    )

    expected_log_dir = Path(str(observed["log_dir"]))
    script = str(observed["script"])
    index_stem = Path(record.manifest["manifest_index_path"]).stem
    assert observed["log_dir_exists_at_sbatch"] is True
    assert expected_log_dir == tmp_path / "workspace" / "cycle_001" / "array_logs" / index_stem
    assert f"#SBATCH --output={expected_log_dir}/%A_%a.out" in script
    assert f"#SBATCH --error={expected_log_dir}/%A_%a.err" in script
    assert "leader_run" not in script.split("#SBATCH --output=", maxsplit=1)[1].splitlines()[0]
    assert "leader_run" not in script.split("#SBATCH --error=", maxsplit=1)[1].splitlines()[0]
    assert "leader_run/logs" not in script
    assert expected_log_dir.is_dir()


def test_array_master_logs_join_exact_manifest_identity(monkeypatch, tmp_path) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json",
        ("run_alpha", "model_alpha"),
        ("run_beta", "model_beta"),
    )
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_alpha",
        model_id="model_alpha",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_alpha",
            "cycle_id": "cycle_001",
            "manifest_index_path": str(index_path),
        },
    )
    log_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / index_path.stem
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("alpha stdout", encoding="utf-8")
    (log_dir / "12345_0.err").write_text("alpha stderr", encoding="utf-8")
    (log_dir / "12345_1.out").write_text("beta stdout", encoding="utf-8")
    (log_dir / "12345_1.err").write_text("beta stderr", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "alpha stdout",
            "stderr": "alpha stderr",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": False,
            "model_id": "model_alpha",
            "run_id": "run_alpha",
            "identity_complete": True,
        },
        {
            "task_id": 1,
            "stdout": "beta stdout",
            "stderr": "beta stderr",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": False,
            "model_id": "model_beta",
            "run_id": "run_beta",
            "identity_complete": True,
        },
    ]


def test_array_log_lookup_after_restart_uses_exact_neutral_index(monkeypatch, tmp_path) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        return subprocess.CompletedProcess([], 1, stdout="", stderr="sacct unavailable")

    monkeypatch.setattr(subprocess, "run", fake_run)
    older = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T110000.json",
        ("run_old", "model_old"),
        ("run_other", "model_other"),
    )
    newer = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T130000.json",
        ("run_new", "model_new"),
        ("run_fresh", "model_fresh"),
    )
    exact = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json",
        ("run_alpha", "model_alpha"),
        ("run_beta", "model_beta"),
    )
    log_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / exact.stem
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("alpha stdout", encoding="utf-8")
    (log_dir / "12345_1.out").write_text("beta stdout", encoding="utf-8")
    del older, newer

    response = gateway.fetch_logs("12345")

    by_task = {entry["task_id"]: entry for entry in response.array_task_logs or []}
    assert by_task[0]["stdout"] == "alpha stdout"
    assert by_task[0]["model_id"] == "model_alpha"
    assert by_task[0]["run_id"] == "run_alpha"
    assert by_task[0]["identity_complete"] is True
    assert by_task[1]["stdout"] == "beta stdout"
    assert by_task[1]["model_id"] == "model_beta"
    assert by_task[1]["run_id"] == "run_beta"
    assert by_task[1]["identity_complete"] is True
    assert response.metadata_complete is False


def test_legacy_leader_run_logs_remain_readable_without_false_identity(monkeypatch, tmp_path) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="leader_run",
        model_id="model_leader",
        status=SlurmJobStatus.FAILED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={"run_id": "leader_run"},
    )
    log_dir = tmp_path / "workspace" / "leader_run" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("legacy task 0", encoding="utf-8")
    (log_dir / "12345_1.err").write_text("legacy task 1", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "legacy task 0",
            "stderr": "",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": True,
            "identity_complete": False,
        },
        {
            "task_id": 1,
            "stdout": "",
            "stderr": "legacy task 1",
            "truncated": False,
            "missing_stdout": True,
            "missing_stderr": False,
            "identity_complete": False,
        },
    ]
    assert "model_id" not in response.array_task_logs[0]
    assert "run_id" not in response.array_task_logs[0]


def test_corrupt_manifest_index_preserves_log_content_without_identity(monkeypatch, tmp_path) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json"
    index_path.parent.mkdir(parents=True)
    index_path.write_text("{not-json", encoding="utf-8")
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_alpha",
        model_id="model_alpha",
        status=SlurmJobStatus.FAILED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_alpha",
            "cycle_id": "cycle_001",
            "manifest_index_path": str(index_path),
        },
    )
    log_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / index_path.stem
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("readable stdout", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "readable stdout",
            "stderr": "",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": True,
            "identity_complete": False,
        }
    ]
    assert "model_id" not in response.array_task_logs[0]
    assert "run_id" not in response.array_task_logs[0]


def test_fifo_array_log_does_not_block_or_claim_identity(monkeypatch, tmp_path) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json",
        ("run_alpha", "model_alpha"),
    )
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_alpha",
        model_id="model_alpha",
        status=SlurmJobStatus.FAILED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_alpha",
            "cycle_id": "cycle_001",
            "manifest_index_path": str(index_path),
        },
    )
    log_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / index_path.stem
    log_dir.mkdir(parents=True)
    fifo_path = log_dir / "12345_0.out"
    try:
        os.mkfifo(fifo_path)
    except OSError as exc:
        pytest.skip(f"fifo creation is not supported: {exc}")
    (log_dir / "12345_0.err").write_text("safe stderr", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "",
            "stderr": "safe stderr",
            "truncated": False,
            "missing_stdout": True,
            "missing_stderr": False,
            "model_id": "model_alpha",
            "run_id": "run_alpha",
            "identity_complete": True,
        }
    ]


def _nested_manifest_index_payload(depth: int = 20_000) -> bytes:
    return ("[" + '{"k":' * depth + "1" + "}" * depth + "]").encode("ascii")


def test_symlink_leaf_manifest_index_preserves_logs_without_identity(monkeypatch, tmp_path) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    target_index = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T130000.json",
        ("run_wrong", "model_wrong"),
    )
    index_path = tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json"
    try:
        index_path.symlink_to(target_index)
    except OSError as exc:
        pytest.skip(f"symlink creation is not supported: {exc}")
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_alpha",
        model_id="model_alpha",
        status=SlurmJobStatus.FAILED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_alpha",
            "cycle_id": "cycle_001",
            "manifest_index_path": str(index_path),
        },
    )
    log_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / index_path.stem
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("readable stdout", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "readable stdout",
            "stderr": "",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": True,
            "identity_complete": False,
        }
    ]
    assert "model_id" not in response.array_task_logs[0]
    assert "run_id" not in response.array_task_logs[0]


def test_symlink_ancestor_manifest_index_preserves_logs_without_identity(monkeypatch, tmp_path) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    real_index = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "real_manifests" / "forecast_index_20260508T120000.json",
        ("run_wrong", "model_wrong"),
    )
    manifests_link = tmp_path / "workspace" / "cycle_001" / "manifests"
    try:
        manifests_link.symlink_to(real_index.parent)
    except OSError as exc:
        pytest.skip(f"symlink creation is not supported: {exc}")
    index_path = manifests_link / real_index.name
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_alpha",
        model_id="model_alpha",
        status=SlurmJobStatus.FAILED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_alpha",
            "cycle_id": "cycle_001",
            "manifest_index_path": str(index_path),
        },
    )
    log_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / index_path.stem
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("readable stdout", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "readable stdout",
            "stderr": "",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": True,
            "identity_complete": False,
        }
    ]
    assert "model_id" not in response.array_task_logs[0]
    assert "run_id" not in response.array_task_logs[0]


def test_deeply_nested_manifest_index_preserves_logs_without_identity(monkeypatch, tmp_path) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json"
    index_path.parent.mkdir(parents=True)
    index_path.write_bytes(_nested_manifest_index_payload())
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_alpha",
        model_id="model_alpha",
        status=SlurmJobStatus.FAILED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_alpha",
            "cycle_id": "cycle_001",
            "manifest_index_path": str(index_path),
        },
    )
    log_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / index_path.stem
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("readable stdout", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "readable stdout",
            "stderr": "",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": True,
            "identity_complete": False,
        }
    ]
    assert "model_id" not in response.array_task_logs[0]
    assert "run_id" not in response.array_task_logs[0]


def test_invalid_utf8_manifest_index_preserves_logs_without_identity(monkeypatch, tmp_path) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json"
    index_path.parent.mkdir(parents=True)
    index_path.write_bytes(b"[\xff\xfe]")
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_alpha",
        model_id="model_alpha",
        status=SlurmJobStatus.FAILED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_alpha",
            "cycle_id": "cycle_001",
            "manifest_index_path": str(index_path),
        },
    )
    log_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / index_path.stem
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("readable stdout", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "readable stdout",
            "stderr": "",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": True,
            "identity_complete": False,
        }
    ]
    assert "model_id" not in response.array_task_logs[0]
    assert "run_id" not in response.array_task_logs[0]


def _assert_fetch_logs_does_not_bind_wrong_array_content(response, wrong_content: str) -> None:
    dumped = response.model_dump_json()
    assert wrong_content not in dumped
    assert wrong_content not in response.logs
    if response.array_task_logs is None:
        return
    for entry in response.array_task_logs:
        assert wrong_content not in (entry.get("stdout") or "")
        assert wrong_content not in (entry.get("stderr") or "")
        assert entry.get("identity_complete") is not True


def test_symlink_leaf_array_log_dir_does_not_bind_wrong_content_to_exact_index(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_1" / "manifests" / "forecast_index_20260829.json",
        ("run_right", "model_right"),
    )
    expected_log_dir = tmp_path / "workspace" / "cycle_1" / "array_logs" / index_path.stem
    sibling = tmp_path / "workspace" / "cycle_1" / "array_logs" / "other"
    sibling.mkdir(parents=True)
    (sibling / "12345.out").write_text("WRONG CONTENT", encoding="utf-8")
    (sibling / "12345_0.out").write_text("WRONG CONTENT", encoding="utf-8")
    try:
        expected_log_dir.symlink_to(sibling)
    except OSError as exc:
        pytest.skip(f"symlink creation is not supported: {exc}")
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_right",
        model_id="model_right",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_right",
            "cycle_id": "cycle_1",
            "manifest_index_path": str(index_path),
            "array_log_dir": str(expected_log_dir),
        },
    )

    response = gateway.fetch_logs("12345")

    _assert_fetch_logs_does_not_bind_wrong_array_content(response, "WRONG CONTENT")


def test_symlink_ancestor_array_logs_does_not_bind_wrong_content_to_exact_index(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_1" / "manifests" / "forecast_index_20260829.json",
        ("run_right", "model_right"),
    )
    real_array_logs = tmp_path / "workspace" / "cycle_1" / "real_array_logs"
    diverted = real_array_logs / index_path.stem
    diverted.mkdir(parents=True)
    (diverted / "12345.out").write_text("WRONG CONTENT", encoding="utf-8")
    (diverted / "12345_0.out").write_text("WRONG CONTENT", encoding="utf-8")
    array_logs_link = tmp_path / "workspace" / "cycle_1" / "array_logs"
    try:
        array_logs_link.symlink_to(real_array_logs)
    except OSError as exc:
        pytest.skip(f"symlink creation is not supported: {exc}")
    expected_log_dir = array_logs_link / index_path.stem
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_right",
        model_id="model_right",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_right",
            "cycle_id": "cycle_1",
            "manifest_index_path": str(index_path),
            "array_log_dir": str(expected_log_dir),
        },
    )

    response = gateway.fetch_logs("12345")

    _assert_fetch_logs_does_not_bind_wrong_array_content(response, "WRONG CONTENT")


def test_symlink_ancestor_cycle_dir_does_not_bind_wrong_content_to_exact_index(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    real_cycle = tmp_path / "workspace" / "real_cycle_1"
    index_path = _write_array_manifest_index(
        real_cycle / "manifests" / "forecast_index_20260829.json",
        ("run_right", "model_right"),
    )
    diverted = real_cycle / "array_logs" / index_path.stem
    diverted.mkdir(parents=True)
    (diverted / "12345.out").write_text("WRONG CONTENT", encoding="utf-8")
    (diverted / "12345_0.out").write_text("WRONG CONTENT", encoding="utf-8")
    cycle_link = tmp_path / "workspace" / "cycle_1"
    try:
        cycle_link.symlink_to(real_cycle)
    except OSError as exc:
        pytest.skip(f"symlink creation is not supported: {exc}")
    linked_index = cycle_link / "manifests" / index_path.name
    expected_log_dir = cycle_link / "array_logs" / index_path.stem
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_right",
        model_id="model_right",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_right",
            "cycle_id": "cycle_1",
            "manifest_index_path": str(linked_index),
            "array_log_dir": str(expected_log_dir),
        },
    )

    response = gateway.fetch_logs("12345")

    _assert_fetch_logs_does_not_bind_wrong_array_content(response, "WRONG CONTENT")


def test_stored_array_log_dir_at_different_contained_directory_does_not_bind_to_exact_index(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_1" / "manifests" / "forecast_index_20260829.json",
        ("run_right", "model_right"),
    )
    expected_log_dir = tmp_path / "workspace" / "cycle_1" / "array_logs" / index_path.stem
    expected_log_dir.mkdir(parents=True)
    diverted = tmp_path / "workspace" / "cycle_1" / "array_logs" / "other"
    diverted.mkdir(parents=True)
    (diverted / "12345.out").write_text("WRONG CONTENT", encoding="utf-8")
    (diverted / "12345_0.out").write_text("WRONG CONTENT", encoding="utf-8")
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_right",
        model_id="model_right",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_right",
            "cycle_id": "cycle_1",
            "manifest_index_path": str(index_path),
            "array_log_dir": str(diverted),
        },
    )

    response = gateway.fetch_logs("12345")

    _assert_fetch_logs_does_not_bind_wrong_array_content(response, "WRONG CONTENT")


def test_stored_exact_deterministic_array_log_dir_still_joins_identities(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json",
        ("run_alpha", "model_alpha"),
        ("run_beta", "model_beta"),
    )
    log_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / index_path.stem
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("alpha stdout", encoding="utf-8")
    (log_dir / "12345_0.err").write_text("alpha stderr", encoding="utf-8")
    (log_dir / "12345_1.out").write_text("beta stdout", encoding="utf-8")
    (log_dir / "12345_1.err").write_text("beta stderr", encoding="utf-8")
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_alpha",
        model_id="model_alpha",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_alpha",
            "cycle_id": "cycle_001",
            "manifest_index_path": str(index_path),
            "array_log_dir": str(log_dir),
        },
    )

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "alpha stdout",
            "stderr": "alpha stderr",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": False,
            "model_id": "model_alpha",
            "run_id": "run_alpha",
            "identity_complete": True,
        },
        {
            "task_id": 1,
            "stdout": "beta stdout",
            "stderr": "beta stderr",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": False,
            "model_id": "model_beta",
            "run_id": "run_beta",
            "identity_complete": True,
        },
    ]


def test_explicit_symlink_array_log_dir_reads_legacy_fallback_without_identity(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_1" / "manifests" / "forecast_index_20260829.json",
        ("run_right", "model_right"),
    )
    expected_log_dir = tmp_path / "workspace" / "cycle_1" / "array_logs" / index_path.stem
    sibling = tmp_path / "workspace" / "cycle_1" / "array_logs" / "other"
    sibling.mkdir(parents=True)
    (sibling / "12345_0.out").write_text("WRONG CONTENT", encoding="utf-8")
    try:
        expected_log_dir.symlink_to(sibling)
    except OSError as exc:
        pytest.skip(f"symlink creation is not supported: {exc}")
    fallback = tmp_path / "workspace" / "run_right" / "logs"
    fallback.mkdir(parents=True)
    (fallback / "12345_0.out").write_text("legacy fallback stdout", encoding="utf-8")
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_right",
        model_id="model_right",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_right",
            "cycle_id": "cycle_1",
            "manifest_index_path": str(index_path),
            "array_log_dir": str(expected_log_dir),
        },
    )

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "legacy fallback stdout",
            "stderr": "",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": True,
            "identity_complete": False,
        }
    ]
    assert "model_id" not in response.array_task_logs[0]
    assert "run_id" not in response.array_task_logs[0]
    _assert_fetch_logs_does_not_bind_wrong_array_content(response, "WRONG CONTENT")


def test_explicit_mismatched_array_log_dir_reads_legacy_fallback_without_identity(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_1" / "manifests" / "forecast_index_20260829.json",
        ("run_right", "model_right"),
    )
    diverted = tmp_path / "workspace" / "cycle_1" / "array_logs" / "other"
    diverted.mkdir(parents=True)
    (diverted / "12345_0.out").write_text("WRONG CONTENT", encoding="utf-8")
    fallback = tmp_path / "workspace" / "run_right" / "logs"
    fallback.mkdir(parents=True)
    (fallback / "12345_0.out").write_text("legacy fallback stdout", encoding="utf-8")
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_right",
        model_id="model_right",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_right",
            "cycle_id": "cycle_1",
            "manifest_index_path": str(index_path),
            "array_log_dir": str(diverted),
        },
    )

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "legacy fallback stdout",
            "stderr": "",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": True,
            "identity_complete": False,
        }
    ]
    assert "model_id" not in response.array_task_logs[0]
    assert "run_id" not in response.array_task_logs[0]
    _assert_fetch_logs_does_not_bind_wrong_array_content(response, "WRONG CONTENT")


def test_legacy_record_without_explicit_array_log_dir_joins_leader_path_identity(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json",
        ("run_alpha", "model_alpha"),
        ("run_beta", "model_beta"),
    )
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_alpha",
        model_id="model_alpha",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_alpha",
            "cycle_id": "cycle_001",
            "manifest_index_path": str(index_path),
        },
    )
    log_dir = tmp_path / "workspace" / "run_alpha" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("alpha stdout", encoding="utf-8")
    (log_dir / "12345_0.err").write_text("alpha stderr", encoding="utf-8")
    (log_dir / "12345_1.out").write_text("beta stdout", encoding="utf-8")
    (log_dir / "12345_1.err").write_text("beta stderr", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "alpha stdout",
            "stderr": "alpha stderr",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": False,
            "model_id": "model_alpha",
            "run_id": "run_alpha",
            "identity_complete": True,
        },
        {
            "task_id": 1,
            "stdout": "beta stdout",
            "stderr": "beta stderr",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": False,
            "model_id": "model_beta",
            "run_id": "run_beta",
            "identity_complete": True,
        },
    ]


def test_explicit_mismatched_array_log_dir_scalar_logs_use_fallback(monkeypatch, tmp_path) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_1" / "manifests" / "forecast_index_20260829.json",
        ("run_right", "model_right"),
    )
    diverted = tmp_path / "workspace" / "cycle_1" / "array_logs" / "other"
    diverted.mkdir(parents=True)
    (diverted / "12345.out").write_text("WRONG CONTENT", encoding="utf-8")
    fallback = tmp_path / "workspace" / "run_right" / "logs"
    fallback.mkdir(parents=True)
    (fallback / "12345.out").write_text("fallback scalar", encoding="utf-8")
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_right",
        model_id="model_right",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_right",
            "cycle_id": "cycle_1",
            "manifest_index_path": str(index_path),
            "array_log_dir": str(diverted),
        },
    )

    response = gateway.fetch_logs("12345")

    assert response.logs == "fallback scalar"
    _assert_fetch_logs_does_not_bind_wrong_array_content(response, "WRONG CONTENT")


def test_explicit_symlink_array_log_dir_scalar_logs_use_fallback(monkeypatch, tmp_path) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_1" / "manifests" / "forecast_index_20260829.json",
        ("run_right", "model_right"),
    )
    expected_log_dir = tmp_path / "workspace" / "cycle_1" / "array_logs" / index_path.stem
    sibling = tmp_path / "workspace" / "cycle_1" / "array_logs" / "other"
    sibling.mkdir(parents=True)
    (sibling / "12345.out").write_text("WRONG CONTENT", encoding="utf-8")
    try:
        expected_log_dir.symlink_to(sibling)
    except OSError as exc:
        pytest.skip(f"symlink creation is not supported: {exc}")
    fallback = tmp_path / "workspace" / "run_right" / "logs"
    fallback.mkdir(parents=True)
    (fallback / "12345.out").write_text("fallback scalar", encoding="utf-8")
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_right",
        model_id="model_right",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_right",
            "cycle_id": "cycle_1",
            "manifest_index_path": str(index_path),
            "array_log_dir": str(expected_log_dir),
        },
    )

    response = gateway.fetch_logs("12345")

    assert response.logs == "fallback scalar"
    _assert_fetch_logs_does_not_bind_wrong_array_content(response, "WRONG CONTENT")


def _completed_sacct_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(command, **kwargs):
        del kwargs
        requested = "12345"
        for arg in command:
            if isinstance(arg, str) and arg.startswith("--jobs="):
                requested = arg.split("=", maxsplit=1)[1]
                break
        stdout = f"{requested}|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00\n"
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)


def _assert_array_identity_omitted(entry: dict[str, object]) -> None:
    assert entry["identity_complete"] is False
    assert "model_id" not in entry
    assert "run_id" not in entry


def test_fetch_logs_after_healthy_sacct_restart_joins_exact_neutral_identity(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)
    _completed_sacct_run(monkeypatch)
    exact = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json",
        ("run_alpha", "model_alpha"),
        ("run_beta", "model_beta"),
    )
    log_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / exact.stem
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("alpha stdout", encoding="utf-8")
    (log_dir / "12345_0.err").write_text("alpha stderr", encoding="utf-8")
    (log_dir / "12345_1.out").write_text("beta stdout", encoding="utf-8")
    (log_dir / "12345_1.err").write_text("beta stderr", encoding="utf-8")

    first = gateway.fetch_logs("12345")
    cached = gateway._jobs["12345"]
    second = gateway.fetch_logs("12345")

    assert cached.run_id == ""
    assert cached.status == SlurmJobStatus.SUCCEEDED
    for response in (first, second):
        assert response.complete is True
        assert response.metadata_complete is False
        assert response.array_task_logs == [
            {
                "task_id": 0,
                "stdout": "alpha stdout",
                "stderr": "alpha stderr",
                "truncated": False,
                "missing_stdout": False,
                "missing_stderr": False,
                "model_id": "model_alpha",
                "run_id": "run_alpha",
                "identity_complete": True,
            },
            {
                "task_id": 1,
                "stdout": "beta stdout",
                "stderr": "beta stderr",
                "truncated": False,
                "missing_stdout": False,
                "missing_stderr": False,
                "model_id": "model_beta",
                "run_id": "run_beta",
                "identity_complete": True,
            },
        ]


def test_fetch_logs_after_healthy_sacct_restart_reads_historical_logs_without_identity(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)
    _completed_sacct_run(monkeypatch)
    log_dir = tmp_path / "workspace" / "leader_run" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("legacy task 0", encoding="utf-8")
    (log_dir / "12345_1.err").write_text("legacy task 1", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.complete is True
    assert response.metadata_complete is False
    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "legacy task 0",
            "stderr": "",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": True,
            "identity_complete": False,
        },
        {
            "task_id": 1,
            "stdout": "",
            "stderr": "legacy task 1",
            "truncated": False,
            "missing_stdout": True,
            "missing_stderr": False,
            "identity_complete": False,
        },
    ]
    _assert_array_identity_omitted(response.array_task_logs[0])
    _assert_array_identity_omitted(response.array_task_logs[1])


def test_fetch_logs_individual_task_after_healthy_sacct_restart_discovers_neutral_log(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)
    _completed_sacct_run(monkeypatch)
    exact = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json",
        ("run_alpha", "model_alpha"),
    )
    log_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / exact.stem
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("alpha stdout", encoding="utf-8")

    first = gateway.fetch_logs("12345_0")
    second = gateway.fetch_logs("12345_0")

    assert first.logs == "alpha stdout"
    assert first.complete is True
    assert first.metadata_complete is False
    assert first.array_task_logs is None
    assert second.logs == "alpha stdout"
    assert second.metadata_complete is False


def test_legacy_leader_and_root_mixed_streams_preserve_content_without_identity(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json",
        ("run_alpha", "model_alpha"),
        ("run_beta", "model_beta"),
    )
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_alpha",
        model_id="model_alpha",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_alpha",
            "cycle_id": "cycle_001",
            "manifest_index_path": str(index_path),
        },
    )
    leader_dir = tmp_path / "workspace" / "run_alpha" / "logs"
    leader_dir.mkdir(parents=True)
    (leader_dir / "12345_0.out").write_text("leader stdout", encoding="utf-8")
    root_dir = tmp_path / "workspace" / "logs"
    root_dir.mkdir(parents=True)
    (root_dir / "12345_0.err").write_text("root stderr", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "leader stdout",
            "stderr": "root stderr",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": False,
            "identity_complete": False,
        }
    ]
    _assert_array_identity_omitted(response.array_task_logs[0])


def test_legacy_root_only_streams_preserve_content_without_identity(monkeypatch, tmp_path) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json",
        ("run_alpha", "model_alpha"),
        ("run_beta", "model_beta"),
    )
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_alpha",
        model_id="model_alpha",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_alpha",
            "cycle_id": "cycle_001",
            "manifest_index_path": str(index_path),
        },
    )
    root_dir = tmp_path / "workspace" / "logs"
    root_dir.mkdir(parents=True)
    (root_dir / "12345_0.out").write_text("root-only stdout", encoding="utf-8")
    (root_dir / "12345_0.err").write_text("root-only stderr", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs == [
        {
            "task_id": 0,
            "stdout": "root-only stdout",
            "stderr": "root-only stderr",
            "truncated": False,
            "missing_stdout": False,
            "missing_stderr": False,
            "identity_complete": False,
        }
    ]
    _assert_array_identity_omitted(response.array_task_logs[0])


def test_supported_large_array_selects_numeric_lowest_task_logs_despite_hostile_listing_order(
    monkeypatch, tmp_path
) -> None:
    gateway = _gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_001",
        model_id="model_001",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
    )
    log_dir = tmp_path / "workspace" / "run_001" / "logs"
    log_dir.mkdir(parents=True)
    for index in range(50):
        (log_dir / f"zzzz_noise_{index}").touch()
    for task_id in range(249, -1, -1):
        (log_dir / f"12345_{task_id}.out").write_text(f"task {task_id} stdout", encoding="utf-8")
        (log_dir / f"12345_{task_id}.err").write_text(f"task {task_id} stderr", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs is not None
    assert [entry["task_id"] for entry in response.array_task_logs] == list(range(MAX_ARRAY_TASK_LOGS))
    assert response.array_task_logs[0]["stdout"] == "task 0 stdout"
    assert response.array_task_logs[-1]["stdout"] == f"task {MAX_ARRAY_TASK_LOGS - 1} stdout"


def test_over_supported_array_log_dir_fails_closed_without_identity_or_content_claim(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json",
        ("run_alpha", "model_alpha"),
    )
    log_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / index_path.stem
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("must-not-claim-overflow-content", encoding="utf-8")
    (log_dir / "12345_0.err").write_text("must-not-claim-overflow-stderr", encoding="utf-8")
    for index in range((MAX_MANIFEST_INDEX_ENTRIES * 2) + 1):
        (log_dir / f"zzzz_noise_{index:05d}").touch()
    assert len(list(log_dir.iterdir())) > (MAX_MANIFEST_INDEX_ENTRIES * 2)
    now = datetime.now(UTC)
    gateway._jobs["12345"] = SlurmJobRecord(
        job_id="12345",
        run_id="run_alpha",
        model_id="model_alpha",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest={
            "run_id": "run_alpha",
            "cycle_id": "cycle_001",
            "manifest_index_path": str(index_path),
            "array_log_dir": str(log_dir),
        },
    )

    response = gateway.fetch_logs("12345")

    dumped = response.model_dump_json()
    assert "must-not-claim-overflow-content" not in dumped
    assert "must-not-claim-overflow-stderr" not in dumped
    assert response.array_task_logs is None


def test_recordless_ambiguous_neutral_dirs_preserve_content_without_guessed_identity(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)

    def fake_run(command, **kwargs):
        del command, kwargs
        return subprocess.CompletedProcess([], 1, stdout="", stderr="sacct unavailable")

    monkeypatch.setattr(subprocess, "run", fake_run)
    first_index = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T110000.json",
        ("run_old", "model_old"),
        ("run_other", "model_other"),
    )
    second_index = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T130000.json",
        ("run_new", "model_new"),
        ("run_fresh", "model_fresh"),
    )
    first_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / first_index.stem
    second_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / second_index.stem
    first_dir.mkdir(parents=True)
    second_dir.mkdir(parents=True)
    (first_dir / "12345_0.out").write_text("older stdout", encoding="utf-8")
    (first_dir / "12345_0.err").write_text("older stderr", encoding="utf-8")
    (second_dir / "12345_0.out").write_text("newer stdout", encoding="utf-8")
    (second_dir / "12345_0.err").write_text("newer stderr", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.array_task_logs is not None
    assert [entry["task_id"] for entry in response.array_task_logs] == [0]
    assert response.array_task_logs[0]["stdout"] in {"older stdout", "newer stdout"}
    _assert_array_identity_omitted(response.array_task_logs[0])
    dumped = response.model_dump_json()
    for forbidden in (
        "run_old",
        "model_old",
        "run_new",
        "model_new",
        "run_other",
        "model_other",
        "run_fresh",
        "model_fresh",
    ):
        assert forbidden not in dumped


def test_parse_slurm_datetime_rejects_garbage(tmp_path):
    gateway = _gateway(tmp_path)

    with pytest.raises(SlurmParseError):
        gateway._parse_slurm_datetime("definitely-not-a-time")


@contextmanager
def _pinned_local_timezone(tz_name: str):
    """Pin the process (libc) local timezone, restoring both TZ and tzset state."""
    previous = os.environ.get("TZ")
    os.environ["TZ"] = tz_name
    time.tzset()
    try:
        yield
    finally:
        if previous is None:
            del os.environ["TZ"]
        else:
            os.environ["TZ"] = previous
        time.tzset()


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset() is POSIX-only")
def test_parse_slurm_datetime_converts_bare_local_timestamp_to_utc(tmp_path):
    gateway = _gateway(tmp_path)

    with _pinned_local_timezone("Asia/Shanghai"):
        parsed = gateway._parse_slurm_datetime("2026-07-12T08:00:00")

    assert parsed == datetime(2026, 7, 12, 0, 0, tzinfo=UTC)


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset() is POSIX-only")
def test_parse_slurm_datetime_passes_through_offset_aware_timestamp(tmp_path):
    gateway = _gateway(tmp_path)

    with _pinned_local_timezone("Asia/Shanghai"):
        parsed = gateway._parse_slurm_datetime("2026-07-12T08:00:00Z")

    assert parsed == datetime(2026, 7, 12, 8, 0, tzinfo=UTC)


def test_sacct_record_timestamps_are_timezone_aware_utc(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del kwargs
        stdout = "12345|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00\n"
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    record = gateway.get_job_status("12345")

    assert record.status == SlurmJobStatus.SUCCEEDED
    for timestamp in (record.finished_at, record.started_at, record.submitted_at):
        assert timestamp is not None
        assert timestamp.tzinfo is not None
        assert timestamp.utcoffset() == timedelta(0)


def test_list_jobs_defaults_to_lookback_start_time(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert gateway.list_jobs(limit=100, offset=0) == []
    assert any(arg.startswith("--starttime=") for arg in calls[0])


# sacct reads bare timestamps in the host's local timezone, so the pinned instant below
# is rendered differently per host TZ; expectations are literal, never recomputed.
_PINNED_LIST_JOBS_NOW = datetime(2026, 7, 12, 4, 0, 0, tzinfo=UTC)


def _rendered_starttime(gateway, monkeypatch, *, pinned_now=None, **list_jobs_kwargs) -> str:
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    if pinned_now is not None:
        monkeypatch.setattr(gateway, "_now", lambda: pinned_now)

    gateway.list_jobs(limit=100, offset=0, **list_jobs_kwargs)

    return next(arg for arg in calls[0] if arg.startswith("--starttime="))


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset() is POSIX-only")
def test_list_jobs_default_starttime_is_local_wall_clock_east_of_utc(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)

    with _pinned_local_timezone("Asia/Shanghai"):
        rendered = _rendered_starttime(gateway, monkeypatch, pinned_now=_PINNED_LIST_JOBS_NOW)

    assert rendered == "--starttime=2026-07-11T12:00:00"


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset() is POSIX-only")
def test_list_jobs_default_starttime_is_local_wall_clock_west_of_utc(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)

    with _pinned_local_timezone("America/New_York"):
        rendered = _rendered_starttime(gateway, monkeypatch, pinned_now=_PINNED_LIST_JOBS_NOW)

    assert rendered == "--starttime=2026-07-11T00:00:00"


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset() is POSIX-only")
def test_list_jobs_default_starttime_on_utc_host_is_unchanged(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)

    with _pinned_local_timezone("UTC"):
        rendered = _rendered_starttime(gateway, monkeypatch, pinned_now=_PINNED_LIST_JOBS_NOW)

    assert rendered == "--starttime=2026-07-11T04:00:00"


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset() is POSIX-only")
def test_list_jobs_explicit_start_time_is_passed_through_unconverted(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)

    with _pinned_local_timezone("America/New_York"):
        rendered = _rendered_starttime(
            gateway,
            monkeypatch,
            pinned_now=_PINNED_LIST_JOBS_NOW,
            start_time="2026-07-01T09:30:00",
        )

    assert rendered == "--starttime=2026-07-01T09:30:00"


def test_slurm_command_failure_details_are_bounded_and_redacted(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)
    secret_stdout = "token=supersecret " + ("x" * 300_000)
    secret_stderr = "https://user:supersecret@example.com/path?token=abc " + ("y" * 300_000)

    def fake_run(command, **kwargs):
        del kwargs
        return subprocess.CompletedProcess(command, 1, stdout=secret_stdout, stderr=secret_stderr)

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(SlurmGatewayError) as exc_info:
        gateway.get_job_status("12345")

    details_text = json.dumps(exc_info.value.details)
    assert exc_info.value.code == "SLURM_COMMAND_ERROR"
    assert len(details_text) < 8000
    assert "supersecret" not in details_text
    assert "token=abc" not in details_text
    assert exc_info.value.details["stdout"]["truncated"] is True
    assert exc_info.value.details["stderr"]["truncated"] is True


def test_oversized_sacct_output_is_bounded_and_redacted_before_parse(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)
    malformed = "malformed|token=supersecret|" + ("x" * 300_000)

    def fake_run(command, **kwargs):
        del kwargs
        return subprocess.CompletedProcess(command, 0, stdout=malformed, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(SlurmGatewayError) as exc_info:
        gateway.list_jobs(limit=1, offset=0)

    details_text = json.dumps(exc_info.value.details)
    assert exc_info.value.code == "SLURM_COMMAND_ERROR"
    assert len(details_text) < 8000
    assert "supersecret" not in details_text
    assert exc_info.value.details["stdout"]["truncated"] is True


def test_sacct_parse_error_details_are_bounded_and_redacted(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)
    malformed = "malformed|token=supersecret|"

    def fake_run(command, **kwargs):
        del kwargs
        return subprocess.CompletedProcess(command, 0, stdout=malformed, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(SlurmParseError) as exc_info:
        gateway.list_jobs(limit=1, offset=0)

    details_text = json.dumps(exc_info.value.details)
    assert len(details_text) < 8000
    assert "supersecret" not in details_text
    assert exc_info.value.details["stdout"]["truncated"] is False


def test_sacct_status_and_array_normal_parsing_survives_output_bounding(monkeypatch, tmp_path):
    gateway = _gateway(tmp_path)

    def fake_run(command, **kwargs):
        del kwargs
        if "--format=JobID,State,ExitCode,Start,End,Elapsed,MaxRSS,AveRSS,AllocTRES" in command:
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=(
                    "12345|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00|"
                    "00:05:00|1024K|512K|cpu=2,mem=4G\n"
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(
            command,
            0,
            stdout="12345_0|COMPLETED|0:0|00:01:00|256K|128K|cpu=1,mem=1G\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    status = gateway.get_job_status("12345")
    tasks = gateway.get_array_task_results("12345")

    assert status.status == SlurmJobStatus.SUCCEEDED
    assert status.max_rss == "1024K"
    assert tasks[0]["status"] == "succeeded"
    assert tasks[0]["resource_metrics"]["alloc_tres"] == "cpu=1,mem=1G"


def test_fake_slurm_command_matrix_for_production_job_types(monkeypatch, tmp_path) -> None:
    gateway = _production_gateway(tmp_path)
    commands: list[list[str]] = []
    submitted_job_ids = iter(("12345", "12346"))

    def fake_run(command, **kwargs):
        del kwargs
        commands.append(command)
        executable = Path(command[0]).name
        if command[1:] == ["--version"]:
            return subprocess.CompletedProcess(command, 0, stdout="slurm 24.05.1\n", stderr="")
        if executable == "sbatch":
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=f"Submitted batch job {next(submitted_job_ids)}\n",
                stderr="",
            )
        status_format = "--format=JobID,State,ExitCode,Start,End,Elapsed,MaxRSS,AveRSS,AllocTRES"
        if executable == "sacct" and status_format in command:
            requested_job = next(arg.removeprefix("--jobs=") for arg in command if arg.startswith("--jobs="))
            state = "CANCELLED" if requested_job == array_job_id else "COMPLETED"
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=(
                    f"{requested_job}|{state}|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00|"
                    "00:05:00|1024K|512K|cpu=2,mem=4G\n"
                ),
                stderr="",
            )
        if executable == "sacct" and "--format=JobID,State,ExitCode,Start,End" in command:
            return subprocess.CompletedProcess(
                command,
                0,
                stdout="12345|COMPLETED|0:0|2026-05-08T12:00:00|2026-05-08T12:05:00\n",
                stderr="",
            )
        if executable == "sacct" and "--format=JobID,State,ExitCode,Elapsed,MaxRSS,AveRSS,AllocTRES" in command:
            requested_job = next(arg.removeprefix("--jobs=") for arg in command if arg.startswith("--jobs="))
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=(
                    f"{requested_job}_0|COMPLETED|0:0|00:01:00|256K|128K|cpu=1,mem=1G\n"
                    f"{requested_job}_1|FAILED|1:0|00:02:00|512K|256K|cpu=1,mem=1G\n"
                ),
                stderr="",
            )
        if executable == "sacct" and "--format=JobID,State,ExitCode" in command:
            requested_job = next(arg.removeprefix("--jobs=") for arg in command if arg.startswith("--jobs="))
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=f"{requested_job}_0|COMPLETED|0:0\n{requested_job}_1|FAILED|1:0\n",
                stderr="",
            )
        if executable == "scancel":
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        if executable == "sinfo":
            return subprocess.CompletedProcess(command, 0, stdout="slurm 24.05.1\n", stderr="")
        raise AssertionError(f"unexpected fake Slurm command: {command}")

    monkeypatch.setattr(subprocess, "run", fake_run)

    analysis_record = gateway.submit_job(
        SubmitJobRequest(
            run_id="run_001",
            model_id="model_001",
            job_type="run_shud_analysis",
            manifest=_production_manifest(tmp_path, "run_shud_analysis"),
        )
    )
    array_job_id = "12346"
    snapshot_record = gateway.submit_job_array(
        {
            "job_type": "save_state_snapshot",
            "cycle_id": "cycle_001",
            "stage_name": "state_save_qc",
            "manifest": _production_manifest(tmp_path, "save_state_snapshot"),
            "tasks": [
                {
                    **_fake_array_task("run_001", "model_001"),
                    "workspace_dir": str(tmp_path / "workspace"),
                },
                {
                    **_fake_array_task("run_002", "model_001"),
                    "workspace_dir": str(tmp_path / "workspace"),
                },
            ],
        }
    )
    status = gateway.get_job_status(analysis_record.job_id)
    tasks = gateway.get_array_task_results(snapshot_record.job_id)
    log_dir = tmp_path / "workspace" / "run_001" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / f"{analysis_record.job_id}.out").write_text("analysis log", encoding="utf-8")
    logs = gateway.fetch_logs(analysis_record.job_id)
    cancelled = gateway.cancel_job(snapshot_record.job_id)
    health = gateway.health()

    assert status.status == SlurmJobStatus.SUCCEEDED
    assert tasks[0]["task_id"] == 0
    assert logs.logs == "analysis log"
    assert cancelled.status == SlurmJobStatus.CANCELLED
    assert health.status == "healthy"
    assert {"sbatch", "squeue", "sacct", "scancel"}.issubset({Path(command[0]).name for command in commands})


def test_partition_override_redirects_resolved_partition(tmp_path: Path) -> None:
    base = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            workspace_dir=str(tmp_path / "workspace"),
        )
    )
    assert base.resolve_resource_profile("any_model")["partition"] == "compute"

    overridden = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            workspace_dir=str(tmp_path / "workspace"),
            partition_override="CPU",
        )
    )
    # Per-deployment override targets the cluster's real partition without editing
    # the shared canonical profile (which still defaults to "compute").
    assert overridden.resolve_resource_profile("any_model")["partition"] == "CPU"


def test_exclude_nodes_override_reaches_profile_and_sbatch(tmp_path: Path) -> None:
    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir="infra/sbatch",
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            workspace_dir=str(tmp_path / "workspace"),
            job_type_templates=dict(DEFAULT_JOB_TYPE_TEMPLATES),
            exclude_nodes="cn24,cn25",
        )
    )

    profile = gateway.resolve_resource_profile("any_model")
    rendered = gateway.render_template(
        "convert_canonical",
        _production_manifest(tmp_path, "convert_canonical"),
    )

    assert profile["exclude_nodes"] == "cn24,cn25"
    assert "#SBATCH --exclude=cn24,cn25" in rendered


@pytest.mark.parametrize(
    "malicious_override",
    [
        "CPU; rm -rf /",
        "CPU\n#SBATCH x",
        "-X",
    ],
)
def test_partition_override_rejects_injection(tmp_path: Path, malicious_override: str) -> None:
    # A partition override carrying shell metacharacters, a newline, or a leading
    # dash must be rejected by validate_resource_profile->validate_slurm_identifier
    # at resolution time, never reaching an sbatch invocation.
    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            workspace_dir=str(tmp_path / "workspace"),
            partition_override=malicious_override,
        )
    )
    with pytest.raises(ConfigurationError):
        gateway.resolve_resource_profile("any_model")


@pytest.mark.parametrize(
    "malicious_exclude_nodes",
    [
        "cn24; rm -rf /",
        "cn24\n#SBATCH x",
        "-cn24",
        "cn24 cn25",
        "cn[24]",
    ],
)
def test_exclude_nodes_override_rejects_injection(tmp_path: Path, malicious_exclude_nodes: str) -> None:
    gateway = RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            resource_profiles_path=str(_write_resource_profiles(tmp_path)),
            workspace_dir=str(tmp_path / "workspace"),
            exclude_nodes=malicious_exclude_nodes,
        )
    )
    with pytest.raises(ConfigurationError):
        gateway.resolve_resource_profile("any_model")


# --- Log tree absent signal (#3144) -----------------------------------------
#
# ``fetch_logs`` answers ``logs=""`` both for an empty log and for a deleted log
# tree; ``log_tree_present`` tells them apart.  A bound record (submission
# metadata names a ``run_id``) is absent only when no candidate log file exists
# and every job-specific directory is gone; an unbound record (sacct rebuild
# after a gateway restart) is present only when a log is actually found.


def _bound_record(job_id: str, run_id: str, manifest: dict[str, object] | None = None) -> SlurmJobRecord:
    now = datetime.now(UTC)
    return SlurmJobRecord(
        job_id=job_id,
        run_id=run_id,
        model_id="model_001",
        status=SlurmJobStatus.SUCCEEDED,
        submitted_at=now,
        updated_at=now,
        finished_at=now,
        manifest=dict(manifest or {}),
    )


def _no_slurm_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("subprocess.run should not be called"))


def test_fetch_logs_bound_job_with_deleted_run_log_tree_reports_tree_absent(monkeypatch, tmp_path) -> None:
    gateway = _gateway(tmp_path)
    _no_slurm_calls(monkeypatch)
    gateway._jobs["12345"] = _bound_record("12345", "run_001")
    run_tree = tmp_path / "workspace" / "run_001"
    (run_tree / "logs").mkdir(parents=True)
    (run_tree / "logs" / "12345.out").write_text("gone soon", encoding="utf-8")
    # The shared fallback lane outlives the run tree; it is not this job's tree.
    shared = tmp_path / "workspace" / "logs"
    shared.mkdir(parents=True)
    (shared / "99999.out").write_text("another job", encoding="utf-8")
    shutil.rmtree(run_tree)

    response = gateway.fetch_logs("12345")

    assert response.log_tree_present is False
    assert response.logs == ""
    assert response.metadata_complete is True
    assert response.model_dump(mode="json")["log_tree_present"] is False


def test_fetch_logs_bound_job_with_existing_empty_log_reports_tree_present(monkeypatch, tmp_path) -> None:
    gateway = _gateway(tmp_path)
    _no_slurm_calls(monkeypatch)
    gateway._jobs["12345"] = _bound_record("12345", "run_001")
    log_dir = tmp_path / "workspace" / "run_001" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "12345.out").write_text("", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert response.logs == ""
    assert response.log_tree_present is True


def test_fetch_logs_intact_array_master_without_own_out_reports_tree_present(monkeypatch, tmp_path) -> None:
    gateway = _production_gateway(tmp_path)
    _no_slurm_calls(monkeypatch)
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json",
        ("run_alpha", "model_alpha"),
    )
    gateway._jobs["12345"] = _bound_record(
        "12345",
        "run_alpha",
        {"run_id": "run_alpha", "cycle_id": "cycle_001", "manifest_index_path": str(index_path)},
    )
    log_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / index_path.stem
    log_dir.mkdir(parents=True)
    (log_dir / "12345_0.out").write_text("alpha stdout", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert not (log_dir / "12345.out").exists()
    assert not (tmp_path / "workspace" / "run_alpha").exists()
    assert response.logs == ""
    assert response.log_tree_present is True


def test_fetch_logs_bound_array_master_with_deleted_stored_log_dir_reports_tree_absent(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)
    _no_slurm_calls(monkeypatch)
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json",
        ("run_alpha", "model_alpha"),
    )
    gateway._jobs["12345"] = _bound_record(
        "12345",
        "run_alpha",
        {"run_id": "run_alpha", "cycle_id": "cycle_001", "manifest_index_path": str(index_path)},
    )
    array_logs = tmp_path / "workspace" / "cycle_001" / "array_logs"
    (array_logs / index_path.stem).mkdir(parents=True)
    (array_logs / index_path.stem / "12345_0.out").write_text("alpha stdout", encoding="utf-8")
    shutil.rmtree(array_logs)

    response = gateway.fetch_logs("12345")

    assert response.logs == ""
    assert response.array_task_logs is None
    assert response.log_tree_present is False


def test_fetch_logs_bound_job_with_manifest_run_lane_present_reports_tree_present(monkeypatch, tmp_path) -> None:
    gateway = _gateway(tmp_path)
    _no_slurm_calls(monkeypatch)
    gateway._jobs["12345"] = _bound_record("12345", "run_001", {"run_id": "leader_run"})
    (tmp_path / "workspace" / "leader_run" / "logs").mkdir(parents=True)

    response = gateway.fetch_logs("12345")

    assert not (tmp_path / "workspace" / "run_001").exists()
    assert response.logs == ""
    assert response.log_tree_present is True


def test_fetch_logs_unbound_record_after_restart_with_discoverable_log_reports_tree_present(
    monkeypatch, tmp_path
) -> None:
    gateway = _gateway(tmp_path)
    _completed_sacct_run(monkeypatch)
    log_dir = tmp_path / "workspace" / "other_run" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "12345.out").write_text("discovered stdout", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert gateway._jobs["12345"].run_id == ""
    assert response.metadata_complete is False
    assert response.logs == "discovered stdout"
    assert response.log_tree_present is True


def test_fetch_logs_unbound_record_after_restart_with_deleted_tree_reports_tree_absent(
    monkeypatch, tmp_path
) -> None:
    gateway = _gateway(tmp_path)
    _completed_sacct_run(monkeypatch)
    other = tmp_path / "workspace" / "other_run" / "logs"
    other.mkdir(parents=True)
    (other / "99999.out").write_text("another job", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert gateway._jobs["12345"].run_id == ""
    assert response.metadata_complete is False
    assert response.logs == ""
    assert response.array_task_logs is None
    assert response.log_tree_present is False


def test_mock_gateway_logs_report_tree_present(tmp_path) -> None:
    del tmp_path
    gateway = MockSlurmGateway(SlurmGatewaySettings(backend="mock"))
    submitted = gateway.submit_job(
        SubmitJobRequest(job_type="convert_canonical", run_id="run_001", model_id="model_001")
    )

    response = gateway.fetch_logs(submitted.job_id)

    assert response.model_dump(mode="json")["log_tree_present"] is True


def test_fetch_logs_bound_array_master_with_task_logs_only_in_shared_lane_reports_tree_present(
    monkeypatch, tmp_path
) -> None:
    gateway = _production_gateway(tmp_path)
    _no_slurm_calls(monkeypatch)
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json",
        ("run_alpha", "model_alpha"),
    )
    gateway._jobs["12345"] = _bound_record(
        "12345",
        "run_alpha",
        {"run_id": "run_alpha", "cycle_id": "cycle_001", "manifest_index_path": str(index_path)},
    )
    shared = tmp_path / "workspace" / "logs"
    shared.mkdir(parents=True)
    (shared / "12345_0.out").write_text("task 0 stdout", encoding="utf-8")

    response = gateway.fetch_logs("12345")

    assert not (tmp_path / "workspace" / "cycle_001" / "array_logs").exists()
    assert not (tmp_path / "workspace" / "run_alpha").exists()
    assert response.logs == ""
    assert response.array_task_logs is not None
    assert response.array_task_logs[0]["stdout"] == "task 0 stdout"
    assert response.log_tree_present is True


def test_fetch_logs_bound_array_master_with_empty_stored_log_dir_reports_tree_present(monkeypatch, tmp_path) -> None:
    # Pins the stored array log dir as a job-specific directory: it exists but
    # holds no task logs yet, so neither a log file nor array task logs are found
    # and only the directory branch can answer present.
    gateway = _production_gateway(tmp_path)
    _no_slurm_calls(monkeypatch)
    index_path = _write_array_manifest_index(
        tmp_path / "workspace" / "cycle_001" / "manifests" / "forecast_index_20260508T120000.json",
        ("run_alpha", "model_alpha"),
    )
    gateway._jobs["12345"] = _bound_record(
        "12345",
        "run_alpha",
        {"run_id": "run_alpha", "cycle_id": "cycle_001", "manifest_index_path": str(index_path)},
    )
    stored_log_dir = tmp_path / "workspace" / "cycle_001" / "array_logs" / index_path.stem
    stored_log_dir.mkdir(parents=True)

    response = gateway.fetch_logs("12345")

    assert not (tmp_path / "workspace" / "run_alpha").exists()
    assert not (tmp_path / "workspace" / "logs").exists()
    assert response.logs == ""
    assert response.array_task_logs is None
    assert response.log_tree_present is True


def test_fetch_logs_bound_job_with_run_log_dir_but_no_out_yet_reports_tree_present(monkeypatch, tmp_path) -> None:
    # Pins ``<run_id>/logs`` as a job-specific directory: the lane exists but the
    # job has written no ``.out`` yet.
    gateway = _gateway(tmp_path)
    _no_slurm_calls(monkeypatch)
    gateway._jobs["12345"] = _bound_record("12345", "run_001")
    (tmp_path / "workspace" / "run_001" / "logs").mkdir(parents=True)

    response = gateway.fetch_logs("12345")

    assert not (tmp_path / "workspace" / "logs").exists()
    assert response.logs == ""
    assert response.array_task_logs is None
    assert response.log_tree_present is True


# ---------------------------------------------------------------------------
# #3344: job_type_overrides through the real gateway class (production
# templates, fake sbatch capturing the rendered script). The profile file here
# makes the 12-core model also change memory, walltime and max_concurrent, so
# the job-type layer is visibly stacked on top of default plus model.
# ---------------------------------------------------------------------------

_JT_FORCING_ENTRY = {"produce_forcing_array": {"cpus_per_task": 1, "shud_threads": 1}}
_JT_ARRAY_TASK_COUNT = 4
_SHIPPED_RESOURCE_PROFILES = Path(__file__).resolve().parents[1] / "config" / "resource_profiles.yaml"


def _write_job_type_profiles(directory: Path, job_type_overrides: dict[str, object] | None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    profiles: dict[str, object] = {
        "default": {
            "partition": "compute",
            "nodes": 1,
            "ntasks": 1,
            "cpus_per_task": 4,
            "memory_gb": 8,
            "walltime": "14:00:00",
            "max_concurrent": 3,
            "shud_threads": 4,
        },
        "overrides": {
            "hlj_dg": {
                "cpus_per_task": 12,
                "memory_gb": 16,
                "walltime": "20:00:00",
                "max_concurrent": 2,
                "shud_threads": 12,
            }
        },
    }
    if job_type_overrides is not None:
        profiles["job_type_overrides"] = job_type_overrides
    path = directory / "resource_profiles.yaml"
    path.write_text(yaml.safe_dump({"resource_profiles": profiles}), encoding="utf-8")
    return path


def _job_type_gateway(tmp_path: Path, profiles_path: Path) -> RealSlurmGateway:
    return RealSlurmGateway(
        SlurmGatewaySettings(
            backend="slurm",
            template_dir="infra/sbatch",
            resource_profiles_path=str(profiles_path),
            job_type_templates=dict(DEFAULT_JOB_TYPE_TEMPLATES),
            workspace_dir=str(tmp_path / "workspace"),
        )
    )


def _capture_sbatch(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    submissions: list[dict[str, object]] = []

    def fake_run(command, **kwargs):
        del kwargs
        if Path(command[0]).name == "sbatch":
            submissions.append({"argv": list(command), "script": Path(command[-1]).read_text(encoding="utf-8")})
            return subprocess.CompletedProcess(command, 0, stdout="Submitted batch job 12345\n", stderr="")
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return submissions


# Production submits a stage's job type under the stage's own name (forcing ->
# produce_forcing_array, forecast -> run_shud_forecast_array, analysis_run ->
# run_shud_analysis), so a resolver keyed by the stage name instead of the job
# type must not pass these tests.
_PRODUCTION_STAGE_BY_JOB_TYPE = {stage.job_type: stage.stage for stage in (*M3_STAGES, *ANALYSIS_STAGES)}


def _production_stage_manifest(tmp_path: Path, job_type: str, model_id: str) -> dict[str, object]:
    stage_name = _PRODUCTION_STAGE_BY_JOB_TYPE[job_type]
    assert stage_name != job_type
    return {
        **_production_manifest(tmp_path, job_type),
        "model_id": model_id,
        "stage": stage_name,
        "stage_name": stage_name,
    }


def _submit_job_type_array(
    gateway: RealSlurmGateway, tmp_path: Path, job_type: str, model_id: str
) -> SlurmJobRecord:
    workspace = str(tmp_path / "workspace")
    tasks = [
        {**_fake_array_task(f"run_{index}", model_id), "workspace_dir": workspace}
        for index in range(_JT_ARRAY_TASK_COUNT)
    ]
    return gateway.submit_job_array(
        job_type=job_type,
        cycle_id="cycle_001",
        stage_name=_PRODUCTION_STAGE_BY_JOB_TYPE[job_type],
        tasks=tasks,
        manifest=_production_stage_manifest(tmp_path, job_type, model_id),
    )


def _script_lines(submission: dict[str, object]) -> list[str]:
    return str(submission["script"]).splitlines()


@pytest.mark.parametrize(
    ("model_id", "memory_gb", "walltime", "throttle"),
    [("model_001", 8, "14:00:00", 3), ("hlj_dg", 16, "20:00:00", 2)],
)
def test_job_type_override_forcing_array_renders_one_core_one_thread(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    model_id: str,
    memory_gb: int,
    walltime: str,
    throttle: int,
) -> None:
    gateway = _job_type_gateway(tmp_path, _write_job_type_profiles(tmp_path / "profiles", _JT_FORCING_ENTRY))
    submissions = _capture_sbatch(monkeypatch)

    record = _submit_job_type_array(gateway, tmp_path, "produce_forcing_array", model_id)

    assert len(submissions) == 1
    lines = _script_lines(submissions[0])
    assert "#SBATCH --cpus-per-task=1" in lines
    assert "export SHUD_THREADS=1" in lines
    assert "export OMP_NUM_THREADS=1" in lines
    assert f"#SBATCH --mem={memory_gb}G" in lines
    assert f"#SBATCH --time={walltime}" in lines
    assert f"export NHMS_MAX_CONCURRENT={throttle}" in lines
    assert f"--array=0-{_JT_ARRAY_TASK_COUNT - 1}%{throttle}" in submissions[0]["argv"]
    assert record.manifest["max_concurrent"] == throttle


@pytest.mark.parametrize(("model_id", "walltime"), [("model_001", "14:00:00"), ("hlj_dg", "20:00:00")])
def test_job_type_override_applies_on_single_submit_render(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    model_id: str,
    walltime: str,
) -> None:
    # Not a production entry: the test's own file gives a non-array job type
    # values distinct from both default (4/8) and the model override (12/16).
    entry = {"run_shud_analysis": {"cpus_per_task": 2, "memory_gb": 6, "shud_threads": 2}}
    gateway = _job_type_gateway(tmp_path, _write_job_type_profiles(tmp_path / "profiles", entry))
    submissions = _capture_sbatch(monkeypatch)

    gateway.submit_job(
        SubmitJobRequest(
            run_id="run_001",
            model_id=model_id,
            job_type="run_shud_analysis",
            manifest=_production_stage_manifest(tmp_path, "run_shud_analysis", model_id),
        )
    )

    assert len(submissions) == 1
    lines = _script_lines(submissions[0])
    assert "#SBATCH --cpus-per-task=2" in lines
    assert "#SBATCH --mem=6G" in lines
    assert f"#SBATCH --time={walltime}" in lines
    assert "export SHUD_THREADS=2" in lines
    assert "export OMP_NUM_THREADS=2" in lines


@pytest.mark.parametrize(("model_id", "cores"), [("model_001", 4), ("hlj_dg", 12)])
def test_job_type_override_leaves_forecast_array_render_unchanged(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    model_id: str,
    cores: int,
) -> None:
    submissions = _capture_sbatch(monkeypatch)
    normalized: dict[str, str] = {}
    for variant, job_type_overrides in (("without", None), ("with", _JT_FORCING_ENTRY)):
        gateway = _job_type_gateway(tmp_path, _write_job_type_profiles(tmp_path / variant, job_type_overrides))
        record = _submit_job_type_array(gateway, tmp_path, "run_shud_forecast_array", model_id)
        lines = _script_lines(submissions[-1])
        assert f"#SBATCH --cpus-per-task={cores}" in lines, variant
        assert f"export SHUD_THREADS={cores}" in lines, variant
        assert f"export OMP_NUM_THREADS={cores}" in lines, variant
        index_path = str(record.manifest["manifest_index_path"])
        log_dir = str(record.manifest["array_log_dir"])
        assert index_path in str(submissions[-1]["script"])
        assert log_dir in str(submissions[-1]["script"])
        normalized[variant] = (
            str(submissions[-1]["script"]).replace(log_dir, "<ARRAY_LOG_DIR>").replace(index_path, "<MANIFEST_INDEX>")
        )

    assert len(submissions) == 2
    assert submissions[0]["argv"][1] == submissions[1]["argv"][1]
    assert normalized["with"] == normalized["without"]


def test_job_type_override_refused_file_submits_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # The refused entry belongs to a job type other than the one submitted: the
    # loader, not the resolver's final validation, is what refuses the file.
    entry = {"produce_forcing_array": {"cpus_per_task": 1, "shud_threads": 1, "max_concurrent": 8}}
    gateway = _job_type_gateway(tmp_path, _write_job_type_profiles(tmp_path / "profiles", entry))
    submissions = _capture_sbatch(monkeypatch)

    with pytest.raises(ConfigurationError) as array_exc:
        _submit_job_type_array(gateway, tmp_path, "run_shud_forecast_array", "model_001")
    with pytest.raises(ConfigurationError) as single_exc:
        gateway.submit_job(
            SubmitJobRequest(
                run_id="run_001",
                model_id="model_001",
                job_type="run_shud_analysis",
                manifest=_production_manifest(tmp_path, "run_shud_analysis"),
            )
        )

    assert submissions == []
    for exc_info in (array_exc, single_exc):
        assert "produce_forcing_array" in str(exc_info.value)
        assert "max_concurrent" in str(exc_info.value)


@pytest.mark.parametrize("model_id", ["dg_3b091cccc163690de93cddd9c4c32472", "unlisted_model_3344"])
def test_shipped_profiles_render_forcing_at_one_core_and_forecast_at_model_cores(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    model_id: str,
) -> None:
    forecast_cores = 12 if model_id.startswith("dg_") else 4
    gateway = _job_type_gateway(tmp_path, _SHIPPED_RESOURCE_PROFILES)
    submissions = _capture_sbatch(monkeypatch)

    _submit_job_type_array(gateway, tmp_path, "produce_forcing_array", model_id)
    _submit_job_type_array(gateway, tmp_path, "run_shud_forecast_array", model_id)

    forcing, forecast = (_script_lines(submission) for submission in submissions)
    assert "#SBATCH --cpus-per-task=1" in forcing
    assert "export SHUD_THREADS=1" in forcing
    assert "export OMP_NUM_THREADS=1" in forcing
    assert f"#SBATCH --cpus-per-task={forecast_cores}" in forecast
    assert f"export SHUD_THREADS={forecast_cores}" in forecast
    assert f"export OMP_NUM_THREADS={forecast_cores}" in forecast
