"""M24 §2 Lane 2: analysis-segment time semantics, IC materialization, and the
three-way (scheduler basin / cycle-stage / forecast runtime) warm-start manifest wiring.

Requirement-driven tests for ``cross-cycle-warm-start-chaining`` spec:
- native ``*.cfg.ic.update`` -> canonical ``state.cfg.ic`` -> ``<project>.cfg.ic``
  materialization records the original SHUD filename and restamps the header
- snapshot valid_time / IC header minute-time / run start three-way consistency
- the saved snapshot is keyed at the next cycle's init time (segment end), not the
  forecast-window end
- cohort manifests (scheduler basin / cycle-stage index / forecast runtime) carry the
  same selected ``init_state_uri`` + checksum + lineage with ``init_mode=3``
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from packages.common.object_store import LocalObjectStore, sha256_bytes
from packages.common.state_lineage import WARM_START_LINEAGE_MISMATCH, WARM_START_SUCCESSOR_CHECKPOINT_MISSING
from packages.common.state_manager import StateSnapshot
from services.orchestrator.chain import (
    ForecastOrchestrator,
    OrchestratorConfig,
    OrchestratorError,
    _check_three_way_time_consistency,
)
from tests.test_orchestrator import FakeOrchestratorRepository, FakeSlurmClient
from tests.test_warm_start import FakeRuntimeRepository, FakeStateManager
from workers.shud_runtime.runtime import (
    WARM_START_TIME_MISMATCH_SYSTEMIC,
    SHUDRuntime,
    SHUDRuntimeConfig,
    SHUDRuntimeError,
    _read_cfg_ic_header_minute,
)


def _dt(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _minute_time(value: str) -> float:
    return _dt(value).timestamp() / 60.0


def _format_time_for_test(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _witness_provenance_for(run_id: str, requested_hours: list[int] | None = None) -> dict[str, Any]:
    """#1325: the writer's provenance block, as the publish-side gate requires it."""

    return {
        "run_id": run_id,
        "generated_at": "2026-05-02T00:00:05Z",
        "slurm_job_id": "990011",
        "array_task_id": 0,
        "requested_checkpoint_hours": list(requested_hours or []),
    }


def _write_witness_manifest(
    output_dir: Path,
    *,
    run_id: str,
    checkpoints: list[dict[str, Any]] | None = None,
    requested_hours: list[int] | None = None,
    final_ic_name: str | None = None,
) -> Path:
    payload: dict[str, Any] = {
        "checkpoints": list(checkpoints or []),
        "provenance": _witness_provenance_for(run_id, requested_hours),
    }
    if final_ic_name is not None:
        payload["final_ic"] = {
            "relative_path": final_ic_name,
            "original_shud_filename": final_ic_name,
            "checksum": sha256_bytes((output_dir / final_ic_name).read_bytes()),
        }
    manifest_dir = output_dir / "state_checkpoints"
    manifest_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = manifest_dir / "state_checkpoints.json"
    manifest_path.write_text(json.dumps(payload), encoding="utf-8")
    return manifest_path


# ---------------------------------------------------------------------------
# Update_IC_STEP restart cadence lands exactly on T_{N+1}
# ---------------------------------------------------------------------------


def test_future_causal_mode_carries_no_reanalysis_latency() -> None:
    # Semantic guard for the FUTURE real-time causal path: a true causal nowcast has
    # no future leak AND, by construction, no reanalysis latency. ERA5 today cannot
    # satisfy this; this asserts the reserved mode's contract so it is not conflated
    # with delayed_reanalysis.
    from services.orchestrator.chain import FORCING_CAUSALITY_CAUSAL

    assert FORCING_CAUSALITY_CAUSAL == "causal"


# ---------------------------------------------------------------------------
# Three-way time consistency helper
# ---------------------------------------------------------------------------


def test_three_way_time_consistency_passes_when_all_equal_next_cycle_init() -> None:
    t_next = "2026-05-02T00:00:00Z"
    reason = _check_three_way_time_consistency(
        snapshot_valid_time=_dt(t_next),
        ic_header_minute_time=_minute_time(t_next),
        run_start_time=_dt(t_next),
    )
    assert reason is None


def test_three_way_time_consistency_blocks_on_mismatch() -> None:
    reason = _check_three_way_time_consistency(
        snapshot_valid_time=_dt("2026-05-02T00:00:00Z"),
        ic_header_minute_time=_minute_time("2026-05-02T00:00:00Z"),
        run_start_time=_dt("2026-05-01T00:00:00Z"),  # forecast-window end, wrong key
    )
    assert reason is not None
    assert "mismatch" in reason


# ---------------------------------------------------------------------------
# Saved snapshot is keyed at the next cycle init time (analysis segment end)
# ---------------------------------------------------------------------------


def test_saved_state_valid_time_equals_next_cycle_init(tmp_path: Path) -> None:
    # Analysis segment [T_N, T_{N+1}] with end_time == T_{N+1}; the saved snapshot
    # MUST be keyed at T_{N+1} (the next cycle init), not at any forecast-window end.
    from packages.common.state_cli import StateRunContext, save_state_for_run
    from packages.common.state_manager import PsycopgStateSnapshotRepository, StateManager

    t_n = "2026-05-01T00:00:00Z"
    t_next = "2026-05-02T00:00:00Z"
    object_root = tmp_path / "object-store"
    workspace = tmp_path / "workspace"
    run_id = "analysis_era5_2026050100_2026050200_demo_model"

    # Native SHUD end-of-segment restart artifact: *.cfg.ic.update with a header
    # minute-time at T_{N+1}, plus the solver-success witness the analysis lane's
    # zero-checkpoint solve writes for it (#1325).
    output_dir = workspace / "runs" / run_id / "output"
    output_dir.mkdir(parents=True)
    ic_update = output_dir / "demo.cfg.ic.update"
    ic_update.write_text(f"2 1 {_minute_time(t_next):.6f}\n1 0.1\n2 0.2\n1 0.0\n", encoding="utf-8")
    _write_witness_manifest(output_dir, run_id=run_id, final_ic_name="demo.cfg.ic.update")

    captured: dict[str, Any] = {}

    class _Repo(PsycopgStateSnapshotRepository):
        def __init__(self) -> None:  # noqa: D401 - test double
            pass

        def get_state_snapshot_by_model_time(
            self,
            *,
            model_id: str,
            valid_time: datetime,
            source_id: str | None = None,
            cycle_id: str | None = None,
            lead_hours: int | None = None,
        ) -> StateSnapshot | None:
            del cycle_id, lead_hours
            return None

        def upsert_state_snapshot(self, snapshot: StateSnapshot) -> StateSnapshot:
            captured["snapshot"] = snapshot
            return snapshot

        def get_state_snapshot(self, state_id: str) -> StateSnapshot | None:
            return captured.get("snapshot")

        def insert_qc_result(self, record: Any) -> dict[str, Any]:
            captured.setdefault("qc_records", []).append(record)
            return {}

        def set_usable_flag(self, *, state_id: str, usable_flag: bool) -> StateSnapshot | None:
            captured["usable_flag"] = usable_flag
            return captured.get("snapshot")

    class _RunRepo:
        def load_run_context(self, _run_id: str) -> StateRunContext:
            return StateRunContext(
                run_id=run_id,
                model_id="demo_model",
                end_time=_dt(t_next),
                output_uri=None,
            )

    manager = StateManager(repository=_Repo(), object_store=LocalObjectStore(object_root, ""))

    result = save_state_for_run(
        run_id,
        manager=manager,
        repository=_RunRepo(),
        workspace_root=workspace,
    )

    snapshot = captured["snapshot"]
    # Keyed at T_{N+1}, NOT at T_N or any forecast-window end.
    assert snapshot.valid_time == _dt(t_next)
    assert snapshot.valid_time != _dt(t_n)
    # Canonical object key normalizes to state.cfg.ic and records the original name.
    assert snapshot.state_uri.endswith("state.cfg.ic")
    assert snapshot.original_shud_filename == "demo.cfg.ic.update"
    assert result["state_uri"].endswith("state.cfg.ic")


def test_saved_state_finds_restart_from_object_store_output_directory_uri(tmp_path: Path) -> None:
    from packages.common.state_cli import StateRunContext, save_state_for_run
    from packages.common.state_manager import PsycopgStateSnapshotRepository, StateManager

    t_next = "2026-05-02T00:00:00Z"
    object_root = tmp_path / "object-store"
    workspace = tmp_path / "workspace"
    run_id = "fcst_gfs_2026050100_demo_model"
    output_dir = object_root / "runs" / run_id / "output"
    output_dir.mkdir(parents=True)
    ic_update = output_dir / "demo.cfg.ic.update"
    ic_update.write_text(f"2 1 {_minute_time(t_next):.6f}\n1 0.1\n2 0.2\n1 0.0\n", encoding="utf-8")
    _write_witness_manifest(output_dir, run_id=run_id, final_ic_name="demo.cfg.ic.update")

    captured: dict[str, Any] = {}

    class _Repo(PsycopgStateSnapshotRepository):
        def __init__(self) -> None:  # noqa: D401 - test double
            pass

        def get_state_snapshot_by_model_time(
            self,
            *,
            model_id: str,
            valid_time: datetime,
            source_id: str | None = None,
            cycle_id: str | None = None,
            lead_hours: int | None = None,
        ) -> StateSnapshot | None:
            del cycle_id, lead_hours
            return None

        def upsert_state_snapshot(self, snapshot: StateSnapshot) -> StateSnapshot:
            captured["snapshot"] = snapshot
            return snapshot

        def get_state_snapshot(self, state_id: str) -> StateSnapshot | None:
            return captured.get("snapshot")

        def insert_qc_result(self, record: Any) -> dict[str, Any]:
            captured.setdefault("qc_records", []).append(record)
            return {}

        def set_usable_flag(self, *, state_id: str, usable_flag: bool) -> StateSnapshot | None:
            captured["usable_flag"] = usable_flag
            return captured.get("snapshot")

    class _RunRepo:
        def load_run_context(self, _run_id: str) -> StateRunContext:
            return StateRunContext(
                run_id=run_id,
                model_id="demo_model",
                end_time=_dt(t_next),
                output_uri=f"s3://nhms/runs/{run_id}/output/",
            )

    manager = StateManager(repository=_Repo(), object_store=LocalObjectStore(object_root, "s3://nhms"))

    result = save_state_for_run(
        run_id,
        manager=manager,
        repository=_RunRepo(),
        workspace_root=workspace,
    )

    assert captured["snapshot"].valid_time == _dt(t_next)
    assert captured["snapshot"].original_shud_filename == "demo.cfg.ic.update"
    assert result["valid_time"] == t_next


def test_saved_state_persists_long_run_checkpoints_at_each_valid_time(tmp_path: Path) -> None:
    from packages.common.state_cli import StateRunContext, save_state_for_run
    from packages.common.state_manager import PsycopgStateSnapshotRepository, StateManager
    from workers.shud_runtime.runtime import _read_cfg_ic_header_minute

    object_root = tmp_path / "object-store"
    workspace = tmp_path / "workspace"
    run_id = "fcst_gfs_2026050100_demo_model"
    output_dir = workspace / "runs" / run_id / "output" / "state_checkpoints"
    output_dir.mkdir(parents=True)
    t6 = _dt("2026-05-01T06:00:00Z")
    t12 = _dt("2026-05-01T12:00:00Z")
    f006 = output_dir / "demo.f006.cfg.ic.update"
    f012 = output_dir / "demo.f012.cfg.ic.update"
    f006.write_text(f"2 1 {_minute_time('2026-05-01T06:00:00Z'):.6f}\n1 0.1\n2 0.2\n1 0.0\n", encoding="utf-8")
    f012.write_text(f"2 1 {_minute_time('2026-05-01T12:00:00Z'):.6f}\n1 0.3\n2 0.4\n1 0.0\n", encoding="utf-8")
    _write_witness_manifest(
        output_dir.parent,
        run_id=run_id,
        requested_hours=[6, 12],
        checkpoints=[
            {
                "lead_hours": 6,
                "valid_time": _format_time_for_test(t6),
                "relative_path": "state_checkpoints/demo.f006.cfg.ic.update",
                "checkpoint_filename": "demo.f006.cfg.ic.update",
                "checksum": sha256_bytes(f006.read_bytes()),
            },
            {
                "lead_hours": 12,
                "valid_time": _format_time_for_test(t12),
                "relative_path": "state_checkpoints/demo.f012.cfg.ic.update",
                "checkpoint_filename": "demo.f012.cfg.ic.update",
                "checksum": sha256_bytes(f012.read_bytes()),
            },
        ],
    )

    captured: dict[str, Any] = {"snapshots": []}

    class _Repo(PsycopgStateSnapshotRepository):
        def __init__(self) -> None:
            pass

        def get_state_snapshot_by_model_time(
            self,
            *,
            model_id: str,
            valid_time: datetime,
            source_id: str | None = None,
            cycle_id: str | None = None,
            lead_hours: int | None = None,
        ) -> StateSnapshot | None:
            del model_id, valid_time, cycle_id, lead_hours
            return None

        def upsert_state_snapshot(self, snapshot: StateSnapshot) -> StateSnapshot:
            captured["snapshots"].append(snapshot)
            return snapshot

        def get_state_snapshot(self, state_id: str) -> StateSnapshot | None:
            return next((item for item in captured["snapshots"] if item.state_id == state_id), None)

        def insert_qc_result(self, record: Any) -> dict[str, Any]:
            captured.setdefault("qc_records", []).append(record)
            return {}

        def set_usable_flag(self, *, state_id: str, usable_flag: bool) -> StateSnapshot | None:
            del usable_flag
            return self.get_state_snapshot(state_id)

    class _RunRepo:
        def load_run_context(self, _run_id: str) -> StateRunContext:
            return StateRunContext(
                run_id=run_id,
                model_id="demo_model",
                end_time=_dt("2026-05-08T00:00:00Z"),
                output_uri=None,
                source_id="GFS",
                cycle_time=_dt("2026-05-01T00:00:00Z"),
                model_package_version="s3://nhms/models/demo_model/package/",
                model_package_checksum="package-sha-1",
            )

    manager = StateManager(repository=_Repo(), object_store=LocalObjectStore(object_root, ""))

    result = save_state_for_run(run_id, manager=manager, repository=_RunRepo(), workspace_root=workspace)

    snapshots = captured["snapshots"]
    assert [snapshot.valid_time for snapshot in snapshots] == [t6, t12]
    assert [snapshot.original_shud_filename for snapshot in snapshots] == [
        "demo.f006.cfg.ic.update",
        "demo.f012.cfg.ic.update",
    ]
    assert [snapshot.source_id for snapshot in snapshots] == ["GFS", "GFS"]
    assert [snapshot.cycle_id for snapshot in snapshots] == ["gfs_2026050100", "gfs_2026050100"]
    assert [snapshot.lead_hours for snapshot in snapshots] == [6, 12]
    assert [snapshot.model_package_version for snapshot in snapshots] == [
        "s3://nhms/models/demo_model/package/",
        "s3://nhms/models/demo_model/package/",
    ]
    assert [snapshot.model_package_checksum for snapshot in snapshots] == ["package-sha-1", "package-sha-1"]
    assert [item["valid_time"] for item in result["checkpoints"]] == [
        "2026-05-01T06:00:00Z",
        "2026-05-01T12:00:00Z",
    ]
    assert [item["lead_hours"] for item in result["checkpoints"]] == [6, 12]
    assert result["state_uri"].endswith("state.cfg.ic")
    saved_t6 = (
        object_root
        / "states"
        / "GFS"
        / "demo_model"
        / "2026050106"
        / "gfs_2026050100"
        / "f006"
        / "state.cfg.ic"
    )
    saved_t12 = (
        object_root
        / "states"
        / "GFS"
        / "demo_model"
        / "2026050112"
        / "gfs_2026050100"
        / "f012"
        / "state.cfg.ic"
    )
    assert round(_read_cfg_ic_header_minute(saved_t6)) == round(_minute_time("2026-05-01T06:00:00Z"))
    assert round(_read_cfg_ic_header_minute(saved_t12)) == round(_minute_time("2026-05-01T12:00:00Z"))


def test_state_save_rekeys_checkpoint_when_manifest_lagged_header_minute(tmp_path: Path) -> None:
    from packages.common.state_cli import StateRunContext, save_state_for_run
    from packages.common.state_manager import PsycopgStateSnapshotRepository, StateManager

    object_root = tmp_path / "object-store"
    workspace = tmp_path / "workspace"
    run_id = "fcst_gfs_2026050100_demo_model"
    output_dir = workspace / "runs" / run_id / "output" / "state_checkpoints"
    output_dir.mkdir(parents=True)
    f006 = output_dir / "demo.f006.cfg.ic.update"
    f006.write_text("2 1 720.000000\n1 0.3\n2 0.4\n1 0.0\n", encoding="utf-8")
    _write_witness_manifest(
        output_dir.parent,
        run_id=run_id,
        requested_hours=[6],
        checkpoints=[
            {
                "lead_hours": 6,
                "valid_time": "2026-05-01T06:00:00Z",
                "relative_path": "state_checkpoints/demo.f006.cfg.ic.update",
                "checkpoint_filename": "demo.f006.cfg.ic.update",
                "checksum": sha256_bytes(f006.read_bytes()),
            }
        ],
    )
    captured: dict[str, Any] = {"snapshots": []}

    class _Repo(PsycopgStateSnapshotRepository):
        def __init__(self) -> None:
            pass

        def get_state_snapshot_by_model_time(
            self,
            *,
            model_id: str,
            valid_time: datetime,
            source_id: str | None = None,
            cycle_id: str | None = None,
            lead_hours: int | None = None,
        ) -> StateSnapshot | None:
            del model_id, valid_time, source_id, cycle_id, lead_hours
            return None

        def upsert_state_snapshot(self, snapshot: StateSnapshot) -> StateSnapshot:
            captured["snapshots"].append(snapshot)
            return snapshot

        def get_state_snapshot(self, state_id: str) -> StateSnapshot | None:
            return next((item for item in captured["snapshots"] if item.state_id == state_id), None)

        def insert_qc_result(self, record: Any) -> dict[str, Any]:
            captured.setdefault("qc_records", []).append(record)
            return {}

        def set_usable_flag(self, *, state_id: str, usable_flag: bool) -> StateSnapshot | None:
            del usable_flag
            return self.get_state_snapshot(state_id)

    class _RunRepo:
        def load_run_context(self, _run_id: str) -> StateRunContext:
            return StateRunContext(
                run_id=run_id,
                model_id="demo_model",
                end_time=_dt("2026-05-08T00:00:00Z"),
                output_uri=None,
                source_id="GFS",
                cycle_time=_dt("2026-05-01T00:00:00Z"),
                model_package_version="s3://nhms/models/demo_model/package/",
                model_package_checksum="package-sha-1",
            )

    manager = StateManager(repository=_Repo(), object_store=LocalObjectStore(object_root, ""))

    result = save_state_for_run(run_id, manager=manager, repository=_RunRepo(), workspace_root=workspace)

    snapshots = captured["snapshots"]
    assert [snapshot.valid_time for snapshot in snapshots] == [_dt("2026-05-01T12:00:00Z")]
    assert [snapshot.lead_hours for snapshot in snapshots] == [12]
    assert [item["valid_time"] for item in result["checkpoints"]] == ["2026-05-01T12:00:00Z"]
    assert [item["lead_hours"] for item in result["checkpoints"]] == [12]
    saved_t12 = (
        object_root
        / "states"
        / "GFS"
        / "demo_model"
        / "2026050112"
        / "gfs_2026050100"
        / "f012"
        / "state.cfg.ic"
    )
    assert round(_read_cfg_ic_header_minute(saved_t12)) == round(_minute_time("2026-05-01T12:00:00Z"))


# ---------------------------------------------------------------------------
# IC materialization on the consume side: state.cfg.ic -> <project>.cfg.ic
# ---------------------------------------------------------------------------


def _runtime(tmp_path: Path, state_manager: FakeStateManager) -> tuple[SHUDRuntime, Path, Path]:
    object_root = tmp_path / "object-store"
    package = object_root / "models" / "demo_model" / "package"
    package.mkdir(parents=True)
    (package / "demo.mesh").write_text("mesh\n", encoding="utf-8")
    (package / "demo.para").write_text("START\tEND\nINIT_MODE\n", encoding="utf-8")
    config = SHUDRuntimeConfig(
        workspace_root=tmp_path / "workspace",
        object_store_root=object_root,
        object_store_prefix="s3://nhms",
    )
    runtime = SHUDRuntime(
        config=config,
        repository=FakeRuntimeRepository(),
        object_store=LocalObjectStore(object_root, "s3://nhms"),
        state_manager=state_manager,
    )
    return runtime, object_root, config.workspace_root


def _ic_state(valid_time: str, content: bytes) -> StateSnapshot:
    return StateSnapshot(
        state_id=f"state_demo_model_{_dt(valid_time):%Y%m%d%H}",
        model_id="demo_model",
        run_id="analysis_prev",
        valid_time=_dt(valid_time),
        state_uri=f"states/demo_model/{_dt(valid_time):%Y%m%d%H}/state.cfg.ic",
        checksum=sha256_bytes(content),
        usable_flag=True,
    )


def _consume_manifest(state: StateSnapshot, *, start_time: str, valid_time: str, quality: str) -> dict[str, Any]:
    return {
        "run_id": "fcst_gfs_2026050200_demo_model",
        "run_type": "forecast",
        "scenario_id": "forecast_gfs_deterministic",
        "source_id": "GFS",
        "cycle_time": start_time,
        "start_time": start_time,
        "end_time": "2026-05-03T00:00:00Z",
        "model": {
            "model_id": "demo_model",
            "basin_version_id": "basin_v01",
            "model_package_uri": "s3://nhms/models/demo_model/package/",
            "project_name": "demo",
            "segment_count": 2,
        },
        "initial_state": {
            "state_id": state.state_id,
            "ic_file_uri": state.state_uri,
            "valid_time": valid_time,
            "checksum": state.checksum,
            "quality": quality,
        },
        "forcing": {"forcing_uri": "s3://nhms/forcing/gfs/2026050200/basin_v01/demo_model/"},
        "runtime": {"output_interval_minutes": 1440, "init_mode": 3},
        "outputs": {"run_manifest_uri": "s3://nhms/runs/fcst_gfs_2026050200_demo_model/input/manifest.json"},
    }


def _ic_bytes(header_time: str) -> bytes:
    """A minimal native SHUD IC whose header minute-time is ``header_time``."""

    return f"2 1 {_minute_time(header_time):.6f}\n1 0.1\n2 0.2\n1 0.0\n".encode()


def _publish_state(object_root: Path, state: StateSnapshot, content: bytes) -> None:
    path = object_root / state.state_uri
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


class MarkRecordingStateManager(FakeStateManager):
    """FakeStateManager that also records the corruption-mark MESSAGES (#1431).

    The degradation ladder distinguishes its rejection channels only through the mark
    message, so the token that separates a time mismatch from a header-shape refusal has
    to be observable in the test double.
    """

    def __init__(self, snapshots: list[StateSnapshot]) -> None:
        super().__init__(snapshots)
        self.mark_messages: list[tuple[str, str]] = []

    def mark_init_state_corrupted(
        self,
        state_id: str,
        *,
        message: str,
        actual_checksum: str | None,
        expected_checksum: str | None,
    ) -> None:
        self.mark_messages.append((state_id, message))
        if state_id not in self.snapshots:
            # Fidelity with the real StateManager.mark_init_state_corrupted: an id the
            # index does not carry (a manifest naming a re-keyed-away state) is a
            # zero-row UPDATE, not an error. The base double would KeyError.
            return
        super().mark_init_state_corrupted(
            state_id,
            message=message,
            actual_checksum=actual_checksum,
            expected_checksum=expected_checksum,
        )


def test_consume_materializes_canonical_ic_to_project_name(tmp_path: Path) -> None:
    # The warm-start object is canonical state.cfg.ic; SHUD reads <project>.cfg.ic.
    t_next = "2026-05-02T00:00:00Z"
    ic_content = f"2 1 {_minute_time(t_next):.6f}\n1 0.1\n2 0.2\n1 0.0\n".encode()
    state = _ic_state(t_next, ic_content)
    state_manager = FakeStateManager([state])
    runtime, object_root, workspace = _runtime(tmp_path, state_manager)
    (object_root / state.state_uri).parent.mkdir(parents=True, exist_ok=True)
    (object_root / state.state_uri).write_bytes(ic_content)

    manifest = _consume_manifest(state, start_time=t_next, valid_time=t_next, quality="fresh")
    input_dir = workspace / "runs" / manifest["run_id"] / "input"
    input_dir.mkdir(parents=True)

    runtime._stage_initial_state(manifest, input_dir)

    # SHUD reads <project>.cfg.ic; the canonical name has been materialized.
    project_ic = input_dir / "demo.cfg.ic"
    assert project_ic.exists()
    assert manifest["runtime"]["init_mode"] == 3
    # Header is restamped to the run start (== T_{N+1} here).
    assert round(_read_cfg_ic_header_minute(project_ic)) == round(_minute_time(t_next))


def test_consume_projects_bounded_unsat_residual_and_records_evidence(tmp_path: Path) -> None:
    t_next = "2026-05-02T00:00:00Z"
    rows = [f"{index + 1}\t0\t0\t0\t{(-0.014834 if index == 73 else 0.1):.6f}\t0" for index in range(100)]
    ic_content = (
        f"100\t1\t{_minute_time(t_next):.6f}\n"
        "Index\tCanopy\tSnow\tSurface\tUnsat\tGW\n"
        + "\n".join(rows)
        + "\nIndex\tStage\n1\t0\n"
    ).encode()
    state = _ic_state(t_next, ic_content)
    state_manager = FakeStateManager([state])
    runtime, object_root, workspace = _runtime(tmp_path, state_manager)
    (object_root / state.state_uri).parent.mkdir(parents=True, exist_ok=True)
    (object_root / state.state_uri).write_bytes(ic_content)
    manifest = _consume_manifest(state, start_time=t_next, valid_time=t_next, quality="fresh")
    manifest["runtime"]["warm_start_policy"] = "exact_required"
    input_dir = workspace / "runs" / manifest["run_id"] / "input"
    input_dir.mkdir(parents=True)

    runtime._stage_initial_state(manifest, input_dir)

    project_ic = input_dir / "demo.cfg.ic"
    assert project_ic.read_text(encoding="utf-8").splitlines()[75].split()[4] == "0"
    evidence = manifest["runtime"]["initial_state_normalization"]
    assert evidence["normalized_unsat_row_count"] == 1
    assert evidence["max_unsat_correction_m"] == pytest.approx(0.014834)


def test_exact_warm_state_unavailable_never_falls_back_to_cold_or_older_state(tmp_path: Path) -> None:
    t_next = "2026-05-02T00:00:00Z"
    ic_content = f"2 1 {_minute_time(t_next):.6f}\n1 0.1\n2 0.2\n1 0.0\n".encode()
    state = _ic_state(t_next, ic_content)
    state_manager = FakeStateManager([state])
    runtime, _object_root, workspace = _runtime(tmp_path, state_manager)
    manifest = _consume_manifest(state, start_time=t_next, valid_time=t_next, quality="fresh")
    manifest["runtime"]["warm_start_policy"] = "exact_required"
    input_dir = workspace / "runs" / manifest["run_id"] / "input"
    input_dir.mkdir(parents=True)

    with pytest.raises(Exception) as excinfo:
        runtime._stage_initial_state(manifest, input_dir)

    assert getattr(excinfo.value, "error_code", None) == "WARM_START_UNAVAILABLE"
    assert manifest["initial_state"]["state_id"] == state.state_id
    assert manifest["initial_state"]["quality"] == "fresh"
    assert manifest["runtime"]["init_mode"] == 3


def test_consume_warm_continuity_time_mismatch_degrades_to_next_usable_state(tmp_path: Path) -> None:
    # PRODUCTION-PATH three-way enforcement, #1431 terminal semantics. The selected
    # snapshot is consumed as the exact successor (valid_time == run start_time ==
    # T_{N+1}, quality=fresh) but its native .cfg.ic header minute-time disagrees with
    # both, so warm-continuity rejects it. Until #1431 that rejection killed the whole
    # forecast cycle; it is now a CANDIDATE-level blocker: the drifted snapshot is
    # marked corrupted through the corrupted-state channel (with the greppable
    # WARM_START_TIME_MISMATCH: token so it stays distinguishable from the
    # header-shape channel) and the ladder moves to the healthy neighbour, which the
    # run consumes warm. What must NOT happen -- then or now -- is consuming the
    # drifted snapshot at the wrong time.
    t_next = "2026-05-02T00:00:00Z"
    header_wrong = "2026-05-02T06:00:00Z"  # header off by 6h from snapshot/run-start
    drifted_content = _ic_bytes(header_wrong)
    drifted = _ic_state(t_next, drifted_content)
    # Healthy neighbour: an older state whose header equals its own valid_time, i.e. the
    # legitimate stale-reuse geometry the ladder is allowed to fall back to.
    healthy_valid = "2026-05-01T00:00:00Z"
    healthy_content = _ic_bytes(healthy_valid)
    healthy = _ic_state(healthy_valid, healthy_content)
    state_manager = MarkRecordingStateManager([drifted, healthy])
    runtime, object_root, workspace = _runtime(tmp_path, state_manager)
    _publish_state(object_root, drifted, drifted_content)
    _publish_state(object_root, healthy, healthy_content)

    # valid_time == start_time == T_{N+1} -> warm-continuity (exact successor).
    manifest = _consume_manifest(drifted, start_time=t_next, valid_time=t_next, quality="fresh")
    input_dir = workspace / "runs" / manifest["run_id"] / "input"
    input_dir.mkdir(parents=True)

    # No raise: one drifted snapshot no longer takes the cycle down with it.
    runtime._stage_initial_state(manifest, input_dir)

    assert manifest["initial_state"]["state_id"] == healthy.state_id
    assert manifest["runtime"]["init_mode"] == 3
    project_ic = input_dir / "demo.cfg.ic"
    assert project_ic.exists()
    # The neighbour's header is re-stamped to the run start; the drifted 06:00Z header
    # was never consumed.
    assert round(_read_cfg_ic_header_minute(project_ic)) == round(_minute_time(t_next))
    assert round(_read_cfg_ic_header_minute(project_ic)) != round(_minute_time(header_wrong))
    # The rejection is recorded on the drifted candidate only, with the greppable token.
    assert state_manager.corrupted == [drifted.state_id]
    marked_id, marked_message = state_manager.mark_messages[0]
    assert marked_id == drifted.state_id
    assert marked_message.startswith("WARM_START_TIME_MISMATCH: ")
    assert "mismatch" in marked_message
    # The deferred mark is flushed on the warm exit: the QC record is not lost.
    assert state_manager.snapshots[drifted.state_id].usable_flag is False
    assert state_manager.snapshots[healthy.state_id].usable_flag is True


def test_consume_degraded_reuse_of_older_state_is_not_three_way_blocked(tmp_path: Path) -> None:
    # Legitimate degraded/stale reuse: an OLDER state (valid_time < run start_time) is
    # reused; its native header equals its own valid_time but NOT the run start (which
    # is intentionally re-stamped downstream). The three-way run-start leg must NOT be
    # forced here -- this must succeed, not be a false WARM_START_TIME_MISMATCH.
    snapshot_valid = "2026-04-25T00:00:00Z"  # older than run start
    run_start = "2026-05-02T00:00:00Z"
    # Native header agrees with the snapshot's own valid_time (it is the state it claims).
    ic_content = f"2 1 {_minute_time(snapshot_valid):.6f}\n1 0.1\n2 0.2\n1 0.0\n".encode()
    state = _ic_state(snapshot_valid, ic_content)
    state_manager = FakeStateManager([state])
    runtime, object_root, workspace = _runtime(tmp_path, state_manager)
    (object_root / state.state_uri).parent.mkdir(parents=True, exist_ok=True)
    (object_root / state.state_uri).write_bytes(ic_content)

    manifest = _consume_manifest(
        state, start_time=run_start, valid_time=snapshot_valid, quality="degraded_stale_init_state"
    )
    input_dir = workspace / "runs" / manifest["run_id"] / "input"
    input_dir.mkdir(parents=True)

    # No raise: degraded reuse of an older state is allowed; header re-stamped to run start.
    runtime._stage_initial_state(manifest, input_dir)
    project_ic = input_dir / "demo.cfg.ic"
    assert project_ic.exists()
    assert round(_read_cfg_ic_header_minute(project_ic)) == round(_minute_time(run_start))


def test_consume_lone_native_header_mismatch_degrades_to_labeled_cold_start(tmp_path: Path) -> None:
    # Native IC header time disagrees with the recorded snapshot valid_time: still a
    # blocker for THIS candidate, but with no other usable state the run degrades to the
    # labeled cold start instead of failing (#1431 AC-2). Before #1431 this geometry
    # failed the whole run; the invariant that survives is that the drifted artifact is
    # never consumed at the wrong time.
    snapshot_valid = "2026-05-02T00:00:00Z"
    header_wrong = "2026-04-15T00:00:00Z"
    ic_content = _ic_bytes(header_wrong)
    state = _ic_state(snapshot_valid, ic_content)
    state_manager = MarkRecordingStateManager([state])
    runtime, object_root, workspace = _runtime(tmp_path, state_manager)
    _publish_state(object_root, state, ic_content)

    manifest = _consume_manifest(state, start_time=snapshot_valid, valid_time=snapshot_valid, quality="fresh")
    input_dir = workspace / "runs" / manifest["run_id"] / "input"
    input_dir.mkdir(parents=True)

    runtime._stage_initial_state(manifest, input_dir)

    assert manifest["initial_state"]["state_id"] is None
    assert manifest["initial_state"]["quality"] == "cold_start_no_state"
    assert manifest["runtime"]["init_mode"] == 1
    # A single rejection is not a systemic signal: it is marked and flushed as one more
    # corrupt snapshot.
    assert state_manager.corrupted == [state.state_id]
    assert state_manager.mark_messages[0][1].startswith("WARM_START_TIME_MISMATCH: ")
    assert state_manager.snapshots[state.state_id].usable_flag is False
    # Workspace hygiene: the materialized drifted IC is gone, so nothing downstream can
    # pick it up as this run's initial condition.
    assert list(input_dir.rglob("*.cfg.ic")) == []


def test_unanimous_plural_time_mismatch_escalates_and_keeps_snapshots_usable(tmp_path: Path) -> None:
    # #1431 AC-3: when EVERY candidate on the ladder (>= 2) is rejected for a time
    # mismatch, the drift is systematic (a bad re-key batch), not one corrupt snapshot --
    # the run fails loudly with the dedicated code instead of quietly cold-starting.
    t_run = "2026-05-02T00:00:00Z"
    first_content = _ic_bytes("2026-05-02T06:00:00Z")  # warm-continuity three-way drift
    first = _ic_state(t_run, first_content)
    second_content = _ic_bytes("2026-04-20T00:00:00Z")  # stale-reuse identity drift
    second = _ic_state("2026-05-01T00:00:00Z", second_content)
    state_manager = MarkRecordingStateManager([first, second])
    runtime, object_root, workspace = _runtime(tmp_path, state_manager)
    _publish_state(object_root, first, first_content)
    _publish_state(object_root, second, second_content)

    manifest = _consume_manifest(first, start_time=t_run, valid_time=t_run, quality="fresh")
    input_dir = workspace / "runs" / manifest["run_id"] / "input"
    input_dir.mkdir(parents=True)

    with pytest.raises(SHUDRuntimeError) as excinfo:
        runtime._stage_initial_state(manifest, input_dir)

    error = excinfo.value
    assert error.error_code == WARM_START_TIME_MISMATCH_SYSTEMIC
    # Greppable from run evidence and carrying both counts plus the last rejection.
    assert "2 of 2 rejections" in error.message
    assert "WARM_START_TIME_MISMATCH: " in error.message
    # No staged initial state is left behind on the escalate exit.
    assert list(input_dir.rglob("*.cfg.ic")) == []
    # The marks are deliberately NOT persisted here: the snapshots stay usable so the
    # next cycle walks the same ladder and rings the same alarm, instead of finding
    # everything unusable and silently cold-starting.
    assert state_manager.corrupted == []
    assert state_manager.mark_messages == []
    assert state_manager.snapshots[first.state_id].usable_flag is True
    assert state_manager.snapshots[second.state_id].usable_flag is True


def test_uri_only_declaration_of_one_drifted_snapshot_is_not_a_systemic_batch(tmp_path: Path) -> None:
    # #1431 escalate accounting is per CANDIDATE, not per loop iteration. A manifest that
    # declares only an ``ic_file_uri`` walks the SAME physical snapshot twice: round 1
    # under the URI (no state_id, so it never enters ``rejected_state_ids``), round 2
    # after ``_next_usable_state`` serves that very object back with its index id. Counted
    # per iteration this ONE drifted snapshot fakes "2 of 2" unanimity and raises the
    # systemic alarm every cycle, with nothing ever marked. It must degrade like the lone
    # drifted snapshot it is.
    t_run = "2026-05-02T00:00:00Z"
    drifted_content = _ic_bytes("2026-05-02T06:00:00Z")  # header off by 6h from valid_time
    drifted = _ic_state(t_run, drifted_content)
    state_manager = MarkRecordingStateManager([drifted])
    runtime, object_root, workspace = _runtime(tmp_path, state_manager)
    _publish_state(object_root, drifted, drifted_content)

    manifest = _consume_manifest(drifted, start_time=t_run, valid_time=t_run, quality="fresh")
    manifest["initial_state"]["state_id"] = None  # URI-only declaration
    input_dir = workspace / "runs" / manifest["run_id"] / "input"
    input_dir.mkdir(parents=True)

    # No raise: one snapshot cannot be a systematic batch, however many times it is walked.
    runtime._stage_initial_state(manifest, input_dir)

    assert manifest["initial_state"]["state_id"] is None
    assert manifest["initial_state"]["quality"] == "cold_start_no_state"
    assert manifest["runtime"]["init_mode"] == 1
    # Exactly one mark: the URI-only round has no id to mark, the id-bearing round defers
    # one, and the cold-start exit flushes it -- no duplicate for the same snapshot.
    assert state_manager.corrupted == [drifted.state_id]
    assert [state_id for state_id, _ in state_manager.mark_messages] == [drifted.state_id]
    assert state_manager.mark_messages[0][1].startswith("WARM_START_TIME_MISMATCH: ")
    assert state_manager.snapshots[drifted.state_id].usable_flag is False
    assert list(input_dir.rglob("*.cfg.ic")) == []


def test_rekeyed_away_state_id_over_one_drifted_snapshot_is_not_a_systemic_batch(tmp_path: Path) -> None:
    # #1431: the second geometry that walks one snapshot twice -- the manifest names a
    # state_id the index no longer carries (re-keyed away) while its ``ic_file_uri`` still
    # points at the one indexed object. Round 1 rejects it under the stale id, round 2
    # under the index's own id; per-iteration counting would again fake plural unanimity.
    t_run = "2026-05-02T00:00:00Z"
    drifted_content = _ic_bytes("2026-05-02T06:00:00Z")
    drifted = _ic_state(t_run, drifted_content)
    state_manager = MarkRecordingStateManager([drifted])
    runtime, object_root, workspace = _runtime(tmp_path, state_manager)
    _publish_state(object_root, drifted, drifted_content)

    manifest = _consume_manifest(drifted, start_time=t_run, valid_time=t_run, quality="fresh")
    manifest["initial_state"]["state_id"] = "state_demo_model_rekeyed_away"
    input_dir = workspace / "runs" / manifest["run_id"] / "input"
    input_dir.mkdir(parents=True)

    runtime._stage_initial_state(manifest, input_dir)

    assert manifest["initial_state"]["state_id"] is None
    assert manifest["initial_state"]["quality"] == "cold_start_no_state"
    assert manifest["runtime"]["init_mode"] == 1
    # The only snapshot the index actually carries is marked (the stale id names no row,
    # so marking it changes nothing), and the flush happened on the cold-start exit.
    assert state_manager.corrupted == [drifted.state_id]
    assert state_manager.snapshots[drifted.state_id].usable_flag is False
    tokened = {state_id for state_id, message in state_manager.mark_messages if "WARM_START_TIME_MISMATCH" in message}
    assert drifted.state_id in tokened
    assert list(input_dir.rglob("*.cfg.ic")) == []


@pytest.mark.parametrize("order", ["mismatch_first", "checksum_first"])
def test_mixed_rejection_causes_keep_the_cold_start_fallback(tmp_path: Path, order: str) -> None:
    # #1431: escalation requires UNANIMITY. A ladder exhausted by a mixture of checksum
    # and time-mismatch rejections falls back to the labeled cold start exactly as it did
    # before. Both orders are pinned: with the per-candidate mismatch flag reset in the
    # wrong place, the mismatch_first case would leak a stale True into the checksum
    # rejection and fake the unanimity that escalates.
    t_run = "2026-05-02T00:00:00Z"
    older_valid = "2026-05-01T00:00:00Z"
    corrupt_bytes = b"not-a-cfg-ic"
    if order == "mismatch_first":
        first_content = _ic_bytes("2026-05-02T06:00:00Z")  # time mismatch
        first = _ic_state(t_run, first_content)
        second = _ic_state(older_valid, _ic_bytes(older_valid))  # checksum will not match
        published = {first.state_id: first_content, second.state_id: corrupt_bytes}
        mismatched_id = first.state_id
    else:
        first = _ic_state(t_run, _ic_bytes(t_run))  # checksum will not match
        second_content = _ic_bytes("2026-04-20T00:00:00Z")  # time mismatch
        second = _ic_state(older_valid, second_content)
        published = {first.state_id: corrupt_bytes, second.state_id: second_content}
        mismatched_id = second.state_id
    state_manager = MarkRecordingStateManager([first, second])
    runtime, object_root, workspace = _runtime(tmp_path, state_manager)
    _publish_state(object_root, first, published[first.state_id])
    _publish_state(object_root, second, published[second.state_id])

    manifest = _consume_manifest(first, start_time=t_run, valid_time=t_run, quality="fresh")
    input_dir = workspace / "runs" / manifest["run_id"] / "input"
    input_dir.mkdir(parents=True)

    # No escalation: not every rejection was a time mismatch.
    runtime._stage_initial_state(manifest, input_dir)

    assert manifest["initial_state"]["state_id"] is None
    assert manifest["initial_state"]["quality"] == "cold_start_no_state"
    assert manifest["runtime"]["init_mode"] == 1
    assert list(input_dir.rglob("*.cfg.ic")) == []
    # Both rejections are recorded on the cold-start exit (the deferred mismatch mark is
    # flushed there), and only the mismatch carries the token.
    assert {state_id for state_id, _ in state_manager.mark_messages} == {first.state_id, second.state_id}
    tokened = [state_id for state_id, message in state_manager.mark_messages if "WARM_START_TIME_MISMATCH" in message]
    assert tokened == [mismatched_id]
    assert state_manager.snapshots[first.state_id].usable_flag is False
    assert state_manager.snapshots[second.state_id].usable_flag is False


def _over_policy_residual_ic_bytes(header_time: str) -> bytes:
    """A 2-cell sectioned IC whose unsat domain-mean repair exceeds the policy cap.

    One cell carries -0.01 m (inside the 0.05 m per-value repair ceiling, so it IS
    projected), which makes the domain mean 0.005 m -- far above
    ``MAX_UNSAT_MEAN_CORRECTION_M`` (2e-4 m) -- so normalization refuses with
    ``WARM_START_STATE_RESIDUALS_EXCEED_POLICY``.
    """

    return (
        f"2\t1\t{_minute_time(header_time):.6f}\n"
        "Index\tCanopy\tSnow\tSurface\tUnsat\tGW\n"
        "1\t0\t0\t0\t-0.010000\t0\n"
        "2\t0\t0\t0\t0.100000\t0\n"
        "Index\tStage\n"
        "1\t0\n"
    ).encode()


def test_deferred_mismatch_mark_is_flushed_when_a_later_candidate_raises_another_code(tmp_path: Path) -> None:
    # #1431 deferred-mark invariant: only the systemic escalate may withhold the pending
    # marks. Here candidate 1 is rejected for a time mismatch (mark deferred) and
    # candidate 2 fails with a THIRD code that leaves the ladder through the
    # unexpected-error arm -- that code must still propagate, and candidate 1's earned QC
    # record must not leave with it (otherwise the drifted snapshot stays usable with
    # nothing recorded against it and every later cycle repeats the same wasted ladder).
    t_run = "2026-05-02T00:00:00Z"
    drifted_content = _ic_bytes("2026-05-02T06:00:00Z")
    drifted = _ic_state(t_run, drifted_content)
    older_valid = "2026-05-01T00:00:00Z"
    # Header agrees with its own valid_time, so the time legs pass; the negative-residual
    # policy is what refuses it.
    residual_content = _over_policy_residual_ic_bytes(older_valid)
    residual = _ic_state(older_valid, residual_content)
    state_manager = MarkRecordingStateManager([drifted, residual])
    runtime, object_root, workspace = _runtime(tmp_path, state_manager)
    _publish_state(object_root, drifted, drifted_content)
    _publish_state(object_root, residual, residual_content)

    manifest = _consume_manifest(drifted, start_time=t_run, valid_time=t_run, quality="fresh")
    input_dir = workspace / "runs" / manifest["run_id"] / "input"
    input_dir.mkdir(parents=True)

    with pytest.raises(SHUDRuntimeError) as excinfo:
        runtime._stage_initial_state(manifest, input_dir)

    # The third code is preserved verbatim: this exit is not the ladder's own terminal.
    assert excinfo.value.error_code == "WARM_START_STATE_RESIDUALS_EXCEED_POLICY"
    # ...and the deferred mark was flushed on the way out.
    assert state_manager.corrupted == [drifted.state_id]
    assert [state_id for state_id, _ in state_manager.mark_messages] == [drifted.state_id]
    assert state_manager.mark_messages[0][1].startswith("WARM_START_TIME_MISMATCH: ")
    assert state_manager.snapshots[drifted.state_id].usable_flag is False
    assert state_manager.snapshots[residual.state_id].usable_flag is True


def test_exact_warm_start_time_mismatch_keeps_original_error_and_clears_staged(tmp_path: Path) -> None:
    # #1431 AC-4: under the exact-warm-start policy there is no ladder to walk, so the
    # historical failure is preserved byte-for-byte -- the ORIGINAL
    # WARM_START_TIME_MISMATCH error propagates (not WARM_START_UNAVAILABLE, not the new
    # systemic code, and not the token-prefixed ladder message), with no corruption mark.
    # The only change is workspace hygiene: the materialized IC is cleared first, as the
    # checksum arm of the same policy already did.
    t_next = "2026-05-02T00:00:00Z"
    ic_content = _ic_bytes("2026-05-02T06:00:00Z")
    state = _ic_state(t_next, ic_content)
    state_manager = MarkRecordingStateManager([state])
    runtime, object_root, workspace = _runtime(tmp_path, state_manager)
    _publish_state(object_root, state, ic_content)

    manifest = _consume_manifest(state, start_time=t_next, valid_time=t_next, quality="fresh")
    manifest["runtime"]["warm_start_policy"] = "exact_required"
    input_dir = workspace / "runs" / manifest["run_id"] / "input"
    input_dir.mkdir(parents=True)

    with pytest.raises(SHUDRuntimeError) as excinfo:
        runtime._stage_initial_state(manifest, input_dir)

    error = excinfo.value
    assert error.error_code == "WARM_START_TIME_MISMATCH"
    assert "mismatch" in error.message
    # The message is the verification's own, not the ladder's token-prefixed variant.
    assert not error.message.startswith("WARM_START_TIME_MISMATCH: ")
    assert state_manager.corrupted == []
    assert state_manager.mark_messages == []
    assert list(input_dir.rglob("*.cfg.ic")) == []


def test_header_shape_rejection_mark_stays_distinguishable_from_time_mismatch(tmp_path: Path) -> None:
    # #1429 regression face: a header with no minute-time slot still degrades through its
    # own channel, and its mark message must NOT carry the #1431 time-mismatch token --
    # the two corrupt-snapshot causes stay tellable apart in the QC record.
    t_run = "2026-05-02T00:00:00Z"
    malformed_content = b"23106\n1 0.1\n2 0.2\n1 0.0\n"
    state = _ic_state(t_run, malformed_content)
    state_manager = MarkRecordingStateManager([state])
    runtime, object_root, workspace = _runtime(tmp_path, state_manager)
    _publish_state(object_root, state, malformed_content)

    manifest = _consume_manifest(state, start_time=t_run, valid_time=t_run, quality="fresh")
    input_dir = workspace / "runs" / manifest["run_id"] / "input"
    input_dir.mkdir(parents=True)

    runtime._stage_initial_state(manifest, input_dir)

    assert manifest["initial_state"]["quality"] == "cold_start_no_state"
    assert state_manager.corrupted == [state.state_id]
    assert "WARM_START_TIME_MISMATCH" not in state_manager.mark_messages[0][1]
    assert list(input_dir.rglob("*.cfg.ic")) == []


def test_systemic_time_mismatch_code_is_classified_exactly_like_the_original(tmp_path: Path) -> None:
    # #1431 retry parity: the new terminal code is a permanent DATA defect, same as
    # WARM_START_TIME_MISMATCH. Registering it as transient would open a retry loop that
    # can only re-read the same drifted bytes.
    del tmp_path
    from services.orchestrator.retry import (
        NON_TRANSIENT_ERROR_CODES,
        TRANSIENT_ERROR_CODES,
        classify_failure,
        is_retryable_failure,
    )

    assert WARM_START_TIME_MISMATCH_SYSTEMIC not in TRANSIENT_ERROR_CODES
    assert WARM_START_TIME_MISMATCH_SYSTEMIC not in NON_TRANSIENT_ERROR_CODES
    assert is_retryable_failure(WARM_START_TIME_MISMATCH_SYSTEMIC) is False

    systemic = classify_failure(WARM_START_TIME_MISMATCH_SYSTEMIC, attempt=0, retry_limit=3)
    original = classify_failure("WARM_START_TIME_MISMATCH", attempt=0, retry_limit=3)
    assert {key: value for key, value in systemic.items() if key != "reason_code"} == {
        key: value for key, value in original.items() if key != "reason_code"
    }
    assert systemic["retryable"] is False
    assert systemic["permanent"] is True


# ---------------------------------------------------------------------------
# Cohort forecast manifest uses the prior cycle's saved state across three faces
# ---------------------------------------------------------------------------


def _cohort_orchestrator(
    tmp_path: Path,
    state_manager: FakeStateManager,
    *,
    require_forecast_warm_start: bool = False,
) -> ForecastOrchestrator:
    object_root = tmp_path / "object-store"
    config = OrchestratorConfig(
        workspace_root=tmp_path / "workspace",
        object_store_root=object_root,
        object_store_prefix="s3://nhms",
        poll_interval_seconds=0,
        job_timeout_seconds=120,  # #1613
        require_forecast_warm_start=require_forecast_warm_start,
    )
    return ForecastOrchestrator(
        config=config,
        repository=FakeOrchestratorRepository(),
        state_manager=state_manager,
        slurm_client=FakeSlurmClient(),
        object_store=LocalObjectStore(object_root, "s3://nhms"),
    )


def test_cohort_orchestrator_helper_default_job_timeout_survives_a_slow_runner(tmp_path: Path) -> None:
    """#1613: this helper's poll budget is wall clock, so it must not be contention-sized.

    `_cohort_orchestrator`'s `job_timeout_seconds` reaches the per-stage poll deadline in
    `chain_stage_execution.poll_cycle_stage_until_terminal`, which compares real
    `time.monotonic()`. At a contention-sized budget one slow status transition on a busy
    oracle machine turns a green cohort into `status == "failed"` -- the failure mode #1613
    was filed for.

    This helper did NOT build the #1613 victim.
    `test_cohort_reservation_records_each_models_warm_start_identity` (below) builds its
    orchestrator with `_orchestrator`, imported from `tests/test_orchestration_chain.py`,
    and is pinned by that file's sibling
    `test_orchestrator_helper_default_job_timeout_survives_a_slow_runner`.
    `_cohort_orchestrator` is the SECOND shared seam in the same blast radius: it feeds the
    same wall-clock poll deadline for every test in this file that builds through it (nine
    at authoring time -- the six cycle-cohort warm-start tests and three packaged-IC
    bootstrap tests), so it carries the same floor pin rather than waiting to become the
    next victim. The floor is asserted rather than the exact value so a deliberate re-tune
    stays free while a revert to a contention-sized budget is red.

    This pin weakens no timeout oracle: no test in this file asserts that the poll deadline
    FIRES -- none fakes `time.monotonic`, drives a hanging clock, or builds a sub-second
    budget -- so raising the floor removes no red from this file.
    """

    assert _cohort_orchestrator(tmp_path, FakeStateManager([])).config.job_timeout_seconds >= 60


class LineageAwareFakeStateManager(FakeStateManager):
    def __init__(self, snapshots: list[StateSnapshot]) -> None:
        super().__init__(snapshots)
        self.exact_queries: list[dict[str, Any]] = []

    def get_state_snapshot_by_model_time(
        self,
        *,
        model_id: str,
        valid_time: datetime,
        source_id: str | None = None,
        cycle_id: str | None = None,
        lead_hours: int | None = None,
    ) -> StateSnapshot | None:
        parsed_valid_time = valid_time if valid_time.tzinfo is not None else valid_time.replace(tzinfo=UTC)
        self.exact_queries.append(
            {
                "model_id": model_id,
                "valid_time": parsed_valid_time,
                "source_id": source_id,
                "cycle_id": cycle_id,
                "lead_hours": lead_hours,
            }
        )
        for snapshot in self.snapshots.values():
            if snapshot.model_id != model_id or snapshot.valid_time != parsed_valid_time:
                continue
            if source_id is not None and snapshot.source_id != source_id:
                continue
            if cycle_id not in (None, "") and snapshot.cycle_id != cycle_id:
                continue
            if lead_hours is not None and snapshot.lead_hours != lead_hours:
                continue
            return snapshot
        return None


def test_cycle_cohort_forecast_manifest_uses_prior_cycle_saved_state(tmp_path: Path) -> None:
    # Cycle N saved a snapshot valid at T_{N+1}; cycle N+1 (init == T_{N+1}) selects it.
    t_next = "2026-05-02T00:00:00Z"
    prior_state = StateSnapshot(
        state_id="state_demo_model_2026050200",
        model_id="demo_model",
        run_id="analysis_cycle_n",
        valid_time=_dt(t_next),
        state_uri="states/demo_model/2026050200/state.cfg.ic",
        checksum="csum-next",
        usable_flag=True,
        source_id="GFS",
        cycle_id="GFS_2026050100",
        lead_hours=0,
        model_package_version="models/demo_model/package/",
    )
    orchestrator = _cohort_orchestrator(tmp_path, FakeStateManager([prior_state]))

    basin = {
        "model_id": "demo_model",
        "basin_id": "demo_model",
        "basin_version_id": "basin_v01",
        "river_network_version_id": "river_v01",
        "segment_count": 2,
        "model_package_uri": "models/demo_model/package/",
        "source_id": "gfs",
    }
    basins = orchestrator._normalize_cycle_basins([basin], "gfs", _dt(t_next))
    orchestrator._apply_cohort_warm_start(basins, "gfs", _dt(t_next))

    # Face 1: scheduler basin record (the basin dict the cohort was handed).
    record = basins[0]
    assert record["init_state_uri"] == prior_state.state_uri
    assert record["init_state_checksum"] == prior_state.checksum
    assert record["init_state_lineage"]["source_id"] == "GFS"
    assert record["init_state_lineage"]["lead_hours"] == 0
    # Not the packaged calibrated state.
    assert record["init_state_quality"] == "fresh"

    # Face 2: forecast runtime manifest reads the same selection.
    from services.orchestrator.chain import CycleOrchestrationContext

    context = CycleOrchestrationContext(
        source_id="gfs",
        cycle_time=_dt(t_next),
        cycle_id="gfs_2026050200",
        run_id="cycle_run",
        all_basins=basins,
        active_basins=list(basins),
        restart_stage=None,
    )
    runtime_manifest = orchestrator._build_forecast_runtime_manifest(context, record)
    assert runtime_manifest["initial_state"]["ic_file_uri"] == prior_state.state_uri
    assert runtime_manifest["initial_state"]["checksum"] == prior_state.checksum
    assert runtime_manifest["initial_state"]["lineage"]["source_id"] == "GFS"
    assert runtime_manifest["runtime"]["init_mode"] == 3

    # Face 3: cycle-stage manifest index entries carry the same selection.
    index_entries = orchestrator._reindexed_manifest_entries(context.active_basins)
    entry = index_entries[0]
    assert entry["init_state_uri"] == prior_state.state_uri
    assert entry["init_state_checksum"] == prior_state.checksum

    # All three faces agree on the single selected state's uri + checksum.
    assert (
        record["init_state_uri"]
        == runtime_manifest["initial_state"]["ic_file_uri"]
        == entry["init_state_uri"]
    )
    assert (
        record["init_state_checksum"]
        == runtime_manifest["initial_state"]["checksum"]
        == entry["init_state_checksum"]
    )


def test_strict_new_model_first_cycle_is_cold_seed_but_not_marked_exact_warm(tmp_path: Path) -> None:
    from services.orchestrator.chain import CycleOrchestrationContext

    cycle_time = _dt("2026-05-02T00:00:00Z")
    orchestrator = _cohort_orchestrator(
        tmp_path,
        FakeStateManager([]),
        require_forecast_warm_start=True,
    )
    basin = {
        "model_id": "new_model",
        "basin_id": "new_model",
        "basin_version_id": "basin_v01",
        "river_network_version_id": "river_v01",
        "segment_count": 2,
        "model_package_uri": "models/new_model/package/",
        "source_id": "gfs",
        "state_evidence": {
            "decision": "retry_strict_warm_start_terminal_init_state_mismatch",
            "strict_warm_start": {
                "mode": "db_free_cold_new_model",
                "ready": True,
                "cold_start_reason": "no_prior_history",
            },
        },
    }
    basins = orchestrator._normalize_cycle_basins([basin], "gfs", cycle_time)

    orchestrator._apply_cohort_warm_start(basins, "gfs", cycle_time)

    record = basins[0]
    assert record["init_state_id"] is None
    assert record["init_state_quality"] == "cold_start_no_state"
    assert record["cold_start_reason"] == "no_prior_history"
    context = CycleOrchestrationContext(
        source_id="gfs",
        cycle_time=cycle_time,
        cycle_id="gfs_2026050200",
        run_id="cycle_run",
        all_basins=basins,
        active_basins=list(basins),
        restart_stage=None,
    )
    runtime_manifest = orchestrator._build_forecast_runtime_manifest(context, record)
    assert runtime_manifest["runtime"]["init_mode"] == 1
    assert "warm_start_policy" not in runtime_manifest["runtime"]


def test_strict_cycle_prefilled_exact_successor_is_validated_and_preserved(tmp_path: Path) -> None:
    t_next = "2026-05-01T12:00:00Z"
    prior_state = StateSnapshot(
        state_id="state_demo_model_2026050112",
        model_id="demo_model",
        run_id="fcst_gfs_2026050100_demo_model",
        valid_time=_dt(t_next),
        state_uri="states/gfs/demo_model/2026050112/state.cfg.ic",
        checksum="csum-next",
        usable_flag=True,
        source_id="gfs",
        cycle_id="gfs_2026050100",
        lead_hours=12,
        model_package_version="models/demo_model/package/",
        model_package_checksum="package-sha",
    )
    orchestrator = _cohort_orchestrator(
        tmp_path,
        FakeStateManager([prior_state]),
        require_forecast_warm_start=True,
    )

    basin = {
        "model_id": "demo_model",
        "basin_id": "demo_model",
        "basin_version_id": "basin_v01",
        "river_network_version_id": "river_v01",
        "segment_count": 2,
        "model_package_uri": "models/demo_model/package/",
        "model_package_checksum": "package-sha",
        "source_id": "gfs",
        **_prefilled_state_fields(prior_state, t_next),
    }
    basins = orchestrator._normalize_cycle_basins([basin], "gfs", _dt(t_next))
    orchestrator._apply_cohort_warm_start(basins, "gfs", _dt(t_next))

    record = basins[0]
    assert record["init_state_id"] == prior_state.state_id
    assert record["init_state_uri"] == prior_state.state_uri
    assert record["init_state_checksum"] == prior_state.checksum
    assert record["init_state_valid_time"] == t_next
    assert record["init_state_quality"] == "fresh"
    assert record["init_state_lineage"] == {
        "source_id": "gfs",
        "cycle_id": "gfs_2026050100",
        "lead_hours": 12,
        "model_package_version": "models/demo_model/package/",
        "model_package_checksum": "package-sha",
    }

    from services.orchestrator.chain import CycleOrchestrationContext

    context = CycleOrchestrationContext(
        source_id="gfs",
        cycle_time=_dt(t_next),
        cycle_id="gfs_2026050112",
        run_id="cycle_run",
        all_basins=basins,
        active_basins=list(basins),
        restart_stage=None,
    )
    runtime_manifest = orchestrator._build_forecast_runtime_manifest(context, record)
    entry = orchestrator._reindexed_manifest_entries(context.active_basins)[0]

    assert runtime_manifest["initial_state"]["state_id"] == prior_state.state_id
    assert runtime_manifest["initial_state"]["valid_time"] == t_next
    assert runtime_manifest["initial_state"]["lineage"]["lead_hours"] == 12
    assert runtime_manifest["runtime"]["init_mode"] == 3
    assert runtime_manifest["initial_state"]["quality"] != "cold_start_no_state"
    assert entry["init_state_uri"] == prior_state.state_uri
    assert entry["init_state_checksum"] == prior_state.checksum


def test_strict_cycle_prefilled_required_f006_succeeds_through_chain_warm_start(tmp_path: Path) -> None:
    t_next = "2026-05-01T06:00:00Z"
    stale_f012 = StateSnapshot(
        state_id="state_demo_model_2026050106_gfs_2026043018_f012",
        model_id="demo_model",
        run_id="fcst_gfs_2026043018_demo_model",
        valid_time=_dt(t_next),
        state_uri="states/gfs/demo_model/2026050106/gfs_2026043018/f012/state.cfg.ic",
        checksum="csum-stale-f012",
        usable_flag=True,
        source_id="gfs",
        cycle_id="gfs_2026043018",
        lead_hours=12,
        model_package_version="models/demo_model/package/",
        model_package_checksum="package-sha",
    )
    selected_f006 = StateSnapshot(
        state_id="state_demo_model_2026050106_gfs_2026050100_f006",
        model_id="demo_model",
        run_id="fcst_gfs_2026050100_demo_model",
        valid_time=_dt(t_next),
        state_uri="states/gfs/demo_model/2026050106/gfs_2026050100/f006/state.cfg.ic",
        checksum="csum-selected-f006",
        usable_flag=True,
        source_id="gfs",
        cycle_id="gfs_2026050100",
        lead_hours=6,
        model_package_version="models/demo_model/package/",
        model_package_checksum="package-sha",
    )
    state_manager = LineageAwareFakeStateManager([stale_f012, selected_f006])
    orchestrator = _cohort_orchestrator(
        tmp_path,
        state_manager,
        require_forecast_warm_start=True,
    )
    prefilled = _prefilled_state_fields(
        selected_f006,
        t_next,
        cycle_id="gfs_2026050100",
        lead_hours=6,
    )
    prefilled.pop("init_state_id")
    basin = {
        **_strict_basin(model_package_checksum="package-sha"),
        **prefilled,
    }
    basins = orchestrator._normalize_cycle_basins([basin], "gfs", _dt(t_next))

    orchestrator._apply_cohort_warm_start(basins, "gfs", _dt(t_next))

    record = basins[0]
    assert state_manager.exact_queries[0]["cycle_id"] == "gfs_2026050100"
    assert state_manager.exact_queries[0]["lead_hours"] == 6
    assert record["init_state_id"] == selected_f006.state_id
    assert record["init_state_uri"] == selected_f006.state_uri
    assert record["init_state_lineage"]["cycle_id"] == "gfs_2026050100"
    assert record["init_state_lineage"]["lead_hours"] == 6


@pytest.mark.parametrize(
    ("state_cycle_id", "state_lead_hours"),
    [
        ("gfs_2026043018", 12),
        ("gfs_2026043018", 6),
    ],
)
def test_strict_cycle_prefilled_required_f006_rejects_stale_or_wrong_cycle_same_valid_time(
    tmp_path: Path,
    state_cycle_id: str,
    state_lead_hours: int,
) -> None:
    t_next = "2026-05-01T06:00:00Z"
    state = StateSnapshot(
        state_id=f"state_demo_model_2026050106_{state_cycle_id}_f{state_lead_hours:03d}",
        model_id="demo_model",
        run_id=f"fcst_{state_cycle_id}_demo_model",
        valid_time=_dt(t_next),
        state_uri=f"states/gfs/demo_model/2026050106/{state_cycle_id}/f{state_lead_hours:03d}/state.cfg.ic",
        checksum="csum-wrong-lineage",
        usable_flag=True,
        source_id="gfs",
        cycle_id=state_cycle_id,
        lead_hours=state_lead_hours,
        model_package_version="models/demo_model/package/",
        model_package_checksum="package-sha",
    )
    repository = FakeOrchestratorRepository()
    client = FakeSlurmClient()
    object_root = tmp_path / "object-store"
    orchestrator = ForecastOrchestrator(
        config=OrchestratorConfig(
            workspace_root=tmp_path / "workspace",
            object_store_root=object_root,
            object_store_prefix="s3://nhms",
            poll_interval_seconds=0,
            job_timeout_seconds=120,  # #1613
            require_forecast_warm_start=True,
        ),
        repository=repository,
        state_manager=LineageAwareFakeStateManager([state]),
        slurm_client=client,
        object_store=LocalObjectStore(object_root, "s3://nhms"),
    )
    basin = {
        **_strict_basin(model_package_checksum="package-sha"),
        **_prefilled_state_fields(
            state,
            t_next,
            cycle_id="gfs_2026050100",
            lead_hours=6,
        ),
    }

    with pytest.raises(OrchestratorError) as exc_info:
        orchestrator.orchestrate_cycle("gfs", _dt(t_next), [basin])

    assert exc_info.value.error_code == WARM_START_LINEAGE_MISMATCH
    _assert_no_cycle_mutation(tmp_path, repository, client, run_id="fcst_gfs_2026050106_demo_model")


@pytest.mark.parametrize(
    ("state_checksum", "prefilled_checksum"),
    [
        ("sha256:package-sha", "package-sha"),
        ("package-sha", "sha256:package-sha"),
    ],
)
def test_strict_cycle_prefilled_package_checksum_alias_is_validated_and_preserved(
    tmp_path: Path,
    state_checksum: str,
    prefilled_checksum: str,
) -> None:
    t_next = "2026-05-01T12:00:00Z"
    prior_state = StateSnapshot(
        state_id="state_demo_model_2026050112",
        model_id="demo_model",
        run_id="fcst_gfs_2026050100_demo_model",
        valid_time=_dt(t_next),
        state_uri="states/gfs/demo_model/2026050112/state.cfg.ic",
        checksum="csum-next",
        usable_flag=True,
        source_id="gfs",
        cycle_id="gfs_2026050100",
        lead_hours=12,
        model_package_version="models/demo_model/package/",
        model_package_checksum=state_checksum,
    )
    orchestrator = _cohort_orchestrator(
        tmp_path,
        FakeStateManager([prior_state]),
        require_forecast_warm_start=True,
    )
    basin = {
        "model_id": "demo_model",
        "basin_id": "demo_model",
        "basin_version_id": "basin_v01",
        "river_network_version_id": "river_v01",
        "segment_count": 2,
        "model_package_uri": "models/demo_model/package/",
        "model_package_checksum": "package-sha",
        "source_id": "gfs",
        "init_state_id": prior_state.state_id,
        "init_state_uri": prior_state.state_uri,
        "init_state_checksum": prior_state.checksum,
        "init_state_valid_time": t_next,
        "init_state_lineage": {
            "source_id": "gfs",
            "cycle_id": "gfs_2026050100",
            "lead_hours": 12,
            "model_package_version": "models/demo_model/package/",
            "model_package_checksum": prefilled_checksum,
        },
    }
    basins = orchestrator._normalize_cycle_basins([basin], "gfs", _dt(t_next))

    orchestrator._apply_cohort_warm_start(basins, "gfs", _dt(t_next))

    assert basins[0]["init_state_id"] == prior_state.state_id
    assert basins[0]["init_state_lineage"]["model_package_checksum"] == state_checksum


def test_strict_cycle_prefilled_invalid_state_blocks_before_side_effects(tmp_path: Path) -> None:
    t_next = "2026-05-01T12:00:00Z"
    invalid_state = StateSnapshot(
        state_id="state_demo_model_2026050112",
        model_id="demo_model",
        run_id="fcst_gfs_2026050106_demo_model",
        valid_time=_dt(t_next),
        state_uri="states/gfs/demo_model/2026050112/state.cfg.ic",
        checksum="csum-next",
        usable_flag=True,
        source_id="gfs",
        cycle_id="gfs_2026050106",
        lead_hours=6,
        model_package_version="models/demo_model/package/",
    )
    repository = FakeOrchestratorRepository()
    client = FakeSlurmClient()
    object_root = tmp_path / "object-store"
    orchestrator = ForecastOrchestrator(
        config=OrchestratorConfig(
            workspace_root=tmp_path / "workspace",
            object_store_root=object_root,
            object_store_prefix="s3://nhms",
            poll_interval_seconds=0,
            job_timeout_seconds=120,  # #1613
            require_forecast_warm_start=True,
        ),
        repository=repository,
        state_manager=FakeStateManager([invalid_state]),
        slurm_client=client,
        object_store=LocalObjectStore(object_root, "s3://nhms"),
    )

    basin = {
        "model_id": "demo_model",
        "basin_id": "demo_model",
        "basin_version_id": "basin_v01",
        "river_network_version_id": "river_v01",
        "segment_count": 2,
        "model_package_uri": "models/demo_model/package/",
        "source_id": "gfs",
        **_prefilled_state_fields(
            invalid_state,
            t_next,
            cycle_id="gfs_2026050100",
            lead_hours=12,
        ),
    }

    with pytest.raises(OrchestratorError) as exc_info:
        orchestrator.orchestrate_cycle("gfs", _dt(t_next), [basin])

    assert exc_info.value.error_code == WARM_START_LINEAGE_MISMATCH
    _assert_no_cycle_mutation(tmp_path, repository, client)


def test_non_strict_cycle_preserves_prefilled_initial_state(tmp_path: Path) -> None:
    t_next = "2026-05-01T12:00:00Z"
    exact_state = StateSnapshot(
        state_id="state_selected_by_latest_usable",
        model_id="demo_model",
        run_id="fcst_gfs_2026050100_demo_model",
        valid_time=_dt(t_next),
        state_uri="states/gfs/demo_model/selected/state.cfg.ic",
        checksum="selected-csum",
        usable_flag=True,
        source_id="gfs",
        cycle_id="gfs_2026050100",
        lead_hours=12,
        model_package_version="models/demo_model/package/",
    )
    orchestrator = _cohort_orchestrator(tmp_path, FakeStateManager([exact_state]))
    basin = {
        "model_id": "demo_model",
        "basin_id": "demo_model",
        "basin_version_id": "basin_v01",
        "river_network_version_id": "river_v01",
        "segment_count": 2,
        "model_package_uri": "models/demo_model/package/",
        "source_id": "gfs",
        "init_state_id": "caller_state",
        "init_state_uri": "states/gfs/demo_model/caller/state.cfg.ic",
        "init_state_checksum": "caller-csum",
        "init_state_valid_time": t_next,
        "init_state_quality": "fresh",
        "init_state_lineage": {"source_id": "gfs", "lead_hours": 12},
    }
    basins = orchestrator._normalize_cycle_basins([basin], "gfs", _dt(t_next))

    orchestrator._apply_cohort_warm_start(basins, "gfs", _dt(t_next))

    record = basins[0]
    assert record["init_state_id"] == "caller_state"
    assert record["init_state_uri"] == "states/gfs/demo_model/caller/state.cfg.ic"
    assert record["init_state_checksum"] == "caller-csum"
    assert record["init_state_lineage"] == {"source_id": "gfs", "lead_hours": 12}


@pytest.mark.parametrize(
    ("mutation", "qc_failure", "expected_code"),
    [
        (lambda state: replace(state, usable_flag=False), False, "warm_start_successor_checkpoint_unusable"),
        (lambda state: state, True, "warm_start_successor_checkpoint_unusable"),
        (lambda state: replace(state, source_id="IFS"), False, "warm_start_lineage_mismatch"),
        (
            lambda state: replace(state, model_package_version="models/demo_model/old-package/"),
            False,
            "warm_start_lineage_mismatch",
        ),
        (lambda state: replace(state, model_package_checksum="old-package-sha"), False, "warm_start_lineage_mismatch"),
        (lambda state: replace(state, lead_hours=6), False, "warm_start_lineage_mismatch"),
    ],
)
def test_strict_cycle_invalid_successor_blocks_before_side_effects(
    tmp_path: Path,
    mutation: Any,
    qc_failure: bool,
    expected_code: str,
) -> None:
    t_next = "2026-05-01T12:00:00Z"
    base_state = StateSnapshot(
        state_id="state_demo_model_2026050112",
        model_id="demo_model",
        run_id="fcst_gfs_2026050100_demo_model",
        valid_time=_dt(t_next),
        state_uri="states/gfs/demo_model/2026050112/state.cfg.ic",
        checksum="csum-next",
        usable_flag=True,
        source_id="gfs",
        cycle_id="gfs_2026050100",
        lead_hours=12,
        model_package_version="models/demo_model/package/",
        model_package_checksum="package-sha",
    )
    state = mutation(base_state)
    qc_failures = {state.state_id} if qc_failure else set()
    repository = FakeOrchestratorRepository()
    client = FakeSlurmClient()
    object_root = tmp_path / "object-store"
    orchestrator = ForecastOrchestrator(
        config=OrchestratorConfig(
            workspace_root=tmp_path / "workspace",
            object_store_root=object_root,
            object_store_prefix="s3://nhms",
            poll_interval_seconds=0,
            job_timeout_seconds=120,  # #1613
            require_forecast_warm_start=True,
        ),
        repository=repository,
        state_manager=FakeStateManager([state], qc_failures=qc_failures),
        slurm_client=client,
        object_store=LocalObjectStore(object_root, "s3://nhms"),
    )
    basin = _strict_basin(package_checksum="package-sha")
    basin.update(
        _prefilled_state_fields(
            state,
            t_next,
            cycle_id="gfs_2026050100",
            lead_hours=12,
        )
    )

    with pytest.raises(OrchestratorError) as exc_info:
        orchestrator.orchestrate_cycle("gfs", _dt(t_next), [basin])

    assert exc_info.value.error_code == expected_code
    _assert_no_cycle_mutation(tmp_path, repository, client)


def test_strict_cycle_malformed_persisted_source_blocks_before_side_effects(tmp_path: Path) -> None:
    t_next = "2026-05-01T12:00:00Z"
    state = StateSnapshot(
        state_id="state_demo_model_2026050112",
        model_id="demo_model",
        run_id="fcst_gfs_2026050100_demo_model",
        valid_time=_dt(t_next),
        state_uri="states/gfs/demo_model/2026050112/state.cfg.ic",
        checksum="csum-next",
        usable_flag=True,
        source_id="UNKNOWN",
        cycle_id="gfs_2026050100",
        lead_hours=12,
        model_package_version="models/demo_model/package/",
        model_package_checksum="package-sha",
    )
    repository = FakeOrchestratorRepository()
    client = FakeSlurmClient()
    object_root = tmp_path / "object-store"
    orchestrator = ForecastOrchestrator(
        config=OrchestratorConfig(
            workspace_root=tmp_path / "workspace",
            object_store_root=object_root,
            object_store_prefix="s3://nhms",
            poll_interval_seconds=0,
            job_timeout_seconds=120,  # #1613
            require_forecast_warm_start=True,
        ),
        repository=repository,
        state_manager=FakeStateManager([state]),
        slurm_client=client,
        object_store=LocalObjectStore(object_root, "s3://nhms"),
    )
    basin = _strict_basin(package_checksum="package-sha")
    basin.update(_prefilled_state_fields(state, t_next))

    with pytest.raises(OrchestratorError) as exc_info:
        orchestrator.orchestrate_cycle("gfs", _dt(t_next), [basin])

    assert exc_info.value.error_code == WARM_START_LINEAGE_MISMATCH
    _assert_no_cycle_mutation(tmp_path, repository, client)


def test_strict_cycle_prefilled_uri_only_mismatch_blocks_before_side_effects(tmp_path: Path) -> None:
    t_next = "2026-05-01T12:00:00Z"
    state = StateSnapshot(
        state_id="state_demo_model_2026050112",
        model_id="demo_model",
        run_id="fcst_gfs_2026050100_demo_model",
        valid_time=_dt(t_next),
        state_uri="states/gfs/demo_model/2026050112/state.cfg.ic",
        checksum="csum-next",
        usable_flag=True,
        source_id="gfs",
        cycle_id="gfs_2026050100",
        lead_hours=12,
        model_package_version="models/demo_model/package/",
        model_package_checksum="package-sha",
    )
    repository = FakeOrchestratorRepository()
    client = FakeSlurmClient()
    object_root = tmp_path / "object-store"
    orchestrator = ForecastOrchestrator(
        config=OrchestratorConfig(
            workspace_root=tmp_path / "workspace",
            object_store_root=object_root,
            object_store_prefix="s3://nhms",
            poll_interval_seconds=0,
            job_timeout_seconds=120,  # #1613
            require_forecast_warm_start=True,
        ),
        repository=repository,
        state_manager=FakeStateManager([state]),
        slurm_client=client,
        object_store=LocalObjectStore(object_root, "s3://nhms"),
    )
    basin = {
        **_strict_basin(model_package_checksum="package-sha"),
        **_prefilled_state_fields(state, t_next),
        "init_state_uri": "states/gfs/demo_model/wrong/state.cfg.ic",
    }

    with pytest.raises(OrchestratorError) as exc_info:
        orchestrator.orchestrate_cycle("gfs", _dt(t_next), [basin])

    assert exc_info.value.error_code == WARM_START_LINEAGE_MISMATCH
    _assert_no_cycle_mutation(tmp_path, repository, client)


def test_strict_cycle_raw_package_checksum_alias_mismatch_blocks_before_side_effects(tmp_path: Path) -> None:
    t_next = "2026-05-01T12:00:00Z"
    state = StateSnapshot(
        state_id="state_demo_model_2026050112",
        model_id="demo_model",
        run_id="fcst_gfs_2026050100_demo_model",
        valid_time=_dt(t_next),
        state_uri="states/gfs/demo_model/2026050112/state.cfg.ic",
        checksum="csum-next",
        usable_flag=True,
        source_id="gfs",
        cycle_id="gfs_2026050100",
        lead_hours=12,
        model_package_version="models/demo_model/package/",
        model_package_checksum="old-package-sha",
    )
    repository = FakeOrchestratorRepository()
    client = FakeSlurmClient()
    object_root = tmp_path / "object-store"
    orchestrator = ForecastOrchestrator(
        config=OrchestratorConfig(
            workspace_root=tmp_path / "workspace",
            object_store_root=object_root,
            object_store_prefix="s3://nhms",
            poll_interval_seconds=0,
            job_timeout_seconds=120,  # #1613
            require_forecast_warm_start=True,
        ),
        repository=repository,
        state_manager=FakeStateManager([state]),
        slurm_client=client,
        object_store=LocalObjectStore(object_root, "s3://nhms"),
    )
    basin = _strict_basin(package_checksum="package-sha")

    with pytest.raises(OrchestratorError) as exc_info:
        orchestrator.orchestrate_cycle("gfs", _dt(t_next), [basin])

    assert exc_info.value.error_code == WARM_START_LINEAGE_MISMATCH
    _assert_no_cycle_mutation(tmp_path, repository, client)


def test_strict_cycle_missing_target_checksum_blocks_when_state_has_checksum(tmp_path: Path) -> None:
    t_next = "2026-05-01T12:00:00Z"
    state = StateSnapshot(
        state_id="state_demo_model_2026050112",
        model_id="demo_model",
        run_id="fcst_gfs_2026050100_demo_model",
        valid_time=_dt(t_next),
        state_uri="states/gfs/demo_model/2026050112/state.cfg.ic",
        checksum="csum-next",
        usable_flag=True,
        source_id="gfs",
        cycle_id="gfs_2026050100",
        lead_hours=12,
        model_package_version="models/demo_model/package/",
        model_package_checksum="package-sha",
    )
    repository = FakeOrchestratorRepository()
    client = FakeSlurmClient()
    object_root = tmp_path / "object-store"
    orchestrator = ForecastOrchestrator(
        config=OrchestratorConfig(
            workspace_root=tmp_path / "workspace",
            object_store_root=object_root,
            object_store_prefix="s3://nhms",
            poll_interval_seconds=0,
            job_timeout_seconds=120,  # #1613
            require_forecast_warm_start=True,
        ),
        repository=repository,
        state_manager=FakeStateManager([state]),
        slurm_client=client,
        object_store=LocalObjectStore(object_root, "s3://nhms"),
    )
    basin = _strict_basin()

    with pytest.raises(OrchestratorError) as exc_info:
        orchestrator.orchestrate_cycle("gfs", _dt(t_next), [basin])

    assert exc_info.value.error_code == WARM_START_LINEAGE_MISMATCH
    _assert_no_cycle_mutation(tmp_path, repository, client)


def test_strict_cycle_missing_target_and_state_checksum_blocks_before_side_effects(tmp_path: Path) -> None:
    t_next = "2026-05-01T12:00:00Z"
    state = StateSnapshot(
        state_id="state_demo_model_2026050112",
        model_id="demo_model",
        run_id="fcst_gfs_2026050100_demo_model",
        valid_time=_dt(t_next),
        state_uri="states/gfs/demo_model/2026050112/state.cfg.ic",
        checksum="csum-next",
        usable_flag=True,
        source_id="gfs",
        cycle_id="gfs_2026050100",
        lead_hours=12,
        model_package_version="models/demo_model/package/",
    )
    repository = FakeOrchestratorRepository()
    client = FakeSlurmClient()
    object_root = tmp_path / "object-store"
    orchestrator = ForecastOrchestrator(
        config=OrchestratorConfig(
            workspace_root=tmp_path / "workspace",
            object_store_root=object_root,
            object_store_prefix="s3://nhms",
            poll_interval_seconds=0,
            job_timeout_seconds=120,  # #1613
            require_forecast_warm_start=True,
        ),
        repository=repository,
        state_manager=FakeStateManager([state]),
        slurm_client=client,
        object_store=LocalObjectStore(object_root, "s3://nhms"),
    )
    basin = _strict_basin()

    with pytest.raises(OrchestratorError) as exc_info:
        orchestrator.orchestrate_cycle("gfs", _dt(t_next), [basin])

    assert exc_info.value.error_code == WARM_START_LINEAGE_MISMATCH
    _assert_no_cycle_mutation(tmp_path, repository, client)


@pytest.mark.parametrize(
    "prefilled_update",
    [
        {"init_state_valid_time": "not-a-time"},
        {"init_state_lineage": ["not", "a", "mapping"]},
        {"init_state_lineage": {}},
        {
            "init_state_lineage": {
                "source_id": "gfs",
                "cycle_id": "gfs_2026050100",
                "model_package_checksum": "package-sha",
            }
        },
        {"init_state_lineage": {"lead_hours": "twelve"}},
    ],
)
def test_strict_cycle_malformed_prefilled_metadata_blocks_before_side_effects(
    tmp_path: Path,
    prefilled_update: dict[str, Any],
) -> None:
    t_next = "2026-05-01T12:00:00Z"
    state = StateSnapshot(
        state_id="state_demo_model_2026050112",
        model_id="demo_model",
        run_id="fcst_gfs_2026050100_demo_model",
        valid_time=_dt(t_next),
        state_uri="states/gfs/demo_model/2026050112/state.cfg.ic",
        checksum="csum-next",
        usable_flag=True,
        source_id="gfs",
        cycle_id="gfs_2026050100",
        lead_hours=12,
        model_package_version="models/demo_model/package/",
        model_package_checksum="package-sha",
    )
    repository = FakeOrchestratorRepository()
    client = FakeSlurmClient()
    object_root = tmp_path / "object-store"
    orchestrator = ForecastOrchestrator(
        config=OrchestratorConfig(
            workspace_root=tmp_path / "workspace",
            object_store_root=object_root,
            object_store_prefix="s3://nhms",
            poll_interval_seconds=0,
            job_timeout_seconds=120,  # #1613
            require_forecast_warm_start=True,
        ),
        repository=repository,
        state_manager=FakeStateManager([state]),
        slurm_client=client,
        object_store=LocalObjectStore(object_root, "s3://nhms"),
    )
    basin = {
        **_strict_basin(model_package_checksum="package-sha"),
        "init_state_id": state.state_id,
        "init_state_uri": state.state_uri,
        "init_state_checksum": state.checksum,
        "init_state_valid_time": t_next,
        "init_state_lineage": {
            "source_id": "gfs",
            "cycle_id": "gfs_2026050100",
            "lead_hours": 12,
            "model_package_version": "models/demo_model/package/",
            "model_package_checksum": "package-sha",
        },
        **prefilled_update,
    }

    with pytest.raises(OrchestratorError) as exc_info:
        orchestrator.orchestrate_cycle("gfs", _dt(t_next), [basin])

    assert exc_info.value.error_code == WARM_START_LINEAGE_MISMATCH
    _assert_no_cycle_mutation(tmp_path, repository, client)


def test_strict_cycle_without_state_manager_blocks_before_side_effects(tmp_path: Path) -> None:
    """A strict warm-start cycle with no state manager is refused by ``orchestrate_cycle``.

    The cohort-level guard in ``chain_forecast_cycle.apply_cohort_warm_start`` raises
    before any basin is looked at; its details carry no ``model_id``, which is how it
    differs from the selector's own guard with the same code and message.
    """

    t_next = "2026-05-01T12:00:00Z"
    repository = FakeOrchestratorRepository()
    client = FakeSlurmClient()
    object_root = tmp_path / "object-store"
    orchestrator = ForecastOrchestrator(
        config=OrchestratorConfig(
            workspace_root=tmp_path / "workspace",
            object_store_root=object_root,
            object_store_prefix="s3://nhms",
            poll_interval_seconds=0,
            job_timeout_seconds=120,  # #1613
            require_forecast_warm_start=True,
        ),
        repository=repository,
        state_manager=None,
        slurm_client=client,
        object_store=LocalObjectStore(object_root, "s3://nhms"),
    )

    with pytest.raises(OrchestratorError) as exc_info:
        orchestrator.orchestrate_cycle("gfs", _dt(t_next), [_strict_basin(model_package_checksum="package-sha")])

    assert exc_info.value.error_code == WARM_START_SUCCESSOR_CHECKPOINT_MISSING
    assert exc_info.value.message == "Strict forecast warm-start requires a state manager."
    assert exc_info.value.details == {"source_id": "gfs", "cycle_time": t_next}
    _assert_no_cycle_mutation(tmp_path, repository, client)


def test_strict_cycle_without_exact_successor_checkpoint_blocks_before_side_effects(tmp_path: Path) -> None:
    """A strict cycle whose basin has no prefilled state and no exact successor is refused.

    The state manager holds only the previous cycle's snapshot (valid at 00Z, not at
    the 12Z init), and the basin carries no ``state_evidence``, so neither the
    packaged-IC nor the cold-seed branch applies: the strict selector's
    exact-checkpoint lookup comes back empty and raises.
    """

    t_next = "2026-05-01T12:00:00Z"
    earlier_state = StateSnapshot(
        state_id="state_demo_model_2026050100",
        model_id="demo_model",
        run_id="fcst_gfs_2026043012_demo_model",
        valid_time=_dt("2026-05-01T00:00:00Z"),
        state_uri="states/gfs/demo_model/2026050100/state.cfg.ic",
        checksum="csum-earlier",
        usable_flag=True,
        source_id="gfs",
        cycle_id="gfs_2026043012",
        lead_hours=12,
        model_package_version="models/demo_model/package/",
        model_package_checksum="package-sha",
    )
    repository = FakeOrchestratorRepository()
    client = FakeSlurmClient()
    object_root = tmp_path / "object-store"
    orchestrator = ForecastOrchestrator(
        config=OrchestratorConfig(
            workspace_root=tmp_path / "workspace",
            object_store_root=object_root,
            object_store_prefix="s3://nhms",
            poll_interval_seconds=0,
            job_timeout_seconds=120,  # #1613
            require_forecast_warm_start=True,
        ),
        repository=repository,
        state_manager=FakeStateManager([earlier_state]),
        slurm_client=client,
        object_store=LocalObjectStore(object_root, "s3://nhms"),
    )
    basin = _strict_basin(model_package_checksum="package-sha")
    assert "state_evidence" not in basin

    with pytest.raises(OrchestratorError) as exc_info:
        orchestrator.orchestrate_cycle("gfs", _dt(t_next), [basin])

    assert exc_info.value.error_code == WARM_START_SUCCESSOR_CHECKPOINT_MISSING
    assert exc_info.value.message == "Exact successor checkpoint is required for strict forecast warm-start."
    assert exc_info.value.details["model_id"] == "demo_model"
    assert exc_info.value.details["cycle_time"] == t_next
    _assert_no_cycle_mutation(tmp_path, repository, client)


def _strict_basin(
    *,
    package_checksum: str | None = None,
    model_package_checksum: str | None = None,
) -> dict[str, Any]:
    basin = {
        "model_id": "demo_model",
        "basin_id": "demo_model",
        "basin_version_id": "basin_v01",
        "river_network_version_id": "river_v01",
        "segment_count": 2,
        "model_package_uri": "models/demo_model/package/",
        "source_id": "gfs",
    }
    if package_checksum is not None:
        basin["package_checksum"] = package_checksum
    if model_package_checksum is not None:
        basin["model_package_checksum"] = model_package_checksum
    return basin


def _prefilled_state_fields(
    state: StateSnapshot,
    valid_time: str,
    *,
    source_id: str = "gfs",
    cycle_id: str | None = None,
    lead_hours: int | None = None,
    model_package_version: str | None = "models/demo_model/package/",
    model_package_checksum: str = "package-sha",
) -> dict[str, Any]:
    lineage = {
        "source_id": source_id,
        "cycle_id": cycle_id if cycle_id is not None else state.cycle_id,
        "lead_hours": lead_hours if lead_hours is not None else state.lead_hours,
        "model_package_version": model_package_version,
        "model_package_checksum": model_package_checksum,
    }
    return {
        "init_state_id": state.state_id,
        "init_state_uri": state.state_uri,
        "init_state_checksum": state.checksum,
        "init_state_valid_time": valid_time,
        "init_state_lineage": lineage,
    }


def _assert_no_cycle_mutation(
    tmp_path: Path,
    repository: FakeOrchestratorRepository,
    client: FakeSlurmClient,
    *,
    run_id: str = "fcst_gfs_2026050112_demo_model",
) -> None:
    assert repository.active_pipeline_checks == []
    assert repository.ensured_cycles == []
    assert repository.created_runs == []
    assert repository.hydro_statuses == []
    assert repository.cycle_statuses == []
    assert client.submissions == []
    assert not (tmp_path / "workspace" / "runs").exists()
    assert not (tmp_path / "object-store" / "runs" / run_id / "input" / "manifest.json").exists()


def test_budget_blocked_strict_warm_start_decision_is_outside_both_force_whitelists() -> None:
    """tasks 2.8 -- the demoted decision must not inherit forced resubmission.

    Both whitelists match the ``state_evidence["decision"]`` string literally, so
    the new blocked decision drops out of them by construction. Pin the member
    sets so a later "just add it to the list" edit is a red test, not a silent
    duplicate submission.
    """

    from types import SimpleNamespace

    from services.orchestrator import chain_runtime_utils
    from services.orchestrator.chain_forecast_orchestrator_cycle import (
        _FORCE_TERMINAL_RESUBMIT_DECISIONS,
        _terminal_stage_needs_forced_resubmit,
    )

    assert _FORCE_TERMINAL_RESUBMIT_DECISIONS == {
        "retry_repair_missing_forcing",
        "retry_missing_forecast_output",
        "retry_strict_warm_start_terminal_init_state_mismatch",
        "retry_strict_warm_start_terminal_run_manifest_missing",
        "retry_strict_warm_start_retry_run_manifest_mismatch",
        "retry_terminal_run_manifest_missing",
        # #1157: the §8.7 quarantine rerun joined both whitelists.
        "retry_journal_predecessor_identity_mismatch",
    }

    def basin(decision: str) -> dict[str, Any]:
        return {
            "model_id": "demo_model",
            "basin_id": "demo_basin",
            "candidate_id": "GFS:2026-05-01T12:00:00Z:demo_model:forecast_gfs_deterministic",
            "orchestration_run_id": "cycle_gfs_2026050112",
            "state_evidence": {
                "decision": decision,
                "restart_stage": "forecast",
                "restart_from_stage": "forecast",
            },
        }

    retry_decision = "retry_strict_warm_start_terminal_init_state_mismatch"
    blocked_decision = "blocked_strict_warm_start_init_state_mismatch"

    assert chain_runtime_utils._replacement_retry_scoped_cycle_execution([basin(retry_decision)]) is True
    assert chain_runtime_utils._replacement_retry_scoped_cycle_execution([basin(blocked_decision)]) is False

    terminal_job = {
        "job_id": "job_cycle_gfs_2026050112_forecast",
        "status": "succeeded",
        "stage": "forecast",
        "job_type": "run_shud_forecast_array",
    }
    assert (
        _terminal_stage_needs_forced_resubmit(
            SimpleNamespace(active_basins=[basin(retry_decision)], restart_stage="forecast"),
            terminal_job,
        )
        is True
    )
    assert (
        _terminal_stage_needs_forced_resubmit(
            SimpleNamespace(active_basins=[basin(blocked_decision)], restart_stage="forecast"),
            terminal_job,
        )
        is False
    )


def _quarantine_whitelist_basin(decision: str) -> dict[str, Any]:
    return {
        "model_id": "demo_model",
        "basin_id": "demo_basin",
        "candidate_id": "GFS:2026-05-01T12:00:00Z:demo_model:forecast_gfs_deterministic",
        "orchestration_run_id": "cycle_gfs_2026050112",
        "state_evidence": {
            "decision": decision,
            "restart_stage": "forecast",
            "restart_from_stage": "forecast",
        },
    }


def test_quarantine_rerun_decision_forces_resubmission_on_both_whitelists() -> None:
    """E5 (#1157): the quarantine rerun is a real replacement, its block is not.

    Both whitelists match ``state_evidence["decision"]`` literally.  Without
    membership the second quarantine of a cycle whose forecast job already
    SUCCEEDED degrades to an idle resume that re-adopts the very run carrying
    the stale lineage.  The breaker's blocked decision must stay outside both,
    or the fail-stop would be revived into a submission on the next pass.
    """
    from types import SimpleNamespace

    from services.orchestrator import chain_runtime_utils
    from services.orchestrator.chain_forecast_orchestrator_cycle import (
        _FORCE_TERMINAL_RESUBMIT_DECISIONS,
        _terminal_stage_needs_forced_resubmit,
    )

    retry_decision = "retry_journal_predecessor_identity_mismatch"
    blocked_decision = "blocked_journal_predecessor_identity_quarantine"
    terminal_job = {
        "job_id": "job_cycle_gfs_2026050112_forecast",
        "status": "succeeded",
        "stage": "forecast",
        "job_type": "run_shud_forecast_array",
    }

    def needs_forced_resubmit(decision: str) -> bool:
        return _terminal_stage_needs_forced_resubmit(
            SimpleNamespace(
                active_basins=[_quarantine_whitelist_basin(decision)],
                restart_stage="forecast",
            ),
            terminal_job,
        )

    assert retry_decision in _FORCE_TERMINAL_RESUBMIT_DECISIONS
    assert blocked_decision not in _FORCE_TERMINAL_RESUBMIT_DECISIONS
    assert needs_forced_resubmit(retry_decision) is True
    assert needs_forced_resubmit(blocked_decision) is False

    # Sibling copy (``chain_runtime_utils.force_replacement_decisions``) is
    # function-local, so it is pinned through its seam.
    assert (
        chain_runtime_utils._replacement_retry_scoped_cycle_execution(
            [_quarantine_whitelist_basin(retry_decision)]
        )
        is True
    )
    assert (
        chain_runtime_utils._replacement_retry_scoped_cycle_execution(
            [_quarantine_whitelist_basin(blocked_decision)]
        )
        is False
    )
    # "Must preserve": the two copies keep their existing difference —
    # ``retry_repair_missing_forcing`` belongs to the first one only.
    assert "retry_repair_missing_forcing" in _FORCE_TERMINAL_RESUBMIT_DECISIONS
    assert (
        chain_runtime_utils._replacement_retry_scoped_cycle_execution(
            [_quarantine_whitelist_basin("retry_repair_missing_forcing")]
        )
        is False
    )


@pytest.mark.parametrize("quarantined", [True, False])
def test_second_quarantine_submits_a_replacement_instead_of_resuming(
    tmp_path: Path,
    quarantined: bool,
) -> None:
    """E5 integration: the succeeded forecast job is replaced, not re-adopted.

    The journal already holds a SUCCEEDED forecast job for this cycle — the
    first quarantine rerun's own run, which re-recorded the stale lineage.
    Under the quarantine decision the orchestrator must submit a replacement
    with a NEW run identity; under a non-whitelisted decision the same fixture
    resumes that succeeded job and submits nothing (the pre-change behaviour
    the whitelist membership fixes).
    """
    from tests.test_orchestration_chain import (
        FakeCycleRepository,
        FakeCycleSlurmClient,
        _basins,
        _orchestrator,
    )

    run_id = "cycle_gfs_2026050100_forecast_model_0"
    base_job_id = f"job_{run_id}_forecast"
    repository = FakeCycleRepository()
    repository.jobs[base_job_id] = {
        "job_id": base_job_id,
        "run_id": run_id,
        "cycle_id": "gfs_2026050100",
        "job_type": "run_shud_forecast_array",
        "model_id": "model_0",
        "stage": "forecast",
        "status": "succeeded",
        "slurm_job_id": "7001",
        "idempotency_key": f"{run_id}:forecast",
        "retry_count": 0,
        "submitted_at": "2026-05-01T00:00:00Z",
        "finished_at": "2026-05-01T00:30:00Z",
        # Already advertised, so the resume leg does not re-publish logs for a
        # Slurm job this fake client never ran.
        "log_uri": f"s3://nhms/runs/{run_id}/logs/forecast.log",
    }
    client = FakeCycleSlurmClient()
    orchestrator = _orchestrator(tmp_path, repository, client)
    basins = _basins(1)
    basins[0]["orchestration_run_id"] = run_id
    basins[0]["restart_stage"] = "forecast"
    basins[0]["state_evidence"] = {
        "decision": (
            "retry_journal_predecessor_identity_mismatch" if quarantined else "skip_terminal"
        ),
        "restart_stage": "forecast",
        "restart_from_stage": "forecast",
    }

    orchestrator.orchestrate_cycle("gfs", "2026050100", basins)

    forecast_submissions = [
        submission for submission in client.submissions if submission.get("stage") == "forecast"
    ]
    replacement_job_id = f"{base_job_id}_retry_1"
    if quarantined:
        assert len(forecast_submissions) == 1
        assert replacement_job_id in repository.jobs
        assert repository.jobs[replacement_job_id]["idempotency_key"] == (
            f"{run_id}:forecast:retry_1"
        )
        # The replacement is a NEW run identity; the stale row is left intact.
        assert repository.jobs[base_job_id]["status"] == "succeeded"
        assert repository.jobs[base_job_id]["slurm_job_id"] == "7001"
    else:
        # No whitelist match: the succeeded row is resumed in place (and then
        # judged on its own durable output) instead of being replaced.
        assert forecast_submissions == []
        assert replacement_job_id not in repository.jobs


# ---------------------------------------------------------------------------
# §8.7 quarantine rerun convergence (#1157 D2): the env=false exact lookup
# PREFERS the expected predecessor lineage, and falls back byte-identically
# when that preference yields no usable snapshot.
#
# Cadence `0,6,12` for cycle T=2026-05-21T12:00Z: the expected predecessor is
# T-6h, so the expected token ends `_gfs_2026052106_f006` while the stale one
# ends `_gfs_2026052100_f012`.  The stale id sorts STRICTLY BEFORE the expected
# one under plain string ordering, so the file index's `min(state_id)` tie-break
# picks the WRONG entry — an unimplemented preference cannot pass by luck.
# ---------------------------------------------------------------------------

_QUARANTINE_CYCLE_TIME = "2026-05-21T12:00:00Z"
_QUARANTINE_MODEL_ID = "demo_model"
_QUARANTINE_PACKAGE_URI = "s3://nhms/models/demo_model/package/"
_QUARANTINE_REQUIRED_LEAD_HOURS = 6


def _quarantine_state_id(*, lead_hours: int) -> str:
    """Compose the token the write side would produce for this lineage."""
    from packages.common.contracts.time_normalization import cycle_id_for
    from packages.common.state_manager import state_snapshot_id

    valid_time = _dt(_QUARANTINE_CYCLE_TIME)
    return state_snapshot_id(
        _QUARANTINE_MODEL_ID,
        valid_time,
        source_id="gfs",
        cycle_id=cycle_id_for("gfs", valid_time - timedelta(hours=lead_hours)),
        lead_hours=lead_hours,
    )


def _quarantine_state_index_orchestrator(
    tmp_path: Path,
    *,
    entries: list[tuple[int, bool]],
    drifted_package_lead_hours: int | None = None,
) -> ForecastOrchestrator:
    """Orchestrator over a REAL file state index holding one entry per lineage.

    ``entries`` is ``(lead_hours, usable_flag)`` per index row, all at valid
    time T.  The real repository is what makes the ``min(state_id)`` tie-break
    (and the absent earlier-valid-time fallback) genuine rather than mocked.

    ``drifted_package_lead_hours`` records that entry under a DIFFERENT model
    package version, which is what a registry upgrade leaves behind: the entry
    is perfectly usable at the provider, and ``_validate_state_lineage`` in the
    caller's loop then rejects it.
    """
    from packages.common.contracts.time_normalization import cycle_id_for
    from packages.common.state_manager import (
        FileStateSnapshotIndexRepository,
        StateManager,
        StateSnapshot,
    )

    valid_time = _dt(_QUARANTINE_CYCLE_TIME)
    state_object_root = tmp_path / "state-object-store"
    store = LocalObjectStore(state_object_root, "s3://nhms-state")
    repository = FileStateSnapshotIndexRepository(
        str(tmp_path / "state-index.json"),
        object_store_root=state_object_root,
        object_store_prefix="s3://nhms-state",
        published_artifact_root=state_object_root,
        create_missing=True,
    )
    for lead_hours, usable_flag in entries:
        producer_cycle_time = valid_time - timedelta(hours=lead_hours)
        content = f"state-f{lead_hours:03d}\n".encode()
        state_uri = store.write_bytes_atomic(
            f"states/gfs/{_QUARANTINE_MODEL_ID}/f{lead_hours:03d}/state.cfg.ic",
            content,
        )
        repository.upsert_state_snapshot(
            StateSnapshot(
                state_id=_quarantine_state_id(lead_hours=lead_hours),
                model_id=_QUARANTINE_MODEL_ID,
                run_id=f"fcst_gfs_{lead_hours:03d}_{_QUARANTINE_MODEL_ID}",
                valid_time=valid_time,
                state_uri=state_uri,
                checksum=f"sha256:{sha256_bytes(content)}",
                usable_flag=usable_flag,
                source_id="gfs",
                cycle_id=cycle_id_for("gfs", producer_cycle_time),
                lead_hours=lead_hours,
                model_package_version=(
                    f"{_QUARANTINE_PACKAGE_URI}v-previous/"
                    if lead_hours == drifted_package_lead_hours
                    else _QUARANTINE_PACKAGE_URI
                ),
            )
        )

    object_root = tmp_path / "object-store"
    return ForecastOrchestrator(
        config=OrchestratorConfig(
            workspace_root=tmp_path / "workspace",
            object_store_root=object_root,
            object_store_prefix="s3://nhms",
            poll_interval_seconds=0,
            job_timeout_seconds=120,  # #1613
            require_forecast_warm_start=False,
        ),
        repository=FakeOrchestratorRepository(),
        state_manager=StateManager(
            repository=repository,
            object_store=LocalObjectStore(state_object_root, "s3://nhms-state"),
        ),
        slurm_client=FakeSlurmClient(),
        object_store=LocalObjectStore(object_root, "s3://nhms"),
    )


def _quarantine_basin(*, quarantined: bool) -> dict[str, Any]:
    basin: dict[str, Any] = {
        "model_id": _QUARANTINE_MODEL_ID,
        "basin_id": _QUARANTINE_MODEL_ID,
        "basin_version_id": "basin_v01",
        "river_network_version_id": "river_v01",
        "segment_count": 2,
        "model_package_uri": _QUARANTINE_PACKAGE_URI,
        "source_id": "gfs",
    }
    if quarantined:
        basin["state_evidence"] = {
            "decision": "retry_journal_predecessor_identity_mismatch",
            "reason": "journal_predecessor_identity_mismatch",
            "restart_stage": "forecast",
            "journal_predecessor_identity": {
                "recorded_init_state_id": _quarantine_state_id(lead_hours=12),
                "expected_init_state_id": _quarantine_state_id(
                    lead_hours=_QUARANTINE_REQUIRED_LEAD_HOURS
                ),
                "required_lead_hours": _QUARANTINE_REQUIRED_LEAD_HOURS,
                "quarantined_skip_reason": "terminal_hydro_success",
            },
        }
    return basin


def _quarantine_selected_basin(
    orchestrator: ForecastOrchestrator,
    *,
    quarantined: bool,
) -> dict[str, Any]:
    cycle_time = _dt(_QUARANTINE_CYCLE_TIME)
    basins = orchestrator._normalize_cycle_basins(
        [_quarantine_basin(quarantined=quarantined)], "gfs", cycle_time
    )
    orchestrator._apply_cohort_warm_start(basins, "gfs", cycle_time)
    return basins[0]


def _quarantine_selected_state_id(
    orchestrator: ForecastOrchestrator,
    *,
    quarantined: bool,
) -> str | None:
    return _quarantine_selected_basin(orchestrator, quarantined=quarantined).get("init_state_id")


def test_quarantine_rerun_converges_on_the_expected_lineage_entry(tmp_path: Path) -> None:
    """E1: one rerun converges when the expected-lineage entry exists.

    The stale entry sorts first, so the unfiltered lookup that today's code
    performs still picks it — the control leg below pins exactly that.  Only
    the lineage preference reaches the expected entry, and the token it selects
    is the one the §8.7 filter computes as expected, so the next scoring pass
    makes no quarantine judgement.
    """
    from services.orchestrator import scheduler_generation as generation

    stale_state_id = _quarantine_state_id(lead_hours=12)
    expected_state_id = _quarantine_state_id(lead_hours=_QUARANTINE_REQUIRED_LEAD_HOURS)
    # Adversarial pin: `min(state_id)` alone would answer with the STALE entry.
    assert stale_state_id < expected_state_id
    orchestrator = _quarantine_state_index_orchestrator(
        tmp_path,
        entries=[(12, True), (_QUARANTINE_REQUIRED_LEAD_HOURS, True)],
    )

    assert _quarantine_selected_state_id(orchestrator, quarantined=True) == expected_state_id
    # Next scoring pass: the recorded token now matches, so no judgement.
    assert (
        generation.journal_init_state_lineage_matches_expected(
            expected_state_id,
            source_id="gfs",
            model_id=_QUARANTINE_MODEL_ID,
            candidate_valid_time=_dt(_QUARANTINE_CYCLE_TIME),
            required_lead_hours=_QUARANTINE_REQUIRED_LEAD_HOURS,
        )
        is True
    )


def test_non_quarantine_selection_ignores_the_expected_lineage(tmp_path: Path) -> None:
    """E1 control: a basin without quarantine evidence selects exactly as before.

    Same two-entry index; with no evidence no lineage arguments are passed and
    the file index's `min(state_id)` tie-break still answers with the stale
    entry — the byte-identical pre-change selection.
    """
    orchestrator = _quarantine_state_index_orchestrator(
        tmp_path,
        entries=[(12, True), (_QUARANTINE_REQUIRED_LEAD_HOURS, True)],
    )

    assert _quarantine_selected_state_id(orchestrator, quarantined=False) == (
        _quarantine_state_id(lead_hours=12)
    )


@pytest.mark.parametrize("leg", ["expected_entry_absent", "expected_entry_unusable"])
def test_quarantine_rerun_falls_back_instead_of_cold_starting(
    tmp_path: Path,
    leg: str,
) -> None:
    """E2: the lineage is a PREFERENCE, not a filter.

    When the preferred lookup yields no USABLE snapshot — the entry is missing,
    or present with ``usable_flag`` false — the rerun must repeat today's
    unfiltered selection and pick the same stale-lineage entry.  Hard-filtering
    would hand the rerun a zeroed cold start (the file index offers no
    earlier-valid-time fallback), which is physically worse than the wrong
    warm start; that non-convergent shape belongs to the breaker instead.
    """
    entries = (
        [(12, True)]
        if leg == "expected_entry_absent"
        else [(12, True), (_QUARANTINE_REQUIRED_LEAD_HOURS, False)]
    )
    orchestrator = _quarantine_state_index_orchestrator(tmp_path, entries=entries)

    selected_state_id = _quarantine_selected_state_id(orchestrator, quarantined=True)

    assert selected_state_id == _quarantine_state_id(lead_hours=12)
    # Same answer as a non-quarantine basin: the fallback is byte-identical.
    assert selected_state_id == _quarantine_selected_state_id(orchestrator, quarantined=False)


def test_quarantine_rerun_resets_the_preference_when_the_preferred_entry_is_rejected(
    tmp_path: Path,
) -> None:
    """E2 (R1 / Class A): a usable preferred entry rejected DOWNSTREAM must not cold-start.

    The provider's usability gate is not the last word — the caller's loop
    still runs ``_validate_state_lineage`` and the QC hook, and on rejection it
    advances the cursor past T, which makes the exact branch unreachable for
    the rest of the loop.  With no earlier-valid-time fallback in the file
    index that is a zeroed cold start, i.e. the preference silently behaving as
    a hard filter.  Here a registry upgrade left the expected-lineage entry on
    the previous package version — an ordinary event, not a corner case.

    The one-shot reset must therefore land on exactly what a non-quarantine
    basin selects from the same index.
    """
    orchestrator = _quarantine_state_index_orchestrator(
        tmp_path,
        entries=[(12, True), (_QUARANTINE_REQUIRED_LEAD_HOURS, True)],
        drifted_package_lead_hours=_QUARANTINE_REQUIRED_LEAD_HOURS,
    )

    quarantined = _quarantine_selected_basin(orchestrator, quarantined=True)
    control = _quarantine_selected_basin(orchestrator, quarantined=False)

    assert quarantined["init_state_id"] == _quarantine_state_id(lead_hours=12)
    assert quarantined["init_state_id"] == control["init_state_id"]
    assert quarantined["init_state_quality"] == control["init_state_quality"]
    assert quarantined["init_state_quality"] != "cold_start_no_state"
    # The reset is one-shot, so it cannot loop: the rejected preferred entry is
    # never re-offered and the selection terminates on the fallback.
    assert quarantined.get("init_state_rejection_code") is None


def _released_identity_blocked_master(
    *,
    job_id: str,
    run_id: str,
    idempotency_key: str,
) -> dict[str, Any]:
    """The row `identity_mismatch_released` leaves behind: terminal and unbound."""

    return {
        "job_id": job_id,
        "run_id": run_id,
        "cycle_id": "gfs_2026050100",
        "job_type": "run_shud_forecast_array",
        "model_id": "model_0",
        "stage": "forecast",
        "status": "reservation_lost",
        "slurm_job_id": None,
        "idempotency_key": idempotency_key,
        "submit_outcome": "submit_result_ambiguous",
        "reconciliation_source": "slurm_exact_comment",
        "reconciliation_decision": "identity_mismatch_released",
        "matched_slurm_job_id": None,
        "identity_blocked_streak": 3,
        "retry_count": 0,
        "submitted_at": "2026-05-01T00:00:00Z",
        "error_code": "SLURM_RESERVATION_LOST",
    }


@pytest.mark.parametrize("with_higher_attempt_retry_row", [True, False])
def test_released_reservation_reenters_only_through_a_higher_attempt_retry_row(
    tmp_path: Path,
    with_higher_attempt_retry_row: bool,
) -> None:
    """Runbook precondition oracle for manual re-entry after `identity_mismatch_released`.

    ``_terminal_stage_needs_manual_retry`` short-circuits on a released
    (``reservation_lost`` + unbound) master and answers with the reclaim shortcut,
    which is ``False`` for that decision. So raising the retry budget only re-opens
    the ladder when ``_stage_job_sort_key`` picks a DIFFERENT row for the stage:
    a higher-attempt ``*_forecast_retry_<N>`` row (the real ``2026072000`` geometry).
    In a flat geometry that holds only the released row, the chain resumes the
    terminal and submits nothing.
    """

    from tests.test_orchestration_chain import (
        FakeCycleRepository,
        FakeCycleSlurmClient,
        _basins,
        _orchestrator,
    )

    run_id = "cycle_gfs_2026050100_forecast_model_0"
    base_job_id = f"job_{run_id}_forecast"
    repository = FakeCycleRepository()
    repository.jobs[base_job_id] = _released_identity_blocked_master(
        job_id=base_job_id,
        run_id=run_id,
        idempotency_key=f"{run_id}:forecast",
    )
    if with_higher_attempt_retry_row:
        repository.jobs[f"{base_job_id}_retry_2"] = {
            "job_id": f"{base_job_id}_retry_2",
            "run_id": run_id,
            "cycle_id": "gfs_2026050100",
            "job_type": "run_shud_forecast_array",
            "model_id": "model_0",
            "stage": "forecast",
            "status": "failed",
            "slurm_job_id": "7002",
            "idempotency_key": f"{run_id}:forecast:retry_2",
            "retry_count": 2,
            "submitted_at": "2026-05-01T01:00:00Z",
            "finished_at": "2026-05-01T01:30:00Z",
            "error_code": "SLURM_JOB_TIMEOUT",
        }

    client = FakeCycleSlurmClient()
    orchestrator = _orchestrator(tmp_path, repository, client)
    basins = _basins(1)
    basins[0]["orchestration_run_id"] = run_id
    basins[0]["restart_stage"] = "forecast"
    basins[0]["state_evidence"] = {
        # The budget was raised above the recorded attempt, so the candidate ladder
        # emits the retry decision again instead of the blocked one.
        "decision": "retry_strict_warm_start_terminal_init_state_mismatch",
        "restart_stage": "forecast",
        "restart_from_stage": "forecast",
    }

    result = orchestrator.orchestrate_cycle("gfs", "2026050100", basins)

    forecast_submissions = [
        submission for submission in client.submissions if submission.get("stage") == "forecast"
    ]
    if with_higher_attempt_retry_row:
        retry_job_id = f"{base_job_id}_retry_3"
        assert result.status == "complete"
        assert retry_job_id in repository.jobs
        assert repository.jobs[retry_job_id]["idempotency_key"] == f"{run_id}:forecast:retry_3"
        assert repository.jobs[retry_job_id]["status"] == "succeeded"
        assert [stage.pipeline_job_id for stage in result.stages if stage.stage == "forecast"] == [
            retry_job_id
        ]
        assert len(forecast_submissions) == 1
    else:
        # Flat geometry: the released row itself represents the stage, the manual
        # retry evaluation short-circuits, and nothing is re-submitted.
        assert f"{base_job_id}_retry_1" not in repository.jobs
        assert forecast_submissions == []
        # The chain DID reach the forecast stage; it just resumed the released row.
        assert [(stage.stage, stage.pipeline_job_id, stage.status) for stage in result.stages] == [
            ("forecast", base_job_id, "reservation_lost")
        ]
        assert result.status == "failed"
    # Either way the released row itself is never revived under its spent key.
    assert repository.jobs[base_job_id]["status"] == "reservation_lost"
    assert repository.jobs[base_job_id]["reconciliation_decision"] == "identity_mismatch_released"


def test_cohort_reservation_records_each_models_warm_start_identity(tmp_path: Path) -> None:
    """#1183 task 1.3: the accepted-submit master row books the warm start it planned.

    Reservation is the only point on the cohort path that still sees the
    per-basin warm-start selection (``chain_forecast_orchestrator_cycle.py:
    509-527`` reads ``context.active_basins``); the reconcile-side terminal
    write has Slurm accounting only.  The 18 models each initialise from their
    OWN checkpoint, so the booked evidence is a per-``array_task_id`` map — a
    single scalar would misattribute 17 of 18 lineages.
    """

    from services.orchestrator.file_orchestration_journal import FileOrchestrationJournalRepository
    from tests.test_orchestration_chain import FakeCycleSlurmClient, _basins, _orchestrator

    cycle = "2026050100"
    basins = _basins(3)
    for index, basin in enumerate(basins):
        basin.update(
            {
                "run_id": f"fcst_gfs_{cycle}_model_{index}",
                "candidate_id": f"gfs:2026-05-01T00:00:00Z:model_{index}:forecast_gfs_deterministic",
                "orchestration_run_id": f"cycle_gfs_{cycle}_forecast_cohort_fixture",
                "restart_stage": "forecast",
                "state_evidence": {"restart_stage": "forecast"},
                "model_package_uri": f"s3://nhms/models/model_{index}.tar",
                "model_package_checksum": f"sha256:model-{index}",
                "init_state_id": f"state_gfs_model_{index}_2026050100_gfs_2026043012_f012",
                "init_state_uri": f"s3://nhms/states/gfs/model_{index}/2026050100/state.cfg.ic",
                "init_state_checksum": f"sha256:state-{index}",
                "init_state_valid_time": "2026-05-01T00:00:00Z",
            }
        )
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    orchestrator = _orchestrator(tmp_path, repository, FakeCycleSlurmClient())

    result = orchestrator.orchestrate_cycle("gfs", cycle, basins)

    assert result.status == "complete"
    reopened = FileOrchestrationJournalRepository(repository.root)
    master = next(
        row
        for row in reopened.query_pipeline_jobs_by_cycle("gfs_2026050100")
        if row.get("stage") == "forecast" and row.get("model_id") is None
    )
    assert master["init_state_identities"] == [
        {
            "array_task_id": index,
            "model_id": f"model_{index}",
            "init_state_id": f"state_gfs_model_{index}_2026050100_gfs_2026043012_f012",
            "init_state_checksum": f"sha256:state-{index}",
            # Object URIs are placeholder-sanitized on every public read.
            "init_state_uri": "[object-uri]",
            "init_state_valid_time": "2026-05-01T00:00:00Z",
        }
        for index in range(3)
    ]
    # Digest inputs are untouched, so the cohort identity still validates.
    assert len(master["cohort_digest"]) == 64
    assert [member["model_id"] for member in master["cohort_members"]] == [
        f"model_{index}" for index in range(3)
    ]


def test_cohort_reservation_stamps_quarantine_rerun_provenance(tmp_path: Path) -> None:
    """E11 (#1157): the master row books WHICH models this submission reruns under §8.7.

    The stamp is written at reservation — the only point that still sees each
    basin's scheduler decision — and read back by the breaker accessor, so the
    write and read sides are pinned as one round trip here rather than as two
    fixtures that could drift apart.  Without this leg both halves of the write
    side (the canonical list builder and the closed constructor's member) are
    mutable without a single unit test noticing.
    """

    from services.orchestrator.file_orchestration_journal import (
        FileOrchestrationJournalError,
        FileOrchestrationJournalRepository,
    )
    from tests.test_orchestration_chain import FakeCycleSlurmClient, _basins, _orchestrator

    cycle = "2026050100"
    cycle_time = _dt("2026-05-01T00:00:00Z")
    basins = _basins(3)
    quarantined_model_id = "model_1"
    for index, basin in enumerate(basins):
        state_evidence: dict[str, Any] = {"restart_stage": "forecast"}
        if f"model_{index}" == quarantined_model_id:
            state_evidence["decision"] = "retry_journal_predecessor_identity_mismatch"
        basin.update(
            {
                "run_id": f"fcst_gfs_{cycle}_model_{index}",
                "candidate_id": f"gfs:2026-05-01T00:00:00Z:model_{index}:forecast_gfs_deterministic",
                "orchestration_run_id": f"cycle_gfs_{cycle}_forecast_cohort_fixture",
                "restart_stage": "forecast",
                "state_evidence": state_evidence,
                "model_package_uri": f"s3://nhms/models/model_{index}.tar",
                "model_package_checksum": f"sha256:model-{index}",
                "init_state_id": f"state_gfs_model_{index}_2026050100_gfs_2026043012_f012",
                "init_state_uri": f"s3://nhms/states/gfs/model_{index}/2026050100/state.cfg.ic",
                "init_state_checksum": f"sha256:state-{index}",
                "init_state_valid_time": "2026-05-01T00:00:00Z",
            }
        )
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    orchestrator = _orchestrator(tmp_path, repository, FakeCycleSlurmClient())

    result = orchestrator.orchestrate_cycle("gfs", cycle, basins)

    assert result.status == "complete"
    reopened = FileOrchestrationJournalRepository(repository.root)
    master = next(
        row
        for row in reopened.query_pipeline_jobs_by_cycle("gfs_2026050100")
        if row.get("stage") == "forecast" and row.get("model_id") is None
    )
    # Only the quarantined basin's model is stamped: an unrelated resubmit of
    # the two others must never look like a failed convergence attempt.
    assert master["journal_predecessor_quarantine_rerun_model_ids"] == [quarantined_model_id]

    # The stamp is capture-once, like the identity map beside it: a divergent
    # value must be REJECTED, never merged away, or the breaker could be armed
    # retroactively on a submission that was never a quarantine rerun.
    durable = repository.get_pipeline_job(str(master["job_id"]))
    # Public reads hand back placeholder object URIs (top level and nested in
    # the identity map); replaying those into a write would trip the frozen
    # check on those fields first, so omit every field that carries one — an
    # absent field keeps its persisted value.
    replayed = {
        key: value
        for key, value in durable.items()
        if "[object-uri]" not in json.dumps(value) and "[uri]" not in json.dumps(value)
    }
    with pytest.raises(FileOrchestrationJournalError) as forged_error:
        repository.upsert_pipeline_job(
            {**replayed, "journal_predecessor_quarantine_rerun_model_ids": ["model_0"]}
        )
    assert forged_error.value.reason == "file_journal_evidence_invariant_invalid"
    assert forged_error.value.field == "journal_predecessor_quarantine_rerun_model_ids"
    assert repository.get_pipeline_job(str(master["job_id"])) == durable

    # write -> read round trip: the breaker accessor counts THIS submission for
    # the stamped model only.
    def _occurrences(model_id: str, init_state_id: str) -> int:
        return reopened.completed_pipeline_init_state_id_occurrences(
            source_id="gfs",
            cycle_time=cycle_time,
            model_id=model_id,
            init_state_id=init_state_id,
        )

    quarantined_token = f"state_gfs_{quarantined_model_id}_2026050100_gfs_2026043012_f012"
    assert _occurrences(quarantined_model_id, quarantined_token) == 1
    assert _occurrences("model_0", "state_gfs_model_0_2026050100_gfs_2026043012_f012") == 0
    # Stamped model, but the row's identity map books a DIFFERENT token for it:
    # the model and the token must BOTH match, or a stale-token count could be
    # satisfied by any other lineage the same submission recorded.
    assert _occurrences(quarantined_model_id, "state_gfs_model_0_2026050100_gfs_2026043012_f012") == 0


def test_cohort_reservation_stamps_budget_reentry_provenance_only_for_a_confirmed_budget_retry(
    tmp_path: Path,
) -> None:
    """r3-02: the master row books WHICH models this submission re-enters past a spent strict budget.

    Only a strict warm-start retry carrying a BUDGET ``operator_reentry_confirmation``
    block is stamped: an ordinary strict retry (no block) and a confirmed §8.7
    breaker re-entry (breaker block, quarantine decision) are not.  Pinned as a
    write -> read round trip through ``budget_reentry_count``.
    """

    from services.orchestrator.file_orchestration_journal import (
        FileOrchestrationJournalError,
        FileOrchestrationJournalRepository,
    )
    from tests.test_orchestration_chain import FakeCycleSlurmClient, _basins, _orchestrator

    cycle = "2026050100"
    cycle_time = _dt("2026-05-01T00:00:00Z")
    basins = _basins(3)

    def _confirmation(decision: str) -> dict[str, Any]:
        return {"request_id": "r", "operator": "ops", "reason": "why", "pin": 0, "decision": decision}

    state_evidences: list[dict[str, Any]] = [
        # model_0: an ordinary strict retry below the budget.
        {"decision": "retry_strict_warm_start_terminal_init_state_mismatch"},
        # model_1: the confirmed budget re-entry.
        {
            "decision": "retry_strict_warm_start_terminal_init_state_mismatch",
            "operator_reentry_confirmation": _confirmation("blocked_strict_warm_start_init_state_mismatch"),
        },
        # model_2: a confirmed breaker re-entry.
        {
            "decision": "retry_journal_predecessor_identity_mismatch",
            "operator_reentry_confirmation": _confirmation("blocked_journal_predecessor_identity_quarantine"),
        },
    ]
    for index, basin in enumerate(basins):
        basin.update(
            {
                "run_id": f"fcst_gfs_{cycle}_model_{index}",
                "candidate_id": f"gfs:2026-05-01T00:00:00Z:model_{index}:forecast_gfs_deterministic",
                "orchestration_run_id": f"cycle_gfs_{cycle}_forecast_cohort_fixture",
                "restart_stage": "forecast",
                "state_evidence": {"restart_stage": "forecast", **state_evidences[index]},
                "model_package_uri": f"s3://nhms/models/model_{index}.tar",
                "model_package_checksum": f"sha256:model-{index}",
                "init_state_id": f"state_gfs_model_{index}_2026050100_gfs_2026043012_f012",
                "init_state_uri": f"s3://nhms/states/gfs/model_{index}/2026050100/state.cfg.ic",
                "init_state_checksum": f"sha256:state-{index}",
                "init_state_valid_time": "2026-05-01T00:00:00Z",
            }
        )
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    orchestrator = _orchestrator(tmp_path, repository, FakeCycleSlurmClient())

    result = orchestrator.orchestrate_cycle("gfs", cycle, basins)

    assert result.status == "complete"
    reopened = FileOrchestrationJournalRepository(repository.root)
    master = next(
        row
        for row in reopened.query_pipeline_jobs_by_cycle("gfs_2026050100")
        if row.get("stage") == "forecast" and row.get("model_id") is None
    )
    assert master["strict_warm_start_budget_reentry_model_ids"] == ["model_1"]
    assert master["journal_predecessor_quarantine_rerun_model_ids"] == ["model_2"]

    # Capture-once: a divergent stamp is REJECTED, never merged away.
    durable = repository.get_pipeline_job(str(master["job_id"]))
    replayed = {
        key: value
        for key, value in durable.items()
        if "[object-uri]" not in json.dumps(value) and "[uri]" not in json.dumps(value)
    }
    with pytest.raises(FileOrchestrationJournalError) as forged_error:
        repository.upsert_pipeline_job({**replayed, "strict_warm_start_budget_reentry_model_ids": ["model_0"]})
    assert forged_error.value.reason == "file_journal_evidence_invariant_invalid"
    assert forged_error.value.field == "strict_warm_start_budget_reentry_model_ids"
    assert repository.get_pipeline_job(str(master["job_id"])) == durable

    counts = {
        f"model_{index}": reopened.budget_reentry_count(
            source_id="gfs", cycle_time=cycle_time, model_id=f"model_{index}"
        )
        for index in range(3)
    }
    assert counts == {"model_0": 0, "model_1": 1, "model_2": 0}


def _reentry_confirmation_block(decision: str) -> dict[str, Any]:
    return {"request_id": "r", "operator": "ops", "reason": "why", "pin": 0, "decision": decision}


def test_reentry_provenance_stamps_key_on_the_confirmation_block_not_the_decision_literal() -> None:
    """r1 c-03: the projections key on the surviving confirmation block, not the decision literal.

    Both confirmed re-entry legs restart at ``forecast`` and therefore pass the
    per-model forcing witness.  Every basin shape below that pairs a confirmation
    block with a REWRITTEN decision literal is defense-in-depth rather than a
    reachable state at this head (r2-01 / round-2 event-path audit):

    * ``retry_repair_missing_forcing`` -- the exact-cycle repair policy now
      REFUSES any candidate carrying a confirmation
      (``scheduler_candidates.py``, reason
      ``operator_reentry_confirmation_present``), so option B makes this shape
      unreachable.  It stays pinned because the projection must still handle it
      if the rewrite ever reappears.
    * ``retry_strict_warm_start_retry_run_manifest_mismatch`` -- the manifest
      upgrade early-returns for both confirmed arms (they set
      ``native_shud_resubmitted=True`` with ``restart_stage="forecast"``), so no
      confirmed retry reaches its rewrite either.

    What is NOT synthetic is the requirement itself: if a rewrite is ever
    reachable again, keying on the literal means the pin never moves and the same
    confirmation authorizes a second re-entry.
    """

    from services.orchestrator.accepted_submit_identity import (
        canonical_budget_reentry_model_ids,
        canonical_quarantine_rerun_model_ids,
    )

    budget_block = _reentry_confirmation_block("blocked_strict_warm_start_init_state_mismatch")
    breaker_block = _reentry_confirmation_block("blocked_journal_predecessor_identity_quarantine")

    def _basin(model_id: str, state_evidence: dict[str, Any]) -> dict[str, Any]:
        return {"model_id": model_id, "state_evidence": state_evidence}

    repaired_budget = _basin(
        "model_budget_repair",
        {"decision": "retry_repair_missing_forcing", "operator_reentry_confirmation": budget_block},
    )
    repaired_breaker = _basin(
        "model_breaker_repair",
        {"decision": "retry_repair_missing_forcing", "operator_reentry_confirmation": breaker_block},
    )
    assert canonical_budget_reentry_model_ids(basins=[repaired_budget]) == ("model_budget_repair",)
    assert canonical_quarantine_rerun_model_ids(basins=[repaired_budget]) == ()
    assert canonical_quarantine_rerun_model_ids(basins=[repaired_breaker]) == ("model_breaker_repair",)
    assert canonical_budget_reentry_model_ids(basins=[repaired_breaker]) == ()

    # The sibling rewrite class: ``_upgrade_retry_for_strict_warm_start_manifest``
    # would rewrite a confirmed retry to another whitelisted resubmit literal --
    # defense-in-depth, since its early return keeps both confirmed arms out (see
    # the docstring).
    upgraded = _basin(
        "model_upgraded",
        {
            "decision": "retry_strict_warm_start_retry_run_manifest_mismatch",
            "operator_reentry_confirmation": budget_block,
        },
    )
    assert canonical_budget_reentry_model_ids(basins=[upgraded]) == ("model_upgraded",)

    # No regression: an ORDINARY (unconfirmed) quarantine rerun still counts --
    # that is the §8.7 breaker count's own semantics.
    ordinary_quarantine = _basin(
        "model_quarantine", {"decision": "retry_journal_predecessor_identity_mismatch"}
    )
    assert canonical_quarantine_rerun_model_ids(basins=[ordinary_quarantine]) == ("model_quarantine",)
    assert canonical_budget_reentry_model_ids(basins=[ordinary_quarantine]) == ()

    # A basin with neither the literal nor a block stamps nothing, and an
    # unconfirmed strict retry below the budget stays unstamped.
    for inert in (
        _basin("model_plain", {"decision": "retry_missing_forecast_output"}),
        _basin("model_strict", {"decision": "retry_strict_warm_start_terminal_init_state_mismatch"}),
        _basin("model_no_evidence", {}),
    ):
        assert canonical_budget_reentry_model_ids(basins=[inert]) == ()
        assert canonical_quarantine_rerun_model_ids(basins=[inert]) == ()

    # One reservation, one stamp per model: a model reserved twice in the same
    # cohort is booked once, and the two lists never both claim a basin.
    assert canonical_budget_reentry_model_ids(basins=[repaired_budget, repaired_budget]) == (
        "model_budget_repair",
    )
    assert canonical_quarantine_rerun_model_ids(
        basins=[repaired_breaker, ordinary_quarantine, repaired_breaker]
    ) == ("model_breaker_repair", "model_quarantine")


def test_cold_seeded_cohort_basins_book_no_init_state_identity(tmp_path: Path) -> None:
    """Cold-seeded basins resolve no warm start, so nothing is booked for them.

    Absence stays absence: a cold-start basin must not be recorded with an
    empty-valued identity that a later reader could mistake for a claim.
    """

    from services.orchestrator.accepted_submit_identity import (
        canonical_forecast_cohort_init_state_identities,
    )

    identities = canonical_forecast_cohort_init_state_identities(
        basins=[
            {"task_id": 0, "model_id": "model_0", "init_state_id": None, "init_state_uri": None},
            {
                "task_id": 1,
                "model_id": "model_1",
                "init_state_id": "state_gfs_model_1_2026050100_gfs_2026043012_f012",
                "init_state_checksum": "sha256:state-1",
            },
        ]
    )

    assert identities == (
        {
            "array_task_id": 1,
            "model_id": "model_1",
            "init_state_id": "state_gfs_model_1_2026050100_gfs_2026043012_f012",
            "init_state_checksum": "sha256:state-1",
        },
    )


# ---------------------------------------------------------------------------
# #1164: packaged-IC bootstrap carrier — the scheduler decision must reach the
# runtime manifest under BOTH warm-start modes.  Strict must not hard-fail the
# cohort, non-strict must not degrade the basin to ``cold_start_no_state``.
# ---------------------------------------------------------------------------


PACKAGED_IC_SHA256 = "b" * 64


def _packaged_ic_bootstrap_basin(*, checksum: str | None = PACKAGED_IC_SHA256) -> dict[str, Any]:
    strict_layer: dict[str, Any] = {
        "mode": "db_free_packaged_ic_bootstrap",
        "ready": True,
        "status": "ready",
        "cold_start_reason": None,
    }
    if checksum is not None:
        strict_layer["packaged_ic_checksum"] = checksum
    return {
        "model_id": "new_model",
        "basin_id": "new_model",
        "basin_version_id": "basin_v01",
        "river_network_version_id": "river_v01",
        "segment_count": 2,
        "model_package_uri": "models/new_model/package/",
        "source_id": "gfs",
        "state_evidence": {
            "decision": "submit",
            "strict_warm_start": strict_layer,
        },
    }


@pytest.mark.parametrize("require_forecast_warm_start", [True, False], ids=["strict", "non_strict"])
def test_packaged_ic_bootstrap_reaches_runtime_manifest_in_both_modes(
    tmp_path: Path, require_forecast_warm_start: bool
) -> None:
    from services.orchestrator.chain import CycleOrchestrationContext

    cycle_time = _dt("2026-07-05T00:00:00Z")
    orchestrator = _cohort_orchestrator(
        tmp_path,
        FakeStateManager([]),
        require_forecast_warm_start=require_forecast_warm_start,
    )
    basins = orchestrator._normalize_cycle_basins(
        [_packaged_ic_bootstrap_basin()], "gfs", cycle_time
    )

    orchestrator._apply_cohort_warm_start(basins, "gfs", cycle_time)

    record = basins[0]
    assert record["packaged_ic_selected"] is True
    assert record["packaged_ic_checksum"] == PACKAGED_IC_SHA256
    # ``init_state_id`` stays absent: the cohort identity map must not book a
    # packaged bootstrap as a warm-start claim (#1183/#1184 semantics).
    assert record["init_state_id"] is None
    assert record["init_state_uri"] is None

    context = CycleOrchestrationContext(
        source_id="gfs",
        cycle_time=cycle_time,
        cycle_id="gfs_2026070500",
        run_id="cycle_run",
        all_basins=basins,
        active_basins=list(basins),
        restart_stage=None,
    )
    runtime_manifest = orchestrator._build_forecast_runtime_manifest(context, record)

    assert runtime_manifest["runtime"]["init_mode"] == 3
    assert runtime_manifest["initial_state"]["quality"] == "packaged_calibrated_state"
    assert runtime_manifest["initial_state"]["state_id"] is None
    assert runtime_manifest["initial_state"]["ic_file_uri"] is None
    assert runtime_manifest["initial_state"]["packaged_ic_checksum"] == PACKAGED_IC_SHA256
    # No exact-warm-start policy: there is no selected state to be exact about.
    assert "warm_start_policy" not in runtime_manifest["runtime"]


def test_packaged_ic_bootstrap_cohort_books_no_init_state_identity(tmp_path: Path) -> None:
    from services.orchestrator.accepted_submit_identity import (
        canonical_forecast_cohort_init_state_identities,
    )

    cycle_time = _dt("2026-07-05T00:00:00Z")
    orchestrator = _cohort_orchestrator(
        tmp_path, FakeStateManager([]), require_forecast_warm_start=True
    )
    basins = orchestrator._normalize_cycle_basins(
        [_packaged_ic_bootstrap_basin()], "gfs", cycle_time
    )
    orchestrator._apply_cohort_warm_start(basins, "gfs", cycle_time)

    assert canonical_forecast_cohort_init_state_identities(basins=basins) == ()


def test_packaged_ic_bootstrap_without_recorded_checksum_still_bootstraps(tmp_path: Path) -> None:
    """Legacy/degenerate form: the mode is present but no digest was recorded.

    The run must still take the packaged path (fail-closed verification then
    happens in the runtime against a non-empty parseable IC) rather than
    silently falling back to a zeroed cold start.
    """
    from services.orchestrator.chain import CycleOrchestrationContext

    cycle_time = _dt("2026-07-05T00:00:00Z")
    orchestrator = _cohort_orchestrator(
        tmp_path, FakeStateManager([]), require_forecast_warm_start=True
    )
    basins = orchestrator._normalize_cycle_basins(
        [_packaged_ic_bootstrap_basin(checksum=None)], "gfs", cycle_time
    )
    orchestrator._apply_cohort_warm_start(basins, "gfs", cycle_time)
    record = basins[0]
    context = CycleOrchestrationContext(
        source_id="gfs",
        cycle_time=cycle_time,
        cycle_id="gfs_2026070500",
        run_id="cycle_run",
        all_basins=basins,
        active_basins=list(basins),
        restart_stage=None,
    )

    runtime_manifest = orchestrator._build_forecast_runtime_manifest(context, record)

    assert runtime_manifest["runtime"]["init_mode"] == 3
    assert runtime_manifest["initial_state"]["quality"] == "packaged_calibrated_state"
    assert runtime_manifest["initial_state"]["packaged_ic_checksum"] is None


# ---------------------------------------------------------------------------
# #1325: publish-side admission gate (design D1/D3, anchors A1-A6).
#
# The gate admits a state publish only when the source output tree carries a
# solver-success witness (``state_checkpoints.json`` with a ``provenance``
# block naming THIS run) and every artifact the manifest names is present and
# checksum-matched.  Rejections lead with a typed ``STATE_SAVE_SOURCE_*``
# token and must not touch the snapshot / QC / index seam at all.
# ---------------------------------------------------------------------------


GATE_RUN_ID = "fcst_gfs_2026050100_demo_model"
GATE_CYCLE_TIME = "2026-05-01T00:00:00Z"
GATE_END_TIME = "2026-05-01T12:00:00Z"


class _RecordingStateManager:
    """StateManager double that records every publish-side call it receives."""

    def __init__(self, object_store: LocalObjectStore) -> None:
        self.object_store = object_store
        self.saved: list[dict[str, Any]] = []
        self.qc_runs: list[str] = []

    def save_state_snapshot(self, **kwargs: Any) -> Any:
        self.saved.append(kwargs)
        state_id = f"state_{len(self.saved):03d}"
        snapshot = SimpleNamespace(
            state_uri=f"states/{state_id}/state.cfg.ic",
            checksum=f"sha256:{state_id}",
            valid_time=kwargs["valid_time"],
            source_id=kwargs.get("source_id"),
            cycle_id=kwargs.get("cycle_id"),
            lead_hours=kwargs.get("lead_hours"),
            model_package_version=kwargs.get("model_package_version"),
            model_package_checksum=kwargs.get("model_package_checksum"),
            original_shud_filename=kwargs.get("original_shud_filename"),
        )
        return SimpleNamespace(state_id=state_id, status="created", snapshot=snapshot)

    def run_qc(self, state_id: str) -> bool:
        self.qc_runs.append(state_id)
        return True


def _gate_ic_text(valid_time: datetime, *, surface: str = "0.1") -> str:
    return f"2 1 {valid_time.timestamp() / 60.0:.6f}\n1 {surface}\n2 0.2\n1 0.0\n"


def _gate_provenance(run_id: str = GATE_RUN_ID, *, requested_hours: Any = ()) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "generated_at": "2026-05-01T12:00:03Z",
        "slurm_job_id": "4242",
        "array_task_id": 3,
        "requested_checkpoint_hours": list(requested_hours),
    }


def _write_gate_manifest(output_root: Path, payload: dict[str, Any]) -> Path:
    manifest_dir = output_root / "state_checkpoints"
    manifest_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = manifest_dir / "state_checkpoints.json"
    manifest_path.write_text(json.dumps(payload), encoding="utf-8")
    return manifest_path


def _write_gate_checkpoint(output_root: Path, lead_hours: int) -> dict[str, Any]:
    valid_time = _dt(GATE_CYCLE_TIME) + timedelta(hours=lead_hours)
    manifest_dir = output_root / "state_checkpoints"
    manifest_dir.mkdir(parents=True, exist_ok=True)
    name = f"demo.f{lead_hours:03d}.cfg.ic.update"
    content = _gate_ic_text(valid_time, surface=f"0.{lead_hours}")
    (manifest_dir / name).write_text(content, encoding="utf-8")
    return {
        "lead_hours": lead_hours,
        "valid_time": _format_time_for_test(valid_time),
        "relative_path": f"state_checkpoints/{name}",
        "checkpoint_filename": name,
        "checksum": sha256_bytes(content.encode("utf-8")),
    }


def _write_gate_final_ic(output_root: Path, *, name: str = "demo.cfg.ic.update") -> dict[str, Any]:
    output_root.mkdir(parents=True, exist_ok=True)
    content = _gate_ic_text(_dt(GATE_END_TIME))
    (output_root / name).write_text(content, encoding="utf-8")
    return {
        "relative_path": name,
        "original_shud_filename": name,
        "checksum": sha256_bytes(content.encode("utf-8")),
    }


def _gate_run_context(*, output_uri: str | None = None, run_id: str = GATE_RUN_ID) -> Any:
    from packages.common.state_cli import StateRunContext

    return StateRunContext(
        run_id=run_id,
        model_id="demo_model",
        end_time=_dt(GATE_END_TIME),
        output_uri=output_uri,
        source_id="GFS",
        cycle_time=_dt(GATE_CYCLE_TIME),
        model_package_version="s3://nhms/models/demo_model/package/",
        model_package_checksum="package-sha-1",
    )


def _gate_manager(tmp_path: Path) -> _RecordingStateManager:
    return _RecordingStateManager(LocalObjectStore(tmp_path / "object-store", "s3://nhms"))


def _gate_workspace_output(tmp_path: Path, run_id: str = GATE_RUN_ID) -> Path:
    output_root = tmp_path / "workspace" / "runs" / run_id / "output"
    output_root.mkdir(parents=True, exist_ok=True)
    return output_root


def _gate_object_output(tmp_path: Path, run_id: str = GATE_RUN_ID) -> Path:
    output_root = tmp_path / "object-store" / "runs" / run_id / "output"
    output_root.mkdir(parents=True, exist_ok=True)
    return output_root


def _gate_save(tmp_path: Path, manager: _RecordingStateManager, *, output_uri: str | None = None) -> dict[str, Any]:
    from packages.common.state_cli import save_state_for_run

    return save_state_for_run(
        GATE_RUN_ID,
        manager=manager,
        run_context=_gate_run_context(output_uri=output_uri),
        workspace_root=tmp_path / "workspace",
    )


def test_state_save_rejects_missing_output_root(tmp_path: Path) -> None:
    """A1 (AC-1): no output root anywhere is a typed reject, not a tree search."""

    from packages.common.state_manager import StateManagerError

    (tmp_path / "workspace").mkdir()
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager)

    assert str(exc_info.value).startswith("STATE_SAVE_SOURCE_OUTPUT_MISSING")
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_rejects_manifest_with_missing_declared_checkpoint(tmp_path: Path) -> None:
    """A2 (AC-2): declared N, present N-1 rejects instead of publishing the subset."""

    from packages.common.state_manager import StateManagerError

    output_root = _gate_workspace_output(tmp_path)
    f006 = _write_gate_checkpoint(output_root, 6)
    f012 = _write_gate_checkpoint(output_root, 12)
    (output_root / f012["relative_path"]).unlink()
    _write_gate_manifest(
        output_root,
        {"checkpoints": [f006, f012], "provenance": _gate_provenance(requested_hours=(6, 12))},
    )
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager)

    message = str(exc_info.value)
    assert message.startswith("STATE_SAVE_SOURCE_MANIFEST_INCOMPLETE")
    assert f012["relative_path"] in message
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_rejects_checkpoint_content_drift(tmp_path: Path) -> None:
    """A2b: a declared checkpoint whose bytes changed after capture rejects."""

    from packages.common.state_manager import StateManagerError

    output_root = _gate_workspace_output(tmp_path)
    f006 = _write_gate_checkpoint(output_root, 6)
    (output_root / f006["relative_path"]).write_text(
        _gate_ic_text(_dt(GATE_CYCLE_TIME) + timedelta(hours=6), surface="0.9"),
        encoding="utf-8",
    )
    _write_gate_manifest(
        output_root,
        {"checkpoints": [f006], "provenance": _gate_provenance(requested_hours=(6,))},
    )
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager)

    message = str(exc_info.value)
    assert message.startswith("STATE_SAVE_SOURCE_ARTIFACT_CHECKSUM_MISMATCH")
    assert f006["relative_path"] in message
    assert manager.saved == []
    assert manager.qc_runs == []


@pytest.mark.parametrize(
    "shape",
    [
        "not_a_dict",
        "missing_fields",
        "missing_checksum",
        "non_regular_target",
        "non_sequence",
        "unparseable_valid_time",
    ],
)
def test_state_save_rejects_malformed_manifest_checkpoint_entry(tmp_path: Path, shape: str) -> None:
    """A2c: every shape the loader silently drops is a gate violation.

    The declared set is the RAW ``checkpoints`` array, so an entry the parser
    would filter out (non-dict, missing fields, non-regular target) or a
    ``checkpoints`` value that is not a list can never shrink the published set
    behind the caller's back. ``unparseable_valid_time`` (PR review round-1) is
    the same class read from the other end: presence alone is not a usable
    declaration, and letting it through leaves the loader to crash with a bare
    ``ValueError`` instead of a typed reject.
    """

    from packages.common.state_manager import StateManagerError

    output_root = _gate_workspace_output(tmp_path)
    f006 = _write_gate_checkpoint(output_root, 6)
    f012 = _write_gate_checkpoint(output_root, 12)
    raw_checkpoints: Any
    if shape == "not_a_dict":
        raw_checkpoints = [f006, "state_checkpoints/demo.f012.cfg.ic.update"]
    elif shape == "missing_fields":
        raw_checkpoints = [f006, {"checkpoint_filename": "demo.f012.cfg.ic.update", "checksum": "a" * 64}]
    elif shape == "missing_checksum":
        raw_checkpoints = [f006, {key: value for key, value in f012.items() if key != "checksum"}]
    elif shape == "non_regular_target":
        (output_root / f012["relative_path"]).unlink()
        (output_root / f012["relative_path"]).mkdir()
        raw_checkpoints = [f006, f012]
    elif shape == "unparseable_valid_time":
        raw_checkpoints = [f006, {**f012, "valid_time": "2026-05-01 lunchtime"}]
    else:
        raw_checkpoints = {}
    _write_gate_manifest(
        output_root,
        {"checkpoints": raw_checkpoints, "provenance": _gate_provenance(requested_hours=(6, 12))},
    )
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager)

    message = str(exc_info.value)
    assert message.startswith("STATE_SAVE_SOURCE_MANIFEST_INCOMPLETE")
    assert ("checkpoints" if shape == "non_sequence" else "entry 1") in message
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_rejects_failed_attempt_residue_without_manifest(tmp_path: Path) -> None:
    """A3 (AC-3): a killed attempt leaves ICs but no witness -> no publish."""

    from packages.common.state_manager import StateManagerError

    output_root = _gate_workspace_output(tmp_path)
    (output_root / "demo.cfg.ic").write_text(_gate_ic_text(_dt("2026-05-01T04:00:00Z")), encoding="utf-8")
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager)

    assert str(exc_info.value).startswith("STATE_SAVE_SOURCE_MANIFEST_MISSING")
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_rejects_manifest_without_provenance(tmp_path: Path) -> None:
    """A4 (AC-6): a legacy (pre-upgrade) manifest cannot prove its origin."""

    from packages.common.state_manager import StateManagerError

    output_root = _gate_workspace_output(tmp_path)
    f006 = _write_gate_checkpoint(output_root, 6)
    _write_gate_manifest(output_root, {"checkpoints": [f006]})
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager)

    assert str(exc_info.value).startswith("STATE_SAVE_SOURCE_PROVENANCE_MISSING")
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_rejects_foreign_provenance_run_id(tmp_path: Path) -> None:
    """A4b: another run's witnessed tree is never published under this identity."""

    from packages.common.state_manager import StateManagerError

    output_root = _gate_workspace_output(tmp_path)
    f006 = _write_gate_checkpoint(output_root, 6)
    _write_gate_manifest(
        output_root,
        {
            "checkpoints": [f006],
            "provenance": _gate_provenance("fcst_gfs_2026043012_demo_model", requested_hours=(6,)),
        },
    )
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager)

    message = str(exc_info.value)
    assert message.startswith("STATE_SAVE_SOURCE_PROVENANCE_MISMATCH")
    assert "fcst_gfs_2026043012_demo_model" in message
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_publishes_manifest_named_final_ic_when_no_checkpoints_requested(tmp_path: Path) -> None:
    """A5(a) liveness pin: the analysis / short-horizon lane stays publishable."""

    output_root = _gate_workspace_output(tmp_path)
    final_ic = _write_gate_final_ic(output_root)
    _write_gate_manifest(
        output_root,
        {"checkpoints": [], "final_ic": final_ic, "provenance": _gate_provenance()},
    )
    manager = _gate_manager(tmp_path)

    result = _gate_save(tmp_path, manager)

    assert len(manager.saved) == 1
    assert manager.saved[0]["valid_time"] == _dt(GATE_END_TIME)
    assert manager.saved[0]["original_shud_filename"] == "demo.cfg.ic.update"
    assert result["valid_time"] == GATE_END_TIME
    assert manager.qc_runs == [result["state_id"]]


def test_state_save_final_ic_lane_never_selects_undeclared_residue(tmp_path: Path) -> None:
    """A5(b): only the manifest-NAMED final IC is publishable.

    The residue sorts before the named artifact and sits in the same candidate
    class, which is exactly the selection master's ``sorted()`` rglob made.
    """

    output_root = _gate_workspace_output(tmp_path)
    final_ic = _write_gate_final_ic(output_root)
    (output_root / "aaa-residue.cfg.ic.update").write_text(
        _gate_ic_text(_dt("2026-05-01T04:00:00Z"), surface="0.7"),
        encoding="utf-8",
    )
    _write_gate_manifest(
        output_root,
        {"checkpoints": [], "final_ic": final_ic, "provenance": _gate_provenance()},
    )
    manager = _gate_manager(tmp_path)

    _gate_save(tmp_path, manager)

    assert len(manager.saved) == 1
    assert manager.saved[0]["original_shud_filename"] == "demo.cfg.ic.update"
    assert manager.saved[0]["ic_file_path"].name.startswith("demo.cfg.ic.update")


def test_state_save_rejects_final_ic_content_drift(tmp_path: Path) -> None:
    """A5(c): a later killed attempt rewriting the final IC in place is caught."""

    from packages.common.state_manager import StateManagerError

    output_root = _gate_workspace_output(tmp_path)
    final_ic = _write_gate_final_ic(output_root)
    _write_gate_manifest(
        output_root,
        {"checkpoints": [], "final_ic": final_ic, "provenance": _gate_provenance()},
    )
    (output_root / "demo.cfg.ic.update").write_text(
        _gate_ic_text(_dt("2026-05-01T09:00:00Z"), surface="0.8"),
        encoding="utf-8",
    )
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager)

    message = str(exc_info.value)
    assert message.startswith("STATE_SAVE_SOURCE_ARTIFACT_CHECKSUM_MISMATCH")
    assert "demo.cfg.ic.update" in message
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_rejects_total_checkpoint_miss_instead_of_final_ic_downgrade(tmp_path: Path) -> None:
    """A5(d): requested hours with nothing captured must not fall back."""

    from packages.common.state_manager import StateManagerError

    output_root = _gate_workspace_output(tmp_path)
    final_ic = _write_gate_final_ic(output_root)
    _write_gate_manifest(
        output_root,
        {
            "checkpoints": [],
            "final_ic": final_ic,
            "provenance": _gate_provenance(requested_hours=(6, 12)),
            "recovery_outcomes": {"6": "gate_rejected(header=1440)", "12": "exit_1"},
        },
    )
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager)

    assert str(exc_info.value).startswith("STATE_SAVE_SOURCE_CHECKPOINTS_UNCAPTURED")
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_rejects_fallback_manifest_without_final_ic_entry(tmp_path: Path) -> None:
    """A5(e): a witnessed solve that produced no final state rejects, not searches."""

    from packages.common.state_manager import StateManagerError

    output_root = _gate_workspace_output(tmp_path)
    (output_root / "demo.cfg.ic").write_text(_gate_ic_text(_dt(GATE_END_TIME)), encoding="utf-8")
    _write_gate_manifest(output_root, {"checkpoints": [], "provenance": _gate_provenance()})
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager)

    assert str(exc_info.value).startswith("STATE_SAVE_SOURCE_FINAL_IC_MISSING")
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_publishes_object_store_root_when_workspace_tree_has_no_manifest(tmp_path: Path) -> None:
    """A6(a) liveness pin: the failure-lane workspace tree falls through."""

    workspace_root = _gate_workspace_output(tmp_path)
    (workspace_root / "demo.cfg.ic.update").write_text(
        _gate_ic_text(_dt("2026-05-01T03:00:00Z"), surface="0.6"),
        encoding="utf-8",
    )
    object_root = _gate_object_output(tmp_path)
    f006 = _write_gate_checkpoint(object_root, 6)
    _write_gate_manifest(
        object_root,
        {"checkpoints": [f006], "provenance": _gate_provenance(requested_hours=(6,))},
    )
    manager = _gate_manager(tmp_path)

    _gate_save(tmp_path, manager, output_uri=f"s3://nhms/runs/{GATE_RUN_ID}/output/")

    assert len(manager.saved) == 1
    assert manager.saved[0]["valid_time"] == _dt(GATE_CYCLE_TIME) + timedelta(hours=6)
    assert manager.saved[0]["original_shud_filename"] == "demo.f006.cfg.ic.update"


def test_state_save_falls_through_foreign_workspace_manifest_to_witnessed_root(tmp_path: Path) -> None:
    """A6(b): probe order never beats provenance — the witnessed root wins."""

    workspace_root = _gate_workspace_output(tmp_path)
    foreign = _write_gate_checkpoint(workspace_root, 6)
    _write_gate_manifest(
        workspace_root,
        {
            "checkpoints": [foreign],
            "provenance": _gate_provenance("fcst_gfs_2026043012_demo_model", requested_hours=(6,)),
        },
    )
    object_root = _gate_object_output(tmp_path)
    f012 = _write_gate_checkpoint(object_root, 12)
    _write_gate_manifest(
        object_root,
        {"checkpoints": [f012], "provenance": _gate_provenance(requested_hours=(12,))},
    )
    manager = _gate_manager(tmp_path)

    _gate_save(tmp_path, manager, output_uri=f"s3://nhms/runs/{GATE_RUN_ID}/output/")

    assert len(manager.saved) == 1
    assert manager.saved[0]["valid_time"] == _dt(GATE_CYCLE_TIME) + timedelta(hours=12)
    assert manager.saved[0]["ic_file_path"].is_relative_to(object_root)


def test_state_save_durable_output_reuse_retry_publishes_then_rejects_when_tree_removed(tmp_path: Path) -> None:
    """A6(c): identity, not recency — a reused durable tree keeps publishing."""

    import shutil

    from packages.common.state_manager import StateManagerError

    output_root = _gate_workspace_output(tmp_path)
    f006 = _write_gate_checkpoint(output_root, 6)
    _write_gate_manifest(
        output_root,
        {"checkpoints": [f006], "provenance": _gate_provenance(requested_hours=(6,))},
    )
    manager = _gate_manager(tmp_path)

    _gate_save(tmp_path, manager)
    _gate_save(tmp_path, manager)

    assert len(manager.saved) == 2

    shutil.rmtree(tmp_path / "workspace" / "runs" / GATE_RUN_ID)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager)

    assert str(exc_info.value).startswith("STATE_SAVE_SOURCE_OUTPUT_MISSING")
    assert len(manager.saved) == 2


def test_state_save_rejects_verified_checkpoints_that_vanish_before_load(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A2d (implementation guts): the checkpoints lane never indexes an empty list.

    The gate verifies the RAW manifest array and the publish then re-reads it
    through the loader, so a file deleted in between shrinks N verified entries
    to zero. The only reachable trigger is that TOCTOU window, hence the loader
    is monkeypatched; what is pinned is that the answer is the typed reason and
    not a bare ``IndexError`` from ``saved[0]``.
    """

    from packages.common import state_cli
    from packages.common.state_manager import StateManagerError

    output_root = _gate_workspace_output(tmp_path)
    f006 = _write_gate_checkpoint(output_root, 6)
    _write_gate_manifest(
        output_root,
        {"checkpoints": [f006], "provenance": _gate_provenance(requested_hours=(6,))},
    )
    manager = _gate_manager(tmp_path)
    monkeypatch.setattr(state_cli, "_load_state_checkpoint_manifest", lambda _manifest_path: [])

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager)

    assert str(exc_info.value).startswith("STATE_SAVE_SOURCE_MANIFEST_INCOMPLETE")
    assert manager.saved == []
    assert manager.qc_runs == []


@pytest.mark.parametrize(
    "defect",
    ["missing_requested_hours", "blank_run_id", "blank_generated_at", "requested_hours_string"],
)
def test_state_save_rejects_partially_populated_provenance(tmp_path: Path, defect: str) -> None:
    """A4c: a provenance block the gate cannot act on is a G3 violation.

    ``requested_checkpoint_hours`` is what discriminates the zero-hour fallback
    lane from a total capture miss, so defaulting it away (``.get(..., [])``)
    would silently restore the #1164 downgrade; ``run_id``/``generated_at`` are
    the identity evidence G4 and the operator's diagnosis rest on. Each shape
    reaches ``_usable_provenance`` through a different predicate — with
    ``missing_requested_hours`` the key-presence check firing first and the
    sequence check standing behind it.
    """

    from packages.common.state_manager import StateManagerError

    output_root = _gate_workspace_output(tmp_path)
    f006 = _write_gate_checkpoint(output_root, 6)
    provenance = _gate_provenance(requested_hours=(6,))
    if defect == "missing_requested_hours":
        provenance.pop("requested_checkpoint_hours")
    elif defect == "blank_run_id":
        provenance["run_id"] = "   "
    elif defect == "blank_generated_at":
        provenance["generated_at"] = ""
    else:
        provenance["requested_checkpoint_hours"] = "6,12"
    _write_gate_manifest(output_root, {"checkpoints": [f006], "provenance": provenance})
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager)

    assert str(exc_info.value).startswith("STATE_SAVE_SOURCE_PROVENANCE_MISSING")
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_publishes_the_exact_final_ic_path_the_gate_hashed(tmp_path: Path) -> None:
    """A5(f): verification and publish must resolve to the SAME file.

    A ``final_ic.relative_path`` carrying trailing whitespace next to a
    whitespace-twin file on disk splits them: the gate checksums the stripped
    name while a raw-string publish opens the twin, shipping bytes nothing ever
    verified. This tree is accepted, so the pin is on the live SUCCESS branch —
    the published bytes must be the checksum-verified ones, never the twin's.
    """

    output_root = _gate_workspace_output(tmp_path)
    final_ic = _write_gate_final_ic(output_root)
    verified_bytes = (output_root / "demo.cfg.ic.update").read_bytes()
    twin_bytes = _gate_ic_text(_dt(GATE_END_TIME), surface="0.9").encode("utf-8")
    (output_root / "demo.cfg.ic.update ").write_bytes(twin_bytes)
    final_ic["relative_path"] = "demo.cfg.ic.update "
    _write_gate_manifest(
        output_root,
        {"checkpoints": [], "final_ic": final_ic, "provenance": _gate_provenance()},
    )
    manager = _gate_manager(tmp_path)

    _gate_save(tmp_path, manager)

    assert len(manager.saved) == 1
    published = manager.saved[0]["ic_file_path"].read_bytes()
    assert published != twin_bytes
    assert published == verified_bytes


def test_state_save_reports_the_first_existing_roots_reason_when_every_root_fails(tmp_path: Path) -> None:
    """A6(d): D3 rule 5 — the reported reason follows probe order, deterministically.

    Two roots fail for different reasons; the operator must always be handed the
    first existing root's reason so the same tree never diagnoses two ways.
    """

    from packages.common.state_manager import StateManagerError

    workspace_root = _gate_workspace_output(tmp_path)
    (workspace_root / "demo.cfg.ic.update").write_text(
        _gate_ic_text(_dt("2026-05-01T03:00:00Z"), surface="0.6"),
        encoding="utf-8",
    )
    object_root = _gate_object_output(tmp_path)
    foreign = _write_gate_checkpoint(object_root, 6)
    _write_gate_manifest(
        object_root,
        {
            "checkpoints": [foreign],
            "provenance": _gate_provenance("fcst_gfs_2026043012_demo_model", requested_hours=(6,)),
        },
    )
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager, output_uri=f"s3://nhms/runs/{GATE_RUN_ID}/output/")

    message = str(exc_info.value)
    assert message.startswith("STATE_SAVE_SOURCE_MANIFEST_MISSING")
    assert "STATE_SAVE_SOURCE_PROVENANCE_MISMATCH" not in message
    assert manager.saved == []
    assert manager.qc_runs == []


# --- #1329 multi-root shadow fall-through (verified-root re-scope) -----------
#
# The failure lane uploads nothing, so "newer-but-unpublishable workspace tree /
# older-but-healthy object-store tree" is the ROUTINE retry shape. Before the
# re-scope the two post-verification verdicts hard-rejected at the first root
# and the healthy sibling was never probed.


def _gate_total_miss_manifest(output_root: Path, *, requested_hours: tuple[int, ...] = (6, 12)) -> Path:
    """Write attempt N+1's witnessed TOTAL-MISS tree: hours requested, none captured."""

    final_ic = _write_gate_final_ic(output_root)
    return _write_gate_manifest(
        output_root,
        {
            "checkpoints": [],
            "final_ic": final_ic,
            "provenance": _gate_provenance(requested_hours=requested_hours),
        },
    )


def _gate_uncaptured_message(manifest_path: Path, requested_hours: list[int]) -> str:
    """Rebuild the pre-change CHECKPOINTS_UNCAPTURED text from the contract, not the code.

    Independent oracle for the byte-identity pins: the token leads, then the
    manifest path and the requested hours the tree failed to capture.
    """

    return (
        f"STATE_SAVE_SOURCE_CHECKPOINTS_UNCAPTURED: manifest {manifest_path} "
        f"requested checkpoint hours {requested_hours} but captured none."
    )


def _gate_final_ic_missing_message(manifest_path: Path) -> str:
    """Rebuild the FINAL_IC_MISSING text from the contract, not the code (A7).

    Independent oracle mirroring ``_gate_uncaptured_message``: the token leads,
    then the manifest path the operator must open to diagnose it. Written as a
    literal on purpose — importing the code's constant/f-string would make the
    pin agree with any mutation of the detail (e.g. dropping the path).
    """

    return f"STATE_SAVE_SOURCE_FINAL_IC_MISSING: manifest {manifest_path} names no final IC to publish."


def test_state_save_total_miss_workspace_does_not_shadow_healthy_checkpoint_sibling(tmp_path: Path) -> None:
    """A1 (AC-2): attempt N+1's total-miss tree yields to attempt N's checkpoints.

    Pre-change the workspace root hard-rejected with
    ``STATE_SAVE_SOURCE_CHECKPOINTS_UNCAPTURED`` and the healthy object-store
    root was never probed. The published artifact must be the OBJECT-STORE
    root's checkpoint — asserted by content, not merely by "it succeeded".
    """

    workspace_root = _gate_workspace_output(tmp_path)
    _gate_total_miss_manifest(workspace_root)
    object_root = _gate_object_output(tmp_path)
    f012 = _write_gate_checkpoint(object_root, 12)
    _write_gate_manifest(
        object_root,
        {"checkpoints": [f012], "provenance": _gate_provenance(requested_hours=(12,))},
    )
    manager = _gate_manager(tmp_path)

    result = _gate_save(tmp_path, manager, output_uri=f"s3://nhms/runs/{GATE_RUN_ID}/output/")

    assert len(manager.saved) == 1
    published = manager.saved[0]["ic_file_path"]
    assert published.is_relative_to(object_root)
    assert not published.is_relative_to(workspace_root)
    assert published.read_bytes() == (object_root / f012["relative_path"]).read_bytes()
    assert manager.saved[0]["valid_time"] == _dt(GATE_CYCLE_TIME) + timedelta(hours=12)
    assert manager.saved[0]["original_shud_filename"] == "demo.f012.cfg.ic.update"
    assert manager.qc_runs == [result["state_id"]]


def test_state_save_final_ic_missing_workspace_does_not_shadow_healthy_fallback_sibling(tmp_path: Path) -> None:
    """A2 (AC-3): a zero-hours workspace tree naming no final IC yields to the sibling.

    Also the cross-root downgrade guard's companion LIVENESS pin: the guard is
    armed by a ``CHECKPOINTS_UNCAPTURED`` fall-through only, so this
    all-fallback-lane geometry must still publish.
    """

    workspace_root = _gate_workspace_output(tmp_path)
    workspace_manifest = _write_gate_manifest(
        workspace_root,
        {"checkpoints": [], "provenance": _gate_provenance()},
    )
    object_root = _gate_object_output(tmp_path)
    sibling_ic = _write_gate_final_ic(object_root, name="sibling.cfg.ic.update")
    _write_gate_manifest(
        object_root,
        {"checkpoints": [], "final_ic": sibling_ic, "provenance": _gate_provenance()},
    )
    manager = _gate_manager(tmp_path)

    result = _gate_save(tmp_path, manager, output_uri=f"s3://nhms/runs/{GATE_RUN_ID}/output/")

    assert workspace_manifest.exists()
    assert len(manager.saved) == 1
    published = manager.saved[0]["ic_file_path"]
    assert published.is_relative_to(object_root)
    assert published.read_bytes() == (object_root / sibling_ic["relative_path"]).read_bytes()
    assert manager.saved[0]["original_shud_filename"] == "sibling.cfg.ic.update"
    assert manager.saved[0]["valid_time"] == _dt(GATE_END_TIME)
    assert result["valid_time"] == GATE_END_TIME
    assert manager.qc_runs == [result["state_id"]]


def test_state_save_reports_the_first_roots_total_miss_when_the_sibling_has_no_manifest(tmp_path: Path) -> None:
    """A3(a) (AC-4, rule 5): both roots unpublishable — forward geometry.

    Message pin, GREEN on both sides of the re-scope: the reported text stays
    the FIRST existing root's ``CHECKPOINTS_UNCAPTURED``, byte-identical to the
    pre-change hard raise. Teeth against an implementation that reports the LAST
    root's reason or a generic "no root verified" exhaustion message.
    """

    from packages.common.state_manager import StateManagerError

    workspace_root = _gate_workspace_output(tmp_path)
    workspace_manifest = _gate_total_miss_manifest(workspace_root)
    object_root = _gate_object_output(tmp_path)
    (object_root / "demo.cfg.ic.update").write_text(
        _gate_ic_text(_dt("2026-05-01T03:00:00Z"), surface="0.6"),
        encoding="utf-8",
    )
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager, output_uri=f"s3://nhms/runs/{GATE_RUN_ID}/output/")

    assert str(exc_info.value) == _gate_uncaptured_message(workspace_manifest, [6, 12])
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_reports_the_first_roots_missing_manifest_over_a_later_total_miss(tmp_path: Path) -> None:
    """A3(b) (AC-4, rule 5): both roots unpublishable — REVERSED geometry.

    The one both-fail shape whose reported token changes: pre-change the later
    root's hard ``CHECKPOINTS_UNCAPTURED`` escaped the loop and won; rule 5 now
    applies uniformly, so the FIRST existing root's reason is reported.
    """

    from packages.common.state_manager import StateManagerError

    workspace_root = _gate_workspace_output(tmp_path)
    (workspace_root / "demo.cfg.ic.update").write_text(
        _gate_ic_text(_dt("2026-05-01T03:00:00Z"), surface="0.6"),
        encoding="utf-8",
    )
    object_root = _gate_object_output(tmp_path)
    _gate_total_miss_manifest(object_root, requested_hours=(6,))
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager, output_uri=f"s3://nhms/runs/{GATE_RUN_ID}/output/")

    message = str(exc_info.value)
    assert message.startswith("STATE_SAVE_SOURCE_MANIFEST_MISSING")
    assert "STATE_SAVE_SOURCE_CHECKPOINTS_UNCAPTURED" not in message
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_final_ic_missing_message_names_the_manifest_verbatim(tmp_path: Path) -> None:
    """A7: FULL-STRING pin on the FINAL_IC_MISSING text (single root, no ``output_uri``).

    The existing anchors only assert the leading token, so a mutation dropping
    the manifest path from the detail leaves the operator with an
    undiagnosable message and still passes the whole floor. Byte-identity
    against a contract-rebuilt oracle is what bites.
    """

    from packages.common.state_manager import StateManagerError

    output_root = _gate_workspace_output(tmp_path)
    manifest_path = _write_gate_manifest(output_root, {"checkpoints": [], "provenance": _gate_provenance()})
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager)

    assert str(exc_info.value) == _gate_final_ic_missing_message(manifest_path)
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_manifest_entry_overflow_never_yields_to_a_healthy_sibling(tmp_path: Path) -> None:
    """A5(b) (AC-5): the entry-count overflow stays a HARD error next to a healthy root.

    Previously untested geometry. The re-scope widens fall-through to exactly
    two verdicts; an over-eager implementation that made every rejection
    fall through would publish the sibling here.
    """

    from packages.common.state_cli import MAX_STATE_CHECKPOINT_MANIFEST_ENTRIES
    from packages.common.state_manager import StateManagerError

    overflow = MAX_STATE_CHECKPOINT_MANIFEST_ENTRIES + 1
    workspace_root = _gate_workspace_output(tmp_path)
    _write_gate_manifest(
        workspace_root,
        {"checkpoints": [{} for _ in range(overflow)], "provenance": _gate_provenance(requested_hours=(6,))},
    )
    object_root = _gate_object_output(tmp_path)
    f006 = _write_gate_checkpoint(object_root, 6)
    _write_gate_manifest(
        object_root,
        {"checkpoints": [f006], "provenance": _gate_provenance(requested_hours=(6,))},
    )
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager, output_uri=f"s3://nhms/runs/{GATE_RUN_ID}/output/")

    assert str(exc_info.value) == (
        f"State checkpoint manifest exceeds maximum entry count: {overflow} > "
        f"{MAX_STATE_CHECKPOINT_MANIFEST_ENTRIES}"
    )
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_unparseable_manifest_never_yields_to_a_healthy_sibling(tmp_path: Path) -> None:
    """A5(c) (AC-5): a present-but-unparseable manifest stays a hard error.

    A suspect manifest is not an absent one: it must terminate the publish
    rather than let the next root paper over it.
    """

    from packages.common.state_manager import StateManagerError

    workspace_root = _gate_workspace_output(tmp_path)
    manifest_dir = workspace_root / "state_checkpoints"
    manifest_dir.mkdir(parents=True, exist_ok=True)
    (manifest_dir / "state_checkpoints.json").write_text('{"checkpoints": [', encoding="utf-8")
    object_root = _gate_object_output(tmp_path)
    f006 = _write_gate_checkpoint(object_root, 6)
    _write_gate_manifest(
        object_root,
        {"checkpoints": [f006], "provenance": _gate_provenance(requested_hours=(6,))},
    )
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager, output_uri=f"s3://nhms/runs/{GATE_RUN_ID}/output/")

    assert str(exc_info.value).startswith("Invalid state checkpoint manifest")
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_later_root_hard_error_supersedes_earlier_fall_through_reason(tmp_path: Path) -> None:
    """A5(d) (AC-5): a LATER root's hard error is not subject to rule 5.

    Geometry: workspace total-miss (falls through with
    ``CHECKPOINTS_UNCAPTURED``) then an object-store manifest that is present
    but unparseable. The hard error escapes the loop, so the operator is handed
    the SECOND root's suspect-manifest text — naming the file they must open —
    rather than the first root's soft reason. Teeth against an implementation
    that swallows later-root hard errors into the ``first_rejection`` report.
    """

    from packages.common.state_manager import StateManagerError

    workspace_root = _gate_workspace_output(tmp_path)
    workspace_manifest = _gate_total_miss_manifest(workspace_root)
    object_root = _gate_object_output(tmp_path)
    object_manifest_dir = object_root / "state_checkpoints"
    object_manifest_dir.mkdir(parents=True, exist_ok=True)
    object_manifest = object_manifest_dir / "state_checkpoints.json"
    object_manifest.write_text('{"checkpoints": [', encoding="utf-8")
    assert workspace_manifest.exists()
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager, output_uri=f"s3://nhms/runs/{GATE_RUN_ID}/output/")

    message = str(exc_info.value)
    assert message.startswith("Invalid state checkpoint manifest ")
    assert str(object_manifest) in message
    assert str(workspace_manifest) not in message
    assert not message.startswith("STATE_SAVE_SOURCE_")
    assert "STATE_SAVE_SOURCE_CHECKPOINTS_UNCAPTURED" not in message
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_total_miss_root_blocks_a_later_roots_final_ic_fallback(tmp_path: Path) -> None:
    """A6: cross-root downgrade guard — the no-downgrade invariant holds ACROSS roots.

    The workspace rejection PROVES this run's configuration requested checkpoint
    states, so a sibling attempt's single end-time IC (config drift between
    attempts) must not silently satisfy it. A naive fall-through implementation
    — one that simply lets the two re-scoped verdicts yield — publishes the
    sibling's IC here and fails this anchor.
    """

    from packages.common.state_manager import StateManagerError

    workspace_root = _gate_workspace_output(tmp_path)
    workspace_manifest = _gate_total_miss_manifest(workspace_root)
    object_root = _gate_object_output(tmp_path)
    sibling_ic = _write_gate_final_ic(object_root, name="sibling.cfg.ic.update")
    _write_gate_manifest(
        object_root,
        {"checkpoints": [], "final_ic": sibling_ic, "provenance": _gate_provenance()},
    )
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager, output_uri=f"s3://nhms/runs/{GATE_RUN_ID}/output/")

    assert str(exc_info.value) == _gate_uncaptured_message(workspace_manifest, [6, 12])
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_escaping_declared_path_never_yields_to_a_healthy_sibling(tmp_path: Path) -> None:
    """A5(e) (AC-5): a path-ESCAPING declared entry stays a hard error next to a healthy root.

    Covers the per-root gate path
    ``_verify_state_source_root`` -> ``_verify_declared_checkpoints`` ->
    ``_declared_artifact_state``, i.e. the containment raise inside
    ``_declared_artifact_state`` — NOT the sibling copy of the same text in
    ``_load_state_checkpoint_manifest`` (that one runs post-admission, on the
    already-verified root). Previously untested geometry: an implementation that
    re-classed this raise into a ``_StateSourceRejection`` would let the loop
    fall through and PUBLISH the object-store sibling behind a manifest that
    points outside its own output tree, and every other floor anchor would still
    pass.

    The escape target is written with a matching checksum on purpose: the reject
    must be earned by the declared path's SHAPE, not by the file being absent or
    drifted.
    """

    from packages.common.state_manager import StateManagerError

    workspace_root = _gate_workspace_output(tmp_path)
    escape_valid_time = _dt(GATE_CYCLE_TIME) + timedelta(hours=6)
    escape_content = _gate_ic_text(escape_valid_time, surface="0.6")
    (workspace_root.parent / "escape.cfg.ic.update").write_text(escape_content, encoding="utf-8")
    _write_gate_manifest(
        workspace_root,
        {
            "checkpoints": [
                {
                    "lead_hours": 6,
                    "valid_time": _format_time_for_test(escape_valid_time),
                    "relative_path": "../escape.cfg.ic.update",
                    "checkpoint_filename": "escape.cfg.ic.update",
                    "checksum": sha256_bytes(escape_content.encode("utf-8")),
                }
            ],
            "provenance": _gate_provenance(requested_hours=(6,)),
        },
    )
    object_root = _gate_object_output(tmp_path)
    f006 = _write_gate_checkpoint(object_root, 6)
    _write_gate_manifest(
        object_root,
        {"checkpoints": [f006], "provenance": _gate_provenance(requested_hours=(6,))},
    )
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager, output_uri=f"s3://nhms/runs/{GATE_RUN_ID}/output/")

    assert str(exc_info.value) == "State checkpoint path escapes output directory: ../escape.cfg.ic.update"
    assert manager.saved == []
    assert manager.qc_runs == []


def test_state_save_oversized_declared_artifact_never_yields_to_a_healthy_sibling(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """A5(f) (AC-5): an OVERSIZED declared artifact stays a hard error next to a healthy root.

    Covers the bounded read inside ``_declared_artifact_state``
    (``_read_limited_bytes_no_follow`` under the ``state checkpoint IC file``
    label). Previously untested geometry: folding that ``StateManagerError``
    into a ``_StateSourceRejection`` would fall through to the object-store
    sibling and publish it, hiding that the first root declares an artifact the
    publish path refuses to read.

    The limit is patched AFTER the builders have hashed their content, so the
    bound under test is the gate's, not the fixture's; it sits between the two
    roots' file sizes so the sibling stays genuinely publishable — that is what
    makes ``manager.saved == []`` an assertion rather than a tautology.
    """

    from packages.common import state_cli
    from packages.common.state_manager import StateManagerError

    workspace_root = _gate_workspace_output(tmp_path)
    oversized_entry = _write_gate_checkpoint(workspace_root, 6)
    oversized_path = workspace_root / str(oversized_entry["relative_path"])
    oversized_bytes = oversized_path.read_bytes() + b"9 0.0\n" * 512
    oversized_path.write_bytes(oversized_bytes)
    oversized_entry["checksum"] = sha256_bytes(oversized_bytes)
    _write_gate_manifest(
        workspace_root,
        {"checkpoints": [oversized_entry], "provenance": _gate_provenance(requested_hours=(6,))},
    )
    object_root = _gate_object_output(tmp_path)
    f006 = _write_gate_checkpoint(object_root, 6)
    _write_gate_manifest(
        object_root,
        {"checkpoints": [f006], "provenance": _gate_provenance(requested_hours=(6,))},
    )
    limit = 1024
    assert len(oversized_bytes) > limit
    assert (object_root / str(f006["relative_path"])).stat().st_size < limit
    monkeypatch.setattr(state_cli, "MAX_STATE_IC_BYTES", limit)
    manager = _gate_manager(tmp_path)

    with pytest.raises(StateManagerError) as exc_info:
        _gate_save(tmp_path, manager, output_uri=f"s3://nhms/runs/{GATE_RUN_ID}/output/")

    assert str(exc_info.value) == (
        f"state checkpoint IC file exceeds size limit of {limit} bytes: {oversized_path}"
    )
    assert manager.saved == []
    assert manager.qc_runs == []


# ---------------------------------------------------------------------------
# #3478 question 1: the forecast cohort master records which of its models the
# scheduler restarted through the output-absence recompute channel.  The decision
# literal is the channel's (``scheduler_state_failure.py``), spelled here from
# the spec rather than imported, so the stamp is pinned to what the spec names.
# ---------------------------------------------------------------------------

_RECOMPUTE_DECISION = "retry_missing_forecast_output"
_RECOMPUTE_STAMP = "missing_output_recompute_model_ids"


def _recompute_cohort_basins(decisions: list[str | None]) -> list[dict[str, Any]]:
    """One forecast cohort of ``len(decisions)`` basins; ``decisions[i]`` is basin i's decision."""

    from tests.test_orchestration_chain import _basins

    cycle = "2026050100"
    basins = _basins(len(decisions))
    for index, (basin, decision) in enumerate(zip(basins, decisions, strict=True)):
        state_evidence: dict[str, Any] = {"restart_stage": "forecast"}
        if decision is not None:
            state_evidence["decision"] = decision
        basin.update(
            {
                "run_id": f"fcst_gfs_{cycle}_model_{index}",
                "candidate_id": f"gfs:2026-05-01T00:00:00Z:model_{index}:forecast_gfs_deterministic",
                "orchestration_run_id": f"cycle_gfs_{cycle}_forecast_cohort_fixture",
                "restart_stage": "forecast",
                "state_evidence": state_evidence,
                "model_package_uri": f"s3://nhms/models/model_{index}.tar",
                "model_package_checksum": f"sha256:model-{index}",
            }
        )
    return basins


def _recompute_forecast_masters(root: Path) -> list[dict[str, Any]]:
    """The cycle's forecast cohort masters, oldest submission first."""

    from services.orchestrator.file_orchestration_journal import FileOrchestrationJournalRepository

    masters = [
        row
        for row in FileOrchestrationJournalRepository(root).query_pipeline_jobs_by_cycle("gfs_2026050100")
        if row.get("stage") == "forecast" and row.get("model_id") is None
    ]
    return sorted(masters, key=lambda row: (str(row.get("created_at") or ""), str(row["job_id"])))


def _recompute_count(root: Path, model_id: str) -> int | None:
    from services.orchestrator.file_orchestration_journal import FileOrchestrationJournalRepository

    return FileOrchestrationJournalRepository(root).missing_output_recompute_count(
        source_id="gfs", cycle_time=_dt("2026-05-01T00:00:00Z"), model_id=model_id
    )


def test_cohort_reservation_stamps_exactly_the_models_restarted_by_the_output_absence_recompute(
    tmp_path: Path,
) -> None:
    """Seam 1: a mixed cohort books its recompute models, in basin order; the quarantine stamp is separate."""

    from services.orchestrator.file_orchestration_journal import FileOrchestrationJournalRepository
    from tests.test_orchestration_chain import FakeCycleSlurmClient, _orchestrator

    basins = _recompute_cohort_basins(
        [_RECOMPUTE_DECISION, "retry_journal_predecessor_identity_mismatch", _RECOMPUTE_DECISION, None]
    )
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")

    result = _orchestrator(tmp_path, repository, FakeCycleSlurmClient()).orchestrate_cycle("gfs", "2026050100", basins)

    assert result.status == "complete"
    (master,) = _recompute_forecast_masters(repository.root)
    assert master[_RECOMPUTE_STAMP] == ["model_0", "model_2"]
    assert master["journal_predecessor_quarantine_rerun_model_ids"] == ["model_1"]
    assert {f"model_{index}": _recompute_count(repository.root, f"model_{index}") for index in range(4)} == {
        "model_0": 1,
        "model_1": 0,
        "model_2": 1,
        "model_3": 0,
    }


@pytest.mark.parametrize(
    "decisions",
    [
        pytest.param(["retry_failed", None], id="ordinary_retry"),
        # The manual-retry lane's literal: a forecast master it reserves is not a recompute.
        pytest.param(["manual_retry", None], id="manual_retry"),
    ],
)
def test_cohort_reservation_without_a_recompute_decision_stamps_an_empty_list(
    tmp_path: Path, decisions: list[str | None]
) -> None:
    """Seam 1: no basin carries the recompute decision -> the master records no model."""

    from services.orchestrator.accepted_submit_identity import canonical_missing_output_recompute_model_ids
    from services.orchestrator.file_orchestration_journal import FileOrchestrationJournalRepository
    from tests.test_orchestration_chain import FakeCycleSlurmClient, _orchestrator

    basins = _recompute_cohort_basins(decisions)
    assert canonical_missing_output_recompute_model_ids(basins=basins) == ()
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")

    result = _orchestrator(tmp_path, repository, FakeCycleSlurmClient()).orchestrate_cycle("gfs", "2026050100", basins)

    assert result.status == "complete"
    (master,) = _recompute_forecast_masters(repository.root)
    assert master[_RECOMPUTE_STAMP] == []
    assert _recompute_count(repository.root, "model_0") == 0
    assert _recompute_count(repository.root, "model_1") == 0


def test_recompute_decision_constant_is_the_literal_the_channel_emits() -> None:
    """The stamp's decision constant is a parallel of the channel's literal; read the channel's own evidence."""

    from services.orchestrator.accepted_submit_identity import MISSING_FORECAST_OUTPUT_RECOMPUTE_DECISION
    from services.orchestrator.scheduler_state_failure import _missing_forecast_output_recompute_evidence

    evidence = _missing_forecast_output_recompute_evidence(
        SimpleNamespace(candidate_id="gfs:2026-05-01T00:00:00Z:model_0:forecast_gfs_deterministic", run_id="r"),
        {
            "hydro_status": "failed",
            "pipeline_status": "failed",
            "failed_stage": "state_save_qc",
            "error_code": "NODE_FAILURE",
            "retry_count": 1,
            "retry_limit": 3,
            "durable_shud_output_exists": False,
        },
        {},
    )

    assert evidence is not None
    assert evidence["decision"] == _RECOMPUTE_DECISION
    assert MISSING_FORECAST_OUTPUT_RECOMPUTE_DECISION == evidence["decision"]


@pytest.mark.parametrize(
    ("client_kwargs", "expected_retry_models"),
    [
        # (a) the whole master fails once with NODE_FAILURE; the inline stage retry succeeds.
        pytest.param(
            {
                "failures_before_success_by_stage": {"forecast": 1},
                "error_code_by_stage": {"forecast": "NODE_FAILURE"},
                "array_results_by_stage": {"forecast": [["failed", "failed"], ["succeeded", "succeeded"]]},
            },
            ["model_0", "model_1"],
            id="inline_stage_retry",
        ),
        # (b) the array partially fails with the recompute model in the failed subset.
        pytest.param(
            {"array_results_by_stage": {"forecast": [["succeeded", "failed"], ["succeeded"]]}},
            ["model_1"],
            id="nested_partial_retry",
        ),
    ],
)
def test_a_forecast_the_chain_retries_inside_one_invocation_is_stamped_once(
    tmp_path: Path,
    client_kwargs: dict[str, Any],
    expected_retry_models: list[str],
) -> None:
    """Seam 4 (D2): one scheduler decision stamps one master, with the production retry service wired.

    ``scheduler_core`` wires ``FileJournalRetryService`` into the db-free chain;
    the default test orchestrator wires none and would never retry, so "one stamp"
    would hold for the wrong reason.  Zero backoff keeps the test fast; the class
    and its retry minting are the production ones.
    """

    from services.orchestrator.file_orchestration_journal import (
        FileJournalRetryService,
        FileOrchestrationJournalRepository,
    )
    from services.orchestrator.retry import RetryConfig
    from tests.test_orchestration_chain import FakeCycleSlurmClient, _orchestrator

    basins = _recompute_cohort_basins([None, _RECOMPUTE_DECISION])
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    client = FakeCycleSlurmClient(**client_kwargs)
    retry_service = FileJournalRetryService(repository, RetryConfig(max_retries=1, backoff_schedule=[0]))
    orchestrator = _orchestrator(tmp_path, repository, client, retry_service=retry_service)

    result = orchestrator.orchestrate_cycle("gfs", "2026050100", basins)

    assert result.status == "complete"
    masters = _recompute_forecast_masters(repository.root)
    # The retry really reserved a second master inside this invocation ...
    assert len(masters) == 2
    assert [member["model_id"] for member in masters[1]["cohort_members"]] == expected_retry_models
    # ... and only the first reservation records the recompute.
    assert [row[_RECOMPUTE_STAMP] for row in masters] == [["model_1"], []]
    assert _recompute_count(repository.root, "model_1") == 1


def test_a_second_chain_invocation_with_the_recompute_decision_stamps_a_second_master(tmp_path: Path) -> None:
    """Seam 4: the invocation-local guard does not outlive its invocation."""

    from services.orchestrator.file_orchestration_journal import FileOrchestrationJournalRepository
    from tests.test_orchestration_chain import FakeCycleSlurmClient, _orchestrator

    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    client = FakeCycleSlurmClient()
    orchestrator = _orchestrator(tmp_path, repository, client)

    first = orchestrator.orchestrate_cycle("gfs", "2026050100", _recompute_cohort_basins([_RECOMPUTE_DECISION]))
    assert first.status == "complete"
    assert _recompute_count(repository.root, "model_0") == 1

    second = orchestrator.orchestrate_cycle("gfs", "2026050100", _recompute_cohort_basins([_RECOMPUTE_DECISION]))

    assert second.status == "complete"
    masters = _recompute_forecast_masters(repository.root)
    assert len(masters) == 2
    assert [row[_RECOMPUTE_STAMP] for row in masters] == [["model_0"], ["model_0"]]
    assert _recompute_count(repository.root, "model_0") == 2


def test_the_recompute_cap_decision_forces_no_resubmission_on_either_whitelist() -> None:
    """4.3 (#3478): the recompute is a real replacement; the cap's blocked decision revives nothing."""

    from services.orchestrator import chain_runtime_utils
    from services.orchestrator.chain_forecast_orchestrator_cycle import (
        _FORCE_TERMINAL_RESUBMIT_DECISIONS,
        _terminal_stage_needs_forced_resubmit,
    )

    blocked_decision = "blocked_missing_forecast_output_recompute_exhausted"
    terminal_job = {
        "job_id": "job_cycle_gfs_2026050112_forecast",
        "status": "succeeded",
        "stage": "forecast",
        "job_type": "run_shud_forecast_array",
    }

    def needs_forced_resubmit(decision: str) -> bool:
        return _terminal_stage_needs_forced_resubmit(
            SimpleNamespace(active_basins=[_quarantine_whitelist_basin(decision)], restart_stage="forecast"),
            terminal_job,
        )

    assert _RECOMPUTE_DECISION in _FORCE_TERMINAL_RESUBMIT_DECISIONS
    assert blocked_decision not in _FORCE_TERMINAL_RESUBMIT_DECISIONS
    assert needs_forced_resubmit(_RECOMPUTE_DECISION) is True
    assert needs_forced_resubmit(blocked_decision) is False
    replacement = chain_runtime_utils._replacement_retry_scoped_cycle_execution
    assert replacement([_quarantine_whitelist_basin(_RECOMPUTE_DECISION)]) is True
    assert replacement([_quarantine_whitelist_basin(blocked_decision)]) is False
