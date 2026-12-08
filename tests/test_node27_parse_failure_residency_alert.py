"""``scripts/node27_parse_failure_residency_alert.py`` (#2529 design D5).

The lane alerts on RESIDENCY, not on a tick's rc: a run the autopipe still
retries that stays ``failed`` (any error code — on node-27 the parser is the
only ``failed`` writer) across observations for at least the threshold
(default 2 h) makes the unit exit 1 — the existing
``OnFailure=nhms-node27-unit-failure-alert@%n.service`` handler mails the
journal tail, so the report on stdout IS the mail body. A burst that heals
within the threshold (the 2026-09-19 57014 shape: failing for one or two ticks,
then ``parsed``) stays quiet.

Seams: ``main(argv, now=..., observe=..., env=...)`` with an injected
observation and clock; the real ``default_observe`` SQL is executed against
PostgreSQL by the one integration-marked test at the bottom. Expected values
come from the design's rules (threshold / re-alert / liveness arithmetic on the
injected clock), not from the implementation.
"""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg2
import pytest

from scripts import node27_parse_failure_residency_alert as alert

T0 = datetime(2026, 9, 19, 5, 55, tzinfo=UTC)
TICK = timedelta(minutes=30)
DSN = "postgresql://nhms_display_ro:s3cretpw@127.0.0.1:55432/nhms"
_ROOT = Path(__file__).resolve().parents[1]
_SERVICE_PATH = _ROOT / "infra/systemd/nhms-node27-parse-failure-residency-alert.service"
_TIMER_PATH = _ROOT / "infra/systemd/nhms-node27-parse-failure-residency-alert.timer"
_ENV_EXAMPLE_PATH = _ROOT / "infra/env/node27-parse-failure-residency-alert.example"
_AUTOPIPE_SERVICE_PATH = _ROOT / "infra/systemd/nhms-node27-autopipe.service"

#: The unit-failure handler mails `journalctl -n ${NHMS_UNIT_FAILURE_JOURNAL_LINES:-30}`
#: of the failed unit; on the exit-1 path systemd itself contributes five
#: framing lines (Starting / Main process exited / Failed with result /
#: Failed to start / Triggering OnFailure=), the budget
#: scripts/node27_coverage_freshness_alert.py measured for the same handler.
JOURNAL_LINES = 30
SYSTEMD_FRAMING_LINES = 5


def _row(run_id: str, *, code: str = "OUTPUT_PARSE_DB_ERROR", touched: datetime | None = None) -> Any:
    return alert.FailingRun(run_id=run_id, run_key=1, first_error_code=code, updated_at=touched or T0)


class _Observer:
    """Answers each call with the next scripted observation (a list of rows)."""

    def __init__(self, *observations: list[Any]) -> None:
        self.observations = list(observations)
        self.floors: list[datetime] = []

    def __call__(self, config: Any, liveness_floor: datetime) -> list[Any]:
        self.floors.append(liveness_floor)
        return self.observations.pop(0)


def _env(tmp_path: Path, **overrides: str) -> dict[str, str]:
    env = {"DATABASE_URL": DSN, "NHMS_PARSE_RESIDENCY_STATE_PATH": str(tmp_path / "state" / "state.json")}
    env.update(overrides)
    return env


def _tick(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    now: datetime,
    rows: list[Any] | Callable[..., Any],
    **env_overrides: str,
) -> tuple[int, list[str]]:
    observe = rows if callable(rows) else _Observer(rows)
    rc = alert.main([], now=now, observe=observe, env=_env(tmp_path, **env_overrides))
    return rc, capsys.readouterr().out.splitlines()


def _state(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / "state" / "state.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# D5 criterion.
# ---------------------------------------------------------------------------


def test_a_run_failing_across_observations_for_the_threshold_alerts_and_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The #1781 shape: never heals. Exit 1 once residency reaches 2 h."""
    for step in range(4):  # 0, 30, 60, 90 min: failing, not yet resident
        rc, _ = _tick(tmp_path, capsys, T0 + step * TICK, [_row("run-perm", touched=T0 + step * TICK)])
        assert rc == 0, step

    rc, lines = _tick(tmp_path, capsys, T0 + 4 * TICK, [_row("run-perm", touched=T0 + 4 * TICK)])

    assert rc == 1
    assert lines[0].startswith("parse-failure-residency ")
    assert "resident=1 newly_alerted=1 already_alerted=0" in lines[0]
    assert any(
        line.startswith("resident run_id=run-perm first_error_code=OUTPUT_PARSE_DB_ERROR ")
        and "first_observed=2026-09-19T05:55:00Z" in line
        and "residency_h=2.0" in line
        for line in lines
    ), lines
    assert _state(tmp_path)["runs"]["run-perm"] == {
        "first_observed_failing_at": "2026-09-19T05:55:00Z",
        "last_alerted_at": "2026-09-19T07:55:00Z",
    }


def test_a_deterministic_parser_code_without_the_output_parse_prefix_alerts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The permanent #1781 shape wears a BARE OutputParsingError code
    (``MODEL_RIVER_FILE_MALFORMED``, ``RIVQDOWN_NOT_FOUND``, …, written by
    ``mark_run_failed``), not an ``OUTPUT_PARSE_*`` one: it must alert exactly
    like any other failure once it has stayed failing for the threshold."""
    for step in range(4):
        rc, _ = _tick(
            tmp_path,
            capsys,
            T0 + step * TICK,
            [_row("run-malformed", code="MODEL_RIVER_FILE_MALFORMED", touched=T0 + step * TICK)],
        )
        assert rc == 0, step

    rc, lines = _tick(
        tmp_path,
        capsys,
        T0 + 4 * TICK,
        [_row("run-malformed", code="MODEL_RIVER_FILE_MALFORMED", touched=T0 + 4 * TICK)],
    )

    assert rc == 1
    assert "watched=1 resident=1 newly_alerted=1" in lines[0]
    assert any(
        line.startswith("resident run_id=run-malformed first_error_code=MODEL_RIVER_FILE_MALFORMED ")
        and "residency_h=2.0" in line
        and line.endswith("alert=due")
        for line in lines
    ), lines


def test_the_self_healing_burst_of_2026_09_19_never_alerts_and_is_dropped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Failing in one or two observations, then parsed (absent from the
    failed set): exit 0 throughout, and the healed run leaves the state."""
    burst = [_row(f"run-{index}") for index in range(7)]
    assert _tick(tmp_path, capsys, T0, burst)[0] == 0
    assert _tick(tmp_path, capsys, T0 + TICK, burst[:4])[0] == 0
    assert sorted(_state(tmp_path)["runs"]) == [f"run-{index}" for index in range(4)]

    rc, lines = _tick(tmp_path, capsys, T0 + 2 * TICK, [])

    assert rc == 0
    assert "watched=0 resident=0" in lines[0]
    assert _state(tmp_path)["runs"] == {}


def test_an_already_alerted_resident_is_quiet_until_the_realert_interval(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_path = tmp_path / "state" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "runs": {"run-perm": {"first_observed_failing_at": "2026-09-19T02:55:00Z", "last_alerted_at": None}},
            }
        ),
        encoding="utf-8",
    )

    assert _tick(tmp_path, capsys, T0, [_row("run-perm")])[0] == 1

    within = T0 + timedelta(hours=23, minutes=30)
    rc, lines = _tick(tmp_path, capsys, within, [_row("run-perm", touched=within)])
    assert rc == 0
    # Still listed, so an operator reading any tick's journal sees it.
    assert "resident=1 newly_alerted=0 already_alerted=1" in lines[0]
    assert any(line.startswith("resident run_id=run-perm ") for line in lines)

    after = T0 + timedelta(hours=24)
    rc, lines = _tick(tmp_path, capsys, after, [_row("run-perm", touched=after)])
    assert rc == 1
    assert "newly_alerted=1" in lines[0]
    assert _state(tmp_path)["runs"]["run-perm"]["last_alerted_at"] == "2026-09-20T05:55:00Z"


def test_a_failed_row_not_touched_within_retry_liveness_is_not_watched(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The 2 abandoned OUTPUT_PARSE_COMPRESSED_CHUNK_BLOCKED rows of 2026-08-28:
    the autopipe stopped retrying them, so they are not a residency signal and
    must not mail every 24 h forever."""
    abandoned = _row("run-abandoned", code="OUTPUT_PARSE_COMPRESSED_CHUNK_BLOCKED", touched=T0 - timedelta(days=26))
    edge = _row("run-edge", touched=T0 - timedelta(hours=6))
    observer = _Observer([abandoned, edge], [abandoned, edge])
    state_path = tmp_path / "state" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "runs": {
                    "run-abandoned": {"first_observed_failing_at": "2026-08-28T08:42:56Z", "last_alerted_at": None}
                },
            }
        ),
        encoding="utf-8",
    )

    rc, lines = _tick(tmp_path, capsys, T0, observer)

    assert rc == 0
    assert "watched=0 resident=0" in lines[0]
    assert _state(tmp_path)["runs"] == {}
    # The SQL bound and the in-process bound are the same instant.
    assert observer.floors == [T0 - timedelta(hours=6)]


def test_the_liveness_bound_is_configurable(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    observer = _Observer([_row("run-a", touched=T0 - timedelta(hours=7))])

    rc, lines = _tick(tmp_path, capsys, T0, observer, NHMS_PARSE_RESIDENCY_RETRY_LIVENESS_HOURS="8")

    assert rc == 0
    assert "watched=1" in lines[0]
    assert observer.floors == [T0 - timedelta(hours=8)]


def test_a_zero_threshold_makes_the_first_observation_resident(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The live-receipt knob (5.7): a receipt cannot wait two hours."""
    rc, lines = _tick(tmp_path, capsys, T0, [_row("run-seeded")], NHMS_PARSE_RESIDENCY_THRESHOLD_HOURS="0")

    assert rc == 1
    assert any(line.startswith("resident run_id=run-seeded ") for line in lines)

    rc, lines = _tick(tmp_path, capsys, T0 + TICK, [], NHMS_PARSE_RESIDENCY_THRESHOLD_HOURS="0")
    assert rc == 0
    assert _state(tmp_path)["runs"] == {}


def test_the_report_fits_the_handler_journal_budget_with_fifty_residents(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [_row(f"run-{index:02d}") for index in range(50)]
    rc, lines = _tick(tmp_path, capsys, T0, rows, NHMS_PARSE_RESIDENCY_THRESHOLD_HOURS="0")

    assert rc == 1
    assert len(lines) + SYSTEMD_FRAMING_LINES <= JOURNAL_LINES
    assert len([line for line in lines if line.startswith("resident run_id=")]) == 10
    assert lines[-1] == "... and 40 more"
    assert "resident=50 newly_alerted=50" in lines[0]


# ---------------------------------------------------------------------------
# Exit 2: config / database / state, typed and traceback-free.
# ---------------------------------------------------------------------------


def _assert_typed(lines: list[str], code: str) -> None:
    assert len(lines) == 1, lines
    assert lines[0].startswith(f"PARSE_FAILURE_RESIDENCY_{code} reason="), lines
    assert "Traceback" not in lines[0]
    assert "s3cretpw" not in lines[0]


def test_a_corrupt_state_file_is_exit_2_and_is_left_for_the_operator(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_path = tmp_path / "state" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text("{not json", encoding="utf-8")

    rc, lines = _tick(tmp_path, capsys, T0, [_row("run-a")])

    assert rc == 2
    _assert_typed(lines, "STATE_CORRUPT")
    assert state_path.read_text(encoding="utf-8") == "{not json"


@pytest.mark.parametrize(
    "payload",
    [
        {"schema_version": 2, "runs": {}},
        {"schema_version": 1, "runs": []},
        {"schema_version": 1, "runs": {"r": {"first_observed_failing_at": "yesterday", "last_alerted_at": None}}},
        {"schema_version": 1, "runs": {"r": {"last_alerted_at": None}}},
        [],
    ],
)
def test_a_schema_mismatched_state_is_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], payload: Any
) -> None:
    state_path = tmp_path / "state" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(json.dumps(payload), encoding="utf-8")

    rc, lines = _tick(tmp_path, capsys, T0, [])

    assert rc == 2
    _assert_typed(lines, "STATE_CORRUPT")


def test_a_database_error_is_exit_2_with_the_password_redacted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def _broken(_config: Any, _floor: datetime) -> list[Any]:
        raise psycopg2.OperationalError(f'connection to server failed: "{DSN}"')

    rc, lines = _tick(tmp_path, capsys, T0, _broken)

    assert rc == 2
    _assert_typed(lines, "OBSERVATION_FAILED")
    assert "OperationalError" in lines[0]
    # A failed observation must not wipe the residency clocks.
    assert not (tmp_path / "state" / "state.json").exists()


@pytest.mark.parametrize(
    ("override", "fragment"),
    [
        ({"DATABASE_URL": ""}, "DATABASE_URL"),
        ({"NHMS_PARSE_RESIDENCY_THRESHOLD_HOURS": "-1"}, "THRESHOLD_HOURS"),
        ({"NHMS_PARSE_RESIDENCY_THRESHOLD_HOURS": "nan"}, "THRESHOLD_HOURS"),
        ({"NHMS_PARSE_RESIDENCY_REALERT_HOURS": "0"}, "REALERT_HOURS"),
        ({"NHMS_PARSE_RESIDENCY_RETRY_LIVENESS_HOURS": "inf"}, "RETRY_LIVENESS_HOURS"),
        ({"NHMS_PARSE_RESIDENCY_REPORT_RUNS": "0"}, "REPORT_RUNS"),
        ({"NHMS_PARSE_RESIDENCY_STATE_PATH": "relative/state.json"}, "STATE_PATH"),
    ],
)
def test_an_invalid_config_is_exit_2_before_observing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], override: dict[str, str], fragment: str
) -> None:
    def _never(_config: Any, _floor: datetime) -> list[Any]:
        raise AssertionError("observed despite an invalid config")

    rc, lines = _tick(tmp_path, capsys, T0, _never, **override)

    assert rc == 2
    _assert_typed(lines, "CONFIG_INVALID")
    assert fragment in lines[0]


def test_an_unwritable_state_directory_is_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("", encoding="utf-8")

    rc = alert.main(
        [],
        now=T0,
        observe=_Observer([_row("run-a")]),
        env={"DATABASE_URL": DSN, "NHMS_PARSE_RESIDENCY_STATE_PATH": str(blocker / "state.json")},
    )

    assert rc == 2
    _assert_typed(capsys.readouterr().out.splitlines(), "CONFIG_INVALID")


def test_cli_flags_override_the_env(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    other = tmp_path / "cli-state.json"
    observer = _Observer([_row("run-a")])

    rc = alert.main(
        ["--threshold-hours", "0", "--retry-liveness-hours", "1", "--state-path", str(other)],
        now=T0,
        observe=observer,
        env=_env(tmp_path, NHMS_PARSE_RESIDENCY_THRESHOLD_HOURS="5"),
    )

    assert rc == 1
    assert observer.floors == [T0 - timedelta(hours=1)]
    assert "run-a" in json.loads(other.read_text(encoding="utf-8"))["runs"]
    capsys.readouterr()


def test_a_held_lock_skips_the_tick_without_alerting(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = alert.config_from_env(_env(tmp_path))
    fd = alert.acquire_lock(config.lock_path, T0)
    assert fd is not None
    try:
        rc, lines = _tick(tmp_path, capsys, T0, [_row("run-a")], NHMS_PARSE_RESIDENCY_THRESHOLD_HOURS="0")
    finally:
        alert.release_lock(fd)

    assert rc == 0
    assert lines == ["parse-failure-residency: another instance holds the lock; tick skipped"]


def test_the_state_file_is_replaced_atomically_and_private(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _tick(tmp_path, capsys, T0, [_row("run-a")])
    state_path = tmp_path / "state" / "state.json"

    assert oct(os.stat(state_path).st_mode & 0o777) == "0o600"
    assert not list(state_path.parent.glob(".*.tmp"))


# ---------------------------------------------------------------------------
# Units (design D5): journal stdio, OnFailure= handler, 30-min timer.
# ---------------------------------------------------------------------------


def _directives(path: Path) -> list[str]:
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]


def test_the_service_mails_through_the_unit_failure_handler_with_the_journal_as_body() -> None:
    directives = _directives(_SERVICE_PATH)

    for directive in (
        "OnFailure=nhms-node27-unit-failure-alert@%n.service",
        "Type=oneshot",
        "WorkingDirectory=/home/nwm/NWM",
        # The read-only nhms_display_ro DSN, shared with the frontier and
        # coverage-freshness lanes (one copy of that secret).
        "EnvironmentFile=%h/NWM/infra/env/node27-frontier-alert.env",
        "EnvironmentFile=-%h/NWM/infra/env/node27-parse-failure-residency-alert.env",
        "Environment=PYTHONPATH=/home/nwm/NWM",
        "ExecStart=/home/nwm/NWM/.venv/bin/python /home/nwm/NWM/scripts/node27_parse_failure_residency_alert.py",
        "TimeoutStartSec=300",
    ):
        assert directive in directives, directive
    # The report is the mail body only while stdout/stderr reach the journal.
    assert not [line for line in directives if line.startswith(("StandardOutput=", "StandardError="))]


def test_the_timer_fires_every_thirty_minutes() -> None:
    directives = _directives(_TIMER_PATH)

    assert "OnCalendar=*:15/30" in directives
    assert "Persistent=true" in directives
    assert "Unit=nhms-node27-parse-failure-residency-alert.service" in directives
    assert "WantedBy=timers.target" in directives


def test_the_env_example_documents_every_knob_and_ships_them_commented() -> None:
    text = _ENV_EXAMPLE_PATH.read_text(encoding="utf-8")

    for key in (
        "NHMS_PARSE_RESIDENCY_THRESHOLD_HOURS",
        "NHMS_PARSE_RESIDENCY_REALERT_HOURS",
        "NHMS_PARSE_RESIDENCY_RETRY_LIVENESS_HOURS",
        "NHMS_PARSE_RESIDENCY_REPORT_RUNS",
        "NHMS_PARSE_RESIDENCY_STATE_PATH",
    ):
        assert f"# {key}=" in text, key
    # No active assignment: the defaults are the deployed values, and the DSN
    # lives in node27-frontier-alert.env.
    assert not [line for line in text.splitlines() if line and not line.startswith("#")]
    assert "nhms_display_ro" in text


def test_the_autopipe_unit_still_has_no_on_failure() -> None:
    """D5: every transient rc=1 tick would mail, into an `append:` body."""
    assert not [line for line in _directives(_AUTOPIPE_SERVICE_PATH) if line.startswith("OnFailure=")]


# ---------------------------------------------------------------------------
# The real observation statement, on PostgreSQL.
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_the_observation_query_selects_every_live_failed_run_whatever_its_code(throwaway_database_url: str) -> None:
    """Every ``failed`` run still being retried is watched, whatever its code —
    ``OUTPUT_PARSE_*``, a bare OutputParsingError code, anything (#2529 fix
    pass 1: a prefix filter dropped the permanent #1781 shape). Excluded: a
    failed run outside the liveness bound (abandoned) and any run that is not
    ``failed`` (parsed, published)."""
    from tests.integration_helpers import apply_migrations_from_zero

    apply_migrations_from_zero(throwaway_database_url)
    connection = psycopg2.connect(throwaway_database_url)
    connection.autocommit = True
    try:
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO core.basin (basin_id, basin_name) VALUES ('b-2529', 'b')")
            cursor.execute(
                "INSERT INTO core.basin_version (basin_version_id, basin_id, version_label, geom, active_flag) "
                "VALUES ('bv-2529', 'b-2529', 'v1', ST_SetSRID(ST_GeomFromText("
                "'MULTIPOLYGON(((99 37, 99 39, 101 39, 101 37, 99 37)))'), 4490), true)"
            )
            cursor.execute(
                "INSERT INTO core.river_network_version (river_network_version_id, basin_version_id, "
                "version_label, segment_count) VALUES ('rnv-2529', 'bv-2529', 'v1', 1)"
            )
            cursor.execute(
                "INSERT INTO core.model_instance (model_id, basin_version_id, river_network_version_id, "
                "mesh_version_id, calibration_version_id, shud_code_version, model_package_uri, active_flag, "
                "lifecycle_state) "
                "VALUES ('m-2529', 'bv-2529', 'rnv-2529', 'mesh', 'cal', '1.0', 's3://nhms/m', true, 'active')"
            )
            for run_id, status, code, age in (
                ("run-live", "failed", "OUTPUT_PARSE_DB_ERROR", "10 minutes"),
                ("run-live-blocked", "failed", "OUTPUT_PARSE_COMPRESSED_CHUNK_BLOCKED", "5 hours"),
                ("run-abandoned", "failed", "OUTPUT_PARSE_COMPRESSED_CHUNK_BLOCKED", "26 days"),
                # Bare OutputParsingError codes (workers/output_parser/): the
                # deterministic, never-healing failures.
                ("run-rivqdown-missing", "failed", "RIVQDOWN_NOT_FOUND", "30 minutes"),
                ("run-river-malformed", "failed", "MODEL_RIVER_FILE_MALFORMED", "2 hours"),
                # Formerly excluded by the prefix term; now in the set.
                ("run-other-stage", "failed", "FORCING_HANDOFF_FAILED", "10 minutes"),
                ("run-lookalike", "failed", "OUTPUT_PARSEXDB", "10 minutes"),
                ("run-abandoned-bare", "failed", "RIVQDOWN_EMPTY", "7 days"),
                ("run-healed", "parsed", "OUTPUT_PARSE_DB_ERROR", "10 minutes"),
                ("run-published", "published", None, "10 minutes"),
            ):
                cursor.execute(
                    "INSERT INTO hydro.hydro_run (run_id, run_type, scenario_id, model_id, basin_version_id, "
                    "cycle_time, start_time, end_time, status, run_manifest_uri, error_code, updated_at) "
                    "VALUES (%s, 'forecast', 'sc', 'm-2529', 'bv-2529', now(), now(), now(), %s, 's3://m', %s, "
                    "now() - %s::interval)",
                    (run_id, status, code, age),
                )
    finally:
        connection.close()

    config = alert.config_from_env({"DATABASE_URL": throwaway_database_url})
    floor = datetime.now(UTC) - timedelta(hours=6)
    rows = alert.default_observe(config, floor)

    assert sorted((row.run_id, row.first_error_code) for row in rows) == [
        ("run-live", "OUTPUT_PARSE_DB_ERROR"),
        ("run-live-blocked", "OUTPUT_PARSE_COMPRESSED_CHUNK_BLOCKED"),
        ("run-lookalike", "OUTPUT_PARSEXDB"),
        ("run-other-stage", "FORCING_HANDOFF_FAILED"),
        ("run-river-malformed", "MODEL_RIVER_FILE_MALFORMED"),
        ("run-rivqdown-missing", "RIVQDOWN_NOT_FOUND"),
    ]
    assert all(isinstance(row.run_key, int) and row.updated_at.tzinfo is not None for row in rows)


# ---------------------------------------------------------------------------
# #2590: the extra source.
#
# - `published_reparse`: the latest `PUBLISHED_REPARSE_FAILED` decline of a
#   run that has not parsed since; `declined_at` is its last-updated time and is
#   never renewed, so the run alerts once and then ages out of the liveness
#   bound.
#
# The `legacy_store_refused` class that used to sit beside it went with #1993:
# the writers no longer refuse a formerly legacy-routed forcing version, so such
# a run is an ordinary `failed` run.
# ---------------------------------------------------------------------------

S0 = datetime(2026, 9, 28, 6, 0, tzinfo=UTC)


def _sourced_run(
    run_id: str, *, classification: str, touched: datetime, code: str = "MODEL_RIVER_FILE_MALFORMED"
) -> alert.FailingRun:
    return alert.FailingRun(
        run_id=run_id, run_key=1, first_error_code=code, updated_at=touched, classification=classification
    )


def _sourced_tick(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], now: datetime, rows: list[alert.FailingRun], **env: str
) -> tuple[int, list[str]]:
    environment = {"DATABASE_URL": DSN, "NHMS_PARSE_RESIDENCY_STATE_PATH": str(tmp_path / "state.json"), **env}
    rc = alert.main([], now=now, observe=lambda _config, _floor: list(rows), env=environment)
    return rc, capsys.readouterr().out.splitlines()


def test_a_published_reparse_decline_alerts_once_and_then_ages_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    declined_at = S0
    row = [_sourced_run("run-pub", classification=alert.CLASS_PUBLISHED_REPARSE, touched=declined_at)]
    outcomes = []
    for step in range(13):  # every 30 min for 6 h: declined_at is never renewed
        rc, lines = _sourced_tick(tmp_path, capsys, S0 + TICK + step * TICK, row)
        outcomes.append((rc, lines[0].split(" watched=")[1].split()[0]))

    alerts = [index for index, (rc, _watched) in enumerate(outcomes) if rc == 1]
    assert alerts == [4], outcomes  # first seen at S0+30m, resident 2 h later
    assert outcomes[-1] == (0, "0")  # past the 6 h bound: dropped, no further mail

    rc, lines = _sourced_tick(
        tmp_path, capsys, S0 + TICK + 4 * TICK, row, NHMS_PARSE_RESIDENCY_STATE_PATH=str(tmp_path / "s2")
    )
    assert rc == 0  # a fresh state starts a fresh clock: not resident yet


def test_the_report_names_the_source_and_the_reparse_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    row = [_sourced_run("run-pub", classification=alert.CLASS_PUBLISHED_REPARSE, touched=S0)]
    _sourced_tick(tmp_path, capsys, S0, row, NHMS_PARSE_RESIDENCY_THRESHOLD_HOURS="0")

    rc, lines = _sourced_tick(tmp_path, capsys, S0 + TICK, row, NHMS_PARSE_RESIDENCY_THRESHOLD_HOURS="0")

    assert rc == 0  # already alerted on the first tick
    assert any(
        "run_id=run-pub first_error_code=MODEL_RIVER_FILE_MALFORMED source=published_reparse " in line for line in lines
    ), lines


def test_a_published_compressed_chunk_block_decline_is_reported_with_its_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#2690: the autopipe declines this code for a published run; the lane names it like any other."""
    code = "OUTPUT_PARSE_COMPRESSED_CHUNK_BLOCKED"
    row = [_sourced_run("run-pub", classification=alert.CLASS_PUBLISHED_REPARSE, touched=S0, code=code)]

    rc, lines = _sourced_tick(tmp_path, capsys, S0, row, NHMS_PARSE_RESIDENCY_THRESHOLD_HOURS="0")

    assert rc == 1
    assert any(f"run_id=run-pub first_error_code={code} source=published_reparse " in line for line in lines), lines


def test_the_observer_has_no_legacy_store_class_and_does_not_read_the_forcing_store() -> None:
    """#1993: one fewer class, and the statement stops at ``hydro.hydro_run``.

    A run on a formerly legacy-routed forcing version is watched, alerted and
    re-alerted like any other failed run (the re-alert itself is the test
    below; the classification on a real database is the integration test at the
    end of this module).
    """
    assert not hasattr(alert, "CLASS_LEGACY_STORE_REFUSED")
    assert "timeseries_store" not in alert.OBSERVATION_QUERY
    assert "met.forcing_version" not in alert.OBSERVATION_QUERY
    assert "legacy_store_refused" not in alert.OBSERVATION_QUERY


def test_an_ordinary_failed_run_is_still_re_alerted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    now = S0
    rcs = []
    for _ in range(8):
        row = [_sourced_run("run-failed", classification=alert.CLASS_FAILED, touched=now)]
        rcs.append(_sourced_tick(tmp_path, capsys, now, row)[0])
        now += TICK if len(rcs) < 5 else timedelta(hours=9)

    assert rcs.count(1) == 2, rcs  # first alert, then again once 24 h have passed


@pytest.mark.parametrize(("threshold", "liveness"), [("6", "6"), ("7", ""), ("2", "1")])
def test_a_threshold_not_shorter_than_the_liveness_bound_is_a_config_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], threshold: str, liveness: str
) -> None:
    rc, lines = _sourced_tick(
        tmp_path,
        capsys,
        S0,
        [],
        NHMS_PARSE_RESIDENCY_THRESHOLD_HOURS=threshold,
        NHMS_PARSE_RESIDENCY_RETRY_LIVENESS_HOURS=liveness,
    )

    assert rc == 2
    assert lines[0].startswith(alert.CODE_CONFIG_INVALID)
    assert not (tmp_path / "state.json").exists()


def test_a_failed_row_wins_over_a_decline_for_the_same_run() -> None:
    decline = _sourced_run("run-x", classification=alert.CLASS_PUBLISHED_REPARSE, touched=S0, code="RIVQDOWN_EMPTY")
    failed = _sourced_run("run-x", classification=alert.CLASS_FAILED, touched=S0, code="OUTPUT_PARSE_DB_ERROR")

    assert alert.merge_sources([decline, failed]) == [failed]
    assert alert.merge_sources([failed, decline]) == [failed]


# ---------------------------------------------------------------------------
# The real observation statement, on PostgreSQL.
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_the_observation_query_reads_both_sources_and_ignores_the_forcing_store(
    throwaway_database_url: str,
) -> None:
    from tests.integration_helpers import apply_migrations_from_zero

    apply_migrations_from_zero(throwaway_database_url)
    connection = psycopg2.connect(throwaway_database_url)
    connection.autocommit = True
    try:
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO core.basin (basin_id, basin_name) VALUES ('b-2590', 'b')")
            cursor.execute(
                "INSERT INTO core.basin_version (basin_version_id, basin_id, version_label, geom, active_flag) "
                "VALUES ('bv-2590', 'b-2590', 'v1', ST_SetSRID(ST_GeomFromText("
                "'MULTIPOLYGON(((99 37, 99 39, 101 39, 101 37, 99 37)))'), 4490), true)"
            )
            cursor.execute(
                "INSERT INTO core.river_network_version (river_network_version_id, basin_version_id, "
                "version_label, segment_count) VALUES ('rnv-2590', 'bv-2590', 'v1', 1)"
            )
            cursor.execute(
                "INSERT INTO core.model_instance (model_id, basin_version_id, river_network_version_id, "
                "mesh_version_id, calibration_version_id, shud_code_version, model_package_uri, active_flag, "
                "lifecycle_state) "
                "VALUES ('m-2590', 'bv-2590', 'rnv-2590', 'mesh', 'cal', '1.0', 's3://nhms/m', true, 'active')"
            )
            cursor.execute(
                "INSERT INTO met.data_source (source_id, source_name, source_type, status, adapter_name) "
                "VALUES ('src-2590', 'GFS', 'forecast', 'mock', 'gfs')"
            )
            # The ids keep their historical names; the routing column they once
            # carried is gone at head (migration 000066) and the observer never
            # read it, so the seed does not name it.
            for forcing_id in ("fv-legacy", "fv-narrow"):
                cursor.execute(
                    "INSERT INTO met.forcing_version (forcing_version_id, model_id, source_id, start_time, end_time, "
                    "station_count, forcing_package_uri) "
                    "VALUES (%s, 'm-2590', 'src-2590', now(), now(), 1, 's3://f')",
                    (forcing_id,),
                )
            for run_id, status, code, forcing_id, parsed_ago in (
                ("run-failed-legacy", "failed", "RIVQDOWN_EMPTY", "fv-legacy", None),
                ("run-failed-narrow", "failed", "OUTPUT_PARSE_DB_ERROR", "fv-narrow", None),
                ("run-pub-latest", "published", None, "fv-narrow", "3 hours"),
                ("run-pub-reparsed", "published", None, "fv-narrow", "5 minutes"),
                ("run-pub-old", "published", None, "fv-narrow", "3 days"),
                ("run-pub-other-reason", "published", None, "fv-narrow", "3 hours"),
                ("run-pub-never-parsed", "published", None, None, None),
            ):
                cursor.execute(
                    "INSERT INTO hydro.hydro_run (run_id, run_type, scenario_id, model_id, basin_version_id, "
                    "forcing_version_id, cycle_time, start_time, end_time, status, run_manifest_uri, error_code, "
                    "parsed_at, updated_at) "
                    "VALUES (%s, 'forecast', 'sc', 'm-2590', 'bv-2590', %s, now(), now(), now(), %s, 's3://m', %s, "
                    "now() - %s::interval, now() - interval '10 minutes')",
                    (run_id, forcing_id, status, code, parsed_ago),
                )
            for run_id, reason, detail, ago, mtime in (
                ("run-pub-latest", "PUBLISHED_REPARSE_FAILED", "RIVQDOWN_EMPTY: first", "2 hours", 1.0),
                ("run-pub-latest", "PUBLISHED_REPARSE_FAILED", "MODEL_RIVER_FILE_MALFORMED: latest", "1 hour", 2.0),
                ("run-pub-reparsed", "PUBLISHED_REPARSE_FAILED", "RIVQDOWN_EMPTY: repaired since", "1 hour", 1.0),
                ("run-pub-old", "PUBLISHED_REPARSE_FAILED", "RIVQDOWN_EMPTY: aged out", "7 hours", 1.0),
                ("run-pub-other-reason", "APPLY_COMPRESSED_CHUNK_BLOCKED", "chunk", "1 hour", 1.0),
                ("run-pub-never-parsed", "PUBLISHED_REPARSE_FAILED", None, "30 minutes", 1.0),
            ):
                cursor.execute(
                    "INSERT INTO ops.ingest_recompute_decline "
                    "(run_id, init_state_id, product_mtime, reason_code, detail, declined_at) "
                    "VALUES (%s, '', %s, %s, %s, now() - %s::interval)",
                    (run_id, mtime, reason, detail, ago),
                )
    finally:
        connection.close()

    config = alert.config_from_env({"DATABASE_URL": throwaway_database_url})
    rows = alert.default_observe(config, datetime.now(UTC) - timedelta(hours=6))

    assert [(row.run_id, row.first_error_code, row.classification) for row in rows] == [
        # #1993: its forcing version's column still reads `legacy`; nobody looks.
        ("run-failed-legacy", "RIVQDOWN_EMPTY", "failed"),
        ("run-failed-narrow", "OUTPUT_PARSE_DB_ERROR", "failed"),
        ("run-pub-latest", "MODEL_RIVER_FILE_MALFORMED", "published_reparse"),
        ("run-pub-never-parsed", "", "published_reparse"),
    ]


# ---------------------------------------------------------------------------
# #3576: a lock held beyond the bound is reported, not skipped forever.
# The bound (900 s) is the unit's TimeoutStartSec=300 plus the 180 s systemd
# needs to kill a oneshot that reaches it, with margin; the holder stamps the
# lock file's mtime with its own `now`, a blocked pass reads that stamp.
# ---------------------------------------------------------------------------

LOCK_BOUND_SECONDS = 900
_RUNBOOK = "docs/runbooks/production-ops/parse-failure-residency-alert.md"
_SKIP_LINE = "parse-failure-residency: another instance holds the lock; tick skipped"
_VALID_STATE = json.dumps({"schema_version": 1, "runs": {}})


def _lock_file(tmp_path: Path) -> Path:
    return tmp_path / "state" / "state.json.lock"


def _hold_lock_with_mtime(tmp_path: Path, mtime: int) -> int:
    """Another pass's descriptor holding the lock, the lock file's mtime set to ``mtime`` (epoch seconds)."""
    _lock_file(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(_lock_file(tmp_path), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.utime(_lock_file(tmp_path), (mtime, mtime))
    return fd


def _write_state_text(tmp_path: Path, text: str) -> bytes:
    state_path = tmp_path / "state" / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(text, encoding="utf-8")
    return state_path.read_bytes()


def _held_minutes(line: str) -> str:
    (value,) = [token.split("=", 1)[1] for token in line.split() if token.startswith("held_minutes=")]
    return value


def _held_tick(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], mtime: int, *, now: datetime = T0
) -> tuple[int, list[str], _Observer, float]:
    """One pass while another descriptor holds the lock stamped ``mtime``; returns the lock mtime after it."""
    observer = _Observer()
    fd = _hold_lock_with_mtime(tmp_path, mtime)
    try:
        rc = alert.main([], now=now, observe=observer, env=_env(tmp_path, NHMS_PARSE_RESIDENCY_THRESHOLD_HOURS="0"))
        after = os.stat(_lock_file(tmp_path)).st_mtime
    finally:
        os.close(fd)
    return rc, capsys.readouterr().out.splitlines(), observer, after


@pytest.mark.parametrize(
    "offset_seconds", [-899, -900, 901, 3600], ids=["899s-ago", "900s-ago", "901s-ahead", "1h-ahead"]
)
def test_a_lock_held_within_the_bound_still_skips_the_tick_with_the_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], offset_seconds: int
) -> None:
    before = _write_state_text(tmp_path, _VALID_STATE)
    mtime = int(T0.timestamp()) + offset_seconds

    rc, lines, observer, after = _held_tick(tmp_path, capsys, mtime)

    assert rc == 0
    assert lines == [_SKIP_LINE]
    assert (tmp_path / "state" / "state.json").read_bytes() == before
    assert observer.floors == []
    assert after == mtime  # a blocked pass never stamps


@pytest.mark.parametrize("state", ["absent", "valid", "corrupt"])
def test_a_lock_held_beyond_the_bound_is_exit_2_lock_held_naming_the_lock(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    state_path = tmp_path / "state" / "state.json"
    before = None
    if state == "valid":
        before = _write_state_text(tmp_path, _VALID_STATE)
    elif state == "corrupt":
        before = _write_state_text(tmp_path, "{not json")
    mtime = int(T0.timestamp()) - (LOCK_BOUND_SECONDS + 1)

    rc, lines, observer, after = _held_tick(tmp_path, capsys, mtime)

    assert rc == 2
    assert len(lines) == 1, lines
    assert lines[0].startswith("PARSE_FAILURE_RESIDENCY_LOCK_HELD reason="), lines
    assert str(_lock_file(tmp_path)) in lines[0]
    assert _held_minutes(lines[0]) == "15"
    assert lines[0].endswith(f"runbook={_RUNBOOK}")
    if before is None:
        assert not state_path.exists()
    else:
        assert state_path.read_bytes() == before
    assert observer.floors == []
    assert after == mtime


def test_a_lock_held_for_hours_reports_its_age_in_whole_minutes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 5 h 59 s: floor 300, rounding 301.
    rc, lines, _observer, _after = _held_tick(tmp_path, capsys, int(T0.timestamp()) - 5 * 3600 - 59)

    assert rc == 2
    assert _held_minutes(lines[0]) == "300", lines


def test_the_pass_holding_the_lock_stamps_its_own_now_and_a_stale_unheld_stamp_is_no_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    later = T0 + timedelta(minutes=30)

    rc_first, lines_first = _tick(tmp_path, capsys, T0, [])
    first_mtime = os.stat(_lock_file(tmp_path)).st_mtime
    rc_second, lines_second = _tick(tmp_path, capsys, later, [])
    second_mtime = os.stat(_lock_file(tmp_path)).st_mtime

    # The second pass finds a 30-minute-old stamp and nobody holding the lock: a normal pass.
    assert (rc_first, rc_second) == (0, 0)
    assert lines_first[0].startswith("parse-failure-residency now=2026-09-19T05:55:00Z watched=0 ")
    assert lines_second[0].startswith("parse-failure-residency now=2026-09-19T06:25:00Z watched=0 ")
    assert int(first_mtime) == int(T0.timestamp())
    assert int(second_mtime) == int(later.timestamp())


def test_a_lock_that_cannot_be_stamped_is_config_invalid_and_the_lock_is_released(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _write_state_text(tmp_path, _VALID_STATE)
    stamped: list[object] = []

    def refuse(target: object, *args: object, **kwargs: object) -> None:
        stamped.append(target)
        raise OSError("utime refused")

    monkeypatch.setattr(alert.os, "utime", refuse)
    observer = _Observer([_row("run-a")])
    rc = alert.main([], now=T0, observe=observer, env=_env(tmp_path))
    monkeypatch.undo()
    lines = capsys.readouterr().out.splitlines()

    assert rc == 2
    _assert_typed(lines, "CONFIG_INVALID")
    assert "utime refused" in lines[0]
    assert len(stamped) == 1
    assert observer.floors == []
    assert (tmp_path / "state" / "state.json").read_bytes() == before
    # Released: another descriptor takes it at once ...
    probe = os.open(_lock_file(tmp_path), os.O_RDWR)
    try:
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(probe, fcntl.LOCK_UN)
    finally:
        os.close(probe)
    # ... and the next pass is a normal one.
    rc_next, lines_next = _tick(tmp_path, capsys, T0 + TICK, [])
    assert rc_next == 0
    assert lines_next[0].startswith("parse-failure-residency now=2026-09-19T06:25:00Z watched=0 ")


def _directive_values(path: Path, key: str) -> list[str]:
    return [line.split("=", 1)[1] for line in _directives(path) if line.startswith(f"{key}=")]


def test_the_lock_bound_covers_the_longest_hold_of_a_pass_started_by_the_unit() -> None:
    # A oneshot reaching TimeoutStartSec gets SIGTERM, SIGKILL after the default
    # 90 s stop timeout, and is failed after another 90 s.
    (timeout_start,) = _directive_values(_SERVICE_PATH, "TimeoutStartSec")
    assert _directive_values(_SERVICE_PATH, "TimeoutStopSec") == []
    assert alert.LOCK_HELD_MAX_SECONDS > int(timeout_start) + 180
