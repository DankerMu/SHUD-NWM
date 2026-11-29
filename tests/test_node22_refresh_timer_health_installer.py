"""The compute role's refresh-timer probe: the installer and the probe's unit files.

Partition (#2532 partition of the 3456-line / 202-case
tests/test_node22_refresh_timer_health.py).
R15: the installer never mutates the four protected
units, lands and rolls back the probe units byte-identical, and its
protected-unit assertion and read-back accept sets actually bite per unit type
(C2). Runs ``scripts/install_node22_refresh_timer_health.sh`` as a subprocess
against a fake ``systemctl`` and ``read_text``s both probe units and the probe
runbook section.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.node22_refresh_timer_health_helpers import (
    INSTALLER,
    PROBE_UNITS,
    PROTECTED_UNITS,
    _installer_fake_systemctl,
    _probe_runbook_section,
    _probe_timer_state,
    _run_installer,
)

# ---------------------------------------------------------------------------
# R15 -- the installer never touches the four protected units
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["--install", "--enable", "--rollback"])
def test_r15_installer_never_mutates_a_protected_unit(tmp_path: Path, action: str) -> None:
    if action != "--install":
        _run_installer(tmp_path, "--install")
    completed, log = _run_installer(tmp_path, action)

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["protected_unchanged"] is True
    mutating = []
    for line in log.read_text().splitlines():
        argv = line.split()
        if len(argv) >= 2 and argv[1] in {
            "enable",
            "disable",
            "start",
            "stop",
            "restart",
        }:
            mutating.append(line)
    for line in mutating:
        assert not any(unit in line for unit in PROTECTED_UNITS), line
        assert any(unit in line for unit in PROBE_UNITS), line
    # The protected units are only ever read.
    for line in log.read_text().splitlines():
        if any(unit in line for unit in PROTECTED_UNITS):
            assert line.split()[1] in {"is-enabled", "is-active"}, line


def test_r15_install_lands_the_units_byte_identical_and_rollback_removes_them(
    tmp_path: Path,
) -> None:
    repo = Path(__file__).resolve().parents[1]
    completed, _log = _run_installer(tmp_path, "--install")

    assert completed.returncode == 0, completed.stderr
    for unit in PROBE_UNITS:
        assert (tmp_path / "units" / unit).read_bytes() == (
            repo / "infra" / "systemd" / unit
        ).read_bytes()
    assert (tmp_path / "receipts").stat().st_mode & 0o777 == 0o700

    completed, _log = _run_installer(tmp_path, "--rollback")

    assert completed.returncode == 0, completed.stderr
    for unit in PROBE_UNITS:
        assert not (tmp_path / "units" / unit).exists()


def test_r15_installer_rejects_an_unknown_action(tmp_path: Path) -> None:
    completed, _log = _run_installer(tmp_path, "--arm-everything")

    assert completed.returncode == 2


# ---------------------------------------------------------------------------
# Unit files
# ---------------------------------------------------------------------------


def test_probe_units_declare_the_documented_shape() -> None:
    systemd_root = Path(__file__).resolve().parents[1] / "infra" / "systemd"
    service = (systemd_root / "nhms-node22-refresh-timer-health.service").read_text()
    timer = (systemd_root / "nhms-node22-refresh-timer-health.timer").read_text()
    refresh_service = (
        systemd_root / "nhms-scheduler-file-provider-refresh.service"
    ).read_text()

    assert "Type=oneshot" in service
    assert "TimeoutStartSec=" in service
    # The directive itself must be absent (the unit's comment explains why).
    assert not any(
        line.strip().startswith("PrivateTmp") for line in service.splitlines()
    )
    assert "scripts/node22_refresh_timer_health.py" in service
    # Same DB selector clearing the refresh service uses -- the compute role is permanently DB-free
    # and the probe must not inherit a libpq selector.
    probe_unset = next(
        line for line in service.splitlines() if line.startswith("UnsetEnvironment=")
    )
    refresh_unset = next(
        line for line in refresh_service.splitlines() if line.startswith("UnsetEnvironment=")
    )
    assert probe_unset == refresh_unset
    assert "OnCalendar=hourly" in timer
    assert "Persistent=true" in timer
    assert "Unit=nhms-node22-refresh-timer-health.service" in timer


# ---------------------------------------------------------------------------
# R15 (C2) -- the protected-unit assertion actually bites, per unit TYPE
# ---------------------------------------------------------------------------

PROBE_TIMER = "nhms-node22-refresh-timer-health.timer"


@pytest.mark.parametrize(
    "timer_unit",
    ["nhms-compute-scheduler.timer", "nhms-scheduler-file-provider-refresh.timer"],
)
@pytest.mark.parametrize(
    ("query", "divergent"),
    [("is-enabled", "disabled"), ("is-active", "inactive")],
)
def test_r15_a_divergent_timer_read_aborts_the_install_and_the_trap_backs_it_out(
    tmp_path: Path, timer_unit: str, query: str, divergent: str
) -> None:
    """For the two TIMERS both fields are compared, and the assertion must
    actually bite: the run aborts AND the ERR trap removes the probe units it
    had just laid down.  Asserting the trap's side effect, not the exit status:
    `set -e` alone exits non-zero without ever running the trap.
    """
    completed, _log = _run_installer(
        tmp_path, "--install", diverge=f"{timer_unit}.{query}", diverge_value=divergent
    )

    assert completed.returncode != 0
    for unit in PROBE_UNITS:
        assert not (tmp_path / "units" / unit).exists(), (
            f"the ERR trap never ran: {unit} was left installed"
        )


def test_r15_a_divergent_oneshot_unit_file_state_still_aborts_the_install(
    tmp_path: Path,
) -> None:
    """`UnitFileState` IS compared for the oneshot services -- it is what
    "unchanged" means for a unit whose activity is driven by its timer."""
    completed, _log = _run_installer(
        tmp_path,
        "--install",
        diverge="nhms-compute-scheduler.service.is-enabled",
        diverge_value="disabled",
    )

    assert completed.returncode != 0
    for unit in PROBE_UNITS:
        assert not (tmp_path / "units" / unit).exists()


@pytest.mark.parametrize(
    "oneshot",
    ["nhms-compute-scheduler.service", "nhms-scheduler-file-provider-refresh.service"],
)
def test_r15_a_oneshot_flipping_active_mid_run_does_not_fire_the_assertion(
    tmp_path: Path, oneshot: str
) -> None:
    """The paired negative case.

    A timer-driven oneshot's `is-active` legitimately flips on its own cadence
    -- the compute scheduler every 5 minutes, the refresh service between
    02:15Z and about 08:45Z (timer 02:15Z, up to 30 min of jitter, then
    TimeoutStartSec=21600).  Comparing it would make the assertion fire on a unit
    nobody touched, and an installer that aborts and rolls back on that false
    positive turns arming into a retry loop.
    """
    completed, _log = _run_installer(
        tmp_path, "--install", diverge=f"{oneshot}.is-active", diverge_value="inactive"
    )

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["protected_unchanged"] is True
    for unit in PROBE_UNITS:
        assert (tmp_path / "units" / unit).exists()


def test_r15_enable_restores_the_probe_timer_when_the_assertion_fires(
    tmp_path: Path,
) -> None:
    """C1(a): `--enable` arms an ERR trap BEFORE `enable --now`, mirroring the
    sibling installer's `enable_failure_restore`.  Without it a failed
    post-arming assertion leaves the probe timer armed with an exit code of 1.
    """
    installed, _log = _run_installer(tmp_path, "--install")
    assert installed.returncode == 0, installed.stderr
    assert _probe_timer_state(tmp_path) == ("disabled", "inactive")

    completed, log = _run_installer(
        tmp_path,
        "--enable",
        diverge="nhms-scheduler-file-provider-refresh.timer.is-active",
        diverge_value="inactive",
    )
    lines = log.read_text().splitlines()
    armed = [index for index, line in enumerate(lines) if line.startswith("--user enable --now")]

    assert completed.returncode != 0
    assert armed, "the installer never reached `enable --now`"
    assert any(
        line.startswith("--user disable") and PROBE_TIMER in line
        for line in lines[armed[0] + 1 :]
    ), "the ERR trap never restored the probe timer's pre-invocation state"
    assert _probe_timer_state(tmp_path) == ("disabled", "inactive")


def test_r15_enable_leaves_the_probe_timer_armed_on_the_happy_path(
    tmp_path: Path,
) -> None:
    installed, _log = _run_installer(tmp_path, "--install")
    assert installed.returncode == 0, installed.stderr

    completed, _log = _run_installer(tmp_path, "--enable")

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["status"] == "enabled_active"
    assert _probe_timer_state(tmp_path) == ("enabled", "active")


def test_r15_the_probe_installer_runs_with_errtrace() -> None:
    """`-E` is what lets the top-level ERR traps see an assertion failing inside
    a function body; without it the trap never runs."""
    assert "set -Eeuo pipefail" in INSTALLER.read_text()


PROTECTED_QUERIES = (
    "--user is-enabled nhms-compute-scheduler.timer",
    "--user is-active nhms-compute-scheduler.timer",
    "--user is-enabled nhms-scheduler-file-provider-refresh.timer",
    "--user is-active nhms-scheduler-file-provider-refresh.timer",
    "--user is-enabled nhms-compute-scheduler.service",
    "--user is-enabled nhms-scheduler-file-provider-refresh.service",
)


@pytest.mark.parametrize(
    ("diverge", "divergent"),
    [
        ("nhms-scheduler-file-provider-refresh.timer.is-active", "inactive"),
        ("nhms-compute-scheduler.service.is-enabled", "disabled"),
    ],
)
def test_r15_rollback_does_not_report_success_when_a_protected_unit_moved(
    tmp_path: Path, diverge: str, divergent: str
) -> None:
    """`--rollback` has no trap: its protected-unit assertion is the only thing
    between "a protected unit moved under the rollback" and a printed
    `{"status":"rolled_back","protected_unchanged":true}`.

    The probe units are removed either way (`remove_probe_units` runs first),
    so that is not evidence.  The evidence is the success document: it must not
    be emitted, and the divergent unit must have been re-read AFTER the removal.
    """
    installed, install_log = _run_installer(tmp_path, "--install")
    assert installed.returncode == 0, installed.stderr
    install_log.write_text("")  # the fake appends; read only this invocation

    completed, log = _run_installer(
        tmp_path, "--rollback", diverge=diverge, diverge_value=divergent
    )
    lines = log.read_text().splitlines()
    unit, query = diverge.rsplit(".", 1)
    reads = [index for index, line in enumerate(lines) if line == f"--user {query} {unit}"]
    reloads = [index for index, line in enumerate(lines) if line == "--user daemon-reload"]

    assert completed.stdout == "", (
        f"--rollback reported success over a moved protected unit: {completed.stdout}"
    )
    assert completed.returncode != 0
    assert len(reads) == 2, lines
    assert reloads and reads[1] > reloads[-1], (
        f"the protected units were not re-read after the rollback acted: {lines}"
    )
    for probe_unit in PROBE_UNITS:
        assert not (tmp_path / "units" / probe_unit).exists()


def test_rollback_refuses_success_when_systemctl_refused_to_disarm_the_probe(
    tmp_path: Path,
) -> None:
    """`remove_probe_units` guards `disable --now` with `|| true` -- it is also the
    `--install` ERR trap body -- so a refused disarm used to fall straight
    through to `rolled_back`, exit 0, with the probe timer still armed.

    The outcome is what is asserted: the timer really is still enabled and
    active afterwards, and `--rollback` does not claim otherwise.
    """
    assert _run_installer(tmp_path, "--install")[0].returncode == 0
    enabled, _log = _run_installer(tmp_path, "--enable")
    assert enabled.returncode == 0, enabled.stderr
    assert _probe_timer_state(tmp_path) == ("enabled", "active")

    completed, _log = _run_installer(tmp_path, "--rollback", fail_verb="disable")

    assert _probe_timer_state(tmp_path) == ("enabled", "active")
    assert "rolled_back" not in completed.stdout, completed.stdout
    assert completed.returncode != 0
    assert "still enabled" in completed.stderr


def test_rollback_of_an_armed_probe_succeeds_when_systemctl_complies(
    tmp_path: Path,
) -> None:
    """The paired positive case: the read-back must not refuse a real disarm."""
    assert _run_installer(tmp_path, "--install")[0].returncode == 0
    assert _run_installer(tmp_path, "--enable")[0].returncode == 0

    completed, _log = _run_installer(tmp_path, "--rollback")

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {"status": "rolled_back", "protected_unchanged": True}
    assert _probe_timer_state(tmp_path) == ("disabled", "inactive")
    for probe_unit in PROBE_UNITS:
        assert not (tmp_path / "units" / probe_unit).exists()


# The read-back's closed accept sets (`--install` and `--rollback`).
# `test_the_read_back_accept_sets_are_the_installers_own_case_arms` reads them
# against the installer's `case` arms, and
# `test_the_runbook_states_exactly_the_rollback_accept_sets` against the
# runbook table; the parametrized tests below exercise them by behaviour.
# `""` is "no stdout answer".
ROLLBACK_ACCEPTED_IS_ENABLED = ("disabled", "static", "not-found", "")
ROLLBACK_ACCEPTED_IS_ACTIVE = ("inactive", "failed")
ROLLBACK_REFUSED_IS_ENABLED = ("enabled", "enabled-runtime", "linked", "masked", "alias")
ROLLBACK_REFUSED_IS_ACTIVE = ("active", "activating", "reloading", "deactivating", "")


@pytest.mark.parametrize("is_enabled", ROLLBACK_ACCEPTED_IS_ENABLED)
@pytest.mark.parametrize("is_active", ROLLBACK_ACCEPTED_IS_ACTIVE)
def test_rollback_accepts_every_stopped_probe_state(
    tmp_path: Path, is_enabled: str, is_active: str
) -> None:
    assert _run_installer(tmp_path, "--install")[0].returncode == 0

    completed, _log = _run_installer(
        tmp_path,
        "--rollback",
        probe_answers={"is-enabled": is_enabled, "is-active": is_active},
    )

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["status"] == "rolled_back"


@pytest.mark.parametrize(
    ("is_enabled", "is_active"),
    [(value, "inactive") for value in ROLLBACK_REFUSED_IS_ENABLED]
    + [("disabled", value) for value in ROLLBACK_REFUSED_IS_ACTIVE],
)
def test_rollback_refuses_every_state_that_can_still_fire(
    tmp_path: Path, is_enabled: str, is_active: str
) -> None:
    assert _run_installer(tmp_path, "--install")[0].returncode == 0

    completed, _log = _run_installer(
        tmp_path,
        "--rollback",
        probe_answers={"is-enabled": is_enabled, "is-active": is_active},
    )

    assert "rolled_back" not in completed.stdout, completed.stdout
    assert completed.returncode != 0


def test_the_runbook_states_exactly_the_rollback_accept_sets() -> None:
    """Prose<->code: the runbook's `--rollback` table must list exactly the
    states the installer accepts -- set equality, so a state added to or
    dropped from either side reds here.  `空` is the runbook's word for `""`."""
    section = _probe_runbook_section()

    def accepted_in_row(query: str) -> set[str]:
        prefix = f"| `{query}` |"
        rows = [line for line in section.splitlines() if line.startswith(prefix)]
        assert len(rows) == 1, f"expected one `{query}` row in the rollback table: {rows}"
        cell = rows[0][len(prefix) :].split("|", 1)[0]
        states = set(re.findall(r"`([^`]+)`", cell))
        if "空" in cell:
            states.add("")
        return states

    assert accepted_in_row("is-enabled") == set(ROLLBACK_ACCEPTED_IS_ENABLED)
    assert accepted_in_row("is-active") == set(ROLLBACK_ACCEPTED_IS_ACTIVE)
    assert "--rollback" in section and "rolled_back" in section

    # Both actions that print a "disarmed" status read back first, in the
    # installer, and the runbook names the read-back on both.
    source = INSTALLER.read_text()
    branches = {
        "--install": source[source.index('if [[ "$action" == --install ]]') : source.index("elif")],
        "--rollback": source[source.rindex("\nelse\n") : source.rindex("\nfi\n")],
    }
    for action, status in READ_BACK_ACTIONS:
        branch = branches[action]
        printed = branch.index(f'{{"status":"{status}"')
        assert "assert_probe_units_gone" in branch[:printed], action
        assert f'`{{"status":"{status}",...}}`' in section
        (command,) = [
            line
            for line in section.splitlines()
            if line.startswith(f"scripts/install_node22_refresh_timer_health.sh {action} ")
        ]
        assert "读回" in command, command


def test_the_read_back_accept_sets_are_the_installers_own_case_arms() -> None:
    """Code<->test: across EVERY arm of each `case` in `assert_probe_units_gone`,
    the non-`*)` patterns are exactly the accept tuple, and each `case` has
    exactly one `*)` arm, which is where every other state goes."""
    body = re.search(
        r"^assert_probe_units_gone\(\) \{\n(.*?)^\}\n", INSTALLER.read_text(), re.S | re.M
    )
    assert body is not None

    def accepted_arm(variable: str) -> set[str]:
        blocks = re.findall(rf'case "\${variable}" in\n(.*?)\n\s*esac\n', body.group(1), re.S)
        assert len(blocks) == 1, blocks
        # An arm starts on a line whose pattern list is closed by `)`; the
        # body lines (`printf`, `return 1`, `;;`) never match this shape.
        patterns = re.findall(r"^\s*([^\s()][^()\n]*)\)", blocks[0], re.M)
        defaults = [pattern for pattern in patterns if pattern.strip() == "*"]
        assert len(defaults) == 1, patterns
        return {
            "" if state.strip() == "''" else state.strip()
            for pattern in patterns
            if pattern.strip() != "*"
            for state in pattern.split("|")
        }

    assert accepted_arm("enabled") == set(ROLLBACK_ACCEPTED_IS_ENABLED)
    assert accepted_arm("active") == set(ROLLBACK_ACCEPTED_IS_ACTIVE)
    assert not set(ROLLBACK_REFUSED_IS_ENABLED) & accepted_arm("enabled")
    assert not set(ROLLBACK_REFUSED_IS_ACTIVE) & accepted_arm("active")


READ_BACK_ACTIONS = [("--install", "installed_stopped"), ("--rollback", "rolled_back")]
DISARMED_TIMER = {"is-enabled": "disabled", "is-active": "inactive"}


@pytest.mark.parametrize(("action", "status"), READ_BACK_ACTIONS)
@pytest.mark.parametrize(
    ("timer_answers", "service_answers"),
    [
        pytest.param(
            DISARMED_TIMER, {"is-enabled": "static", "is-active": "activating"}, id="service-activating"
        ),
        pytest.param(
            DISARMED_TIMER, {"is-enabled": "static", "is-active": "active"}, id="service-active"
        ),
        pytest.param(
            {"is-enabled": "enabled", "is-active": "active"},
            {"is-enabled": "static", "is-active": "inactive"},
            id="timer-still-armed",
        ),
    ],
)
def test_the_read_back_judges_each_probe_unit_on_its_own(
    tmp_path: Path,
    action: str,
    status: str,
    timer_answers: dict[str, str],
    service_answers: dict[str, str],
) -> None:
    """R15c: a disarmed timer does not vouch for a service that is still
    running, and a stopped service does not vouch for an armed timer.

    On `--install` the answers are held back until the install's
    `daemon-reload`, so the refusal passes and it is the read-back that
    refuses (#2294: `--install` refuses an armed probe before touching it)."""
    if action == "--rollback":
        assert _run_installer(tmp_path, "--install")[0].returncode == 0

    completed, _log = _run_installer(
        tmp_path,
        action,
        timer_answers=timer_answers,
        service_answers=service_answers,
        answers_after_reload=action == "--install",
    )

    assert status not in completed.stdout, completed.stdout
    assert completed.stdout == ""
    assert completed.returncode != 0
    assert "probe read-back:" in completed.stderr


@pytest.mark.parametrize(("action", "status"), READ_BACK_ACTIONS)
@pytest.mark.parametrize("service_active", ["inactive", "failed"])
def test_the_read_back_accepts_a_disarmed_timer_beside_a_stopped_service(
    tmp_path: Path, action: str, status: str, service_active: str
) -> None:
    """The paired positive case for the per-unit read-back."""
    if action == "--rollback":
        assert _run_installer(tmp_path, "--install")[0].returncode == 0

    completed, _log = _run_installer(
        tmp_path,
        action,
        timer_answers=DISARMED_TIMER,
        service_answers={"is-enabled": "static", "is-active": service_active},
    )

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {"status": status, "protected_unchanged": True}


MUTATING_PROBE_VERBS = ("enable", "disable", "start", "stop", "restart", "daemon-reload")


def _state_files(tmp_path: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(tmp_path)): path.read_bytes()
        for base in (tmp_path / "install-state", tmp_path / "units")
        for path in sorted(base.rglob("*"))
        if path.is_file()
    }


def _armed_install_is_refused(tmp_path: Path, installer: Path = INSTALLER) -> bool:
    """#2294 item 6: `--install` over an armed probe refuses before it touches
    anything -- no mutating verb, every state-root and unit file byte-identical,
    `protected.before` included -- and the probe stays armed."""
    assert _run_installer(tmp_path, "--install")[0].returncode == 0
    enabled, enable_log = _run_installer(tmp_path, "--enable")
    assert enabled.returncode == 0, enabled.stderr
    enable_log.write_text("")  # the fake appends; read only the refused install
    before = _state_files(tmp_path)

    completed, log = _run_installer(tmp_path, "--install", installer=installer)
    mutated = [line for line in log.read_text().splitlines() if line.split()[1] in MUTATING_PROBE_VERBS]

    return (
        completed.returncode != 0
        and completed.stdout == ""
        and f"refusing --install: {PROBE_TIMER} is enabled/active; run --rollback first" in completed.stderr
        and "probe read-back:" not in completed.stderr
        and not mutated
        and _state_files(tmp_path) == before
        and _probe_timer_state(tmp_path) == ("enabled", "active")
    )


def test_install_refuses_an_armed_probe_and_changes_nothing(tmp_path: Path) -> None:
    assert _armed_install_is_refused(tmp_path)


def test_install_refuses_installed_stopped_when_the_probe_reads_back_armed_after_install(
    tmp_path: Path,
) -> None:
    """R15c on the `--install` main path, whose `disable --now` is `|| true`:
    a disarmed probe that reads back enabled/active once its units are placed
    hits the read-back inside the ERR trap window, so no status line, non-zero,
    and the trap backs the install out."""
    completed, _log = _run_installer(
        tmp_path,
        "--install",
        probe_answers={"is-enabled": "enabled", "is-active": "active"},
        answers_after_reload=True,
    )

    assert completed.stdout == "", completed.stdout
    assert completed.returncode != 0
    assert "probe read-back:" in completed.stderr
    assert "refusing --install" not in completed.stderr
    for unit in PROBE_UNITS:
        assert not (tmp_path / "units" / unit).exists()


def _seed_operator_probe_units(tmp_path: Path) -> dict[str, bytes]:
    (tmp_path / "units").mkdir(parents=True, exist_ok=True)
    seeded = {unit: f"# operator-local {unit}\n".encode() for unit in PROBE_UNITS}
    for unit, content in seeded.items():
        (tmp_path / "units" / unit).write_bytes(content)
    return seeded


def _two_installs_then_rollback_restore_the_first_baseline(
    tmp_path: Path, installer: Path = INSTALLER
) -> bool:
    seeded = _seed_operator_probe_units(tmp_path)
    for _ in range(2):
        assert _run_installer(tmp_path, "--install", installer=installer)[0].returncode == 0
    enabled, enable_log = _run_installer(tmp_path, "--enable", installer=installer)
    assert enabled.returncode == 0, enabled.stderr
    enable_log.write_text("")  # the fake appends; read only the rollback

    completed, log = _run_installer(tmp_path, "--rollback", installer=installer)
    restored = {
        unit: (tmp_path / "units" / unit).read_bytes()
        for unit in PROBE_UNITS
        if (tmp_path / "units" / unit).exists()
    }
    rearming = [
        line for line in log.read_text().splitlines() if line.startswith(("--user enable", "--user start"))
    ]
    return (
        completed.returncode == 0
        and json.loads(completed.stdout or "{}").get("status") == "rolled_back"
        and restored == seeded
        and _probe_timer_state(tmp_path) == ("disabled", "inactive")
        and rearming == []
    )


def test_rollback_after_two_installs_restores_the_files_that_preceded_the_first_install(
    tmp_path: Path,
) -> None:
    """Disarmed means inert, not file-absent (R15c), and the restore baseline is
    the FIRST install's: a second install keeps it, so the rollback puts back
    the unit files that preceded the first install and never re-arms them."""
    assert _two_installs_then_rollback_restore_the_first_baseline(tmp_path)


def test_an_interrupted_first_install_is_recaptured_without_temp_residue(tmp_path: Path) -> None:
    """No `install.baseline` marker means no complete baseline: partial `.before`
    captures are replaced, and the temp marker never survives."""
    state_root = tmp_path / "install-state"
    state_root.mkdir(mode=0o700, parents=True)
    for unit in PROBE_UNITS:
        (state_root / f"{unit}.before").write_bytes(b"partial capture\n")
    (state_root / "install.baseline.tmp").write_bytes(b"partial\n")

    assert _run_installer(tmp_path, "--install")[0].returncode == 0

    assert sorted(path.name for path in state_root.iterdir()) == ["install.baseline", "protected.before"]
    completed, _log = _run_installer(tmp_path, "--rollback")
    assert completed.returncode == 0, completed.stderr
    for unit in PROBE_UNITS:
        assert not (tmp_path / "units" / unit).exists()


def _failed_reinstall_is_backed_out_to_the_recorded_baseline(
    tmp_path: Path, installer: Path = INSTALLER
) -> bool:
    """A re-install that fails after placing its units runs the install ERR trap,
    which puts back the FIRST install's recorded unit files (not a delete), so
    the operator's pre-lane files survive a failed re-install, disarmed."""
    seeded = _seed_operator_probe_units(tmp_path)
    assert _run_installer(tmp_path, "--install", installer=installer)[0].returncode == 0
    assert (tmp_path / "install-state" / "install.baseline").is_file()

    completed, _log = _run_installer(tmp_path, "--install", fail_verb="daemon-reload", installer=installer)
    on_disk = {
        unit: (tmp_path / "units" / unit).read_bytes()
        for unit in PROBE_UNITS
        if (tmp_path / "units" / unit).exists()
    }
    return (
        completed.returncode != 0
        and completed.stdout == ""
        and on_disk == seeded
        and _probe_timer_state(tmp_path) == ("disabled", "inactive")
    )


def test_a_failed_reinstall_is_backed_out_to_the_recorded_baseline(tmp_path: Path) -> None:
    assert _failed_reinstall_is_backed_out_to_the_recorded_baseline(tmp_path)


SIBLING_MUTATIONS = [
    pytest.param(
        "[[ \"$action\" != --install ]] || probe_units_disarmed || {\n",
        "[[ \"$action\" != --install ]] || true || {\n",
        _armed_install_is_refused,
        id="refusal-deleted",
    ),
    pytest.param(
        '  if [[ ! -f "$state_root/install.baseline" ]]; then\n',
        "  if true; then\n",
        _two_installs_then_rollback_restore_the_first_baseline,
        id="marker-preservation-deleted",
    ),
    pytest.param(
        "  trap '[[ $BASHPID == \"$$\" ]] || exit 1; remove_probe_units; assert_protected_unchanged' ERR\n",
        "  trap '[[ $BASHPID == \"$$\" ]] || exit 1; rm -f \"$unit_dir/$service\" \"$unit_dir/$timer\"; "
        "$systemctl_bin --user daemon-reload || true; assert_protected_unchanged' ERR\n",
        _failed_reinstall_is_backed_out_to_the_recorded_baseline,
        id="install-trap-restore-replaced-by-delete",
    ),
]


@pytest.mark.parametrize(("anchor", "replacement", "scenario"), SIBLING_MUTATIONS)
def test_each_sibling_mutation_flips_its_scenario(
    tmp_path: Path, anchor: str, replacement: str, scenario
) -> None:
    """#2294 D7: exact-anchor mutation of the probe installer's refusal,
    baseline-marker preservation and install-trap restore; the verdict holds on
    the real installer and flips on the mutant."""
    source = INSTALLER.read_text()
    assert source.count(anchor) == 1
    mutant = tmp_path / "installer-mutant.sh"
    mutant.write_text(source.replace(anchor, replacement))
    real_root, mutant_root = tmp_path / "real", tmp_path / "mutant"
    real_root.mkdir()
    mutant_root.mkdir()

    assert scenario(real_root)
    assert not scenario(mutant_root, installer=mutant)


def test_r15_without_errtrace_the_install_trap_never_runs(tmp_path: Path) -> None:
    """`-E` is behavioural, not decoration.  The same divergent protected read
    through the real installer and through a copy with `-E` dropped: the real
    ERR trap removes the probe units, the copy's never runs and leaves them."""
    source = INSTALLER.read_text()
    assert source.count("set -Eeuo pipefail\n") == 1
    # The installer header and the runbook both cite this test.
    assert "test_r15_without_errtrace_the_install_trap_never_runs" in source
    assert "去掉 `-E` 的副本实跑" in _probe_runbook_section()
    without_errtrace = tmp_path / "installer-without-errtrace.sh"
    without_errtrace.write_text(source.replace("set -Eeuo pipefail\n", "set -euo pipefail\n"))
    real_root, copy_root = tmp_path / "real", tmp_path / "copy"
    real_root.mkdir()
    copy_root.mkdir()
    divergence = {"diverge": "nhms-compute-scheduler.timer.is-enabled", "diverge_value": "disabled"}

    real, _log = _run_installer(real_root, "--install", **divergence)
    copy, _log = _run_installer(copy_root, "--install", installer=without_errtrace, **divergence)

    assert real.returncode != 0 and copy.returncode != 0
    assert real.stdout == copy.stdout == ""
    for unit in PROBE_UNITS:
        assert not (real_root / "units" / unit).exists(), f"the real trap left {unit}"
        assert (copy_root / "units" / unit).exists(), f"without -E the trap still removed {unit}"


# A baseline in a shape this installer never writes: every protected unit on
# `unit<TAB>enabled<TAB>active`, i.e. the oneshots compared on `is-active` too.
# Timers match the fake's live answer; the oneshot rows differ only in SHAPE.
STALE_PROTECTED_BASELINE = "".join(
    f"{unit}\tenabled\tactive\n" for unit in PROTECTED_UNITS
)


@pytest.mark.parametrize(
    ("action", "status"),
    [
        ("--install", "installed_stopped"),
        ("--enable", "enabled_active"),
        ("--rollback", "rolled_back"),
    ],
)
def test_r15b_a_stale_differently_shaped_baseline_does_not_break_any_action(
    tmp_path: Path, action: str, status: str
) -> None:
    """`protected.before` is captured at the start of EVERY invocation, so the
    protected-unit assertion always means "this invocation changed nothing" and
    no on-disk file is ever a contract between two runs or two installer
    versions.  A file left by an earlier run must be overwritten, not read.
    """
    if action != "--install":
        assert _run_installer(tmp_path, "--install")[0].returncode == 0
    state_root = tmp_path / "install-state"
    state_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    baseline = state_root / "protected.before"
    baseline.write_text(STALE_PROTECTED_BASELINE)

    completed, _log = _run_installer(tmp_path, action)

    assert completed.returncode == 0, (
        f"{action} failed on a stale baseline alone: {completed.stderr}"
    )
    assert json.loads(completed.stdout) == {"status": status, "protected_unchanged": True}
    assert baseline.read_text() != STALE_PROTECTED_BASELINE


def test_r15_the_install_trap_rechecks_the_protected_units_after_removing_the_probe(
    tmp_path: Path,
) -> None:
    """The `--install` ERR trap is `remove_probe_units; assert_protected_unchanged`:
    backing the install out mutates units too, so it needs its own check.

    Triggered by a failing `daemon-reload`, before the main protected-unit
    assertion, so the trap's assertion is the ONLY protected re-read.  The probe
    units are removed and the exit is non-zero whether or not that assertion
    runs, so the evidence is the trace: every protected query is re-issued after
    the trap's own `daemon-reload`.
    """
    completed, log = _run_installer(
        tmp_path,
        "--install",
        diverge="nhms-compute-scheduler.service.is-enabled",
        diverge_value="disabled",
        fail_verb="daemon-reload",
    )
    lines = log.read_text().splitlines()
    reloads = [index for index, line in enumerate(lines) if line == "--user daemon-reload"]

    assert completed.stdout == ""
    assert len(reloads) == 2, f"expected the failing reload and the trap's reload: {lines}"
    after_trap_reload = lines[reloads[-1] + 1 :]
    for query in PROTECTED_QUERIES:
        assert query in after_trap_reload, (
            f"the ERR trap removed the probe units but never re-checked `{query}`: "
            f"{after_trap_reload}"
        )
        assert lines[: reloads[0]].count(query) == 1, lines
    for probe_unit in PROBE_UNITS:
        assert not (tmp_path / "units" / probe_unit).exists(), f"{probe_unit} was left installed"


def test_r15_the_enable_trap_rechecks_the_protected_units_after_restoring_the_probe(
    tmp_path: Path,
) -> None:
    """`enable_failure_restore` restores the probe timer and THEN asserts the
    protected units -- the restore mutates units too, so it needs its own check.

    Triggered by a failing `enable --now`, not by the main protected-unit
    assertion: on this path the trap's assertion is the ONLY protected-unit
    re-read the invocation makes, and the divergence it must see is the second
    read of a protected unit.  Exit status and stdout are identical
    whether or not the trap's assertion runs (the shell exits non-zero on the
    original failure either way), so the evidence is the systemctl trace: every
    protected query is re-issued after the restoring `stop`.
    """
    installed, install_log = _run_installer(tmp_path, "--install")
    assert installed.returncode == 0, installed.stderr
    install_log.write_text("")  # the fake appends; read only this invocation

    completed, log = _run_installer(
        tmp_path,
        "--enable",
        diverge="nhms-compute-scheduler.timer.is-enabled",
        diverge_value="disabled",
        fail_verb="enable",
    )
    lines = log.read_text().splitlines()
    armed = [index for index, line in enumerate(lines) if line.startswith("--user enable --now")]
    restored = [
        index
        for index, line in enumerate(lines)
        if line.startswith("--user stop") and PROBE_TIMER in line
    ]

    assert completed.stdout == ""
    assert armed, f"the installer never attempted `enable --now`: {lines}"
    assert restored and restored[-1] > armed[0], (
        f"the ERR trap never restored the probe timer: {lines}"
    )
    after_restore = lines[restored[-1] + 1 :]
    for query in PROTECTED_QUERIES:
        assert query in after_restore, (
            f"the ERR trap restored the probe timer but never re-checked `{query}`: "
            f"{after_restore}"
        )
        # Exactly one read before the trap (the invocation baseline): the main
        # assertion never ran, so the trap's check is the only re-read.
        assert lines[: armed[0]].count(query) == 1, lines
    assert _probe_timer_state(tmp_path) == ("disabled", "inactive")


# ---------------------------------------------------------------------------
# #2640 -- a failed `--enable` restores the probe timer exactly once, in the
# main shell. `set -E` hands the ERR trap to command substitutions, and a real
# user manager exits 3 from `is-active` for anything but `active`, so the
# master-era read `[[ "$(systemctl --user is-active "$timer")" == active ]]`
# fired `enable_failure_restore` twice: once in the substitution's subshell,
# before the main shell knew anything had failed, and once in the main shell.
# ---------------------------------------------------------------------------
MASTER_READ = '  [[ "$($systemctl_bin --user is-active "$timer")" == active ]]\n'


def _enable_with_a_timer_that_stays_inactive(
    tmp_path: Path, installer: Path = INSTALLER
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    installed, install_log = _run_installer(tmp_path, "--install")
    assert installed.returncode == 0, installed.stderr
    install_log.write_text("")  # the fake appends; read only the --enable invocation
    completed, log = _run_installer(
        tmp_path,
        "--enable",
        timer_answers={"is-active": "inactive"},
        strict_is_active_rc=True,
        installer=installer,
    )
    return completed, log.read_text().splitlines()


def _after_enable_now(lines: list[str]) -> list[str]:
    armed = [index for index, line in enumerate(lines) if line.startswith("--user enable --now")]
    assert armed, f"the installer never reached `enable --now`: {lines}"
    return lines[armed[0] + 1 :]


def _restores(lines: list[str]) -> list[str]:
    return [
        line
        for line in lines
        if (line.startswith("--user disable") or line.startswith("--user stop")) and PROBE_TIMER in line
    ]


def test_the_fake_reports_a_non_active_timer_with_exit_3(tmp_path: Path) -> None:
    script, _log = _installer_fake_systemctl(tmp_path)
    environment = dict(os.environ, NHMS_FAKE_IS_ACTIVE_STRICT_RC="1", NHMS_FAKE_PROBE_TIMER_IS_ACTIVE="inactive")

    def is_active(unit: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(script), "--user", "is-active", unit], env=environment, capture_output=True, text=True, check=False
        )

    probe = is_active(PROBE_TIMER)
    protected = is_active("nhms-compute-scheduler.timer")

    assert (probe.returncode, probe.stdout) == (3, "inactive\n")
    assert (protected.returncode, protected.stdout) == (0, "active\n")


def test_a_probe_timer_that_stays_inactive_is_restored_exactly_once(tmp_path: Path) -> None:
    completed, lines = _enable_with_a_timer_that_stays_inactive(tmp_path)
    after = _after_enable_now(lines)

    assert completed.returncode != 0
    assert completed.stdout == ""
    assert _restores(after) == [f"--user disable {PROBE_TIMER}", f"--user stop {PROBE_TIMER}"], after
    for query in PROTECTED_QUERIES:
        assert after.count(query) == 1, (query, after)
    assert _probe_timer_state(tmp_path) == ("disabled", "inactive")


def test_the_main_shell_guard_keeps_a_substitution_failure_from_restoring(tmp_path: Path) -> None:
    """The guard on its own: the master-era read put back into today's script."""
    source = INSTALLER.read_text(encoding="utf-8")
    captured = source[source.index("  probe_active=$(") : source.index('  [[ "$probe_active" == active ]]\n')]
    unguarded_read = source.replace(captured, "").replace('  [[ "$probe_active" == active ]]\n', MASTER_READ)
    assert MASTER_READ in unguarded_read
    installer = tmp_path / "installer-with-the-master-read.sh"
    installer.write_text(unguarded_read, encoding="utf-8")

    completed, lines = _enable_with_a_timer_that_stays_inactive(tmp_path, installer)
    after = _after_enable_now(lines)

    assert completed.returncode != 0
    assert completed.stdout == ""
    assert _restores(after) == [f"--user disable {PROBE_TIMER}", f"--user stop {PROBE_TIMER}"], after
    for query in PROTECTED_QUERIES:
        assert after.count(query) == 1, (query, after)


# ---------------------------------------------------------------------------
# #3446 -- a host with no restore baseline: probe armed by hand, service
# static/inactive, the repository's probe units deployed, and no state root at
# all (the compute control host as of 2026-11-27).  Each case starts from that
# geometry afresh: every action creates the state root first.
# ---------------------------------------------------------------------------

# The fake shares one state between both probe units; the service's own answer
# is pinned per call to what a real user manager reports for it.
STATIC_PROBE_SERVICE = {"is-enabled": "static", "is-active": "inactive"}


def _operator_systemctl(tmp_path: Path, *args: str) -> int:
    """One `systemctl --user <args>` typed by an operator, outside any installer run."""
    script, _log = _installer_fake_systemctl(tmp_path)
    environment = {key: value for key, value in os.environ.items() if not key.startswith("NHMS_FAKE_")}
    return subprocess.run(
        [str(script), "--user", *args], env=environment, capture_output=True, text=True, check=False
    ).returncode


def _probe_armed_without_a_baseline(tmp_path: Path) -> dict[str, bytes]:
    systemd_root = Path(__file__).resolve().parents[1] / "infra" / "systemd"
    (tmp_path / "units").mkdir()
    deployed = {}
    for unit in PROBE_UNITS:
        deployed[unit] = (systemd_root / unit).read_bytes()
        (tmp_path / "units" / unit).write_bytes(deployed[unit])
    assert _operator_systemctl(tmp_path, "enable", "--now", PROBE_TIMER) == 0
    assert _probe_timer_state(tmp_path) == ("enabled", "active")
    assert not (tmp_path / "install-state").exists()
    (tmp_path / "installer-systemctl.log").write_text("")  # the fake appends; drop the operator's calls
    return deployed


def _probe_units_on_disk(tmp_path: Path) -> dict[str, bytes]:
    return {
        unit: (tmp_path / "units" / unit).read_bytes() for unit in PROBE_UNITS if (tmp_path / "units" / unit).exists()
    }


def test_first_procedure_probe_install_on_an_armed_host_without_a_baseline_refuses(tmp_path: Path) -> None:
    deployed = _probe_armed_without_a_baseline(tmp_path)

    completed, log = _run_installer(tmp_path, "--install", service_answers=STATIC_PROBE_SERVICE)
    mutated = [line for line in log.read_text().splitlines() if line.split()[1] in MUTATING_PROBE_VERBS]

    assert completed.returncode == 1
    assert completed.stdout == ""
    assert f"refusing --install: {PROBE_TIMER} is enabled/active; run --rollback first" in completed.stderr
    assert mutated == []
    assert _probe_units_on_disk(tmp_path) == deployed
    assert _probe_timer_state(tmp_path) == ("enabled", "active")
    # The state root is created at the start of the action; the refusal comes
    # before the protected capture, so not even `protected.before` is written.
    assert (tmp_path / "install-state").is_dir()
    assert list((tmp_path / "install-state").iterdir()) == []


def test_rollback_without_a_baseline_deletes_the_live_probe_units(tmp_path: Path) -> None:
    """WARNING pinned on purpose (#3446, owner decision 2026-11-29): with no
    `install.baseline`, `--rollback` checks nothing, disarms the watching probe
    and deletes both deployed unit files, then reports success.  The runbook's
    first-baseline procedure therefore never runs it there; if this behaviour
    changes, that runbook section has to change with it."""
    deployed = _probe_armed_without_a_baseline(tmp_path)
    assert set(_probe_units_on_disk(tmp_path)) == set(deployed)

    completed, log = _run_installer(tmp_path, "--rollback", service_answers=STATIC_PROBE_SERVICE)

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {"status": "rolled_back", "protected_unchanged": True}
    assert f"--user disable --now {PROBE_TIMER}" in log.read_text().splitlines()
    assert _probe_units_on_disk(tmp_path) == {}
    assert _probe_timer_state(tmp_path) == ("disabled", "inactive")
    assert sorted(path.name for path in (tmp_path / "install-state").iterdir()) == ["protected.before"]


def test_first_procedure_probe_manual_disarm_then_install_enable_rollback_restores_the_files(
    tmp_path: Path,
) -> None:
    deployed = _probe_armed_without_a_baseline(tmp_path)
    state_root = tmp_path / "install-state"

    assert _operator_systemctl(tmp_path, "disable", "--now", PROBE_TIMER) == 0
    assert _probe_timer_state(tmp_path) == ("disabled", "inactive")
    installed, _log = _run_installer(tmp_path, "--install", service_answers=STATIC_PROBE_SERVICE)

    assert installed.returncode == 0, installed.stderr
    assert json.loads(installed.stdout) == {"status": "installed_stopped", "protected_unchanged": True}
    assert (state_root / "install.baseline").is_file()
    for unit in PROBE_UNITS:
        assert (state_root / f"{unit}.before").is_file(), unit
        assert (state_root / f"{unit}.before").read_bytes() == deployed[unit], unit
    assert _probe_timer_state(tmp_path) == ("disabled", "inactive")

    enabled, enable_log = _run_installer(tmp_path, "--enable", service_answers=STATIC_PROBE_SERVICE)

    assert enabled.returncode == 0, enabled.stderr
    assert json.loads(enabled.stdout)["status"] == "enabled_active"
    assert _probe_timer_state(tmp_path) == ("enabled", "active")

    enable_log.write_text("")  # the fake appends; read only the rollback
    rolled_back, log = _run_installer(tmp_path, "--rollback", service_answers=STATIC_PROBE_SERVICE)

    assert rolled_back.returncode == 0, rolled_back.stderr
    assert json.loads(rolled_back.stdout) == {"status": "rolled_back", "protected_unchanged": True}
    assert _probe_timer_state(tmp_path) == ("disabled", "inactive")
    assert [line for line in log.read_text().splitlines() if line.startswith(("--user enable", "--user start"))] == []
    assert _probe_units_on_disk(tmp_path) == {
        unit: (state_root / f"{unit}.before").read_bytes() for unit in PROBE_UNITS
    }
    assert set(_probe_units_on_disk(tmp_path)) == set(PROBE_UNITS)
