"""#3519: a source may carry its own, smaller cycle lag.

Seams: ``plan-production`` (``cli.main``) for the environment keys,
``ProductionSchedulerConfig`` for validation, ``discover_cycles`` through
``ProductionScheduler._discover_cycles`` with an injected ``now`` and fake
source adapters, and the pass evidence (``_base_evidence``).  "Visible" means
the cycle lies inside the ``(start_time, end_time)`` the source's window
provider receives -- the seam ``tests/test_scheduler_backfill.py`` uses.

Expected windows are hand-computed on the 0/6/12/18 grid: with ``T`` =
2026-05-21T12:00Z, a pass at ``T + 8h30m`` floors ``now - 10h`` (10:30Z) to
06:00Z and ``now - 8h`` (12:30Z) to 12:00Z; the lower edge is
``floor(06:00Z - 24h)`` = 2026-05-20T06:00Z.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from services.orchestrator import cli
from services.orchestrator import scheduler as scheduler_module
from services.orchestrator.scheduler import ProductionSchedulerConfig
from tests.test_production_scheduler import (
    FakeAdapter,
    FakeRegistry,
    ProductionScheduler,
    SimpleResult,
    _config,
    _db_free_pass_env,
    _dt,
    _model,
    _write_db_free_raw_manifest_fixture,
)
from tests.test_scheduler_backfill import _empty_file_journal

T = _dt("2026-05-21T12:00:00Z")
OLDER = T - timedelta(hours=12)  # 2026-05-21T00:00Z
BOTTOM = _dt("2026-05-20T06:00:00Z")  # the shared lower edge at NOW_GFS_ONLY
NOW_GFS_ONLY = T + timedelta(hours=8, minutes=30)  # inside [T + 8h, T + 10h)
NOW_BOTH = T + timedelta(hours=10, minutes=30)  # past T + shared lag

_PER_SOURCE_ENV = ("NHMS_SCHEDULER_CYCLE_LAG_HOURS_GFS", "NHMS_SCHEDULER_CYCLE_LAG_HOURS_IFS")


def _iso(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _scheduler(
    tmp_path: Path,
    *,
    now: datetime,
    by_source: Mapping[str, int] | None,
    cycles: Sequence[datetime] = (OLDER, T),
    backfill_enabled: bool = False,
    max_cycles_per_source: int = 8,
    allowed_cycle_hours_utc: tuple[int, ...] = (0, 6, 12, 18),
) -> ProductionScheduler:
    # No ``by_source``: the kwarg is not passed at all, so the no-key controls
    # also build (and run) against a pre-#3519 config.
    per_source = {} if by_source is None else {"cycle_lag_hours_by_source": dict(by_source)}
    config = _config(
        tmp_path,
        db_free=True,
        now=now,
        sources=("gfs", "IFS"),
        lookback_hours=24,
        cycle_lag_hours=10,
        max_cycles_per_source=max_cycles_per_source,
        backfill_enabled=backfill_enabled,
        allowed_cycle_hours_utc=allowed_cycle_hours_utc,
        **per_source,
    )
    return ProductionScheduler(
        config,
        registry=FakeRegistry([_model("model_a", "basin_a")]),
        adapters={
            source_id: FakeAdapter(source_id, [(_iso(cycle), True) for cycle in cycles])
            for source_id in ("gfs", "IFS")
        },
        active_repository=_empty_file_journal(tmp_path),
    )


def _discover(
    scheduler: ProductionScheduler,
    monkeypatch: pytest.MonkeyPatch,
    now: datetime,
    *,
    models: Sequence[Any] = (),
) -> tuple[dict[str, tuple[datetime, datetime]], list[tuple[str, datetime]], list[dict[str, Any]]]:
    """Run discovery; return each source's window, the selected cycles and the evidence."""

    windows: dict[str, tuple[datetime, datetime]] = {}
    original = scheduler._discover_source_window

    def capture(adapter: Any, *, source_id: str, start_time: datetime, end_time: datetime) -> list[Any]:
        windows[source_id] = (start_time, end_time)
        return original(adapter, source_id=source_id, start_time=start_time, end_time=end_time)

    monkeypatch.setattr(scheduler, "_discover_source_window", capture)
    cycles, evidence = scheduler._discover_cycles(now, models=models)
    selected = [(cycle.discovery.source_id, cycle.discovery.cycle_time) for cycle in cycles]
    return windows, selected, evidence


def _visible(window: tuple[datetime, datetime], cycle_time: datetime) -> bool:
    return window[0] <= cycle_time <= window[1]


def _backfill_completion(
    scheduler: ProductionScheduler,
    monkeypatch: pytest.MonkeyPatch,
    complete: set[tuple[str, datetime]],
) -> None:
    def completion(discovery: Any, models: Sequence[Any], *, horizon: Mapping[str, Any] | None = None) -> str:
        del models, horizon
        return "complete" if (discovery.source_id, discovery.cycle_time) in complete else "gap"

    monkeypatch.setattr(scheduler, "_cycle_completion_status", completion)


# --- 2.1 a smaller lag moves only that source's upper edge ------------------


def test_a_source_with_its_own_smaller_lag_sees_a_newer_cycle_the_others_do_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduler = _scheduler(tmp_path, now=NOW_GFS_ONLY, by_source={"gfs": 8})

    windows, selected, _evidence = _discover(scheduler, monkeypatch, NOW_GFS_ONLY)

    assert windows == {
        "gfs": (BOTTOM, T),
        "IFS": (BOTTOM, _dt("2026-05-21T06:00:00Z")),
    }
    assert _visible(windows["gfs"], T) and not _visible(windows["IFS"], T)
    assert _visible(windows["gfs"], OLDER) and _visible(windows["IFS"], OLDER)
    assert windows["gfs"][0] == windows["IFS"][0]
    assert sorted(selected) == [("IFS", OLDER), ("gfs", OLDER), ("gfs", T)]


def test_past_the_shared_lag_the_other_source_sees_the_cycle_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduler = _scheduler(tmp_path, now=NOW_BOTH, by_source={"gfs": 8})

    windows, selected, _evidence = _discover(scheduler, monkeypatch, NOW_BOTH)

    assert _visible(windows["IFS"], T) and _visible(windows["gfs"], T)
    assert windows["gfs"][0] == windows["IFS"][0] == _dt("2026-05-20T12:00:00Z")
    assert ("IFS", T) in selected and ("gfs", T) in selected


# --- 2.9 the lower edge stays the shared one --------------------------------


def test_the_cycle_at_the_bottom_of_the_window_stays_visible_for_the_smaller_lag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduler = _scheduler(tmp_path, now=NOW_GFS_ONLY, by_source={"gfs": 8}, cycles=(BOTTOM, OLDER, T))

    windows, selected, _evidence = _discover(scheduler, monkeypatch, NOW_GFS_ONLY)

    assert windows["gfs"][0] == BOTTOM == windows["IFS"][0]
    assert ("gfs", BOTTOM) in selected and ("IFS", BOTTOM) in selected


# --- 2.4 / 2.5 backfill selection with a cycle only one source can see ------


def test_backfill_selects_a_cycle_visible_for_one_source_when_the_other_has_no_older_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduler = _scheduler(tmp_path, now=NOW_GFS_ONLY, by_source={"gfs": 8}, backfill_enabled=True)
    _backfill_completion(scheduler, monkeypatch, {("gfs", OLDER), ("IFS", OLDER)})
    models = scheduler._discover_models()[0]

    _windows, selected, evidence = _discover(scheduler, monkeypatch, NOW_GFS_ONLY, models=models)

    assert selected == [("gfs", T)]
    assert [item for item in evidence if item.get("type") == "backfill_deferred"] == []
    audits = {item["source_id"]: item for item in evidence if item.get("type") == "backfill_audit"}
    assert (audits["IFS"]["discovered_count"], audits["IFS"]["complete_count"], audits["IFS"]["selected_count"]) == (
        1,
        1,
        0,
    )
    assert (audits["gfs"]["discovered_count"], audits["gfs"]["gap_count"], audits["gfs"]["selected_count"]) == (
        2,
        1,
        1,
    )


def test_backfill_defers_the_one_source_cycle_behind_the_other_sources_older_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduler = _scheduler(tmp_path, now=NOW_GFS_ONLY, by_source={"gfs": 8}, backfill_enabled=True)
    _backfill_completion(scheduler, monkeypatch, {("gfs", OLDER)})
    models = scheduler._discover_models()[0]

    _windows, selected, evidence = _discover(scheduler, monkeypatch, NOW_GFS_ONLY, models=models)

    assert selected == [("IFS", OLDER)]
    deferred = [
        (item["source_id"], item["cycle_time_utc"], item["reason"])
        for item in evidence
        if item.get("type") == "backfill_deferred"
    ]
    assert deferred == [("gfs", _iso(T), "backfill_deferred_waiting_for_global_prior_cycle")]


# --- 2.2 validation names the key -------------------------------------------


@pytest.mark.parametrize(
    ("by_source", "message"),
    [
        pytest.param({"gfs": 11}, "NHMS_SCHEDULER_CYCLE_LAG_HOURS_GFS must be between 0 and", id="above-shared"),
        pytest.param({"gfs": -1}, "NHMS_SCHEDULER_CYCLE_LAG_HOURS_GFS must be between 0 and", id="negative"),
        pytest.param({"gfs": "8"}, "NHMS_SCHEDULER_CYCLE_LAG_HOURS_GFS must be an integer", id="text"),
        pytest.param({"gfs": True}, "NHMS_SCHEDULER_CYCLE_LAG_HOURS_GFS must be an integer", id="bool"),
        pytest.param({"gfs": 8.0}, "NHMS_SCHEDULER_CYCLE_LAG_HOURS_GFS must be an integer", id="float"),
        pytest.param(
            {"ERA5": 8}, "NHMS_SCHEDULER_CYCLE_LAG_HOURS_ERA5 names a source that is not configured", id="unknown"
        ),
        pytest.param({"gfs": 8, "GFS": 8}, "NHMS_SCHEDULER_CYCLE_LAG_HOURS_GFS is given more than once", id="twice"),
    ],
)
def test_an_invalid_per_source_lag_stops_the_configuration_naming_the_key(
    tmp_path: Path, by_source: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError) as error:
        _config(tmp_path, db_free=True, sources=("gfs", "IFS"), cycle_lag_hours=10, cycle_lag_hours_by_source=by_source)

    assert message in str(error.value)


def test_a_per_source_lag_is_stored_under_the_configured_source_id(tmp_path: Path) -> None:
    config = _config(
        tmp_path,
        db_free=True,
        sources=("gfs", "IFS"),
        cycle_lag_hours=10,
        cycle_lag_hours_by_source={"GFS": 8, "ifs": 10},
    )

    assert config.cycle_lag_hours_by_source == {"gfs": 8, "IFS": 10}
    assert (config.cycle_lag_hours_for("gfs"), config.cycle_lag_hours_for("IFS")) == (8, 10)
    no_key = _config(tmp_path, db_free=True, sources=("gfs", "IFS"), cycle_lag_hours=10)
    assert (no_key.cycle_lag_hours_by_source, no_key.cycle_lag_hours_for("gfs")) == ({}, 10)


def test_a_per_source_lag_of_zero_is_accepted_and_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lower bound 0 is a valid lag, not "unset": GFS's upper edge is floor(now - 0)."""

    scheduler = _scheduler(tmp_path, now=NOW_GFS_ONLY, by_source={"gfs": 0})

    assert scheduler.config.cycle_lag_hours_by_source == {"gfs": 0}
    assert (scheduler.config.cycle_lag_hours_for("gfs"), scheduler.config.cycle_lag_hours_for("IFS")) == (0, 10)
    windows, _selected, _evidence = _discover(scheduler, monkeypatch, NOW_GFS_ONLY)
    # floor(20:30Z) = 18:00Z for GFS; IFS keeps floor(10:30Z) = 06:00Z.
    assert windows == {
        "gfs": (BOTTOM, _dt("2026-05-21T18:00:00Z")),
        "IFS": (BOTTOM, _dt("2026-05-21T06:00:00Z")),
    }


def test_the_per_source_edge_is_floored_on_the_configured_cycle_grid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On the production 0,12 grid: now - 8h = 19:00Z floors to 12:00Z, not the 6-hour grid's 18:00Z.

    At 2026-05-22T03:00Z the shared edge is floor(17:00Z) = 12:00Z on either grid
    and the lower edge floor(12:00Z - 24h) = 2026-05-20T12:00Z.
    """
    now = _dt("2026-05-22T03:00:00Z")
    scheduler = _scheduler(tmp_path, now=now, by_source={"gfs": 8}, allowed_cycle_hours_utc=(0, 12))

    windows, _selected, _evidence = _discover(scheduler, monkeypatch, now)

    assert windows == {
        "gfs": (_dt("2026-05-20T12:00:00Z"), T),
        "IFS": (_dt("2026-05-20T12:00:00Z"), T),
    }


class _CapturingScheduler:
    captured: dict[str, ProductionSchedulerConfig] = {}

    def __init__(self, config: ProductionSchedulerConfig) -> None:
        type(self).captured["config"] = config

    @classmethod
    def from_env(cls, config: ProductionSchedulerConfig) -> _CapturingScheduler:
        return cls(config)

    def run_once(self) -> SimpleResult:
        return SimpleResult({"status": "planned"})


def _plan(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    argv: Sequence[str],
    env: Mapping[str, str],
) -> tuple[int, str, ProductionSchedulerConfig | None]:
    workspace_root = tmp_path / "workspace"
    workspace_root.mkdir(exist_ok=True)
    monkeypatch.setenv("WORKSPACE_ROOT", str(workspace_root))
    monkeypatch.delenv("NHMS_SCHEDULER_SOURCES", raising=False)
    for name in _PER_SOURCE_ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    _CapturingScheduler.captured.clear()
    monkeypatch.setattr(cli, "ProductionScheduler", _CapturingScheduler)

    try:
        rc = cli.main(["plan-production", *argv])
    except SystemExit as error:  # the click entry exits 2 on a ValueError
        rc = int(error.code or 0)

    return rc, capsys.readouterr().err, _CapturingScheduler.captured.get("config")


@pytest.mark.parametrize(
    "value",
    [pytest.param("11", id="above-shared"), pytest.param("-1", id="negative"), pytest.param("x", id="text")],
)
def test_plan_production_refuses_an_invalid_per_source_lag_naming_the_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    rc, err, config = _plan(
        monkeypatch,
        tmp_path,
        capsys,
        [],
        {"NHMS_SCHEDULER_CYCLE_LAG_HOURS": "10", "NHMS_SCHEDULER_CYCLE_LAG_HOURS_GFS": value},
    )

    assert rc == 2
    assert config is None
    assert "NHMS_SCHEDULER_CYCLE_LAG_HOURS_GFS" in err


def test_plan_production_reads_the_per_source_key_and_treats_blank_as_not_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, _err, config = _plan(
        monkeypatch,
        tmp_path,
        capsys,
        [],
        {
            "NHMS_SCHEDULER_CYCLE_LAG_HOURS": "10",
            "NHMS_SCHEDULER_CYCLE_LAG_HOURS_GFS": " 8 ",
            "NHMS_SCHEDULER_CYCLE_LAG_HOURS_IFS": "   ",
        },
    )

    assert rc == 0 and config is not None
    assert config.cycle_lag_hours == 10
    assert config.cycle_lag_hours_by_source == {"gfs": 8}


# --- 2.7 a lag given on the command line is the one value for every source ---


@pytest.mark.parametrize("per_source", ["8", "x"])
@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["--cycle-lag-hours", "4"], id="cycle-lag-hours"),
        # 0 is a given flag too: a falsy-value check would read the keys here.
        pytest.param(["--cycle-lag-hours", "0"], id="cycle-lag-hours-zero"),
        pytest.param(["--cycle-time", "2000-01-01T00:00:00Z"], id="cycle-time"),
    ],
)
def test_a_command_line_lag_leaves_the_per_source_key_unread(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    per_source: str,
) -> None:
    rc, err, config = _plan(
        monkeypatch,
        tmp_path,
        capsys,
        argv,
        {"NHMS_SCHEDULER_CYCLE_LAG_HOURS": "10", "NHMS_SCHEDULER_CYCLE_LAG_HOURS_GFS": per_source},
    )

    assert (rc, err) == (0, "")
    assert config is not None
    if argv[0] == "--cycle-lag-hours":
        assert config.cycle_lag_hours == int(argv[1])
    else:
        assert config.cycle_lag_hours > 10 and config.lookback_hours == 0
    # Pre-#3519 configs have no such field; either way no source has its own lag.
    assert getattr(config, "cycle_lag_hours_by_source", {}) == {}


# --- 2.3 / 2.6 the pass evidence --------------------------------------------


def _evidence(tmp_path: Path, by_source: Mapping[str, int] | None) -> dict[str, Any]:
    scheduler = _scheduler(tmp_path, now=NOW_GFS_ONLY, by_source=by_source)
    return scheduler._base_evidence("pass-3519", NOW_GFS_ONLY)


def test_evidence_records_the_per_source_lag_next_to_the_shared_one(tmp_path: Path) -> None:
    evidence = _evidence(tmp_path, {"GFS": 8})

    # The shared lag gives the recorded window: end = started_at - 10h, start = end - 24h.
    assert list(evidence["cycle_window"].items()) == [
        ("start_time_utc", "2026-05-20T10:30:00Z"),
        ("end_time_utc", "2026-05-21T10:30:00Z"),
        ("lookback_hours", 24),
        ("cycle_lag_hours", 10),
        ("cycle_lag_hours_by_source", {"gfs": 8}),
        ("max_cycles_per_source", 8),
    ]
    runtime_keys = list(evidence["runtime_config"])
    lag_index = runtime_keys.index("cycle_lag_hours")
    assert runtime_keys[lag_index - 1 : lag_index + 3] == [
        "lookback_hours",
        "cycle_lag_hours",
        "cycle_lag_hours_by_source",
        "max_cycles_per_source",
    ]
    assert evidence["runtime_config"]["cycle_lag_hours"] == 10
    assert evidence["runtime_config"]["cycle_lag_hours_by_source"] == {"gfs": 8}
    assert json.loads(json.dumps(evidence["cycle_window"])) == evidence["cycle_window"]


def test_without_a_per_source_key_the_evidence_carries_no_new_key(tmp_path: Path) -> None:
    evidence = _evidence(tmp_path, None)

    assert list(evidence["cycle_window"]) == [
        "start_time_utc",
        "end_time_utc",
        "lookback_hours",
        "cycle_lag_hours",
        "max_cycles_per_source",
    ]
    assert "cycle_lag_hours_by_source" not in evidence["runtime_config"]
    runtime_keys = list(evidence["runtime_config"])
    lag_index = runtime_keys.index("cycle_lag_hours")
    assert runtime_keys[lag_index - 1 : lag_index + 2] == [
        "lookback_hours",
        "cycle_lag_hours",
        "max_cycles_per_source",
    ]


# --- 2.6 no key: discovery floors exactly as before -------------------------


def test_without_a_per_source_key_discovery_makes_the_same_floor_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduler = _scheduler(tmp_path, now=NOW_GFS_ONLY, by_source=None)
    calls: list[tuple[datetime, tuple[str, ...]]] = []
    original = scheduler_module._floor_to_source_cycle_boundary

    def recording_floor(value: datetime, sources: Sequence[str], **kwargs: Any) -> datetime:
        calls.append((value, tuple(sources)))
        return original(value, sources, **kwargs)

    monkeypatch.setattr(scheduler_module, "_floor_to_source_cycle_boundary", recording_floor)

    windows, _selected, _evidence = _discover(scheduler, monkeypatch, NOW_GFS_ONLY)

    shared_end = _dt("2026-05-21T06:00:00Z")
    assert calls == [
        (NOW_GFS_ONLY - timedelta(hours=10), ("gfs", "IFS")),
        (shared_end - timedelta(hours=24), ("gfs", "IFS")),
    ]
    assert windows == {"gfs": (BOTTOM, shared_end), "IFS": (BOTTOM, shared_end)}


# --- 2.10 a visible cycle whose raw data is incomplete is deferred -----------
#
# Discovery reads the real NFS raw manifest (``NHMS_SCHEDULER_REQUIRE_NFS_RAW_MANIFEST``):
# GFS cycle ``T`` has a manifest whose raw file is not there yet, so its readiness
# is ``invalid`` / ``raw_files_missing`` and the discovery is unavailable.  On the
# {0, 12} grid with lookback 0 the GFS window at ``NOW_GFS_ONLY`` is
# [00:00Z, 12:00Z] under its own lag 8 and [00:00Z, 00:00Z] under the shared 10,
# so ``T`` is visible only through the per-source lag.  The expected decision is
# not typed in: it is what the same fixture gets today under the shared lag alone,
# at ``NOW_BOTH``.


def _raw_manifest_roots(monkeypatch: pytest.MonkeyPatch, root: Path) -> dict[str, Path]:
    roots, _paths = _db_free_pass_env(monkeypatch, root, generated_at=NOW_GFS_ONLY)
    monkeypatch.setenv("NHMS_SCHEDULER_REQUIRE_NFS_RAW_MANIFEST", "true")
    _write_db_free_raw_manifest_fixture(roots, source_id="gfs", cycle_time=T, write_raw_files=False)
    return roots


def _raw_manifest_pass(
    roots: Mapping[str, Path],
    *,
    now: datetime,
    by_source: Mapping[str, int] | None,
    backfill_enabled: bool,
) -> dict[str, Any]:
    config = _config(
        roots["workspace_root"],
        db_free=True,
        now=now,
        sources=("gfs",),
        allowed_cycle_hours_utc=(0, 12),
        lookback_hours=0,
        cycle_lag_hours=10,
        cycle_lag_hours_by_source=dict(by_source or {}),
        max_cycles_per_source=1,
        backfill_enabled=backfill_enabled,
    )
    scheduler = ProductionScheduler(
        config,
        registry=FakeRegistry([_model("model_a", "basin_a")]),
        adapters={"gfs": FakeAdapter("gfs", [])},
    )
    return scheduler.run_once().evidence


def _decision_for_t(evidence: Mapping[str, Any]) -> dict[str, Any]:
    cycle = _iso(T)
    return {
        "planned": [item["candidate_id"] for item in evidence["candidates"] if item["cycle_time_utc"] == cycle],
        "blocked": [
            item.get("reason") for item in evidence["blocked_candidates"] if item.get("cycle_time_utc") == cycle
        ],
        "source_cycle": [
            {
                key: item.get(key)
                for key in ("available", "status", "reason", "selection_status", "selection_reason")
            }
            for item in evidence["source_cycles"]
            if item.get("source_id") == "gfs" and item.get("cycle_time_utc") == cycle
        ],
    }


@pytest.mark.parametrize(
    ("backfill_enabled", "named_decision"),
    [
        # legacy leg: no available cycle, so the unavailable one is selected and
        # its candidate is blocked by the discovery reason.
        pytest.param(False, {"blocked": ["nfs_raw_manifest_raw_files_missing"]}, id="legacy"),
        # backfill leg: an unavailable gap never takes the execution slot.
        pytest.param(
            True,
            {"selection_reason": "source_cycle_unavailable_does_not_consume_source_budget"},
            id="backfill",
        ),
    ],
)
def test_a_cycle_visible_only_through_its_own_lag_with_incomplete_raw_data_is_deferred(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    backfill_enabled: bool,
    named_decision: dict[str, Any],
) -> None:
    today_roots = _raw_manifest_roots(monkeypatch, tmp_path / "shared-lag-only")
    today = _decision_for_t(
        _raw_manifest_pass(today_roots, now=NOW_BOTH, by_source=None, backfill_enabled=backfill_enabled)
    )
    roots = _raw_manifest_roots(monkeypatch, tmp_path / "per-source-lag")

    deferred = _decision_for_t(
        _raw_manifest_pass(roots, now=NOW_GFS_ONLY, by_source={"gfs": 8}, backfill_enabled=backfill_enabled)
    )

    assert deferred == today
    assert deferred["planned"] == []
    assert [entry["available"] for entry in deferred["source_cycle"]] == [False]
    if "blocked" in named_decision:
        assert deferred["blocked"] == named_decision["blocked"]
    else:
        assert deferred["blocked"] == []
        assert [entry["selection_reason"] for entry in deferred["source_cycle"]] == [
            named_decision["selection_reason"]
        ]

    # A later pass, still before T + shared lag, once the raw file has landed.
    _write_db_free_raw_manifest_fixture(roots, source_id="gfs", cycle_time=T, write_raw_files=True)
    later = _decision_for_t(
        _raw_manifest_pass(
            roots,
            now=NOW_GFS_ONLY + timedelta(hours=1),
            by_source={"gfs": 8},
            backfill_enabled=backfill_enabled,
        )
    )

    assert later["planned"] == ["gfs:2026-05-21T12:00:00Z:model_a:forecast_gfs_deterministic"]
    assert later["blocked"] == []
    assert [entry["available"] for entry in later["source_cycle"]] == [True]
