"""Behaviour pins for the stall probe of the compute role's DB-free scheduler (issue #2570).

Every test drives the probe through a fake ``systemctl`` shim that records each
invocation, a pinned clock (``--now``), a real on-disk evidence tree under
``tmp_path`` and a temporary receipt root.  No real systemd, no Slurm, no
database, no production path.

Honest oracle statement: this module is new, so "red on master" would only mean
"the file does not exist".  The oracle is the behaviour table below --- the
twelve non-healthy verdicts, the precedence between them, the four pass shapes,
the ordering rules and the fail-closed rules --- each of which is falsifiable
against a plausible wrong implementation and several of which were built to red
on a specific one (lexical ordering, truncate-before-exclude, a status
allowlist for neutral, ``ActiveState == "active"`` as the liveness test).

Test anchors are the task numbers of
``openspec/changes/node22-scheduler-stall-probe/tasks.md``.

Issue #2662 adds the ``i``-series at the end of the module (OpenSpec change
``scheduler-held-exits-and-stall-probe``, tasks 3.1-3.4): the in-flight-held
pass shape, the in-flight time gate and the frontier suppression bypass.  Its
freeze fixture is a RECONSTRUCTION, not a replay.  The real pass artifacts of
the #2655 freeze (2026-09-25T16:45Z onwards) and the tracker of that moment
were deleted by evidence retention before this change was written, so the
fixture is rebuilt from the values measured on the retired node-22 host and recorded in the
issue body: 96 candidates per pass, 94 skipped as ``active_duplicate_pipeline``
and 2 as ``terminal_hydro_success``, all at cycle 2026-09-25T00Z for sources
``gfs`` and ``IFS``, zero blocked, zero submitted, ``status=planned`` with a
progress guard; the last submitting pass ``scheduler_2026092516_1436f9714b94``
started 2026-09-25T16:45:42Z; 340 zero-submission passes followed until the
probe receipt of 2026-09-27T03:18:31Z; and the four tracker entries with their
measured counts.  The row shape is the one the real writer produces
(``{**SchedulerCandidate.to_dict(), "reason": ...}``), reduced to the keys the
writer's own summary tier keeps.  Individual pass start times between the two
measured instants are evenly spaced, which is an assumption.

Issue #2912 adds the ``j``-series after it (OpenSpec change
``node22-config-hygiene``, task 2.1): the root-blocked run predicate, its
threshold, the ``scheduler_root_blocked`` verdict slot and the receipt block.
Its real-artifact case is likewise a RECONSTRUCTION: no artifact of the compute role is
checked into this repository, so the pass is rebuilt from the writer's key set
(``services/orchestrator/scheduler_runtime.py`` root-preflight branch).

Issue #2969 adds the ``k``-series at the end (OpenSpec change
``stall-probe-preflight-boundaries``): the three sibling guard-less preflight
boundaries, the shared preflight-blocked run, its receipt block and the writer
parity over the whole boundary set.  Its ``/ghdc`` flip replay is likewise a
reconstruction from the writer's ``db_free_runtime_preflight_blocked`` branch.

Issue #3443 adds the ``n``-series at the end: static pins that bind the
runbook's manual no-progress check and the verdict 4 / 7 disposals to the
scheduler unit's ``StandardOutput=`` / ``StandardError=`` ``append:`` files,
and the §6.2.3 snapshot diff to its non-empty guard.  They pin "the page agrees
with the unit", not which stream carries the token; that the token lands in the
stderr file is an inference (the circuit has not opened on the compute control
host since the cutover), see ``docs/runbooks/receipts/
2026-11-29-issue-3443-no-progress-token-location.md``.

Issue #3480 adds the ``z``-series at the end (OpenSpec change
``name-where-a-leftover-compute-env-lives``, tasks 3.1-3.4): the stall probe's
copy of ``parse_systemd_timestamp`` under a pinned host zone (``TZ``), and the
probe end to end on the literal ``... UTC`` timestamps the compute control host
(``Etc/UTC``) prints.  Every other fixture in this module renders through
``_systemd_timestamp``, i.e. with the test host's own ``%Z``, so without this
series the UTC-token branch the production host walks is unpinned.  Mutants it
was built to red on: the UTC-token branch removed (z1 under the two non-UTC
zones, z3 and z4 under ``America/New_York`` and ``Asia/Shanghai``); the
local-zone branch replaced by UTC (z2); ``Z`` dropped from the UTC token set
(z1, ``Z`` under the two non-UTC zones).  Since #3484 a misread into the
future (z3 under ``America/New_York``) is ``probe_failed``, and one that stays
in the past shifts the trigger's age (z3 and z4 under ``Asia/Shanghai``, z4
under ``America/New_York``); the age stays pinned beside the verdict.

Issue #3484 adds the ``a``-series at the end (OpenSpec change
``future-instants-are-untrustworthy-probe-evidence``, task 1.4): a last
trigger, or the newest pass's recorded ``started_at``, more than five minutes
after ``now`` is ``probe_failed`` whether or not the service is running, and an
instant at or under five minutes ahead grades as before.  a1 is the issue's
own geometry: a two-minutes-old trigger printed with its UTC wall time and a
non-UTC token, read under ``America/New_York``, lands 238 minutes ahead.
Mutants it was built to red on: the trigger check removed (a1, a1b, a2); the
``started_at`` check removed (a3); either check skipped while the service is
running (a2, a3 running); the comparison made ``>=`` (a4 exactly-at); the
tolerance set to 300 minutes (a1, a1b).
"""

from __future__ import annotations

import ast
import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts import node22_scheduler_stall_health as probe

NOW = datetime(2026, 9, 23, 12, 0, tzinfo=UTC)
PROBE_SOURCE = Path(probe.__file__)
UNIT_DIR = Path(__file__).resolve().parents[1] / "infra" / "systemd"
SERVICE_UNIT = UNIT_DIR / "nhms-node22-scheduler-stall-health.service"
TIMER_UNIT = UNIT_DIR / "nhms-node22-scheduler-stall-health.timer"
RUNBOOK = Path(__file__).resolve().parents[1] / "docs" / "runbooks" / "production-ops" / "stuck-detection.md"

# The verbs the probe must never contain, matched on word boundaries so the
# verdict names (`timer_stopped`, `timer_not_enabled`) and the artifact field
# `started_at` are not false positives.
MUTATION_VERBS = re.compile(
    r"\b(start|stop|enable|disable|restart|reload|daemon-reload)\b", re.IGNORECASE
)

# The libpq selector set the compute role's units clear.  Written out literally rather
# than read from the precedent probe's unit file.
PG_ENVIRONMENT_VARIABLES = (
    "DATABASE_URL",
    "PIPELINE_DATABASE_URL",
    "PGAPPNAME",
    "PGCHANNELBINDING",
    "PGCLIENTENCODING",
    "PGCONNECT_TIMEOUT",
    "PGDATABASE",
    "PGDATESTYLE",
    "PGGEQO",
    "PGGSSDELEGATION",
    "PGGSSENCMODE",
    "PGGSSLIB",
    "PGHOST",
    "PGHOSTADDR",
    "PGKRBSRVNAME",
    "PGLOADBALANCEHOSTS",
    "PGLOCALEDIR",
    "PGMAXPROTOCOLVERSION",
    "PGMINPROTOCOLVERSION",
    "PGOPTIONS",
    "PGPASSFILE",
    "PGPASSWORD",
    "PGPORT",
    "PGREQUIREAUTH",
    "PGREQUIREPEER",
    "PGREQUIRESSL",
    "PGSERVICE",
    "PGSERVICEFILE",
    "PGSSLCERT",
    "PGSSLCERTMODE",
    "PGSSLCOMPRESSION",
    "PGSSLCRL",
    "PGSSLCRLDIR",
    "PGSSLKEY",
    "PGSSLMAXPROTOCOLVERSION",
    "PGSSLMINPROTOCOLVERSION",
    "PGSSLMODE",
    "PGSSLNEGOTIATION",
    "PGSSLROOTCERT",
    "PGSSLSNI",
    "PGSSL_CERT_FILE",
    "PGSSL_KEY_FILE",
    "PGSSL_ROOT_CERT_FILE",
    "PGSYSCONFDIR",
    "PGTARGETSESSIONATTRS",
    "PGTZ",
    "PGUSER",
)

# Spelled as a literal rather than read from the probe: the name is part of
# the operator contract (a drop-in spells it), so a rename must red here.
ENV_IN_FLIGHT_MINUTES = "NHMS_SCHEDULER_STALL_IN_FLIGHT_MINUTES"
# #2912: the root-blocked threshold, spelled literally for the same reason.
ENV_ROOT_BLOCKED_MINUTES = "NHMS_SCHEDULER_STALL_ROOT_BLOCKED_MINUTES"

# Small thresholds keep the fixtures readable.  `SCAN_LIMIT` obeys the probe's
# own config rule, `SCAN_LIMIT - HOUR_BUCKET_MARGIN > max(no_submission, lock)`:
# 16 - 12 = 4 > 3, the smallest scan the rule admits for these thresholds.
BASE_CONFIG = {
    probe.ENV_NO_SUBMISSION_PASSES: "3",
    probe.ENV_LOCK_PASSES: "2",
    probe.ENV_CIRCUIT_PASSES: "3",
    probe.ENV_SCAN_LIMIT: "16",
    probe.ENV_LIMIT_LOOKBACK_MINUTES: "120",
    probe.ENV_MAX_TRIGGER_AGE_MINUTES: "360",
    probe.ENV_MAX_PASS_AGE_MINUTES: "360",
    # #2662: the in-flight time gate.  It is bounded by the scan window ---
    # (16 - 12 - 1) x 5 = 15 minutes is the largest gate this scan admits ---
    # and the pre-#2662 fixtures in this module space their passes ten
    # minutes apart in runs short enough to stay under it.
    ENV_IN_FLIGHT_MINUTES: "15",
    # #2912: the root-blocked threshold shares that reachable bound, so the
    # shipped 60 would be refused here.  10 is the floor (two timer
    # intervals); every test that runs on this config proves it is accepted.
    ENV_ROOT_BLOCKED_MINUTES: "10",
}

ALL_ENV_NAMES = (
    probe.ENV_TIMER_UNIT,
    probe.ENV_SERVICE_UNIT,
    probe.ENV_SYSTEMCTL,
    probe.ENV_EVIDENCE_ROOT,
    probe.ENV_RECEIPT_ROOT,
    probe.ENV_MAX_TRIGGER_AGE_MINUTES,
    probe.ENV_MAX_PASS_AGE_MINUTES,
    probe.ENV_LIMIT_LOOKBACK_MINUTES,
    probe.ENV_LOCK_PASSES,
    probe.ENV_NO_SUBMISSION_PASSES,
    probe.ENV_CIRCUIT_PASSES,
    ENV_IN_FLIGHT_MINUTES,
    ENV_ROOT_BLOCKED_MINUTES,
    probe.ENV_SUPPRESSED_REASONS,
    probe.ENV_SCAN_LIMIT,
    probe.ENV_MAX_ENTRIES_SCANNED,
    probe.ENV_JSON,
)

SUPPRESSED_REASON = "ambiguous_fallback_match:comment_accounting_unproven"


# ---------------------------------------------------------------------------
# Fakes / helpers
# ---------------------------------------------------------------------------


def _systemd_timestamp(moment: datetime) -> str:
    """Render an instant the way ``systemctl show`` does.

    Built in the *local* zone so the string round-trips through the probe's
    parser on any host, exactly as it does on the compute control host.
    """

    return moment.astimezone().strftime("%a %Y-%m-%d %H:%M:%S %Z")


def _render(properties: dict[str, str]) -> str:
    return "\n".join(f"{key}={value}" for key, value in properties.items()) + "\n"


def _timer_properties(
    *,
    unit_file_state: str = "enabled",
    active_state: str = "active",
    sub_state: str = "waiting",
    last_trigger: str | None = None,
) -> dict[str, str]:
    return {
        "UnitFileState": unit_file_state,
        "ActiveState": active_state,
        "SubState": sub_state,
        "LastTriggerUSec": (
            _systemd_timestamp(NOW - timedelta(minutes=6)) if last_trigger is None else last_trigger
        ),
    }


def _service_properties(
    *,
    unit_file_state: str = "static",
    active_state: str = "inactive",
    sub_state: str = "dead",
    result: str = "success",
) -> dict[str, str]:
    """The idle geometry measured on the retired node-22 host between passes."""

    return {
        "UnitFileState": unit_file_state,
        "ActiveState": active_state,
        "SubState": sub_state,
        "Result": result,
    }


def _in_flight_service_properties() -> dict[str, str]:
    """The MEASURED in-flight geometry of the `Type=oneshot` scheduler.

    Not `active`: a oneshot never reaches that state while its ExecStart runs.
    Building a fixture with `ActiveState=active` here would rubber-stamp the
    exact bug the liveness gate exists to prevent.
    """

    return _service_properties(active_state="activating", sub_state="start")


def _write_fake_systemctl(
    tmp_path: Path,
    *,
    timer_properties: dict[str, str],
    service_properties: dict[str, str],
    exit_code: int = 0,
    timer_text: str | None = None,
    service_text: str | None = None,
) -> tuple[Path, Path]:
    """Create a fake ``systemctl`` that logs every invocation it receives.

    It dispatches on the unit-name argument, so the timer query and the service
    query get their own payloads, and it records the full argument vector so a
    test can prove only read-only subcommands were ever used.
    """

    log = tmp_path / "systemctl.log"
    timer_payload = tmp_path / "timer-show.txt"
    service_payload = tmp_path / "service-show.txt"
    timer_payload.write_text(timer_text if timer_text is not None else _render(timer_properties))
    service_payload.write_text(
        service_text if service_text is not None else _render(service_properties)
    )
    script = tmp_path / "fake-systemctl"
    script.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> {log}\n'
        f"if [ {exit_code} -ne 0 ]; then exit {exit_code}; fi\n"
        'for arg in "$@"; do\n'
        '  case "$arg" in\n'
        f"    *.timer) cat {timer_payload}; exit 0 ;;\n"
        f"    *.service) cat {service_payload}; exit 0 ;;\n"
        "  esac\n"
        "done\n"
        "exit 0\n"
    )
    script.chmod(0o755)
    return script, log


def _pass_payload(
    *,
    started_at: datetime,
    status: str = "planned",
    submitted: int = 0,
    blocked: int = 0,
    guard: bool = True,
    counts: bool = True,
    pass_id: str = "scheduler_2026092312_000000000000",
    skipped: list[dict[str, object]] | None = None,
    execution_boundary: object = None,
) -> dict[str, object]:
    """Build a terminal pass artifact with the shape the writer produces.

    ``execution_boundary`` is written only when given, so every pre-#2912
    fixture keeps the legacy shape that carries no such key.

    ``skipped`` are ``skipped_candidates`` rows (see ``_skip_row``); they are
    disjoint from the blocked candidates and counted in ``candidate_count``,
    exactly as ``scheduler_runtime`` totals the three lists.
    """

    payload: dict[str, object] = {
        "schema_version": "nhms.production_scheduler.pass_evidence.v1",
        "pass_id": pass_id,
        "status": status,
        "started_at": started_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
    }
    if counts:
        payload["counts"] = {
            "candidate_count": submitted + blocked + len(skipped or []),
            "blocked_candidate_count": blocked,
            "submitted_count": submitted,
            "skipped_candidate_count": len(skipped or []),
        }
    else:
        # The measured degraded shape: the `counts` block exists but the two
        # graded keys are absent, which is exactly the resource-limit fallback.
        payload["counts"] = {"candidate_count": 0}
    if guard:
        payload["progress_guard"] = {"status": "passed", "max_no_progress_steps": 256}
    if skipped is not None:
        payload["candidates"] = []
        payload["blocked_candidates"] = []
        payload["skipped_candidates"] = skipped
    if execution_boundary is not None:
        payload["execution_boundary"] = execution_boundary
    return payload


def _skip_row(
    reason: str,
    source: str,
    cycle: datetime,
    *,
    basin: str = "basins_qhh",
    status: str = "skipped",
) -> dict[str, object]:
    """One ``skipped_candidates`` row: ``{**SchedulerCandidate.to_dict(), "reason": reason}``.

    ``status`` is the candidate's own status for an ordinary skip; the two
    permanent-exclusion writers overwrite it with ``"excluded"`` (see
    ``_lineage_exclusion_row``).

    Reduced to the keys the writer's summary tier keeps
    (``scheduler_evidence_payload._BOUNDED_CANDIDATE_SUMMARY_KEYS``), which is
    also every key the probe reads.  ``source`` and ``source_id`` are the same
    configured id and both cycle keys carry the same ``...Z`` string.
    """

    cycle_text = cycle.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return {
        "candidate_id": f"{source}:{cycle_text}:{basin}",
        "source": source,
        "source_id": source,
        "cycle_time": cycle_text,
        "cycle_time_utc": cycle_text,
        "basin_id": basin,
        "model_id": f"{basin}_shud",
        "status": status,
        "reason": reason,
    }


#: What `scheduler_candidates` writes for a model whose state-lineage cutover
#: is later than the cycle (#1735): a PERMANENT exclusion, nothing is running.
#: Both literals are pinned to the writer by the e6 parity test.
LINEAGE_EXCLUSION_REASON = "lineage_scoped_out_pre_cutover"
EXCLUDED_STATUS = "excluded"


def _lineage_exclusion_row(source: str, cycle: datetime, *, basin: str = "basins_new") -> dict[str, object]:
    return _skip_row(LINEAGE_EXCLUSION_REASON, source, cycle, basin=basin, status=EXCLUDED_STATUS)


def _pass_name(minutes_ago: int, suffix: str, *, pre_execution: bool = False) -> str:
    cycle = (NOW - timedelta(minutes=minutes_ago)).strftime("%Y%m%d%H")
    extension = ".pre_execution.json" if pre_execution else ".json"
    return f"scheduler_{cycle}_{suffix}{extension}"


def _write_pass(root: Path, name: str, payload: dict[str, object] | None, *, raw: str | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / name
    path.write_text(raw if raw is not None else json.dumps(payload))
    return path


def _evidence_root(tmp_path: Path) -> Path:
    root = tmp_path / "evidence"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _healthy_passes(root: Path, count: int = 3) -> None:
    """A handful of ordinary passes: recent, submitting, nothing blocked."""

    for index in range(count):
        minutes = 5 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(
                started_at=NOW - timedelta(minutes=minutes), status="submitted", submitted=2
            ),
        )


def _write_tracker(
    root: Path,
    entries: list[dict[str, object]],
    *,
    schema_version: str = probe.TRACKER_SCHEMA_VERSION,
    raw: str | None = None,
) -> Path:
    path = root / probe.TRACKER_FILENAME
    if raw is not None:
        path.write_text(raw)
        return path
    path.write_text(json.dumps({"schema_version": schema_version, "entries": entries}))
    return path


def _tracker_entry(
    *,
    reason: str,
    consecutive_passes: int,
    subject_kind: str = "candidate",
    subject_id: str = "gfs:2026-09-23T00:00:00+00:00",
) -> dict[str, object]:
    return {
        "adapter": subject_kind,
        "subject_kind": subject_kind,
        "subject_id": subject_id,
        "reason": reason,
        "consecutive_passes": consecutive_passes,
        "first_pass_id": "scheduler_2026092300_000000000000",
        "last_pass_id": "scheduler_2026092312_000000000000",
    }


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    evidence_root: Path | None = None,
    receipt_root: Path | None = None,
    timer_properties: dict[str, str] | None = None,
    service_properties: dict[str, str] | None = None,
    systemctl_exit_code: int = 0,
    systemctl_path: str | None = None,
    timer_text: str | None = None,
    service_text: str | None = None,
    config: dict[str, str] | None = None,
    now: datetime | None = NOW,
    extra_argv: list[str] | None = None,
) -> tuple[int, Path, Path]:
    """Run the probe end-to-end; return (exit status, receipt root, call log)."""

    script, log = _write_fake_systemctl(
        tmp_path,
        timer_properties=timer_properties if timer_properties is not None else _timer_properties(),
        service_properties=(
            service_properties if service_properties is not None else _service_properties()
        ),
        exit_code=systemctl_exit_code,
        timer_text=timer_text,
        service_text=service_text,
    )
    for name in ALL_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(
        probe.ENV_SYSTEMCTL, systemctl_path if systemctl_path is not None else str(script)
    )
    root = evidence_root if evidence_root is not None else _evidence_root(tmp_path)
    receipts = receipt_root if receipt_root is not None else tmp_path / "stall-receipts"
    monkeypatch.setenv(probe.ENV_EVIDENCE_ROOT, str(root))
    monkeypatch.setenv(probe.ENV_RECEIPT_ROOT, str(receipts))
    for key, value in {**BASE_CONFIG, **(config or {})}.items():
        monkeypatch.setenv(key, value)
    argv = [
        *([] if now is None else ["--now", now.isoformat().replace("+00:00", "Z")]),
        *(extra_argv or []),
    ]
    return probe.main(argv), receipts, log


def _receipt(root: Path) -> dict:
    return json.loads((root / "latest.json").read_text())


def _verdict(root: Path) -> str:
    return _receipt(root)["verdict"]


# ---------------------------------------------------------------------------
# 3.1 -- the thirteen verdicts, each with its exit status
# ---------------------------------------------------------------------------


def test_v12_a_healthy_lane_is_ok_and_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(root, [])

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 0
    assert _verdict(receipts) == "ok"


def test_v2_a_timer_that_is_not_enabled_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        timer_properties=_timer_properties(unit_file_state="disabled"),
    )

    assert status == 1
    assert _verdict(receipts) == "timer_not_enabled"


def test_v3_an_inactive_timer_with_an_idle_service_is_timer_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        timer_properties=_timer_properties(active_state="inactive", sub_state="dead"),
    )

    assert status == 1
    assert _verdict(receipts) == "timer_stopped"


def test_v4_a_non_success_result_is_scheduler_service_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """3.4b -- fail closed on ANY non-success result, no failure allowlist."""

    root = _evidence_root(tmp_path)
    _healthy_passes(root)

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        service_properties=_service_properties(result="exit-code"),
    )

    assert status == 1
    assert _verdict(receipts) == "scheduler_service_failed"


@pytest.mark.parametrize("result", ["exit-code", "signal", "timeout", "core-dump", "resources", "oops"])
def test_v4_every_non_success_result_value_fires(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result: str
) -> None:
    """A value-by-value pin: an allowlist implementation reds on `oops`."""

    root = _evidence_root(tmp_path)
    _healthy_passes(root)

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        service_properties=_service_properties(result=result),
    )

    assert status == 1
    assert _verdict(receipts) == "scheduler_service_failed"


def test_v5_an_overdue_last_trigger_with_an_idle_service_is_not_triggering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        timer_properties=_timer_properties(
            last_trigger=_systemd_timestamp(NOW - timedelta(minutes=400))
        ),
    )

    assert status == 1
    assert _verdict(receipts) == "scheduler_not_triggering"


def test_v6_an_evidence_root_with_no_terminal_pass_is_evidence_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Distinct from `evidence_stale`: nothing has ever been written here."""

    root = _evidence_root(tmp_path)
    _write_tracker(root, [])
    _write_pass(
        root,
        _pass_name(5, "0" * 12, pre_execution=True),
        _pass_payload(started_at=NOW - timedelta(minutes=5)),
    )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 1
    assert _verdict(receipts) == "evidence_unavailable"


def test_v7_healthy_units_with_an_old_newest_artifact_is_evidence_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _write_pass(
        root,
        _pass_name(400, "0" * 12),
        _pass_payload(started_at=NOW - timedelta(minutes=400), status="submitted", submitted=1),
    )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 1
    assert _verdict(receipts) == "evidence_stale"


def test_v8_a_resource_limit_pass_in_the_window_is_pass_limit_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_pass(
        root,
        _pass_name(40, "f" * 12),
        _pass_payload(
            started_at=NOW - timedelta(minutes=40), status="resource_limit_blocked", counts=False
        ),
    )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 1
    assert _verdict(receipts) == "pass_limit_blocked"


def test_v9_a_run_of_lock_contended_passes_is_its_own_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    for index in range(2):
        minutes = 5 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(
                started_at=NOW - timedelta(minutes=minutes), status="lock_contended", counts=False
            ),
        )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 1
    assert _verdict(receipts) == "lock_contended_persistent"


# #3164: `signals.lock_contended_reason`. The scheduler lease refuses on
# configuration with the SAME `lock_contended` status ordinary contention
# writes (`scheduler_lease.py` acquire -> `scheduler_runtime.py`), so the
# reason the lease wrote is the only thing that tells the two apart. The lock
# block below is the DB-free safe-code shape the runtime writes.
RETIRED_KEY_LOCK_REASON = "retired_lock_guard_mode_key:NHMS_SCHEDULER_LEASE_GUARD_MODE"
LOCK_CONTENDED_ANCHOR = "#stall-lock-contended-persistent"


def _lock_block(reason: object = None, *, with_reason: bool = True) -> dict[str, object]:
    lock: dict[str, object] = {
        "acquired": False,
        "contention": True,
        "lock_path": "[local-path]",
        "lock_type": "file",
        "existing_lock": {"raw": None},
    }
    if with_reason:
        lock["reason"] = reason
    return lock


def _lock_contended_run(root: Path, lock: object, *, count: int = 2) -> None:
    for index in range(count):
        minutes = 5 + index * 10
        payload = _pass_payload(started_at=NOW - timedelta(minutes=minutes), status="lock_contended", counts=False)
        payload["lock"] = lock
        _write_pass(root, _pass_name(minutes, f"{index:012x}"), payload)


def _run_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, lock: object) -> tuple[int, dict]:
    base = tmp_path / name
    base.mkdir()
    root = _evidence_root(base)
    _lock_contended_run(root, lock)
    status, receipts, _log = _run(base, monkeypatch, evidence_root=root)
    return status, _receipt(receipts)


def test_v9b_a_config_refused_lease_names_its_reason_beside_the_streak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, receipt = _run_in(tmp_path, monkeypatch, "refused", _lock_block(RETIRED_KEY_LOCK_REASON))

    assert status == 1
    assert receipt["verdict"] == "lock_contended_persistent"
    assert receipt["exit_code"] == 1
    assert receipt["runbook"].endswith(LOCK_CONTENDED_ANCHOR)
    assert receipt["signals"]["lock_contended_streak"] == 2
    assert receipt["signals"]["lock_contended_reason"] == (
        "retired_lock_guard_mode_key:NHMS_SCHEDULER_LEASE_GUARD_MODE"
    )


def test_v9c_ordinary_contention_records_a_null_reason_and_the_same_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused_status, refused = _run_in(tmp_path, monkeypatch, "refused", _lock_block(RETIRED_KEY_LOCK_REASON))
    status, receipt = _run_in(tmp_path, monkeypatch, "contended", _lock_block(with_reason=False))

    assert status == refused_status == 1
    assert receipt["signals"]["lock_contended_reason"] is None
    # The reason is informational only: verdict, exit code, anchor, streak and
    # every other signal are exactly what the config-refused run produced.
    for key in ("verdict", "exit_code", "runbook", "passes"):
        assert receipt[key] == refused[key], key
    other = {key: value for key, value in receipt["signals"].items() if key != "lock_contended_reason"}
    refused_other = {key: value for key, value in refused["signals"].items() if key != "lock_contended_reason"}
    assert other == refused_other


@pytest.mark.parametrize(
    "lock",
    [
        _lock_block(None),
        _lock_block(42),
        _lock_block(["unsafe_lock_guard_mode"]),
        _lock_block({"code": "unsafe_lock_guard_mode"}),
        "unsafe_lock_guard_mode",
        None,
    ],
    ids=["null-reason", "int-reason", "list-reason", "object-reason", "lock-is-a-string", "lock-is-null"],
)
def test_v9d_a_non_string_reason_is_null_and_never_probe_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lock: object
) -> None:
    status, receipt = _run_in(tmp_path, monkeypatch, "odd", lock)

    assert status == 1
    assert receipt["verdict"] == "lock_contended_persistent"
    assert receipt["runbook"].endswith(LOCK_CONTENDED_ANCHOR)
    assert receipt["evidence"]["unreadable"] == []
    assert receipt["signals"]["lock_contended_reason"] is None


def test_v9e_the_reason_is_null_when_the_newest_pass_is_not_lock_contended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    # Older config-refused passes, then a newest pass that submitted work.
    for index, minutes in enumerate((15, 25)):
        payload = _pass_payload(started_at=NOW - timedelta(minutes=minutes), status="lock_contended", counts=False)
        payload["lock"] = _lock_block(RETIRED_KEY_LOCK_REASON)
        _write_pass(root, _pass_name(minutes, f"{index:012x}"), payload)
    _write_pass(
        root,
        _pass_name(5, "0000000000ff"),
        _pass_payload(started_at=NOW - timedelta(minutes=5), status="submitted", submitted=2),
    )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["signals"]["lock_contended_streak"] == 0
    assert "lock_contended_reason" in receipt["signals"]
    assert receipt["signals"]["lock_contended_reason"] is None


def test_v9f_the_reason_is_clipped_like_every_other_evidence_string(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _status, receipt = _run_in(tmp_path, monkeypatch, "long", _lock_block("r" * 300))

    assert receipt["signals"]["lock_contended_reason"] == "r" * 256


def test_v10_sustained_blocked_work_is_submission_stalled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    for index in range(3):
        minutes = 5 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(started_at=NOW - timedelta(minutes=minutes), blocked=4),
        )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 1
    assert _verdict(receipts) == "submission_stalled"


def test_v11_an_unsuppressed_tracker_entry_opens_the_circuit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(root, [_tracker_entry(reason="blocked:predecessor_pending", consecutive_passes=3)])

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 1
    assert _verdict(receipts) == "no_progress_circuit_open"


def test_v1_an_unreadable_systemd_query_is_probe_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)

    status, receipts, _log = _run(
        tmp_path, monkeypatch, evidence_root=root, systemctl_exit_code=7
    )

    assert status == 1
    assert _verdict(receipts) == "probe_failed"


# ---------------------------------------------------------------------------
# 3.2 -- precedence
# ---------------------------------------------------------------------------


def test_p1_a_dead_lane_outranks_a_resource_limit_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_pass(
        root,
        _pass_name(10, "f" * 12),
        _pass_payload(
            started_at=NOW - timedelta(minutes=10), status="resource_limit_blocked", counts=False
        ),
    )

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        timer_properties=_timer_properties(active_state="inactive", sub_state="dead"),
    )
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "timer_stopped"
    # The outranked observation stays readable.
    assert receipt["signals"]["resource_limit_passes_in_window"] == 1


def test_p2_the_resource_limit_verdict_outranks_the_open_circuit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_pass(
        root,
        _pass_name(10, "f" * 12),
        _pass_payload(
            started_at=NOW - timedelta(minutes=10), status="resource_limit_blocked", counts=False
        ),
    )
    _write_tracker(root, [_tracker_entry(reason="blocked:predecessor_pending", consecutive_passes=9)])

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "pass_limit_blocked"
    assert receipt["signals"]["circuit_open_entries"] == 1


def test_p3_stale_evidence_outranks_the_submission_streak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    for index in range(3):
        minutes = 400 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(started_at=NOW - timedelta(minutes=minutes), blocked=4),
        )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "evidence_stale"
    assert receipt["signals"]["no_submission_streak"] == 3


# ---------------------------------------------------------------------------
# 3.3 / 3.4 -- a pass in flight is never graded as a dead lane
# ---------------------------------------------------------------------------


def test_l1_a_long_pass_in_flight_is_not_graded_as_a_stopped_timer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The measured in-flight geometry, with BOTH backstops already overdue.

    A `Type=oneshot` reports `activating` while its ExecStart runs, so an
    implementation that tests `ActiveState == "active"` grades this healthy
    193-minute pass as three separate failures at once.
    """

    root = _evidence_root(tmp_path)
    _write_pass(
        root,
        _pass_name(400, "0" * 12),
        _pass_payload(started_at=NOW - timedelta(minutes=400), status="submitted", submitted=1),
    )
    _write_tracker(root, [])

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        timer_properties=_timer_properties(
            active_state="active",
            sub_state="running",
            last_trigger=_systemd_timestamp(NOW - timedelta(minutes=400)),
        ),
        service_properties=_in_flight_service_properties(),
    )
    verdict = _verdict(receipts)

    assert verdict not in {"timer_stopped", "scheduler_not_triggering", "evidence_stale"}
    assert verdict == "ok"
    assert status == 0


def test_l2_the_in_flight_gate_does_not_silence_the_remaining_signals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate suppresses three verdicts, not the whole tick."""

    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_pass(
        root,
        _pass_name(10, "f" * 12),
        _pass_payload(
            started_at=NOW - timedelta(minutes=10), status="resource_limit_blocked", counts=False
        ),
    )

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        timer_properties=_timer_properties(active_state="active", sub_state="running"),
        service_properties=_in_flight_service_properties(),
    )

    assert status == 1
    assert _verdict(receipts) == "pass_limit_blocked"


def test_l3_an_inactive_timer_while_a_pass_runs_is_not_graded_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The conjunction is conservative: the service alone answers for the lane."""

    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(root, [])

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        timer_properties=_timer_properties(active_state="inactive", sub_state="dead"),
        service_properties=_in_flight_service_properties(),
    )

    assert status == 0
    assert _verdict(receipts) == "ok"


def test_l3b_a_failed_oneshot_is_not_mistaken_for_a_pass_in_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`SubState != "dead"` is NOT equivalent to "the lane is working".

    A oneshot whose run exited non-zero reports `failed`/`failed`.  Read as
    running, it gates off the stopped-timer verdict and the tick reports the
    lower-precedence service-failure verdict instead --- a precedence
    inversion on the geometry where both hold.
    """

    root = _evidence_root(tmp_path)
    _healthy_passes(root)

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        timer_properties=_timer_properties(active_state="inactive", sub_state="dead"),
        service_properties=_service_properties(
            active_state="failed", sub_state="failed", result="exit-code"
        ),
    )
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "timer_stopped"
    assert receipt["service"]["running"] is False


def test_l4_the_running_predicate_treats_activating_and_a_live_sub_state_as_running() -> None:
    """The unit-level pin on the single gate behind verdicts 3, 5 and 7."""

    assert probe.service_is_running(_in_flight_service_properties()) is True
    assert probe.service_is_running(_service_properties(active_state="active", sub_state="running")) is True
    assert (
        probe.service_is_running(_service_properties(active_state="deactivating", sub_state="final-sigterm"))
        is True
    )
    assert probe.service_is_running(_service_properties()) is False
    assert (
        probe.service_is_running(_service_properties(active_state="failed", sub_state="failed"))
        is False
    )
    assert "activating" in probe.SERVICE_RUNNING_ACTIVE_STATES
    assert probe.SERVICE_NOT_RUNNING_SUB_STATES == frozenset({"dead", "failed"})


# ---------------------------------------------------------------------------
# 3.5 / 3.6 / 3.7 -- ordering, mtime, and exclusion before truncation
# ---------------------------------------------------------------------------


def _reversed_order_evidence(root: Path) -> None:
    """Lexically greatest name carries the OLDEST recorded start.

    The one and only pass that submitted work is the lexically smallest and
    the chronologically newest, so an implementation that grades in filename
    order sees two consecutive blocked passes and reports the streak.
    """

    _write_pass(
        root,
        "scheduler_2026092312_aaaaaaaaaaaa.json",
        _pass_payload(started_at=NOW, status="submitted", submitted=1),
    )
    _write_pass(
        root,
        "scheduler_2026092312_ffffffffffff.json",
        _pass_payload(started_at=NOW - timedelta(minutes=10), blocked=4),
    )
    _write_pass(
        root,
        "scheduler_2026092312_eeeeeeeeeeee.json",
        _pass_payload(started_at=NOW - timedelta(minutes=20), blocked=4),
    )


def test_o1_recency_comes_from_started_at_not_from_the_filename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _reversed_order_evidence(root)

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        config={
            probe.ENV_NO_SUBMISSION_PASSES: "2",
            probe.ENV_SCAN_LIMIT: "15",
            # #2662: a scan of 15 spans (15 - 12 - 1) x 5 = 10 minutes.
            ENV_IN_FLIGHT_MINUTES: "10",
        },
    )
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["evidence"]["newest_started_at"] == NOW.isoformat().replace("+00:00", "Z")
    assert receipt["signals"]["no_submission_streak"] == 0


def test_o2_rewriting_a_modification_time_changes_no_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _reversed_order_evidence(root)
    config = {
        probe.ENV_NO_SUBMISSION_PASSES: "2",
        probe.ENV_SCAN_LIMIT: "15",
        # #2662: a scan of 15 spans (15 - 12 - 1) x 5 = 10 minutes.
        ENV_IN_FLIGHT_MINUTES: "10",
    }

    before_status, before_receipts, _log = _run(
        tmp_path, monkeypatch, evidence_root=root, config=config
    )
    before = _verdict(before_receipts)

    future = (NOW + timedelta(hours=1)).timestamp()
    os.utime(root / "scheduler_2026092312_eeeeeeeeeeee.json", (future, future))

    after_status, after_receipts, _log = _run(
        tmp_path, monkeypatch, evidence_root=root, config=config
    )

    assert before == "ok"
    assert _verdict(after_receipts) == before
    assert after_status == before_status == 0


def test_o3_a_pre_execution_snapshot_does_not_displace_its_terminal_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scan is exactly full, and the snapshot sits at the boundary.

    Fifteen terminal artifacts fill `scan_limit=15`.  The single pass that
    submitted work is the lexically smallest name, and its pre-execution
    snapshot sorts immediately above it.  An implementation that truncates to
    fifteen names BEFORE dropping snapshots keeps the snapshot and discards
    that terminal artifact, leaving a window of nothing but blocked passes.
    """

    root = _evidence_root(tmp_path)
    boundary = "scheduler_2026092312_000000000000.json"
    _write_pass(root, boundary, _pass_payload(started_at=NOW, status="submitted", submitted=1))
    _write_pass(
        root,
        "scheduler_2026092312_000000000000.pre_execution.json",
        _pass_payload(started_at=NOW, status="planned"),
    )
    for index in range(14):
        suffix = chr(ord("a") + index) + "0" * 11
        _write_pass(
            root,
            f"scheduler_2026092312_{suffix}.json",
            _pass_payload(started_at=NOW - timedelta(minutes=10 + index * 5), blocked=4),
        )

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        config={
            probe.ENV_NO_SUBMISSION_PASSES: "2",
            probe.ENV_LOCK_PASSES: "2",
            probe.ENV_SCAN_LIMIT: "15",
            # #2662: a scan of 15 spans (15 - 12 - 1) x 5 = 10 minutes.
            ENV_IN_FLIGHT_MINUTES: "10",
        },
    )
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["evidence"]["terminal_passes_parsed"] == 15
    assert receipt["signals"]["no_submission_streak"] == 0


# ---------------------------------------------------------------------------
# 3.8 / 3.8b / 3.9 -- the four pass shapes
# ---------------------------------------------------------------------------


def test_s1_a_pass_that_submitted_work_breaks_the_streak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _write_pass(
        root,
        _pass_name(5, "0" * 12),
        _pass_payload(started_at=NOW - timedelta(minutes=5), status="submitted", submitted=1, blocked=4),
    )
    for index in range(3):
        minutes = 15 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index + 1:012x}"),
            _pass_payload(started_at=NOW - timedelta(minutes=minutes), blocked=4),
        )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["signals"]["no_submission_streak"] == 0
    assert receipt["passes"]["progress_count"] == 1


def test_s2_a_pass_holding_blocked_candidates_extends_the_streak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    for index in range(3):
        minutes = 5 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(started_at=NOW - timedelta(minutes=minutes), blocked=4),
        )

    _status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert receipt["verdict"] == "submission_stalled"
    assert receipt["passes"]["blocked_count"] == 3


def test_s3_a_pass_with_no_blocked_candidate_breaks_the_streak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Work that no longer appears blocked is no longer stalled."""

    root = _evidence_root(tmp_path)
    _write_pass(
        root, _pass_name(5, "0" * 12), _pass_payload(started_at=NOW - timedelta(minutes=5))
    )
    for index in range(3):
        minutes = 15 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index + 1:012x}"),
            _pass_payload(started_at=NOW - timedelta(minutes=minutes), blocked=4),
        )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["passes"]["idle_count"] == 1
    assert receipt["signals"]["no_submission_streak"] == 0


def test_s4_a_pass_without_a_progress_guard_does_not_break_the_streak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An early-exit pass sits inside a run of blocked passes.

    It has no status string of its own, so a status allowlist cannot reach it
    and it would fall through to the idle case and reset the streak.
    """

    root = _evidence_root(tmp_path)
    shapes = ["blocked", "neutral", "blocked", "blocked", "blocked"]
    for index, shape in enumerate(shapes):
        minutes = 5 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(
                started_at=NOW - timedelta(minutes=minutes),
                blocked=0 if shape == "neutral" else 4,
                guard=shape != "neutral",
            ),
        )

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        # Prefix 17 - 12 = 5 walks all five passes, so the oldest one is graded.
        config={probe.ENV_SCAN_LIMIT: "17"},
    )
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "submission_stalled"
    assert receipt["passes"]["neutral_count"] == 1
    assert receipt["signals"]["no_submission_streak"] == 4


def test_s5_a_pass_without_a_progress_guard_does_not_extend_the_streak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    shapes = ["neutral", "neutral", "neutral", "idle", "blocked"]
    for index, shape in enumerate(shapes):
        minutes = 5 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(
                started_at=NOW - timedelta(minutes=minutes),
                blocked=4 if shape == "blocked" else 0,
                guard=shape != "neutral",
            ),
        )

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        # Prefix 17 - 12 = 5 puts the trailing blocked pass inside the search,
        # so only the idle pass stands between it and the streak.
        config={probe.ENV_SCAN_LIMIT: "17"},
    )
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["passes"]["neutral_count"] == 3
    assert receipt["signals"]["no_submission_streak"] == 0


def test_s6_an_absent_count_makes_a_pass_neutral_not_zero_and_not_probe_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """3.9 -- the degraded resource-limit artifact, outside the lookback.

    Placed outside the lookback window so the higher-precedence resource-limit
    verdict does not decide the tick, leaving the streak arithmetic itself
    observable.  Read as zero submissions it would either extend the streak to
    three (if the blocked count also defaulted) or break it as idle; neither is
    what the receipt must show.
    """

    root = _evidence_root(tmp_path)
    _write_pass(
        root,
        _pass_name(5, "0" * 12),
        _pass_payload(
            started_at=NOW - timedelta(minutes=5), status="resource_limit_blocked", counts=False
        ),
    )
    for index in range(2):
        minutes = 15 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index + 1:012x}"),
            _pass_payload(started_at=NOW - timedelta(minutes=minutes), blocked=4),
        )

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        # The lookback floor is 30 minutes; the degraded pass is 5 minutes old,
        # so it is pushed out of the window by pinning the clock instead.
        now=NOW + timedelta(minutes=200),
        config={probe.ENV_MAX_PASS_AGE_MINUTES: "240", probe.ENV_LIMIT_LOOKBACK_MINUTES: "30"},
    )
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["passes"]["neutral_count"] == 1
    assert receipt["signals"]["no_submission_streak"] == 2
    assert receipt["signals"]["resource_limit_passes_in_window"] == 0


@pytest.mark.parametrize("status_value", ["restart_reconciled", "preflight_blocked"])
def test_s7_a_fully_observed_pass_is_classified_by_its_counts_whatever_its_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status_value: str
) -> None:
    """Regression on the shape of the first pass of the #2570 incident.

    `scheduler_2026092223_7e6955b406ba.json` is `restart_reconciled`, carries a
    progress guard, submitted nothing and held 47 blocked candidates.  A status
    allowlist for neutral would skip exactly the evidence this probe exists to
    catch.  `preflight_blocked` is the same argument from the other side: the
    scheduler counts it, so the probe must too.
    """

    root = _evidence_root(tmp_path)
    for index in range(3):
        minutes = 5 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(
                started_at=NOW - timedelta(minutes=minutes),
                status=status_value,
                submitted=0,
                blocked=47,
                guard=True,
            ),
        )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "submission_stalled"
    assert receipt["passes"]["blocked_count"] == 3
    assert receipt["passes"]["neutral_count"] == 0


# Newest-first shapes under the SHIPPED defaults.  The first one is the
# Phase 3 P1: twenty-one blocked passes with one neutral pass at position 3.
# Walked inside a window equal to the threshold (`max(20, 5) = 20`) the neutral
# pass spends a slot and the streak tops out at 19, so the verdict could never
# fire in production.  The second is the other side of the same boundary: the
# neutral pass is still skipped, but an idle pass halts the search one short of
# the threshold, so the wider search bound does not buy a streak it has not got.
SHIPPED_DEFAULT_STREAKS = {
    "neutral_interleaved": (
        ["blocked", "blocked", "neutral", *["blocked"] * 19],
        "submission_stalled",
        21,
    ),
    "idle_halts_one_short": (
        [*["blocked"] * 10, "neutral", *["blocked"] * 9, "idle", *["blocked"] * 5],
        "ok",
        19,
    ),
}


@pytest.mark.parametrize("case", sorted(SHIPPED_DEFAULT_STREAKS))
def test_s8_a_neutral_pass_does_not_cost_the_streak_a_position_at_the_shipped_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    shapes, expected, expected_streak = SHIPPED_DEFAULT_STREAKS[case]
    shipped = {
        probe.ENV_NO_SUBMISSION_PASSES: "20",
        probe.ENV_LOCK_PASSES: "5",
        probe.ENV_SCAN_LIMIT: "96",
        probe.ENV_CIRCUIT_PASSES: "20",
        ENV_IN_FLIGHT_MINUTES: "360",
    }
    # The literals ARE the shipped defaults; if a default moves, this test must
    # be re-derived rather than silently exercising some other geometry.
    assert (
        probe.DEFAULT_NO_SUBMISSION_PASSES,
        probe.DEFAULT_LOCK_PASSES,
        probe.DEFAULT_SCAN_LIMIT,
        probe.DEFAULT_CIRCUIT_PASSES,
    ) == (20, 5, 96, 20)
    # Re-derived for #2662, which moved the scan default 64 -> 96 so the
    # in-flight time gate is reachable.  Both shapes are unchanged by it: the
    # search still walks 23 / 26 passes, well inside either prefix, and the
    # longest run here spans 200 minutes, under the 360-minute gate.

    root = _evidence_root(tmp_path)
    for index, shape in enumerate(shapes):
        minutes = 5 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(
                started_at=NOW - timedelta(minutes=minutes),
                blocked=4 if shape == "blocked" else 0,
                guard=shape != "neutral",
            ),
        )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root, config=shipped)
    receipt = _receipt(receipts)

    assert receipt["verdict"] == expected
    assert status == (0 if expected == "ok" else 1)
    assert receipt["signals"]["no_submission_streak"] == expected_streak
    assert receipt["signals"]["no_submission_neutral_skipped"] == 1
    assert receipt["signals"]["no_submission_passes"] == 20
    # The search bound is the ordering-safe prefix, not the threshold.
    assert receipt["evidence"]["streak_window"] == 96 - probe.HOUR_BUCKET_MARGIN


def test_s9_a_guarded_resource_limit_pass_with_zero_counts_does_not_break_the_streak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The resource-limit shape the writer CAN produce and the probe had missed.

    `scheduler_runtime.py` writes `counts` with both graded keys at zero on
    that path and attaches `progress_guard` whenever the error details carry
    one.  Without the status rule that pass reads as idle and resets the
    streak; the scheduler itself says resource-limit-aborted passes neither
    count nor clear.  Pushed outside the lookback (as in s6) so the
    higher-precedence resource-limit verdict does not decide the tick.
    """

    root = _evidence_root(tmp_path)
    shapes = ["blocked", "limit", "blocked", "blocked"]
    for index, shape in enumerate(shapes):
        minutes = 5 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(
                started_at=NOW - timedelta(minutes=minutes),
                status="resource_limit_blocked" if shape == "limit" else "planned",
                submitted=0,
                blocked=0 if shape == "limit" else 4,
                guard=True,
                counts=True,
            ),
        )

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        now=NOW + timedelta(minutes=200),
        config={
            probe.ENV_MAX_PASS_AGE_MINUTES: "240",
            probe.ENV_LIMIT_LOOKBACK_MINUTES: "30",
        },
    )
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "submission_stalled"
    assert receipt["signals"]["resource_limit_passes_in_window"] == 0
    assert receipt["passes"]["neutral_count"] == 1
    assert receipt["passes"]["idle_count"] == 0
    assert receipt["signals"]["no_submission_streak"] == 3
    assert receipt["signals"]["no_submission_neutral_skipped"] == 1


# ---------------------------------------------------------------------------
# 3.10 / 3.11 -- streak and window boundaries
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("blocked_passes", "expected"), [(2, "ok"), (3, "submission_stalled")])
def test_b1_the_streak_fires_at_the_configured_count_and_not_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, blocked_passes: int, expected: str
) -> None:
    root = _evidence_root(tmp_path)
    for index in range(blocked_passes):
        minutes = 5 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(started_at=NOW - timedelta(minutes=minutes), blocked=4),
        )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert _verdict(receipts) == expected
    assert status == (0 if expected == "ok" else 1)


def test_b2_one_submitting_pass_inside_the_window_breaks_the_streak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    for index in range(3):
        minutes = 5 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(
                started_at=NOW - timedelta(minutes=minutes),
                status="submitted" if index == 1 else "planned",
                submitted=1 if index == 1 else 0,
                blocked=4,
            ),
        )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 0
    assert _verdict(receipts) == "ok"


@pytest.mark.parametrize(
    ("minutes_ago", "expected"), [(90, "pass_limit_blocked"), (200, "ok")]
)
def test_b3_the_resource_limit_verdict_is_a_window_not_a_newest_pass_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minutes_ago: int, expected: str
) -> None:
    """The degraded pass is never the newest one in either case."""

    root = _evidence_root(tmp_path)
    _write_pass(
        root,
        _pass_name(5, "0" * 12),
        _pass_payload(started_at=NOW - timedelta(minutes=5), status="submitted", submitted=1),
    )
    _write_pass(
        root,
        _pass_name(minutes_ago, "f" * 12),
        _pass_payload(
            started_at=NOW - timedelta(minutes=minutes_ago),
            status="resource_limit_blocked",
            counts=False,
        ),
    )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert _verdict(receipts) == expected
    assert status == (0 if expected == "ok" else 1)


def test_b4_the_lookback_window_is_not_shortened_by_the_streak_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A busy lane: the degraded pass is older than the four-pass streak window.

    Graded over the streak window alone it would be invisible; the lookback is
    a time window over every artifact the probe read.
    """

    root = _evidence_root(tmp_path)
    for index in range(6):
        minutes = 5 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(started_at=NOW - timedelta(minutes=minutes), status="submitted", submitted=1),
        )
    _write_pass(
        root,
        _pass_name(100, "f" * 12),
        _pass_payload(
            started_at=NOW - timedelta(minutes=100), status="resource_limit_blocked", counts=False
        ),
    )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "pass_limit_blocked"
    assert receipt["evidence"]["streak_window_passes"] == 4
    assert receipt["evidence"]["lookback_window_passes"] == 7


@pytest.mark.parametrize(("limit_passes", "listed", "truncated"), [(2, 2, 0), (22, 20, 2)])
def test_b5_the_receipt_names_the_resource_limit_passes_it_graded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    limit_passes: int,
    listed: int,
    truncated: int,
) -> None:
    """The runbook tells the operator to open those artifacts, so name them.

    Bounded like every other receipt list: past `MAX_RECEIPT_LIST_ENTRIES`
    the overflow is counted, never silently dropped.
    """

    root = _evidence_root(tmp_path)
    _write_pass(
        root,
        _pass_name(1, "0" * 12),
        _pass_payload(started_at=NOW - timedelta(minutes=1), status="submitted", submitted=1),
    )
    written = []
    for index in range(limit_passes):
        minutes = 5 + index * 4
        name = _pass_name(minutes, f"{index + 1:012x}")
        written.append(name)
        _write_pass(
            root,
            name,
            _pass_payload(
                started_at=NOW - timedelta(minutes=minutes),
                status="resource_limit_blocked",
                counts=False,
            ),
        )

    status, receipts, _log = _run(
        tmp_path, monkeypatch, evidence_root=root, config={probe.ENV_SCAN_LIMIT: "40"}
    )
    signals = _receipt(receipts)["signals"]

    assert status == 1
    assert signals["resource_limit_passes_in_window"] == limit_passes
    assert len(signals["resource_limit_pass_names"]) == listed
    assert signals["resource_limit_pass_names_truncated"] == truncated
    assert set(signals["resource_limit_pass_names"]) <= set(written)
    # Newest first, so the list clips away the oldest, not the freshest.
    assert signals["resource_limit_pass_names"][0] == written[0]


# ---------------------------------------------------------------------------
# 3.12 -- suppression
# ---------------------------------------------------------------------------


def test_sp1_a_chronic_entry_does_not_mask_a_new_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(
        root,
        [
            _tracker_entry(reason=SUPPRESSED_REASON, consecutive_passes=1300, subject_kind="job"),
            _tracker_entry(reason="blocked:predecessor_pending", consecutive_passes=3),
        ],
    )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "no_progress_circuit_open"
    assert [row["reason"] for row in receipt["suppressed"]] == [SUPPRESSED_REASON]


def test_sp2_only_chronic_entries_grade_healthy_but_stay_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(
        root,
        [
            _tracker_entry(reason=SUPPRESSED_REASON, consecutive_passes=1300, subject_kind="job"),
            _tracker_entry(reason=SUPPRESSED_REASON, consecutive_passes=1198, subject_id="gfs:b"),
        ],
    )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert [row["consecutive_passes"] for row in receipt["suppressed"]] == [1300, 1198]
    assert {row["matched_rule"] for row in receipt["suppressed"]} == {SUPPRESSED_REASON}


def test_sp3_suppression_matches_the_reason_exactly_not_as_a_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(
        root,
        [_tracker_entry(reason=SUPPRESSED_REASON + ":extra", consecutive_passes=9)],
    )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 1
    assert _verdict(receipts) == "no_progress_circuit_open"


@pytest.mark.parametrize(
    "scenario", ["evidence_stale", "pass_limit_blocked", "submission_stalled", "timer_stopped"]
)
def test_sp4_suppression_never_reaches_any_other_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    root = _evidence_root(tmp_path)
    timer = _timer_properties()
    if scenario == "evidence_stale":
        _write_pass(
            root,
            _pass_name(400, "0" * 12),
            _pass_payload(started_at=NOW - timedelta(minutes=400), status="submitted", submitted=1),
        )
    elif scenario == "pass_limit_blocked":
        _healthy_passes(root)
        _write_pass(
            root,
            _pass_name(10, "f" * 12),
            _pass_payload(
                started_at=NOW - timedelta(minutes=10),
                status="resource_limit_blocked",
                counts=False,
            ),
        )
    elif scenario == "submission_stalled":
        for index in range(3):
            minutes = 5 + index * 10
            _write_pass(
                root,
                _pass_name(minutes, f"{index:012x}"),
                _pass_payload(started_at=NOW - timedelta(minutes=minutes), blocked=4),
            )
    else:
        _healthy_passes(root)
        timer = _timer_properties(active_state="inactive", sub_state="dead")
    _write_tracker(
        root, [_tracker_entry(reason=SUPPRESSED_REASON, consecutive_passes=1300, subject_kind="job")]
    )

    status, receipts, _log = _run(
        tmp_path, monkeypatch, evidence_root=root, timer_properties=timer
    )

    assert status == 1
    assert _verdict(receipts) == scenario


# ---------------------------------------------------------------------------
# 3.13 -- fail-closed
# ---------------------------------------------------------------------------


def test_f1_an_oversize_artifact_is_probe_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    payload = _pass_payload(started_at=NOW - timedelta(minutes=1))
    payload["padding"] = "x" * (probe.MAX_EVIDENCE_BYTES + 16)
    _write_pass(root, _pass_name(1, "f" * 12), payload)

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 1
    assert _verdict(receipts) == "probe_failed"


def test_f2_a_symlinked_artifact_is_probe_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps(_pass_payload(started_at=NOW)))
    (root / _pass_name(1, "f" * 12)).symlink_to(target)

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 1
    assert _verdict(receipts) == "probe_failed"


def test_f3_a_non_regular_artifact_is_probe_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    (root / _pass_name(1, "f" * 12)).mkdir()

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 1
    assert _verdict(receipts) == "probe_failed"


def test_f4_an_unparseable_artifact_is_probe_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_pass(root, _pass_name(1, "f" * 12), None, raw="{not json")

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 1
    assert _verdict(receipts) == "probe_failed"


def test_f5_an_artifact_without_a_started_at_is_probe_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    payload = _pass_payload(started_at=NOW)
    del payload["started_at"]
    _write_pass(root, _pass_name(1, "f" * 12), payload)

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 1
    assert _verdict(receipts) == "probe_failed"


def test_f6_an_unrecognised_tracker_schema_is_probe_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(root, [], schema_version="nhms.scheduler.no_progress_tracker.v2")

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 1
    assert _verdict(receipts) == "probe_failed"


def test_f7_a_malformed_tracker_row_is_probe_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(root, [{"subject_kind": "job", "subject_id": "x", "reason": "y"}])

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 1
    assert _verdict(receipts) == "probe_failed"


def test_f8_unparseable_systemctl_output_is_probe_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)

    status, receipts, _log = _run(
        tmp_path, monkeypatch, evidence_root=root, service_text="Failed to get properties\n"
    )

    assert status == 1
    assert _verdict(receipts) == "probe_failed"


def test_f9_a_missing_systemctl_binary_is_probe_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        systemctl_path=str(tmp_path / "no-such-systemctl"),
    )

    assert status == 1
    assert _verdict(receipts) == "probe_failed"


def test_f10_reaching_the_enumeration_bound_is_probe_failed_not_a_silent_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`os.scandir` returns filesystem order, so a truncated listing is ungradable."""

    root = _evidence_root(tmp_path)
    for index in range(20):
        minutes = 5 + index
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(started_at=NOW - timedelta(minutes=minutes), status="submitted", submitted=1),
        )

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        # The smallest bound the config admits (it must be >= SCAN_LIMIT = 16),
        # still below the twenty entries on disk.
        config={probe.ENV_MAX_ENTRIES_SCANNED: "16"},
    )

    assert status == 1
    assert _verdict(receipts) == "probe_failed"


def test_f10c_a_catch_up_sized_evidence_root_is_graded_under_the_default_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #3120: the old 4096 default blinded the probe on a catch-up burst.

    6185 entries were measured on the retired node-22 host, every one inside the 90-day retention
    window.  With NO override the default must cover that volume; f10 keeps
    proving that an explicit bound below the entry count still fails closed.
    """

    # No override reaches the probe: `_run` clears every probe variable and
    # BASE_CONFIG does not carry this one.
    assert probe.ENV_MAX_ENTRIES_SCANNED not in BASE_CONFIG
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    # One more than the old default on its own; non-pass names, so each costs
    # one directory entry and nothing else.
    for index in range(4097):
        name = f"filler-{index:05d}.txt"
        assert not probe.is_terminal_pass_filename(name)
        (root / name).touch()

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert not [row for row in receipt["errors"] if "more than" in row]
    assert probe.DEFAULT_MAX_ENTRIES_SCANNED == 65536


def test_f10b_every_damaged_artifact_is_listed_not_just_the_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An operator holding `probe_failed` needs the whole list to act on."""

    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    for index in range(3):
        _write_pass(root, _pass_name(1 + index, f"{0xF0 + index:012x}"), None, raw="{not json")

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "probe_failed"
    assert len(receipt["evidence"]["unreadable"]) == 3
    assert {row.split(": ")[-1] for row in receipt["evidence"]["unreadable"]} == {
        _pass_name(1 + index, f"{0xF0 + index:012x}") for index in range(3)
    }


def test_f11_an_unparseable_last_trigger_is_probe_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        timer_properties=_timer_properties(last_trigger="whenever"),
    )

    assert status == 1
    assert _verdict(receipts) == "probe_failed"


def test_f11b_an_absent_tracker_is_an_observation_not_unreadable_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ENOENT is a definite answer; every other tracker failure is not.

    The circuit writes the tracker on its first enabled fully-observed pass and
    the runbook documents the absent state as the ordinary first-pass shape, so
    an absent file is recorded as "no entries" rather than graded probe-failed.
    Pinned so that tightening it to probe-failed becomes a visible decision
    instead of a silent one.
    """

    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    assert not (root / probe.TRACKER_FILENAME).exists()

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["signals"]["tracker_present"] is False
    assert receipt["signals"]["tracker_entries"] == 0


def test_f12_a_never_triggered_timer_with_an_idle_service_is_not_graded_healthy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)

    status, receipts, _log = _run(
        tmp_path, monkeypatch, evidence_root=root, timer_properties=_timer_properties(last_trigger="")
    )

    assert status == 1
    assert _verdict(receipts) == "scheduler_not_triggering"


# ---------------------------------------------------------------------------
# 3.16 -- configuration refusal precedes evidence gathering
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "override",
    [
        {probe.ENV_MAX_PASS_AGE_MINUTES: "60"},
        {probe.ENV_MAX_TRIGGER_AGE_MINUTES: "10"},
        {probe.ENV_LIMIT_LOOKBACK_MINUTES: "15"},
        {probe.ENV_LOCK_PASSES: "1"},
        {probe.ENV_NO_SUBMISSION_PASSES: "1"},
        {probe.ENV_CIRCUIT_PASSES: "0"},
        {probe.ENV_SCAN_LIMIT: "14"},
        {probe.ENV_MAX_ENTRIES_SCANNED: "3"},
        {probe.ENV_MAX_PASS_AGE_MINUTES: "not-a-number"},
        # #2662: below the two-timer-interval floor, and above what the scan
        # window can span ((16 - 12 - 1) x 5 = 15 minutes at BASE_CONFIG).
        {ENV_IN_FLIGHT_MINUTES: "9"},
        {ENV_IN_FLIGHT_MINUTES: "16"},
        # #2912: below the two-timer-interval floor (twice), and above the
        # same 15-minute reachable bound.  10 is accepted: it is BASE_CONFIG's
        # own value, so every test in this module runs on it.
        {ENV_ROOT_BLOCKED_MINUTES: "9"},
        {ENV_ROOT_BLOCKED_MINUTES: "5"},
        {ENV_ROOT_BLOCKED_MINUTES: "16"},
    ],
)
def test_c1_an_out_of_range_threshold_is_refused_before_any_evidence_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override: dict[str, str]
) -> None:
    """The evidence tree is poisoned, so reading it would cost exit 1, not 2."""

    root = _evidence_root(tmp_path)
    _write_pass(root, _pass_name(1, "f" * 12), None, raw="{not json")

    status, receipts, log = _run(
        tmp_path, monkeypatch, evidence_root=root, config=override
    )

    assert status == 2
    assert not log.exists(), "systemctl was invoked before the configuration was validated"
    assert not (receipts / "latest.json").exists()


def test_c2_an_evidence_root_that_is_not_a_directory_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    not_a_directory = tmp_path / "evidence-file"
    not_a_directory.write_text("{}")

    status, _receipts, log = _run(tmp_path, monkeypatch, evidence_root=not_a_directory)

    assert status == 2
    assert not log.exists()


def test_c3_a_receipt_root_inside_the_evidence_root_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The probe's own output must never enter readiness discovery or retention."""

    root = _evidence_root(tmp_path)
    _healthy_passes(root)

    status, _receipts, log = _run(
        tmp_path, monkeypatch, evidence_root=root, receipt_root=root / "stall-health"
    )

    assert status == 2
    assert not log.exists()


def test_c4_the_shipped_defaults_satisfy_the_probes_own_range_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A default that its own validator would refuse is a unit that never runs."""

    root = _evidence_root(tmp_path)
    for name in ALL_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(probe.ENV_EVIDENCE_ROOT, str(root))

    config = probe.load_config()

    # The range rule itself, spelled against the thresholds rather than
    # against `streak_window` (which is DERIVED from `scan_limit`, so a check
    # written against it would be true by construction).
    assert config.scan_limit - probe.HOUR_BUCKET_MARGIN > max(
        config.no_submission_passes, config.lock_passes
    )
    # The streak search bound must hold strictly more than the threshold, or
    # a single neutral pass inside it makes `submission_stalled` unreachable.
    assert config.streak_window == config.scan_limit - probe.HOUR_BUCKET_MARGIN
    assert config.streak_window > config.no_submission_passes
    assert config.max_entries_scanned >= config.scan_limit
    # #2662: the shipped gate is reachable across the shipped safe prefix at
    # the timer's minimum cadence, and clears the longest healthy run the
    # repository records (193.9-minute pass + 79-minute forecast).
    assert config.in_flight_minutes == 360
    assert config.in_flight_minutes <= (config.streak_window - 1) * probe.MIN_INTER_PASS_MINUTES
    assert config.in_flight_minutes > 193.9 + 79
    assert config.suppressed_reasons == frozenset({SUPPRESSED_REASON})
    assert config.timer_unit == "nhms-compute-scheduler.timer"
    assert config.service_unit == "nhms-compute-scheduler.service"


# (no_submission_passes, lock_passes): the smallest-thresholds case, the lock
# threshold being the larger one, and the operator retune that raises only the
# submission threshold to 52 while leaving the shipped scan limit of 64.
SCAN_BOUNDARY_THRESHOLDS = [(3, 2), (3, 5), (52, 5)]


@pytest.mark.parametrize(("no_submission", "lock"), SCAN_BOUNDARY_THRESHOLDS)
def test_c7_a_scan_whose_safe_prefix_only_equals_the_longest_streak_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_submission: int,
    lock: int,
) -> None:
    """`scan_limit - margin == threshold`: one neutral pass would cap the streak.

    The evidence tree is poisoned as in c1, so reading it would cost exit 1.
    """

    scan_limit = max(no_submission, lock) + probe.HOUR_BUCKET_MARGIN
    root = _evidence_root(tmp_path)
    _write_pass(root, _pass_name(1, "f" * 12), None, raw="{not json")

    status, receipts, log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        config={
            probe.ENV_NO_SUBMISSION_PASSES: str(no_submission),
            probe.ENV_LOCK_PASSES: str(lock),
            probe.ENV_SCAN_LIMIT: str(scan_limit),
        },
    )
    stderr = capsys.readouterr().err

    assert status == 2
    assert not log.exists(), "systemctl was invoked before the configuration was validated"
    assert not (receipts / "latest.json").exists()
    assert f"{probe.ENV_SCAN_LIMIT}={scan_limit} must be greater than {scan_limit}" in stderr
    assert "must be longer than the longest graded streak threshold" in stderr
    assert "neutral passes inside it make the verdict unreachable" in stderr


@pytest.mark.parametrize(("no_submission", "lock"), SCAN_BOUNDARY_THRESHOLDS)
def test_c8_one_name_past_the_boundary_is_graded_and_reaches_the_stall_through_a_neutral_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_submission: int, lock: int
) -> None:
    """The smallest admitted scan: a prefix one pass longer than the threshold.

    The evidence is the submission threshold's worth of blocked passes plus
    one neutral pass -- exactly the prefix when the submission threshold is
    the larger, fewer than it when the lock threshold is -- which is the case
    an equal-length prefix could not reach.
    """

    scan_limit = max(no_submission, lock) + probe.HOUR_BUCKET_MARGIN + 1
    root = _evidence_root(tmp_path)
    shapes = ["blocked", "neutral", *(["blocked"] * (no_submission - 1))]
    for index, shape in enumerate(shapes):
        minutes = 5 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(
                started_at=NOW - timedelta(minutes=minutes),
                blocked=0 if shape == "neutral" else 4,
                guard=shape != "neutral",
            ),
        )

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        config={
            probe.ENV_NO_SUBMISSION_PASSES: str(no_submission),
            probe.ENV_LOCK_PASSES: str(lock),
            probe.ENV_SCAN_LIMIT: str(scan_limit),
        },
    )
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "submission_stalled"
    assert receipt["evidence"]["streak_window"] == max(no_submission, lock) + 1
    assert receipt["signals"]["no_submission_streak"] == no_submission
    assert receipt["signals"]["no_submission_neutral_skipped"] == 1


def test_c5_an_explicitly_empty_suppression_list_clears_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Environment=NHMS_SCHEDULER_STALL_SUPPRESSED_REASONS=` in a drop-in.

    The one knob whose effect is to silence an alert must distinguish "unset"
    from "set to nothing"; folding the empty value back into the default would
    keep the checked-in suppression in force against the operator's explicit
    instruction.
    """

    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(
        root, [_tracker_entry(reason=SUPPRESSED_REASON, consecutive_passes=1300, subject_kind="job")]
    )

    status, receipts, _log = _run(
        tmp_path, monkeypatch, evidence_root=root, config={probe.ENV_SUPPRESSED_REASONS: ""}
    )
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "no_progress_circuit_open"
    assert receipt["suppressed_reasons"] == []
    assert receipt["suppressed"] == []
    assert receipt["open"][0]["reason"] == SUPPRESSED_REASON

    # And unset still means the checked-in default.
    monkeypatch.delenv(probe.ENV_SUPPRESSED_REASONS)
    assert probe.load_config().suppressed_reasons == frozenset({SUPPRESSED_REASON})


def test_c6_a_receipt_root_reached_through_a_symlink_into_the_evidence_root_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both roots are resolved the same way, so a symlink cannot launder one."""

    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    alias = tmp_path / "looks-elsewhere"
    alias.symlink_to(root, target_is_directory=True)

    status, _receipts, log = _run(
        tmp_path, monkeypatch, evidence_root=root, receipt_root=alias / "stall-health"
    )

    assert status == 2
    assert not log.exists()
    assert not (root / "stall-health").exists()


# ---------------------------------------------------------------------------
# 3.14 -- the probe is structurally incapable of mutation, and self-contained
# ---------------------------------------------------------------------------


def test_d1_probe_source_contains_no_unit_mutation_verb() -> None:
    source = PROBE_SOURCE.read_text()
    hits = sorted({match.group(0) for match in MUTATION_VERBS.finditer(source)})

    assert hits == [], f"probe source carries unit mutation verbs: {hits}"


def test_d2_only_read_only_systemctl_subcommands_are_ever_invoked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _status, _receipts, log = _run(tmp_path, monkeypatch, evidence_root=root)
    invocations = [line.split() for line in log.read_text().splitlines() if line.strip()]

    assert invocations, "the fake systemctl recorded no invocation at all"
    subcommands = set()
    units = set()
    for argv in invocations:
        assert argv[0] == "--user"
        subcommands.add(argv[1])
        units.add(argv[2])
    assert subcommands == {"show"}
    assert units == {"nhms-compute-scheduler.timer", "nhms-compute-scheduler.service"}


def test_d3_probe_imports_only_the_standard_library() -> None:
    tree = ast.parse(PROBE_SOURCE.read_text())
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                imported.add(node.module.split(".")[0])
            elif node.level:  # pragma: no cover - a relative import would be a defect
                pytest.fail("the probe must not carry a relative import")

    non_stdlib = sorted(imported - set(sys.stdlib_module_names))
    assert non_stdlib == [], f"probe imports non-stdlib modules: {non_stdlib}"
    assert "services" not in imported
    assert "packages" not in imported


@pytest.mark.parametrize(
    "fragment", ["from services", "from packages", "import services", "import packages"]
)
def test_d4_probe_source_carries_no_repository_import(fragment: str) -> None:
    """D4 textually as well as structurally: the probe is staged outside the tree."""

    source = PROBE_SOURCE.read_text()
    offending = [line for line in source.splitlines() if line.lstrip().startswith(fragment)]

    assert offending == [], f"probe source carries a repository import: {offending}"


# ---------------------------------------------------------------------------
# 3.15 -- parity with the service-layer definitions
# ---------------------------------------------------------------------------


PARITY_NAMES = (
    # Governed terminal pass artifacts.
    "scheduler_2026092312_7e6955b406ba.json",
    "scheduler_2026092223_000000000000.json",
    # A governed pre-execution snapshot.
    "scheduler_2026092312_7e6955b406ba.pre_execution.json",
    # Real non-pass entries of the evidence root on the retired node-22 host.
    "no-progress-tracker.json",
    "no-progress-tracker.json.tmp",
    "repair_stale_gfs_2026071200.json",
    "stale-lock-clear-issue882-20260706T072555Z.json",
    "retention",
    "scheduler.lock",
    "scheduler_2026092312_7e6955b406ba.json.tmp",
    "scheduler_partial",
    "unrelated.json",
)


def test_e1_the_probes_filename_predicate_matches_the_service_layer_on_every_name() -> None:
    from services.orchestrator import scheduler_evidence

    for name in PARITY_NAMES:
        assert probe.is_pass_evidence_filename(name) is (
            scheduler_evidence.is_scheduler_pass_evidence_filename(name)
        ), name


def test_e2_the_probes_copied_constants_equal_the_service_layer_definitions() -> None:
    """The sample check above cannot see a predicate NARROWED upstream.

    If `is_scheduler_pass_evidence_filename` were tightened to "prefix + a
    ten-digit cycle + twelve hex digits + suffix", every name in the sample
    would still be classified alike while the probe's three-line copy silently
    grew permissive.  So the constants themselves are pinned, not the sample.
    """

    from services.orchestrator import scheduler_evidence

    assert probe.PASS_EVIDENCE_PREFIX == scheduler_evidence.SCHEDULER_PASS_EVIDENCE_PREFIX
    assert probe.PASS_EVIDENCE_SUFFIXES == scheduler_evidence.SCHEDULER_PASS_EVIDENCE_SUFFIXES
    assert probe.MAX_EVIDENCE_BYTES == scheduler_evidence.MAX_EVIDENCE_BYTES
    assert probe.PRE_EXECUTION_SUFFIX in scheduler_evidence.SCHEDULER_PASS_EVIDENCE_SUFFIXES


def test_e3_the_tracker_schema_version_matches_the_circuits_own() -> None:
    from services.orchestrator import scheduler_no_progress

    assert probe.TRACKER_SCHEMA_VERSION == scheduler_no_progress.STATE_SCHEMA_VERSION
    assert probe.TRACKER_FILENAME == scheduler_no_progress.STATE_FILENAME
    # The tracker is deliberately unprefixed so pass-evidence retention skips
    # it; the probe's predicate must agree.
    assert probe.is_pass_evidence_filename(probe.TRACKER_FILENAME) is False


def test_e5_the_terminal_skip_reasons_equal_the_schedulers_own() -> None:
    """#2662: the probe's "is this candidate finished" predicate IS the scheduler's.

    The probe cannot import the set (D4), so it carries a literal; this is the
    pin that keeps the literal from drifting; the full pytest suite of every PR
    runs it, including the diff that would drift it.  A reason added to the scheduler's set but not here would make the
    probe read finished work as in-flight (a false alarm after the gate); one
    removed there but kept here would read in-flight work as finished, which
    is the #2655 blind spot again.
    """

    from services.orchestrator import scheduler_runtime

    assert probe.TERMINAL_SKIP_REASONS == scheduler_runtime._RETENTION_TERMINAL_SKIP_REASONS
    assert "active_duplicate_pipeline" not in probe.TERMINAL_SKIP_REASONS


def test_e6_the_lineage_exclusion_fixture_row_is_the_row_the_scheduler_writes() -> None:
    """The probe clears a skip on ``status == "excluded"``; the writer must say so.

    `lineage_scoped_out_pre_cutover` is deliberately NOT a terminal reason (e5
    keeps the literal equal to the scheduler's set), so the row's ``status`` is
    the only thing that tells the probe nothing is in flight.  Pinned here:
    the reason literal, the field names and value the writer puts on that row,
    and that the writer's summary tier keeps both fields --- if ``status`` were
    dropped under size pressure the exclusion would read in-flight again on
    exactly the passes that overflow.
    """

    from services.orchestrator import (
        scheduler_candidates,
        scheduler_evidence_payload,
        scheduler_lineage,
    )

    assert scheduler_lineage.LINEAGE_SCOPED_OUT_REASON == LINEAGE_EXCLUSION_REASON
    assert probe.EXCLUDED_SKIP_STATUS == EXCLUDED_STATUS
    assert LINEAGE_EXCLUSION_REASON not in probe.TERMINAL_SKIP_REASONS
    assert {"status", "reason"} <= set(scheduler_evidence_payload._BOUNDED_CANDIDATE_SUMMARY_KEYS)

    row = _lineage_exclusion_row("gfs", FREEZE_CYCLE)
    assert (row["status"], row["reason"]) == (EXCLUDED_STATUS, LINEAGE_EXCLUSION_REASON)

    # The writer's row is a dict literal; read it rather than drive a pass.
    tree = ast.parse(Path(scheduler_candidates.__file__).read_text())
    lineage_rows = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        fields = {key.value: value for key, value in zip(node.keys, node.values) if isinstance(key, ast.Constant)}
        reason = fields.get("reason")
        if isinstance(reason, ast.Attribute) and reason.attr == "LINEAGE_SCOPED_OUT_REASON":
            lineage_rows.append(fields)
    assert len(lineage_rows) == 1, "expected exactly one lineage exclusion row writer"
    status = lineage_rows[0].get("status")
    assert isinstance(status, ast.Constant) and status.value == EXCLUDED_STATUS


def test_e4_only_terminal_artifacts_enter_the_graded_window() -> None:
    assert probe.is_terminal_pass_filename("scheduler_2026092312_7e6955b406ba.json") is True
    assert (
        probe.is_terminal_pass_filename("scheduler_2026092312_7e6955b406ba.pre_execution.json")
        is False
    )
    assert probe.is_terminal_pass_filename("no-progress-tracker.json") is False


# ---------------------------------------------------------------------------
# 3.17 / 3.18 -- the receipt, and the read-only guarantee
# ---------------------------------------------------------------------------


def test_r1_the_receipt_pairs_every_graded_signal_with_its_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(
        root, [_tracker_entry(reason=SUPPRESSED_REASON, consecutive_passes=1300, subject_kind="job")]
    )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)
    target = receipts / "latest.json"

    assert status == 0
    assert receipt["schema_version"] == probe.RECEIPT_SCHEMA_VERSION
    assert receipt["exit_code"] == 0
    assert receipt["generated_at"] == NOW.isoformat().replace("+00:00", "Z")
    assert receipt["runbook"]
    for observed, threshold in (
        ("last_trigger_age_minutes", "max_trigger_age_minutes"),
    ):
        assert observed in receipt["timer"] and threshold in receipt["timer"]
    for observed, threshold in (("newest_pass_age_minutes", "max_pass_age_minutes"),):
        assert observed in receipt["evidence"] and threshold in receipt["evidence"]
    for observed, threshold in (
        ("resource_limit_passes_in_window", "limit_lookback_minutes"),
        ("lock_contended_streak", "lock_passes"),
        ("no_submission_streak", "no_submission_passes"),
        ("circuit_open_entries", "circuit_passes"),
    ):
        assert observed in receipt["signals"] and threshold in receipt["signals"]
    assert set(receipt["passes"]) == {
        "progress_count",
        "blocked_count",
        "idle_count",
        "in_flight_held_count",
        "neutral_count",
    }
    assert "in_flight_run_span_minutes" in receipt["signals"]
    assert "in_flight_minutes" in receipt["signals"]
    assert receipt["suppressed"][0]["matched_rule"] == SUPPRESSED_REASON
    # Private, bounded, and outside the evidence root.
    assert receipts.stat().st_mode & 0o777 == 0o700
    assert target.stat().st_mode & 0o777 == 0o600
    assert target.stat().st_size <= probe.MAX_HEALTH_RECEIPT_BYTES
    assert not target.is_relative_to(root)


def test_r1b_a_saturated_tick_still_produces_a_writable_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Worst case for the byte bound: every variable-length list is saturated.

    An unwritable receipt costs the operator the verdict itself, so the four
    clipped lists plus the configured reason set must not be able to push the
    document past `MAX_HEALTH_RECEIPT_BYTES`.
    """

    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    long_reason = "x" * 400
    _write_tracker(
        root,
        [
            _tracker_entry(
                reason=long_reason,
                consecutive_passes=5000 + index,
                subject_kind="candidate" + "y" * 400,
                subject_id="z" * 400,
            )
            for index in range(120)
        ],
    )

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        config={probe.ENV_SUPPRESSED_REASONS: ",".join(f"{long_reason}-{i}" for i in range(80))},
    )
    target = receipts / "latest.json"
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "no_progress_circuit_open"
    assert target.stat().st_size <= probe.MAX_HEALTH_RECEIPT_BYTES
    assert len(receipt["open"]) == probe.MAX_RECEIPT_LIST_ENTRIES
    assert receipt["open_truncated"] == 100
    assert receipt["suppressed_reasons_truncated"] == 60


def _github_heading_slug(text: str) -> str:
    """GitHub's heading anchor rule: lowercase, drop punctuation, spaces to hyphens."""

    return re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")


def _runbook_heading_slugs() -> list[str]:
    slugs: list[str] = []
    in_fence = False
    for line in RUNBOOK.read_text().splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        match = re.match(r"^#{1,6}\s+(.*?)\s*#*\s*$", line)
        if match and not in_fence:
            slugs.append(_github_heading_slug(match.group(1)))
    return slugs


@pytest.mark.parametrize("verdict", sorted(probe.RUNBOOK_ANCHORS))
def test_r2_every_verdict_names_a_runbook_anchor_that_exists(verdict: str) -> None:
    """4.6 mechanically: the pointer the probe emits must resolve in the runbook.

    The anchors are headings, not inline HTML ids (the repo's Markdown lint
    admits none).  The pointer resolves only if exactly one heading slugs to
    it: GitHub suffixes a duplicate with `-1`, which would send the operator
    to whichever copy came first.
    """

    pointer = probe.runbook_pointer(verdict)
    anchor = pointer.split("#", 1)[1]
    slugs = _runbook_heading_slugs()

    assert pointer.startswith(probe.RUNBOOK_PATH + "#")
    assert slugs.count(anchor) == 1, f"{anchor!r} is the slug of {slugs.count(anchor)} headings"
    # The heading text IS the anchor, so no slugger variant can rewrite it.
    assert re.search(rf"^#{{1,6}} {re.escape(anchor)}$", RUNBOOK.read_text(), flags=re.MULTILINE)


def test_r3_a_non_healthy_verdict_writes_a_runbook_pointer_to_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        timer_properties=_timer_properties(unit_file_state="disabled"),
    )
    captured = capsys.readouterr()

    assert status == 1
    assert "verdict=timer_not_enabled" in captured.err
    assert f"runbook={probe.runbook_pointer('timer_not_enabled')}" in captured.err
    assert _verdict(receipts) == "timer_not_enabled"


def test_r4_the_probe_writes_nothing_under_the_evidence_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(root, [_tracker_entry(reason="blocked:x", consecutive_passes=9)])

    def snapshot() -> dict[str, tuple[int, int]]:
        return {
            entry.name: (entry.stat().st_mtime_ns, entry.stat().st_size)
            for entry in os.scandir(root)
        }

    before = snapshot()
    status, _receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)

    assert status == 1
    assert snapshot() == before


# ---------------------------------------------------------------------------
# 3.19 -- the unit files
# ---------------------------------------------------------------------------


def _directive_lines(unit: Path) -> list[str]:
    """Every non-comment, non-blank directive line of a unit file.

    Matched on directives rather than on raw text: both units DISCUSS
    `PrivateTmp`, `EnvironmentFile` and the scheduler units in comments, and a
    substring assertion would red on the very comments the fixture requires.
    """

    return [
        line.strip()
        for line in unit.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


@pytest.mark.parametrize("unit", [SERVICE_UNIT, TIMER_UNIT], ids=["service", "timer"])
def test_u1_the_probe_units_declare_no_relationship_to_the_scheduler(unit: Path) -> None:
    directives = ("Wants=", "After=", "Requires=", "Before=", "BindsTo=", "PartOf=", "Requisite=")
    lines = _directive_lines(unit)
    offending = [
        line
        for line in lines
        if any(line.startswith(directive) for directive in directives)
        and "nhms-compute-scheduler" in line
    ]

    assert offending == [], f"{unit.name} names the watched lane in a dependency directive: {offending}"
    assert [line for line in lines if line.startswith("EnvironmentFile")] == []


def test_u2_the_service_unit_is_db_free_journal_logged_and_namespace_safe() -> None:
    text = SERVICE_UNIT.read_text()
    lines = _directive_lines(SERVICE_UNIT)
    unset_line = next(line for line in lines if line.startswith("UnsetEnvironment="))
    unset = unset_line.split("=", 1)[1].split()

    assert "Type=oneshot" in text
    assert (
        "ExecStart=/scratch/frd_muziyao/NWM/.venv/bin/python "
        "/scratch/frd_muziyao/NWM/scripts/node22_scheduler_stall_health.py" in text
    )
    assert "StandardOutput=journal" in text
    assert "StandardError=journal" in text
    assert "UMask=0077" in text
    assert "TimeoutStartSec=" in text
    assert [line for line in lines if line.startswith("PrivateTmp")] == []
    assert set(PG_ENVIRONMENT_VARIABLES) <= set(unset)


def test_u3_the_timer_fires_every_quarter_hour_and_points_at_the_service() -> None:
    text = TIMER_UNIT.read_text()

    assert "OnCalendar=*:03/15" in text
    assert "RandomizedDelaySec=60" in text
    assert "Unit=nhms-node22-scheduler-stall-health.service" in text
    assert "WantedBy=default.target" in text


def test_u4_the_runbook_documents_the_drop_in_and_the_dropped_installer_guarantees() -> None:
    text = RUNBOOK.read_text()

    assert "nhms-node22-scheduler-stall-health.service.d/10-thresholds.conf" in text
    assert "install_node22_refresh_timer_health.sh" in text
    assert "nhms-scheduler-file-provider-refresh" in text
    assert SUPPRESSED_REASON in text


# ---------------------------------------------------------------------------
# Issue #2662 -- in-flight-held passes, the time gate, the frontier bypass
# ---------------------------------------------------------------------------

FREEZE_CYCLE = datetime(2026, 9, 25, 0, 0, tzinfo=UTC)
FREEZE_PROGRESS_STARTED_AT = datetime(2026, 9, 25, 16, 45, 42, tzinfo=UTC)
FREEZE_PROGRESS_NAME = "scheduler_2026092516_1436f9714b94.json"
FREEZE_NEWEST_STARTED_AT = datetime(2026, 9, 27, 3, 17, 11, tzinfo=UTC)
FREEZE_NOW = datetime(2026, 9, 27, 3, 18, 31, tzinfo=UTC)
FREEZE_PASSES = 340
#: 34.5 hours over 340 passes: 6.09 minutes from one pass start to the next.
FREEZE_INTERVAL = (FREEZE_NEWEST_STARTED_AT - FREEZE_PROGRESS_STARTED_AT) / FREEZE_PASSES


def _freeze_started_at(index: int) -> datetime:
    """Start of the ``index``-th zero-submission pass; exact at both measured ends."""

    span = FREEZE_NEWEST_STARTED_AT - FREEZE_PROGRESS_STARTED_AT
    return FREEZE_PROGRESS_STARTED_AT + span * index / FREEZE_PASSES

OLD_IFS_SUBJECT = "job_cycle_ifs_2026091100_convert_cohort_58980881757c_forecast"
OLD_GFS_SUBJECT = "job_cycle_gfs_2026091212_convert_cohort_6ae61a5780d2_forecast"
FRONTIER_IFS_SUBJECT = "job_cycle_ifs_2026092500_convert_cohort_34e13d82a8a5_forecast"
FRONTIER_GFS_SUBJECT = "job_cycle_gfs_2026092500_convert_cohort_caaad82942af_forecast"

# The shipped values of the compute role, spelled as literals for the same reason s8 spells
# them: if a default moves these tests must be re-derived, not silently moved.
SHIPPED_CONFIG = {
    probe.ENV_NO_SUBMISSION_PASSES: "20",
    probe.ENV_LOCK_PASSES: "5",
    probe.ENV_CIRCUIT_PASSES: "20",
    probe.ENV_SCAN_LIMIT: "96",
    ENV_IN_FLIGHT_MINUTES: "360",
    ENV_ROOT_BLOCKED_MINUTES: "60",
}


def _freeze_skipped_rows() -> list[dict[str, object]]:
    """The measured skip breakdown: 94 in-flight duplicates and 2 finished."""

    rows = [
        _skip_row("active_duplicate_pipeline", source, FREEZE_CYCLE, basin=f"basin_{index:02d}")
        for source in ("gfs", "IFS")
        for index in range(47)
    ]
    rows += [
        _skip_row("terminal_hydro_success", source, FREEZE_CYCLE, basin="basin_47")
        for source in ("gfs", "IFS")
    ]
    assert len(rows) == 96
    return rows


def _freeze_pass_name(started_at: datetime, index: int) -> str:
    return f"scheduler_{started_at:%Y%m%d%H}_{index:012x}.json"


def _write_freeze(
    root: Path, *, passes_after_progress: int, on_disk: int | None = None
) -> tuple[datetime, datetime]:
    """Write the freeze as it stood ``passes_after_progress`` passes in.

    Returns ``(newest pass started_at, the instant the probe runs)``.  The
    progress pass is written only while it would still be on disk next to the
    ``on_disk`` newest zero-submission passes; evidence retention is why the
    late-freeze fixture does not contain it.
    """

    rows = _freeze_skipped_rows()
    kept = passes_after_progress if on_disk is None else min(on_disk, passes_after_progress)
    for index in range(passes_after_progress - kept + 1, passes_after_progress + 1):
        started_at = _freeze_started_at(index)
        _write_pass(
            root,
            _freeze_pass_name(started_at, index),
            _pass_payload(started_at=started_at, status="planned", skipped=rows),
        )
    if kept == passes_after_progress:
        _write_pass(
            root,
            FREEZE_PROGRESS_NAME,
            _pass_payload(
                started_at=FREEZE_PROGRESS_STARTED_AT, status="submitted", submitted=94
            ),
        )
    newest = _freeze_started_at(passes_after_progress)
    return newest, newest + timedelta(seconds=80)


def _freeze_tracker(
    *, frontier_passes: int | None, old_passes: tuple[int, int] = (2200, 2098)
) -> list[dict[str, object]]:
    entries = [
        _tracker_entry(
            reason=SUPPRESSED_REASON,
            consecutive_passes=old_passes[0],
            subject_kind="job",
            subject_id=OLD_IFS_SUBJECT,
        ),
        _tracker_entry(
            reason=SUPPRESSED_REASON,
            consecutive_passes=old_passes[1],
            subject_kind="job",
            subject_id=OLD_GFS_SUBJECT,
        ),
    ]
    if frontier_passes is not None:
        entries += [
            _tracker_entry(
                reason=SUPPRESSED_REASON,
                consecutive_passes=frontier_passes,
                subject_kind="job",
                subject_id=subject,
            )
            for subject in (FRONTIER_IFS_SUBJECT, FRONTIER_GFS_SUBJECT)
        ]
    return entries


def _run_at(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    root: Path,
    now: datetime,
    config: dict[str, str],
) -> tuple[int, dict]:
    """Run the probe at ``now`` on a lane whose units look healthy at ``now``."""

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        now=now,
        timer_properties=_timer_properties(
            last_trigger=_systemd_timestamp(now - timedelta(minutes=2))
        ),
        config=config,
    )
    return status, _receipt(receipts)


def test_i0_the_shipped_literals_are_the_shipped_defaults() -> None:
    assert (
        probe.DEFAULT_NO_SUBMISSION_PASSES,
        probe.DEFAULT_LOCK_PASSES,
        probe.DEFAULT_CIRCUIT_PASSES,
        probe.DEFAULT_SCAN_LIMIT,
        probe.DEFAULT_IN_FLIGHT_MINUTES,
        probe.DEFAULT_ROOT_BLOCKED_MINUTES,
    ) == (20, 5, 20, 96, 360, 60)
    assert probe.ENV_IN_FLIGHT_MINUTES == ENV_IN_FLIGHT_MINUTES
    assert probe.ENV_ROOT_BLOCKED_MINUTES == ENV_ROOT_BLOCKED_MINUTES


def test_i1_the_reconstructed_freeze_is_not_ok_with_both_fixes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The receipt of 2026-09-27T03:18:31Z said `ok`.  It must not.

    Shipped defaults, the full measured tracker.  Both fixes are live: the
    time gate fires verdict 11, and the two frontier entries are open with
    the bypass mark while the two old-cycle ones stay suppressed.
    """

    root = _evidence_root(tmp_path)
    newest, _ = _write_freeze(root, passes_after_progress=FREEZE_PASSES, on_disk=130)
    assert newest == FREEZE_NEWEST_STARTED_AT
    _write_tracker(root, _freeze_tracker(frontier_passes=338))

    status, receipt = _run_at(tmp_path, monkeypatch, root=root, now=FREEZE_NOW, config=SHIPPED_CONFIG)

    assert status == 1
    assert receipt["verdict"] == "submission_stalled"
    assert receipt["passes"] == {
        "progress_count": 0,
        "blocked_count": 0,
        "idle_count": 0,
        "in_flight_held_count": 96,
        "neutral_count": 0,
    }
    signals = receipt["signals"]
    assert signals["no_submission_streak"] == 0
    assert signals["in_flight_run_passes"] == 84
    assert signals["in_flight_run_in_flight_held_passes"] == 84
    assert signals["in_flight_run_ended_by"] == "scan_window"
    assert signals["in_flight_run_start_is_lower_bound"] is True
    assert signals["in_flight_minutes"] == 360
    # 83 intervals of 6.09 minutes across the ordering-safe prefix.
    assert signals["in_flight_run_span_minutes"] == pytest.approx(83 * 6.0926, abs=0.1)
    assert signals["in_flight_run_span_minutes"] >= signals["in_flight_minutes"]
    assert signals["in_flight_run_newest_started_at"] == "2026-09-27T03:17:11Z"
    assert signals["circuit_open_entries"] == 2
    assert signals["circuit_bypassed_frontier_entries"] == 2
    assert receipt["frontier"]["cycles"] == ["gfs_2026092500", "ifs_2026092500"]
    assert {row["subject_id"]: row["suppression_bypassed_frontier"] for row in receipt["open"]} == {
        FRONTIER_IFS_SUBJECT: True,
        FRONTIER_GFS_SUBJECT: True,
    }
    assert [row["subject_id"] for row in receipt["suppressed"]] == [OLD_IFS_SUBJECT, OLD_GFS_SUBJECT]


def test_i2_fix_a_alone_alerts_three_hours_in_through_the_bypassed_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The time gate cannot have fired yet; the frontier bypass alone alerts.

    The freeze 25 passes in (152 minutes after the last submission, well
    under the 360-minute gate), with the progress pass still inside the scan.
    The frontier entries have been counted 25 times --- the reconstruction
    walks the measured 338 back to this instant --- which is over the
    20-pass circuit threshold.  This is the "about three hours after the last
    submission" the issue says an unsuppressed verdict 12 would have given.
    """

    root = _evidence_root(tmp_path)
    _newest, now = _write_freeze(root, passes_after_progress=25)
    _write_tracker(
        root, _freeze_tracker(frontier_passes=25, old_passes=(2200 - 313, 2098 - 313))
    )

    status, receipt = _run_at(tmp_path, monkeypatch, root=root, now=now, config=SHIPPED_CONFIG)

    assert status == 1
    assert receipt["verdict"] == "no_progress_circuit_open"
    signals = receipt["signals"]
    assert signals["in_flight_run_ended_by"] == "progress_pass"
    assert signals["in_flight_run_start_is_lower_bound"] is False
    assert signals["in_flight_run_started_at"] == "2026-09-25T16:45:42Z"
    assert signals["in_flight_run_span_minutes"] == pytest.approx(25 * 6.0926, abs=0.1)
    assert signals["in_flight_run_span_minutes"] < signals["in_flight_minutes"]
    assert signals["circuit_bypassed_frontier_entries"] == 2
    assert sorted(row["subject_id"] for row in receipt["open"]) == sorted(
        [FRONTIER_IFS_SUBJECT, FRONTIER_GFS_SUBJECT]
    )
    assert all(row["suppression_bypassed_frontier"] is True for row in receipt["open"])
    assert [row["subject_id"] for row in receipt["suppressed"]] == [OLD_IFS_SUBJECT, OLD_GFS_SUBJECT]


def test_i3_fix_b_alone_alerts_through_the_time_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No frontier entry in the tracker at all: nothing for the bypass to open.

    The full freeze with only the two old-cycle entries.  They stay
    suppressed and listed; the verdict comes from the in-flight time gate
    alone, measured as a lower bound because the last progress pass left the
    scan window 256 passes ago.
    """

    root = _evidence_root(tmp_path)
    _write_freeze(root, passes_after_progress=FREEZE_PASSES, on_disk=130)
    _write_tracker(root, _freeze_tracker(frontier_passes=None))

    status, receipt = _run_at(tmp_path, monkeypatch, root=root, now=FREEZE_NOW, config=SHIPPED_CONFIG)

    assert status == 1
    assert receipt["verdict"] == "submission_stalled"
    assert receipt["open"] == []
    assert receipt["signals"]["circuit_bypassed_frontier_entries"] == 0
    assert receipt["signals"]["in_flight_run_start_is_lower_bound"] is True
    assert [row["subject_id"] for row in receipt["suppressed"]] == [OLD_IFS_SUBJECT, OLD_GFS_SUBJECT]


def test_i4_a_healthy_forecast_in_flight_with_old_cycle_entries_stays_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Must-preserve: `active_duplicate_pipeline` below the gate is health.

    Thirteen passes after a submitting pass: 79 minutes, the longest forecast
    #1736 measured.  The tracker holds only the two old-cycle entries, which
    are not on the frontier, stay suppressed and stay listed.
    """

    root = _evidence_root(tmp_path)
    _newest, now = _write_freeze(root, passes_after_progress=13)
    _write_tracker(root, _freeze_tracker(frontier_passes=None))

    status, receipt = _run_at(tmp_path, monkeypatch, root=root, now=now, config=SHIPPED_CONFIG)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["passes"]["in_flight_held_count"] == 13
    assert receipt["passes"]["idle_count"] == 0
    assert receipt["signals"]["in_flight_run_span_minutes"] == pytest.approx(79.2, abs=0.1)
    assert receipt["open"] == []
    assert [row["subject_id"] for row in receipt["suppressed"]] == [OLD_IFS_SUBJECT, OLD_GFS_SUBJECT]
    assert all(row["matched_rule"] == SUPPRESSED_REASON for row in receipt["suppressed"])


def test_i5_a_progress_pass_inside_the_scan_gives_an_exact_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sixty passes in: 365 minutes since the last submission, measured exactly."""

    root = _evidence_root(tmp_path)
    _newest, now = _write_freeze(root, passes_after_progress=60)
    _write_tracker(root, _freeze_tracker(frontier_passes=None))

    status, receipt = _run_at(tmp_path, monkeypatch, root=root, now=now, config=SHIPPED_CONFIG)

    assert status == 1
    assert receipt["verdict"] == "submission_stalled"
    signals = receipt["signals"]
    assert signals["in_flight_run_passes"] == 60
    assert signals["in_flight_run_started_at"] == "2026-09-25T16:45:42Z"
    assert signals["in_flight_run_ended_by"] == "progress_pass"
    assert signals["in_flight_run_start_is_lower_bound"] is False
    assert signals["in_flight_run_span_minutes"] == pytest.approx(365.56, abs=0.1)


def test_i5b_one_pass_short_of_the_gate_is_still_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fifty-nine passes in: 359.5 minutes, under the gate by one interval."""

    root = _evidence_root(tmp_path)
    _newest, now = _write_freeze(root, passes_after_progress=59)

    status, receipt = _run_at(tmp_path, monkeypatch, root=root, now=now, config=SHIPPED_CONFIG)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["signals"]["in_flight_run_span_minutes"] == pytest.approx(359.46, abs=0.1)


def test_i6_a_neutral_newest_pass_does_not_switch_the_bypass_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The frontier is the newest NON-NEUTRAL pass.

    A lock-contended pass carries no candidate lists.  Were the newest pass
    taken outright, the two frontier entries would fall back under their
    suppression on every tick where such a pass happened to be newest.
    """

    root = _evidence_root(tmp_path)
    newest, _ = _write_freeze(root, passes_after_progress=25)
    neutral_started_at = newest + FREEZE_INTERVAL
    _write_pass(
        root,
        _freeze_pass_name(neutral_started_at, 26),
        _pass_payload(
            started_at=neutral_started_at, status="lock_contended", guard=False, counts=False
        ),
    )
    _write_tracker(root, _freeze_tracker(frontier_passes=25))

    status, receipt = _run_at(
        tmp_path,
        monkeypatch,
        root=root,
        now=neutral_started_at + timedelta(seconds=80),
        config=SHIPPED_CONFIG,
    )

    assert status == 1
    assert receipt["verdict"] == "no_progress_circuit_open"
    assert receipt["passes"]["neutral_count"] == 1
    assert receipt["frontier"]["pass"] == _freeze_pass_name(newest, 25)
    assert receipt["frontier"]["cycles"] == ["gfs_2026092500", "ifs_2026092500"]
    assert receipt["signals"]["circuit_bypassed_frontier_entries"] == 2


def test_i7_the_bypass_is_source_inclusive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Same cycle, other source: not on the frontier, still suppressed."""

    root = _evidence_root(tmp_path)
    started_at = NOW - timedelta(minutes=5)
    _write_pass(
        root,
        _pass_name(5, "0" * 12),
        _pass_payload(
            started_at=started_at,
            skipped=[_skip_row("active_duplicate_pipeline", "gfs", FREEZE_CYCLE)],
        ),
    )
    _write_tracker(
        root,
        [
            _tracker_entry(
                reason=SUPPRESSED_REASON,
                consecutive_passes=30,
                subject_kind="job",
                subject_id=FRONTIER_IFS_SUBJECT,
            )
        ],
    )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["frontier"]["cycles"] == ["gfs_2026092500"]
    assert [row["subject_id"] for row in receipt["suppressed"]] == [FRONTIER_IFS_SUBJECT]


@pytest.mark.parametrize(
    ("subject_id", "keys", "expected"),
    [
        (FRONTIER_IFS_SUBJECT, {"ifs_2026092500"}, True),
        (FRONTIER_IFS_SUBJECT, {"gfs_2026092500"}, False),
        (OLD_IFS_SUBJECT, {"ifs_2026092500", "gfs_2026092500"}, False),
        ("job_cycle_xgfs_2026092500_convert", {"gfs_2026092500"}, False),
        ("JOB_CYCLE_IFS_2026092500_CONVERT", {"ifs_2026092500"}, True),
        # #3596: candidate subjects, in the forms the scheduler writes, are
        # never on the frontier -- the bypass is for job subjects.
        ("gfs:2026-09-25T00:00:00Z:basins_qhh_shud:forecast_gfs_deterministic", {"gfs_2026092500"}, False),
        ("gfs:2026-09-25T00:00:00Z:basins_qhh_shud:canonical_readiness", {"gfs_2026092500"}, False),
        ("IFS:2026-09-25T00:00:00Z:m:s", {"ifs_2026092500"}, False),
        ("gfs:2026-09-25T00:00:00+00:00:basins_qhh_shud:forecast_gfs_deterministic", {"gfs_2026092500"}, False),
        (FRONTIER_IFS_SUBJECT, set(), False),
    ],
)
def test_i8_a_subject_is_on_the_frontier_by_source_and_cycle(
    subject_id: str, keys: set[str], expected: bool
) -> None:
    assert probe.subject_on_frontier(subject_id, frozenset(keys)) is expected


#: A candidate subject as the scheduler spells it (``_candidate_for``:
#: ``<source>:<UTC time ending in Z>:<model>:<scenario>``); i8b builds the same
#: id with the scheduler's own code.
FRONTIER_GFS_CANDIDATE_SUBJECT = "gfs:2026-09-25T00:00:00Z:basins_qhh_shud:forecast_gfs_deterministic"
CANDIDATE_REASON = "blocked:missing_forcing_package_uri"


@pytest.mark.parametrize(
    ("source", "expected_id", "expected_key"),
    [
        ("gfs", FRONTIER_GFS_CANDIDATE_SUBJECT, "gfs_2026092500"),
        ("IFS", "IFS:2026-09-25T00:00:00Z:basins_qhh_shud:forecast_ifs_deterministic", "ifs_2026092500"),
    ],
)
def test_i8b_a_scheduler_built_candidate_id_is_not_on_its_own_cycles_frontier(
    source: str, expected_id: str, expected_key: str
) -> None:
    """#3596: the id the tracker stores for a candidate never holds its cycle key.

    The candidate is built by the scheduler, the tracker subject is read off
    its row by the no-progress adapter, and the frontier key comes from the
    same row through the probe's own key reader.
    """

    from services.orchestrator import scheduler, scheduler_no_progress
    from workers.data_adapters.base import CycleDiscovery

    candidate = scheduler._candidate_for(
        discovery=CycleDiscovery(
            cycle_id=f"{source.lower()}_2026092500",
            source_id=source,
            cycle_time=FREEZE_CYCLE,
            cycle_hour=0,
            available=True,
            status="discovered",
        ),
        model=scheduler.RegisteredSchedulerModel(
            model_id="basins_qhh_shud",
            basin_id="basins_qhh",
            basin_version_id="basins_qhh_v1",
            river_network_version_id="basins_qhh_rivnet_v1",
            segment_count=1,
            output_segment_count=1,
            model_package_uri="s3://nhms/models/basins_qhh_shud/package/",
            shud_code_version="2.0",
            resource_profile={},
            resource_profile_summary={},
            display_capabilities={},
        ),
        horizon={},
    )
    row = {**candidate.to_dict(), "status": "blocked", "reason": CANDIDATE_REASON.removeprefix("blocked:")}
    observations = scheduler_no_progress.candidate_observations({"blocked_candidates": [row]}).observations
    keys = probe.pass_cycle_keys({"blocked_candidates": [row]})

    assert [(item.subject_kind, item.subject_id, item.reason) for item in observations] == [
        ("candidate", expected_id, CANDIDATE_REASON)
    ]
    assert keys == frozenset({expected_key})
    assert probe.subject_on_frontier(expected_id, keys) is False


def _candidate_frontier_lane(tmp_path: Path, entry: dict[str, object]) -> Path:
    """One pass whose frontier is ``gfs_2026092500`` (as i7) and a one-entry tracker."""

    root = _evidence_root(tmp_path)
    _write_pass(
        root,
        _pass_name(5, "0" * 12),
        _pass_payload(
            started_at=NOW - timedelta(minutes=5),
            skipped=[_skip_row("active_duplicate_pipeline", "gfs", FREEZE_CYCLE)],
        ),
    )
    _write_tracker(root, [entry])
    return root


def test_i8c_a_suppressed_candidate_entry_on_the_frontier_stays_suppressed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#3596 pin: the bypass does not reach a candidate subject, whatever its cycle.

    At the circuit threshold, its source and cycle on the frontier, its
    reason on the suppression list: it stays in ``suppressed[]`` and the
    verdict is ``ok``.  i8d and i8e are the controls on the same frontier.
    """

    entry = _tracker_entry(
        reason=CANDIDATE_REASON,
        consecutive_passes=int(BASE_CONFIG[probe.ENV_CIRCUIT_PASSES]),
        subject_id=FRONTIER_GFS_CANDIDATE_SUBJECT,
    )
    root = _candidate_frontier_lane(tmp_path, entry)

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        config={probe.ENV_SUPPRESSED_REASONS: CANDIDATE_REASON},
    )
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["frontier"]["cycles"] == ["gfs_2026092500"]
    assert receipt["open"] == []
    assert receipt["signals"]["circuit_bypassed_frontier_entries"] == 0
    assert [(row["subject_kind"], row["subject_id"], row["matched_rule"]) for row in receipt["suppressed"]] == [
        ("candidate", FRONTIER_GFS_CANDIDATE_SUBJECT, CANDIDATE_REASON)
    ]


def test_i8d_the_same_candidate_entry_unsuppressed_opens_the_circuit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control for i8c: the entry and frontier are live; only the list mutes it."""

    entry = _tracker_entry(
        reason=CANDIDATE_REASON,
        consecutive_passes=int(BASE_CONFIG[probe.ENV_CIRCUIT_PASSES]),
        subject_id=FRONTIER_GFS_CANDIDATE_SUBJECT,
    )
    root = _candidate_frontier_lane(tmp_path, entry)

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "no_progress_circuit_open"
    assert receipt["frontier"]["cycles"] == ["gfs_2026092500"]
    assert receipt["suppressed"] == []
    assert [(row["subject_id"], row["suppression_bypassed_frontier"]) for row in receipt["open"]] == [
        (FRONTIER_GFS_CANDIDATE_SUBJECT, False)
    ]


def test_i8e_a_suppressed_job_entry_on_the_same_frontier_is_bypassed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control for i8c: on this frontier a job subject IS bypassed (as in i2)."""

    entry = _tracker_entry(
        reason=SUPPRESSED_REASON,
        consecutive_passes=int(BASE_CONFIG[probe.ENV_CIRCUIT_PASSES]),
        subject_kind="job",
        subject_id=FRONTIER_GFS_SUBJECT,
    )
    root = _candidate_frontier_lane(tmp_path, entry)

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        config={probe.ENV_SUPPRESSED_REASONS: f"{CANDIDATE_REASON},{SUPPRESSED_REASON}"},
    )
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "no_progress_circuit_open"
    assert receipt["signals"]["circuit_bypassed_frontier_entries"] == 1
    assert receipt["suppressed"] == []
    assert [(row["subject_id"], row["suppression_bypassed_frontier"]) for row in receipt["open"]] == [
        (FRONTIER_GFS_SUBJECT, True)
    ]


def test_i9_the_frontier_keys_fold_the_source_case_and_read_every_candidate_list() -> None:
    cycle = "2026-09-25T00:00:00Z"
    payload = {
        "candidates": [{"source_id": "IFS", "cycle_time": cycle}],
        "blocked_candidates": [{"source": "gfs", "cycle_time_utc": "2026-09-25T12:00:00Z"}],
        "skipped_candidates": [
            {"source_id": "ECMWF_AIFS", "cycle_time": "2026-09-24T12:00:00+00:00"},
            {"source_id": "gfs", "cycle_time": "not-a-time"},
            {"cycle_time": cycle},
            "not-a-row",
        ],
    }

    assert probe.pass_cycle_keys(payload) == frozenset(
        {"ifs_2026092500", "gfs_2026092512", "ecmwf_aifs_2026092412"}
    )


def _zero_zero_payload(**extra: object) -> dict[str, object]:
    payload = _pass_payload(started_at=NOW)
    payload.update(extra)
    return payload


IN_FLIGHT_SHAPES = {
    "active_duplicate": _zero_zero_payload(
        skipped_candidates=[_skip_row("active_duplicate_pipeline", "gfs", FREEZE_CYCLE)]
    ),
    "one_in_flight_among_terminal": _zero_zero_payload(
        skipped_candidates=[
            _skip_row("terminal_hydro_success", "gfs", FREEZE_CYCLE),
            _skip_row("active_slurm_job", "gfs", FREEZE_CYCLE),
        ]
    ),
    "unknown_reason": _zero_zero_payload(
        skipped_candidates=[_skip_row("a_reason_added_next_year", "gfs", FREEZE_CYCLE)]
    ),
    "row_without_a_reason": _zero_zero_payload(skipped_candidates=[{"source_id": "gfs"}]),
    "row_that_is_not_an_object": _zero_zero_payload(skipped_candidates=["summary lost"]),
    "list_that_is_not_a_list": _zero_zero_payload(skipped_candidates="dropped"),
    "count_with_no_list": _zero_zero_payload(
        counts={"submitted_count": 0, "blocked_candidate_count": 0, "skipped_candidate_count": 96}
    ),
    "count_with_an_emptied_list": _zero_zero_payload(
        counts={"submitted_count": 0, "blocked_candidate_count": 0, "skipped_candidate_count": 96},
        skipped_candidates=[],
    ),
    "count_above_the_terminal_rows_present": _zero_zero_payload(
        counts={"submitted_count": 0, "blocked_candidate_count": 0, "skipped_candidate_count": 2},
        skipped_candidates=[_skip_row("terminal_hydro_success", "gfs", FREEZE_CYCLE)],
    ),
    # It is the row's `status` that clears an exclusion, never its reason.
    "the_lineage_reason_without_the_excluded_status": _zero_zero_payload(
        skipped_candidates=[_skip_row(LINEAGE_EXCLUSION_REASON, "gfs", FREEZE_CYCLE)]
    ),
    "an_exclusion_beside_an_active_duplicate": _zero_zero_payload(
        skipped_candidates=[
            _lineage_exclusion_row("gfs", FREEZE_CYCLE),
            _skip_row("active_duplicate_pipeline", "gfs", FREEZE_CYCLE),
        ]
    ),
    "count_above_the_excluded_rows_present": _zero_zero_payload(
        counts={"submitted_count": 0, "blocked_candidate_count": 0, "skipped_candidate_count": 2},
        skipped_candidates=[_lineage_exclusion_row("gfs", FREEZE_CYCLE)],
    ),
}

IDLE_SHAPES = {
    "no_skipped_candidate_at_all": _zero_zero_payload(),
    "an_empty_list_and_a_zero_count": _zero_zero_payload(skipped_candidates=[]),
    "every_row_terminal": _zero_zero_payload(
        counts={"submitted_count": 0, "blocked_candidate_count": 0, "skipped_candidate_count": 5},
        skipped_candidates=[
            _skip_row(reason, "gfs", FREEZE_CYCLE)
            for reason in (
                "completed_duplicate_pipeline",
                "terminal_hydro_success",
                "terminal_completed_cycle",
                "terminal_pipeline_success",
                "duplicate_candidate_identity",
            )
        ],
    ),
    "a_lineage_exclusion_among_terminal_rows": _zero_zero_payload(
        skipped_candidates=[
            _skip_row("terminal_hydro_success", "gfs", FREEZE_CYCLE),
            _lineage_exclusion_row("gfs", FREEZE_CYCLE),
        ]
    ),
    "an_excluded_row_with_an_unknown_reason": _zero_zero_payload(
        skipped_candidates=[
            _skip_row("an_exclusion_added_next_year", "gfs", FREEZE_CYCLE, status=EXCLUDED_STATUS)
        ]
    ),
}


@pytest.mark.parametrize("case", sorted(IN_FLIGHT_SHAPES))
def test_i10_a_non_terminal_or_unreadable_skip_is_in_flight_held(case: str) -> None:
    shape, submitted, blocked = probe.classify_pass(IN_FLIGHT_SHAPES[case])

    assert (shape, submitted, blocked) == ("in_flight_held", 0, 0)


@pytest.mark.parametrize("case", sorted(IDLE_SHAPES))
def test_i11_a_pass_with_nothing_in_flight_is_still_idle(case: str) -> None:
    shape, _submitted, _blocked = probe.classify_pass(IDLE_SHAPES[case])

    assert shape == "idle"


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({"submitted": 2}, "progress"),
        ({"blocked": 3}, "blocked"),
        ({"guard": False}, "neutral"),
        ({"status": "resource_limit_blocked"}, "neutral"),
    ],
)
def test_i12_in_flight_skips_do_not_outrank_the_existing_shapes(
    extra: dict[str, object], expected: str
) -> None:
    payload = _pass_payload(
        started_at=NOW,
        skipped=[_skip_row("active_duplicate_pipeline", "gfs", FREEZE_CYCLE)],
        **extra,
    )

    assert probe.classify_pass(payload)[0] == expected


def _shape_run(root: Path, shapes: list[str], *, spacing_minutes: int = 2) -> None:
    """Write newest-first ``shapes`` two minutes apart, newest five minutes ago."""

    for index, shape in enumerate(shapes):
        minutes = 5 + index * spacing_minutes
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(
                started_at=NOW - timedelta(minutes=minutes),
                blocked=4 if shape == "blocked" else 0,
                submitted=1 if shape == "progress" else 0,
                skipped=(
                    [_skip_row("active_duplicate_pipeline", "gfs", FREEZE_CYCLE)]
                    if shape == "held"
                    else None
                ),
            ),
        )


def test_i13_an_in_flight_held_pass_does_not_clear_the_count_streak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three blocked passes around one in-flight-held pass reach the threshold of 3.

    Read as idle, the held pass halts the search at a streak of 1.
    """

    root = _evidence_root(tmp_path)
    _shape_run(root, ["blocked", "held", "blocked", "blocked"])

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "submission_stalled"
    assert receipt["signals"]["no_submission_streak"] == 3
    assert receipt["signals"]["no_submission_neutral_skipped"] == 0
    assert receipt["passes"]["in_flight_held_count"] == 1


def test_i14_an_in_flight_held_pass_does_not_extend_the_count_streak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two blocked and two held is a streak of 2, under the threshold of 3."""

    root = _evidence_root(tmp_path)
    _shape_run(root, ["blocked", "held", "held", "blocked"])

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["signals"]["no_submission_streak"] == 2
    assert receipt["signals"]["in_flight_run_passes"] == 4
    assert receipt["signals"]["in_flight_run_span_minutes"] == 6.0
    assert receipt["signals"]["in_flight_run_start_is_lower_bound"] is True


def _write_post_cutover_lane(root: Path, *, extra_rows: list[dict[str, object]]) -> None:
    """A submitting pass, then 40 zero-submission passes ten minutes apart.

    Every later pass skips two finished candidates and the one model that a
    recalibration cutover scoped out of this cycle --- the row a healthy lane
    carries on every pass of the lookback window after such a cutover.  The
    progress pass started 405 minutes ago and the newest pass 5 minutes ago:
    400 minutes, past the shipped 360-minute gate.
    """

    rows = [
        _skip_row("terminal_hydro_success", "gfs", FREEZE_CYCLE, basin="basin_00"),
        _skip_row("completed_duplicate_pipeline", "gfs", FREEZE_CYCLE, basin="basin_01"),
        _lineage_exclusion_row("gfs", FREEZE_CYCLE),
        *extra_rows,
    ]
    for index in range(40):
        minutes = 5 + index * 10
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(started_at=NOW - timedelta(minutes=minutes), skipped=rows),
        )
    _write_pass(
        root,
        _pass_name(405, "progress0000"),
        _pass_payload(started_at=NOW - timedelta(minutes=405), status="submitted", submitted=3),
    )


def test_i14b_a_permanent_lineage_exclusion_does_not_hold_a_healthy_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a cutover every pass carries an excluded row; nothing is in flight.

    Read as in-flight, 400 minutes of such passes grade `submission_stalled`
    on a lane that has simply finished its work.
    """

    root = _evidence_root(tmp_path)
    _write_post_cutover_lane(root, extra_rows=[])

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root, config=SHIPPED_CONFIG)
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["passes"]["idle_count"] == 40
    assert receipt["passes"]["in_flight_held_count"] == 0
    assert receipt["signals"]["in_flight_run_passes"] == 0


def test_i14c_the_same_lane_with_one_active_duplicate_is_still_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exclusion clears only its own row: one candidate in flight holds the pass."""

    root = _evidence_root(tmp_path)
    _write_post_cutover_lane(
        root,
        extra_rows=[_skip_row("active_duplicate_pipeline", "gfs", FREEZE_CYCLE, basin="basin_02")],
    )

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root, config=SHIPPED_CONFIG)
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "submission_stalled"
    assert receipt["passes"]["in_flight_held_count"] == 40
    assert receipt["passes"]["idle_count"] == 0
    assert receipt["signals"]["in_flight_run_ended_by"] == "progress_pass"
    assert receipt["signals"]["in_flight_run_span_minutes"] == 400.0


def _record(minutes_ago: int, shape: str) -> probe.PassRecord:
    return probe.PassRecord(
        name=f"scheduler_{minutes_ago}.json",
        started_at=NOW - timedelta(minutes=minutes_ago),
        status="planned",
        shape=shape,
        submitted_count=0,
        blocked_candidate_count=0,
    )


@pytest.mark.parametrize(
    ("shapes", "window", "passes", "start_minutes_ago", "ended_by", "lower_bound", "span"),
    [
        # Ended by the last progress pass: the start is that pass's start.
        (["in_flight_held", "blocked", "in_flight_held", "progress"], 10, 3, 40, "progress_pass", False, 30.0),
        # Ended by an idle pass: the start is the oldest pass of the run.
        (["in_flight_held", "in_flight_held", "idle", "progress"], 10, 2, 20, "idle_pass", False, 10.0),
        # Ended by the window: the same oldest pass, but a lower bound.
        (["in_flight_held", "in_flight_held", "in_flight_held"], 10, 3, 30, "scan_window", True, 20.0),
        (["in_flight_held", "in_flight_held", "progress"], 2, 2, 20, "scan_window", True, 10.0),
        # Neutral passes are walked past and cost nothing.
        (["neutral", "in_flight_held", "neutral", "progress"], 10, 1, 40, "progress_pass", False, 20.0),
        # No run at all: the newest non-neutral pass cleared or submitted.
        (["progress", "in_flight_held"], 10, 0, None, None, False, None),
        (["idle", "blocked"], 10, 0, None, None, False, None),
        (["neutral"], 10, 0, None, None, False, None),
        ([], 10, 0, None, None, False, None),
    ],
)
def test_i15_the_run_start_and_span_follow_how_the_run_ended(
    shapes: list[str],
    window: int,
    passes: int,
    start_minutes_ago: int | None,
    ended_by: str | None,
    lower_bound: bool,
    span: float | None,
) -> None:
    records = [_record(10 * (index + 1), shape) for index, shape in enumerate(shapes)]

    run = probe.in_flight_run(records, window=window)

    assert run.passes == passes
    assert run.ended_by == ended_by
    assert run.start_is_lower_bound is lower_bound
    assert run.span_minutes == span
    assert run.started_at == (
        None if start_minutes_ago is None else NOW - timedelta(minutes=start_minutes_ago)
    )


def test_i16_the_time_gate_is_measured_between_passes_not_to_the_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A long pass in flight ages nothing: the span ends at the newest artifact.

    One in-flight-held pass 8 minutes after a submitting pass, then a pass
    that has been running for three hours.  Measured to the clock the run
    would be 188 minutes; measured between artifacts it is 8.
    """

    root = _evidence_root(tmp_path)
    _shape_run(root, ["held", "progress"], spacing_minutes=8)

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        now=NOW + timedelta(minutes=175),
        service_properties=_in_flight_service_properties(),
        timer_properties=_timer_properties(last_trigger=_systemd_timestamp(NOW + timedelta(minutes=2))),
    )
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["signals"]["in_flight_run_span_minutes"] == 8.0


@pytest.mark.parametrize(("scan_limit", "gate", "refused"), [(96, 415, False), (96, 416, True), (64, 360, True)])
def test_i17_a_gate_the_scan_window_cannot_span_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    scan_limit: int,
    gate: int,
    refused: bool,
) -> None:
    """`gate <= (scan_limit - 12 - 1) x 5`, refused before any evidence is read.

    The third case is the pre-#2662 shipped scan of 64 kept by a drop-in: it
    spans only 255 guaranteed minutes, so the shipped 360-minute gate could
    stay unmet through a freeze of any length.
    """

    root = _evidence_root(tmp_path)
    _healthy_passes(root)

    status, receipts, log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        config={**SHIPPED_CONFIG, probe.ENV_SCAN_LIMIT: str(scan_limit), ENV_IN_FLIGHT_MINUTES: str(gate)},
    )
    stderr = capsys.readouterr().err

    if not refused:
        assert status == 0
        assert _receipt(receipts)["signals"]["in_flight_minutes"] == gate
        return
    assert status == 2
    assert not log.exists(), "systemctl was invoked before the configuration was validated"
    assert not (receipts / "latest.json").exists()
    assert f"{ENV_IN_FLIGHT_MINUTES}={gate} must be at most {(scan_limit - 13) * 5}" in stderr
    assert "or the verdict is unreachable" in stderr


def test_i18_the_runbook_documents_the_new_shape_the_gate_and_the_bypass() -> None:
    text = RUNBOOK.read_text()

    assert "in_flight_held" in text
    assert ENV_IN_FLIGHT_MINUTES in text
    assert "suppression_bypassed_frontier" in text
    assert "in_flight_run_start_is_lower_bound" in text


# ---------------------------------------------------------------------------
# Issue #2912 -- the root-blocked run (OpenSpec change node22-config-hygiene 2.1)
# ---------------------------------------------------------------------------

#: The boundary the DB-free pre-lock root preflight writes.  Spelled as a
#: literal; j11 pins it to the writer's source and the probe's own constant.
ROOT_BLOCKED_BOUNDARY = "scheduler_root_preflight_blocked"
ROOT_BLOCKED_RUN_KEYS = {"passes", "span_minutes", "threshold_minutes", "newest_is_root_blocked"}


def _root_blocked_payload(started_at: datetime) -> dict[str, object]:
    """A pre-lock root-blocked pass: zero counts, no progress guard."""

    return _pass_payload(
        started_at=started_at,
        status="preflight_blocked",
        guard=False,
        execution_boundary=ROOT_BLOCKED_BOUNDARY,
    )


def _write_root_blocked_run(
    root: Path, *, count: int, newest_minutes_ago: int = 5, spacing_minutes: int = 5, first_index: int = 0
) -> None:
    """``count`` root-blocked passes newest-first, ``spacing_minutes`` apart."""

    for offset in range(count):
        started_at = NOW - timedelta(minutes=newest_minutes_ago + offset * spacing_minutes)
        _write_pass(root, _freeze_pass_name(started_at, first_index + offset), _root_blocked_payload(started_at))


@pytest.mark.parametrize(("count", "verdict", "span"), [(13, "scheduler_root_blocked", 60.0), (12, "ok", 55.0)])
def test_j1_one_hour_of_root_blocked_passes_is_its_own_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int, verdict: str, span: float
) -> None:
    """Thirteen passes five minutes apart span exactly 60 minutes: `>=` fires.

    Twelve span 55 and stay `ok`.  Shipped thresholds, because the 60-minute
    default is above what `BASE_CONFIG`'s scan can span.
    """

    root = _evidence_root(tmp_path)
    _write_root_blocked_run(root, count=count)

    status, receipt = _run_at(tmp_path, monkeypatch, root=root, now=NOW, config=SHIPPED_CONFIG)

    assert receipt["verdict"] == verdict
    assert status == (1 if verdict != "ok" else 0)
    assert receipt["exit_code"] == status
    assert receipt["root_blocked_run"] == {
        "passes": count,
        "span_minutes": span,
        "threshold_minutes": 60,
        "newest_is_root_blocked": True,
    }
    # No new shape: every root-blocked pass is still neutral.
    assert receipt["passes"] == {
        "progress_count": 0,
        "blocked_count": 0,
        "idle_count": 0,
        "in_flight_held_count": 0,
        "neutral_count": count,
    }
    if verdict != "ok":
        assert receipt["runbook"] == f"{probe.RUNBOOK_PATH}#stall-scheduler-root-blocked"


def test_j2_a_single_transient_refusal_stays_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_pass(root, _pass_name(1, "f" * 12), _root_blocked_payload(NOW - timedelta(minutes=1)))

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["root_blocked_run"] == {
        "passes": 1,
        "span_minutes": 0.0,
        "threshold_minutes": 10,
        "newest_is_root_blocked": True,
    }


@pytest.mark.parametrize(
    ("boundary", "verdict", "preflight_run"),
    [
        # #2969: another graded guard-less boundary carries the preflight run
        # across the splitter: four passes over 15 minutes, past the
        # 10-minute threshold, graded by the newest (root) boundary.
        (
            "db_free_runtime_preflight_blocked",
            "scheduler_root_blocked",
            {
                "passes": 4,
                "span_minutes": 15.0,
                "threshold_minutes": 10,
                "newest_boundary": ROOT_BLOCKED_BOUNDARY,
                "remedy_verdict": "scheduler_root_blocked",
                "boundary_passes": {"db_free_runtime_preflight_blocked": 1, ROOT_BLOCKED_BOUNDARY: 3},
            },
        ),
        # The exempt boundary (its artifact never lands) and a legacy artifact
        # with no boundary at all still end it: the newer group alone spans 5.
        *[
            (
                splitter,
                "ok",
                {
                    "passes": 2,
                    "span_minutes": 5.0,
                    "threshold_minutes": 10,
                    "newest_boundary": ROOT_BLOCKED_BOUNDARY,
                    "remedy_verdict": "scheduler_root_blocked",
                    "boundary_passes": {ROOT_BLOCKED_BOUNDARY: 2},
                },
            )
            for splitter in ("scheduler_timing_level_unrecognised", None)
        ],
    ],
)
def test_j3_a_root_exact_run_ends_at_any_other_pass_the_graded_run_only_at_an_ungraded_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    boundary: str | None,
    verdict: str,
    preflight_run: dict[str, object],
) -> None:
    """Two root-blocked groups split by another neutral pre-lock pass.

    ``root_blocked_run`` stays root-exact (#2912): the newer group alone, two
    passes over 5 minutes, whatever the splitter.  The graded
    ``preflight_blocked_run`` (#2969) walks through a splitter that is itself
    a graded guard-less boundary and stops at any other.
    """

    root = _evidence_root(tmp_path)
    _write_root_blocked_run(root, count=2, newest_minutes_ago=1)
    _write_pass(
        root,
        _pass_name(11, "a" * 12),
        _pass_payload(
            started_at=NOW - timedelta(minutes=11),
            status="preflight_blocked",
            guard=False,
            execution_boundary=boundary,
        ),
    )
    _write_root_blocked_run(root, count=1, newest_minutes_ago=16, first_index=10)

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == (0 if verdict == "ok" else 1)
    assert receipt["verdict"] == verdict
    assert receipt["preflight_blocked_run"] == preflight_run
    assert receipt["root_blocked_run"] == {
        "passes": 2,
        "span_minutes": 5.0,
        "threshold_minutes": 10,
        "newest_is_root_blocked": True,
    }
    assert receipt["passes"]["neutral_count"] == 4


#: A scan of 20 (an ordering-safe prefix of 8) so inserting one pass never
#: pushes a fixture pass out of the walked window: the comparison must isolate
#: the root-blocked pass, not the window edge.
NEUTRAL_CONFIG = {probe.ENV_SCAN_LIMIT: "20"}


def _neutral_case_lane(root: Path, case: str, *, with_root_blocked: bool) -> None:
    """Write one stays-neutral lane, with or without the root-blocked pass.

    No lock-contended pass in any of them: a root-blocked NEWEST pass ends the
    lock-contended streak, which would be a real `signals` difference outside
    the allowed list.
    """

    held_rows = [_skip_row("active_duplicate_pipeline", "gfs", FREEZE_CYCLE)]
    if case == "streak":
        lane = [(5, "blocked"), (15, "blocked"), (25, "blocked"), (35, "progress")]
        inserted = 10
    elif case == "in_flight_run":
        lane = [(5, "held"), (9, "held"), (13, "progress")]
        inserted = 7
    else:
        lane = [(5, "held"), (7, "held"), (9, "progress")]
        inserted = 3
        _write_tracker(
            root,
            [
                _tracker_entry(
                    reason=SUPPRESSED_REASON,
                    consecutive_passes=5,
                    subject_kind="job",
                    subject_id=FRONTIER_GFS_SUBJECT,
                )
            ],
        )
    for index, (minutes, shape) in enumerate(lane):
        _write_pass(
            root,
            _pass_name(minutes, f"{index:012x}"),
            _pass_payload(
                started_at=NOW - timedelta(minutes=minutes),
                blocked=4 if shape == "blocked" else 0,
                submitted=1 if shape == "progress" else 0,
                skipped=held_rows if shape == "held" else None,
            ),
        )
    if with_root_blocked:
        _write_pass(root, _pass_name(inserted, "f" * 12), _root_blocked_payload(NOW - timedelta(minutes=inserted)))


@pytest.mark.parametrize(
    ("case", "verdict"),
    [
        ("streak", "submission_stalled"),
        ("in_flight_run", "ok"),
        ("frontier", "no_progress_circuit_open"),
    ],
)
def test_j4_a_root_blocked_pass_stays_neutral_for_every_existing_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, verdict: str
) -> None:
    """Between two streak passes, inside an in-flight run, newest while bypassed.

    Run with and without the root-blocked pass: `signals` and `frontier` are
    identical except that the streak search walked past one more neutral pass,
    and the receipt counts one more neutral pass.
    """

    receipts = []
    for label, with_root_blocked in (("absent", False), ("present", True)):
        workdir = tmp_path / label
        root = _evidence_root(workdir)
        _neutral_case_lane(root, case, with_root_blocked=with_root_blocked)
        status, receipt_root, _log = _run(workdir, monkeypatch, evidence_root=root, config=NEUTRAL_CONFIG)
        receipt = _receipt(receipt_root)
        assert receipt["verdict"] == verdict, label
        assert status == (0 if verdict == "ok" else 1)
        receipts.append(receipt)
    absent, present = receipts

    absent_signals, present_signals = dict(absent["signals"]), dict(present["signals"])
    assert (
        present_signals.pop("no_submission_neutral_skipped")
        == absent_signals.pop("no_submission_neutral_skipped") + 1
    )
    assert present_signals == absent_signals
    assert present["frontier"] == absent["frontier"]
    absent_passes, present_passes = dict(absent["passes"]), dict(present["passes"])
    assert present_passes.pop("neutral_count") == absent_passes.pop("neutral_count") + 1
    assert present_passes == absent_passes
    if case == "frontier":
        assert present["frontier"]["cycles"] == ["gfs_2026092500"]
        assert present_signals["circuit_bypassed_frontier_entries"] == 1
        assert present["root_blocked_run"]["newest_is_root_blocked"] is True


@pytest.mark.parametrize("outranking", ["timer_stopped", "pass_limit_blocked"])
def test_j5_a_dead_lane_and_a_pass_limit_outrank_a_blocked_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outranking: str
) -> None:
    """The root-blocked run meets its threshold; the higher slot still wins."""

    root = _evidence_root(tmp_path)
    _write_root_blocked_run(root, count=13)
    timer = _timer_properties(last_trigger=_systemd_timestamp(NOW - timedelta(minutes=2)))
    if outranking == "timer_stopped":
        timer = _timer_properties(
            active_state="inactive",
            sub_state="dead",
            last_trigger=_systemd_timestamp(NOW - timedelta(minutes=2)),
        )
    else:
        # Older than the run (so it does not end it) and inside the
        # 120-minute lookback, which reads every parsed artifact.
        _write_pass(
            root,
            _pass_name(70, "b" * 12),
            _pass_payload(
                started_at=NOW - timedelta(minutes=70),
                status="resource_limit_blocked",
                counts=False,
                guard=False,
            ),
        )

    status, receipts, _log = _run(
        tmp_path, monkeypatch, evidence_root=root, timer_properties=timer, config=SHIPPED_CONFIG
    )
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == outranking
    assert receipt["root_blocked_run"] == {
        "passes": 13,
        "span_minutes": 60.0,
        "threshold_minutes": 60,
        "newest_is_root_blocked": True,
    }


def test_j6_a_blocked_root_outranks_a_stalled_submission_streak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thirteen root-blocked passes over twenty blocked ones.

    The root-blocked passes are neutral, so the streak search walks past them
    and still counts the twenty blocked passes behind: both thresholds are met
    and the receipt shows it.
    """

    root = _evidence_root(tmp_path)
    _write_root_blocked_run(root, count=13)
    for index in range(20):
        minutes = 70 + index * 5
        _write_pass(
            root,
            _pass_name(minutes, f"{100 + index:012x}"),
            _pass_payload(started_at=NOW - timedelta(minutes=minutes), blocked=4),
        )

    status, receipt = _run_at(tmp_path, monkeypatch, root=root, now=NOW, config=SHIPPED_CONFIG)

    assert status == 1
    assert receipt["verdict"] == "scheduler_root_blocked"
    signals = receipt["signals"]
    assert signals["no_submission_streak"] == 20
    assert signals["no_submission_streak"] >= signals["no_submission_passes"]
    assert signals["no_submission_neutral_skipped"] == 13
    assert receipt["root_blocked_run"]["span_minutes"] >= receipt["root_blocked_run"]["threshold_minutes"]


def test_j7_the_receipt_block_is_written_on_a_verdict_with_no_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every verdict carries the block, including one graded on no pass at all."""

    root = _evidence_root(tmp_path)
    _write_pass(root, _pass_name(1, "f" * 12), None, raw="{not json")

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == "probe_failed"
    assert set(receipt["root_blocked_run"]) == ROOT_BLOCKED_RUN_KEYS
    assert receipt["root_blocked_run"] == {
        "passes": 0,
        "span_minutes": None,
        "threshold_minutes": 10,
        "newest_is_root_blocked": False,
    }


#: An October instant, after the 2026-10-13 onset, so neither the stale-
#: evidence nor the trigger-age verdict fires before the new slot.
ARTIFACT_NOW = datetime(2026, 10, 14, 3, 0, tzinfo=UTC)


def _reconstructed_root_blocked_artifact(started_at: datetime, pass_id: str) -> dict[str, object]:
    """A post-2026-10-13 pass of the compute role, rebuilt from the writer's key set.

    Reconstructed, not replayed: no artifact of the compute role is in this repository.
    The keys and values follow the root-preflight branch of
    ``services/orchestrator/scheduler_runtime.py`` (``status``, ``lock``,
    ``root_preflight``, ``counts`` from ``empty_counts()``, empty candidate
    lists, ``execution_boundary``) and the DB-free lock redaction; there is
    no ``progress_guard``.  Timing and base-evidence blocks are omitted
    because the probe reads none of them.
    """

    started_text = started_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
    finished_text = (started_at + timedelta(seconds=1)).astimezone(UTC).isoformat().replace("+00:00", "Z")
    return {
        "schema_version": "nhms.production_scheduler.pass_evidence.v1",
        "pass_id": pass_id,
        "status": "preflight_blocked",
        "started_at": started_text,
        "finished_at": finished_text,
        "lock": {
            "acquired": False,
            "contention": False,
            "lock_path": "[local-path]",
            "lock_type": "file",
            "reason": "scheduler_root_preflight_blocked",
        },
        "root_preflight": {
            "status": "blocked",
            "blockers": [{"field": "object_store_root", "reason": "root_missing"}],
        },
        # `scheduler_evidence_proofs.empty_counts()`: every key it returns, all zero.
        "counts": {
            "candidate_count": 0,
            "blocked_candidate_count": 0,
            "skipped_candidate_count": 0,
            "selected_model_count": 0,
            "source_cycle_count": 0,
            "submitted_count": 0,
            "failed_count": 0,
            "partial_count": 0,
            "slurm_status_sync_count": 0,
            "slurm_status_sync_unknown_count": 0,
            "slurm_cancelled_count": 0,
            "slurm_cancellation_blocked_count": 0,
            "slurm_cancellation_unknown_count": 0,
        },
        "candidates": [],
        "blocked_candidates": [],
        "skipped_candidates": [],
        "duplicate_exclusions": [],
        "source_cycles": [],
        "model_run_evidence": [],
        "slurm_cancellation_evidence": [],
        "execution_boundary": "scheduler_root_preflight_blocked",
    }


def test_j8_reconstructed_post_onset_artifacts_raise_the_new_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exact blind spot: every pass since 2026-10-13 was neutral and skipped."""

    root = _evidence_root(tmp_path)
    for index in range(13):
        started_at = ARTIFACT_NOW - timedelta(minutes=5 + index * 5)
        pass_id = f"scheduler_{started_at:%Y%m%d%H}_{0x5E1A00000000 + index:012x}"
        _write_pass(root, f"{pass_id}.json", _reconstructed_root_blocked_artifact(started_at, pass_id))

    status, receipt = _run_at(tmp_path, monkeypatch, root=root, now=ARTIFACT_NOW, config=SHIPPED_CONFIG)

    assert status == 1
    assert receipt["verdict"] == "scheduler_root_blocked"
    assert receipt["root_blocked_run"] == {
        "passes": 13,
        "span_minutes": 60.0,
        "threshold_minutes": 60,
        "newest_is_root_blocked": True,
    }
    assert receipt["passes"]["neutral_count"] == 13


@pytest.mark.parametrize(
    ("config", "value", "refused"),
    [
        ({}, 10, False),
        ({}, 15, False),
        (SHIPPED_CONFIG, 415, False),
        (SHIPPED_CONFIG, 416, True),
    ],
)
def test_j9_a_root_blocked_threshold_the_scan_cannot_span_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    config: dict[str, str],
    value: int,
    refused: bool,
) -> None:
    """`threshold <= (scan_limit - 12 - 1) x 5`, the in-flight gate's own bound."""

    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    scan_limit = int({**BASE_CONFIG, **config}[probe.ENV_SCAN_LIMIT])

    status, receipts, log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        config={**config, ENV_ROOT_BLOCKED_MINUTES: str(value)},
    )
    stderr = capsys.readouterr().err

    if not refused:
        assert status == 0
        assert _receipt(receipts)["root_blocked_run"]["threshold_minutes"] == value
        return
    assert status == 2
    assert not log.exists(), "systemctl was invoked before the configuration was validated"
    assert not (receipts / "latest.json").exists()
    assert f"{ENV_ROOT_BLOCKED_MINUTES}={value} must be at most {(scan_limit - 13) * 5}" in stderr
    assert "or the verdict is unreachable" in stderr


def test_j10_a_trivial_root_blocked_threshold_names_the_variable_and_the_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)

    status, receipts, log = _run(
        tmp_path, monkeypatch, evidence_root=root, config={ENV_ROOT_BLOCKED_MINUTES: "5"}
    )
    stderr = capsys.readouterr().err

    assert status == 2
    assert not log.exists()
    assert not (receipts / "latest.json").exists()
    assert f"{ENV_ROOT_BLOCKED_MINUTES}=5 must be at least 10" in stderr
    assert probe.MIN_ROOT_BLOCKED_MINUTES == 2 * probe.MIN_INTER_PASS_MINUTES == 10


def test_j11_the_root_blocked_boundary_is_the_literal_the_scheduler_writes() -> None:
    """Observer/observed parity: the probe cannot import the writer (D4).

    The literal also appears as the pre-lock `lock.reason`, so the pin matches
    the writer's `execution_boundary` key/value text, not the bare string.
    """

    writer = (Path(__file__).resolve().parents[1] / "services" / "orchestrator" / "scheduler_runtime.py").read_text()

    assert probe.ROOT_BLOCKED_EXECUTION_BOUNDARY == ROOT_BLOCKED_BOUNDARY
    _assert_writer_parity(writer)


def _assert_writer_parity(writer: str) -> None:
    pin = rf'"execution_boundary":\s*"{re.escape(probe.ROOT_BLOCKED_EXECUTION_BOUNDARY)}"'
    # One writer site: the pre-lock DB-free branch the compute role runs (#3256 deleted
    # the post-lock non-DB-free branch).  A new or removed site must be
    # reviewed against the probe, not silently absorbed.
    assert len(re.findall(pin, writer)) == 1, "scheduler_runtime.py root-blocked writer sites changed"
    # Bound the site by its lock payload reason and the pre-lock artifact
    # writer call, so a boundary written elsewhere cannot keep this green.
    start = writer.index('"reason": "scheduler_root_preflight_blocked"')
    end = writer.index("self._write_prelock_blocked_evidence(", start)
    assert re.search(pin, writer[start:end]), (
        "the pre-lock branch no longer writes the boundary the stall probe grades"
    )


def _boundary_record(minutes_ago: int, boundary: str | None) -> probe.PassRecord:
    return probe.PassRecord(
        name=f"scheduler_{minutes_ago}.json",
        started_at=NOW - timedelta(minutes=minutes_ago),
        status="preflight_blocked",
        shape="neutral",
        submitted_count=0,
        blocked_candidate_count=0,
        execution_boundary=boundary,
    )


@pytest.mark.parametrize(
    ("boundaries", "window", "passes", "span", "newest"),
    [
        # The walk stops at the window: the ordering-safe prefix, never the scan.
        ([ROOT_BLOCKED_BOUNDARY] * 5, 3, 3, 10.0, True),
        ([ROOT_BLOCKED_BOUNDARY] * 5, 10, 5, 20.0, True),
        ([ROOT_BLOCKED_BOUNDARY], 10, 1, 0.0, True),
        # A recovered lane: the newest pass is not root-blocked.
        ([None, ROOT_BLOCKED_BOUNDARY, ROOT_BLOCKED_BOUNDARY], 10, 0, None, False),
        (["scheduler_timing_level_unrecognised", ROOT_BLOCKED_BOUNDARY], 10, 0, None, False),
        # Exact string equality: no case folding, no prefix match.
        (["SCHEDULER_ROOT_PREFLIGHT_BLOCKED"], 10, 0, None, False),
        ([ROOT_BLOCKED_BOUNDARY + "_v2"], 10, 0, None, False),
        ([], 10, 0, None, False),
    ],
)
def test_j12_the_run_is_contiguous_from_the_newest_pass_within_the_window(
    boundaries: list[str | None], window: int, passes: int, span: float | None, newest: bool
) -> None:
    records = [_boundary_record(5 * (index + 1), boundary) for index, boundary in enumerate(boundaries)]

    run = probe.root_blocked_run(records, window=window)

    assert run.passes == passes
    assert run.span_minutes == span
    assert run.newest_is_root_blocked is newest


@pytest.mark.parametrize(
    ("boundary", "expected"),
    [
        (ROOT_BLOCKED_BOUNDARY, ROOT_BLOCKED_BOUNDARY),
        ("db_free_runtime_preflight_blocked", "db_free_runtime_preflight_blocked"),
        (42, None),
        (["scheduler_root_preflight_blocked"], None),
        ({"value": "scheduler_root_preflight_blocked"}, None),
    ],
)
def test_j13_an_absent_or_non_string_boundary_reads_as_none_not_probe_failed(
    tmp_path: Path, boundary: object, expected: str | None
) -> None:
    root = _evidence_root(tmp_path)
    written = _write_pass(
        root,
        _pass_name(5, "c" * 12),
        _pass_payload(started_at=NOW - timedelta(minutes=5), guard=False, execution_boundary=boundary),
    )
    legacy = _write_pass(
        root, _pass_name(6, "d" * 12), _pass_payload(started_at=NOW - timedelta(minutes=6), guard=False)
    )

    assert probe.read_pass_record(written).execution_boundary == expected
    assert probe.read_pass_record(legacy).execution_boundary is None


def test_j14_the_runbook_documents_the_root_blocked_section() -> None:
    text = RUNBOOK.read_text()
    section = text.split("##### stall-scheduler-root-blocked", 1)[1].split("#####", 1)[0]

    assert text.index("##### stall-lock-contended-persistent") < text.index(
        "##### stall-scheduler-root-blocked"
    ) < text.index("##### stall-submission-stalled")
    assert ENV_ROOT_BLOCKED_MINUTES in section
    for field in ("root_blocked_run", *sorted(ROOT_BLOCKED_RUN_KEYS)):
        assert field in section, field
    assert "NHMS_SCHEDULER_ALLOWED_ROOTS" in section
    assert "node22-control-plane-manual-recovery.md" in section


# ---------------------------------------------------------------------------
# Issue #2969 -- every guard-less preflight boundary is graded (OpenSpec change
# stall-probe-preflight-boundaries)
# ---------------------------------------------------------------------------

#: The three sibling boundaries and the verdict each one's remedy class names.
#: Spelled as literals: the verdict names and anchors are the operator
#: contract (the OnFailure mail carries the runbook pointer).
SIBLING_BOUNDARY_VERDICTS = {
    "db_free_runtime_preflight_blocked": "scheduler_db_free_runtime_blocked",
    "scheduler_rollback_fence_prepared": "scheduler_rollback_fenced",
    "db_free_registry_blocked": "scheduler_registry_blocked",
}
SIBLING_BOUNDARY_ANCHORS = {
    "db_free_runtime_preflight_blocked": "stall-scheduler-db-free-runtime-blocked",
    "scheduler_rollback_fence_prepared": "stall-scheduler-rollback-fenced",
    "db_free_registry_blocked": "stall-scheduler-registry-blocked",
}
PREFLIGHT_BLOCKED_RUN_KEYS = {
    "passes",
    "span_minutes",
    "threshold_minutes",
    "newest_boundary",
    "remedy_verdict",
    "boundary_passes",
}
#: Guard-less ``preflight_blocked`` boundaries the probe deliberately does not
#: grade: the timing-level validator's artifact never lands (design D3 of
#: node22-config-hygiene), so there is no run to measure.
EXEMPT_GUARDLESS_PREFLIGHT_BOUNDARIES = frozenset({"scheduler_timing_level_unrecognised"})
#: The one pre-candidate ``preflight_blocked`` literal that writes its own
#: ``progress_guard`` block (a zero guard limit), so it is not neutral and is
#: outside this gap.  Classified explicitly so a guard dropped from it, or
#: added to a sibling, moves a boundary between the two sets and reds k9.
GUARDED_PRE_CANDIDATE_PREFLIGHT_BOUNDARIES = frozenset({"scheduler_progress_guard_blocked"})
WRITER_SOURCE = Path(__file__).resolve().parents[1] / "services" / "orchestrator" / "scheduler_runtime.py"


def _preflight_payload(started_at: datetime, boundary: str) -> dict[str, object]:
    """A guard-less pre-candidate preflight-blocked pass: zero counts, no guard."""

    return _pass_payload(
        started_at=started_at,
        status="preflight_blocked",
        guard=False,
        execution_boundary=boundary,
    )


def _write_preflight_run(
    root: Path,
    boundary: str,
    *,
    count: int,
    newest_minutes_ago: int = 5,
    spacing_minutes: int = 5,
    first_index: int = 0,
) -> None:
    for offset in range(count):
        started_at = NOW - timedelta(minutes=newest_minutes_ago + offset * spacing_minutes)
        _write_pass(root, _freeze_pass_name(started_at, first_index + offset), _preflight_payload(started_at, boundary))


def test_k1_the_graded_boundary_table_is_the_issue_table() -> None:
    assert probe.PREFLIGHT_BLOCKED_BOUNDARY_VERDICTS == {
        "scheduler_root_preflight_blocked": "scheduler_root_blocked",
        **SIBLING_BOUNDARY_VERDICTS,
    }
    for boundary, anchor in SIBLING_BOUNDARY_ANCHORS.items():
        verdict = SIBLING_BOUNDARY_VERDICTS[boundary]
        assert probe.runbook_pointer(verdict) == f"{probe.RUNBOOK_PATH}#{anchor}"


@pytest.mark.parametrize("boundary", sorted(SIBLING_BOUNDARY_VERDICTS))
@pytest.mark.parametrize(("count", "span", "fires"), [(13, 60.0, True), (12, 55.0, False)])
def test_k2_one_hour_of_a_sibling_boundary_is_its_remedy_verdict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    boundary: str,
    count: int,
    span: float,
    fires: bool,
) -> None:
    """Thirteen passes five minutes apart span 60: `>=` fires; twelve stay ok.

    On master every one of these lanes graded `ok` with
    `root_blocked_run.passes == 0` --- the blind spot of #2969.
    """

    root = _evidence_root(tmp_path)
    _write_preflight_run(root, boundary, count=count)

    status, receipt = _run_at(tmp_path, monkeypatch, root=root, now=NOW, config=SHIPPED_CONFIG)

    verdict = SIBLING_BOUNDARY_VERDICTS[boundary] if fires else "ok"
    assert receipt["verdict"] == verdict
    assert status == receipt["exit_code"] == (1 if fires else 0)
    assert receipt["preflight_blocked_run"] == {
        "passes": count,
        "span_minutes": span,
        "threshold_minutes": 60,
        "newest_boundary": boundary,
        "remedy_verdict": SIBLING_BOUNDARY_VERDICTS[boundary],
        "boundary_passes": {boundary: count},
    }
    # Re-derived from the receipt alone, as the runbook states the rule.
    block = receipt["preflight_blocked_run"]
    rederived = (
        block["remedy_verdict"]
        if block["remedy_verdict"] is not None and block["span_minutes"] >= block["threshold_minutes"]
        else "ok"
    )
    assert rederived == receipt["verdict"]
    # The root-exact block is untouched by a sibling run.
    assert receipt["root_blocked_run"] == {
        "passes": 0,
        "span_minutes": None,
        "threshold_minutes": 60,
        "newest_is_root_blocked": False,
    }
    # Still no new shape: every member stays neutral.
    assert receipt["passes"]["neutral_count"] == count
    if fires:
        assert receipt["runbook"] == f"{probe.RUNBOOK_PATH}#{SIBLING_BOUNDARY_ANCHORS[boundary]}"


def _reconstructed_db_free_runtime_artifact(started_at: datetime, pass_id: str) -> dict[str, object]:
    """A `/ghdc`-unmounted pass after the `/scratch` roots were repaired.

    Reconstructed from the `db_free_runtime_preflight_blocked` branch of
    ``services/orchestrator/scheduler_runtime.py`` like the j8 artifact: the
    root preflight passed and is carried along, ``db_free_runtime`` holds the
    blocker of a missing `/ghdc` registry manifest, and there is no
    ``progress_guard``.
    """

    artifact = _reconstructed_root_blocked_artifact(started_at, pass_id)
    artifact["lock"] = {**artifact["lock"], "reason": "db_free_runtime_preflight_blocked"}
    artifact["root_preflight"] = {"status": "ready", "blockers": []}
    artifact["db_free_runtime"] = {
        "status": "blocked",
        "required": True,
        "blockers": [
            {
                "code": "db_free_required_path_not_found",
                "field": "NHMS_SCHEDULER_REGISTRY_MANIFEST",
                "reason": "not_found",
                "path": "[local-path]",
            }
        ],
    }
    artifact["execution_boundary"] = "db_free_runtime_preflight_blocked"
    return artifact


def _tick_dir(tmp_path: Path, label: str) -> Path:
    """A fresh working directory per probe tick: fake systemctl and receipts."""

    workdir = tmp_path / f"tick-{label}"
    workdir.mkdir()
    return workdir


def test_k3_repairing_the_roots_while_ghdc_is_unmounted_never_returns_to_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The replay acceptance item: root-blocked for an hour, then the flip.

    Each tick runs the probe 80 seconds after the newest pass, as the 15-minute
    probe timer would see the lane.  On master the first tick after the flip
    already graded `ok`.  Recovery --- one pass that submits --- clears it.
    """

    root = _evidence_root(tmp_path)
    onset = ARTIFACT_NOW - timedelta(minutes=65)
    for index in range(13):
        started_at = onset + timedelta(minutes=5 * index)
        pass_id = f"scheduler_{started_at:%Y%m%d%H}_{0x5E1A00000000 + index:012x}"
        _write_pass(root, f"{pass_id}.json", _reconstructed_root_blocked_artifact(started_at, pass_id))
    newest = onset + timedelta(minutes=60)

    status, receipt = _run_at(
        _tick_dir(tmp_path, "root"), monkeypatch, root=root, now=newest + timedelta(seconds=80), config=SHIPPED_CONFIG
    )
    assert (status, receipt["verdict"]) == (1, "scheduler_root_blocked")

    flipped = 0
    for tick in (1, 2, 12, 13, 20):
        while flipped < tick:
            flipped += 1
            newest = onset + timedelta(minutes=60 + 5 * flipped)
            pass_id = f"scheduler_{newest:%Y%m%d%H}_{0x6DFA00000000 + flipped:012x}"
            _write_pass(root, f"{pass_id}.json", _reconstructed_db_free_runtime_artifact(newest, pass_id))

        status, receipt = _run_at(
            _tick_dir(tmp_path, str(tick)),
            monkeypatch,
            root=root,
            now=newest + timedelta(seconds=80),
            config=SHIPPED_CONFIG,
        )

        assert (status, receipt["verdict"]) == (1, "scheduler_db_free_runtime_blocked"), tick
        assert receipt["runbook"] == f"{probe.RUNBOOK_PATH}#stall-scheduler-db-free-runtime-blocked"
        assert receipt["preflight_blocked_run"] == {
            "passes": 13 + tick,
            "span_minutes": 60.0 + 5 * tick,
            "threshold_minutes": 60,
            "newest_boundary": "db_free_runtime_preflight_blocked",
            "remedy_verdict": "scheduler_db_free_runtime_blocked",
            "boundary_passes": {
                "db_free_runtime_preflight_blocked": tick,
                "scheduler_root_preflight_blocked": 13,
            },
        }
        # The root-exact block sees the flip, exactly as on master.
        assert receipt["root_blocked_run"]["passes"] == 0
        assert receipt["root_blocked_run"]["newest_is_root_blocked"] is False

    recovered = newest + timedelta(minutes=5)
    _write_pass(
        root,
        f"scheduler_{recovered:%Y%m%d%H}_{0x7E0000000000:012x}.json",
        _pass_payload(started_at=recovered, status="submitted", submitted=2),
    )
    status, receipt = _run_at(
        _tick_dir(tmp_path, "recovered"),
        monkeypatch,
        root=root,
        now=recovered + timedelta(seconds=80),
        config=SHIPPED_CONFIG,
    )
    assert (status, receipt["verdict"]) == (0, "ok")
    assert receipt["preflight_blocked_run"]["passes"] == 0
    assert receipt["preflight_blocked_run"]["remedy_verdict"] is None


@pytest.mark.parametrize("boundary", sorted(SIBLING_BOUNDARY_VERDICTS))
@pytest.mark.parametrize("outranking", ["timer_stopped", "pass_limit_blocked"])
def test_k4_a_dead_lane_and_a_pass_limit_outrank_every_sibling_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, boundary: str, outranking: str
) -> None:
    root = _evidence_root(tmp_path)
    _write_preflight_run(root, boundary, count=13)
    timer = _timer_properties(last_trigger=_systemd_timestamp(NOW - timedelta(minutes=2)))
    if outranking == "timer_stopped":
        timer = _timer_properties(
            active_state="inactive",
            sub_state="dead",
            last_trigger=_systemd_timestamp(NOW - timedelta(minutes=2)),
        )
    else:
        _write_pass(
            root,
            _pass_name(70, "b" * 12),
            _pass_payload(
                started_at=NOW - timedelta(minutes=70),
                status="resource_limit_blocked",
                counts=False,
                guard=False,
            ),
        )

    status, receipts, _log = _run(
        tmp_path, monkeypatch, evidence_root=root, timer_properties=timer, config=SHIPPED_CONFIG
    )
    receipt = _receipt(receipts)

    assert status == 1
    assert receipt["verdict"] == outranking
    # The outranked run is still on the receipt, met.
    assert receipt["preflight_blocked_run"]["remedy_verdict"] == SIBLING_BOUNDARY_VERDICTS[boundary]
    assert receipt["preflight_blocked_run"]["span_minutes"] == 60.0


@pytest.mark.parametrize("boundary", sorted(SIBLING_BOUNDARY_VERDICTS))
def test_k5_a_sibling_verdict_outranks_a_stalled_submission_streak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    root = _evidence_root(tmp_path)
    _write_preflight_run(root, boundary, count=13)
    for index in range(20):
        minutes = 70 + index * 5
        _write_pass(
            root,
            _pass_name(minutes, f"{100 + index:012x}"),
            _pass_payload(started_at=NOW - timedelta(minutes=minutes), blocked=4),
        )

    status, receipt = _run_at(tmp_path, monkeypatch, root=root, now=NOW, config=SHIPPED_CONFIG)

    assert status == 1
    assert receipt["verdict"] == SIBLING_BOUNDARY_VERDICTS[boundary]
    assert receipt["signals"]["no_submission_streak"] == 20
    assert receipt["signals"]["no_submission_neutral_skipped"] == 13


def test_k6_a_flip_back_to_the_root_boundary_keeps_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reverse flip: an hour on `/ghdc`, then the `/scratch` roots go too.

    The newest boundary picks the root verdict at once; the root-exact block
    alone (one pass, span 0) would have said `ok` for the next hour.
    """

    root = _evidence_root(tmp_path)
    _write_preflight_run(root, ROOT_BLOCKED_BOUNDARY, count=1, newest_minutes_ago=5)
    _write_preflight_run(
        root, "db_free_runtime_preflight_blocked", count=12, newest_minutes_ago=10, first_index=1
    )

    status, receipt = _run_at(tmp_path, monkeypatch, root=root, now=NOW, config=SHIPPED_CONFIG)

    assert (status, receipt["verdict"]) == (1, "scheduler_root_blocked")
    assert receipt["root_blocked_run"] == {
        "passes": 1,
        "span_minutes": 0.0,
        "threshold_minutes": 60,
        "newest_is_root_blocked": True,
    }
    assert receipt["preflight_blocked_run"]["span_minutes"] == 60.0
    assert receipt["preflight_blocked_run"]["boundary_passes"] == {
        "db_free_runtime_preflight_blocked": 12,
        ROOT_BLOCKED_BOUNDARY: 1,
    }


def test_k7_the_receipt_block_is_written_on_a_verdict_with_no_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _evidence_root(tmp_path)
    _write_pass(root, _pass_name(1, "f" * 12), None, raw="{not json")

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    receipt = _receipt(receipts)

    assert (status, receipt["verdict"]) == (1, "probe_failed")
    assert set(receipt["preflight_blocked_run"]) == PREFLIGHT_BLOCKED_RUN_KEYS
    assert receipt["preflight_blocked_run"] == {
        "passes": 0,
        "span_minutes": None,
        "threshold_minutes": 10,
        "newest_boundary": None,
        "remedy_verdict": None,
        "boundary_passes": {},
    }


@pytest.mark.parametrize(
    ("boundaries", "window", "passes", "span", "newest", "counts"),
    [
        # Mixed graded boundaries are one run; the newest picks the remedy.
        (
            ["db_free_registry_blocked", "scheduler_rollback_fence_prepared", ROOT_BLOCKED_BOUNDARY],
            10,
            3,
            10.0,
            "db_free_registry_blocked",
            {"db_free_registry_blocked": 1, ROOT_BLOCKED_BOUNDARY: 1, "scheduler_rollback_fence_prepared": 1},
        ),
        # The ordering-safe prefix bounds the walk.
        (["db_free_registry_blocked"] * 5, 3, 3, 10.0, "db_free_registry_blocked", {"db_free_registry_blocked": 3}),
        # The exempt boundary, a guarded boundary and a legacy pass all end it.
        (
            ["db_free_runtime_preflight_blocked", "scheduler_timing_level_unrecognised", ROOT_BLOCKED_BOUNDARY],
            10,
            1,
            0.0,
            "db_free_runtime_preflight_blocked",
            {"db_free_runtime_preflight_blocked": 1},
        ),
        (["scheduler_progress_guard_blocked", "db_free_registry_blocked"], 10, 0, None, None, {}),
        ([None, "db_free_registry_blocked"], 10, 0, None, None, {}),
        # Exact string equality: no case folding, no prefix match.
        (["DB_FREE_REGISTRY_BLOCKED"], 10, 0, None, None, {}),
        (["db_free_registry_blocked_v2"], 10, 0, None, None, {}),
        ([], 10, 0, None, None, {}),
    ],
)
def test_k8_the_graded_run_is_contiguous_over_every_graded_boundary(
    boundaries: list[str | None],
    window: int,
    passes: int,
    span: float | None,
    newest: str | None,
    counts: dict[str, int],
) -> None:
    records = [_boundary_record(5 * (index + 1), boundary) for index, boundary in enumerate(boundaries)]

    run = probe.preflight_blocked_run(records, window=window)

    assert run.passes == passes
    assert run.span_minutes == span
    assert run.newest_boundary == newest
    assert run.boundary_passes == counts
    graded = {ROOT_BLOCKED_BOUNDARY: "scheduler_root_blocked", **SIBLING_BOUNDARY_VERDICTS}
    assert run.remedy_verdict == (None if newest is None else graded[newest])


def _guardless_preflight_literal_boundaries(source: str) -> tuple[frozenset[str], frozenset[str]]:
    """Return ``(guard-less, guarded)`` boundaries of the writer's literals.

    Every dict literal whose ``"status"`` is ``"preflight_blocked"`` is an
    early-return evidence block, and in that same literal the writer spells
    its ``"execution_boundary"`` and, when it has one, its ``"progress_guard"``.
    The post-candidate boundaries (``evidence_preflight_blocked``,
    ``slurm_preflight_blocked``, bare ``preflight_blocked``,
    ``db_free_journal_write_blocked``) are a different syntactic shape --- an
    ``execution_boundary = "..."`` assignment folded into the terminal evidence
    that carries ``progress_guard.evidence()`` --- so they never match here,
    and the blocked streak already counts them.
    """

    guardless: set[str] = set()
    guarded: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Dict):
            continue
        entries = {
            key.value: value
            for key, value in zip(node.keys, node.values, strict=True)
            if isinstance(key, ast.Constant) and isinstance(key.value, str)
        }
        status = entries.get("status")
        if not (isinstance(status, ast.Constant) and status.value == "preflight_blocked"):
            continue
        boundary = entries.get("execution_boundary")
        assert isinstance(boundary, ast.Constant) and isinstance(boundary.value, str), (
            f"scheduler_runtime.py line {node.lineno}: a preflight_blocked literal without a literal "
            "execution_boundary cannot be graded by the stall probe"
        )
        (guarded if "progress_guard" in entries else guardless).add(boundary.value)
    return frozenset(guardless), frozenset(guarded)


def _assert_guardless_preflight_parity(source: str) -> None:
    guardless, guarded = _guardless_preflight_literal_boundaries(source)
    assert guardless == set(probe.PREFLIGHT_BLOCKED_BOUNDARY_VERDICTS) | EXEMPT_GUARDLESS_PREFLIGHT_BOUNDARIES, (
        "a guard-less preflight_blocked boundary in scheduler_runtime.py is neither graded by the stall "
        "probe (PREFLIGHT_BLOCKED_BOUNDARY_VERDICTS) nor explicitly exempt"
    )
    assert guarded == GUARDED_PRE_CANDIDATE_PREFLIGHT_BOUNDARIES


def test_k9_every_guardless_preflight_boundary_the_scheduler_writes_is_graded_or_exempt() -> None:
    """Observer/observed parity over the whole boundary set (D4 again)."""

    _assert_guardless_preflight_parity(WRITER_SOURCE.read_text())
    assert not set(probe.PREFLIGHT_BLOCKED_BOUNDARY_VERDICTS) & EXEMPT_GUARDLESS_PREFLIGHT_BOUNDARIES


@pytest.mark.parametrize(
    "site",
    [
        # A new guard-less boundary the probe does not grade.
        '{"status": "preflight_blocked", "execution_boundary": "scheduler_new_preflight_blocked"}',
        # A new guarded pre-candidate boundary nobody classified.
        '{"status": "preflight_blocked", "progress_guard": {}, "execution_boundary": "scheduler_new_guarded"}',
        # An early return whose boundary the enumeration cannot read.
        '{"status": "preflight_blocked", "execution_boundary": boundary}',
    ],
)
def test_k10_a_new_writer_site_turns_the_parity_red(site: str) -> None:
    """The parity helper bites: one more writer literal and it fails."""

    mutated = WRITER_SOURCE.read_text() + f"\n\ndef _new_site(boundary):\n    return {site}\n"

    with pytest.raises(AssertionError):
        _assert_guardless_preflight_parity(mutated)


def test_k11_the_runbook_documents_every_sibling_section() -> None:
    text = RUNBOOK.read_text()
    order = [
        text.index("##### stall-scheduler-root-blocked"),
        *(text.index(f"##### {SIBLING_BOUNDARY_ANCHORS[boundary]}") for boundary in SIBLING_BOUNDARY_VERDICTS),
        text.index("##### stall-submission-stalled"),
    ]
    assert order == sorted(order)
    for boundary, anchor in SIBLING_BOUNDARY_ANCHORS.items():
        section = text.split(f"##### {anchor}", 1)[1].split("#####", 1)[0]
        assert f"`{SIBLING_BOUNDARY_VERDICTS[boundary]}`" in section, anchor
        assert f"`{boundary}`" in section, anchor
        assert "preflight_blocked_run" in section, anchor
        assert ENV_ROOT_BLOCKED_MINUTES in section, anchor
    shared = text.split("##### stall-scheduler-root-blocked", 1)[1].split("##### stall-submission-stalled", 1)[0]
    for field in sorted(PREFLIGHT_BLOCKED_RUN_KEYS):
        assert f"`{field}`" in shared, field


# ---------------------------------------------------------------------------
# Issue #3443 -- the runbook reads the scheduler's output where the unit sends it
# ---------------------------------------------------------------------------

SCHEDULER_UNIT = UNIT_DIR / "node22" / "nhms-compute-scheduler.service"
SCHEDULER_DROP_IN_DIR = UNIT_DIR / "node22" / "nhms-compute-scheduler.service.d"
NO_PROGRESS_TOKEN = "SCHEDULER_NO_PROGRESS_CIRCUIT_OPEN"
NO_PROGRESS_RECEIPT = RUNBOOK.parents[1] / "receipts" / "2026-11-29-issue-3443-no-progress-token-location.md"
# The disposal of verdict 4, and the verdict 7 section (`evidence_stale`) whose
# disposal used to name `journalctl --user ... --since -6h`.
VERDICT_4_MARKER = "**4. `scheduler_service_failed`**"
VERDICT_7_MARKER = "##### stall-evidence-stale"
SNAPSHOT_BEFORE = "/tmp/sched-before.txt"
SNAPSHOT_AFTER = "/tmp/sched-after.txt"
# A path in prose ends where no character that could continue it follows.
PATH_END = r"(?![\w./-])"

NoProgressCheck = Callable[[str, str, Path], None]


def _scheduler_output_paths(unit_text: str) -> tuple[str, str]:
    """`(stdout file, stderr file)` of the scheduler unit's `append:` routing.

    Fails loudly once either directive is no longer `append:<file>`: that is the
    moment the runbook's manual checks must be rewritten, which is the point.
    """

    paths: list[str] = []
    for directive in ("StandardOutput", "StandardError"):
        values = [
            line.strip().split("=", 1)[1]
            for line in unit_text.splitlines()
            if line.strip().startswith(f"{directive}=")
        ]
        assert len(values) == 1, f"nhms-compute-scheduler.service sets {directive}= {len(values)} times"
        kind, _, path = values[0].partition(":")
        assert kind == "append" and path.startswith("/"), (
            f"{directive}={values[0]} is no longer append:<file>: the scheduler's output moved, so "
            "stuck-detection.md §6.1 and the verdict 4 / 7 disposals must be rewritten to read it there"
        )
        paths.append(path)
    return paths[0], paths[1]


def _fenced_blocks(text: str) -> list[str]:
    return re.findall(r"^```[^\n]*\n(.*?)^```", text, flags=re.MULTILINE | re.DOTALL)


def _logical_commands(block: str) -> list[str]:
    """The shell commands of a block, a command continued by `\\`, `|`, `&&` or `||` joined onto one line."""

    commands: list[str] = []
    current = ""
    for line in block.splitlines():
        current = f"{current} {line.strip()}" if current else line.strip()
        if current.endswith("\\"):
            current = current[:-1].rstrip()
        elif not current.endswith(("|", "&&")):
            if current:
                commands.append(current)
            current = ""
    if current:
        commands.append(current)
    return commands


def _expand_variables(word: str, assigned: dict[str, str]) -> str:
    """`$NAME` / `${NAME}` replaced by a value assigned earlier in the same block; others left as they are."""

    return re.sub(r"\$\{?([A-Za-z_]\w*)\}?", lambda match: assigned.get(match.group(1), match.group(0)), word)


def _check_circuit_grep_reads_stderr_file(text: str, unit_text: str, workdir: Path) -> None:
    """Every fenced `grep` for the token reads the unit's stderr file, literally or through a variable."""

    _stdout, stderr_path = _scheduler_output_paths(unit_text)
    checked = 0
    for block in _fenced_blocks(text):
        if NO_PROGRESS_TOKEN not in block:
            continue
        assigned: dict[str, str] = {}
        for command in _logical_commands(block):
            words = shlex.split(command, comments=True)
            if len(words) == 1 and re.fullmatch(r"[A-Za-z_]\w*=.*", words[0]):
                name, value = words[0].split("=", 1)
                assigned[name] = value
                continue
            for pipeline in re.split(r"&&|\|\||;", command):
                segments = [shlex.split(segment, comments=True) for segment in pipeline.split("|")]
                if not any(seg[:1] == ["grep"] and any(NO_PROGRESS_TOKEN in w for w in seg) for seg in segments):
                    continue
                checked += 1
                operands = {_expand_variables(word, assigned) for segment in segments for word in segment}
                assert stderr_path in operands, (
                    f"the runbook greps {NO_PROGRESS_TOKEN} without reading the unit's StandardError file "
                    f"{stderr_path}: {pipeline.strip()}"
                )
    assert checked, f"no fenced grep for {NO_PROGRESS_TOKEN} is left in the runbook"


def _check_no_journal_grep_for_token(text: str, unit_text: str, workdir: Path) -> None:
    """No `journalctl ... | grep <token>` and no system-journal query of the scheduler unit, code or prose."""

    joined = re.sub(r"\\\n\s*", " ", text)
    joined = re.sub(r"(\||&&)[ \t]*\n\s*", r"\1 ", joined)
    for line in joined.splitlines():
        assert not re.search(r"journalctl[^\n]*\|\s*grep[^\n]*SCHEDULER_NO_PROGRESS_CIRCUIT", line), (
            f"the runbook greps the journal for the no-progress token, which the unit routes to a file: {line}"
        )
        for invocation in re.findall(r"journalctl\b[^|`;\n]*", line):
            if "nhms-compute-scheduler" in invocation:
                assert "--user" in invocation.split(), (
                    f"a journalctl query of the scheduler's user unit without --user reads nothing: {invocation}"
                )


def _disposal(text: str, marker: str) -> str:
    """The `处置` of the section that starts at `marker`: from `处置（` to the next heading outside a fence."""

    assert text.count(marker) == 1, f"{marker!r} occurs {text.count(marker)} times in the runbook"
    lines: list[str] = []
    in_fence = False
    for line in text.split(marker, 1)[1].splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
        elif not in_fence and re.match(r"#{1,6} ", line):
            break
        lines.append(line)
    section = "\n".join(lines)
    assert section.count("处置（") == 1, f"the section at {marker!r} has {section.count('处置（')} disposals"
    return section.split("处置（", 1)[1]


def _check_verdict_4_disposal_names_stderr_file(text: str, unit_text: str, workdir: Path) -> None:
    _stdout, stderr_path = _scheduler_output_paths(unit_text)
    assert re.search(re.escape(stderr_path) + PATH_END, _disposal(text, VERDICT_4_MARKER)), (
        f"the verdict 4 disposal no longer names the unit's StandardError file {stderr_path}"
    )


def _check_verdict_4_reads_stderr_mtime_before_tail(text: str, unit_text: str, workdir: Path) -> None:
    """The stderr lines carry no timestamp, so the disposal reads the file's mtime before its tail."""

    _stdout, stderr_path = _scheduler_output_paths(unit_text)
    for block in _fenced_blocks(_disposal(text, VERDICT_4_MARKER)):
        assigned: dict[str, str] = {}
        mtime_read = False
        for command in _logical_commands(block):
            words = [_expand_variables(word, assigned) for word in shlex.split(command, comments=True)]
            if len(words) == 1 and re.fullmatch(r"[A-Za-z_]\w*=.*", words[0]):
                name, value = words[0].split("=", 1)
                assigned[name] = value
                continue
            while words and re.fullmatch(r"[A-Za-z_]\w*=.*", words[0]):
                words = words[1:]
            if words[:1] == ["ls"] and stderr_path in words and any(w.startswith("--time-style") for w in words):
                mtime_read = True
            elif words[:1] == ["tail"] and stderr_path in words:
                assert mtime_read, (
                    f"the verdict 4 disposal tails {stderr_path} without first reading its modification time "
                    f"(ls -l --time-style) in the same block: {command}"
                )
                return
    raise AssertionError(f"the verdict 4 disposal has no fenced tail of the unit's StandardError file {stderr_path}")


def _check_verdict_7_disposal_names_stdout_file(text: str, unit_text: str, workdir: Path) -> None:
    stdout_path, _stderr = _scheduler_output_paths(unit_text)
    assert re.search(re.escape(stdout_path) + PATH_END, _disposal(text, VERDICT_7_MARKER)), (
        f"the verdict 7 disposal no longer names the unit's StandardOutput file {stdout_path}"
    )


def _snapshot_diff_command(text: str) -> str:
    """The logical command of §6.2.3 that ends in `echo PROTECTED_UNCHANGED`, continuations joined."""

    blocks = [block for block in _fenced_blocks(text) if "echo PROTECTED_UNCHANGED" in block]
    assert len(blocks) == 1, f"{len(blocks)} code blocks echo PROTECTED_UNCHANGED"
    commands = [command for command in _logical_commands(blocks[0]) if "echo PROTECTED_UNCHANGED" in command]
    assert len(commands) == 1, commands
    return commands[0]


def _check_snapshot_diff_text(text: str, unit_text: str, workdir: Path) -> None:
    """Both snapshots are `test -s`-ed before the `diff`, in one `&&` chain ending in the echo."""

    command = _snapshot_diff_command(text)
    steps = [step.strip() for step in command.split("&&")]
    assert not [step for step in steps if re.search(r"[;|]", step)], f"not a plain && chain: {command}"
    assert steps[-1] == "echo PROTECTED_UNCHANGED", command
    diffs = [index for index, step in enumerate(steps) if step == f"diff {SNAPSHOT_BEFORE} {SNAPSHOT_AFTER}"]
    assert len(diffs) == 1, f"no single diff of the two snapshots: {command}"
    guards = steps[: diffs[0]]
    assert f"test -s {SNAPSHOT_BEFORE}" in guards, f"the before snapshot is not test -s-ed before the diff: {command}"
    assert f"test -s {SNAPSHOT_AFTER}" in guards, f"the after snapshot is not test -s-ed before the diff: {command}"


def _run_snapshot_diff(command: str, workdir: Path, before: str, after: str) -> list[str]:
    """Run the runbook's command with both snapshot paths rewritten into `workdir`; return its stdout lines."""

    workdir.mkdir(parents=True, exist_ok=True)
    before_file, after_file = workdir / "before.txt", workdir / "after.txt"
    before_file.write_text(before)
    after_file.write_text(after)
    rewritten = command.replace(SNAPSHOT_BEFORE, shlex.quote(str(before_file)))
    rewritten = rewritten.replace(SNAPSHOT_AFTER, shlex.quote(str(after_file)))
    assert "/tmp/sched-" not in rewritten, f"refusing to run against the real snapshots: {rewritten}"
    result = subprocess.run(
        ["bash", "-c", rewritten], cwd=workdir, capture_output=True, text=True, timeout=30, check=False
    )
    return result.stdout.splitlines()


# `systemctl --user show ... -p Id,UnitFileState` output, and the same after an enablement change.
SNAPSHOT = (
    "Id=nhms-compute-scheduler.timer\nUnitFileState=enabled\n\n"
    "Id=nhms-compute-scheduler.service\nUnitFileState=static\n"
)
SNAPSHOT_CASES = {
    "both_empty": ("", "", False),
    "equal_non_empty": (SNAPSHOT, SNAPSHOT, True),
    "different_non_empty": (SNAPSHOT, SNAPSHOT.replace("=enabled", "=disabled"), False),
}


def _snapshot_run_check(case: str) -> NoProgressCheck:
    before, after, unchanged = SNAPSHOT_CASES[case]

    def check(text: str, unit_text: str, workdir: Path) -> None:
        stdout = _run_snapshot_diff(_snapshot_diff_command(text), workdir / case, before, after)
        printed = "PROTECTED_UNCHANGED" in stdout
        assert printed is unchanged, (
            f"{case}: the §6.2.3 command {'did not print' if unchanged else 'printed'} PROTECTED_UNCHANGED"
        )

    return check


def _check_receipt_link_resolves(text: str, unit_text: str, workdir: Path) -> None:
    targets = re.findall(r"\]\(([^)\s#]*issue-3443[^)\s#]*)\)", text)
    assert targets, "the runbook no longer links the #3443 receipt"
    for target in targets:
        assert (RUNBOOK.parent / target).is_file(), f"the runbook links {target}, which does not exist"
    assert NO_PROGRESS_RECEIPT.resolve() in {(RUNBOOK.parent / target).resolve() for target in targets}


def _check_unit_routing(text: str, unit_text: str, workdir: Path) -> None:
    _scheduler_output_paths(unit_text)


NO_PROGRESS_CHECKS: dict[str, NoProgressCheck] = {
    "unit_routing": _check_unit_routing,
    "circuit_grep_reads_stderr": _check_circuit_grep_reads_stderr_file,
    "no_journal_grep": _check_no_journal_grep_for_token,
    "verdict_4_names_stderr": _check_verdict_4_disposal_names_stderr_file,
    "verdict_4_mtime_before_tail": _check_verdict_4_reads_stderr_mtime_before_tail,
    "verdict_7_names_stdout": _check_verdict_7_disposal_names_stdout_file,
    "snapshot_text": _check_snapshot_diff_text,
    **{f"snapshot_run_{case}": _snapshot_run_check(case) for case in SNAPSHOT_CASES},
    "receipt_link": _check_receipt_link_resolves,
}


def _run_no_progress_check(name: str, tmp_path: Path) -> None:
    NO_PROGRESS_CHECKS[name](RUNBOOK.read_text(), SCHEDULER_UNIT.read_text(), tmp_path)


def test_n1_the_scheduler_unit_sends_stdout_and_stderr_to_append_files() -> None:
    """The binding's source of truth: the tracked unit, not overridden by a drop-in, emitting this token."""

    from services.orchestrator import scheduler_no_progress

    stdout_path, stderr_path = _scheduler_output_paths(SCHEDULER_UNIT.read_text())

    assert stdout_path.endswith("/nhms-compute-scheduler.log")
    assert stderr_path.endswith("/nhms-compute-scheduler.err")
    drop_ins = sorted(SCHEDULER_DROP_IN_DIR.glob("*.conf"))
    assert drop_ins
    for drop_in in drop_ins:
        overrides = [line for line in _directive_lines(drop_in) if line.startswith(("StandardOutput", "StandardError"))]
        assert overrides == [], f"{drop_in.name} reroutes the scheduler's output: {overrides}"
    assert scheduler_no_progress.CIRCUIT_OPEN_LOG_TOKEN == NO_PROGRESS_TOKEN


def test_n2_the_manual_circuit_check_greps_the_units_stderr_file(tmp_path: Path) -> None:
    _run_no_progress_check("circuit_grep_reads_stderr", tmp_path)


def test_n3_no_journal_grep_for_the_token_and_no_system_journal_query(tmp_path: Path) -> None:
    _run_no_progress_check("no_journal_grep", tmp_path)


@pytest.mark.parametrize("check", ["verdict_4_names_stderr", "verdict_4_mtime_before_tail", "verdict_7_names_stdout"])
def test_n4_the_verdict_4_and_7_disposals_name_the_units_files(check: str, tmp_path: Path) -> None:
    _run_no_progress_check(check, tmp_path)


@pytest.mark.parametrize("check", ["snapshot_text", *(f"snapshot_run_{case}" for case in SNAPSHOT_CASES)])
def test_n5_an_empty_snapshot_cannot_print_protected_unchanged(check: str, tmp_path: Path) -> None:
    """The text pin and the shell semantics: run under bash against temp snapshots, never /tmp/sched-*."""

    _run_no_progress_check(check, tmp_path)


def test_n6_the_runbook_links_the_token_location_receipt(tmp_path: Path) -> None:
    _run_no_progress_check("receipt_link", tmp_path)


# Each mutant: (which file, regex, replacement, the checks it must turn red).
# D8 and D9 go beyond the brief's table: no other mutant reaches the stdout half of n4
# or the `--user` half of n3 (D1 trips n3's pipe assertion first).  D10 is the review's
# mtime-before-tail binding of the verdict 4 disposal.
NO_PROGRESS_MUTANTS: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    "D1_section_6_1_back_to_the_journal_grep": (
        "runbook",
        # From the `ERR=` line through the grep line, whatever sits between them inside the block.
        r'^ERR=.*\n(?:(?!```).*\n)*?^grep SCHEDULER_NO_PROGRESS_CIRCUIT_OPEN "\$ERR" \| tail -n 3$',
        'journalctl -u nhms-compute-scheduler.service --since "-24h" \\\n  | grep SCHEDULER_NO_PROGRESS_CIRCUIT_OPEN',
        ("circuit_grep_reads_stderr", "no_journal_grep"),
    ),
    "D2_err_assigned_another_path": (
        "runbook",
        # The `ERR=` of §6.1: the one its block later greps the token with.
        r"^ERR=\S+$(?=(?:\n(?!```).*)*?\ngrep SCHEDULER_NO_PROGRESS_CIRCUIT_OPEN )",
        "ERR=/scratch/frd_muziyao/nhms-prod/workspace/scheduler/logs/nhms-compute-scheduler.log",
        ("circuit_grep_reads_stderr",),
    ),
    "D3_unit_stderr_file_renamed": (
        "unit",
        r"nhms-compute-scheduler\.err$",
        "nhms-compute-scheduler.stderr",
        ("circuit_grep_reads_stderr", "verdict_4_names_stderr", "verdict_4_mtime_before_tail"),
    ),
    "D4_unit_stderr_back_to_the_journal": (
        "unit",
        r"^StandardError=append:\S+$",
        "StandardError=journal",
        ("unit_routing",),
    ),
    "D5_snapshot_guard_removed": (
        "runbook",
        r"^test -s /tmp/sched-before\.txt && test -s /tmp/sched-after\.txt &&\n  diff",
        "diff",
        ("snapshot_text", "snapshot_run_both_empty"),
    ),
    "D6_verdict_4_disposal_back_to_journalctl_only": (
        "runbook",
        # Everything from the disposal's start up to the stable `resources` sentence that follows it.
        r"处置（计算控制主机）：`journalctl --user -u nhms-compute-scheduler\.service -n 20`"
        r"[\s\S]*?(?=`resources` 一类)",
        "处置（计算控制主机）：`journalctl --user -u nhms-compute-scheduler.service -n 200` 找上一趟的\n失败原因；",
        ("verdict_4_names_stderr", "verdict_4_mtime_before_tail"),
    ),
    "D7_receipt_link_target_renamed": (
        "runbook",
        r"\]\(\.\./receipts/2026-11-29-issue-3443-no-progress-token-location\.md\)",
        "](../receipts/2026-11-29-issue-3443-no-progress-token.md)",
        ("receipt_link",),
    ),
    "D8_verdict_7_disposal_back_to_journalctl_only": (
        "runbook",
        # The disposal to the end of its paragraph.
        r"处置（计算控制主机）：`journalctl --user -u nhms-compute-scheduler\.service --since -6h`.*(?:\n.+)*",
        "处置（计算控制主机）：`journalctl --user -u nhms-compute-scheduler.service --since -6h`，找为什么\n"
        "每趟都提前 return（多半是 preflight 或 lock）。",
        ("verdict_7_names_stdout",),
    ),
    "D9_verdict_4_journal_query_without_user": (
        "runbook",
        r"`journalctl --user -u nhms-compute-scheduler\.service -n 20`",
        "`journalctl -u nhms-compute-scheduler.service -n 20`",
        ("no_journal_grep",),
    ),
    "D10_verdict_4_mtime_read_removed": (
        "runbook",
        # The `ls` line directly before the verdict 4 block's tail (§6.1's precedes a grep).
        r"^TZ=UTC ls .*\n(?=tail )",
        "",
        ("verdict_4_mtime_before_tail",),
    ),
}


def _apply_no_progress_mutant(mutant: str, text: str, unit_text: str) -> tuple[str, str]:
    target, pattern, replacement, _red = NO_PROGRESS_MUTANTS[mutant]
    source = text if target == "runbook" else unit_text
    mutated, count = re.subn(pattern, lambda _match: replacement, source, flags=re.MULTILINE)
    assert count == 1 and mutated != source, f"mutant {mutant} no longer applies to the {target} ({count} matches)"
    return (mutated, unit_text) if target == "runbook" else (text, mutated)


@pytest.mark.parametrize("mutant", sorted(NO_PROGRESS_MUTANTS))
def test_n7_each_mutant_turns_its_checks_red(mutant: str, tmp_path: Path) -> None:
    """Red proof on in-memory copies: the tracked runbook and unit are never written."""

    text, unit_text = _apply_no_progress_mutant(mutant, RUNBOOK.read_text(), SCHEDULER_UNIT.read_text())
    for check in NO_PROGRESS_MUTANTS[mutant][3]:
        match = "is no longer append:" if check == "unit_routing" else None
        with pytest.raises(AssertionError, match=match):
            NO_PROGRESS_CHECKS[check](text, unit_text, tmp_path / check)


# ---------------------------------------------------------------------------
# Issue #3480 -- the zone token, asserted under a pinned host zone
# ---------------------------------------------------------------------------

#: The host zones every z-case runs under: east of UTC, west of UTC (with DST),
#: and the compute control host's own `Etc/UTC`.
HOST_ZONES = ("Asia/Shanghai", "America/New_York", "UTC")


@contextmanager
def _host_zone(name: str) -> Iterator[None]:
    """Pin the process's local zone, so the assertion does not depend on the
    zone the test host happens to be in.  Restored even when the body raises."""

    previous = os.environ.get("TZ")
    os.environ["TZ"] = name
    time.tzset()
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous
        time.tzset()


def _utc_systemd_timestamp(moment: datetime) -> str:
    """Render an instant the way ``systemctl show`` prints it on the compute
    control host (``Etc/UTC``): a literal ``UTC`` token, whatever the test host's zone."""

    return moment.astimezone(UTC).strftime("%a %Y-%m-%d %H:%M:%S UTC")


@pytest.mark.parametrize("host_zone", HOST_ZONES)
@pytest.mark.parametrize("token", ["UTC", "GMT", "Z"])
def test_z1_a_utc_token_is_read_as_utc_on_any_host(host_zone: str, token: str) -> None:
    with _host_zone(host_zone):
        parsed = probe.parse_systemd_timestamp(f"Fri 2026-11-27 06:11:18 {token}")

    assert parsed == datetime(2026, 11, 27, 6, 11, 18, tzinfo=UTC)


def test_z2_a_non_utc_token_is_read_as_the_pinned_hosts_zone() -> None:
    """`CST` is what systemd printed on the retired node-22 host (Asia/Shanghai).

    Any token outside the UTC set is ignored by name and the wall time is read
    in the local zone.  Both instants are hardcoded, not derived from the test
    host.
    """

    string = "Fri 2026-08-28 00:11:18 CST"

    with _host_zone("Asia/Shanghai"):
        shanghai = probe.parse_systemd_timestamp(string)
    with _host_zone("America/New_York"):
        new_york = probe.parse_systemd_timestamp(string)

    assert shanghai == datetime(2026, 8, 27, 16, 11, 18, tzinfo=UTC)
    assert new_york == datetime(2026, 8, 28, 4, 11, 18, tzinfo=UTC)


def _run_under_each_host_zone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, last_trigger_minutes_ago: int
) -> dict[str, tuple[int, dict]]:
    """The probe end to end, once per host zone, on a `UTC`-rendered last trigger.

    Each run gets its own directory so no receipt or fake from one zone is read
    by the next.  Returns `{zone: (exit status, receipt)}`.
    """

    results: dict[str, tuple[int, dict]] = {}
    for index, zone in enumerate(HOST_ZONES):
        run_dir = tmp_path / f"zone-{index}"
        run_dir.mkdir()
        root = _evidence_root(run_dir)
        _healthy_passes(root)
        _write_tracker(root, [])
        with _host_zone(zone):
            status, receipts, _log = _run(
                run_dir,
                monkeypatch,
                evidence_root=root,
                timer_properties=_timer_properties(
                    last_trigger=_utc_systemd_timestamp(
                        NOW - timedelta(minutes=last_trigger_minutes_ago)
                    )
                ),
            )
        results[zone] = (status, _receipt(receipts))
    return results


def _graded(results: dict[str, tuple[int, dict]]) -> dict[str, tuple[int, str, float | None]]:
    """`{zone: (exit status, verdict, last trigger age)}`, compared in one go so a
    red run shows every zone's misread, not only the first assertion's."""

    return {
        zone: (status, receipt["verdict"], receipt["timer"]["last_trigger_age_minutes"])
        for zone, (status, receipt) in results.items()
    }


def test_z3_a_utc_rendered_recent_trigger_is_ok_under_every_host_zone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The v12 healthy geometry with the trigger two minutes old, printed as `... UTC`.

    The age is pinned as well as the verdict.  A host west of UTC that read the
    wall time locally would put the trigger in the future: under
    `America/New_York` 238 minutes ahead, which since #3484 is `probe_failed`
    (the a-series).  Under `Asia/Shanghai` the misread puts it in the past,
    ages the trigger by eight hours and the verdict leaves `ok`.
    """

    results = _run_under_each_host_zone(tmp_path, monkeypatch, last_trigger_minutes_ago=2)

    assert {zone: receipt["timer"]["last_trigger"] for zone, (_s, receipt) in results.items()} == {
        zone: "Wed 2026-09-23 11:58:00 UTC" for zone in HOST_ZONES
    }
    assert _graded(results) == {zone: (0, "ok", 2.0) for zone in HOST_ZONES}


def test_z4_a_utc_rendered_overdue_trigger_is_not_triggering_under_every_host_zone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The v5 geometry, printed as `... UTC`: the trigger is 400 minutes old (bound 360).

    The verdict-level pin for a host west of UTC: a local reading under
    `America/New_York` (EDT on this date, four hours) makes it 160 minutes old
    and grades the dead lane `ok`.
    """

    results = _run_under_each_host_zone(tmp_path, monkeypatch, last_trigger_minutes_ago=400)

    assert _graded(results) == {zone: (1, "scheduler_not_triggering", 400.0) for zone in HOST_ZONES}


# ---------------------------------------------------------------------------
# Issue #3484 -- an instant ahead of the probe's clock is untrustworthy evidence
# ---------------------------------------------------------------------------


def _ahead_error(label: str, instant: str, minutes: float) -> str:
    """The evidence-error row, written out literally so the test is not the probe's echo."""

    return f"{label} {instant} is {minutes} minutes after now, beyond the 5-minute tolerance"


def _future_pass(root: Path, minutes_ahead: int) -> str:
    """A healthy submitting pass whose recorded ``started_at`` is ``minutes_ahead`` after ``NOW``."""

    name = _pass_name(0, "aaaaaaaaaaaa")
    _write_pass(
        root,
        name,
        _pass_payload(started_at=NOW + timedelta(minutes=minutes_ahead), status="submitted", submitted=2),
    )
    return name


def test_a1_the_issue_geometry_a_zone_misread_trigger_238_minutes_ahead_is_probe_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The measurement of #3484, reproduced without touching the parser.

    A healthy trigger two minutes before ``NOW`` (11:58 UTC) printed with the
    UTC wall time but a non-UTC token, read on a host in ``America/New_York``
    (EDT on this date): the parser takes the wall time as local, 11:58 EDT =
    15:58 UTC, 238 minutes ahead.  Before #3484 the receipt carried -238.0 and
    the verdict stayed ``ok``, exit 0.
    """

    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(root, [])
    misread = _utc_systemd_timestamp(NOW - timedelta(minutes=2)).replace(" UTC", " EDT")
    assert misread == "Wed 2026-09-23 11:58:00 EDT"

    with _host_zone("America/New_York"):
        status, receipts, _log = _run(
            tmp_path,
            monkeypatch,
            evidence_root=root,
            timer_properties=_timer_properties(last_trigger=misread),
        )
    receipt = _receipt(receipts)

    assert (status, receipt["verdict"], receipt["exit_code"]) == (1, "probe_failed", 1)
    assert receipt["timer"]["last_trigger"] == misread
    assert receipt["timer"]["last_trigger_age_minutes"] == -238.0
    assert receipt["timer"]["future_tolerance_minutes"] == 5
    assert receipt["errors"] == [
        "timer: " + _ahead_error("LastTriggerUSec", "2026-09-23T15:58:00Z", 238.0)
    ]


def test_a1b_a_trigger_238_minutes_ahead_is_probe_failed_on_any_host_zone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same scenario with the instant built directly, not through a zone misread."""

    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(root, [])

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        timer_properties=_timer_properties(last_trigger=_systemd_timestamp(NOW + timedelta(minutes=238))),
    )
    receipt = _receipt(receipts)

    assert (status, receipt["verdict"]) == (1, "probe_failed")
    assert receipt["timer"]["last_trigger_age_minutes"] == -238.0
    assert receipt["errors"] == [
        "timer: " + _ahead_error("LastTriggerUSec", "2026-09-23T15:58:00Z", 238.0)
    ]


def test_a2_a_trigger_ahead_is_probe_failed_while_a_pass_is_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verdicts 5 and 7 are gated on the service not running; this check is not."""

    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(root, [])

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        service_properties=_in_flight_service_properties(),
        timer_properties=_timer_properties(last_trigger=_systemd_timestamp(NOW + timedelta(minutes=30))),
    )
    receipt = _receipt(receipts)

    assert receipt["service"]["running"] is True
    assert (status, receipt["verdict"]) == (1, "probe_failed")
    assert receipt["errors"] == [
        "timer: " + _ahead_error("LastTriggerUSec", "2026-09-23T12:30:00Z", 30.0)
    ]


@pytest.mark.parametrize("running", [False, True], ids=["idle", "running"])
def test_a3_a_newest_pass_whose_started_at_is_ahead_is_probe_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, running: bool
) -> None:
    """Units healthy, the newest artifact records a ``started_at`` six (idle) or
    thirty (running) minutes after ``NOW``."""

    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(root, [])
    minutes_ahead = 30 if running else 6
    name = _future_pass(root, minutes_ahead)

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        service_properties=_in_flight_service_properties() if running else _service_properties(),
    )
    receipt = _receipt(receipts)

    assert receipt["service"]["running"] is running
    assert (status, receipt["verdict"]) == (1, "probe_failed")
    assert receipt["evidence"]["newest_started_at"] == f"2026-09-23T12:{minutes_ahead:02d}:00Z"
    assert receipt["evidence"]["newest_pass_age_minutes"] == -float(minutes_ahead)
    assert receipt["evidence"]["future_tolerance_minutes"] == 5
    assert receipt["errors"] == [
        "pass evidence: "
        + _ahead_error(f"{name} started_at", f"2026-09-23T12:{minutes_ahead:02d}:00Z", float(minutes_ahead))
    ]


@pytest.mark.parametrize("minutes_ahead", [4, 5], ids=["inside", "exactly_at"])
@pytest.mark.parametrize("instant", ["trigger", "pass"])
def test_a4_an_instant_ahead_by_the_tolerance_or_less_is_graded_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, instant: str, minutes_ahead: int
) -> None:
    """Every other signal healthy: ``ok``, exit 0, the negative age in the receipt."""

    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(root, [])
    timer_properties = None
    if instant == "trigger":
        timer_properties = _timer_properties(
            last_trigger=_systemd_timestamp(NOW + timedelta(minutes=minutes_ahead))
        )
    else:
        _future_pass(root, minutes_ahead)

    status, receipts, _log = _run(
        tmp_path, monkeypatch, evidence_root=root, timer_properties=timer_properties
    )
    receipt = _receipt(receipts)

    assert (status, receipt["verdict"], receipt["errors"]) == (0, "ok", [])
    age = (
        receipt["timer"]["last_trigger_age_minutes"]
        if instant == "trigger"
        else receipt["evidence"]["newest_pass_age_minutes"]
    )
    assert age == -float(minutes_ahead)


def test_a5_the_tolerance_is_a_five_minute_constant_with_no_env_seam() -> None:
    assert probe.FUTURE_INSTANT_TOLERANCE_MINUTES == 5
    env_values = [value for name, value in vars(probe).items() if name.startswith("ENV_")]
    assert not [value for value in env_values if "TOLERANCE" in value or "FUTURE" in value]


# ---------------------------------------------------------------------------
# #3574 -- the two work-stalled verdicts name the stuck cycles on stderr
# ---------------------------------------------------------------------------

STUCK = "node22-scheduler-stall-health: stuck"
GUARD_REASON = "blocked:permanent_failure_guard"
STUCK_VERDICTS = ("submission_stalled", "no_progress_circuit_open")

#: The candidate form exactly as the proposal spells it (rule 3, ASCII digits
#: per rule 5) -- the oracle the probe's hand parser is checked against.
CANDIDATE_FORM = re.compile(
    r"^([^:]+):([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):[0-9]{2}:[0-9]{2}(Z|\+00:00):([^:]+)(:|$)"
)


def _stuck_config(tmp_path: Path, **env: str) -> probe.Config:
    root = _evidence_root(tmp_path)
    return probe.load_config(
        {
            **BASE_CONFIG,
            probe.ENV_EVIDENCE_ROOT: str(root),
            probe.ENV_RECEIPT_ROOT: str(tmp_path / "stall-receipts"),
            **env,
        }
    )


def _stuck_entry(
    subject_id: str, passes: int, reason: str = GUARD_REASON, kind: str = "candidate"
) -> probe.TrackerEntry:
    return probe.TrackerEntry(subject_kind=kind, subject_id=subject_id, reason=reason, consecutive_passes=passes)


def _frontier_records(*keys: str) -> list[probe.PassRecord]:
    return [
        probe.PassRecord(
            name="scheduler_2026092312_000000000000.json",
            started_at=NOW - timedelta(minutes=5),
            status="planned",
            shape=probe.SHAPE_BLOCKED,
            submitted_count=0,
            blocked_candidate_count=1,
            cycle_keys=frozenset(keys),
        )
    ]


def _stuck_lines(
    tmp_path: Path,
    entries: list[probe.TrackerEntry],
    *,
    verdict: str = "no_progress_circuit_open",
    frontier: tuple[str, ...] = (),
    **env: str,
) -> list[str]:
    return probe.stuck_cycle_lines(
        verdict=verdict,
        config=_stuck_config(tmp_path, **env),
        tracker_entries=entries,
        records=_frontier_records(*frontier),
    )


def _scheduler_built_subject(source: str, model_id: str) -> str:
    """The tracker subject id of a candidate the scheduler's own code built (as i8b)."""

    from services.orchestrator import scheduler, scheduler_no_progress
    from workers.data_adapters.base import CycleDiscovery

    candidate = scheduler._candidate_for(
        discovery=CycleDiscovery(
            cycle_id=f"{source.lower()}_2026092500",
            source_id=source,
            cycle_time=FREEZE_CYCLE,
            cycle_hour=0,
            available=True,
            status="discovered",
        ),
        model=scheduler.RegisteredSchedulerModel(
            model_id=model_id,
            basin_id="basins_qhh",
            basin_version_id="basins_qhh_v1",
            river_network_version_id="basins_qhh_rivnet_v1",
            segment_count=1,
            output_segment_count=1,
            model_package_uri=f"s3://nhms/models/{model_id}/package/",
            shud_code_version="2.0",
            resource_profile={},
            resource_profile_summary={},
            display_capabilities={},
        ),
        horizon={},
    )
    row = {**candidate.to_dict(), "status": "blocked", "reason": GUARD_REASON.removeprefix("blocked:")}
    (observation,) = scheduler_no_progress.candidate_observations({"blocked_candidates": [row]}).observations
    return observation.subject_id


@pytest.mark.parametrize(
    "subject_id",
    [
        "gfs:2026-09-25T00:00:00Z:basins_qhh_shud:forecast_gfs_deterministic",
        "IFS:2026-09-25T12:00:00+00:00:basins_qhh_shud:canonical_readiness",
        "GFS:2026-09-25T06:30:59Z:Model_A",
        "gfs:2026-09-25T00:00:00Z:m:",
        "gfs:2026-09-25T00:00:00Z:m\nx:s",
        "gfs:2026-09-25T00:00:00Z:",
        "gfs:2026-09-25T00:00:00Z",
        ":2026-09-25T00:00:00Z:m:s",
        "gfs:2026-09-25T00:00:00+01:00:m:s",
        "gfs:2026-09-25T00:00:00z:m:s",
        "gfs:2026-09-25 00:00:00Z:m:s",
        "gfs:2026-09-25T00:00Z:m:s",
        "gfs:2026-09-25T00:00:00.000Z:m:s",
        "gfs:٢026-09-25T00:00:00Z:m:s",
        "a:b:2026-09-25T00:00:00Z:m",
        "job_cycle_ifs_2026091100_convert_cohort_58980881757c_forecast",
        "gfs:2026-09-23T00:00:00+00:00",
        "",
    ],
)
def test_sc0_the_candidate_parse_is_the_proposals_pattern(subject_id: str) -> None:
    match = CANDIDATE_FORM.match(subject_id)
    expected = (
        None
        if match is None
        else (f"{match.group(1).lower()}_{''.join(match.group(2, 3, 4, 5))}", match.group(7))
    )

    assert probe.candidate_cycle_key_and_model(subject_id) == expected


def test_sc0b_the_candidate_parse_is_not_the_frontier_bypass() -> None:
    """#3596: ``subject_on_frontier`` stays job-form only; the new parser is not called there."""

    source = PROBE_SOURCE.read_text()
    tree = ast.parse(source)
    (function,) = [
        node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "subject_on_frontier"
    ]
    called = {
        node.func.id for node in ast.walk(function) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "candidate_cycle_key_and_model" not in called
    assert probe.subject_on_frontier(FRONTIER_GFS_CANDIDATE_SUBJECT, frozenset({"gfs_2026092500"})) is False


def test_sc1_candidates_of_one_cycle_and_reason_are_one_line(tmp_path: Path) -> None:
    built = _scheduler_built_subject("gfs", "basins_qhh_shud")
    assert built == "gfs:2026-09-25T00:00:00Z:basins_qhh_shud:forecast_gfs_deterministic"
    entries = [
        _stuck_entry(built, 4),
        _stuck_entry("gfs:2026-09-25T00:00:00Z:basins_zz_shud:forecast_gfs_deterministic", 3),
        _stuck_entry("gfs:2026-09-25T00:00:00Z:basins_aa_shud:canonical_readiness", 6),
        _stuck_entry("gfs:2026-09-25T00:00:00Z:basins_aa_shud:forecast_gfs_deterministic", 5),
        _stuck_entry("gfs:2026-09-25T00:00:00+00:00:basins_mm_shud:forecast_gfs_deterministic", 3),
    ]

    assert _stuck_lines(tmp_path, entries) == [
        f"{STUCK} cycle=gfs_2026092500 reason=blocked:permanent_failure_guard subjects=5 passes=3..6 "
        "e.g. basins_aa_shud, basins_mm_shud, basins_qhh_shud"
    ]


def test_sc1b_an_ifs_candidate_names_the_lower_cased_source_and_equal_passes_print_as_a_range(
    tmp_path: Path,
) -> None:
    built = _scheduler_built_subject("IFS", "basins_qhh_shud")
    assert built == "IFS:2026-09-25T00:00:00Z:basins_qhh_shud:forecast_ifs_deterministic"

    assert _stuck_lines(tmp_path, [_stuck_entry(built, 3, reason="blocked:missing_forcing_package_uri")]) == [
        f"{STUCK} cycle=ifs_2026092500 reason=blocked:missing_forcing_package_uri subjects=1 passes=3..3 "
        "e.g. basins_qhh_shud"
    ]


def test_sc1c_132_candidates_of_one_cycle_are_still_one_line(tmp_path: Path) -> None:
    entries = [
        _stuck_entry(f"gfs:2026-09-25T00:00:00Z:basins_{index:03d}_shud:forecast_gfs_deterministic", 20)
        for index in reversed(range(132))
    ]

    assert _stuck_lines(tmp_path, entries) == [
        f"{STUCK} cycle=gfs_2026092500 reason=blocked:permanent_failure_guard subjects=132 passes=20..20 "
        "e.g. basins_000_shud, basins_001_shud, basins_002_shud"
    ]


def test_sc1d_the_earlier_cycle_comes_first_whatever_the_source_name(tmp_path: Path) -> None:
    entries = [
        _stuck_entry("IFS:2026-09-25T00:00:00Z:m3:s", 3),
        _stuck_entry("gfs:2026-09-25T00:00:00Z:m2:s", 3),
        _stuck_entry("ifs:2026-09-24T12:00:00Z:m1:s", 3),
    ]

    assert _stuck_lines(tmp_path, entries) == [
        f"{STUCK} cycle=ifs_2026092412 reason=blocked:permanent_failure_guard subjects=1 passes=3..3 e.g. m1",
        f"{STUCK} cycle=gfs_2026092500 reason=blocked:permanent_failure_guard subjects=1 passes=3..3 e.g. m2",
        f"{STUCK} cycle=ifs_2026092500 reason=blocked:permanent_failure_guard subjects=1 passes=3..3 e.g. m3",
    ]


def test_sc1e_two_reasons_in_one_cycle_are_two_lines_ordered_by_reason(tmp_path: Path) -> None:
    entries = [
        _stuck_entry("gfs:2026-09-25T00:00:00Z:m1:s", 4, reason="blocked:predecessor_pending"),
        _stuck_entry("gfs:2026-09-25T00:00:00Z:m2:s", 3, reason="blocked:missing_forcing_package_uri"),
    ]

    assert _stuck_lines(tmp_path, entries) == [
        f"{STUCK} cycle=gfs_2026092500 reason=blocked:missing_forcing_package_uri subjects=1 passes=3..3 e.g. m2",
        f"{STUCK} cycle=gfs_2026092500 reason=blocked:predecessor_pending subjects=1 passes=4..4 e.g. m1",
    ]


def test_sc1f_a_job_subject_is_named_by_its_id_and_an_unparsed_id_is_listed_last(tmp_path: Path) -> None:
    """The form, not ``subject_kind``, decides; the job form takes the first ``<name>_<10 digits>``."""

    entries = [
        _stuck_entry("orphan-subject", 3, reason="blocked:a"),
        _stuck_entry("job_cycle_ifs_2026091100_convert_cohort_58980881757c_forecast", 3, "reconcile:failed", "job"),
        _stuck_entry("job_cycle_GFS_2026091212_x_ifs_2026091100", 5, "reconcile:failed", "job"),
        _stuck_entry("gfs:2026-09-12T12:00:00Z:basins_qhh_shud:s", 4, "reconcile:failed", "job"),
        _stuck_entry("job_x_20260911001_y", 3, "reconcile:failed", "job"),
        _stuck_entry("job__2026091100", 3, "reconcile:failed", "job"),
        # Rule 5: ASCII digits only; ten Arabic-Indic digits are not a cycle.
        _stuck_entry(
            "job_x_\u0662\u0660\u0662\u0666\u0660\u0669\u0661\u0661\u0660\u0660", 3, "reconcile:failed", "job"
        ),
    ]

    assert _stuck_lines(tmp_path, entries) == [
        f"{STUCK} cycle=ifs_2026091100 reason=reconcile:failed subjects=1 passes=3..3 "
        "e.g. job_cycle_ifs_2026091100_convert_cohort_58980881757c_forecast",
        f"{STUCK} cycle=gfs_2026091212 reason=reconcile:failed subjects=2 passes=4..5 "
        "e.g. basins_qhh_shud, job_cycle_GFS_2026091212_x_ifs_2026091100",
        f"{STUCK} cycle=unknown reason=blocked:a subjects=1 passes=3..3 e.g. orphan-subject",
        f"{STUCK} cycle=unknown reason=reconcile:failed subjects=3 passes=3..3 "
        "e.g. job__2026091100, job_x_20260911001_y, job_x_??????????",
    ]


def test_sc2_seven_groups_are_six_lines_and_a_not_listed_line(tmp_path: Path) -> None:
    entries = [_stuck_entry(f"gfs:2026-09-24T{hour:02d}:00:00Z:m{hour}:s", 3) for hour in range(6, -1, -1)]
    entries.append(_stuck_entry("gfs:2026-09-24T06:00:00Z:m9:s", 3))

    assert _stuck_lines(tmp_path, entries) == [
        *(
            f"{STUCK} cycle=gfs_20260924{hour:02d} reason=blocked:permanent_failure_guard subjects=1 "
            f"passes=3..3 e.g. m{hour}"
            for hour in range(6)
        ),
        f"{STUCK} not listed: groups=1 subjects=2",
    ]


def test_sc2b_a_tracker_with_500_groups_adds_seven_lines(tmp_path: Path) -> None:
    entries = [_stuck_entry(f"src{index:03d}_2026092500_job", 3, kind="job") for index in range(500)]

    lines = _stuck_lines(tmp_path, entries)

    assert len(lines) == 7
    assert lines[0] == (
        f"{STUCK} cycle=src000_2026092500 reason=blocked:permanent_failure_guard subjects=1 passes=3..3 "
        "e.g. src000_2026092500_job"
    )
    assert lines[-1] == f"{STUCK} not listed: groups=494 subjects=494"
    assert all(len(line) <= 256 for line in lines)


def test_sc2c_an_example_token_a_reason_and_a_cycle_are_cut_to_64(tmp_path: Path) -> None:
    long_reason = "blocked:" + "r" * 70
    entries = [_stuck_entry("gfs:2026-09-25T00:00:00Z:" + "m" * 70 + ":s", 3, reason=long_reason)]
    job_id = "job_cycle_gfs_2026092500_" + "x" * 60

    assert _stuck_lines(tmp_path, entries) == [
        f"{STUCK} cycle=gfs_2026092500 reason=blocked:{'r' * 56} subjects=1 passes=3..3 e.g. {'m' * 64}"
    ]
    assert _stuck_lines(tmp_path, [_stuck_entry(job_id, 3, "reconcile:failed", "job")]) == [
        f"{STUCK} cycle=gfs_2026092500 reason=reconcile:failed subjects=1 passes=3..3 e.g. {job_id[:64]}"
    ]
    assert _stuck_lines(tmp_path, [_stuck_entry("S" * 60 + ":2026-09-25T00:00:00Z:m:s", 3)]) == [
        f"{STUCK} cycle={'s' * 60}_202 reason=blocked:permanent_failure_guard subjects=1 passes=3..3 e.g. m"
    ]


def test_sc2d_examples_are_appended_whole_within_256_characters(tmp_path: Path) -> None:
    reason = "reconcile:" + "x" * 50
    ids = [f"job_cycle_gfs_2026092500_convert_cohort_{letter * 12}_forecast" for letter in "cab"]
    assert len(reason) == 60
    assert all(len(subject) == 61 for subject in ids)
    first = "job_cycle_gfs_2026092500_convert_cohort_aaaaaaaaaaaa_forecast"

    lines = _stuck_lines(tmp_path, [_stuck_entry(subject, 3, reason, "job") for subject in ids])

    assert lines == [f"{STUCK} cycle=gfs_2026092500 reason={reason} subjects=3 passes=3..3 e.g. {first}"]
    assert len(lines[0]) == 215
    assert "bbbb" not in lines[0] and "cccc" not in lines[0]


def test_sc2e_no_example_fits_and_the_line_ends_at_the_passes_range(tmp_path: Path) -> None:
    subject = "S" * 60 + ":2026-09-25T00:00:00Z:" + "m" * 64 + ":s"
    reason = "blocked:" + "r" * 56

    assert _stuck_lines(tmp_path, [_stuck_entry(subject, 3, reason)]) == [
        f"{STUCK} cycle={'s' * 60}_202 reason={reason} subjects=1 passes=3..3"
    ]


def test_sc2f_a_line_longer_than_256_without_examples_is_cut_at_256(tmp_path: Path) -> None:
    passes = 10**200
    whole = (
        f"{STUCK} cycle=gfs_2026092500 reason=blocked:permanent_failure_guard subjects=1 passes={passes}..{passes}"
    )

    lines = _stuck_lines(tmp_path, [_stuck_entry("gfs:2026-09-25T00:00:00Z:m:s", passes)])

    assert lines == [whole[:256]]
    assert len(lines[0]) == 256


def test_sc2g_reasons_that_print_alike_are_one_group(tmp_path: Path) -> None:
    entries = [
        _stuck_entry("gfs:2026-09-25T00:00:00Z:m1:s", 3, reason="blocked:é"),
        _stuck_entry("gfs:2026-09-25T00:00:00Z:m2:s", 4, reason="blocked:ü"),
    ]

    assert _stuck_lines(tmp_path, entries) == [
        f"{STUCK} cycle=gfs_2026092500 reason=blocked:? subjects=2 passes=3..4 e.g. m1, m2"
    ]


def test_sc3_a_subject_id_or_reason_cannot_add_a_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hostile = "\n\r\t \x1bé\u0085 "
    reason = f"blocked:{hostile}"
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _write_tracker(
        root,
        [
            _tracker_entry(
                reason=reason, consecutive_passes=3, subject_id=f"x{hostile}node22-scheduler-stall-health: verdict=ok"
            ),
            _tracker_entry(
                reason=reason, consecutive_passes=3, subject_id=f"gfs:2026-09-25T00:00:00Z:m{hostile}verdict=ok:s"
            ),
        ],
    )

    status, _receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    lines = capsys.readouterr().err.splitlines()

    assert status == 1
    assert lines == [
        f"{STUCK} cycle=gfs_2026092500 reason=blocked:???????? subjects=1 passes=3..3 e.g. m????????verdict=ok",
        f"{STUCK} cycle=unknown reason=blocked:???????? subjects=1 passes=3..3 "
        "e.g. x????????node22-scheduler-stall-health:?verdict=ok",
        "node22-scheduler-stall-health: verdict=no_progress_circuit_open exit_code=1 "
        f"timer={probe.DEFAULT_TIMER_UNIT} service={probe.DEFAULT_SERVICE_UNIT} "
        "runbook=docs/runbooks/production-ops/stuck-detection.md#stall-no-progress-circuit-open",
    ]
    assert [line for line in lines[:-1] if line.startswith("node22-scheduler-stall-health: verdict=")] == []


def test_sc4_the_circuit_lists_exactly_the_entries_at_its_threshold(tmp_path: Path) -> None:
    entries = [
        _stuck_entry("gfs:2026-09-25T00:00:00Z:at_threshold:s", 3),
        _stuck_entry("gfs:2026-09-25T00:00:00Z:one_below:s", 2),
        _stuck_entry(OLD_GFS_SUBJECT, 5, SUPPRESSED_REASON, "job"),
        _stuck_entry(FRONTIER_GFS_SUBJECT, 5, SUPPRESSED_REASON, "job"),
    ]

    assert _stuck_lines(tmp_path, entries, frontier=("gfs_2026092500",)) == [
        f"{STUCK} cycle=gfs_2026092500 reason=ambiguous_fallback_match:comment_accounting_unproven subjects=1 "
        f"passes=5..5 e.g. {FRONTIER_GFS_SUBJECT}",
        f"{STUCK} cycle=gfs_2026092500 reason=blocked:permanent_failure_guard subjects=1 passes=3..3 e.g. at_threshold",
    ]


def test_sc4b_a_stalled_submission_lists_entries_from_one_pass_on(tmp_path: Path) -> None:
    entries = [
        _stuck_entry("gfs:2026-09-25T00:00:00Z:one_pass:s", 1),
        _stuck_entry("gfs:2026-09-25T00:00:00Z:two_passes:s", 2),
        _stuck_entry(OLD_GFS_SUBJECT, 5, SUPPRESSED_REASON, "job"),
        _stuck_entry(FRONTIER_GFS_SUBJECT, 1, SUPPRESSED_REASON, "job"),
        # #3596: a suppressed candidate entry is never bypassed, even of a frontier cycle.
        _stuck_entry(FRONTIER_GFS_CANDIDATE_SUBJECT, 4, SUPPRESSED_REASON),
    ]

    assert _stuck_lines(tmp_path, entries, verdict="submission_stalled", frontier=("gfs_2026092500",)) == [
        f"{STUCK} cycle=gfs_2026092500 reason=ambiguous_fallback_match:comment_accounting_unproven subjects=1 "
        f"passes=1..1 e.g. {FRONTIER_GFS_SUBJECT}",
        f"{STUCK} cycle=gfs_2026092500 reason=blocked:permanent_failure_guard subjects=2 passes=1..2 "
        "e.g. one_pass, two_passes",
    ]


FRONTIER_KEYS = (
    "ifs_2026092500",
    "gfs_2026092412",
    "ifs_2026092312",
    "gfs_2026092500",
    "ifs_2026092400",
    "gfs_2026092312",
    "ifs_2026092412",
    "gfs_2026092400",
)


@pytest.mark.parametrize("verdict", STUCK_VERDICTS)
@pytest.mark.parametrize(
    "entries",
    [
        [],
        [_stuck_entry(OLD_GFS_SUBJECT, 5, SUPPRESSED_REASON, "job")],
        [_stuck_entry("gfs:2026-09-25T00:00:00Z:m:s", 4, SUPPRESSED_REASON)],
    ],
    ids=["empty", "suppressed_job", "suppressed_candidate"],
)
def test_sc4c_nothing_to_name_falls_back_to_the_frontier(
    tmp_path: Path, verdict: str, entries: list[probe.TrackerEntry]
) -> None:
    assert _stuck_lines(tmp_path, entries, verdict=verdict, frontier=FRONTIER_KEYS) == [
        f"{STUCK} frontier_cycles=gfs_2026092312,gfs_2026092400,gfs_2026092412,gfs_2026092500,"
        "ifs_2026092312,ifs_2026092400,+2"
    ]
    assert _stuck_lines(tmp_path, entries, verdict=verdict, frontier=("ifs_2026092500", "gfs_2026092500")) == [
        f"{STUCK} frontier_cycles=gfs_2026092500,ifs_2026092500"
    ]
    assert _stuck_lines(tmp_path, entries, verdict=verdict) == []


def test_sc4d_the_frontier_line_keeps_whole_keys_and_its_count_within_256(tmp_path: Path) -> None:
    keys = tuple(f"{letter * width}_2026092500" for letter, width in zip("abcde", (53, 53, 24, 24, 1), strict=True))
    assert [len(key) for key in keys] == [64, 64, 35, 35, 12]

    (line,) = _stuck_lines(tmp_path, [], verdict="submission_stalled", frontier=keys)

    assert line == f"{STUCK} frontier_cycles={keys[0]},{keys[1]},{keys[2]},+2"
    assert len(line) <= 256


def test_sc4e_a_group_line_suppresses_the_frontier_line(tmp_path: Path) -> None:
    lines = _stuck_lines(
        tmp_path,
        [_stuck_entry("gfs:2026-09-25T00:00:00Z:m:s", 1)],
        verdict="submission_stalled",
        frontier=FRONTIER_KEYS,
    )

    assert lines == [
        f"{STUCK} cycle=gfs_2026092500 reason=blocked:permanent_failure_guard subjects=1 passes=1..1 e.g. m"
    ]


def _freeze_lane(tmp_path: Path, case: str) -> tuple[Path, datetime]:
    """The i1 / i2 / i3 freeze fixtures, unchanged."""

    root = _evidence_root(tmp_path)
    if case == "i2":
        _newest, now = _write_freeze(root, passes_after_progress=25)
        _write_tracker(root, _freeze_tracker(frontier_passes=25, old_passes=(2200 - 313, 2098 - 313)))
        return root, now
    _write_freeze(root, passes_after_progress=FREEZE_PASSES, on_disk=130)
    _write_tracker(root, _freeze_tracker(frontier_passes=338 if case == "i1" else None))
    return root, FREEZE_NOW


def _verdict_line(verdict: str) -> str:
    return (
        f"node22-scheduler-stall-health: verdict={verdict} exit_code=1 "
        f"timer={probe.DEFAULT_TIMER_UNIT} service={probe.DEFAULT_SERVICE_UNIT} "
        f"runbook=docs/runbooks/production-ops/stuck-detection.md#stall-{verdict.replace('_', '-')}"
    )


def _freeze_job_line(source: str, passes: int, subject: str) -> str:
    return (
        f"{STUCK} cycle={source}_2026092500 reason=ambiguous_fallback_match:comment_accounting_unproven "
        f"subjects=1 passes={passes}..{passes} e.g. {subject}"
    )


@pytest.mark.parametrize("json_flag", [False, True], ids=["plain", "json"])
@pytest.mark.parametrize(
    ("case", "verdict", "stuck"),
    [
        (
            "i1",
            "submission_stalled",
            [_freeze_job_line("gfs", 338, FRONTIER_GFS_SUBJECT), _freeze_job_line("ifs", 338, FRONTIER_IFS_SUBJECT)],
        ),
        (
            "i2",
            "no_progress_circuit_open",
            [_freeze_job_line("gfs", 25, FRONTIER_GFS_SUBJECT), _freeze_job_line("ifs", 25, FRONTIER_IFS_SUBJECT)],
        ),
        ("i3", "submission_stalled", [f"{STUCK} frontier_cycles=gfs_2026092500,ifs_2026092500"]),
    ],
)
def test_sc5_through_main_the_stuck_lines_precede_the_verdict_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
    verdict: str,
    stuck: list[str],
    json_flag: bool,
) -> None:
    root, now = _freeze_lane(tmp_path, case)

    status, receipts, _log = _run(
        tmp_path,
        monkeypatch,
        evidence_root=root,
        now=now,
        timer_properties=_timer_properties(last_trigger=_systemd_timestamp(now - timedelta(minutes=2))),
        config=SHIPPED_CONFIG,
        extra_argv=["--json"] if json_flag else None,
    )
    captured = capsys.readouterr()

    assert status == 1
    assert _verdict(receipts) == verdict
    assert captured.err.splitlines() == [*stuck, _verdict_line(verdict)]
    if json_flag:
        assert captured.out == (receipts / "latest.json").read_text()
        assert json.loads(captured.out) == _receipt(receipts)
    else:
        assert captured.out == ""


OTHER_VERDICTS = sorted(
    value for name, value in vars(probe).items() if name.startswith("VERDICT_") and value not in STUCK_VERDICTS
)


def test_sc6_the_verdict_table_has_fourteen_other_verdicts() -> None:
    assert len(OTHER_VERDICTS) == 14
    assert "ok" in OTHER_VERDICTS


@pytest.mark.parametrize("verdict", OTHER_VERDICTS)
def test_sc6b_every_other_verdict_adds_no_line(tmp_path: Path, verdict: str) -> None:
    entries = [
        _stuck_entry("gfs:2026-09-25T00:00:00Z:m:s", 3),
        _stuck_entry(FRONTIER_GFS_SUBJECT, 3, SUPPRESSED_REASON, "job"),
    ]

    for stuck_verdict in STUCK_VERDICTS:
        assert _stuck_lines(tmp_path, entries, verdict=stuck_verdict, frontier=FRONTIER_KEYS) != []
        assert _stuck_lines(tmp_path, [], verdict=stuck_verdict, frontier=FRONTIER_KEYS) != []
    assert _stuck_lines(tmp_path, entries, verdict=verdict, frontier=FRONTIER_KEYS) == []
    assert _stuck_lines(tmp_path, [], verdict=verdict, frontier=FRONTIER_KEYS) == []


def test_sc1g_groups_that_print_as_one_cycle_sort_by_their_earliest_parsed_cycle(tmp_path: Path) -> None:
    """Two long sources print the same cut cycle: one group, ordered by its earliest parsed cycle."""

    entries = [
        _stuck_entry("S" * 60 + ":2026-09-25T12:00:00Z:m1:s", 3),
        _stuck_entry("S" * 60 + ":2026-09-25T00:00:00Z:m2:s", 4),
        _stuck_entry("gfs:2026-09-25T06:00:00Z:m3:s", 3),
    ]

    assert _stuck_lines(tmp_path, entries) == [
        f"{STUCK} cycle={'s' * 60}_202 reason=blocked:permanent_failure_guard subjects=2 passes=3..4 e.g. m1, m2",
        f"{STUCK} cycle=gfs_2026092506 reason=blocked:permanent_failure_guard subjects=1 passes=3..3 e.g. m3",
    ]


SANITIZED_FRONTIER_LINE = f"{STUCK} frontier_cycles=?_2026092500,?_2026092500,g?fs_2026092500"


def test_sc4f_the_frontier_line_sanitizes_and_orders_its_keys_in_printed_form(tmp_path: Path) -> None:
    """Keys sort after the replacement (``?`` < ``g``) and two keys that print alike both print."""

    lines = _stuck_lines(
        tmp_path, [], verdict="submission_stalled", frontier=("g\nfs_2026092500", "é_2026092500", "ü_2026092500")
    )

    assert lines == [SANITIZED_FRONTIER_LINE]
    assert "\n" not in lines[0] and lines[0].isascii()


def test_sc4g_through_main_the_frontier_line_is_one_ascii_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The pass artifact's own source ids carry the newline and the non-ASCII names into the keys."""

    root = _evidence_root(tmp_path)
    rows = [_skip_row("blocked:predecessor_pending", source, FREEZE_CYCLE) for source in ("g\nfs", "é", "ü")]
    for index in range(3):
        minutes = 5 + index * 10
        payload = _pass_payload(started_at=NOW - timedelta(minutes=minutes), blocked=3)
        payload["blocked_candidates"] = rows
        _write_pass(root, _pass_name(minutes, f"{index:012x}"), payload)

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    err = capsys.readouterr().err

    assert status == 1
    assert _verdict(receipts) == "submission_stalled"
    assert err == f"{SANITIZED_FRONTIER_LINE}\n{_verdict_line('submission_stalled')}\n"
    assert err.isascii()


def test_sc2h_the_first_example_that_does_not_fit_ends_the_list(tmp_path: Path) -> None:
    """Rule 6: the second example overflows, so the third --- shorter, and it would fit --- is not tried."""

    reason = "reconcile:" + "x" * 50
    first = "job_cycle_gfs_2026092500_" + "a" * 15
    second = "job_cycle_gfs_2026092500_" + "b" * 39
    third = "job_cycle_gfs_2026092500_" + "c" * 16
    assert (len(reason), len(first), len(second), len(third)) == (60, 40, 64, 41)
    # Without examples the line is 148 characters (as in sc2d): 148 + 6 + 40 = 194 with the first,
    # 194 + 2 + 64 = 260 > 256 with the second, 194 + 2 + 41 = 237 <= 256 with the third instead.

    lines = _stuck_lines(tmp_path, [_stuck_entry(subject, 3, reason, "job") for subject in (third, second, first)])

    assert lines == [
        f"{STUCK} cycle=gfs_2026092500 reason=reconcile:{'x' * 50} subjects=3 passes=3..3 "
        f"e.g. job_cycle_gfs_2026092500_{'a' * 15}"
    ]
    assert len(lines[0]) == 194


def test_sc2i_an_empty_reason_and_an_empty_subject_id_print_as_today(tmp_path: Path) -> None:
    """The reader accepts both; pin the cosmetic form (the empty token leaves ``e.g. `` with a trailing space)."""

    root = _evidence_root(tmp_path)
    path = _write_tracker(
        root,
        [
            _tracker_entry(reason="", consecutive_passes=3, subject_id="gfs:2026-09-25T00:00:00Z:m:s"),
            _tracker_entry(reason=GUARD_REASON, consecutive_passes=3, subject_id=""),
        ],
    )
    entries, present = probe.read_tracker_entries(path)
    assert present is True

    assert _stuck_lines(tmp_path, entries) == [
        f"{STUCK} cycle=gfs_2026092500 reason= subjects=1 passes=3..3 e.g. m",
        f"{STUCK} cycle=unknown reason=blocked:permanent_failure_guard subjects=1 passes=3..3 e.g. ",
    ]


# ---------------------------------------------------------------------------
# #3606 -- an over-long integer literal is unreadable evidence, not a traceback
# ---------------------------------------------------------------------------

#: CPython's default cap on the digits of a decimal integer string (3.11+).
#: Past it ``json.loads`` raises a plain ``ValueError``, not ``JSONDecodeError``.
INT_DIGIT_LIMIT = 4300


def _with_long_integer(document: dict[str, object], digits: int) -> str:
    """``document`` serialised with one extra top-level key holding a ``digits``-digit integer."""

    assert sys.get_int_max_str_digits() == INT_DIGIT_LIMIT, "the interpreter's digit cap moved"
    text = json.dumps(document)
    assert text.endswith("}")
    return text[:-1] + f', "padding": {"1" * digits}}}'


def _long_integer_pass(root: Path, digits: int, suffix: str = "f" * 12) -> str:
    name = _pass_name(1, suffix)
    raw = _with_long_integer(_pass_payload(started_at=NOW - timedelta(minutes=1)), digits)
    assert len(raw.encode()) < probe.MAX_EVIDENCE_BYTES
    _write_pass(root, name, None, raw=raw)
    return name


def _long_integer_tracker(root: Path, digits: int) -> Path:
    document: dict[str, object] = {
        "schema_version": probe.TRACKER_SCHEMA_VERSION,
        "entries": [_tracker_entry(reason=SUPPRESSED_REASON, consecutive_passes=3)],
    }
    raw = _with_long_integer(document, digits)
    assert len(raw.encode()) < probe.MAX_TRACKER_BYTES
    return _write_tracker(root, [], raw=raw)


def test_f13_an_over_long_integer_in_a_pass_artifact_is_unreadable_evidence(tmp_path: Path) -> None:
    root = _evidence_root(tmp_path)
    name = _long_integer_pass(root, INT_DIGIT_LIMIT + 1)

    with pytest.raises(probe.ProbeEvidenceError, match="^not valid JSON: ") as caught:
        probe.read_pass_record(root / name)

    assert str(caught.value) == f"not valid JSON: {name}"


def test_f13b_every_unreadable_artifact_is_listed_beside_the_over_long_integer(tmp_path: Path) -> None:
    """The "try every candidate, collect every failure" contract survives the digit cap."""

    config = _stuck_config(tmp_path)
    root = config.evidence_root
    long_name = _long_integer_pass(root, INT_DIGIT_LIMIT + 1, suffix="f" * 12)
    truncated_name = _pass_name(2, "e" * 12)
    _write_pass(
        root,
        truncated_name,
        None,
        raw=json.dumps(_pass_payload(started_at=NOW - timedelta(minutes=2)))[:-7],
    )
    good_name = _pass_name(3, "d" * 12)
    _write_pass(root, good_name, _pass_payload(started_at=NOW - timedelta(minutes=3), submitted=1))

    records, unreadable = probe.read_pass_records(root, config=config)

    assert sorted(unreadable) == sorted(
        [f"not valid JSON: {long_name}", f"not valid JSON: {truncated_name}"]
    )
    assert [record.name for record in records] == [good_name]


def test_f14_an_over_long_integer_in_the_tracker_is_unreadable_evidence(tmp_path: Path) -> None:
    path = _long_integer_tracker(_evidence_root(tmp_path), INT_DIGIT_LIMIT + 1)

    with pytest.raises(probe.ProbeEvidenceError, match="^no-progress tracker is not valid JSON$"):
        probe.read_tracker_entries(path)


def test_f15_an_over_long_integer_in_a_pass_artifact_is_probe_failed_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    name = _long_integer_pass(root, INT_DIGIT_LIMIT + 1)

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    stderr = capsys.readouterr().err
    receipt = _receipt(receipts)

    assert status == 1
    assert "verdict=probe_failed" in stderr
    assert f"runbook={probe.runbook_pointer('probe_failed')}" in stderr
    assert receipt["verdict"] == "probe_failed"
    assert receipt["evidence"]["unreadable"] == [f"not valid JSON: {name}"]
    assert f"pass evidence: not valid JSON: {name}" in receipt["errors"]


def test_f15b_an_over_long_integer_in_the_tracker_is_probe_failed_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _evidence_root(tmp_path)
    _healthy_passes(root)
    _long_integer_tracker(root, INT_DIGIT_LIMIT + 1)

    status, receipts, _log = _run(tmp_path, monkeypatch, evidence_root=root)
    stderr = capsys.readouterr().err
    receipt = _receipt(receipts)

    assert status == 1
    assert "verdict=probe_failed" in stderr
    assert f"runbook={probe.runbook_pointer('probe_failed')}" in stderr
    assert receipt["verdict"] == "probe_failed"
    assert receipt["evidence"]["unreadable"] == []
    assert "tracker: no-progress tracker is not valid JSON" in receipt["errors"]


def test_f16_an_integer_at_the_digit_limit_is_read_normally(tmp_path: Path) -> None:
    """Control: the over-long tests hit the digit cap, not some other defect of the fixture."""

    root = _evidence_root(tmp_path)
    name = _long_integer_pass(root, INT_DIGIT_LIMIT)
    record = probe.read_pass_record(root / name)
    assert record.name == name
    assert record.started_at == NOW - timedelta(minutes=1)

    entries, present = probe.read_tracker_entries(_long_integer_tracker(root, INT_DIGIT_LIMIT))
    assert present is True
    assert [(entry.reason, entry.consecutive_passes) for entry in entries] == [(SUPPRESSED_REASON, 3)]
