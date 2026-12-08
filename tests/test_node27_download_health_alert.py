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

import fcntl
import hashlib
import json
import os
import re
import stat
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts import node27_download_cycles as runner
from scripts import node27_download_health_alert as alert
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
    for source, answer in (payloads or {}).items():
        (tmp_path / f"show-{source}.txt").write_text("".join(f"{k}={v}\n" for k, v in answer.items()))
    script = tmp_path / "fake-systemctl"
    script.write_text(
        "#!/bin/sh\n"
        f"for arg in \"$@\"; do printf '%s|' \"$arg\" >> '{log}'; done\n"
        f"printf '\\n' >> '{log}'\n"
        'case "$3" in\n'
        f"  *@GFS.service) [ -f '{tmp_path}/show-GFS.txt' ] && cat '{tmp_path}/show-GFS.txt' ;;\n"
        f"  *@IFS.service) [ -f '{tmp_path}/show-IFS.txt' ] && cat '{tmp_path}/show-IFS.txt' ;;\n"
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
    assert len(lines_second) == 6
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
