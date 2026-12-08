"""``scripts/node27_download_health_alert.py`` (#3534).

Per source the probe checks (A) the download unit has not been in a running
state for at least the run maximum (default 90 min) and (B) the newest allowed
raw cycle whose deadline (cycle time + 10 h GFS / 12 h IFS) has passed is ready
by the scheduler's raw-manifest readiness rule. Exit 1 = a due breach, exit 0 =
nothing due, exit 2 = the probe could not see (state untouched).

Seams: ``main(argv, now=..., monotonic=..., systemctl=..., readiness=...,
env=...)``. Expected values come from the fixture
(``openspec/changes/archive/2026-12-07-add-node27-download-health-alert/design.md``),
hand-computed cycle arithmetic, and the runner's own parsing functions as the
parity oracle -- not from the implementation. The only process any test starts
is the fake ``systemctl`` shell shim under ``tmp_path``; nothing mails.
"""

from __future__ import annotations

import ast
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts import node27_download_cycles as runner
from scripts import node27_download_health_alert as alert
from tests.test_node27_download_cycles import _write_complete_cycle
from tests.test_source_cycle_raw_manifest import _write_manifest

_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT_PATH = _ROOT / "scripts/node27_download_health_alert.py"
_SERVICE_PATH = _ROOT / "infra/systemd/nhms-node27-download-health-alert.service"
_TIMER_PATH = _ROOT / "infra/systemd/nhms-node27-download-health-alert.timer"
_ENV_EXAMPLE_PATH = _ROOT / "infra/env/node27-download-health-alert.example"
_DOWNLOAD_TEMPLATE_PATH = _ROOT / "infra/env/node27-download.example"
_DOWNLOAD_SERVICE_PATH = _ROOT / "infra/systemd/nhms-node27-download@.service"

#: 2026-12-06 14:10Z: IFS stuck since 08:25Z. Due cycles: GFS 10 h -> 2026120600
#: (reference 04:10Z), IFS 12 h -> 2026120600 (reference 02:10Z).
T0 = datetime(2026, 12, 6, 14, 10, tzinfo=UTC)
MONO_US = 100_000_000_000  # the monotonic clock, in microseconds
SECRET = "FAKEPASS0000"
DSN_LINE = f"DATABASE_URL=postgresql://user:{SECRET}@host/db"
UNIT = {"GFS": "nhms-node27-download@GFS.service", "IFS": "nhms-node27-download@IFS.service"}
UNIT["autopipe"] = "nhms-node27-autopipe.service"  # #3557: FakeSystemctl(autopipe=...)
PROPERTIES = "LoadState,ActiveState,SubState,InactiveExitTimestampMonotonic"
MUTATION_VERBS = re.compile(r"\b(start|stop|enable|disable|restart|reload|daemon-reload)\b", re.IGNORECASE)


def _mono() -> float:
    return MONO_US / 1_000_000


def _running(minutes: float, *, active_state: str = "activating") -> dict[str, str]:
    began = MONO_US - round(minutes * 60_000_000)
    return {
        "LoadState": "loaded",
        "ActiveState": active_state,
        "SubState": "start",
        "InactiveExitTimestampMonotonic": str(began),
    }


def _idle(active_state: str = "inactive") -> dict[str, str]:
    return {
        "LoadState": "loaded",
        "ActiveState": active_state,
        "SubState": "dead",
        "InactiveExitTimestampMonotonic": str(MONO_US - 3_600_000_000),
    }


class FakeSystemctl:
    """Answers per unit; an exception instance is raised instead of answered."""

    def __init__(self, **answers: Any) -> None:
        self.answers = {UNIT[source]: answer for source, answer in answers.items()}
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def __call__(self, unit: str, properties: Sequence[str]) -> Mapping[str, str]:
        self.calls.append((unit, tuple(properties)))
        answer = self.answers.get(unit, _idle())
        if isinstance(answer, BaseException):
            raise answer
        return answer


class FakeReadiness:
    """Records every call; answers ``ready`` unless told otherwise per source."""

    def __init__(self, **answers: Any) -> None:
        self.answers = answers
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any) -> Mapping[str, Any]:
        self.calls.append(kwargs)
        answer = self.answers.get(kwargs["source_id"], {"status": "ready", "reason": None})
        if isinstance(answer, BaseException):
            raise answer
        return answer


def _download_env_text(root: Path | str, **lines: str | None) -> str:
    entries: dict[str, str | None] = {
        "OBJECT_STORE_ROOT": f"OBJECT_STORE_ROOT={root}",
        "OBJECT_STORE_PREFIX": "OBJECT_STORE_PREFIX=s3://nhms",
        "NODE27_DOWNLOAD_CYCLE_DELAY_HOURS": "NODE27_DOWNLOAD_CYCLE_DELAY_HOURS=8",
        "NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_GFS": "NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_GFS=6",
        "NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC": "NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC=0,12",
    }
    entries.update(lines)
    body = [DSN_LINE, "NHMS_NODE27_DOWNLOAD_ROLE=node27_data_plane_download"]
    body.extend(line for line in entries.values() if line is not None)
    return "\n".join(body) + "\n"


def _write_download_env(tmp_path: Path, text: str | None = None, **lines: str | None) -> Path:
    path = tmp_path / "node27-download.env"
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text if text is not None else _download_env_text(tmp_path / "object-store", **lines))
    return path


def _state_path(tmp_path: Path) -> Path:
    return tmp_path / "state" / "state.json"


def _env(tmp_path: Path, **overrides: str) -> dict[str, str]:
    env = {
        "NHMS_DOWNLOAD_HEALTH_STATE_PATH": str(_state_path(tmp_path)),
        "NHMS_DOWNLOAD_HEALTH_DOWNLOAD_ENV_FILE": str(tmp_path / "node27-download.env"),
    }
    env.update(overrides)
    return env


def _run(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    now: datetime = T0,
    systemctl: Callable[..., Any] | None = None,
    readiness: Callable[..., Any] | None = None,
    monotonic: Callable[[], float] = _mono,
    write_env: bool = True,
    **env_overrides: str,
) -> tuple[int, list[str]]:
    if write_env and not (tmp_path / "node27-download.env").exists():
        _write_download_env(tmp_path)
    rc = alert.main(
        [],
        now=now,
        monotonic=monotonic,
        systemctl=systemctl if systemctl is not None else FakeSystemctl(),
        readiness=readiness if readiness is not None else FakeReadiness(),
        env=_env(tmp_path, **env_overrides),
    )
    captured = capsys.readouterr()
    assert captured.err == ""
    return rc, captured.out.splitlines()


def _state(tmp_path: Path) -> dict[str, Any]:
    return json.loads(_state_path(tmp_path).read_text(encoding="utf-8"))


def _verdict(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith("VERDICT:")]


def _assert_verdict_last(lines: list[str]) -> None:
    tail = lines[-len(_verdict(lines)) :]
    assert tail == _verdict(lines), lines
    assert lines[-1] == "VERDICT: runbook=docs/runbooks/production-ops/download-health-alert.md"
    assert len(lines) <= 24


# ---------------------------------------------------------------------------
# 2.1 The 2026-12-06 geometry.
# ---------------------------------------------------------------------------


def test_the_2026_12_06_geometry_names_ifs_its_run_time_and_the_maximum(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    systemctl = FakeSystemctl(IFS=_running(345), GFS=_idle())

    rc, lines = _run(tmp_path, capsys, systemctl=systemctl)

    assert rc == 1
    assert lines == [
        "download-health: source=IFS check=run state=activating run_minutes=345 max_minutes=90 result=BREACH",
        "download-health: source=IFS check=cycle cycle=2026120600 deadline_hours=12 readiness=ready result=ok",
        "download-health: source=GFS check=run state=inactive result=ok",
        "download-health: source=GFS check=cycle cycle=2026120600 deadline_hours=10 readiness=ready result=ok",
        "download-health: unit=autopipe check=run state=inactive result=ok",
        "VERDICT: FAIL breaching=run_too_long:IFS due=run_too_long:IFS",
        "VERDICT: runbook=docs/runbooks/production-ops/download-health-alert.md",
    ]
    _assert_verdict_last(lines)
    assert _state(tmp_path) == {
        "schema_version": 1,
        "breaches": {
            "run_too_long:IFS": {"first_observed_at": "2026-12-06T14:10:00Z", "last_alerted_at": "2026-12-06T14:10:00Z"}
        },
    }


# ---------------------------------------------------------------------------
# 2.2 (A) edges.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("minutes", "expected_rc"), [(89.9, 0), (90.0, 1)])
def test_the_run_maximum_is_inclusive(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], minutes: float, expected_rc: int
) -> None:
    rc, lines = _run(tmp_path, capsys, systemctl=FakeSystemctl(GFS=_running(minutes)))

    assert rc == expected_rc
    result = "BREACH" if expected_rc else "ok"
    assert (
        f"download-health: source=GFS check=run state=activating run_minutes={alert._number(minutes)} "
        f"max_minutes=90 result={result}"
    ) in lines


def test_the_per_source_maximum_overrides_the_shared_one(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    systemctl = FakeSystemctl(GFS=_running(45), IFS=_running(45))

    rc, lines = _run(
        tmp_path,
        capsys,
        systemctl=systemctl,
        NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES="60",
        NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES_IFS="30",
    )

    assert rc == 1
    assert "download-health: source=IFS check=run state=activating run_minutes=45 max_minutes=30 result=BREACH" in lines
    assert "download-health: source=GFS check=run state=activating run_minutes=45 max_minutes=60 result=ok" in lines
    assert _verdict(lines)[0] == "VERDICT: FAIL breaching=run_too_long:IFS due=run_too_long:IFS"


@pytest.mark.parametrize("state", ["inactive", "failed"])
def test_a_unit_that_is_not_running_passes_check_a(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    rc, lines = _run(tmp_path, capsys, systemctl=FakeSystemctl(GFS=_idle(state), IFS=_idle(state)))

    assert rc == 0
    assert f"download-health: source=GFS check=run state={state} result=ok" in lines
    assert _verdict(lines)[0] == "VERDICT: OK"


@pytest.mark.parametrize("state", ["activating", "active", "deactivating", "reloading"])
def test_every_running_state_counts_as_running(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    rc, lines = _run(tmp_path, capsys, systemctl=FakeSystemctl(GFS=_running(120, active_state=state)))

    assert rc == 1
    assert f"download-health: source=GFS check=run state={state} run_minutes=120 max_minutes=90 result=BREACH" in lines


def test_a_maximum_of_zero_makes_any_running_unit_a_breach(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    systemctl = FakeSystemctl(GFS=_running(0.01), IFS=_idle())

    rc, lines = _run(tmp_path, capsys, systemctl=systemctl, NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES="0")

    assert rc == 1
    assert _verdict(lines)[0] == "VERDICT: FAIL breaching=run_too_long:GFS due=run_too_long:GFS"
    assert "download-health: source=IFS check=run state=inactive result=ok" in lines


def test_a_long_run_is_a_breach_whatever_its_cause(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The stated reading of the issue's acceptance bullet 3: a GFS run that has
    waited 120 minutes for NOMADS is past the plain run-time limit and mails."""
    rc, lines = _run(tmp_path, capsys, systemctl=FakeSystemctl(GFS=_running(120)))

    assert rc == 1
    assert (
        "download-health: source=GFS check=run state=activating run_minutes=120 max_minutes=90 result=BREACH"
    ) in lines


# ---------------------------------------------------------------------------
# 2.3 (B) the due cycle and its readiness.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("now", "hours", "deadline", "expected"),
    [
        # exactly at the deadline: 12Z + 10 h = 22:00Z
        (datetime(2026, 12, 6, 22, 0, tzinfo=UTC), "0,12", "10", datetime(2026, 12, 6, 12, tzinfo=UTC)),
        # one second before it: still the 00Z cycle
        (datetime(2026, 12, 6, 21, 59, 59, tzinfo=UTC), "0,12", "10", datetime(2026, 12, 6, 0, tzinfo=UTC)),
        # a newer allowed cycle (12Z) exists but is not due yet
        (datetime(2026, 12, 6, 16, 0, tzinfo=UTC), "0,12", "10", datetime(2026, 12, 6, 0, tzinfo=UTC)),
        (datetime(2026, 12, 6, 16, 0, tzinfo=UTC), "0,6,12,18", "10", datetime(2026, 12, 6, 6, tzinfo=UTC)),
        # across midnight UTC: the reference falls on the day before
        (datetime(2026, 12, 7, 9, 0, tzinfo=UTC), "0,12", "10", datetime(2026, 12, 6, 12, tzinfo=UTC)),
        (datetime(2026, 12, 7, 1, 0, tzinfo=UTC), "0,12", "2", datetime(2026, 12, 6, 12, tzinfo=UTC)),
        (datetime(2026, 12, 7, 5, 0, tzinfo=UTC), "0,6,12,18", "12", datetime(2026, 12, 6, 12, tzinfo=UTC)),
        # the reference's own date has no allowed hour early enough -> the day before
        (datetime(2026, 12, 7, 21, 0, tzinfo=UTC), "12", "10", datetime(2026, 12, 6, 12, tzinfo=UTC)),
        # a deadline longer than the cycle spacing
        (datetime(2026, 12, 7, 20, 0, tzinfo=UTC), "0,12", "30", datetime(2026, 12, 6, 12, tzinfo=UTC)),
        (datetime(2026, 12, 7, 17, 59, tzinfo=UTC), "0,12", "30", datetime(2026, 12, 6, 0, tzinfo=UTC)),
        # unsorted and duplicated hours read like the runner reads them
        (datetime(2026, 12, 6, 23, 0, tzinfo=UTC), "18,6,6,0,12", "4", datetime(2026, 12, 6, 18, tzinfo=UTC)),
    ],
)
def test_the_due_cycle_is_the_newest_allowed_cycle_past_its_deadline(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    now: datetime,
    hours: str,
    deadline: str,
    expected: datetime,
) -> None:
    _write_download_env(
        tmp_path,
        NODE27_DOWNLOAD_CYCLE_DELAY_HOURS="NODE27_DOWNLOAD_CYCLE_DELAY_HOURS=1",
        NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_GFS=None,
        NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC=f"NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC={hours}",
    )
    readiness = FakeReadiness()

    rc, lines = _run(
        tmp_path,
        capsys,
        now=now,
        readiness=readiness,
        NHMS_DOWNLOAD_HEALTH_SOURCES="GFS",
        NHMS_DOWNLOAD_HEALTH_CYCLE_DEADLINE_HOURS_GFS=deadline,
    )

    assert rc == 0
    assert [call["cycle_time"] for call in readiness.calls] == [expected]
    assert f"cycle={expected:%Y%m%d%H}" in lines[1]


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        ("missing", "manifest_not_found"),
        ("invalid", "raw_files_missing"),
        ("missing", "object_store_root_missing"),
        ("invalid", "object_store_root_unreadable"),
        ("invalid", "raw_files_empty"),
    ],
)
def test_a_due_cycle_that_is_not_ready_is_a_breach(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], status: str, reason: str
) -> None:
    readiness = FakeReadiness(IFS={"status": status, "reason": reason})

    rc, lines = _run(tmp_path, capsys, readiness=readiness)

    assert rc == 1
    assert (
        f"download-health: source=IFS check=cycle cycle=2026120600 deadline_hours=12 "
        f"readiness={status} reason={reason} result=BREACH"
    ) in lines
    assert _verdict(lines)[0] == (
        "VERDICT: FAIL breaching=cycle_incomplete:IFS:2026120600 due=cycle_incomplete:IFS:2026120600"
    )


def test_a_ready_due_cycle_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, lines = _run(tmp_path, capsys)

    assert rc == 0
    assert (
        "download-health: source=GFS check=cycle cycle=2026120600 deadline_hours=10 readiness=ready result=ok"
    ) in lines
    assert _verdict(lines)[0] == "VERDICT: OK"


#: With the GFS deadline at 10 h, 2026-06-27T00:00Z has the due cycle
#: 2026062612 -- the cycle `_write_manifest` builds.
REAL_NOW = datetime(2026, 6, 27, 0, 0, tzinfo=UTC)


def _real_store_run(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    prefix_line: str | None = "OBJECT_STORE_PREFIX=s3://nhms",
    sources: str = "GFS",
    now: datetime = REAL_NOW,
    systemctl: FakeSystemctl | None = None,
) -> tuple[int, list[str]]:
    _write_download_env(tmp_path, OBJECT_STORE_PREFIX=prefix_line)
    rc = alert.main(
        [],
        now=now,
        monotonic=_mono,
        systemctl=systemctl if systemctl is not None else FakeSystemctl(),
        readiness=None,  # the real nfs_raw_manifest_readiness
        env=_env(tmp_path, NHMS_DOWNLOAD_HEALTH_SOURCES=sources),
    )
    return rc, capsys.readouterr().out.splitlines()


def _tree_snapshot(root: Path) -> dict[str, tuple[str, int, int, str]]:
    """Every path under ``root``: kind, size, mtime_ns and a content digest (files)."""
    snapshot: dict[str, tuple[str, int, int, str]] = {}
    for path in sorted([root, *root.rglob("*")]):
        info = path.lstat()
        if path.is_file():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            snapshot[str(path.relative_to(root))] = ("file", info.st_size, info.st_mtime_ns, digest)
        else:
            snapshot[str(path.relative_to(root))] = ("dir", info.st_size, info.st_mtime_ns, "")
    return snapshot


def _assert_store_untouched_by(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], **run_kwargs: Any
) -> tuple[int, list[str]]:
    root = tmp_path / "object-store"
    assert not _state_path(tmp_path).is_relative_to(root)
    before = _tree_snapshot(root)
    rc, lines = _real_store_run(tmp_path, capsys, **run_kwargs)
    assert _tree_snapshot(root) == before
    return rc, lines


def test_real_readiness_an_empty_object_store_is_a_breach(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "object-store").mkdir()

    rc, lines = _assert_store_untouched_by(tmp_path, capsys)

    assert rc == 1
    assert "readiness=missing reason=manifest_not_found result=BREACH" in lines[1]
    assert _verdict(lines)[0].startswith("VERDICT: FAIL breaching=cycle_incomplete:GFS:2026062612 ")


def test_real_readiness_a_missing_object_store_root_is_a_breach(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, lines = _real_store_run(tmp_path, capsys)

    assert rc == 1
    assert "readiness=missing reason=object_store_root_missing result=BREACH" in lines[1]


def test_real_readiness_a_manifest_whose_files_are_absent_is_a_breach(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "object-store"
    _write_manifest(root, source_id="gfs", cycle="2026062612")
    (root / "raw/gfs/2026062612/file-a.grib2").unlink()

    rc, lines = _assert_store_untouched_by(tmp_path, capsys)

    assert rc == 1
    assert "readiness=invalid reason=raw_files_missing result=BREACH" in lines[1]


def test_real_readiness_a_complete_cycle_with_the_prefix_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_manifest(tmp_path / "object-store", source_id="gfs", cycle="2026062612")

    rc, lines = _assert_store_untouched_by(tmp_path, capsys)

    assert rc == 0, lines
    assert (
        "download-health: source=GFS check=cycle cycle=2026062612 deadline_hours=10 readiness=ready result=ok"
    ) in lines


def test_real_readiness_the_same_cycle_without_the_prefix_key_is_a_uri_mismatch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The runner passes `OBJECT_STORE_PREFIX or ""` too, so it would see the same."""
    _write_manifest(tmp_path / "object-store", source_id="gfs", cycle="2026062612")

    rc, lines = _real_store_run(tmp_path, capsys, prefix_line=None)

    assert rc == 1
    assert "readiness=invalid reason=manifest_uri_mismatch result=BREACH" in lines[1]


def test_real_readiness_a_missing_root_breaches_every_source_and_dedups(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec: object-store root unreadable -> every source's due cycle incomplete, deduped.
    GFS 10 h and IFS 12 h both put the due cycle of 2026-06-27T00:00Z at 2026062612."""
    keys = "cycle_incomplete:GFS:2026062612,cycle_incomplete:IFS:2026062612"

    rc, lines = _real_store_run(tmp_path, capsys, sources="GFS,IFS")

    assert rc == 1
    assert _verdict(lines)[0] == f"VERDICT: FAIL breaching={keys} due={keys}"
    assert sum("readiness=missing reason=object_store_root_missing result=BREACH" in line for line in lines) == 2

    rc, lines = _real_store_run(tmp_path, capsys, sources="GFS,IFS", now=REAL_NOW + timedelta(minutes=30))

    assert rc == 0
    assert _verdict(lines)[0] == f"VERDICT: OK suppressed={keys} realert_hours=6"


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads a mode-000 directory anyway")
def test_real_readiness_an_unreadable_root_breaches_every_source_and_dedups(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    keys = "cycle_incomplete:GFS:2026062612,cycle_incomplete:IFS:2026062612"
    root = tmp_path / "object-store"
    _write_manifest(root, source_id="gfs", cycle="2026062612")
    root.chmod(0o000)
    try:
        rc, lines = _real_store_run(tmp_path, capsys, sources="GFS,IFS")
        rc_again, lines_again = _real_store_run(
            tmp_path, capsys, sources="GFS,IFS", now=REAL_NOW + timedelta(minutes=30)
        )
    finally:
        root.chmod(0o700)

    assert rc == 1
    assert _verdict(lines)[0] == f"VERDICT: FAIL breaching={keys} due={keys}"
    assert sum("readiness=invalid reason=object_store_root_unreadable result=BREACH" in line for line in lines) == 2
    assert rc_again == 0
    assert _verdict(lines_again)[0] == f"VERDICT: OK suppressed={keys} realert_hours=6"


@pytest.mark.parametrize(
    ("answer", "expected_rc", "expected_verdict"),
    [
        (
            {"status": "missing", "reason": "manifest_not_found"},
            1,
            "VERDICT: FAIL breaching=cycle_incomplete:GFS:2026120600 due=cycle_incomplete:GFS:2026120600",
        ),
        ({"status": "ready", "reason": None}, 0, "VERDICT: OK"),
    ],
    ids=["cycle-not-ready", "cycle-ready"],
)
def test_a_failed_unit_leaves_the_decision_to_check_b(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    answer: dict[str, Any],
    expected_rc: int,
    expected_verdict: str,
) -> None:
    rc, lines = _run(
        tmp_path,
        capsys,
        systemctl=FakeSystemctl(GFS=_idle("failed"), IFS=_idle("failed")),
        readiness=FakeReadiness(GFS=answer),
    )

    assert rc == expected_rc
    assert "download-health: source=GFS check=run state=failed result=ok" in lines
    assert _verdict(lines)[0] == expected_verdict


def test_the_readiness_call_has_exactly_the_runners_arguments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    probe_readiness = FakeReadiness()
    _run(tmp_path, capsys, readiness=probe_readiness, NHMS_DOWNLOAD_HEALTH_SOURCES="GFS")
    runner_calls: list[dict[str, Any]] = []

    def record(**kwargs: Any) -> dict[str, Any]:
        runner_calls.append(kwargs)
        return {"status": "ready", "reason": None}

    monkeypatch.setattr(runner, "nfs_raw_manifest_readiness", record)
    runner._raw_cycle_readiness(
        Path(str(tmp_path / "object-store")),
        "GFS",
        datetime(2026, 12, 6, 0, tzinfo=UTC),
        object_store_prefix="s3://nhms",
    )

    assert probe_readiness.calls == runner_calls
    assert [{name: type(value) for name, value in call.items()} for call in probe_readiness.calls] == [
        {name: type(value) for name, value in call.items()} for call in runner_calls
    ]


# ---------------------------------------------------------------------------
# 2.4 Dedup across ticks.
# ---------------------------------------------------------------------------


def test_a_persistent_breach_mails_once_per_realert_interval_and_clears(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stuck = FakeSystemctl(IFS=_running(345))

    rc, _ = _run(tmp_path, capsys, now=T0, systemctl=stuck)
    assert rc == 1
    first = {"first_observed_at": "2026-12-06T14:10:00Z", "last_alerted_at": "2026-12-06T14:10:00Z"}
    assert _state(tmp_path)["breaches"] == {"run_too_long:IFS": first}

    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(minutes=30), systemctl=stuck)
    assert rc == 0
    assert _verdict(lines)[0] == "VERDICT: OK suppressed=run_too_long:IFS realert_hours=6"
    assert _state(tmp_path)["breaches"] == {"run_too_long:IFS": first}

    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(hours=6), systemctl=stuck)
    assert rc == 1
    assert _verdict(lines)[0] == "VERDICT: FAIL breaching=run_too_long:IFS due=run_too_long:IFS"
    assert _state(tmp_path)["breaches"] == {
        "run_too_long:IFS": {"first_observed_at": "2026-12-06T14:10:00Z", "last_alerted_at": "2026-12-06T20:10:00Z"}
    }

    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(hours=6, minutes=30), systemctl=FakeSystemctl())
    assert rc == 0
    assert _verdict(lines)[0] == "VERDICT: OK"
    assert _state(tmp_path)["breaches"] == {}

    rc, _ = _run(tmp_path, capsys, now=T0 + timedelta(hours=7), systemctl=stuck)
    assert rc == 1
    assert _state(tmp_path)["breaches"] == {
        "run_too_long:IFS": {"first_observed_at": "2026-12-06T21:10:00Z", "last_alerted_at": "2026-12-06T21:10:00Z"}
    }


def test_cycle_incomplete_moves_to_the_next_due_cycle(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = FakeReadiness(GFS={"status": "missing", "reason": "manifest_not_found"})

    rc, _ = _run(tmp_path, capsys, now=datetime(2026, 12, 6, 22, 30, tzinfo=UTC), readiness=missing)
    assert rc == 1
    assert list(_state(tmp_path)["breaches"]) == ["cycle_incomplete:GFS:2026120612"]

    rc, lines = _run(tmp_path, capsys, now=datetime(2026, 12, 7, 10, 0, tzinfo=UTC), readiness=missing)
    assert rc == 1
    assert _verdict(lines)[0] == (
        "VERDICT: FAIL breaching=cycle_incomplete:GFS:2026120700 due=cycle_incomplete:GFS:2026120700"
    )
    assert list(_state(tmp_path)["breaches"]) == ["cycle_incomplete:GFS:2026120700"]


def test_of_two_breaches_only_the_due_one_is_listed_as_due(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    stuck = FakeSystemctl(IFS=_running(345))
    rc, _ = _run(tmp_path, capsys, now=T0, systemctl=stuck)
    assert rc == 1

    missing = FakeReadiness(GFS={"status": "missing", "reason": "manifest_not_found"})
    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(minutes=30), systemctl=stuck, readiness=missing)

    assert rc == 1
    assert _verdict(lines)[0] == (
        "VERDICT: FAIL breaching=cycle_incomplete:GFS:2026120600,run_too_long:IFS "
        "due=cycle_incomplete:GFS:2026120600"
    )
    assert _state(tmp_path)["breaches"]["run_too_long:IFS"]["last_alerted_at"] == "2026-12-06T14:10:00Z"


def test_the_realert_knob_sets_when_a_lasting_breach_is_due_again(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stuck = FakeSystemctl(IFS=_running(345))

    rc, _ = _run(tmp_path, capsys, now=T0, systemctl=stuck, NHMS_DOWNLOAD_HEALTH_REALERT_HOURS="1")
    assert rc == 1

    rc, lines = _run(
        tmp_path, capsys, now=T0 + timedelta(minutes=59), systemctl=stuck, NHMS_DOWNLOAD_HEALTH_REALERT_HOURS="1"
    )
    assert rc == 0
    assert _verdict(lines)[0] == "VERDICT: OK suppressed=run_too_long:IFS realert_hours=1"

    rc, lines = _run(
        tmp_path, capsys, now=T0 + timedelta(hours=1), systemctl=stuck, NHMS_DOWNLOAD_HEALTH_REALERT_HOURS="1"
    )
    assert rc == 1
    assert _verdict(lines)[0] == "VERDICT: FAIL breaching=run_too_long:IFS due=run_too_long:IFS"
    assert _state(tmp_path)["breaches"]["run_too_long:IFS"]["last_alerted_at"] == "2026-12-06T15:10:00Z"


def test_the_state_write_goes_through_a_replace_and_never_truncates_in_place(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    rc, _ = _run(tmp_path, capsys, now=T0, systemctl=FakeSystemctl(IFS=_running(345)))
    assert rc == 1
    before = _state_path(tmp_path).read_bytes()
    replaced: list[tuple[str, str]] = []

    def refuse(source: Any, destination: Any) -> None:
        replaced.append((str(source), str(destination)))
        raise OSError("replace refused")

    monkeypatch.setattr(alert.os, "replace", refuse)
    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(hours=7), systemctl=FakeSystemctl(GFS=_running(345)))

    assert rc == 2
    assert lines[0] == f"VERDICT: ERROR code=STATE path={_state_path(tmp_path)} reason=write:OSError"
    assert replaced == [(str(_state_path(tmp_path).with_name(".state.json.tmp")), str(_state_path(tmp_path)))]
    assert _state_path(tmp_path).read_bytes() == before
    assert sorted(path.name for path in _state_path(tmp_path).parent.iterdir()) == ["state.json", "state.json.lock"]


# ---------------------------------------------------------------------------
# 2.5 Cannot see (A): exit 2, state untouched.
# ---------------------------------------------------------------------------

PRIOR_STATE = {
    "schema_version": 1,
    "breaches": {
        "run_too_long:GFS": {"first_observed_at": "2026-12-06T13:40:00Z", "last_alerted_at": "2026-12-06T13:40:00Z"}
    },
}


def _cannot_see_twice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], **run_kwargs: Any
) -> tuple[list[str], list[str]]:
    """Run once with no state file (it stays absent) and once with one (it stays byte-identical)."""
    rc, absent_lines = _run(tmp_path, capsys, **run_kwargs)
    assert rc == 2, absent_lines
    assert not _state_path(tmp_path).exists()

    _state_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    _state_path(tmp_path).write_text(json.dumps(PRIOR_STATE), encoding="utf-8")
    before = _state_path(tmp_path).read_bytes()
    rc, present_lines = _run(tmp_path, capsys, **run_kwargs)
    assert rc == 2, present_lines
    assert _state_path(tmp_path).read_bytes() == before
    return absent_lines, present_lines


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (alert.SystemctlUnavailable("OSError"), "OSError"),
        (alert.SystemctlUnavailable("timeout"), "timeout"),
        (alert.SystemctlUnavailable("exit_1"), "exit_1"),
        ({"LoadState": "loaded", "ActiveState": "activating", "SubState": "start"}, None),
        ({**_idle(), "LoadState": "not-found"}, None),
        ({**_idle(), "ActiveState": "maintenance"}, None),
        ({**_running(10), "InactiveExitTimestampMonotonic": "0"}, None),
        ({**_running(10), "InactiveExitTimestampMonotonic": "12x"}, None),
        ({**_running(10), "InactiveExitTimestampMonotonic": ""}, None),
        ({**_running(10), "InactiveExitTimestampMonotonic": str(MONO_US + 1)}, None),
    ],
    ids=[
        "oserror",
        "timeout",
        "nonzero-exit",
        "property-missing",
        "not-found",
        "unknown-active-state",
        "began-0",
        "began-non-integer",
        "began-empty",
        "began-in-the-future",
    ],
)
def test_a_unit_the_probe_cannot_see_is_exit_2_and_leaves_the_state(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], answer: Any, reason: str | None
) -> None:
    lines, _ = _cannot_see_twice(tmp_path, capsys, systemctl=FakeSystemctl(GFS=answer))

    verdict = _verdict(lines)
    assert verdict[0].startswith(f"VERDICT: ERROR code=SYSTEMCTL unit={UNIT['GFS']} reason=")
    if reason is not None:
        assert verdict[0] == f"VERDICT: ERROR code=SYSTEMCTL unit={UNIT['GFS']} reason={reason}"
    assert not any("VERDICT: OK" in line for line in lines)
    _assert_verdict_last(lines)


def test_a_breach_beside_a_cannot_see_is_still_exit_2_and_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    systemctl = FakeSystemctl(GFS={**_idle(), "LoadState": "not-found"}, IFS=_running(345))

    lines, _ = _cannot_see_twice(tmp_path, capsys, systemctl=systemctl)

    assert (
        "download-health: source=IFS check=run state=activating run_minutes=345 max_minutes=90 result=BREACH"
    ) in lines
    assert _verdict(lines) == [
        f"VERDICT: ERROR code=SYSTEMCTL unit={UNIT['GFS']} reason=load_state:not-found",
        "VERDICT: breaching=run_too_long:IFS",
        "VERDICT: runbook=docs/runbooks/production-ops/download-health-alert.md",
    ]


def _write_shim(tmp_path: Path, *, body: str, payloads: Mapping[str, Mapping[str, str]] | None = None) -> Path:
    """A fake systemctl: logs its argument list (one `|`-joined line per call), then runs ``body``."""
    log = tmp_path / "systemctl.log"
    for source, answer in {"autopipe": _idle(), **(payloads or {})}.items():
        (tmp_path / f"show-{source}.txt").write_text("".join(f"{k}={v}\n" for k, v in answer.items()))
    script = tmp_path / "fake-systemctl"
    script.write_text(
        "#!/bin/sh\n"
        f"for arg in \"$@\"; do printf '%s|' \"$arg\" >> '{log}'; done\n"
        f"printf '\\n' >> '{log}'\n"
        'case "$3" in\n'
        f"  *@GFS.service) [ -f '{tmp_path}/show-GFS.txt' ] && cat '{tmp_path}/show-GFS.txt' ;;\n"
        f"  *@IFS.service) [ -f '{tmp_path}/show-IFS.txt' ] && cat '{tmp_path}/show-IFS.txt' ;;\n"
        f"  nhms-node27-autopipe.service) cat '{tmp_path}/show-autopipe.txt' ;;\n"
        "esac\n"
        f"{body}\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def _run_default_systemctl(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], shim: Path
) -> tuple[int, list[str]]:
    if not (tmp_path / "node27-download.env").exists():
        _write_download_env(tmp_path)
    rc = alert.main(
        [],
        now=T0,
        monotonic=_mono,
        systemctl=None,  # the real default function, against the shim
        readiness=FakeReadiness(),
        env=_env(tmp_path, NHMS_DOWNLOAD_HEALTH_SYSTEMCTL=str(shim)),
    )
    return rc, capsys.readouterr().out.splitlines()


def test_the_default_systemctl_maps_a_nonzero_exit_to_cannot_see(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shim = _write_shim(tmp_path, body="exit 3")

    rc, lines = _run_default_systemctl(tmp_path, capsys, shim)

    assert rc == 2
    assert _verdict(lines)[0] == f"VERDICT: ERROR code=SYSTEMCTL unit={UNIT['GFS']} reason=exit_3"
    assert not _state_path(tmp_path).exists()


def test_the_default_systemctl_maps_a_timeout_to_cannot_see(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(alert, "SYSTEMCTL_TIMEOUT_SECONDS", 0.2)
    shim = _write_shim(tmp_path, body="exec sleep 5")

    rc, lines = _run_default_systemctl(tmp_path, capsys, shim)

    assert rc == 2
    assert _verdict(lines)[0] == f"VERDICT: ERROR code=SYSTEMCTL unit={UNIT['GFS']} reason=timeout"
    assert not _state_path(tmp_path).exists()


def test_the_default_systemctl_maps_a_missing_binary_to_cannot_see(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, lines = _run_default_systemctl(tmp_path, capsys, tmp_path / "no-such-systemctl")

    assert rc == 2
    assert _verdict(lines)[0] == f"VERDICT: ERROR code=SYSTEMCTL unit={UNIT['GFS']} reason=FileNotFoundError"


# ---------------------------------------------------------------------------
# 2.6 Cannot see (the rest).
# ---------------------------------------------------------------------------


def test_readiness_raising_is_exit_2_readiness(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    readiness = FakeReadiness(IFS=RuntimeError("boom"))

    lines, _ = _cannot_see_twice(tmp_path, capsys, readiness=readiness)

    assert (
        "download-health: source=IFS check=cycle cycle=2026120600 deadline_hours=12 reason=RuntimeError result=ERROR"
    ) in lines
    assert _verdict(lines)[0] == "VERDICT: ERROR code=READINESS source=IFS cycle=2026120600 reason=RuntimeError"


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        json.dumps({"schema_version": 2, "breaches": {}}),
        json.dumps({"schema_version": 1, "breaches": []}),
        json.dumps(
            {"schema_version": 1, "breaches": {"run_too_long:GFS": {"first_observed_at": "2026-12-06T13:40:00Z"}}}
        ),
        json.dumps(
            {
                "schema_version": 1,
                "breaches": {"run_too_long:GFS": {"first_observed_at": 123, "last_alerted_at": "2026-12-06T13:40:00Z"}},
            }
        ),
    ],
    ids=[
        "not-json",
        "a-list",
        "wrong-schema-version",
        "breaches-not-object",
        "missing-timestamp",
        "non-string-timestamp",
    ],
)
def test_an_unusable_state_file_is_exit_2_and_not_rebuilt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    _state_path(tmp_path).parent.mkdir(parents=True)
    _state_path(tmp_path).write_text(text, encoding="utf-8")

    rc, lines = _run(tmp_path, capsys, systemctl=FakeSystemctl(IFS=_running(345)))

    assert rc == 2
    assert _verdict(lines)[0].startswith(f"VERDICT: ERROR code=STATE path={_state_path(tmp_path)} reason=unusable:")
    assert _state_path(tmp_path).read_text(encoding="utf-8") == text


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES", "-1"),
        ("NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES", "nan"),
        ("NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES", "inf"),
        ("NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES", ""),
        ("NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES", "ninety"),
        ("NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES_IFS", "-0.5"),
        ("NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES_GFS", ""),
        ("NHMS_DOWNLOAD_HEALTH_CYCLE_DEADLINE_HOURS_GFS", "0"),
        ("NHMS_DOWNLOAD_HEALTH_CYCLE_DEADLINE_HOURS_GFS", "73"),
        ("NHMS_DOWNLOAD_HEALTH_CYCLE_DEADLINE_HOURS_IFS", "nan"),
        ("NHMS_DOWNLOAD_HEALTH_CYCLE_DEADLINE_HOURS_IFS", ""),
        ("NHMS_DOWNLOAD_HEALTH_REALERT_HOURS", "0"),
        ("NHMS_DOWNLOAD_HEALTH_REALERT_HOURS", "-1"),
        ("NHMS_DOWNLOAD_HEALTH_REALERT_HOURS", "inf"),
        ("NHMS_DOWNLOAD_HEALTH_REALERT_HOURS", ""),
        ("NHMS_DOWNLOAD_HEALTH_STATE_PATH", "relative/state.json"),
        ("NHMS_DOWNLOAD_HEALTH_STATE_PATH", ""),
        ("NHMS_DOWNLOAD_HEALTH_DOWNLOAD_ENV_FILE", "node27-download.env"),
        ("NHMS_DOWNLOAD_HEALTH_SYSTEMCTL", "systemctl"),
        ("NHMS_DOWNLOAD_HEALTH_SOURCES", "GFS,XYZ"),
        ("NHMS_DOWNLOAD_HEALTH_SOURCES", ""),
    ],
)
def test_a_bad_knob_is_exit_2_config_naming_the_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], key: str, value: str
) -> None:
    rc, lines = _run(tmp_path, capsys, **{key: value})

    assert rc == 2
    assert lines[0].startswith(f"VERDICT: ERROR code=CONFIG key={key} reason=")
    _assert_verdict_last(lines)
    assert not _state_path(tmp_path).exists()


def test_a_held_lock_skips_the_tick_with_one_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _state_path(tmp_path).parent.mkdir(parents=True)
    _state_path(tmp_path).write_text(json.dumps(PRIOR_STATE), encoding="utf-8")
    before = _state_path(tmp_path).read_bytes()
    fd = os.open(str(_state_path(tmp_path)) + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rc, lines = _run(tmp_path, capsys, systemctl=FakeSystemctl(IFS=_running(345)))
    finally:
        os.close(fd)

    assert rc == 0
    assert lines == ["download-health: another pass holds the lock; tick skipped"]
    assert _state_path(tmp_path).read_bytes() == before


# ---------------------------------------------------------------------------
# 2.7 The download env file.
# ---------------------------------------------------------------------------


def _assert_no_secret(tmp_path: Path, out: list[str]) -> None:
    text = "\n".join(out)
    assert SECRET not in text
    assert "postgresql://" not in text
    if _state_path(tmp_path).exists():
        assert SECRET not in _state_path(tmp_path).read_text(encoding="utf-8")
    assert not [name for name, value in os.environ.items() if SECRET in value or SECRET in name]
    assert "DATABASE_URL" not in os.environ or SECRET not in os.environ["DATABASE_URL"]


@pytest.mark.parametrize(
    "case", ["ok", "breach", "readiness-raises-with-the-secret", "systemctl-error", "bad-shape-with-the-secret"]
)
def test_the_download_env_files_other_lines_reach_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    monkeypatch.setattr(os, "environ", dict(os.environ))
    extra = "\n".join(
        [
            f"PGPASSWORD={SECRET}",
            "export NHMS_SOMETHING_ELSE='a b'",
            "!!! not even an assignment",
            f"NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES=1 {SECRET}",
        ]
    )
    root_line = f'OBJECT_STORE_ROOT="/{SECRET}"' if case == "bad-shape-with-the-secret" else None
    _write_download_env(
        tmp_path,
        text=_download_env_text(tmp_path / "object-store", **({"OBJECT_STORE_ROOT": root_line} if root_line else {}))
        + extra
        + "\n",
    )
    systemctl = FakeSystemctl(IFS=_running(345) if case == "breach" else _idle())
    readiness = FakeReadiness()
    if case == "readiness-raises-with-the-secret":
        readiness = FakeReadiness(GFS=RuntimeError(f"postgresql://user:{SECRET}@host/db"))
    if case == "systemctl-error":
        systemctl = FakeSystemctl(GFS=alert.SystemctlUnavailable("exit_1"))

    environment_before = dict(os.environ)

    rc, lines = _run(tmp_path, capsys, systemctl=systemctl, readiness=readiness)

    assert rc == {"ok": 0, "breach": 1}.get(case, 2), lines
    _assert_no_secret(tmp_path, lines)
    # Host-independent: whatever the host exports, main added no key and changed no value.
    assert dict(os.environ) == environment_before


@pytest.mark.parametrize(
    ("root_line", "key"),
    [
        ("OBJECT_STORE_ROOT=/a\nOBJECT_STORE_ROOT=/b", "OBJECT_STORE_ROOT"),
        (f" OBJECT_STORE_ROOT=/{SECRET}", "OBJECT_STORE_ROOT"),
        (f"export OBJECT_STORE_ROOT=/{SECRET}", "OBJECT_STORE_ROOT"),
        (f"OBJECT_STORE_ROOT=/{SECRET}\r", "OBJECT_STORE_ROOT"),
        (f"OBJECT_STORE_ROOT=/{SECRET} x", "OBJECT_STORE_ROOT"),
        (f'OBJECT_STORE_ROOT="/{SECRET}"', "OBJECT_STORE_ROOT"),
        (f"OBJECT_STORE_ROOT='/{SECRET}'", "OBJECT_STORE_ROOT"),
        (f"OBJECT_STORE_ROOT=/{SECRET}$HOME", "OBJECT_STORE_ROOT"),
        (f"OBJECT_STORE_ROOT=/{SECRET}`id`", "OBJECT_STORE_ROOT"),
        (f"OBJECT_STORE_ROOT=/{SECRET}#c", "OBJECT_STORE_ROOT"),
        (f"OBJECT_STORE_ROOT=/{SECRET};x", "OBJECT_STORE_ROOT"),
        (f"OBJECT_STORE_ROOT=/{SECRET}&", "OBJECT_STORE_ROOT"),
        (f"OBJECT_STORE_ROOT=/{SECRET}|x", "OBJECT_STORE_ROOT"),
        (f"OBJECT_STORE_ROOT=/{SECRET}(x)", "OBJECT_STORE_ROOT"),
        ("OBJECT_STORE_ROOT=/a\nunset OBJECT_STORE_ROOT", "OBJECT_STORE_ROOT"),
        (f"OBJECT_STORE_ROOT=/a\nOBJECT_STORE_ROOT+={SECRET}", "OBJECT_STORE_ROOT"),
        ("OBJECT_STORE_ROOT=/a\nNHMS_OTHER=${OBJECT_STORE_ROOT}/x", "OBJECT_STORE_ROOT"),
        (f"OBJECT_STORE_ROOT=/a\nOBJECT_STORE_PREFIX=s3://{SECRET} b", "OBJECT_STORE_PREFIX"),
    ],
    ids=[
        "twice",
        "leading-space",
        "export",
        "carriage-return",
        "space",
        "double-quote",
        "single-quote",
        "dollar",
        "backtick",
        "hash",
        "semicolon",
        "ampersand",
        "pipe",
        "parenthesis",
        "unset",
        "plus-equals",
        "expansion-in-another-value",
        "prefix-space",
    ],
)
def test_a_wanted_key_in_any_other_shape_is_exit_2_naming_the_key_not_the_value(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], root_line: str, key: str
) -> None:
    _write_download_env(tmp_path, OBJECT_STORE_ROOT=root_line)

    rc, lines = _run(tmp_path, capsys)

    assert rc == 2
    assert lines[0].startswith(f"VERDICT: ERROR code=DOWNLOAD_ENV key={key} ")
    _assert_no_secret(tmp_path, lines)
    assert not _state_path(tmp_path).exists()


@pytest.mark.parametrize(
    ("lines_override", "key"),
    [
        ({"OBJECT_STORE_ROOT": None}, "OBJECT_STORE_ROOT"),
        ({"NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC": None}, "NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC"),
        ({"OBJECT_STORE_ROOT": "OBJECT_STORE_ROOT="}, "OBJECT_STORE_ROOT"),
        (
            {"NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC": "NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC="},
            "NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC",
        ),
    ],
    ids=["root-absent", "hours-absent", "root-empty", "hours-empty"],
)
def test_a_missing_or_empty_root_or_hours_is_exit_2_download_env(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], lines_override: dict[str, str | None], key: str
) -> None:
    _write_download_env(tmp_path, **lines_override)

    rc, lines = _run(tmp_path, capsys)

    assert rc == 2
    assert lines[0] == f"VERDICT: ERROR code=DOWNLOAD_ENV key={key} reason=missing_or_empty"


def test_a_missing_download_env_file_is_exit_2_download_env(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, lines = _run(tmp_path, capsys, write_env=False)

    assert rc == 2
    assert lines[0] == (
        f"VERDICT: ERROR code=DOWNLOAD_ENV path={tmp_path / 'node27-download.env'} reason=FileNotFoundError"
    )


def test_comments_and_longer_or_prefixed_names_are_not_mentions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = _download_env_text(tmp_path / "object-store") + "\n".join(
        [
            "# OBJECT_STORE_ROOT=/elsewhere",
            "   # OBJECT_STORE_ROOT=/elsewhere too",
            "XOBJECT_STORE_ROOT=/elsewhere",
            "OBJECT_STORE_ROOT_BACKUP=/elsewhere",
            "",
        ]
    )
    _write_download_env(tmp_path, text=text)
    readiness = FakeReadiness()

    rc, _ = _run(tmp_path, capsys, readiness=readiness)

    assert rc == 0
    assert {call["object_store_root"] for call in readiness.calls} == {tmp_path / "object-store"}


def test_the_shipped_download_template_is_accepted_as_it_is(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert alert.read_download_env(_DOWNLOAD_TEMPLATE_PATH) == {
        "OBJECT_STORE_ROOT": "/home/ghdc/nwm/object-store",
        "OBJECT_STORE_PREFIX": "s3://nhms",
        "NODE27_DOWNLOAD_CYCLE_DELAY_HOURS": "8",
        "NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_GFS": "6",
        "NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC": "0,12",
        "NODE27_DOWNLOAD_CONTINUITY_LOOKBACK_DAYS": "14",
    }
    readiness = FakeReadiness()

    rc, _ = _run(
        tmp_path,
        capsys,
        readiness=readiness,
        write_env=False,
        NHMS_DOWNLOAD_HEALTH_DOWNLOAD_ENV_FILE=str(_DOWNLOAD_TEMPLATE_PATH),
    )

    assert rc == 0
    assert {(c["object_store_root"], c["object_store_prefix"]) for c in readiness.calls} == {
        (Path("/home/ghdc/nwm/object-store"), "s3://nhms")
    }


@pytest.mark.parametrize("prefix_line", [None, "OBJECT_STORE_PREFIX="], ids=["absent", "empty"])
def test_an_absent_or_empty_prefix_is_the_empty_string(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], prefix_line: str | None
) -> None:
    _write_download_env(tmp_path, OBJECT_STORE_PREFIX=prefix_line)
    readiness = FakeReadiness()

    rc, _ = _run(tmp_path, capsys, readiness=readiness)

    assert rc == 0
    assert {call["object_store_prefix"] for call in readiness.calls} == {""}


def test_an_empty_per_source_delay_falls_back_to_the_shared_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_download_env(
        tmp_path,
        NODE27_DOWNLOAD_CYCLE_DELAY_HOURS="NODE27_DOWNLOAD_CYCLE_DELAY_HOURS=11",
        NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_GFS="NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_GFS=",
    )

    rc, lines = _run(tmp_path, capsys)

    assert rc == 2
    assert lines[0] == (
        "VERDICT: ERROR code=CONFIG source=GFS key=NHMS_DOWNLOAD_HEALTH_CYCLE_DEADLINE_HOURS_GFS "
        "reason=deadline_not_after_delay deadline_hours=10 delay_hours=11"
    )


@pytest.mark.parametrize(
    ("delay_lines", "deadlines", "expected_first_line"),
    [
        # delay keys absent -> the runner's 8 h; a deadline of 8 is not later
        (
            {"NODE27_DOWNLOAD_CYCLE_DELAY_HOURS": None, "NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_GFS": None},
            {"GFS": "8"},
            "VERDICT: ERROR code=CONFIG source=GFS key=NHMS_DOWNLOAD_HEALTH_CYCLE_DEADLINE_HOURS_GFS "
            "reason=deadline_not_after_delay deadline_hours=8 delay_hours=8",
        ),
        (
            {"NODE27_DOWNLOAD_CYCLE_DELAY_HOURS": None, "NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_GFS": None},
            {"GFS": "8.5"},
            None,
        ),
        # the per-source key wins: GFS 6 < 7 passes, IFS falls back to the shared 8
        ({}, {"GFS": "7"}, None),
        (
            {},
            {"IFS": "7"},
            "VERDICT: ERROR code=CONFIG source=IFS key=NHMS_DOWNLOAD_HEALTH_CYCLE_DEADLINE_HOURS_IFS "
            "reason=deadline_not_after_delay deadline_hours=7 delay_hours=8",
        ),
    ],
    ids=["absent-is-8", "absent-8-vs-8.5", "per-source-wins", "shared-for-ifs"],
)
def test_the_deadline_must_be_later_than_the_runners_delay(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    delay_lines: dict[str, str | None],
    deadlines: dict[str, str],
    expected_first_line: str | None,
) -> None:
    _write_download_env(tmp_path, **delay_lines)
    knobs = {f"NHMS_DOWNLOAD_HEALTH_CYCLE_DEADLINE_HOURS_{src}": value for src, value in deadlines.items()}

    rc, lines = _run(tmp_path, capsys, **knobs)

    if expected_first_line is None:
        assert rc == 0, lines
    else:
        assert rc == 2
        assert lines[0] == expected_first_line


DELAY_INPUTS = ["nan", "inf", "-1", "73", "1_2", "+12", "012", "", "abc", "0", "72", "7.5", "-0", "1e1", "-inf"]


def _runner_delay(env: dict[str, str]) -> timedelta | None:
    try:
        return runner._automatic_cycle_delay(env, ["GFS"])
    except (ValueError, OverflowError):
        return None


def _probe_delay(env: dict[str, str]) -> timedelta | None:
    try:
        return timedelta(hours=alert.cycle_delay_hours(env, "GFS"))
    except ValueError:
        return None


@pytest.mark.parametrize("raw", DELAY_INPUTS)
@pytest.mark.parametrize("key", ["NODE27_DOWNLOAD_CYCLE_DELAY_HOURS", "NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_GFS"])
def test_the_delay_parses_like_the_runner(raw: str, key: str) -> None:
    env = {"NODE27_DOWNLOAD_CYCLE_DELAY_HOURS": "8", key: raw}

    assert _probe_delay(env) == _runner_delay(env)


REJECTED_DELAYS = [raw for raw in DELAY_INPUTS if _runner_delay({"NODE27_DOWNLOAD_CYCLE_DELAY_HOURS": raw}) is None]


@pytest.mark.parametrize("raw", REJECTED_DELAYS)
def test_a_delay_the_runner_rejects_is_exit_2_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], raw: str
) -> None:
    _write_download_env(
        tmp_path,
        NODE27_DOWNLOAD_CYCLE_DELAY_HOURS=f"NODE27_DOWNLOAD_CYCLE_DELAY_HOURS={raw}",
        NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_GFS=None,
    )

    rc, lines = _run(tmp_path, capsys)

    assert rc == 2
    assert lines[0] == (
        "VERDICT: ERROR code=CONFIG source=GFS key=NODE27_DOWNLOAD_CYCLE_DELAY_HOURS reason=not_hours_in_0_72"
    )


HOURS_INPUTS = [
    "0,12",
    "12,0",
    "0,0,12",
    "0,6,12,18",
    "",
    ",",
    "0,,12",
    "0,24",
    "-1",
    "a",
    "0,12.5",
    "1_2",
    "+6",
    "06",
    "23",
]


@pytest.mark.parametrize("raw", HOURS_INPUTS)
def test_the_allowed_hours_parse_like_the_runner(raw: str) -> None:
    try:
        expected: tuple[int, ...] | None = runner._allowed_cycle_hours(
            {"NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC": raw}
        )
    except ValueError:
        expected = None
    try:
        actual: tuple[int, ...] | None = alert.allowed_cycle_hours(raw)
    except ValueError:
        actual = None

    assert actual == expected


@pytest.mark.parametrize("raw", ["0,24", "a", "0,12.5", ","])
def test_hours_the_runner_rejects_are_exit_2_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], raw: str
) -> None:
    _write_download_env(
        tmp_path,
        NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC=f"NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC={raw}",
    )

    rc, lines = _run(tmp_path, capsys)

    assert rc == 2
    assert lines[0] == (
        "VERDICT: ERROR code=CONFIG key=NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC reason=not_utc_hours"
    )


# ---------------------------------------------------------------------------
# 2.8 The state file.
# ---------------------------------------------------------------------------


def test_the_state_file_is_atomic_private_and_its_parent_is_created(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    deep = tmp_path / "a" / "b" / "state.json"

    rc, _ = _run(
        tmp_path, capsys, systemctl=FakeSystemctl(IFS=_running(345)), NHMS_DOWNLOAD_HEALTH_STATE_PATH=str(deep)
    )

    assert rc == 1
    assert oct(os.stat(deep).st_mode & 0o777) == "0o600"
    assert sorted(path.name for path in deep.parent.iterdir()) == ["state.json", "state.json.lock"]


def test_a_lock_file_that_cannot_be_opened_is_exit_2_state(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    locked = tmp_path / "ro"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        rc, lines = _run(tmp_path, capsys, NHMS_DOWNLOAD_HEALTH_STATE_PATH=str(locked / "state.json"))
    finally:
        locked.chmod(0o700)

    assert rc == 2
    assert lines[0] == f"VERDICT: ERROR code=STATE path={locked / 'state.json.lock'} reason=lock:PermissionError"


def test_a_state_write_that_fails_is_exit_2_state(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    parent = tmp_path / "ro"
    parent.mkdir()
    (parent / "state.json.lock").write_text("")
    parent.chmod(0o500)
    try:
        rc, lines = _run(
            tmp_path,
            capsys,
            systemctl=FakeSystemctl(IFS=_running(345)),
            NHMS_DOWNLOAD_HEALTH_STATE_PATH=str(parent / "state.json"),
        )
    finally:
        parent.chmod(0o700)

    assert rc == 2
    assert lines == [
        f"VERDICT: ERROR code=STATE path={parent / 'state.json'} reason=write:PermissionError",
        "VERDICT: runbook=docs/runbooks/production-ops/download-health-alert.md",
    ]
    assert sorted(path.name for path in parent.iterdir()) == ["state.json.lock"]


def test_the_state_knob_replaces_the_default_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    default = tmp_path / "default" / "state.json"
    monkeypatch.setattr(alert, "DEFAULT_STATE_PATH", str(default))

    rc, _ = _run(tmp_path, capsys)

    assert rc == 0
    assert _state_path(tmp_path).exists()
    assert not default.parent.exists()


def test_a_clean_first_tick_writes_an_empty_state(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, _ = _run(tmp_path, capsys)

    assert rc == 0
    assert _state(tmp_path) == {"schema_version": 1, "breaches": {}}


# ---------------------------------------------------------------------------
# 2.9 Pins: the source, the systemctl argument lists, the units, the template.
# ---------------------------------------------------------------------------


def test_the_systemctl_query_is_bounded_at_thirty_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Design rule 3: subprocess timeout 30 s, argument list, no shell."""
    seen: list[dict[str, Any]] = []

    class Completed:
        returncode = 0
        stdout = "LoadState=loaded\nActiveState=inactive\n"

    def record(argv: list[str], **kwargs: Any) -> Completed:
        seen.append({"argv": argv, **kwargs})
        return Completed()

    monkeypatch.setattr(alert.subprocess, "run", record)
    answer = alert.default_systemctl(UNIT["GFS"], alert.SHOW_PROPERTIES, binary="/bin/fake-systemctl")

    assert alert.SYSTEMCTL_TIMEOUT_SECONDS == 30
    assert answer == {"LoadState": "loaded", "ActiveState": "inactive"}
    assert seen == [
        {
            "argv": ["/bin/fake-systemctl", "--user", "show", UNIT["GFS"], "-p", PROPERTIES],
            "capture_output": True,
            "text": True,
            "check": False,
            "timeout": 30,
        }
    ]


def test_the_script_source_contains_no_unit_changing_verb() -> None:
    hits = sorted({match.group(0) for match in MUTATION_VERBS.finditer(_SCRIPT_PATH.read_text(encoding="utf-8"))})

    assert hits == []


def test_the_only_systemctl_invocations_are_user_show_of_the_download_units(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shim = _write_shim(tmp_path, body="exit 0", payloads={"GFS": _idle(), "IFS": _running(30)})

    rc, lines = _run_default_systemctl(tmp_path, capsys, shim)

    assert rc == 0, lines
    assert "download-health: source=IFS check=run state=activating run_minutes=30 max_minutes=90 result=ok" in lines
    logged = [line.rstrip("|").split("|") for line in (tmp_path / "systemctl.log").read_text().splitlines()]
    assert logged == [
        ["--user", "show", UNIT["GFS"], "-p", PROPERTIES],
        ["--user", "show", UNIT["IFS"], "-p", PROPERTIES],
        ["--user", "show", UNIT["autopipe"], "-p", PROPERTIES],
    ]


def test_the_script_source_has_no_database_or_mail_path() -> None:
    source = _SCRIPT_PATH.read_text(encoding="utf-8")

    for word in ("psycopg", "sqlalchemy", "smtplib", "sendmail"):
        assert word not in source.lower(), word
    # The one allowance: the docstring sentence that explains why the download
    # env file is read as text (design rule 2).
    assert [line for line in source.splitlines() if "DATABASE_URL" in line] == [
        "DATABASE_URL line), so it is never handed to the process: the unit has no"
    ]


def _sections(path: Path) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current = ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line
            sections.setdefault(current, [])
            continue
        sections.setdefault(current, []).append(line)
    return sections


def test_the_service_is_bounded_mails_through_the_handler_and_loads_no_secret() -> None:
    sections = _sections(_SERVICE_PATH)
    directives = [line for lines in sections.values() for line in lines]

    assert "OnFailure=nhms-node27-unit-failure-alert@%n.service" in sections["[Unit]"]
    for directive in (
        "Type=oneshot",
        "WorkingDirectory=/home/nwm/NWM",
        "Environment=PYTHONPATH=/home/nwm/NWM",
        "EnvironmentFile=-%h/NWM/infra/env/node27-download-health-alert.env",
        "ExecStart=/home/nwm/NWM/.venv/bin/python /home/nwm/NWM/scripts/node27_download_health_alert.py",
        "TimeoutStartSec=120",
    ):
        assert directive in sections["[Service]"], directive
    assert not [line for line in directives if line.startswith(("StandardOutput=", "StandardError="))]
    assert [line for line in directives if line.startswith("EnvironmentFile=")] == [
        "EnvironmentFile=-%h/NWM/infra/env/node27-download-health-alert.env"
    ]


def test_the_timer_fires_at_ten_and_forty() -> None:
    directives = [line for lines in _sections(_TIMER_PATH).values() for line in lines]

    for directive in (
        "OnCalendar=*:10/30",
        "Persistent=true",
        "Unit=nhms-node27-download-health-alert.service",
        "WantedBy=timers.target",
    ):
        assert directive in directives, directive


def test_the_env_example_documents_every_knob_commented() -> None:
    text = _ENV_EXAMPLE_PATH.read_text(encoding="utf-8")

    for key in (
        "NHMS_DOWNLOAD_HEALTH_SOURCES",
        "NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES",
        "NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES_GFS",
        "NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES_IFS",
        "NHMS_DOWNLOAD_HEALTH_AUTOPIPE_RUN_MAX_MINUTES",
        "NHMS_DOWNLOAD_HEALTH_CYCLE_DEADLINE_HOURS_GFS",
        "NHMS_DOWNLOAD_HEALTH_CYCLE_DEADLINE_HOURS_IFS",
        "NHMS_DOWNLOAD_HEALTH_REALERT_HOURS",
        "NHMS_DOWNLOAD_HEALTH_STATE_PATH",
        "NHMS_DOWNLOAD_HEALTH_DOWNLOAD_ENV_FILE",
        "NHMS_DOWNLOAD_HEALTH_SYSTEMCTL",
    ):
        assert f"# {key}=" in text, key
    assert not [line for line in text.splitlines() if line and not line.startswith("#")]


def test_the_download_template_unit_is_unchanged_by_this_lane() -> None:
    """No `OnFailure=` and no start bound on the download unit: out of scope here."""
    directives = [line for lines in _sections(_DOWNLOAD_SERVICE_PATH).values() for line in lines]

    assert not [line for line in directives if line.startswith("OnFailure=")]
    assert "TimeoutStartSec=0" in directives


def test_the_handler_lists_this_lane_as_a_consumer() -> None:
    text = (_ROOT / "infra/systemd/nhms-node27-unit-failure-alert@.service").read_text(encoding="utf-8")

    assert "#   - nhms-node27-download-health-alert.service (#3534)" in text.splitlines()


# ---------------------------------------------------------------------------
# #3543: the paths that were silent or untyped.
# ---------------------------------------------------------------------------


def _lock_path(tmp_path: Path) -> Path:
    return _state_path(tmp_path).with_name("state.json.lock")


def _write_prior_state(tmp_path: Path, payload: Mapping[str, object] = PRIOR_STATE) -> bytes:
    _state_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    _state_path(tmp_path).write_text(json.dumps(payload), encoding="utf-8")
    return _state_path(tmp_path).read_bytes()


def _hold_lock_with_mtime(tmp_path: Path, mtime: int) -> int:
    """Another pass's descriptor holding the lock, the lock file's mtime set to ``mtime`` (epoch seconds)."""
    fd = os.open(_lock_path(tmp_path), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.utime(_lock_path(tmp_path), (mtime, mtime))
    return fd


def test_a_naive_now_is_refused_before_anything_is_read_and_an_aware_offset_is_the_same_instant(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    systemctl = FakeSystemctl(IFS=_running(345))

    rc, lines = _run(tmp_path, capsys, now=datetime.fromisoformat("2026-12-06T22:10:00+08:00"), systemctl=systemctl)

    assert rc == 1
    assert _verdict(lines)[0] == "VERDICT: FAIL breaching=run_too_long:IFS due=run_too_long:IFS"
    assert (
        "download-health: source=IFS check=cycle cycle=2026120600 deadline_hours=12 readiness=ready result=ok"
    ) in lines
    assert _state(tmp_path)["breaches"] == {
        "run_too_long:IFS": {"first_observed_at": "2026-12-06T14:10:00Z", "last_alerted_at": "2026-12-06T14:10:00Z"}
    }

    naive_state = tmp_path / "naive" / "state.json"
    naive_systemctl = FakeSystemctl(IFS=_running(345))
    naive_readiness = FakeReadiness()
    # An argument the parser rejects: a check placed after the parser would exit through argparse instead.
    with pytest.raises(ValueError):
        alert.main(
            ["--no-such-option"],
            now=datetime(2026, 12, 6, 14, 10),  # naive: no tzinfo
            monotonic=_mono,
            systemctl=naive_systemctl,
            readiness=naive_readiness,
            env=_env(tmp_path, NHMS_DOWNLOAD_HEALTH_STATE_PATH=str(naive_state)),
        )
    assert capsys.readouterr().out == ""
    assert not naive_state.parent.exists()
    assert naive_systemctl.calls == []
    assert naive_readiness.calls == []


@pytest.mark.parametrize(
    "offset_seconds", [-599, -600, 601, 3600], ids=["599s-ago", "600s-ago", "601s-ahead", "1h-ahead"]
)
def test_a_lock_held_within_the_bound_skips_the_tick_with_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], offset_seconds: int
) -> None:
    before = _write_prior_state(tmp_path)
    systemctl = FakeSystemctl(IFS=_running(345))
    readiness = FakeReadiness()
    fd = _hold_lock_with_mtime(tmp_path, int(T0.timestamp()) + offset_seconds)
    try:
        rc, lines = _run(tmp_path, capsys, systemctl=systemctl, readiness=readiness)
    finally:
        os.close(fd)

    assert rc == 0
    assert lines == ["download-health: another pass holds the lock; tick skipped"]
    assert _state_path(tmp_path).read_bytes() == before
    assert systemctl.calls == []
    assert readiness.calls == []


@pytest.mark.parametrize("state_present", [False, True], ids=["no-state-file", "state-file"])
def test_a_lock_held_beyond_the_bound_is_exit_2_state_naming_the_lock(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], state_present: bool
) -> None:
    before = _write_prior_state(tmp_path) if state_present else None
    _state_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    systemctl = FakeSystemctl(IFS=_running(345))
    readiness = FakeReadiness()
    fd = _hold_lock_with_mtime(tmp_path, int(T0.timestamp()) - 601)
    try:
        rc, lines = _run(tmp_path, capsys, systemctl=systemctl, readiness=readiness)
    finally:
        os.close(fd)

    assert rc == 2
    assert lines == [
        f"VERDICT: ERROR code=STATE path={_lock_path(tmp_path)} reason=lock_held held_minutes=10",
        "VERDICT: runbook=docs/runbooks/production-ops/download-health-alert.md",
    ]
    if before is None:
        assert not _state_path(tmp_path).exists()
    else:
        assert _state_path(tmp_path).read_bytes() == before
    assert systemctl.calls == []
    assert readiness.calls == []


def test_a_lock_held_for_hours_reports_its_age_in_whole_minutes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _state_path(tmp_path).parent.mkdir(parents=True)
    fd = _hold_lock_with_mtime(tmp_path, int(T0.timestamp()) - 5 * 3600 - 59)
    try:
        rc, lines = _run(tmp_path, capsys)
    finally:
        os.close(fd)

    assert rc == 2
    assert lines[0] == f"VERDICT: ERROR code=STATE path={_lock_path(tmp_path)} reason=lock_held held_minutes=300"


def test_the_pass_holding_the_lock_stamps_its_mtime_and_a_stale_unheld_stamp_is_no_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    later = T0 + timedelta(minutes=30)

    rc_first, lines_first = _run(tmp_path, capsys, now=T0)
    first_mtime = os.stat(_lock_path(tmp_path)).st_mtime
    rc_second, lines_second = _run(tmp_path, capsys, now=later)
    second_mtime = os.stat(_lock_path(tmp_path)).st_mtime

    # The second pass finds a 30-minute-old stamp and nobody holding the lock: a normal pass.
    assert (rc_first, rc_second) == (0, 0)
    assert _verdict(lines_first)[0] == "VERDICT: OK"
    assert _verdict(lines_second)[0] == "VERDICT: OK"
    assert len(lines_second) == 7
    assert _state(tmp_path) == {"schema_version": 1, "breaches": {}}
    assert int(first_mtime) == int(T0.timestamp())
    assert int(second_mtime) == int(later.timestamp())


def test_a_lock_that_cannot_be_stamped_is_exit_2_state_and_the_lock_is_released(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _write_prior_state(tmp_path)
    stamped: list[object] = []

    def refuse(target: object, *args: object, **kwargs: object) -> None:
        stamped.append(target)
        raise OSError("utime refused")

    monkeypatch.setattr(alert.os, "utime", refuse)
    rc, lines = _run(tmp_path, capsys, systemctl=FakeSystemctl(IFS=_running(345)))
    monkeypatch.undo()

    assert rc == 2
    assert lines == [
        f"VERDICT: ERROR code=STATE path={_lock_path(tmp_path)} reason=lock:OSError",
        "VERDICT: runbook=docs/runbooks/production-ops/download-health-alert.md",
    ]
    assert len(stamped) == 1
    assert _state_path(tmp_path).read_bytes() == before
    # Released: another descriptor takes it at once ...
    probe = os.open(_lock_path(tmp_path), os.O_RDWR)
    try:
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(probe, fcntl.LOCK_UN)
    finally:
        os.close(probe)
    # ... and the following pass runs normally (the prior GFS breach is gone, so it clears).
    rc, lines = _run(tmp_path, capsys)
    assert rc == 0
    assert _verdict(lines)[0] == "VERDICT: OK"
    assert _state(tmp_path) == {"schema_version": 1, "breaches": {}}


#: The two breach kinds at T0, each with the fakes that make it present.
FUTURE_KINDS = ["run_too_long:IFS", "cycle_incomplete:GFS:2026120600"]


def _breach_fakes(key: str) -> dict[str, FakeSystemctl | FakeReadiness]:
    if key == "run_too_long:IFS":
        return {"systemctl": FakeSystemctl(IFS=_running(345))}
    return {"readiness": FakeReadiness(GFS={"status": "missing", "reason": "manifest_not_found"})}


def _instant(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize("key", FUTURE_KINDS)
@pytest.mark.parametrize(
    ("first_observed", "last_alerted", "expected_first"),
    [
        (T0 + timedelta(hours=24), T0 + timedelta(hours=24), T0),
        (T0 - timedelta(hours=2), T0 + timedelta(hours=24), T0 - timedelta(hours=2)),
        (T0 + timedelta(hours=24), T0 - timedelta(hours=1), T0),
    ],
    ids=["both-ahead", "alerted-ahead-observed-behind", "observed-ahead-alerted-1h-ago"],
)
def test_a_state_entry_dated_in_the_future_is_due_and_restamped(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    key: str,
    first_observed: datetime,
    last_alerted: datetime,
    expected_first: datetime,
) -> None:
    entry = {"first_observed_at": _instant(first_observed), "last_alerted_at": _instant(last_alerted)}
    _write_prior_state(tmp_path, {"schema_version": 1, "breaches": {key: entry}})

    rc, lines = _run(tmp_path, capsys, **_breach_fakes(key))

    assert rc == 1
    assert _verdict(lines)[0] == f"VERDICT: FAIL breaching={key} due={key}"
    assert _state(tmp_path)["breaches"] == {
        key: {"first_observed_at": _instant(expected_first), "last_alerted_at": "2026-12-06T14:10:00Z"}
    }


@pytest.mark.parametrize("key", FUTURE_KINDS)
def test_a_state_entry_alerted_an_hour_ago_stays_suppressed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], key: str
) -> None:
    entry = {"first_observed_at": "2026-12-06T12:10:00Z", "last_alerted_at": "2026-12-06T13:10:00Z"}
    _write_prior_state(tmp_path, {"schema_version": 1, "breaches": {key: entry}})

    rc, lines = _run(tmp_path, capsys, **_breach_fakes(key))

    assert rc == 0
    assert _verdict(lines)[0] == f"VERDICT: OK suppressed={key} realert_hours=6"
    assert _state(tmp_path)["breaches"] == {key: entry}


def test_undecodable_systemctl_output_is_exit_2_systemctl(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    shim = _write_shim(tmp_path, body="printf '\\377'\nexit 0")
    before = _write_prior_state(tmp_path)

    rc, lines = _run_default_systemctl(tmp_path, capsys, shim)

    assert rc == 2
    assert _verdict(lines) == [
        f"VERDICT: ERROR code=SYSTEMCTL unit={UNIT['GFS']} reason=undecodable_output",
        f"VERDICT: ERROR code=SYSTEMCTL unit={UNIT['IFS']} reason=undecodable_output",
        f"VERDICT: ERROR code=SYSTEMCTL unit={UNIT['autopipe']} reason=undecodable_output",
        "VERDICT: runbook=docs/runbooks/production-ops/download-health-alert.md",
    ]
    assert _state_path(tmp_path).read_bytes() == before


@pytest.mark.parametrize(
    "key",
    ["NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES", "NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES_IFS"],
)
@pytest.mark.parametrize("value", ["1e308", "4320.5"])
def test_a_run_maximum_above_72_hours_is_exit_2_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], key: str, value: str
) -> None:
    systemctl = FakeSystemctl(GFS=_running(345), IFS=_running(345))
    readiness = FakeReadiness()

    rc, lines = _run(tmp_path, capsys, systemctl=systemctl, readiness=readiness, **{key: value})

    assert rc == 2
    assert lines == [
        f"VERDICT: ERROR code=CONFIG key={key} reason=out_of_range",
        "VERDICT: runbook=docs/runbooks/production-ops/download-health-alert.md",
    ]
    assert systemctl.calls == []
    assert readiness.calls == []
    assert not _state_path(tmp_path).exists()


@pytest.mark.parametrize(
    "key",
    ["NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES", "NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES_IFS"],
)
def test_a_run_maximum_of_exactly_72_hours_is_accepted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], key: str
) -> None:
    rc, lines = _run(tmp_path, capsys, systemctl=FakeSystemctl(IFS=_running(345)), **{key: "4320"})

    assert rc == 0
    assert (
        "download-health: source=IFS check=run state=activating run_minutes=345 max_minutes=4320 result=ok"
    ) in lines
    # A unit that began at monotonic microsecond 1 and has run exactly 72 h.
    check = alert.check_run(
        alert.SourcePlan(source="GFS", run_max_minutes=4320.0, deadline_hours=10.0),
        FakeSystemctl(GFS={**_running(0), "InactiveExitTimestampMonotonic": "1"}),
        lambda: (1 + 4320 * 60_000_000) / 1_000_000,
    )
    assert check.breach == "run_too_long:GFS"
    assert check.error is None


# ---------------------------------------------------------------------------
# #3545: every cycle of the runner's continuity window, not only the due one.
# ---------------------------------------------------------------------------

KEY_BEGIN = "NODE27_DOWNLOAD_CONTINUITY_START_TIME"
KEY_LOOKBACK = "NODE27_DOWNLOAD_CONTINUITY_LOOKBACK_DAYS"
READY = {"status": "ready", "reason": None}
MISSING = {"status": "missing", "reason": "manifest_not_found"}
#: The directory spelling the live object store uses per source.
RAW_DIR = {"GFS": "gfs", "IFS": "IFS"}
OTHER = {"GFS": "IFS", "IFS": "GFS"}
RUNBOOK_LINE = "VERDICT: runbook=docs/runbooks/production-ops/download-health-alert.md"


def _cycle(compact: str) -> datetime:
    return datetime.strptime(compact, "%Y%m%d%H").replace(tzinfo=UTC)


def _compact(cycle: datetime) -> str:
    return cycle.strftime("%Y%m%d%H")


def _half_days(first: str, count: int) -> list[str]:
    """``count`` cycles 12 h apart from ``first`` (hours 0,12), oldest first."""
    return [_compact(_cycle(first) + timedelta(hours=12 * index)) for index in range(count)]


def _touch_manifest(root: Path, source_dir: str, compact: str) -> None:
    """An empty ``manifest.json``: enough for the window rule, which tests files only."""
    path = root / "raw" / source_dir / compact / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")


class CycleReadiness:
    """Records every call; answers per ``(source, YYYYMMDDHH)``, ``default`` otherwise."""

    def __init__(self, answers: Mapping[tuple[str, str], Any] | None = None, *, default: Any = READY) -> None:
        self.answers = dict(answers or {})
        self.default = default
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any) -> Mapping[str, Any]:
        self.calls.append(kwargs)
        answer = self.answers.get((kwargs["source_id"], _compact(kwargs["cycle_time"])), self.default)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def called(self) -> list[str]:
        return [f"{call['source_id']}:{_compact(call['cycle_time'])}" for call in self.calls]


def _window_env(tmp_path: Path, **values: str | None) -> dict[str, str]:
    """Write the download env file with these values over the defaults; return the same mapping."""
    mapping: dict[str, str | None] = {
        "OBJECT_STORE_ROOT": str(tmp_path / "object-store"),
        "OBJECT_STORE_PREFIX": "s3://nhms",
        "NODE27_DOWNLOAD_CYCLE_DELAY_HOURS": "8",
        "NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_GFS": "6",
        "NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC": "0,12",
    }
    mapping.update(values)
    _write_download_env(
        tmp_path, **{key: (f"{key}={value}" if value is not None else None) for key, value in mapping.items()}
    )
    return {key: value for key, value in mapping.items() if value is not None}


def _runner_window_begin(env: dict[str, str], source: str, now: datetime) -> datetime | None:
    """The runner's window begin for a pass over ``source`` alone."""
    return runner._automatic_continuity_start(
        env,
        Path(env["OBJECT_STORE_ROOT"]),
        [source],
        allowed_hours=runner._allowed_cycle_hours(env),
        latest_allowed=runner._latest_allowed_cycle(env, now=now, sources=[source]),
    )


def _probe_window_begin(tmp_path: Path, source: str, now: datetime, **knobs: str) -> datetime | None:
    config = alert.config_from_env(_env(tmp_path, NHMS_DOWNLOAD_HEALTH_SOURCES=source, **knobs))
    settings = alert.download_settings(alert.read_download_env(config.download_env_file), config)
    return alert.window_begin(settings, source, now)


def test_an_older_cycle_still_incomplete_after_it_stopped_being_due_is_a_breach(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.1: the window opens on a GFS manifest at D-1 12Z; that cycle is not ready, D 00Z (due) is."""
    plain = tmp_path / "plain"
    plain.mkdir()
    _, plain_lines = _run(plain, capsys, readiness=CycleReadiness())
    _touch_manifest(tmp_path / "object-store", "gfs", "2026120512")
    readiness = CycleReadiness({("GFS", "2026120512"): MISSING})

    rc, lines = _run(tmp_path, capsys, readiness=readiness)

    assert rc == 1, lines
    due_line = "download-health: source=GFS check=cycle cycle=2026120600 deadline_hours=10 readiness=ready result=ok"
    assert plain_lines[1] == due_line
    assert lines == [
        "download-health: source=GFS check=run state=inactive result=ok",
        due_line,
        "download-health: source=GFS check=backlog from=2026120512 cycles=1 not_ready=1 "
        "oldest=2026120512 newest=2026120512 result=BREACH",
        "download-health: source=IFS check=run state=inactive result=ok",
        "download-health: source=IFS check=cycle cycle=2026120600 deadline_hours=12 readiness=ready result=ok",
        "download-health: unit=autopipe check=run state=inactive result=ok",
        "VERDICT: FAIL breaching=cycle_incomplete:GFS:2026120512 due=cycle_incomplete:GFS:2026120512",
        RUNBOOK_LINE,
    ]
    assert readiness.called() == ["GFS:2026120600", "GFS:2026120512", "IFS:2026120600"]
    assert _state(tmp_path)["breaches"] == {
        "cycle_incomplete:GFS:2026120512": {
            "first_observed_at": "2026-12-06T14:10:00Z",
            "last_alerted_at": "2026-12-06T14:10:00Z",
        }
    }


#: 2.2 cases at T0 = 2026-12-06T14:10Z unless the geometry is ``due_before_latest``: then
#: D 13:30Z with a delay of 1 h and a deadline of 12 h -> due D 00Z, latest allowed D 12Z.
#: ``manifests`` are (whose, cycle): "self" = the source under test, "other" = the other one.
#: ``older`` = the hand-counted number of older cycles the probe evaluates.
WINDOW_CASES: dict[str, dict[str, Any]] = {
    "i-explicit-on-an-allowed-hour": {
        "values": {KEY_BEGIN: "2026120412"},
        "manifests": [],
        "begin": datetime(2026, 12, 4, 12, tzinfo=UTC),
        "older": 3,
    },
    "ii-explicit-between-two-allowed-hours": {
        "values": {KEY_BEGIN: "2026-12-04T05:00:00Z"},
        "manifests": [],
        "begin": datetime(2026, 12, 4, 5, tzinfo=UTC),
        "older": 3,
    },
    "iii-explicit-later-than-the-due-cycle-control": {
        "values": {KEY_BEGIN: "2026-12-06T06:00:00Z"},
        "manifests": [],
        "begin": datetime(2026, 12, 6, 6, tzinfo=UTC),
        "older": 0,
    },
    "iv-oldest-manifest-in-the-lookback-wins": {
        "values": {},
        "manifests": [("self", "2026112112"), ("self", "2026112200"), ("self", "2026120112")],
        "begin": datetime(2026, 11, 22, 0, tzinfo=UTC),
        "older": 28,
    },
    "iv-a-half-day-lookback-is-used": {
        "values": {KEY_LOOKBACK: "0.5"},
        # latest allowed D 00Z - 12 h = 2026120512 (included); 2026120500 lies before it.
        "manifests": [("self", "2026120500"), ("self", "2026120512")],
        "begin": datetime(2026, 12, 5, 12, tzinfo=UTC),
        "older": 1,
    },
    "iv-the-other-sources-manifest-opens-nothing": {
        "values": {},
        "manifests": [("other", "2026112200"), ("self", "2026120112")],
        "begin": datetime(2026, 12, 1, 12, tzinfo=UTC),
        "older": 9,
    },
    "v-no-manifest-in-the-lookback-control": {
        "values": {},
        "manifests": [("self", "2026112112"), ("other", "2026120112")],
        "begin": None,
        "older": 0,
    },
    "v-only-the-due-cycle-has-a-manifest-control": {
        "values": {},
        "manifests": [("self", "2026120600")],
        "begin": datetime(2026, 12, 6, 0, tzinfo=UTC),
        "older": 0,
    },
    "vii-due-before-latest-a-manifest-after-due-opens-nothing-older": {
        "geometry": "due_before_latest",
        "values": {},
        # 2026112200 = due - 14 d lies before latest allowed - 14 d = 2026-11-22T12Z.
        "manifests": [("self", "2026112200"), ("self", "2026120612")],
        "begin": datetime(2026, 12, 6, 12, tzinfo=UTC),
        "older": 0,
    },
    "vii-due-before-latest-a-manifest-at-d-1-12z-opens-the-window": {
        "geometry": "due_before_latest",
        "values": {},
        "manifests": [("self", "2026120512")],
        "begin": datetime(2026, 12, 5, 12, tzinfo=UTC),
        "older": 1,
    },
}


def _case_inputs(case: dict[str, Any], source: str) -> tuple[dict[str, str | None], dict[str, str], datetime]:
    values: dict[str, str | None] = dict(case["values"])
    knobs: dict[str, str] = {}
    now = T0
    if case.get("geometry") == "due_before_latest":
        now = datetime(2026, 12, 6, 13, 30, tzinfo=UTC)
        if source == "GFS":
            values["NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_GFS"] = "1"
            knobs["NHMS_DOWNLOAD_HEALTH_CYCLE_DEADLINE_HOURS_GFS"] = "12"
        else:
            values["NODE27_DOWNLOAD_CYCLE_DELAY_HOURS"] = "1"
    return values, knobs, now


@pytest.mark.parametrize("source", ["GFS", "IFS"])
@pytest.mark.parametrize("case_id", list(WINDOW_CASES))
def test_the_window_begin_and_the_cycles_checked_match_the_runner(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], source: str, case_id: str
) -> None:
    """2.2 (i)-(v), (vii): the runner's functions on the same tree, environment and now are the oracle."""
    case = WINDOW_CASES[case_id]
    values, knobs, now = _case_inputs(case, source)
    env = _window_env(tmp_path, **values)
    for whose, compact in case["manifests"]:
        owner = source if whose == "self" else OTHER[source]
        _touch_manifest(tmp_path / "object-store", RAW_DIR[owner], compact)
    due = datetime(2026, 12, 6, 0, tzinfo=UTC)
    readiness = CycleReadiness()

    rc, lines = _run(tmp_path, capsys, now=now, readiness=readiness, NHMS_DOWNLOAD_HEALTH_SOURCES=source, **knobs)

    runner_begin = _runner_window_begin(env, source, now)
    assert runner_begin == case["begin"]
    expected_older = (
        [cycle for cycle in runner._iter_allowed_cycles(runner_begin, due, (0, 12)) if cycle < due]
        if runner_begin is not None
        else []
    )
    assert len(expected_older) == case["older"]
    assert rc == 0, lines
    assert [(call["source_id"], call["cycle_time"]) for call in readiness.calls] == [
        (source, due),
        *((source, cycle) for cycle in expected_older),
    ]
    backlog = [line for line in lines if " check=backlog " in line]
    if expected_older:
        assert backlog == [
            f"download-health: source={source} check=backlog from={_compact(expected_older[0])} "
            f"cycles={len(expected_older)} not_ready=0 result=ok"
        ]
    else:
        assert backlog == []
        assert len(lines) == 5
    assert _probe_window_begin(tmp_path, source, now, **knobs) == runner_begin


@pytest.mark.parametrize("source", ["GFS", "IFS"])
def test_the_manifest_paths_tried_are_the_runners_in_its_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """2.2 (vi): no manifest anywhere, so every spelling of every cycle of the lookback is tried.

    Recorded through ``Path.is_file`` because a case-insensitive file system finds one
    spelling through another. GFS and IFS are their own upper case, so the third spelling
    only shows for a mixed-case name (the direct call below)."""
    env = _window_env(tmp_path)
    root = tmp_path / "object-store"
    root.mkdir()
    tried: list[Path] = []

    def record(path: Path) -> bool:
        tried.append(path)
        return False

    monkeypatch.setattr(Path, "is_file", record)
    rc, lines = _run(tmp_path, capsys, NHMS_DOWNLOAD_HEALTH_SOURCES=source)
    probe_tried, tried[:] = list(tried), []
    _runner_window_begin(env, source, T0)
    runner_tried, tried[:] = list(tried), []
    alert.raw_manifest_exists(root, "Gfs", datetime(2026, 12, 1, 12, tzinfo=UTC))
    mixed_tried = list(tried)
    monkeypatch.undo()

    assert rc == 0, lines
    first = [path for path in probe_tried if "2026112200" in path.parts]
    spellings = dict.fromkeys([source, source.lower()])
    assert first == [root / "raw" / name / "2026112200" / "manifest.json" for name in spellings]
    assert len(probe_tried) == 29 * len(first)
    assert probe_tried == runner_tried
    assert mixed_tried == [
        root / "raw" / name / "2026120112" / "manifest.json" for name in runner._raw_manifest_source_dirs("Gfs")
    ]
    assert runner._raw_manifest_source_dirs("Gfs") == ("Gfs", "gfs", "GFS")


def test_moving_the_window_begin_past_a_dead_cycle_clears_its_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.3: pass 1 alerts on 2026120500; the operator sets the begin to 2026120512."""
    _touch_manifest(tmp_path / "object-store", "gfs", "2026120500")
    readiness = CycleReadiness({("GFS", "2026120500"): MISSING})

    rc, lines = _run(tmp_path, capsys, readiness=readiness)
    assert rc == 1, lines
    assert list(_state(tmp_path)["breaches"]) == ["cycle_incomplete:GFS:2026120500"]

    _window_env(tmp_path, **{KEY_BEGIN: "2026120512"})
    moved = CycleReadiness({("GFS", "2026120500"): MISSING})
    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(minutes=30), readiness=moved)

    assert rc == 0, lines
    assert _verdict(lines) == ["VERDICT: OK", RUNBOOK_LINE]
    assert _state(tmp_path)["breaches"] == {}
    assert "GFS:2026120500" not in moved.called()
    assert moved.called() == ["GFS:2026120600", "GFS:2026120512", "IFS:2026120600", "IFS:2026120512"]


def test_older_cycle_keys_dedup_one_clock_per_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """2.4: two older GFS cycles not ready; one recovers; the other re-alerts after 6 h."""
    _touch_manifest(tmp_path / "object-store", "gfs", "2026120500")
    k0, k1 = "cycle_incomplete:GFS:2026120500", "cycle_incomplete:GFS:2026120512"
    both = {("GFS", "2026120500"): MISSING, ("GFS", "2026120512"): MISSING}
    first = {"first_observed_at": "2026-12-06T14:10:00Z", "last_alerted_at": "2026-12-06T14:10:00Z"}

    rc, lines = _run(tmp_path, capsys, readiness=CycleReadiness(both))
    assert rc == 1
    assert _verdict(lines)[0] == f"VERDICT: FAIL breaching={k0},{k1} due={k0},{k1}"

    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(minutes=30), readiness=CycleReadiness(both))
    assert rc == 0
    assert _verdict(lines)[0] == f"VERDICT: OK suppressed={k0},{k1} realert_hours=6"
    assert _state(tmp_path)["breaches"] == {k0: first, k1: first}

    one = {("GFS", "2026120512"): MISSING}
    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(minutes=60), readiness=CycleReadiness(one))
    assert rc == 0
    assert _verdict(lines)[0] == f"VERDICT: OK suppressed={k1} realert_hours=6"
    assert _state(tmp_path)["breaches"] == {k1: first}

    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(hours=6), readiness=CycleReadiness(one))
    assert rc == 1
    assert _verdict(lines)[0] == f"VERDICT: FAIL breaching={k1} due={k1}"
    assert _state(tmp_path)["breaches"] == {
        k1: {"first_observed_at": "2026-12-06T14:10:00Z", "last_alerted_at": "2026-12-06T20:10:00Z"}
    }

    new_due = {**one, ("GFS", "2026120600"): MISSING}
    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(hours=6, minutes=30), readiness=CycleReadiness(new_due))
    assert rc == 1
    assert _verdict(lines)[0] == (
        f"VERDICT: FAIL breaching=cycle_incomplete:GFS:2026120600,{k1} due=cycle_incomplete:GFS:2026120600"
    )


def test_a_window_of_28_not_ready_cycles_per_source_stays_within_the_report_bound(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.5: lookback 14 d from D 00Z -> 2026112200 .. 2026120512 = 28 older cycles per source."""
    for source in ("GFS", "IFS"):
        _touch_manifest(tmp_path / "object-store", RAW_DIR[source], "2026112200")
    older = _half_days("2026112200", 28)
    assert older[-1] == "2026120512"
    keys = [f"cycle_incomplete:{source}:{cycle}" for source in ("GFS", "IFS") for cycle in older]
    answers = {("GFS", "2026120600"): READY, ("IFS", "2026120600"): READY}

    rc, lines = _run(tmp_path, capsys, readiness=CycleReadiness(answers, default=MISSING))

    assert rc == 1
    _assert_verdict_last(lines)
    assert len(lines) == 9
    named = ",".join(keys[:8])
    assert lines[-2:] == [f"VERDICT: FAIL breaching={named},+48 due={named},+48", RUNBOOK_LINE]
    for source in ("GFS", "IFS"):
        assert sum(f"source={source} " in line for line in lines) == 3
        assert (
            f"download-health: source={source} check=backlog from=2026112200 cycles=28 not_ready=28 "
            "oldest=2026112200 newest=2026120512 result=BREACH"
        ) in lines
    assert sorted(_state(tmp_path)["breaches"]) == sorted(keys)

    rc, lines = _run(
        tmp_path, capsys, now=T0 + timedelta(minutes=30), readiness=CycleReadiness(answers, default=MISSING)
    )
    assert rc == 0
    assert _verdict(lines)[0] == f"VERDICT: OK suppressed={named},+48 realert_hours=6"
    assert len(_state(tmp_path)["breaches"]) == 56


@pytest.mark.parametrize(("begin", "count", "tail"), [("2026120200", 8, ""), ("2026120112", 9, ",+1")])
def test_the_verdict_names_eight_keys_and_counts_the_rest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], begin: str, count: int, tail: str
) -> None:
    """2.5 boundary: 8 keys -> no count item; 9 -> ``+1``."""
    _window_env(tmp_path, **{KEY_BEGIN: begin})
    keys = [f"cycle_incomplete:GFS:{cycle}" for cycle in _half_days(begin, count)]
    readiness = CycleReadiness({("GFS", "2026120600"): READY}, default=MISSING)

    rc, lines = _run(tmp_path, capsys, readiness=readiness, NHMS_DOWNLOAD_HEALTH_SOURCES="GFS")

    assert rc == 1
    named = ",".join(keys[:8])
    assert _verdict(lines)[0] == f"VERDICT: FAIL breaching={named}{tail} due={named}{tail}"
    assert sorted(_state(tmp_path)["breaches"]) == sorted(keys)

    rc, lines = _run(
        tmp_path, capsys, now=T0 + timedelta(minutes=30), readiness=readiness, NHMS_DOWNLOAD_HEALTH_SOURCES="GFS"
    )
    assert rc == 0
    assert _verdict(lines)[0] == f"VERDICT: OK suppressed={named}{tail} realert_hours=6"


LOOKBACK_INPUTS = ["abc", "nan", "inf", "0", "-1", "90.5", "90", "0.5", "14", "1e1"]
LOOKBACK_REJECTED = {"abc", "nan", "inf", "0", "-1", "90.5"}


def _runner_accepts_lookback(raw: str) -> bool:
    try:
        runner._automatic_continuity_lookback({KEY_LOOKBACK: raw})
    except (ValueError, OverflowError):
        return False
    return True


def _assert_config_error(lines: list[str], key: str, reason: str, raw: str) -> None:
    assert lines == [f"VERDICT: ERROR code=CONFIG key={key} reason={reason}", RUNBOOK_LINE]
    if len(raw) > 2:
        assert raw not in "\n".join(lines)


@pytest.mark.parametrize("raw", LOOKBACK_INPUTS)
def test_the_lookback_is_accepted_exactly_when_the_runner_accepts_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], raw: str
) -> None:
    """2.6: ``0 < days <= 90``; the runner's own function is the parity oracle."""
    _window_env(tmp_path, **{KEY_LOOKBACK: raw})
    systemctl, readiness = FakeSystemctl(), CycleReadiness()

    rc, lines = _run(tmp_path, capsys, systemctl=systemctl, readiness=readiness)

    assert _runner_accepts_lookback(raw) == (raw not in LOOKBACK_REJECTED)
    if raw in LOOKBACK_REJECTED:
        assert rc == 2
        _assert_config_error(lines, KEY_LOOKBACK, "not_days_in_0_90", raw)
        assert systemctl.calls == []
        assert readiness.calls == []
        assert not _state_path(tmp_path).exists()
    else:
        assert rc == 0, lines


BEGIN_REJECTED = ["2026-13-01T00:00:00Z", "yesterday", "0001-01-01T00:00:00+01:00"]
BEGIN_ACCEPTED = ["2026120100", "2026-12-01T00:00:00Z", "2026-12-01T08:00:00+08:00"]


@pytest.mark.parametrize("raw", BEGIN_REJECTED)
def test_a_window_begin_the_runner_rejects_is_exit_2_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], raw: str
) -> None:
    """2.6: ``0001-01-01T00:00:00+01:00`` passes the value shape and overflows in the UTC conversion."""
    env = _window_env(tmp_path, **{KEY_BEGIN: raw})
    systemctl, readiness = FakeSystemctl(), CycleReadiness()

    rc, lines = _run(tmp_path, capsys, systemctl=systemctl, readiness=readiness)

    with pytest.raises((ValueError, OverflowError)):
        _runner_window_begin(env, "GFS", T0)
    assert rc == 2
    _assert_config_error(lines, KEY_BEGIN, "not_a_cycle_time", raw)
    assert systemctl.calls == []
    assert readiness.calls == []
    assert not _state_path(tmp_path).exists()


@pytest.mark.parametrize("raw", BEGIN_ACCEPTED)
def test_a_window_begin_the_runner_accepts_is_its_instant(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], raw: str
) -> None:
    env = _window_env(tmp_path, **{KEY_BEGIN: raw})
    readiness = CycleReadiness()

    rc, lines = _run(tmp_path, capsys, readiness=readiness, NHMS_DOWNLOAD_HEALTH_SOURCES="GFS")

    assert runner.parse_cycle_time(raw).astimezone(UTC) == datetime(2026, 12, 1, 0, tzinfo=UTC)
    assert _runner_window_begin(env, "GFS", T0) == datetime(2026, 12, 1, 0, tzinfo=UTC)
    assert rc == 0, lines
    assert readiness.called() == ["GFS:2026120600", *(f"GFS:{cycle}" for cycle in _half_days("2026120100", 10))]


def test_a_quoted_window_begin_is_exit_2_download_env_value_shape(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.6, the stated difference: the runner's wrapper sources the file and drops the quotes."""
    _write_download_env(tmp_path, **{KEY_BEGIN: f'{KEY_BEGIN}="2026-12-01T00:00:00Z"'})
    systemctl = FakeSystemctl()

    rc, lines = _run(tmp_path, capsys, systemctl=systemctl)

    assert rc == 2
    assert systemctl.calls == []
    assert lines[0].startswith(f"VERDICT: ERROR code=DOWNLOAD_ENV key={KEY_BEGIN} line=")
    assert lines[0].endswith(" reason=value_shape")
    assert "2026-12-01" not in "\n".join(lines)
    assert not _state_path(tmp_path).exists()


def test_a_lookback_the_runner_would_reject_is_not_read_when_a_begin_is_set_control(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.6 control: the runner reads the lookback only without an explicit begin."""
    env = _window_env(tmp_path, **{KEY_BEGIN: "2026120412", KEY_LOOKBACK: "abc"})
    readiness = CycleReadiness()

    rc, lines = _run(tmp_path, capsys, readiness=readiness, NHMS_DOWNLOAD_HEALTH_SOURCES="GFS")

    assert _runner_window_begin(env, "GFS", T0) == datetime(2026, 12, 4, 12, tzinfo=UTC)
    assert rc == 0, lines
    assert _verdict(lines)[0] == "VERDICT: OK"


def test_the_cycle_time_parser_is_imported_only_when_a_begin_is_set(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "packages.common.contracts.time_normalization", None)
    systemctl = FakeSystemctl()

    _window_env(tmp_path, **{KEY_BEGIN: "2026120412"})
    rc, lines = _run(tmp_path, capsys, systemctl=systemctl)

    assert rc == 2
    assert lines == [f"VERDICT: ERROR code=CONFIG key={KEY_BEGIN} reason=parser:ModuleNotFoundError", RUNBOOK_LINE]
    assert systemctl.calls == []
    assert not _state_path(tmp_path).exists()

    _window_env(tmp_path, **{KEY_BEGIN: None, KEY_LOOKBACK: "14"})
    rc, lines = _run(tmp_path, capsys)
    assert rc == 0, lines


@pytest.mark.parametrize(
    ("begin", "failing", "not_ready"), [("2026120400", "2026120412", 1), ("2026120100", "2026120512", 9)]
)
def test_readiness_raising_on_an_older_cycle_is_exit_2_and_stops_that_sources_backlog(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], begin: str, failing: str, not_ready: int
) -> None:
    """2.7: the older cycles before ``failing`` are not ready, ``failing`` raises, later ones are never asked."""
    _window_env(tmp_path, **{KEY_BEGIN: begin})
    older = _half_days(begin, (_cycle("2026120600") - _cycle(begin)) // timedelta(hours=12))
    before = older[: older.index(failing)]
    assert len(before) == not_ready
    answers: dict[tuple[str, str], Any] = {("GFS", cycle): MISSING for cycle in before}
    answers[("GFS", failing)] = RuntimeError("boom")
    readiness = CycleReadiness(answers)

    lines, _ = _cannot_see_twice(tmp_path, capsys, readiness=readiness)

    keys = [f"cycle_incomplete:GFS:{cycle}" for cycle in before]
    named = ",".join(keys[:8]) + (f",+{len(keys) - 8}" if len(keys) > 8 else "")
    assert lines == [
        "download-health: source=GFS check=run state=inactive result=ok",
        "download-health: source=GFS check=cycle cycle=2026120600 deadline_hours=10 readiness=ready result=ok",
        f"download-health: source=GFS check=backlog from={begin} cycle={failing} reason=RuntimeError result=ERROR",
        "download-health: source=IFS check=run state=inactive result=ok",
        "download-health: source=IFS check=cycle cycle=2026120600 deadline_hours=12 readiness=ready result=ok",
        f"download-health: source=IFS check=backlog from={begin} cycles={len(older)} not_ready=0 result=ok",
        "download-health: unit=autopipe check=run state=inactive result=ok",
        f"VERDICT: ERROR code=READINESS source=GFS cycle={failing} reason=RuntimeError",
        f"VERDICT: breaching={named}",
        RUNBOOK_LINE,
    ]
    if len(keys) > 8:
        assert named.endswith(",+1")
    one_pass = [
        "GFS:2026120600",
        *(f"GFS:{cycle}" for cycle in [*before, failing]),
        "IFS:2026120600",
        *(f"IFS:{cycle}" for cycle in older),
    ]
    assert readiness.called() == one_pass * 2


def test_real_readiness_on_a_real_store_names_the_incomplete_older_cycles(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.8: due 2026062612 ready; window from 2026062500 (complete), 2026062512 (a file
    missing), 2026062600 (no directory at all). The pass writes nothing under the root."""
    from services.orchestrator.source_cycle_raw_manifest import nfs_raw_manifest_readiness

    root = tmp_path / "object-store"
    _write_complete_cycle(root, "GFS", "2026062500", prefix="s3://nhms")
    _write_complete_cycle(root, "GFS", "2026062512", prefix="s3://nhms")[0].unlink()
    _write_complete_cycle(root, "GFS", "2026062612", prefix="s3://nhms")

    rc, lines = _assert_store_untouched_by(tmp_path, capsys)

    assert rc == 1, lines
    assert lines[:3] == [
        "download-health: source=GFS check=run state=inactive result=ok",
        "download-health: source=GFS check=cycle cycle=2026062612 deadline_hours=10 readiness=ready result=ok",
        "download-health: source=GFS check=backlog from=2026062500 cycles=3 not_ready=2 "
        "oldest=2026062512 newest=2026062600 result=BREACH",
    ]
    keys = "cycle_incomplete:GFS:2026062512,cycle_incomplete:GFS:2026062600"
    assert _verdict(lines)[0] == f"VERDICT: FAIL breaching={keys} due={keys}"
    assert sorted(_state(tmp_path)["breaches"]) == keys.split(",")

    def reason(compact: str) -> tuple[object, object]:
        result = nfs_raw_manifest_readiness(
            source_id="GFS", cycle_time=_cycle(compact), object_store_root=root, object_store_prefix="s3://nhms"
        )
        return result.get("status"), result.get("reason")

    assert reason("2026062500") == ("ready", None)
    assert reason("2026062512") == ("invalid", "raw_files_missing")
    assert reason("2026062600") == ("missing", "manifest_not_found")


def test_an_os_error_on_a_manifest_path_does_not_open_the_window(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.9: the path test raises PermissionError for 2026120500; the pass ends as without that manifest."""
    answers = {("GFS", "2026120512"): MISSING}
    plain = tmp_path / "plain"
    plain.mkdir()
    _touch_manifest(plain / "object-store", "gfs", "2026120512")
    _, plain_lines = _run(plain, capsys, readiness=CycleReadiness(answers))
    _touch_manifest(tmp_path / "object-store", "gfs", "2026120500")
    _touch_manifest(tmp_path / "object-store", "gfs", "2026120512")
    env = _window_env(tmp_path)
    original = Path.is_file

    def refuse_one(path: Path) -> bool:
        if "2026120500" in path.parts:
            raise PermissionError(13, "Permission denied", str(path))
        return original(path)

    monkeypatch.setattr(Path, "is_file", refuse_one)
    rc, lines = _run(tmp_path, capsys, readiness=CycleReadiness(answers))
    with pytest.raises(PermissionError):
        _runner_window_begin(env, "GFS", T0)  # the runner itself fails on the same path
    monkeypatch.undo()

    assert rc == 1, lines
    assert lines == plain_lines
    assert (
        "download-health: source=GFS check=backlog from=2026120512 cycles=1 not_ready=1 "
        "oldest=2026120512 newest=2026120512 result=BREACH"
    ) in lines


@pytest.mark.parametrize(
    "window_lines",
    [{KEY_BEGIN: "2026120412", KEY_LOOKBACK: "14"}, {KEY_LOOKBACK: "14"}, {KEY_LOOKBACK: "abc"}],
    ids=["begin-and-lookback", "lookback-with-a-manifest", "bad-lookback"],
)
def test_the_two_window_keys_beside_a_database_url_reach_nothing_else(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, window_lines: dict[str, str]
) -> None:
    """2.10: the secrets control with the two new keys next to the DSN line."""
    monkeypatch.setattr(os, "environ", dict(os.environ))
    _window_env(tmp_path, **window_lines)
    assert DSN_LINE in (tmp_path / "node27-download.env").read_text(encoding="utf-8")
    _touch_manifest(tmp_path / "object-store", "gfs", "2026120500")
    environment_before = dict(os.environ)

    rc, lines = _run(tmp_path, capsys, readiness=CycleReadiness({("GFS", "2026120500"): MISSING}))

    assert rc == (2 if window_lines[KEY_LOOKBACK] == "abc" and KEY_BEGIN not in window_lines else 1), lines
    _assert_no_secret(tmp_path, lines)
    assert dict(os.environ) == environment_before


def test_the_script_source_does_not_import_the_runner_control() -> None:
    """2.11: the test module imports the runner, so ``sys.modules`` proves nothing."""
    source = _SCRIPT_PATH.read_text(encoding="utf-8")

    assert "node27_download_cycles" not in source


def test_a_source_whose_only_trouble_is_its_backlog_is_reported_first(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review P2: IFS's older cycle 2026120512 is not ready, everything of GFS (listed first) is."""
    _touch_manifest(tmp_path / "object-store", "IFS", "2026120512")
    readiness = CycleReadiness({("IFS", "2026120512"): MISSING})

    rc, lines = _run(tmp_path, capsys, readiness=readiness)

    assert rc == 1, lines
    assert lines == [
        "download-health: source=IFS check=run state=inactive result=ok",
        "download-health: source=IFS check=cycle cycle=2026120600 deadline_hours=12 readiness=ready result=ok",
        "download-health: source=IFS check=backlog from=2026120512 cycles=1 not_ready=1 "
        "oldest=2026120512 newest=2026120512 result=BREACH",
        "download-health: source=GFS check=run state=inactive result=ok",
        "download-health: source=GFS check=cycle cycle=2026120600 deadline_hours=10 readiness=ready result=ok",
        "download-health: unit=autopipe check=run state=inactive result=ok",
        "VERDICT: FAIL breaching=cycle_incomplete:IFS:2026120512 due=cycle_incomplete:IFS:2026120512",
        RUNBOOK_LINE,
    ]


@pytest.mark.parametrize(
    "empty_keys", [[KEY_BEGIN], [KEY_LOOKBACK], [KEY_BEGIN, KEY_LOOKBACK]], ids=["begin", "lookback", "both"]
)
def test_an_empty_window_key_is_the_absent_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], empty_keys: list[str]
) -> None:
    """Review P2: ``KEY=`` reads like no line at all; the default 14-day lookback finds 2026112200."""
    plain = tmp_path / "plain"
    plain.mkdir()
    _touch_manifest(plain / "object-store", "gfs", "2026112200")
    plain_readiness = CycleReadiness()
    plain_rc, plain_lines = _run(plain, capsys, readiness=plain_readiness)
    _window_env(tmp_path, **dict.fromkeys(empty_keys, ""))
    assert all(f"\n{key}=\n" in (tmp_path / "node27-download.env").read_text() for key in empty_keys)
    _touch_manifest(tmp_path / "object-store", "gfs", "2026112200")
    readiness = CycleReadiness()

    rc, lines = _run(tmp_path, capsys, readiness=readiness)

    assert (rc, plain_rc) == (0, 0), lines
    assert lines == plain_lines
    assert (
        "download-health: source=GFS check=backlog from=2026112200 cycles=28 not_ready=0 result=ok"
    ) in lines
    assert readiness.called() == plain_readiness.called()
    assert len(readiness.called()) == 1 + 28 + 1


def test_the_due_cycle_raising_while_the_window_is_open_is_exit_2_and_the_backlog_still_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review P3: pins the shape the code produces -- rule 3 does not depend on rule 1's outcome."""
    _touch_manifest(tmp_path / "object-store", "gfs", "2026120500")
    readiness = CycleReadiness(
        {("GFS", "2026120600"): RuntimeError("boom"), ("GFS", "2026120512"): ValueError("bad")},
        default=MISSING,
    )
    readiness.answers.update({("IFS", "2026120600"): READY})

    lines, _ = _cannot_see_twice(tmp_path, capsys, readiness=readiness)

    assert lines == [
        "download-health: source=GFS check=run state=inactive result=ok",
        "download-health: source=GFS check=cycle cycle=2026120600 deadline_hours=10 reason=RuntimeError result=ERROR",
        "download-health: source=GFS check=backlog from=2026120500 cycle=2026120512 reason=ValueError result=ERROR",
        "download-health: source=IFS check=run state=inactive result=ok",
        "download-health: source=IFS check=cycle cycle=2026120600 deadline_hours=12 readiness=ready result=ok",
        "download-health: unit=autopipe check=run state=inactive result=ok",
        "VERDICT: ERROR code=READINESS source=GFS cycle=2026120600 reason=RuntimeError",
        "VERDICT: ERROR code=READINESS source=GFS cycle=2026120512 reason=ValueError",
        "VERDICT: breaching=cycle_incomplete:GFS:2026120500",
        RUNBOOK_LINE,
    ]
    one_pass = ["GFS:2026120600", "GFS:2026120500", "GFS:2026120512", "IFS:2026120600"]
    assert readiness.called() == one_pass * 2


# ---------------------------------------------------------------------------
# #3557: the autopipe unit, watched by the run rule of check (A).
# Expected values come from openspec/changes/archive/2026-12-07-download-health-probe-watches-autopipe/
# (design.md rules 1-7, tasks.md 2.1-2.8); reasons are taken from the GFS path
# fed the same answer or value, not from the implementation.
# ---------------------------------------------------------------------------

AUTOPIPE_KEY = "run_too_long:autopipe"
AUTOPIPE_KNOB = "NHMS_DOWNLOAD_HEALTH_AUTOPIPE_RUN_MAX_MINUTES"
GFS_OK = [
    "download-health: source=GFS check=run state=inactive result=ok",
    "download-health: source=GFS check=cycle cycle=2026120600 deadline_hours=10 readiness=ready result=ok",
]
IFS_OK = [
    "download-health: source=IFS check=run state=inactive result=ok",
    "download-health: source=IFS check=cycle cycle=2026120600 deadline_hours=12 readiness=ready result=ok",
]
IFS_STUCK = "download-health: source=IFS check=run state=activating run_minutes=345 max_minutes=90 result=BREACH"


def _autopipe_line(detail: str, result: str) -> str:
    return f"download-health: unit=autopipe check=run {detail} result={result}"


def _autopipe_run_line(minutes: str, maximum: str, result: str, state: str = "activating") -> str:
    return _autopipe_line(f"state={state} run_minutes={minutes} max_minutes={maximum}", result)


@pytest.mark.parametrize("state", ["activating", "active", "deactivating", "reloading"])
def test_a_stuck_autopipe_tick_is_a_breach_reported_first(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    """2.1: autopipe running 200 min, default maximum 180, both download units idle, every cycle ready."""
    assert {"activating", "active", "deactivating", "reloading"} == alert.RUNNING_STATES
    systemctl = FakeSystemctl(GFS=_idle(), IFS=_idle(), autopipe=_running(200, active_state=state))

    rc, lines = _run(tmp_path, capsys, systemctl=systemctl, readiness=CycleReadiness())

    assert rc == 1, lines
    assert lines == [
        _autopipe_run_line("200", "180", "BREACH", state),
        *GFS_OK,
        *IFS_OK,
        f"VERDICT: FAIL breaching={AUTOPIPE_KEY} due={AUTOPIPE_KEY}",
        RUNBOOK_LINE,
    ]
    assert _state(tmp_path) == {
        "schema_version": 1,
        "breaches": {
            AUTOPIPE_KEY: {"first_observed_at": "2026-12-06T14:10:00Z", "last_alerted_at": "2026-12-06T14:10:00Z"}
        },
    }


@pytest.mark.parametrize(("minutes", "text", "result"), [(179.9, "179.9", "ok"), (180.0, "180", "BREACH")])
def test_the_autopipe_maximum_is_inclusive(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], minutes: float, text: str, result: str
) -> None:
    """2.2: 179.9 min passes, exactly 180 is a breach (``>=``)."""
    rc, lines = _run(tmp_path, capsys, systemctl=FakeSystemctl(autopipe=_running(minutes)))

    line = _autopipe_run_line(text, "180", result)
    if result == "ok":
        assert rc == 0, lines
        assert lines == [*GFS_OK, *IFS_OK, line, "VERDICT: OK", RUNBOOK_LINE]
    else:
        assert rc == 1, lines
        verdict = f"VERDICT: FAIL breaching={AUTOPIPE_KEY} due={AUTOPIPE_KEY}"
        assert lines == [line, *GFS_OK, *IFS_OK, verdict, RUNBOOK_LINE]


@pytest.mark.parametrize("state", ["inactive", "failed"])
def test_an_autopipe_unit_that_is_not_running_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    """2.2 control: a failed tick is not this lane's business; the line is the last check line."""
    rc, lines = _run(tmp_path, capsys, systemctl=FakeSystemctl(autopipe=_idle(state)))

    assert rc == 0, lines
    assert lines == [*GFS_OK, *IFS_OK, _autopipe_line(f"state={state}", "ok"), "VERDICT: OK", RUNBOOK_LINE]
    assert _state(tmp_path) == {"schema_version": 1, "breaches": {}}


@pytest.mark.parametrize(
    ("maximum", "minutes", "text", "result"),
    [("30", 45, "45", "BREACH"), ("300", 200, "200", "ok"), ("0", 0.01, "0", "BREACH"), ("4320", 200, "200", "ok")],
)
def test_the_autopipe_maximum_knob_sets_the_maximum(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], maximum: str, minutes: float, text: str, result: str
) -> None:
    """2.3: the knob, ``0`` and ``4320`` accepted."""
    rc, lines = _run(tmp_path, capsys, systemctl=FakeSystemctl(autopipe=_running(minutes)), **{AUTOPIPE_KNOB: maximum})

    assert rc == (1 if result == "BREACH" else 0), lines
    assert _autopipe_run_line(text, maximum, result) in lines


@pytest.mark.parametrize("raw", ["abc", "nan", "inf", "-1", "4320.5", ""])
def test_a_bad_autopipe_maximum_is_exit_2_config_with_the_download_maximums_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], raw: str
) -> None:
    """2.3: the reason is the one the same value gives for NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES."""
    oracle = tmp_path / "oracle"
    oracle.mkdir()
    oracle_rc, oracle_lines = _run(oracle, capsys, NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES=raw)
    head = "VERDICT: ERROR code=CONFIG key=NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES reason="
    assert oracle_rc == 2
    assert oracle_lines[0].startswith(head)
    reason = oracle_lines[0][len(head) :]
    systemctl, readiness = FakeSystemctl(autopipe=_running(200)), CycleReadiness()

    rc, lines = _run(tmp_path, capsys, systemctl=systemctl, readiness=readiness, **{AUTOPIPE_KNOB: raw})

    assert rc == 2
    _assert_config_error(lines, AUTOPIPE_KNOB, reason, raw)
    assert systemctl.calls == []
    assert readiness.calls == []
    assert not _state_path(tmp_path).exists()


def test_the_download_maximum_does_not_apply_to_autopipe(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """2.3: download maximum 30, autopipe default, a 100-minute tick -> no autopipe breach."""
    rc, lines = _run(
        tmp_path, capsys, systemctl=FakeSystemctl(autopipe=_running(100)), NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES="30"
    )

    assert rc == 0, lines
    assert lines[-3] == _autopipe_run_line("100", "180", "ok")


def test_the_autopipe_maximum_does_not_apply_to_a_download_unit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.3: autopipe maximum 30, a 60-minute GFS run -> no download breach."""
    rc, lines = _run(tmp_path, capsys, systemctl=FakeSystemctl(GFS=_running(60)), **{AUTOPIPE_KNOB: "30"})

    assert rc == 0, lines
    assert lines == [
        "download-health: source=GFS check=run state=activating run_minutes=60 max_minutes=90 result=ok",
        GFS_OK[1],
        *IFS_OK,
        _autopipe_line("state=inactive", "ok"),
        "VERDICT: OK",
        RUNBOOK_LINE,
    ]


def test_the_autopipe_unit_is_checked_whatever_sources_are_configured(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.4: SOURCES=GFS -> the autopipe unit is still queried, and a stuck one is a breach there too."""
    systemctl = FakeSystemctl()

    rc, lines = _run(tmp_path, capsys, systemctl=systemctl, NHMS_DOWNLOAD_HEALTH_SOURCES="GFS")

    assert rc == 0, lines
    assert [unit for unit, _ in systemctl.calls] == [UNIT["GFS"], UNIT["autopipe"]]
    assert lines == [*GFS_OK, _autopipe_line("state=inactive", "ok"), "VERDICT: OK", RUNBOOK_LINE]

    stuck = tmp_path / "stuck"
    stuck.mkdir()
    rc, lines = _run(
        stuck, capsys, systemctl=FakeSystemctl(autopipe=_running(200)), NHMS_DOWNLOAD_HEALTH_SOURCES="IFS"
    )

    assert rc == 1, lines
    assert lines == [
        _autopipe_run_line("200", "180", "BREACH"),
        *IFS_OK,
        f"VERDICT: FAIL breaching={AUTOPIPE_KEY} due={AUTOPIPE_KEY}",
        RUNBOOK_LINE,
    ]


_RUNNING_WITHOUT_BEGIN = {key: value for key, value in _running(10).items() if key != "InactiveExitTimestampMonotonic"}


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ({**_idle(), "LoadState": "not-found"}, "load_state:not-found"),
        (alert.SystemctlUnavailable("exit_1"), "exit_1"),
        (alert.SystemctlUnavailable("timeout"), "timeout"),
        ({**_idle(), "ActiveState": "maintenance"}, "unknown_active_state"),
        (_RUNNING_WITHOUT_BEGIN, "property_missing:InactiveExitTimestampMonotonic"),
        ({**_running(10), "InactiveExitTimestampMonotonic": ""}, "run_begin_unknown"),
        ({**_running(10), "InactiveExitTimestampMonotonic": "0"}, "run_begin_unknown"),
        ({**_running(10), "InactiveExitTimestampMonotonic": "12x"}, "run_begin_unknown"),
    ],
    ids=[
        "not-found",
        "show-fails",
        "show-times-out",
        "unknown-state",
        "began-absent",
        "began-empty",
        "began-0",
        "began-12x",
    ],
)
def test_an_autopipe_unit_the_probe_cannot_see_is_exit_2_with_the_sources_listed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], answer: Any, reason: str
) -> None:
    """2.5: the reason and the line's detail are what (A) gives a download unit for the same answer."""
    oracle = tmp_path / "oracle"
    oracle.mkdir()
    _, oracle_lines = _run(oracle, capsys, systemctl=FakeSystemctl(GFS=answer))
    oracle_line = next(line for line in oracle_lines if line.startswith("download-health: source=GFS check=run "))
    detail = oracle_line.removeprefix("download-health: source=GFS check=run ").removesuffix(" result=ERROR")
    assert _verdict(oracle_lines)[0] == f"VERDICT: ERROR code=SYSTEMCTL unit={UNIT['GFS']} reason={reason}"

    absent, present = _cannot_see_twice(tmp_path, capsys, systemctl=FakeSystemctl(autopipe=answer))

    expected = [
        _autopipe_line(detail, "ERROR"),
        *GFS_OK,
        *IFS_OK,
        f"VERDICT: ERROR code=SYSTEMCTL unit=nhms-node27-autopipe.service reason={reason}",
        RUNBOOK_LINE,
    ]
    assert absent == expected
    assert present == expected


def test_an_autopipe_error_beside_a_source_error_and_a_source_breach(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.5 / rule 6: every check listed, the autopipe error line last of the error lines, the IFS breach named."""
    systemctl = FakeSystemctl(
        GFS={**_idle(), "LoadState": "not-found"}, IFS=_running(345), autopipe=alert.SystemctlUnavailable("timeout")
    )

    lines, _ = _cannot_see_twice(tmp_path, capsys, systemctl=systemctl)

    assert lines == [
        "download-health: source=GFS check=run reason=load_state:not-found result=ERROR",
        GFS_OK[1],
        IFS_STUCK,
        IFS_OK[1],
        _autopipe_line("reason=timeout", "ERROR"),
        f"VERDICT: ERROR code=SYSTEMCTL unit={UNIT['GFS']} reason=load_state:not-found",
        "VERDICT: ERROR code=SYSTEMCTL unit=nhms-node27-autopipe.service reason=timeout",
        "VERDICT: breaching=run_too_long:IFS",
        RUNBOOK_LINE,
    ]
    assert [unit for unit, _ in systemctl.calls] == [UNIT["GFS"], UNIT["IFS"], UNIT["autopipe"]] * 2


def test_a_troubled_source_comes_before_autopipe_and_the_autopipe_key_leads_due_and_suppressed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.6 / rule 4 and rule 5 (b), (c): IFS stuck and autopipe stuck."""
    systemctl = FakeSystemctl(IFS=_running(345), autopipe=_running(200))
    keys = f"{AUTOPIPE_KEY},run_too_long:IFS"

    rc, lines = _run(tmp_path, capsys, systemctl=systemctl)

    assert rc == 1, lines
    assert lines == [
        IFS_STUCK,
        IFS_OK[1],
        _autopipe_run_line("200", "180", "BREACH"),
        *GFS_OK,
        f"VERDICT: FAIL breaching={keys} due={keys}",
        RUNBOOK_LINE,
    ]

    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(minutes=30), systemctl=systemctl)

    assert rc == 0, lines
    assert _verdict(lines) == [f"VERDICT: OK suppressed={keys} realert_hours=6", RUNBOOK_LINE]


def test_the_autopipe_key_is_named_first_and_never_hidden_by_the_cap(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.6: nine GFS cycle breaches plus autopipe -> 8 named, autopipe first, ``+2``; the state holds all ten."""
    begin = "2026120112"
    _window_env(tmp_path, **{KEY_BEGIN: begin})
    cycle_keys = [f"cycle_incomplete:GFS:{cycle}" for cycle in _half_days(begin, 9)]
    readiness = CycleReadiness({("GFS", "2026120600"): READY}, default=MISSING)

    rc, lines = _run(
        tmp_path,
        capsys,
        systemctl=FakeSystemctl(autopipe=_running(200)),
        readiness=readiness,
        NHMS_DOWNLOAD_HEALTH_SOURCES="GFS",
    )

    assert rc == 1, lines
    named = ",".join([AUTOPIPE_KEY, *cycle_keys[:7]])
    assert lines == [
        *GFS_OK,
        "download-health: source=GFS check=backlog from=2026120112 cycles=9 not_ready=9 "
        "oldest=2026120112 newest=2026120512 result=BREACH",
        _autopipe_run_line("200", "180", "BREACH"),
        f"VERDICT: FAIL breaching={named},+2 due={named},+2",
        RUNBOOK_LINE,
    ]
    assert sorted(_state(tmp_path)["breaches"]) == sorted([AUTOPIPE_KEY, *cycle_keys])


def test_the_error_paths_breaching_list_names_the_autopipe_key_first(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.6 (a): autopipe stuck, GFS 2026120400 not ready and 2026120412 raising."""
    _window_env(tmp_path, **{KEY_BEGIN: "2026120400"})
    readiness = CycleReadiness({("GFS", "2026120400"): MISSING, ("GFS", "2026120412"): RuntimeError("boom")})

    lines, _ = _cannot_see_twice(
        tmp_path, capsys, systemctl=FakeSystemctl(autopipe=_running(200)), readiness=readiness
    )

    assert _verdict(lines) == [
        "VERDICT: ERROR code=READINESS source=GFS cycle=2026120412 reason=RuntimeError",
        f"VERDICT: breaching={AUTOPIPE_KEY},cycle_incomplete:GFS:2026120400",
        RUNBOOK_LINE,
    ]
    assert _autopipe_run_line("200", "180", "BREACH") in lines


def test_the_worst_case_report_is_sixteen_lines_and_nothing_is_cut(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.6 / rule 7: 7 check lines, 7 error lines, breaching, runbook -- an exact count, the first a check line."""
    _window_env(tmp_path, **{KEY_BEGIN: "2026120400"})
    answers: dict[tuple[str, str], Any] = {}
    for source in ("GFS", "IFS"):
        answers[(source, "2026120600")] = RuntimeError("due")
        answers[(source, "2026120400")] = MISSING
        answers[(source, "2026120412")] = ValueError("older")
    unavailable = alert.SystemctlUnavailable("exit_1")
    systemctl = FakeSystemctl(GFS=unavailable, IFS=unavailable, autopipe=unavailable)

    rc, lines = _run(tmp_path, capsys, systemctl=systemctl, readiness=CycleReadiness(answers))

    assert rc == 2
    assert len(lines) == 16
    assert lines[0].startswith("download-health: source=GFS check=run ")
    expected = []
    for source, deadline in (("GFS", 10), ("IFS", 12)):
        expected += [
            f"download-health: source={source} check=run reason=exit_1 result=ERROR",
            f"download-health: source={source} check=cycle cycle=2026120600 deadline_hours={deadline} "
            "reason=RuntimeError result=ERROR",
            f"download-health: source={source} check=backlog from=2026120400 cycle=2026120412 "
            "reason=ValueError result=ERROR",
        ]
    expected.append(_autopipe_line("reason=exit_1", "ERROR"))
    for source in ("GFS", "IFS"):
        expected += [
            f"VERDICT: ERROR code=SYSTEMCTL unit={UNIT[source]} reason=exit_1",
            f"VERDICT: ERROR code=READINESS source={source} cycle=2026120600 reason=RuntimeError",
            f"VERDICT: ERROR code=READINESS source={source} cycle=2026120412 reason=ValueError",
        ]
    expected += [
        "VERDICT: ERROR code=SYSTEMCTL unit=nhms-node27-autopipe.service reason=exit_1",
        "VERDICT: breaching=cycle_incomplete:GFS:2026120400,cycle_incomplete:IFS:2026120400",
        RUNBOOK_LINE,
    ]
    assert lines == expected


def test_a_stuck_autopipe_tick_mails_once_per_realert_interval_and_clears(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.7: the existing dedup rule, the new key."""
    stuck = FakeSystemctl(autopipe=_running(200))
    first = {"first_observed_at": "2026-12-06T14:10:00Z", "last_alerted_at": "2026-12-06T14:10:00Z"}

    rc, _ = _run(tmp_path, capsys, now=T0, systemctl=stuck)
    assert rc == 1
    assert _state(tmp_path)["breaches"] == {AUTOPIPE_KEY: first}

    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(minutes=30), systemctl=stuck)
    assert rc == 0
    assert _verdict(lines) == [f"VERDICT: OK suppressed={AUTOPIPE_KEY} realert_hours=6", RUNBOOK_LINE]
    assert _state(tmp_path)["breaches"] == {AUTOPIPE_KEY: first}

    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(hours=6), systemctl=stuck)
    assert rc == 1
    assert _verdict(lines)[0] == f"VERDICT: FAIL breaching={AUTOPIPE_KEY} due={AUTOPIPE_KEY}"
    assert _state(tmp_path)["breaches"] == {
        AUTOPIPE_KEY: {"first_observed_at": "2026-12-06T14:10:00Z", "last_alerted_at": "2026-12-06T20:10:00Z"}
    }

    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(hours=6, minutes=30), systemctl=FakeSystemctl())
    assert rc == 0
    assert _verdict(lines) == ["VERDICT: OK", RUNBOOK_LINE]
    assert _state(tmp_path)["breaches"] == {}

    rc, _ = _run(tmp_path, capsys, now=T0 + timedelta(hours=7), systemctl=stuck)
    assert rc == 1
    assert _state(tmp_path)["breaches"] == {
        AUTOPIPE_KEY: {"first_observed_at": "2026-12-06T21:10:00Z", "last_alerted_at": "2026-12-06T21:10:00Z"}
    }


def test_the_autopipe_key_and_a_download_key_keep_their_own_clocks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.7: IFS alerted at T, autopipe first seen at T+3 h; at T+6 h only IFS is due."""
    ifs_only = FakeSystemctl(IFS=_running(345))
    both = FakeSystemctl(IFS=_running(345), autopipe=_running(200))
    keys = f"{AUTOPIPE_KEY},run_too_long:IFS"

    rc, _ = _run(tmp_path, capsys, now=T0, systemctl=ifs_only)
    assert rc == 1

    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(hours=3), systemctl=both)
    assert rc == 1
    assert _verdict(lines)[0] == f"VERDICT: FAIL breaching={keys} due={AUTOPIPE_KEY}"

    rc, lines = _run(tmp_path, capsys, now=T0 + timedelta(hours=6), systemctl=both)
    assert rc == 1
    assert _verdict(lines)[0] == f"VERDICT: FAIL breaching={keys} due=run_too_long:IFS"
    assert _state(tmp_path)["breaches"] == {
        AUTOPIPE_KEY: {"first_observed_at": "2026-12-06T17:10:00Z", "last_alerted_at": "2026-12-06T17:10:00Z"},
        "run_too_long:IFS": {"first_observed_at": "2026-12-06T14:10:00Z", "last_alerted_at": "2026-12-06T20:10:00Z"},
    }


def _docstring_constants(tree: ast.Module) -> set[int]:
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            head = node.body[0]
            value = head.value if isinstance(head, ast.Expr) else None
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                found.add(id(value))
    return found


def test_the_autopipe_unit_name_is_spelled_once_outside_comments_and_docstrings() -> None:
    """2.8: one constant holds the unit's name; no second spelling in code."""
    tree = ast.parse(_SCRIPT_PATH.read_text(encoding="utf-8"))
    docstrings = _docstring_constants(tree)
    texts = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings
    ]

    assert sum(text.count("nhms-node27-autopipe.service") for text in texts) == 1
    assert sum(text.count("autopipe.service") for text in texts) == 1


def test_the_probe_units_time_budget_holds_three_show_calls_control() -> None:
    """2.8 control: TimeoutStartSec (read from the unit) >= 3 x the show bound + 20 s for the readiness reads."""
    directives = [line for lines in _sections(_SERVICE_PATH).values() for line in lines]
    values = [line.split("=", 1)[1] for line in directives if line.startswith("TimeoutStartSec=")]

    assert len(values) == 1
    assert int(values[0]) >= 3 * alert.SYSTEMCTL_TIMEOUT_SECONDS + 20
