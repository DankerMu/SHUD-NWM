from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from scripts import node27_resource_governance as governance

_RETIRED_CODE = "PROJECTED_PEAK_EXCEEDS_WORKING_SET_FREE"


@pytest.fixture(autouse=True)
def _retired_code_is_never_emitted(monkeypatch: pytest.MonkeyPatch) -> None:
    """#3379 spec "The retired code is not emitted", over every state this module builds."""
    real = governance._recommendations

    def checked(receipt, thresholds):
        recommendations = real(receipt, thresholds)
        assert _RETIRED_CODE not in {item.get("code") for item in recommendations}
        return recommendations

    monkeypatch.setattr(governance, "_recommendations", checked)


def _base_receipt() -> dict:
    thresholds = governance.AuditThresholds()
    receipt: dict = {
        "filesystem": {
            "filesystems": {
                "root": {"free_bytes": thresholds.root_free_critical_bytes - 1},
                "home": {"free_bytes": thresholds.home_free_warn_bytes - 1},
            }
        },
        "postgres": {
            "status": "ok",
            "database_sizes": [{"datname": "nhms", "bytes": thresholds.database_warn_bytes + 1}],
            "settings": [{"name": "log_temp_files", "setting": "-1", "unit": "kB"}],
            "stat_database": [{"datname": "nhms", "temp_bytes": thresholds.temp_bytes_warn + 1}],
            "hypertables": [
                {
                    "hypertable_schema": "hydro",
                    "hypertable_name": "river_timeseries",
                    "num_chunks": 6,
                    "compression_enabled": False,
                    "retention_job_id": None,
                    "compression_job_id": None,
                }
            ],
            "hypertable_size_breakdown": [
                {
                    "hypertable_schema": "hydro",
                    "hypertable_name": "river_timeseries",
                    "table_bytes": 10,
                    "indexes_bytes": 50,
                }
            ],
            "dead_tuple_hotspots": [
                {
                    "schemaname": "_timescaledb_internal",
                    "relname": "_hyper_3_9_chunk",
                    "dead_pct": thresholds.dead_tuple_warn_pct,
                    "n_dead_tup": 100001,
                    "total_pretty": "47 GB",
                }
            ],
        },
    }
    return receipt


def test_recommendations_capture_node27_resource_risks() -> None:
    recommendations = governance._recommendations(_base_receipt(), governance.AuditThresholds())
    codes = {item["code"] for item in recommendations}

    assert "ROOT_FREE_BELOW_CRITICAL" in codes
    assert "HOME_FREE_BELOW_WARNING" in codes
    assert "DATABASE_SIZE_ABOVE_WARNING" in codes
    assert "TEMP_SPILL_LOGGING_DISABLED" in codes
    assert "TIMESCALE_RETENTION_POLICY_MISSING" in codes
    assert "TIMESCALE_COMPRESSION_POLICY_MISSING" in codes
    assert "HYPERTABLE_INDEX_RATIO_HIGH" in codes
    assert "DEAD_TUPLE_HOTSPOT" in codes


def test_write_summary_rejects_relative_path(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="summary path must be absolute"):
        governance._write_summary(Path("relative.json"), {"status": "completed"})

    output = tmp_path / "receipt.json"
    governance._write_summary(output, {"status": "completed"})
    assert json.loads(output.read_text(encoding="utf-8")) == {"status": "completed"}


def test_summary_sink_redacts_path_device_and_error_evidence(tmp_path: Path) -> None:
    output = tmp_path / "receipt.json"
    governance._write_summary(
        output,
        {
            "working_set": {
                "working_set_free_bytes": None,
                "working_set_filesystem": {
                    "path": "/srv/password=path-secret",
                    "device_identity": "password=device-secret",
                    "status": "unavailable",
                    "blockers": ["PGDATA_FILESYSTEM_UNAVAILABLE"],
                },
            },
            "filesystem": {"error": "postgresql://user:driver-secret@example/db?password=query-secret"},
        },
    )
    text = output.read_text()
    for secret in ("path-secret", "device-secret", "driver-secret", "query-secret"):
        assert secret not in text
    receipt = json.loads(text)
    assert receipt["working_set"]["working_set_filesystem"]["status"] == "unavailable"
    assert receipt["working_set"]["working_set_free_bytes"] is None


def test_config_does_not_emit_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret-user:secret-pass@localhost:55432/nhms")
    args = governance.build_parser().parse_args(["--repo-root", "/tmp/repo", "--object-store-root", "/tmp/os"])

    config = governance.config_from_args(args)
    receipt = {
        "filesystem": {"filesystems": {}},
        "postgres": {"status": "skipped"},
        "safety": {"database_url_redacted": bool(config.database_url)},
    }
    rendered = json.dumps(receipt)

    assert config.database_url == "postgresql://secret-user:secret-pass@localhost:55432/nhms"
    assert "secret-pass" not in rendered
    assert receipt["safety"]["database_url_redacted"] is True


def test_disk_usage_reports_reserved_bytes_and_identity_arithmetic(monkeypatch: pytest.MonkeyPatch) -> None:
    from packages.common import node27_resource_governance_collection as collection

    class Usage:
        f_blocks = 1000
        f_bfree = 400
        f_bavail = 300
        f_frsize = 4096
        f_fsid = 11

    monkeypatch.setattr(collection.os, "statvfs", lambda _path: Usage())
    monkeypatch.setattr(collection.os, "major", lambda _dev: 8)
    monkeypatch.setattr(collection.os, "minor", lambda _dev: 11)
    monkeypatch.setattr(collection.Path, "stat", lambda self: type("S", (), {"st_dev": 0x811})())
    observed = collection.disk_usage(Path("/home"))
    assert observed["status"] == "ok"
    assert observed["total_bytes"] == 1000 * 4096
    assert observed["free_bytes"] == 300 * 4096
    assert observed["used_bytes"] == 600 * 4096
    assert observed["reserved_bytes"] == 100 * 4096
    assert observed["total_bytes"] == observed["used_bytes"] + observed["free_bytes"] + observed["reserved_bytes"]


@pytest.mark.parametrize("fallback", (False, True), ids=("gnu-du", "portable-du"))
def test_du_observation_resolves_symlink_and_identifies_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fallback: bool
) -> None:
    import os
    import subprocess

    from packages.common.node27_resource_governance_collection import disk_usage, du_bytes

    target = tmp_path / "actual-pgdata"
    target.mkdir()
    alias = tmp_path / "pgdata"
    alias.symlink_to(target, target_is_directory=True)

    def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess:
        if fallback and "-B1" in args:
            return subprocess.CompletedProcess(args, 1, "", "unsupported option")
        return subprocess.CompletedProcess(args, 0, f"{4 if fallback else 4096}\t{target}", "")

    monkeypatch.setattr(subprocess, "run", run)
    observed = du_bytes(alias)
    stat = target.stat()
    usage = os.statvfs(target)
    assert observed["path"] == str(target)
    assert observed["bytes"] == 4096
    assert observed["device_identity"] == f"{os.major(stat.st_dev)}:{os.minor(stat.st_dev)}:{usage.f_fsid}"
    assert observed["device_identity"] == disk_usage(target)["device_identity"]


def test_removed_cold_receipt_argument_refuses_before_audit(tmp_path: Path) -> None:
    output = tmp_path / "cold-governance.json"
    with pytest.raises(SystemExit) as error:
        governance.main(["--cold-governance-receipt-path", str(output)])
    assert error.value.code == 2
    assert not output.exists()


def test_quiet_flag_is_available_for_systemd_wrapper() -> None:
    args = governance.build_parser().parse_args(["--quiet"])

    assert args.quiet is True


def test_default_services_carry_no_retired_archive_units() -> None:
    """#1370: the archive lane is retired, so the four units #849 registered
    for governance visibility are gone. Keeping a permanently-refusing unit
    in the audit set is exactly the health-reading distortion this change
    removes.
    """
    retired = {
        "nhms-node27-product-archive.service",
        "nhms-node27-product-archive.timer",
        "nhms-node27-storage-inventory-audit.service",
        "nhms-node27-storage-inventory-audit.timer",
    }
    assert retired.isdisjoint(set(governance.DEFAULT_SERVICES))
    assert not [unit for unit in governance.DEFAULT_SERVICES if "archive" in unit]


def test_governance_config_and_receipt_carry_no_archive_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1370: `collect_archive_root` and the `archive_root` receipt block are
    gone; a live receipt must not claim to observe a volume that no lane uses.

    #1382: the attribute-level assertions below only pin the deletion of the
    retired collector surfaces — a renamed collector or a generic collector
    loop could reintroduce the top-level key with them still green. So this
    test also builds the receipt artifact itself (collectors stubbed; no DB,
    systemd, or filesystem probing) and pins the key's absence on the product.
    """
    assert not hasattr(governance, "collect_archive_root")
    assert not hasattr(governance.AuditThresholds(), "archive_free_warn_bytes")
    assert not hasattr(governance.AuditThresholds(), "archive_free_refuse_bytes")
    config = governance.config_from_args(governance.build_parser().parse_args([]))
    assert not hasattr(config, "archive_root")

    monkeypatch.setattr(governance, "collect_filesystem", lambda _config: {"filesystems": {}})
    monkeypatch.setattr(governance, "collect_postgres", lambda _url: {"status": "skipped"})
    monkeypatch.setattr(governance, "collect_systemd", lambda _services: {"units": []})
    receipt = governance.build_receipt(config)
    assert "archive_root" not in receipt


def test_default_services_includes_timeseries_compression_units() -> None:
    # #853 registers the compression service + timer so the governance
    # audit receipt reflects their systemd state alongside the other
    # node-27 storage-tier units.
    expected = {
        "nhms-node27-timeseries-compression.service",
        "nhms-node27-timeseries-compression.timer",
    }
    assert expected.issubset(set(governance.DEFAULT_SERVICES))


def test_default_services_includes_timeseries_retention_units() -> None:
    # #855 registers the retention service + timer so the governance
    # audit receipt reflects their systemd state alongside the compression
    # sibling. Position is alphabetic — retention follows compression in
    # DEFAULT_SERVICES (see H11 fixture pin).
    expected = {
        "nhms-node27-timeseries-retention.service",
        "nhms-node27-timeseries-retention.timer",
    }
    assert expected.issubset(set(governance.DEFAULT_SERVICES))


def test_default_services_includes_frontier_alert_units() -> None:
    # #1368 registers the frontier stall alert service + timer so the
    # governance audit receipt reflects their systemd state. The alerting lane
    # is the thing that notices production stopped producing — a silently
    # disabled timer must be visible in the governance oracle, not only in the
    # alerter's own (equally silent) absence of mail.
    expected = {
        "nhms-node27-frontier-alert.service",
        "nhms-node27-frontier-alert.timer",
    }
    assert expected.issubset(set(governance.DEFAULT_SERVICES))


def test_collect_systemd_receipt_includes_frontier_alert_units(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1368 registration proven end-to-end through the collector (mocked
    systemctl), not only via the DEFAULT_SERVICES tuple."""

    def _fake_run_command(args, *, timeout: int = 20) -> dict:
        return {
            "status": "ok",
            "return_code": 0,
            "stdout": "Id=stub\nActiveState=active\nSubState=running\nResult=success\n",
            "stderr": "",
            "args": list(args),
        }

    monkeypatch.setattr(governance, "_run_command", _fake_run_command)
    payload = governance.collect_systemd(governance.DEFAULT_SERVICES)
    services = payload["services"]
    for unit in (
        "nhms-node27-frontier-alert.service",
        "nhms-node27-frontier-alert.timer",
    ):
        assert unit in services
        assert services[unit]["command"]["status"] == "ok"
        assert services[unit]["properties"].get("Id") == "stub"


def test_default_services_includes_coverage_freshness_alert_units() -> None:
    # #2466 registers the coverage freshness alert service + timer, the sibling
    # of the #1368 frontier pair above. The same argument carries: this lane is
    # the only observer of a coverage stall, and a disabled timer is silent in
    # exactly the way the lane exists to remove — so its liveness has to be
    # visible in the governance oracle, not only in the absence of mail.
    expected = {
        "nhms-node27-coverage-freshness-alert.service",
        "nhms-node27-coverage-freshness-alert.timer",
    }
    assert expected.issubset(set(governance.DEFAULT_SERVICES))


def test_collect_systemd_receipt_includes_coverage_freshness_alert_units(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2466 registration proven end-to-end through the collector (mocked
    systemctl), not only via the DEFAULT_SERVICES tuple."""

    def _fake_run_command(args, *, timeout: int = 20) -> dict:
        return {
            "status": "ok",
            "return_code": 0,
            "stdout": "Id=stub\nActiveState=active\nSubState=running\nResult=success\n",
            "stderr": "",
            "args": list(args),
        }

    monkeypatch.setattr(governance, "_run_command", _fake_run_command)
    payload = governance.collect_systemd(governance.DEFAULT_SERVICES)
    services = payload["services"]
    for unit in (
        "nhms-node27-coverage-freshness-alert.service",
        "nhms-node27-coverage-freshness-alert.timer",
    ):
        assert unit in services
        assert services[unit]["command"]["status"] == "ok"
        assert services[unit]["properties"].get("Id") == "stub"


_COVERAGE_TIMER = "nhms-node27-coverage-freshness-alert.timer"

#: `systemctl --user show` replies measured on node-27 (2026-09-18) with a
#: throwaway unit: a timer disabled with `disable --now` and one that was never
#: installed read the SAME `ActiveState=inactive` / `SubState=dead`; only
#: `LoadState` and `UnitFileState` tell them apart. `list-timers --all` shows
#: neither of them.
_ENABLED_TIMER_REPLY = "Id=stub\nLoadState=loaded\nActiveState=active\nSubState=waiting\nUnitFileState=enabled\n"
_DISABLED_TIMER_REPLY = "Id=stub\nLoadState=loaded\nActiveState=inactive\nSubState=dead\nUnitFileState=disabled\n"
_NEVER_INSTALLED_REPLY = "Id=stub\nLoadState=not-found\nActiveState=inactive\nSubState=dead\nUnitFileState=\n"


def _fake_systemctl(show_replies: dict[str, str], calls: list[list[str]]):
    """`_run_command` stand-in: `show <unit>` answers from `show_replies`, every
    other call (the `list-timers` table) answers empty. Records every argv."""

    def _fake_run_command(args, *, timeout: int = 20) -> dict:
        argv = list(args)
        calls.append(argv)
        stdout = ""
        if "show" in argv:
            stdout = show_replies.get(argv[argv.index("show") + 1], _ENABLED_TIMER_REPLY)
        return {"status": "ok", "return_code": 0, "stdout": stdout, "stderr": "", "args": argv}

    return _fake_run_command


def test_collect_systemd_probes_load_and_unit_file_state_for_every_unit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2473: "disabled" and "never installed" are distinguishable in the
    receipt only through `LoadState` + `UnitFileState` (measured, see the
    replies above), so the collector must ask systemctl for both, for EVERY
    inventoried unit, and the answers must land in `properties`."""

    calls: list[list[str]] = []
    replies = {
        _COVERAGE_TIMER: _DISABLED_TIMER_REPLY,
        "nhms-node27-frontier-alert.timer": _NEVER_INSTALLED_REPLY,
    }
    monkeypatch.setattr(governance, "_run_command", _fake_systemctl(replies, calls))

    payload = governance.collect_systemd(governance.DEFAULT_SERVICES)

    show_calls = {argv[argv.index("show") + 1]: argv for argv in calls if "show" in argv}
    assert set(show_calls) == set(governance.DEFAULT_SERVICES) | set(governance.SYSTEM_SCOPE_SERVICES)
    for unit, argv in show_calls.items():
        requested = {argv[index + 1] for index, token in enumerate(argv) if token == "-p"}
        assert {"LoadState", "UnitFileState"} <= requested, unit

    services = payload["services"]
    disabled = services[_COVERAGE_TIMER]["properties"]
    assert (disabled["LoadState"], disabled["UnitFileState"]) == ("loaded", "disabled")
    absent = services["nhms-node27-frontier-alert.timer"]["properties"]
    assert (absent["LoadState"], absent["UnitFileState"]) == ("not-found", "")
    # The pair that could NOT tell them apart stays identical — this is why the
    # two new properties are needed at all.
    assert (disabled["ActiveState"], disabled["SubState"]) == (absent["ActiveState"], absent["SubState"])


#: A `.service` that only a timer starts has no `[Install]` section: systemd
#: reports it `static`, which is its installed-and-fine state.
_STATIC_SERVICE_REPLY = "Id=stub\nLoadState=loaded\nActiveState=inactive\nSubState=dead\nUnitFileState=static\n"


def _installed_replies(**overrides: str) -> dict[str, str]:
    """Every listed unit installed: timers `enabled`, services `static`, then `overrides` by unit name."""
    replies = {
        unit: _ENABLED_TIMER_REPLY if unit.endswith(".timer") else _STATIC_SERVICE_REPLY
        for unit in governance.DEFAULT_SERVICES
    }
    replies.update(overrides)
    return replies


def _audit_with_systemctl(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    show_replies: dict[str, str],
    label: str,
) -> tuple[int, dict, str, list[list[str]]]:
    """One full audit through `main` → the real `build_receipt` → the real
    `collect_systemd` and `_recommendations`. Only the host probes are stubbed:
    filesystem, postgres and working set are healthy (they yield no
    recommendation at all, so a finding and a critical exit can only come from
    the systemd section), and systemctl answers from `_fake_systemctl`.

    Returns the exit code, the written summary, stderr and every systemctl argv."""

    healthy = _healthy_receipt(_maintenance_section([]))
    working_set = {**healthy["working_set"], "projection_status": "no_uncompressed_chunk"}
    del working_set["projected_peak_bytes"]
    calls: list[list[str]] = []
    monkeypatch.setattr(governance, "collect_filesystem", lambda _config: json.loads(json.dumps(healthy["filesystem"])))
    monkeypatch.setattr(governance, "collect_postgres", lambda _url: json.loads(json.dumps(healthy["postgres"])))
    monkeypatch.setattr(governance, "collect_working_set", lambda *_a, **_k: dict(working_set))
    monkeypatch.setattr(governance, "_run_command", _fake_systemctl(show_replies, calls))

    summary_path = tmp_path / f"governance-{label}.json"
    rc = governance.main(["--summary-path", str(summary_path), "--quiet"])
    err = capsys.readouterr().err
    return rc, json.loads(summary_path.read_text(encoding="utf-8")), err, calls


def test_disabling_a_registered_timer_is_a_critical_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#3593 supersedes the #2473 pin "Registration is visibility, not an
    alert": a listed timer that is installed but not enabled is a lane that
    silently never runs, so it is a critical recommendation and the audit's
    `OnFailure=` exit, not only a line in the receipt."""

    enabled_rc, enabled, enabled_err, _ = _audit_with_systemctl(
        monkeypatch, tmp_path, capsys, _installed_replies(), "enabled"
    )
    disabled_rc, disabled, disabled_err, _ = _audit_with_systemctl(
        monkeypatch, tmp_path, capsys, _installed_replies(**{_COVERAGE_TIMER: _DISABLED_TIMER_REPLY}), "disabled"
    )

    # The input really differed, and it reached the receipt.
    enabled_timer = enabled["systemd"]["services"][_COVERAGE_TIMER]["properties"]
    disabled_timer = disabled["systemd"]["services"][_COVERAGE_TIMER]["properties"]
    assert (enabled_timer["UnitFileState"], enabled_timer["ActiveState"]) == ("enabled", "active")
    assert (disabled_timer["UnitFileState"], disabled_timer["ActiveState"]) == ("disabled", "inactive")

    assert (enabled_rc, enabled["recommendations"], enabled_err) == (0, [], "")
    assert disabled_rc == 1
    assert disabled["recommendations"] == [
        {
            "severity": "critical",
            "area": "systemd",
            "code": "SYSTEMD_TIMER_NOT_ENABLED",
            "evidence": {"unit": _COVERAGE_TIMER, "LoadState": "loaded", "UnitFileState": "disabled"},
            "action": disabled["recommendations"][0]["action"],
        }
    ]
    assert disabled_err.splitlines() == [
        f"{_CRITICAL_ANCHOR}SYSTEMD_TIMER_NOT_ENABLED",
        f"systemd unit: unit={_COVERAGE_TIMER} LoadState=loaded UnitFileState=disabled",
    ]


def test_collect_systemd_receipt_includes_compression_units(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When systemctl is mocked, the audit receipt must carry entries for
    both new compression units so #853 governance registration is proven
    end-to-end through the collector rather than only via the tuple set."""

    def _fake_run_command(args, *, timeout: int = 20) -> dict:
        # Simulate a healthy systemctl show/list-timers response.
        return {
            "status": "ok",
            "return_code": 0,
            "stdout": "Id=stub\nActiveState=active\nSubState=running\nResult=success\n",
            "stderr": "",
            "args": list(args),
        }

    monkeypatch.setattr(governance, "_run_command", _fake_run_command)
    payload = governance.collect_systemd(governance.DEFAULT_SERVICES)
    services = payload["services"]
    assert "nhms-node27-timeseries-compression.service" in services
    assert "nhms-node27-timeseries-compression.timer" in services
    for unit in (
        "nhms-node27-timeseries-compression.service",
        "nhms-node27-timeseries-compression.timer",
    ):
        assert services[unit]["command"]["status"] == "ok"
        assert services[unit]["properties"].get("Id") == "stub"


def test_collect_systemd_receipt_includes_retention_units(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H11 test row: mocked systemctl → governance receipt must carry entries
    for BOTH new retention units so #855 registration is proven end-to-end
    through the collector rather than only via the tuple set."""

    def _fake_run_command(args, *, timeout: int = 20) -> dict:
        return {
            "status": "ok",
            "return_code": 0,
            "stdout": "Id=stub\nActiveState=active\nSubState=running\nResult=success\n",
            "stderr": "",
            "args": list(args),
        }

    monkeypatch.setattr(governance, "_run_command", _fake_run_command)
    payload = governance.collect_systemd(governance.DEFAULT_SERVICES)
    services = payload["services"]
    assert "nhms-node27-timeseries-retention.service" in services
    assert "nhms-node27-timeseries-retention.timer" in services
    for unit in (
        "nhms-node27-timeseries-retention.service",
        "nhms-node27-timeseries-retention.timer",
    ):
        assert services[unit]["command"]["status"] == "ok"
        assert services[unit]["properties"].get("Id") == "stub"


# ---------------------------------------------------------------------------
# #1765 — a critical finding must be audible
# ---------------------------------------------------------------------------

_ROOT = Path(__file__).resolve().parents[1]
_GOVERNANCE_UNIT_PATH = _ROOT / "infra/systemd/nhms-node27-resource-governance.service"
_GOVERNANCE_WRAPPER_PATH = _ROOT / "scripts/node27_resource_governance_once.sh"

# The stderr anchor, spelled out by hand: this literal is what the journal
# carries and what the `OnFailure=` mail body quotes, so it is a contract with
# an operator, not an implementation detail.
_CRITICAL_ANCHOR = "RESOURCE_GOVERNANCE_CRITICAL:"


def _receipt_with(*recommendations: dict) -> dict:
    """A completed receipt carrying exactly the given recommendations."""
    return {
        "schema_version": governance.SCHEMA_VERSION,
        "status": "completed",
        "execution_mode": "read_only_audit",
        "recommendations": list(recommendations),
    }


def _recommendation(severity: str, code: str) -> dict:
    return {"severity": severity, "area": "filesystem", "code": code, "evidence": {}, "action": "x"}


def _run_main(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    receipt: dict,
    summary_path: Path,
) -> tuple[int, str, str]:
    monkeypatch.setattr(governance, "build_receipt", lambda _config: receipt)
    # `--quiet` is what the systemd wrapper actually passes, so it is the only
    # configuration in which this signal has to work.
    rc = governance.main(["--summary-path", str(summary_path), "--quiet"])
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def test_critical_recommendation_exits_non_zero_after_writing_the_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Scenario "Root volume below the critical threshold".

    The receipt is evidence and must survive the failure, so it is written
    first and its `status` stays `completed`: the audit DID complete — it is
    the finding that is critical, and the schema does not move.
    """
    summary_path = tmp_path / "resource-governance.json"
    receipt = _receipt_with(
        _recommendation("critical", "ROOT_FREE_BELOW_CRITICAL"),
        _recommendation("warning", "HOME_FREE_BELOW_WARNING"),
    )

    rc, out, err = _run_main(monkeypatch, capsys, receipt, summary_path)

    assert rc == 1
    written = json.loads(summary_path.read_text(encoding="utf-8"))
    assert written["status"] == "completed"
    assert written == receipt
    assert err.splitlines() == [f"{_CRITICAL_ANCHOR}ROOT_FREE_BELOW_CRITICAL"]
    assert out == ""


def test_every_critical_recommendation_gets_its_own_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One line per finding: a mail body naming only the first critical code
    would send an operator to clean `/` while the database volume is the one
    that is actually out of room.
    """
    summary_path = tmp_path / "resource-governance.json"
    receipt = _receipt_with(
        _recommendation("critical", "ROOT_FREE_BELOW_CRITICAL"),
        _recommendation("warning", "TEMP_BYTES_ABOVE_WARNING"),
        _recommendation("critical", "PROJECTED_PEAK_EXCEEDS_HOME_FREE"),
    )

    rc, _out, err = _run_main(monkeypatch, capsys, receipt, summary_path)

    assert rc == 1
    assert [line for line in err.splitlines() if line.startswith(_CRITICAL_ANCHOR)] == [
        f"{_CRITICAL_ANCHOR}ROOT_FREE_BELOW_CRITICAL",
        f"{_CRITICAL_ANCHOR}PROJECTED_PEAK_EXCEEDS_HOME_FREE",
    ]


def test_no_critical_recommendation_exits_zero_and_prints_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Scenario "No critical recommendation" — warnings stay non-events.

    The audit runs daily; a warning that mailed an operator would be noise the
    lane learns to ignore, which is how the critical one gets missed.
    """
    summary_path = tmp_path / "resource-governance.json"
    receipt = _receipt_with(
        _recommendation("warning", "ROOT_FREE_BELOW_WARNING"),
        _recommendation("warning", "TEMP_BYTES_ABOVE_WARNING"),
    )

    rc, out, err = _run_main(monkeypatch, capsys, receipt, summary_path)

    assert rc == 0
    assert err == ""
    assert out == ""
    assert json.loads(summary_path.read_text(encoding="utf-8"))["status"] == "completed"


def test_the_real_recommendation_builder_produces_the_critical_severity() -> None:
    """The exit-code rule above is only reachable if the audit really labels a
    root-volume shortfall `critical` — this is the join between the two.
    """
    codes = [
        item["code"]
        for item in governance._recommendations(_base_receipt(), governance.AuditThresholds())
        if item["severity"] == "critical"
    ]

    assert "ROOT_FREE_BELOW_CRITICAL" in codes
    assert governance._critical_codes({"recommendations": []}) == []


def test_governance_unit_routes_stderr_to_the_journal_and_alerts_on_failure() -> None:
    """The exit code is only useful if something acts on it. `%n` expands to
    the FULL unit name (mirror of the retention unit).
    """
    text = _GOVERNANCE_UNIT_PATH.read_text(encoding="utf-8")

    assert "OnFailure=nhms-node27-unit-failure-alert@%n.service" in text
    assert "StandardError=journal" in text
    assert "StandardError=append:" not in text
    # stdout keeps its file. Not because the bracket lines live there — the
    # wrapper appends its own `start` / `done rc=` lines straight to
    # resource-governance.log and writes nothing to stdout — but because
    # `StandardOutput=` is the catch-all for anything the lane might print in
    # future, and retargeting it would be an unrelated change.
    assert "StandardOutput=append:/home/nwm/node27-resource-governance-logs/systemd.log" in text


def test_governance_wrapper_tees_and_keeps_the_audits_exit_code() -> None:
    """`tee` is the only way the transcript and the journal can both be
    complete; `PIPESTATUS[0]` is the only way `tee`'s own status cannot
    masquerade as the audit's.
    """
    text = _GOVERNANCE_WRAPPER_PATH.read_text(encoding="utf-8")

    assert '--summary-path "$SUMMARY_PATH" --quiet 2>&1 | tee -a "$LOG_FILE" >&2' in text
    assert "RC=${PIPESTATUS[0]}" in text
    # The pre-#1765 form must be gone, not merely shadowed: `$?` after a
    # pipeline is `tee`'s status.
    assert "RC=$?" not in text


def test_governance_lock_does_not_live_on_the_root_volume() -> None:
    """The audit's job is to notice `/` filling up. A lock file it cannot
    create because `/` is full would take the audit down with the condition it
    exists to report.
    """
    text = _GOVERNANCE_WRAPPER_PATH.read_text(encoding="utf-8")

    assert 'LOCK_PATH="${NODE27_RESOURCE_GOVERNANCE_LOCK_PATH:-$LOG_ROOT/node27-resource-governance.lock}"' in text
    assert "/tmp/node27-resource-governance.lock" not in text


# ---------------------------------------------------------------------------
# #1769 / #1770 — autovacuum and autoanalyze judged by output, not configuration
# ---------------------------------------------------------------------------

_HOUR = 3600.0
_DAY = 86400.0
_MAINTENANCE_CODES = {
    "TABLE_STATISTICS_STALE",
    "TABLE_VACUUM_DEBT_STALE",
    "AUTOVACUUM_OUTPUT_STALLED",
    "MAINTENANCE_OUTPUT_UNAVAILABLE",
    "TABLE_ZERO_STATISTICS",
}
# The pre-change recommendation sequence of `_base_receipt()`, read off the
# existing builder; the maintenance check must append, never reorder or drop.
_BASE_RECEIPT_EXISTING_CODES = [
    "WORKING_SET_FILESYSTEM_UNAVAILABLE",
    "PGDATA_USAGE_UNAVAILABLE",
    "ROOT_FREE_BELOW_CRITICAL",
    "HOME_FREE_BELOW_WARNING",
    "DATABASE_SIZE_ABOVE_WARNING",
    "TEMP_SPILL_LOGGING_DISABLED",
    "TIMESCALE_RETENTION_POLICY_MISSING",
    "TIMESCALE_COMPRESSION_POLICY_MISSING",
    "HYPERTABLE_INDEX_RATIO_HIGH",
    "DEAD_TUPLE_HOTSPOT",
]


def _maintenance_row(schema: str = "core", relation: str = "river_segment", **fields: object) -> dict:
    row: dict = {
        "schema": schema,
        "relation": relation,
        "relpages": 100,
        "reltuples": 1000.0,
        "n_live_tup": 1000,
        "n_dead_tup": 0,
        "n_mod_since_analyze": 0,
        "vacuum_threshold": 250.0,
        "analyze_threshold": 150.0,
        "last_autovacuum_age_seconds": 600.0,
        "last_vacuum_age_seconds": None,
        "last_autoanalyze_age_seconds": 600.0,
        "last_analyze_age_seconds": None,
    }
    row.update(fields)
    return row


def _river_segment_1769(**fields: object) -> dict:
    # reloptions threshold 500 / scale 0.01 over reltuples 209126 -> 2591.26.
    historical = {
        "relpages": 127782,
        "reltuples": 209126.0,
        "n_live_tup": 209126,
        "n_mod_since_analyze": 94380,
        "analyze_threshold": 500 + 0.01 * 209126,
        "vacuum_threshold": 50 + 0.2 * 209126,
        "last_autoanalyze_age_seconds": None,
        "last_analyze_age_seconds": 3.5 * _DAY,
        "last_autovacuum_age_seconds": 10 * 60.0,
    }
    return _maintenance_row(**{**historical, **fields})


def _maintenance_section(rows: list, *, max_autoanalyze: object = 600.0, max_autovacuum: object = 600.0) -> dict:
    return {
        "status": "ok",
        "summary": {
            "max_last_autoanalyze_age_seconds": max_autoanalyze,
            "max_last_autovacuum_age_seconds": max_autovacuum,
            "over_vacuum_threshold_count": 0,
            "over_analyze_threshold_count": 0,
            "relation_count": 80,
        },
        "rows": rows,
    }


def _healthy_receipt(maintenance_output: object = None, *, postgres_status: str = "ok") -> dict:
    """A receipt with no pre-existing finding, so maintenance findings stand alone."""
    postgres: dict = {"status": postgres_status}
    if maintenance_output is not None:
        postgres["maintenance_output"] = maintenance_output
    return {
        "schema_version": governance.SCHEMA_VERSION,
        "status": "completed",
        "execution_mode": "read_only_audit",
        "filesystem": {
            "filesystems": {"root": {"free_bytes": 900 * governance.GIB}, "home": {"free_bytes": 900 * governance.GIB}},
            "path_sizes": {"pgdata_root": {"status": "ok", "bytes": 10}},
        },
        "working_set": {
            "projection_status": "ok",
            "working_set_filesystem": {"status": "ok", "path": "/data/GHDC", "device_identity": "8:12", "blockers": []},
            "working_set_free_bytes": 900 * governance.GIB,
            "uncompressed_bytes": 1,
            "daily_arrival_bytes": float(44 * governance.GIB),
            "projected_peak_bytes": 1,
        },
        "postgres": postgres,
    }


def _maintenance_findings(receipt: dict) -> list[dict]:
    return [
        item
        for item in governance._recommendations(receipt, governance.AuditThresholds())
        if item["code"] in _MAINTENANCE_CODES
    ]


def test_maintenance_thresholds_default_to_the_1769_criterion() -> None:
    thresholds = governance.AuditThresholds()
    assert thresholds.maintenance_stale_multiplier == 10
    assert thresholds.maintenance_stale_age_seconds == 86400


def test_healthy_receipt_has_no_recommendation_at_all() -> None:
    receipt = _healthy_receipt(_maintenance_section([]))
    assert governance._recommendations(receipt, governance.AuditThresholds()) == []


def test_1769_river_segment_row_is_statistics_stale() -> None:
    findings = _maintenance_findings(_healthy_receipt(_maintenance_section([_river_segment_1769()])))

    assert [(item["severity"], item["code"]) for item in findings] == [("warning", "TABLE_STATISTICS_STALE")]
    evidence = findings[0]["evidence"]
    assert evidence["relation"] == "core.river_segment"
    assert evidence["ratio"] == 36.4
    assert evidence["n_mod_since_analyze"] == 94380
    assert evidence["last_autoanalyze_age_seconds"] is None
    assert evidence["last_analyze_age_seconds"] == 3.5 * _DAY


def test_decimal_database_values_are_judged_like_floats() -> None:
    row = _river_segment_1769(
        reltuples=Decimal("209126"),
        n_mod_since_analyze=Decimal("94380"),
        analyze_threshold=Decimal("2591.26"),
        last_analyze_age_seconds=Decimal("302400.5"),
    )
    findings = _maintenance_findings(_healthy_receipt(_maintenance_section([row])))

    assert [item["code"] for item in findings] == ["TABLE_STATISTICS_STALE"]
    assert findings[0]["evidence"]["ratio"] == 36.4


def test_freshly_autoanalyzed_row_has_no_finding() -> None:
    row = _river_segment_1769(n_mod_since_analyze=0, last_autoanalyze_age_seconds=10 * 60.0)
    assert _maintenance_findings(_healthy_receipt(_maintenance_section([row]))) == []


def test_recent_output_suppresses_the_warning_even_when_counts_are_high() -> None:
    row = _river_segment_1769(last_autoanalyze_age_seconds=2 * _HOUR)
    assert _maintenance_findings(_healthy_receipt(_maintenance_section([row]))) == []


def test_manually_analyzed_table_that_is_stale_again_still_warns() -> None:
    row = _maintenance_row(
        relation="model_instance",
        analyze_threshold=100.0,
        n_mod_since_analyze=2000,
        last_autoanalyze_age_seconds=None,
        last_analyze_age_seconds=5 * _DAY,
    )
    findings = _maintenance_findings(_healthy_receipt(_maintenance_section([row])))

    assert [(item["severity"], item["code"]) for item in findings] == [("warning", "TABLE_STATISTICS_STALE")]
    assert findings[0]["evidence"]["ratio"] == 20.0


def _met_station_0820() -> dict:
    vacuum_threshold = 50 + 0.2 * 42029
    return _maintenance_row(
        schema="met",
        relation="met_station",
        reltuples=42029.0,
        n_live_tup=42029,
        n_dead_tup=round(65.9 * vacuum_threshold),
        vacuum_threshold=vacuum_threshold,
        last_autovacuum_age_seconds=67 * _HOUR,
        last_autoanalyze_age_seconds=61 * _HOUR,
    )


def test_0820_database_wide_silence_is_critical_and_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    receipt = _healthy_receipt(
        _maintenance_section([_met_station_0820()], max_autoanalyze=61 * _HOUR, max_autovacuum=67 * _HOUR)
    )
    receipt["recommendations"] = governance._recommendations(receipt, governance.AuditThresholds())
    findings = [item for item in receipt["recommendations"] if item["code"] in _MAINTENANCE_CODES]

    assert [(item["severity"], item["code"]) for item in findings] == [
        ("warning", "TABLE_VACUUM_DEBT_STALE"),
        ("critical", "AUTOVACUUM_OUTPUT_STALLED"),
    ]
    assert findings[0]["evidence"]["relation"] == "met.met_station"
    assert findings[0]["evidence"]["ratio"] == 65.9
    assert findings[1]["evidence"]["stalled_outputs"] == ["autovacuum"]
    assert findings[1]["evidence"]["max_last_autovacuum_age_seconds"] == 67 * _HOUR

    summary_path = tmp_path / "resource-governance.json"
    rc, out, err = _run_main(monkeypatch, capsys, receipt, summary_path)
    assert rc == 1
    assert err.splitlines() == [f"{_CRITICAL_ANCHOR}AUTOVACUUM_OUTPUT_STALLED"]
    assert out == ""
    assert json.loads(summary_path.read_text(encoding="utf-8"))["status"] == "completed"


def test_stale_warning_with_fresh_output_maxima_is_warning_only_and_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    receipt = _healthy_receipt(
        _maintenance_section([_met_station_0820()], max_autoanalyze=10 * 60.0, max_autovacuum=10 * 60.0)
    )
    receipt["recommendations"] = governance._recommendations(receipt, governance.AuditThresholds())

    assert [(item["severity"], item["code"]) for item in receipt["recommendations"]] == [
        ("warning", "TABLE_VACUUM_DEBT_STALE")
    ]
    rc, _out, err = _run_main(monkeypatch, capsys, receipt, tmp_path / "resource-governance.json")
    assert rc == 0
    assert err == ""


def test_autoanalyze_only_silence_is_critical_while_autovacuum_runs() -> None:
    receipt = _healthy_receipt(
        _maintenance_section([_river_segment_1769()], max_autoanalyze=61 * _HOUR, max_autovacuum=10 * 60.0)
    )
    findings = _maintenance_findings(receipt)

    assert [(item["severity"], item["code"]) for item in findings] == [
        ("warning", "TABLE_STATISTICS_STALE"),
        ("critical", "AUTOVACUUM_OUTPUT_STALLED"),
    ]
    assert findings[1]["evidence"]["stalled_outputs"] == ["autoanalyze"]


def test_vacuum_silence_alone_does_not_escalate_analyze_stale_rows() -> None:
    receipt = _healthy_receipt(
        _maintenance_section([_river_segment_1769()], max_autoanalyze=10 * 60.0, max_autovacuum=61 * _HOUR)
    )
    assert [item["code"] for item in _maintenance_findings(receipt)] == ["TABLE_STATISTICS_STALE"]


def test_never_produced_output_maxima_count_as_silent() -> None:
    receipt = _healthy_receipt(_maintenance_section([_met_station_0820()], max_autoanalyze=None, max_autovacuum=None))
    assert [item["severity"] for item in _maintenance_findings(receipt)] == ["warning", "critical"]


def test_core_basin_zero_statistics_is_info_only() -> None:
    row = _maintenance_row(
        relation="basin",
        relpages=0,
        reltuples=-1.0,
        n_live_tup=18,
        n_dead_tup=0,
        n_mod_since_analyze=19,
        vacuum_threshold=50.0,
        analyze_threshold=50.0,
        last_autovacuum_age_seconds=None,
        last_autoanalyze_age_seconds=None,
        last_analyze_age_seconds=None,
    )
    findings = _maintenance_findings(
        _healthy_receipt(_maintenance_section([row], max_autoanalyze=61 * _HOUR, max_autovacuum=67 * _HOUR))
    )

    assert [(item["severity"], item["code"]) for item in findings] == [("info", "TABLE_ZERO_STATISTICS")]
    assert findings[0]["evidence"]["relation"] == "core.basin"


def test_probe_error_is_exactly_one_unavailable_warning_and_keeps_existing_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    error_section = {"status": "error", "error": "QueryCanceled"}
    base = _base_receipt()
    base["postgres"]["maintenance_output"] = error_section
    codes = [item["code"] for item in governance._recommendations(base, governance.AuditThresholds())]

    assert codes == [*_BASE_RECEIPT_EXISTING_CODES, "MAINTENANCE_OUTPUT_UNAVAILABLE"]

    receipt = _healthy_receipt(error_section)
    receipt["recommendations"] = governance._recommendations(receipt, governance.AuditThresholds())
    assert receipt["recommendations"] == [
        {
            "severity": "warning",
            "area": "postgres",
            "code": "MAINTENANCE_OUTPUT_UNAVAILABLE",
            "evidence": {"status": "error", "error": "QueryCanceled"},
            "action": receipt["recommendations"][0]["action"],
        }
    ]
    rc, _out, err = _run_main(monkeypatch, capsys, receipt, tmp_path / "resource-governance.json")
    assert rc == 0
    assert err == ""


def test_healthy_probe_leaves_existing_code_sequence_unchanged() -> None:
    base = _base_receipt()
    base["postgres"]["maintenance_output"] = _maintenance_section([])
    codes = [item["code"] for item in governance._recommendations(base, governance.AuditThresholds())]
    assert codes == _BASE_RECEIPT_EXISTING_CODES


@pytest.mark.parametrize(
    "section",
    (
        None,
        "not-a-mapping",
        {"status": "ok", "rows": []},
        {"status": "ok", "summary": {}, "rows": []},
        {
            "status": "ok",
            "summary": {"max_last_autoanalyze_age_seconds": "1h", "max_last_autovacuum_age_seconds": 1.0},
            "rows": [],
        },
        {
            "status": "ok",
            "summary": {"max_last_autoanalyze_age_seconds": 1.0, "max_last_autovacuum_age_seconds": 1.0},
            "rows": "not-a-list",
        },
        {"status": "skipped"},
    ),
    ids=("missing", "non-mapping", "no-summary", "empty-summary", "string-age", "rows-not-list", "status-not-ok"),
)
def test_malformed_or_missing_probe_is_unavailable_not_green(section: object) -> None:
    findings = _maintenance_findings(_healthy_receipt(section))
    assert [(item["severity"], item["code"]) for item in findings] == [("warning", "MAINTENANCE_OUTPUT_UNAVAILABLE")]


def test_postgres_not_ok_emits_no_maintenance_finding() -> None:
    receipt = _healthy_receipt({"status": "error", "error": "QueryCanceled"}, postgres_status="blocked")
    assert _maintenance_findings(receipt) == []


def test_malformed_rows_are_skipped_without_raising() -> None:
    rows = [
        "not-a-mapping",
        _maintenance_row(schema=None),
        _river_segment_1769(n_mod_since_analyze="94380"),
        _river_segment_1769(analyze_threshold=None),
        _river_segment_1769(last_analyze_age_seconds="3.5 days"),
        _river_segment_1769(n_mod_since_analyze=True),
        _river_segment_1769(analyze_threshold=float("nan")),
        _river_segment_1769(relation="valid"),
    ]
    findings = _maintenance_findings(_healthy_receipt(_maintenance_section(rows)))

    assert [(item["code"], item["evidence"]["relation"]) for item in findings] == [
        ("TABLE_STATISTICS_STALE", "core.valid")
    ]


class _MaintenanceFakeCursor:
    def __init__(self, fail_maintenance: bool) -> None:
        self.fail_maintenance = fail_maintenance
        self._rows: list = []

    def __enter__(self) -> _MaintenanceFakeCursor:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def execute(self, sql: str, params: object = None) -> None:
        import psycopg2.errors

        self._rows = []
        if "WITH rel AS" in sql:
            if self.fail_maintenance:
                raise psycopg2.errors.QueryCanceled("canceling statement due to statement timeout")
            if "max_last_autovacuum_age_seconds" in sql:
                self._rows = [{"max_last_autovacuum_age_seconds": 1.0, "max_last_autoanalyze_age_seconds": 2.0}]
            else:
                self._rows = [{"schema": "core", "relation": "basin"}]

    def fetchall(self) -> list:
        return self._rows


class _MaintenanceFakeConnection:
    def __init__(self, fail_maintenance: bool) -> None:
        self.fail_maintenance = fail_maintenance
        self.autocommit = False

    def cursor(self) -> _MaintenanceFakeCursor:
        return _MaintenanceFakeCursor(self.fail_maintenance)

    def close(self) -> None:
        return None


@pytest.mark.parametrize("fail_maintenance", (True, False), ids=("probe-error", "probe-ok"))
def test_collect_postgres_isolates_maintenance_output_failure(
    monkeypatch: pytest.MonkeyPatch, fail_maintenance: bool
) -> None:
    import psycopg2

    from packages.common.node27_resource_governance_collection import collect_postgres

    monkeypatch.setattr(psycopg2, "connect", lambda *_a, **_k: _MaintenanceFakeConnection(fail_maintenance))

    result = collect_postgres("postgresql://user:pw@localhost/nhms")

    assert result["status"] == "ok"
    if fail_maintenance:
        assert result["maintenance_output"] == {"status": "error", "error": "QueryCanceled"}
    else:
        assert result["maintenance_output"] == {
            "status": "ok",
            "summary": {"max_last_autovacuum_age_seconds": 1.0, "max_last_autoanalyze_age_seconds": 2.0},
            "rows": [{"schema": "core", "relation": "basin"}],
        }
    for section in ("dead_tuple_hotspots", "hypertables", "largest_chunks"):
        assert result[section] == []
    assert {"external_pg_tblspc_targets", "cold_tablespace", "cold_relation_by_tablespace"}.isdisjoint(result)


# ---------------------------------------------------------------------------
# #3379 — no recommendation is derived from projected_peak_bytes
# ---------------------------------------------------------------------------


def _runway_state(free_gib: int) -> dict:
    receipt = _healthy_receipt(_maintenance_section([]))
    receipt["working_set"]["working_set_free_bytes"] = free_gib * governance.GIB
    return receipt


@pytest.mark.parametrize(
    ("free_gib", "expected"),
    [(900, []), (200, ["PGDATA_INGEST_RUNWAY_BELOW_CRITICAL"])],
    ids=("runway-fits", "runway-short"),
)
@pytest.mark.parametrize("status", ("ok", "watermark_unavailable", "no_uncompressed_chunk"))
def test_projected_peak_drives_no_recommendation(free_gib: int, expected: list, status: str) -> None:
    """Task 4.5 / D7: `projected_peak_bytes` is evidence only. Any value (absent,
    zero, far above the free space, malformed) gives the same recommendations."""

    def outcome(peak: object) -> list[tuple]:
        receipt = _runway_state(free_gib)
        receipt["working_set"]["projection_status"] = status
        if peak is _ABSENT:
            del receipt["working_set"]["projected_peak_bytes"]
        else:
            receipt["working_set"]["projected_peak_bytes"] = peak
        return [
            (item["severity"], item["code"], item["action"])
            for item in governance._recommendations(receipt, governance.AuditThresholds())
        ]

    reference = outcome(1)
    critical = [code for severity, code, _ in reference if severity == "critical"]
    assert [code for code in critical if code != "WATERMARK_UNAVAILABLE"] == expected
    for peak in (_ABSENT, None, 0, 10**18, 2000 * governance.GIB, -1.0, float("nan"), "750 GiB"):
        assert outcome(peak) == reference, peak


_ABSENT = object()


# ---------------------------------------------------------------------------
# #3593 — the audit knows which node-27 units must exist
# ---------------------------------------------------------------------------

_SYSTEMD_DIR = _ROOT / "infra/systemd"
_RESIDENCY_TIMER = "nhms-node27-parse-failure-residency-alert.timer"
#: Spelled out by hand, not read from the script: the system-scope lane node-27 runs
#: (`infra/systemd/system/`, installed by root, #2360 / #3087).
_CANONICAL_SERVICE = "nhms-node27-canonical-retention.service"
_CANONICAL_TIMER = "nhms-node27-canonical-retention.timer"


def _unit_file_name(unit: str) -> str:
    """`nhms-node27-download@GFS.timer` → `nhms-node27-download@.timer`; other names map to themselves."""
    stem, _, suffix = unit.rpartition(".")
    if "@" in stem:
        stem = stem.split("@", 1)[0] + "@"
    return f"{stem}.{suffix}"


def _inventory_problems(
    systemd_dir: Path, listed: tuple[str, ...], system_listed: tuple[str, ...], excluded: dict[str, str]
) -> list[str]:
    """Every `nhms-node27-*` unit file anywhere under `systemd_dir` is listed in the
    inventory of its scope (`system/` → `system_listed`, elsewhere → `listed`; templates
    through an instance) or excluded; no literal name is in two of the three tables; a
    listed name has a file of its own scope; every exclusion has a file and a reason."""
    system_dir = systemd_dir / "system"
    unit_files = sorted(
        (path.name, system_dir in path.parents)
        for pattern in ("nhms-node27-*.timer", "nhms-node27-*.service")
        for path in systemd_dir.rglob(pattern)
    )
    system_files = {path.name for path in system_dir.rglob("*") if path.is_file()}
    user_files = {path.name for path in systemd_dir.rglob("*") if path.is_file() and system_dir not in path.parents}
    registered = {
        True: {_unit_file_name(unit) for unit in system_listed},
        False: {_unit_file_name(unit) for unit in listed},
    }
    problems = [
        f"unregistered: {name}"
        for name, in_system in unit_files
        if name not in registered[in_system] and name not in excluded
    ]
    problems += [f"listed and excluded: {name}" for name in sorted((set(listed) | set(system_listed)) & set(excluded))]
    problems += [f"listed in both scopes: {name}" for name in sorted(set(listed) & set(system_listed))]
    for units, own_files, other_files, wrong_scope in (
        (listed, user_files, system_files, "system-scope file listed as a user unit"),
        (system_listed, system_files, user_files, "user-scope file listed as a system unit"),
    ):
        for unit in units:
            name = _unit_file_name(unit)
            if name in own_files:
                continue
            problems.append(f"{wrong_scope}: {unit}" if name in other_files else f"listed without a file: {unit}")
    problems += [f"excluded without a file: {name}" for name in excluded if name not in system_files | user_files]
    problems += [f"excluded without a reason: {name}" for name, reason in excluded.items() if not reason.strip()]
    return problems


def test_every_tracked_node27_unit_is_listed_or_excluded() -> None:
    """Decision 4: a new `nhms-node27-*` unit file cannot land without the audit
    either expecting it on node-27 or saying, with a reason, why it does not."""
    assert (
        _inventory_problems(
            _SYSTEMD_DIR,
            governance.DEFAULT_SERVICES,
            governance.SYSTEM_SCOPE_SERVICES,
            dict(governance.NOT_EXPECTED_UNITS),
        )
        == []
    )


def test_system_scope_units_are_never_listed() -> None:
    """The user-scope query (`systemctl --user`) reports a system-scope unit as
    `not-found`: listing one there would be a false critical every day. A name that
    exists only under `infra/systemd/system/` is in the system-scope inventory or
    the exclusion table, never in the user-scope list (#3598)."""
    system_dir = _SYSTEMD_DIR / "system"
    system_only = {path.name for path in system_dir.rglob("nhms-node27-*")} - {
        path.name for path in _SYSTEMD_DIR.rglob("nhms-node27-*") if system_dir not in path.parents
    }
    assert system_only, "no system-scope node-27 unit file found; the guard below would be vacuous"
    assert system_only <= set(governance.SYSTEM_SCOPE_SERVICES) | set(governance.NOT_EXPECTED_UNITS)
    assert not system_only & {_unit_file_name(unit) for unit in governance.DEFAULT_SERVICES}


def test_names_the_unit_file_glob_cannot_catch_are_pinned() -> None:
    """The display API is outside the `nhms-node27-*` glob and the download
    template files are excluded, so removing one of these list entries leaves the
    inventory check green; pin them by name."""
    pinned = {"nhms-display-api.service"} | {
        f"nhms-node27-download@{model}.{suffix}" for model in ("GFS", "IFS") for suffix in ("service", "timer")
    }
    assert pinned <= set(governance.DEFAULT_SERVICES)


def test_default_services_carry_the_lanes_3593_found_missing() -> None:
    expected = {
        f"nhms-node27-{lane}.{suffix}"
        for lane in (
            "download-health-alert",
            "mvt-cache-retention",
            "parse-failure-residency-alert",
            "resource-governance",
        )
        for suffix in ("service", "timer")
    }
    assert expected <= set(governance.DEFAULT_SERVICES)
    assert len(set(governance.DEFAULT_SERVICES)) == len(governance.DEFAULT_SERVICES)


@pytest.mark.parametrize(
    ("change", "expected"),
    (
        ("extra-timer-file", ["unregistered: nhms-node27-new-lane.timer"]),
        ("listed-and-excluded", [f"listed and excluded: {_RESIDENCY_TIMER}"]),
        ("excluded-without-reason", ["excluded without a reason: nhms-node27-timeseries-compression-replay.service"]),
        ("phantom-name", ["listed without a file: nhms-node27-ghost.timer"]),
        ("extra-system-timer-file", ["unregistered: nhms-node27-new-system-lane.timer"]),
        ("system-name-unregistered", [f"unregistered: {_CANONICAL_SERVICE}"]),
        (
            "system-name-moved-to-user-list",
            [
                f"unregistered: {_CANONICAL_TIMER}",
                f"system-scope file listed as a user unit: {_CANONICAL_TIMER}",
            ],
        ),
        (
            "user-name-moved-to-system-list",
            [
                f"unregistered: {_RESIDENCY_TIMER}",
                f"user-scope file listed as a system unit: {_RESIDENCY_TIMER}",
            ],
        ),
        (
            "listed-in-both-scopes",
            [
                f"listed in both scopes: {_CANONICAL_TIMER}",
                f"system-scope file listed as a user unit: {_CANONICAL_TIMER}",
            ],
        ),
        ("system-name-listed-and-excluded", [f"listed and excluded: {_CANONICAL_TIMER}"]),
    ),
)
def test_inventory_check_bites_on_a_copy_of_the_unit_directory(tmp_path: Path, change: str, expected: list) -> None:
    """The inventory check is only a guard if it goes red; run it on a copy of
    `infra/systemd` with one defect each."""
    for path in (*_SYSTEMD_DIR.rglob("nhms-node27-*"), _SYSTEMD_DIR / "nhms-display-api.service"):
        copy = tmp_path / path.relative_to(_SYSTEMD_DIR)
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(path.read_bytes())
    listed = governance.DEFAULT_SERVICES
    system_listed = governance.SYSTEM_SCOPE_SERVICES
    excluded = dict(governance.NOT_EXPECTED_UNITS)
    assert _inventory_problems(tmp_path, listed, system_listed, excluded) == []
    if change == "extra-timer-file":
        (tmp_path / "nhms-node27-new-lane.timer").write_text("[Timer]\n", encoding="utf-8")
    elif change == "listed-and-excluded":
        excluded[_RESIDENCY_TIMER] = "x"
    elif change == "excluded-without-reason":
        excluded["nhms-node27-timeseries-compression-replay.service"] = " "
    elif change == "phantom-name":
        listed = (*listed, "nhms-node27-ghost.timer")
    elif change == "extra-system-timer-file":
        (tmp_path / "system/nhms-node27-new-system-lane.timer").write_text("[Timer]\n", encoding="utf-8")
    elif change == "system-name-unregistered":
        system_listed = tuple(unit for unit in system_listed if unit != _CANONICAL_SERVICE)
    elif change == "system-name-moved-to-user-list":
        system_listed = tuple(unit for unit in system_listed if unit != _CANONICAL_TIMER)
        listed = (*listed, _CANONICAL_TIMER)
    elif change == "user-name-moved-to-system-list":
        listed = tuple(unit for unit in listed if unit != _RESIDENCY_TIMER)
        system_listed = (*system_listed, _RESIDENCY_TIMER)
    elif change == "listed-in-both-scopes":
        listed = (*listed, _CANONICAL_TIMER)
    else:
        excluded[_CANONICAL_TIMER] = "x"
    assert _inventory_problems(tmp_path, listed, system_listed, excluded) == expected


def test_listed_unit_not_found_is_critical_and_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A listed unit systemd does not know (`LoadState=not-found`) is a lane
    that was never installed: one critical recommendation naming it, the
    critical exit the `OnFailure=` mail hangs on, and the unit in the mail."""
    unit = "nhms-node27-download@GFS.timer"
    rc, receipt, err, _ = _audit_with_systemctl(
        monkeypatch, tmp_path, capsys, _installed_replies(**{unit: _NEVER_INSTALLED_REPLY}), "not-found"
    )

    assert rc == 1
    assert receipt["status"] == "completed"
    assert [(item["severity"], item["code"], item["evidence"]) for item in receipt["recommendations"]] == [
        ("critical", "SYSTEMD_UNIT_NOT_LOADED", {"unit": unit, "LoadState": "not-found", "UnitFileState": ""})
    ]
    assert err.splitlines() == [
        f"{_CRITICAL_ANCHOR}SYSTEMD_UNIT_NOT_LOADED",
        f"systemd unit: unit={unit} LoadState=not-found UnitFileState=",
    ]


def test_two_missing_units_are_two_findings_in_inventory_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    replies = _installed_replies(
        **{
            _RESIDENCY_TIMER: _NEVER_INSTALLED_REPLY,
            "nhms-node27-download-health-alert.timer": _DISABLED_TIMER_REPLY,
            "nhms-node27-autopipe.service": _NEVER_INSTALLED_REPLY,
        }
    )
    rc, receipt, err, _ = _audit_with_systemctl(monkeypatch, tmp_path, capsys, replies, "two")

    assert rc == 1
    assert [(item["code"], item["evidence"]["unit"]) for item in receipt["recommendations"]] == [
        ("SYSTEMD_UNIT_NOT_LOADED", "nhms-node27-autopipe.service"),
        ("SYSTEMD_TIMER_NOT_ENABLED", "nhms-node27-download-health-alert.timer"),
        ("SYSTEMD_UNIT_NOT_LOADED", _RESIDENCY_TIMER),
    ]
    assert [line for line in err.splitlines() if line.startswith(_CRITICAL_ANCHOR)] == [
        f"{_CRITICAL_ANCHOR}SYSTEMD_UNIT_NOT_LOADED",
        f"{_CRITICAL_ANCHOR}SYSTEMD_TIMER_NOT_ENABLED",
        f"{_CRITICAL_ANCHOR}SYSTEMD_UNIT_NOT_LOADED",
    ]


def test_loaded_enabled_and_static_units_raise_no_unit_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Control: timers `enabled`, services `static`, and a loaded `disabled`
    `.service` (only timers are judged on their unit-file state) → nothing."""
    disabled_service = "nhms-display-api.service"
    replies = _installed_replies(**{disabled_service: _DISABLED_TIMER_REPLY})
    rc, receipt, err, _ = _audit_with_systemctl(monkeypatch, tmp_path, capsys, replies, "control")

    assert receipt["systemd"]["services"][disabled_service]["properties"]["UnitFileState"] == "disabled"
    assert (rc, receipt["recommendations"], err) == (0, [], "")


def test_excluded_units_are_never_queried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, _, _, calls = _audit_with_systemctl(monkeypatch, tmp_path, capsys, _installed_replies(), "queried")

    queried = [argv[argv.index("show") + 1] for argv in calls if "show" in argv]
    assert queried == list(governance.DEFAULT_SERVICES) + list(governance.SYSTEM_SCOPE_SERVICES)
    excluded = governance.NOT_EXPECTED_UNITS
    assert not [argv for argv in calls if any(name in token for name in excluded for token in argv)]


@pytest.mark.parametrize(
    "systemd",
    (
        None,
        {"units": []},
        {"services": {_RESIDENCY_TIMER: {"command": {"status": "failed"}, "properties": {}}}},
        {"services": {_RESIDENCY_TIMER: {"command": {"status": "unavailable"}, "properties": {}}}},
        {"services": {_RESIDENCY_TIMER: {"command": {"status": "timeout"}, "properties": {}}}},
        {"services": {_RESIDENCY_TIMER: {"command": {"status": "ok"}, "properties": {"Id": "stub"}}}},
        {"services": {_RESIDENCY_TIMER: {"command": {"status": "ok"}, "properties": {"LoadState": "loaded"}}}},
    ),
    ids=("no-section", "other-shape", "show-failed", "no-systemctl", "show-timeout", "no-load-state", "no-file-state"),
)
def test_unobserved_unit_state_raises_no_unit_finding(systemd: object) -> None:
    """The collect-failed path keeps its pre-#3593 behaviour: state that was not
    observed is recorded in the receipt and judged by nothing — a missing
    answer is not evidence that a unit is missing."""
    receipt = _healthy_receipt(_maintenance_section([]))
    if systemd is not None:
        receipt["systemd"] = systemd
    assert governance._recommendations(receipt, governance.AuditThresholds()) == []


def _unit_codes(unit: str, reply: str) -> list[str]:
    """Codes raised for one unit whose `systemctl show` answered `reply`, through the
    real collector (so `UnitFileState=` parses to an empty value) and the real rule."""
    calls: list[list[str]] = []
    receipt = _healthy_receipt(_maintenance_section([]))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(governance, "_run_command", _fake_systemctl({unit: reply}, calls))
        receipt["systemd"] = governance.collect_systemd([unit])
    return [item["code"] for item in governance._recommendations(receipt, governance.AuditThresholds())]


def _show_reply(load_state: str, unit_file_state: str | None) -> str:
    """A `systemctl show` reply; `unit_file_state=None` leaves the property out entirely."""
    reply = f"Id=stub\nLoadState={load_state}\nActiveState=inactive\nSubState=dead\n"
    return reply if unit_file_state is None else reply + f"UnitFileState={unit_file_state}\n"


_LISTED_SERVICE = "nhms-node27-autopipe.service"


@pytest.mark.parametrize("unit", (_LISTED_SERVICE, _RESIDENCY_TIMER), ids=("service", "timer"))
@pytest.mark.parametrize(
    ("load_state", "unit_file_state"),
    (("not-found", ""), ("masked", "masked"), ("bad-setting", ""), ("error", ""), ("masked", "disabled")),
    ids=("not-found", "masked", "bad-setting", "error", "masked-disabled"),
)
def test_any_load_state_but_loaded_is_not_loaded_and_only_that(
    unit: str, load_state: str, unit_file_state: str
) -> None:
    """In none of these states can the lane run; one code, never both for one unit."""
    assert _unit_codes(unit, _show_reply(load_state, unit_file_state)) == ["SYSTEMD_UNIT_NOT_LOADED"]


@pytest.mark.parametrize("unit_file_state", ("disabled", "static", "enabled-runtime", ""))
def test_loaded_timer_not_enabled_is_a_finding(unit_file_state: str) -> None:
    """A reported empty `UnitFileState=` is observed, and it is not `enabled`."""
    assert _unit_codes(_RESIDENCY_TIMER, _show_reply("loaded", unit_file_state)) == ["SYSTEMD_TIMER_NOT_ENABLED"]


@pytest.mark.parametrize(
    ("unit", "unit_file_state"),
    (
        (_RESIDENCY_TIMER, "enabled"),
        (_RESIDENCY_TIMER, None),
        (_LISTED_SERVICE, "static"),
        (_LISTED_SERVICE, "disabled"),
        (_LISTED_SERVICE, ""),
        (_LISTED_SERVICE, None),
    ),
    ids=("timer-enabled", "timer-no-file-state", "service-static", "service-disabled", "service-empty", "service-none"),
)
def test_loaded_unit_without_a_unit_finding(unit: str, unit_file_state: str | None) -> None:
    """Control, the unobserved timer file state, and services (never judged on `UnitFileState`)."""
    assert _unit_codes(unit, _show_reply("loaded", unit_file_state)) == []


@pytest.mark.parametrize("status", ("failed", "timeout", "unavailable"))
def test_unqueryable_systemctl_leaves_the_exit_code_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], status: str
) -> None:
    """Could not look is not missing: through `main`, every `show` failing gives
    the exit code and recommendations of a run with nothing wrong."""
    healthy = _healthy_receipt(_maintenance_section([]))
    working_set = {**healthy["working_set"], "projection_status": "no_uncompressed_chunk"}
    monkeypatch.setattr(governance, "collect_filesystem", lambda _config: json.loads(json.dumps(healthy["filesystem"])))
    monkeypatch.setattr(governance, "collect_postgres", lambda _url: json.loads(json.dumps(healthy["postgres"])))
    monkeypatch.setattr(governance, "collect_working_set", lambda *_a, **_k: dict(working_set))
    monkeypatch.setattr(governance, "_run_command", lambda args, **_k: {"status": status, "args": list(args)})

    summary_path = tmp_path / "governance.json"
    rc = governance.main(["--summary-path", str(summary_path), "--quiet"])
    receipt = json.loads(summary_path.read_text(encoding="utf-8"))

    assert receipt["systemd"]["services"][_RESIDENCY_TIMER]["properties"] == {}
    assert (rc, receipt["recommendations"], capsys.readouterr().err) == (0, [], "")


# ---------------------------------------------------------------------------
# #3598 — the audit reads its system-scope lane units too
# ---------------------------------------------------------------------------

_SYSTEM_ALERT_TEMPLATE = "nhms-node27-system-unit-failure-alert@.service"
#: The `systemctl … show <unit>` property arguments of every unit query, in order.
_SHOW_PROPERTY_ARGS = [
    token
    for name in (
        "Id",
        "ActiveState",
        "SubState",
        "Result",
        "ExecMainStatus",
        "MemoryCurrent",
        "NRestarts",
        "LoadState",
        "UnitFileState",
    )
    for token in ("-p", name)
]
#: The user-scope remedies as #3593 shipped them; a system-scope finding must not change them.
_USER_NOT_LOADED_ACTION = (
    "Install (or unmask / fix) the unit on node-27 from infra/systemd/, or list it in NOT_EXPECTED_UNITS with a reason."
)
_USER_NOT_ENABLED_ACTION = (
    "Enable the timer (systemctl --user enable --now), or list it in NOT_EXPECTED_UNITS with a reason."
)
_SYSTEM_RUNBOOK = "docs/runbooks/production-ops/artifacts-and-storage.md"


def _show_target(argv: list[str]) -> str:
    return argv[argv.index("show") + 1]


def test_each_scope_is_queried_with_its_own_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """User-scope units with `--user`, system-scope units without it, the same property
    list for both; excluded names in neither; the system answers under `system_services`."""
    calls: list[list[str]] = []
    monkeypatch.setattr(governance, "_run_command", _fake_systemctl({}, calls))

    payload = governance.collect_systemd(governance.DEFAULT_SERVICES)

    shows = [argv for argv in calls if "show" in argv]
    user = [argv for argv in shows if "--user" in argv]
    system = [argv for argv in shows if "--user" not in argv]
    assert [_show_target(argv) for argv in user] == list(governance.DEFAULT_SERVICES)
    assert [_show_target(argv) for argv in system] == [_CANONICAL_SERVICE, _CANONICAL_TIMER]
    for argv in user:
        target = _show_target(argv)
        assert argv == ["systemctl", "--user", "--no-pager", "--plain", "show", target, *_SHOW_PROPERTY_ARGS]
    for argv in system:
        assert argv == ["systemctl", "--no-pager", "--plain", "show", _show_target(argv), *_SHOW_PROPERTY_ARGS]
    # No system-scope `list-timers`: the only other call is the user-scope one.
    assert [argv for argv in calls if "show" not in argv] == [
        ["systemctl", "--user", "list-timers", "--all", "--no-pager"]
    ]
    excluded = governance.NOT_EXPECTED_UNITS
    assert not [argv for argv in calls if any(name in token for name in excluded for token in argv)]
    assert list(payload.get("system_services", {})) == [_CANONICAL_SERVICE, _CANONICAL_TIMER]
    for unit in (_CANONICAL_SERVICE, _CANONICAL_TIMER):
        observed = payload["system_services"][unit]
        assert observed["command"]["args"] == system[[_show_target(argv) for argv in system].index(unit)]
        assert observed["properties"]["LoadState"] == "loaded"


def test_system_scope_leaves_the_user_scope_receipt_shape_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """`systemd.services` / `systemd.timers` are what a run without any system-scope
    unit produces from the same answers; the system answers sit beside them."""
    replies = {_CANONICAL_TIMER: _NEVER_INSTALLED_REPLY, _COVERAGE_TIMER: _DISABLED_TIMER_REPLY}
    monkeypatch.setattr(governance, "_run_command", _fake_systemctl(replies, []))
    with_system = governance.collect_systemd(governance.DEFAULT_SERVICES)
    monkeypatch.setattr(governance, "SYSTEM_SCOPE_SERVICES", (), raising=False)
    without_system = governance.collect_systemd(governance.DEFAULT_SERVICES)

    assert set(with_system) == {"services", "timers", "system_services"}
    assert with_system["services"] == without_system["services"]
    assert with_system["timers"] == without_system["timers"]
    assert list(with_system["services"]) == list(governance.DEFAULT_SERVICES)
    assert without_system.get("system_services") == {}


def _system_scope_findings(replies: dict[str, str]) -> tuple[list[dict], dict]:
    """Recommendations and the `systemd` section for one collection in which the system-scope
    units answer from `replies` (absent: loaded + enabled), through the real collector and rule."""
    receipt = _healthy_receipt(_maintenance_section([]))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(governance, "_run_command", _fake_systemctl(replies, []))
        receipt["systemd"] = governance.collect_systemd(())
    return governance._recommendations(receipt, governance.AuditThresholds()), receipt["systemd"]


@pytest.mark.parametrize("unit", (_CANONICAL_SERVICE, _CANONICAL_TIMER), ids=("service", "timer"))
@pytest.mark.parametrize(
    ("load_state", "unit_file_state"), (("not-found", ""), ("masked", "masked")), ids=("not-found", "masked")
)
def test_system_scope_unit_not_loaded_is_critical(unit: str, load_state: str, unit_file_state: str) -> None:
    findings, _ = _system_scope_findings({unit: _show_reply(load_state, unit_file_state)})
    assert [(item["severity"], item["code"], item["evidence"]) for item in findings] == [
        (
            "critical",
            "SYSTEMD_UNIT_NOT_LOADED",
            {"unit": unit, "LoadState": load_state, "UnitFileState": unit_file_state, "scope": "system"},
        )
    ]


@pytest.mark.parametrize("unit_file_state", ("disabled", ""), ids=("disabled", "empty"))
def test_system_scope_timer_not_enabled_is_critical(unit_file_state: str) -> None:
    findings, _ = _system_scope_findings({_CANONICAL_TIMER: _show_reply("loaded", unit_file_state)})
    assert [(item["severity"], item["code"], item["evidence"]) for item in findings] == [
        (
            "critical",
            "SYSTEMD_TIMER_NOT_ENABLED",
            {"unit": _CANONICAL_TIMER, "LoadState": "loaded", "UnitFileState": unit_file_state, "scope": "system"},
        )
    ]


@pytest.mark.parametrize(
    "replies",
    (
        {_CANONICAL_SERVICE: _STATIC_SERVICE_REPLY, _CANONICAL_TIMER: _ENABLED_TIMER_REPLY},
        {_CANONICAL_TIMER: _show_reply("loaded", None)},
        {_CANONICAL_TIMER: "Id=stub\nActiveState=inactive\nUnitFileState=disabled\n"},
        {_CANONICAL_SERVICE: "Id=stub\nActiveState=inactive\n"},
    ),
    ids=("healthy", "timer-no-file-state", "timer-no-load-state", "service-no-load-state"),
)
def test_system_scope_loaded_or_unobserved_raises_nothing(replies: dict[str, str]) -> None:
    findings, systemd = _system_scope_findings(replies)
    assert findings == []
    assert set(systemd.get("system_services", {})) == {_CANONICAL_SERVICE, _CANONICAL_TIMER}


def _system_scope_failing(status: str, user_replies: dict[str, str], calls: list[list[str]]):
    """`_run_command` stand-in: every call without `--user` (the system manager) ends with
    `status`; user-scope calls answer as `_fake_systemctl(user_replies)`."""
    user = _fake_systemctl(user_replies, calls)

    def _run(args, *, timeout: int = 20) -> dict:
        argv = list(args)
        if "--user" in argv:
            return user(argv, timeout=timeout)
        calls.append(argv)
        return {"status": status, "args": argv}

    return _run


@pytest.mark.parametrize("status", ("failed", "timeout", "unavailable"))
def test_unreadable_system_manager_raises_nothing_and_keeps_the_failed_query(status: str) -> None:
    receipt = _healthy_receipt(_maintenance_section([]))
    calls: list[list[str]] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(governance, "_run_command", _system_scope_failing(status, {}, calls))
        receipt["systemd"] = governance.collect_systemd(())
    assert governance._recommendations(receipt, governance.AuditThresholds()) == []
    system = receipt["systemd"].get("system_services", {})
    assert list(system) == [_CANONICAL_SERVICE, _CANONICAL_TIMER]
    for unit in system:
        assert system[unit]["command"]["status"] == status
        assert system[unit]["properties"] == {}


@pytest.mark.parametrize("key", ("services", "system_services"))
@pytest.mark.parametrize(("status", "expected"), (("failed", []), ("ok", ["SYSTEMD_UNIT_NOT_LOADED"])))
def test_status_guard_holds_in_both_maps(key: str, status: str, expected: list) -> None:
    """An injected entry that reports `not-found` but whose `show` did not succeed is not
    observed; the same entry with `ok` is the finding (so the injection itself can bite)."""
    receipt = _healthy_receipt(_maintenance_section([]))
    receipt["systemd"] = {
        key: {_CANONICAL_TIMER: {"command": {"status": status}, "properties": {"LoadState": "not-found"}}}
    }
    findings = governance._recommendations(receipt, governance.AuditThresholds())
    assert [item["code"] for item in findings] == expected


def test_receipt_without_system_services_raises_nothing() -> None:
    """An older receipt (no `system_services` key) is judged as before, without error."""
    receipt = _healthy_receipt(_maintenance_section([]))
    receipt["systemd"] = {
        "services": {_RESIDENCY_TIMER: {"command": {"status": "ok"}, "properties": {"LoadState": "loaded"}}},
        "timers": {"status": "ok"},
    }
    assert governance._recommendations(receipt, governance.AuditThresholds()) == []


def test_user_scope_action_texts_are_unchanged() -> None:
    receipt = _healthy_receipt(_maintenance_section([]))
    receipt["systemd"] = {
        "services": {
            _LISTED_SERVICE: {"command": {"status": "ok"}, "properties": {"LoadState": "not-found"}},
            _RESIDENCY_TIMER: {
                "command": {"status": "ok"},
                "properties": {"LoadState": "loaded", "UnitFileState": "disabled"},
            },
        }
    }
    findings = governance._recommendations(receipt, governance.AuditThresholds())
    assert [item["action"] for item in findings] == [_USER_NOT_LOADED_ACTION, _USER_NOT_ENABLED_ACTION]
    assert [set(item["evidence"]) for item in findings] == [{"unit", "LoadState", "UnitFileState"}] * 2


def test_user_finding_comes_before_the_system_finding_and_keeps_its_texts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    unit = "nhms-node27-download@GFS.timer"
    replies = _installed_replies(**{unit: _NEVER_INSTALLED_REPLY, _CANONICAL_TIMER: _DISABLED_TIMER_REPLY})
    rc, receipt, err, _ = _audit_with_systemctl(monkeypatch, tmp_path, capsys, replies, "both-scopes")

    assert rc == 1
    user, system = receipt["recommendations"]
    assert (user["code"], user["evidence"], user["action"]) == (
        "SYSTEMD_UNIT_NOT_LOADED",
        {"unit": unit, "LoadState": "not-found", "UnitFileState": ""},
        _USER_NOT_LOADED_ACTION,
    )
    assert (system["severity"], system["code"], system["evidence"]) == (
        "critical",
        "SYSTEMD_TIMER_NOT_ENABLED",
        {"unit": _CANONICAL_TIMER, "LoadState": "loaded", "UnitFileState": "disabled", "scope": "system"},
    )
    assert "--user" not in system["action"]
    assert "root" in system["action"]
    assert _SYSTEM_RUNBOOK in system["action"]
    assert err.splitlines() == [
        f"{_CRITICAL_ANCHOR}SYSTEMD_UNIT_NOT_LOADED",
        f"systemd unit: unit={unit} LoadState=not-found UnitFileState=",
        f"{_CRITICAL_ANCHOR}SYSTEMD_TIMER_NOT_ENABLED",
        f"systemd unit: unit={_CANONICAL_TIMER} LoadState=loaded UnitFileState=disabled scope=system",
    ]


def test_system_scope_not_loaded_unit_fails_the_audit_through_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, receipt, err, _ = _audit_with_systemctl(
        monkeypatch, tmp_path, capsys, _installed_replies(**{_CANONICAL_TIMER: _NEVER_INSTALLED_REPLY}), "system"
    )
    assert rc == 1
    assert receipt["status"] == "completed"
    assert receipt["systemd"]["system_services"][_CANONICAL_TIMER]["properties"]["LoadState"] == "not-found"
    assert [item["code"] for item in receipt["recommendations"]] == ["SYSTEMD_UNIT_NOT_LOADED"]
    action = receipt["recommendations"][0]["action"]
    assert "--user" not in action
    assert "root" in action
    assert _SYSTEM_RUNBOOK in action
    assert err.splitlines() == [
        f"{_CRITICAL_ANCHOR}SYSTEMD_UNIT_NOT_LOADED",
        f"systemd unit: unit={_CANONICAL_TIMER} LoadState=not-found UnitFileState= scope=system",
    ]


def _audit_with_run_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], run_command, label: str
) -> tuple[int, dict, str]:
    """`_audit_with_systemctl` with an arbitrary `_run_command` stand-in."""
    healthy = _healthy_receipt(_maintenance_section([]))
    working_set = {**healthy["working_set"], "projection_status": "no_uncompressed_chunk"}
    del working_set["projected_peak_bytes"]
    monkeypatch.setattr(governance, "collect_filesystem", lambda _config: json.loads(json.dumps(healthy["filesystem"])))
    monkeypatch.setattr(governance, "collect_postgres", lambda _url: json.loads(json.dumps(healthy["postgres"])))
    monkeypatch.setattr(governance, "collect_working_set", lambda *_a, **_k: dict(working_set))
    monkeypatch.setattr(governance, "_run_command", run_command)
    summary_path = tmp_path / f"governance-{label}.json"
    rc = governance.main(["--summary-path", str(summary_path), "--quiet"])
    return rc, json.loads(summary_path.read_text(encoding="utf-8")), capsys.readouterr().err


def test_healthy_host_in_both_scopes_exits_as_without_the_systemd_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    healthy = _installed_replies(**{_CANONICAL_SERVICE: _STATIC_SERVICE_REPLY, _CANONICAL_TIMER: _ENABLED_TIMER_REPLY})
    observed = _audit_with_run_command(monkeypatch, tmp_path, capsys, _fake_systemctl(healthy, []), "healthy")
    unobserved = _audit_with_run_command(
        monkeypatch, tmp_path, capsys, lambda args, **_k: {"status": "unavailable", "args": list(args)}, "unobserved"
    )
    assert (observed[0], observed[1]["recommendations"], observed[2]) == (0, [], "")
    assert (observed[0], observed[1]["recommendations"], observed[2]) == (
        unobserved[0],
        unobserved[1]["recommendations"],
        unobserved[2],
    )


@pytest.mark.parametrize("status", ("failed", "timeout", "unavailable"))
def test_unreadable_system_manager_leaves_the_user_scope_finding_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], status: str
) -> None:
    unit = "nhms-node27-download@GFS.timer"
    run = _system_scope_failing(status, _installed_replies(**{unit: _NEVER_INSTALLED_REPLY}), [])
    rc, receipt, err = _audit_with_run_command(monkeypatch, tmp_path, capsys, run, status)
    assert rc == 1
    assert [(item["code"], item["evidence"]["unit"]) for item in receipt["recommendations"]] == [
        ("SYSTEMD_UNIT_NOT_LOADED", unit)
    ]
    assert err.splitlines() == [
        f"{_CRITICAL_ANCHOR}SYSTEMD_UNIT_NOT_LOADED",
        f"systemd unit: unit={unit} LoadState=not-found UnitFileState=",
    ]
    assert receipt["systemd"].get("system_services", {}).get(_CANONICAL_TIMER, {}).get("command") == {
        "status": status,
        "args": ["systemctl", "--no-pager", "--plain", "show", _CANONICAL_TIMER, *_SHOW_PROPERTY_ARGS],
    }


def test_system_scope_inventory_is_the_canonical_retention_lane() -> None:
    assert getattr(governance, "SYSTEM_SCOPE_SERVICES", None) == (_CANONICAL_SERVICE, _CANONICAL_TIMER)


def test_system_alert_template_is_excluded_as_its_user_twin() -> None:
    reason = "Template instantiated by OnFailure=; no standing instance."
    assert governance.NOT_EXPECTED_UNITS[_SYSTEM_ALERT_TEMPLATE] == reason
    assert governance.NOT_EXPECTED_UNITS["nhms-node27-unit-failure-alert@.service"] == reason


def test_every_system_scope_unit_file_is_listed_there_or_excluded() -> None:
    system_listed = set(getattr(governance, "SYSTEM_SCOPE_SERVICES", ()))
    files = sorted(
        path.name
        for pattern in ("nhms-node27-*.service", "nhms-node27-*.timer")
        for path in (_SYSTEMD_DIR / "system").rglob(pattern)
    )
    assert files, "no system-scope node-27 unit file found; the check below would be vacuous"
    assert [name for name in files if name not in system_listed and name not in governance.NOT_EXPECTED_UNITS] == []


def test_scopes_never_cross_and_no_name_is_in_two_tables() -> None:
    system_dir = _SYSTEMD_DIR / "system"
    system_files = {path.name for path in system_dir.rglob("nhms-node27-*")}
    other_files = {path.name for path in _SYSTEMD_DIR.rglob("nhms-node27-*") if system_dir not in path.parents}
    user_listed = set(governance.DEFAULT_SERVICES)
    system_listed = set(getattr(governance, "SYSTEM_SCOPE_SERVICES", ()))
    excluded = set(governance.NOT_EXPECTED_UNITS)

    assert not (system_files - other_files) & {_unit_file_name(unit) for unit in user_listed}
    assert not (other_files - system_files) & {_unit_file_name(unit) for unit in system_listed}
    assert not user_listed & system_listed
    assert not user_listed & excluded
    assert not system_listed & excluded
