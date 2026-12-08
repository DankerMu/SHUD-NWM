"""#3580: the QHH diagnostic scripts use only the database their own helper started.

Both shell entrypoints carry the same guard between the marker comments
``# >>> qhh database guard`` / ``# <<< qhh database guard``. The tests here:

* run that block (plus each script's own call line, cut from the script text) in a bash
  harness whose checkout root is a tree under ``tmp_path`` holding a STUB
  ``scripts/local_pg.sh`` — never the real helper;
* run a COPY of each script whole under ``tmp_path`` with a stub ``uv`` (and, for the smoke
  script, a stub ``.venv/bin/python``) and the stub helper — never the real checkout, never a
  database or the network;
* pin the block's shape and the call's position statically.

Expectations come from the change's proposal ("What changes" 2.1-2.6 and 3) and task list
(openspec/changes/archive/2026-12-08-qhh-diagnostic-uses-only-its-own-database/tasks.md,
2.1-2.5). Every URL is an obviously fake value.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = {
    "cycle": REPO_ROOT / "scripts" / "run_qhh_cycle.sh",
    "smoke": REPO_ROOT / "scripts" / "run_qhh_backend_smoke.sh",
}
TAGS = {"cycle": "[qhh-cycle]", "smoke": "[qhh-smoke]"}
BEGIN_MARKER = "# >>> qhh database guard"
END_MARKER = "# <<< qhh database guard"
GUARD_NAME = "qhh_require_own_database"
OBJECT_ROOT_CALL = "qhh_require_object_root_below_run_root "
OBJECT_ROOT_END_MARKER = "# <<< qhh object-root guard"
PUBLISH_NAMES = (
    "NHMS_PUBLISHED_ARTIFACT_ROOT",
    "NHMS_OBJECT_STORE_COPYBACK_ROOT",
    "NHMS_PUBLISHED_ARTIFACT_URI_PREFIX",
)
SECRET = "FAKE-PW-3580"
HELPER_URL = f"postgresql://stub:{SECRET}@127.0.0.1:9/stub"
FOREIGN_URL = f"postgresql://stub:{SECRET}@127.0.0.1:9/foreign"
HELPER_STDERR = f"{HELPER_URL} helper-stderr\n"
STUB_EXIT = 7  # the stubs' fixed failure code; the refusal's code is 2
CYCLE_TIME = "2026060800"
NO_PUBLISH = ",,"  # the stubs' record of the three publish variables when none is set


def _expected_blocked(tag: str) -> str:
    return (
        f"{tag} BLOCKED: DATABASE_URL is not the database this checkout started (scripts/local_pg.sh url); "
        "set QHH_ALLOW_FOREIGN_DATABASE=1 to use it deliberately.\n"
    )


def _expected_not_compared(tag: str) -> str:
    return f"{tag} DATABASE_URL was not compared with scripts/local_pg.sh url (QHH_ALLOW_FOREIGN_DATABASE=1)\n"


def _bash_binaries() -> list[str]:
    """``bash`` from PATH and ``/bin/bash`` where it exists, deduplicated by real path."""
    found: list[str] = []
    seen: set[str] = set()
    for candidate in (shutil.which("bash"), "/bin/bash"):
        if candidate and os.path.exists(candidate):
            real = os.path.realpath(candidate)
            if real not in seen:
                seen.add(real)
                found.append(candidate)
    return found


BASHES = _bash_binaries()


def _script_text(name: str) -> str:
    return SCRIPTS[name].read_text(encoding="utf-8")


def _guard_block(text: str) -> str:
    """The text from the begin marker line through the end marker line."""
    start = text.index(BEGIN_MARKER)
    end = text.index(END_MARKER) + len(END_MARKER)
    return text[start:end] + "\n"


def _top_level_line(text: str, prefix: str) -> str:
    lines = [line for line in text.splitlines() if line.startswith(prefix)]
    assert len(lines) == 1, f"expected one line starting with {prefix!r}, got {lines!r}"
    return lines[0]


def _call_line(text: str) -> str:
    return _top_level_line(text, GUARD_NAME + " ")


def _first_code_line_offset(text: str, needle: str) -> int:
    """Offset of the first non-comment, non-printf line that contains ``needle``."""
    offset = 0
    for line in text.splitlines(keepends=True):
        if needle in line and not line.lstrip().startswith(("#", "printf ")):
            return offset
        offset += len(line)
    raise AssertionError(f"no code line with {needle!r}")


# The stub helper: records each call with the presence of the three publish variables,
# writes HELPER_ERR to stderr, and for `url` prints HELPER_OUT byte for byte and exits
# with HELPER_EXIT.
HELPER_STUB = """#!/bin/bash
printf '%s|%s,%s,%s\\n' "$*" "${NHMS_PUBLISHED_ARTIFACT_ROOT+set}" "${NHMS_OBJECT_STORE_COPYBACK_ROOT+set}" \
  "${NHMS_PUBLISHED_ARTIFACT_URI_PREFIX+set}" >> "$HELPER_LOG"
printf '%s' "${HELPER_ERR:-}" >&2
if [ "$1" = url ]; then
  printf '%s' "${HELPER_OUT:-}"
  exit "${HELPER_EXIT:-0}"
fi
exit 0
"""


def _install_helper(repo: Path, kind: str) -> None:
    """kind: "ok" (executable stub), "absent", "not-executable"."""
    helper = repo / "scripts" / "local_pg.sh"
    helper.parent.mkdir(parents=True, exist_ok=True)
    if kind == "absent":
        return
    helper.write_text(HELPER_STUB, encoding="utf-8")
    helper.chmod(0o755 if kind == "ok" else 0o644)


def _helper_calls(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _assert_no_url(*outputs: str) -> None:
    for output in outputs:
        assert HELPER_URL not in output
        assert FOREIGN_URL not in output
        assert SECRET not in output
        assert "postgresql://" not in output


# --------------------------------------------------------------------------- 2.1-2.3 harness


def _harness(tmp_path: Path, name: str) -> Path:
    text = _script_text(name)
    body = (
        "set -euo pipefail\n"
        'ROOT_DIR="$HARNESS_ROOT"\n'
        + _guard_block(text)
        + _call_line(text)
        + "\n"
        + "printf 'passed publish=%s,%s,%s\\n' \"${NHMS_PUBLISHED_ARTIFACT_ROOT+set}\" "
        + '"${NHMS_OBJECT_STORE_COPYBACK_ROOT+set}" "${NHMS_PUBLISHED_ARTIFACT_URI_PREFIX+set}"\n'
    )
    harness = tmp_path / f"harness-{name}.sh"
    harness.write_text(body, encoding="utf-8")
    return harness


@dataclass(frozen=True)
class Case:
    id: str
    url: str | None  # DATABASE_URL; None = unset
    verdict: str  # "silent" | "not-compared" | "refused"
    helper_called: bool
    helper: str = "ok"  # "ok" | "absent" | "not-executable"
    helper_out: str = HELPER_URL + "\n"
    helper_exit: int = 0
    opt_in: str | None = None  # QHH_ALLOW_FOREIGN_DATABASE; None = unset
    slurm_job_id: str | None = None
    marker: str | None = None  # QHH_DATABASE_VERIFIED; None = unset


CASES = [
    # 2.2: unset or empty -> nothing is checked
    Case("url-unset", None, "silent", False),
    Case("url-empty", "", "silent", False),
    Case("url-unset-opt-in", None, "silent", False, opt_in="1"),
    Case("url-unset-slurm-marker", None, "silent", False, slurm_job_id="4242", marker="1"),
    # 2.5: the helper's own URL, compared as a string with its output minus trailing newlines
    Case("helper-url", HELPER_URL, "silent", True),
    Case("helper-url-several-trailing-newlines", HELPER_URL, "silent", True, helper_out=HELPER_URL + "\n\n\n"),
    Case("helper-url-no-trailing-newline", HELPER_URL, "silent", True, helper_out=HELPER_URL),
    Case("helper-exits-1-without-output", HELPER_URL, "refused", True, helper_out="", helper_exit=1),
    Case("helper-prints-same-url-and-exits-1", HELPER_URL, "refused", True, helper_exit=1),
    Case("helper-prints-other-url", FOREIGN_URL, "refused", True),
    Case("helper-prints-nothing", HELPER_URL, "refused", True, helper_out=""),
    Case("helper-trailing-space", HELPER_URL, "refused", True, helper_out=HELPER_URL + " \n"),
    Case("helper-second-line", HELPER_URL, "refused", True, helper_out=HELPER_URL + "\nsecond\n"),
    Case("helper-output-is-a-glob", HELPER_URL + "XYZ", "refused", True, helper_out=HELPER_URL + "*\n"),
    Case("helper-absent", HELPER_URL, "refused", False, helper="absent"),
    Case("helper-not-executable", HELPER_URL, "refused", False, helper="not-executable"),
    # 2.4: the opt-in, exactly "1", is taken without calling the helper
    Case("opt-in-foreign", FOREIGN_URL, "not-compared", False, opt_in="1"),
    Case("opt-in-helper-url", HELPER_URL, "not-compared", False, opt_in="1"),
    Case("opt-in-helper-absent", FOREIGN_URL, "not-compared", False, opt_in="1", helper="absent"),
    Case("opt-in-0", FOREIGN_URL, "refused", True, opt_in="0"),
    Case("opt-in-true", FOREIGN_URL, "refused", True, opt_in="true"),
    Case("opt-in-yes", FOREIGN_URL, "refused", True, opt_in="yes"),
    Case("opt-in-empty", FOREIGN_URL, "refused", True, opt_in=""),
    Case("opt-in-1-with-space", FOREIGN_URL, "refused", True, opt_in="1 "),
    # 2.3: inside a Slurm job the driver's marker is taken silently, before the opt-in
    Case("slurm-marker-foreign", FOREIGN_URL, "silent", False, slurm_job_id="4242", marker="1"),
    Case("slurm-marker-opt-in", FOREIGN_URL, "silent", False, slurm_job_id="4242", marker="1", opt_in="1"),
    Case("slurm-marker-helper-absent", FOREIGN_URL, "silent", False, slurm_job_id="4242", marker="1", helper="absent"),
    Case("marker-without-slurm-foreign", FOREIGN_URL, "refused", True, marker="1"),
    Case("marker-with-empty-slurm-job-id", FOREIGN_URL, "refused", True, slurm_job_id="", marker="1"),
    Case("marker-without-slurm-helper-url", HELPER_URL, "silent", True, marker="1"),
    Case("marker-without-slurm-opt-in", FOREIGN_URL, "not-compared", False, marker="1", opt_in="1"),
    Case("slurm-without-marker-foreign", FOREIGN_URL, "refused", True, slurm_job_id="4242"),
    Case("slurm-without-marker-helper-url", HELPER_URL, "silent", True, slurm_job_id="4242"),
    Case("slurm-without-marker-opt-in", FOREIGN_URL, "not-compared", False, slurm_job_id="4242", opt_in="1"),
    Case("slurm-marker-true", FOREIGN_URL, "refused", True, slurm_job_id="4242", marker="true"),
]


@pytest.mark.parametrize("bash", BASHES)
@pytest.mark.parametrize("name", sorted(SCRIPTS))
@pytest.mark.parametrize("case", CASES, ids=[case.id for case in CASES])
def test_guard_block_decides_on_the_database_url(tmp_path: Path, case: Case, name: str, bash: str) -> None:
    harness = _harness(tmp_path, name)
    repo = tmp_path / "repo"
    _install_helper(repo, case.helper)
    helper_log = tmp_path / "helper-calls.log"
    outside = tmp_path / "publish-outside"
    env = {
        "PATH": "/usr/bin:/bin",
        "HARNESS_ROOT": str(repo),
        "HELPER_LOG": str(helper_log),
        "HELPER_OUT": case.helper_out,
        "HELPER_EXIT": str(case.helper_exit),
        "HELPER_ERR": HELPER_STDERR,
        "NHMS_PUBLISHED_ARTIFACT_ROOT": str(outside / "published"),
        "NHMS_OBJECT_STORE_COPYBACK_ROOT": str(outside / "copyback"),
        "NHMS_PUBLISHED_ARTIFACT_URI_PREFIX": str(outside / "prefix"),
    }
    for key, value in (
        ("DATABASE_URL", case.url),
        ("QHH_ALLOW_FOREIGN_DATABASE", case.opt_in),
        ("SLURM_JOB_ID", case.slurm_job_id),
        ("QHH_DATABASE_VERIFIED", case.marker),
    ):
        if value is not None:
            env[key] = value

    completed = subprocess.run(
        [bash, str(harness)],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )

    tag = TAGS[name]
    observed = {
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        # The unset precedes the helper call: the helper never sees a publish variable.
        "helper_calls": _helper_calls(helper_log),
    }
    expected_helper_calls = [f"url|{NO_PUBLISH}"] if case.helper_called else []
    if case.verdict == "refused":
        expected = {
            "returncode": 2,
            "stdout": "",
            "stderr": _expected_blocked(tag),
            "helper_calls": expected_helper_calls,
        }
    else:
        expected = {
            "returncode": 0,
            # The three publish variables are unset after the block on every returning path.
            "stdout": f"passed publish={NO_PUBLISH}\n",
            "stderr": _expected_not_compared(tag) if case.verdict == "not-compared" else "",
            "helper_calls": expected_helper_calls,
        }
    assert observed == expected
    _assert_no_url(completed.stdout, completed.stderr)
    assert not outside.exists()


# --------------------------------------------------------------------------- 2.3 / 2.4 whole script

UV_STUB = """#!/bin/bash
# Logs every call with the presence of the three publish variables; fails with a fixed
# code from call number UV_STUB_FAIL_AT on (0 = never), or when its standard input
# contains UV_STUB_FAIL_ON_STDIN; otherwise answers with its last argument.
input="$(cat)"
printf '%s|%s,%s,%s\\n' "$*" "${NHMS_PUBLISHED_ARTIFACT_ROOT+set}" "${NHMS_OBJECT_STORE_COPYBACK_ROOT+set}" \
  "${NHMS_PUBLISHED_ARTIFACT_URI_PREFIX+set}" >> "$UV_STUB_LOG"
calls=$(wc -l < "$UV_STUB_LOG")
if [ "$UV_STUB_FAIL_AT" -gt 0 ] && [ "$calls" -ge "$UV_STUB_FAIL_AT" ]; then
  exit {code}
fi
if [ -n "${UV_STUB_FAIL_ON_STDIN:-}" ]; then
  case "$input" in
    *"$UV_STUB_FAIL_ON_STDIN"*) exit {code} ;;
  esac
fi
printf '%s\\n' "${@: -1}"
""".replace("{code}", str(STUB_EXIT))

# write_json_status "<path>" "<status>" "<reason>" is answered by writing the JSON file;
# every other call fails.
PYTHON_STUB = """#!/bin/bash
printf '%s|%s,%s,%s\\n' "$*" "${NHMS_PUBLISHED_ARTIFACT_ROOT+set}" "${NHMS_OBJECT_STORE_COPYBACK_ROOT+set}" \
  "${NHMS_PUBLISHED_ARTIFACT_URI_PREFIX+set}" >> "$PYTHON_STUB_LOG"
cat > /dev/null
if [ "$1" = "-" ] && [ "$#" -eq 4 ]; then
  printf '{"status": "%s", "reason": "%s"}\\n' "$3" "$4" > "$2"
  exit 0
fi
exit {code}
""".replace("{code}", str(STUB_EXIT))

FIRST_UV_CALL = {
    "cycle": "run python - gfs",
    "smoke": "run nhms-model discover-basins --basins-root data/Basins --output {run}/basins-inventory.json",
}


@dataclass
class Isolated:
    repo: Path
    script: Path
    run_root: Path
    outside: Path
    uv_log: Path
    python_log: Path
    helper_log: Path
    env: dict[str, str]


def _isolated_copy(
    tmp_path: Path,
    name: str,
    *,
    url: str | None,
    helper: str = "ok",
    helper_exit: int = 0,
    uv_fail_at: int = 1,
) -> Isolated:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    script = repo / "scripts" / SCRIPTS[name].name
    shutil.copyfile(SCRIPTS[name], script)
    script.chmod(0o755)
    _install_helper(repo, helper)

    stub_bin = tmp_path / "stub-bin"
    stub_bin.mkdir()
    uv = stub_bin / "uv"
    uv.write_text(UV_STUB, encoding="utf-8")
    uv.chmod(0o755)
    uv_log = tmp_path / "uv-calls.log"
    uv_log.touch()
    python_log = tmp_path / "python-calls.log"
    python_log.touch()
    helper_log = tmp_path / "helper-calls.log"
    run_root = tmp_path / "run-root"
    outside = tmp_path / "publish-outside"
    env = {
        "PATH": f"{stub_bin}:/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
        "QHH_RUN_ROOT": str(run_root),
        "UV_STUB_LOG": str(uv_log),
        "UV_STUB_FAIL_AT": str(uv_fail_at),
        "PYTHON_STUB_LOG": str(python_log),
        "HELPER_LOG": str(helper_log),
        "HELPER_OUT": HELPER_URL + "\n",
        "HELPER_EXIT": str(helper_exit),
        "HELPER_ERR": HELPER_STDERR,
        "NHMS_PUBLISHED_ARTIFACT_ROOT": str(outside / "published"),
        "NHMS_OBJECT_STORE_COPYBACK_ROOT": str(outside / "copyback"),
        "NHMS_PUBLISHED_ARTIFACT_URI_PREFIX": str(outside / "prefix"),
    }
    if url is not None:
        env["DATABASE_URL"] = url
    if name == "cycle":
        env["QHH_CYCLE_TIME"] = CYCLE_TIME
        env["QHH_AUTO_START_PG"] = "0"
    else:
        python = repo / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text(PYTHON_STUB, encoding="utf-8")
        python.chmod(0o755)
    return Isolated(
        repo=repo,
        script=script,
        run_root=run_root,
        outside=outside,
        uv_log=uv_log,
        python_log=python_log,
        helper_log=helper_log,
        env=env,
    )


def _run_whole(iso: Isolated) -> subprocess.CompletedProcess[str]:
    # Executed through its own `#!/usr/bin/env bash` line, i.e. the first bash on the stub PATH.
    return subprocess.run(
        [str(iso.script)],
        cwd=iso.repo,
        env=iso.env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


REFUSALS = {
    "foreign-url": {"url": FOREIGN_URL, "helper": "ok", "helper_exit": 0, "helper_calls": [f"url|{NO_PUBLISH}"]},
    "helper-exits-1": {"url": HELPER_URL, "helper": "ok", "helper_exit": 1, "helper_calls": [f"url|{NO_PUBLISH}"]},
    "helper-absent": {"url": HELPER_URL, "helper": "absent", "helper_exit": 0, "helper_calls": []},
}


@pytest.mark.parametrize("name", sorted(SCRIPTS))
@pytest.mark.parametrize("refusal", sorted(REFUSALS))
def test_whole_script_refuses_a_database_its_helper_did_not_start_before_doing_anything(
    tmp_path: Path, name: str, refusal: str
) -> None:
    spec = REFUSALS[refusal]
    iso = _isolated_copy(
        tmp_path, name, url=str(spec["url"]), helper=str(spec["helper"]), helper_exit=int(str(spec["helper_exit"]))
    )

    completed = _run_whole(iso)

    observed = {
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "uv_calls": _lines(iso.uv_log),
        "python_calls": _lines(iso.python_log),
        "helper_calls": _helper_calls(iso.helper_log),
        "run_root_exists": iso.run_root.exists(),
        "outside_exists": iso.outside.exists(),
    }
    assert observed == {
        "returncode": 2,
        "stdout": "",
        "stderr": _expected_blocked(TAGS[name]),
        "uv_calls": [],
        "python_calls": [],
        "helper_calls": spec["helper_calls"],
        "run_root_exists": False,
        "outside_exists": False,
    }
    _assert_no_url(completed.stdout, completed.stderr)


@pytest.mark.parametrize("name", sorted(SCRIPTS))
@pytest.mark.parametrize("accepted_by", ["opt-in", "helper-url"])
def test_whole_script_with_an_accepted_database_reaches_its_first_uv_call_without_publish_roots(
    tmp_path: Path, name: str, accepted_by: str
) -> None:
    if accepted_by == "opt-in":
        iso = _isolated_copy(tmp_path, name, url=FOREIGN_URL)
        iso.env["QHH_ALLOW_FOREIGN_DATABASE"] = "1"
        expected_stderr = _expected_not_compared(TAGS[name])
        expected_helper_calls: list[str] = []
    else:
        iso = _isolated_copy(tmp_path, name, url=HELPER_URL)
        expected_stderr = ""
        expected_helper_calls = [f"url|{NO_PUBLISH}"]

    completed = _run_whole(iso)

    first_call = FIRST_UV_CALL[name].format(run=iso.run_root)
    observed = {
        "returncode": completed.returncode,
        "stderr": completed.stderr,
        # The first uv call's environment carries none of the three publish variables.
        "uv_calls": _lines(iso.uv_log),
        "python_calls": _lines(iso.python_log),
        "helper_calls": _helper_calls(iso.helper_log),
        "outside_exists": iso.outside.exists(),
    }
    assert observed == {
        "returncode": STUB_EXIT,
        "stderr": expected_stderr,
        "uv_calls": [f"{first_call}|{NO_PUBLISH}"],
        "python_calls": [],
        "helper_calls": expected_helper_calls,
        "outside_exists": False,
    }, completed.stdout
    _assert_no_url(completed.stdout, completed.stderr)


def _drop_publish_roots(iso: Isolated) -> None:
    for key in PUBLISH_NAMES:
        del iso.env[key]


# publish_roots=False is the must-preserve control (green before the guard existed);
# publish_roots=True adds the inherited publish roots, which nothing below the guard sees.
@pytest.mark.parametrize("publish_roots", [False, True], ids=["control", "publish-roots-set"])
def test_cycle_script_without_database_url_starts_its_helper_and_goes_on(tmp_path: Path, publish_roots: bool) -> None:
    """Must preserve: URL unset + QHH_AUTO_START_PG=1 -> the helper's start, then url."""
    iso = _isolated_copy(tmp_path, "cycle", url=None, uv_fail_at=0)
    if not publish_roots:
        _drop_publish_roots(iso)
    iso.env["QHH_AUTO_START_PG"] = "1"
    iso.env["HELPER_ERR"] = ""
    # Stop at the script's own database probe (require_database), which follows prepare_database_url.
    iso.env["UV_STUB_FAIL_ON_STDIN"] = "psycopg2.connect"

    completed = _run_whole(iso)

    uv_calls = _lines(iso.uv_log)
    assert completed.returncode == STUB_EXIT, (completed.stdout, completed.stderr)
    assert "BLOCKED" not in completed.stdout + completed.stderr
    assert _helper_calls(iso.helper_log) == [f"start|{NO_PUBLISH}", f"url|{NO_PUBLISH}"]
    assert uv_calls[0] == f"run python - gfs|{NO_PUBLISH}"
    assert uv_calls[-1] == f"run python -|{NO_PUBLISH}"
    assert all(call.endswith(f"|{NO_PUBLISH}") for call in uv_calls)
    assert "[qhh-cycle] starting project-local PostgreSQL" in completed.stdout
    assert not iso.outside.exists()


@pytest.mark.parametrize("publish_roots", [False, True], ids=["control", "publish-roots-set"])
def test_smoke_script_without_database_url_keeps_its_blocked_database_gate(tmp_path: Path, publish_roots: bool) -> None:
    """Must preserve: URL unset -> db-gate.json blocked, exit 0, the helper is not asked."""
    iso = _isolated_copy(tmp_path, "smoke", url=None, uv_fail_at=0)
    if not publish_roots:
        _drop_publish_roots(iso)

    completed = _run_whole(iso)

    assert completed.returncode == 0, (completed.stdout, completed.stderr)
    assert "BLOCKED" not in completed.stdout + completed.stderr
    gate = (iso.run_root / "db-gate.json").read_text(encoding="utf-8")
    assert gate == '{"status": "blocked", "reason": "DATABASE_URL is not set."}\n'
    assert _helper_calls(iso.helper_log) == []
    assert "blocked: DATABASE_URL is not set" in completed.stdout
    assert [call.split("|")[1] for call in _lines(iso.uv_log)] == [NO_PUBLISH, NO_PUBLISH]
    assert not iso.outside.exists()


# --------------------------------------------------------------------------- 2.5 static


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_guard_call_sits_after_the_object_root_call_and_before_the_first_mkdir_and_uv_run(name: str) -> None:
    text = _script_text(name)
    call = _call_line(text)
    assert call == f'{GUARD_NAME} \'{TAGS[name]}\' "$ROOT_DIR"'
    call_at = text.index("\n" + call + "\n")
    object_root_call_line = _top_level_line(text, OBJECT_ROOT_CALL)
    object_root_call_at = text.index("\n" + object_root_call_line + "\n")
    # Directly after the object-root call: the next line.
    assert call_at == object_root_call_at + len(object_root_call_line) + 1
    assert call_at < text.index('mkdir -p "$RUN_ROOT"')
    assert call_at < _first_code_line_offset(text, "mkdir -p")
    assert call_at < _first_code_line_offset(text, "uv run")
    # The block itself sits directly after the object-root block, and the call outside the markers.
    assert text.index(OBJECT_ROOT_END_MARKER + "\n" + BEGIN_MARKER + "\n") >= 0
    assert not text.index(BEGIN_MARKER) < call_at < text.index(END_MARKER)


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_guard_block_is_single_and_does_not_print_a_url(name: str) -> None:
    text = _script_text(name)
    assert text.count(BEGIN_MARKER) == 1
    assert text.count(END_MARKER) == 1
    assert text.index(BEGIN_MARKER) < text.index(END_MARKER)
    # One definition plus one call.
    assert text.count(GUARD_NAME) == 2
    block = _guard_block(text)
    for forbidden in ("qhh_require_object_root_below_run_root", 'mkdir -p "$RUN_ROOT"', "uv run", "set -x", "xtrace"):
        assert forbidden not in block, forbidden

    code_lines = [line.strip() for line in block.splitlines() if not line.lstrip().startswith("#")]
    # The helper is run once, in an `if`, with its stderr discarded.
    helper_lines = [line for line in code_lines if "scripts/local_pg.sh" in line and not line.startswith("printf ")]
    assert len(helper_lines) == 1, helper_lines
    helper_line = helper_lines[0]
    assert helper_line.startswith("if ")
    assert '"$2/scripts/local_pg.sh" url 2>/dev/null' in helper_line
    output_var = re.search(r"if (\w+)=\"\$\(", helper_line)
    assert output_var is not None, helper_line
    name_of_output = output_var.group(1)

    def expands(line: str, var: str) -> bool:
        return f"${var}" in line or "${" + var in line

    # The variables holding the URLs are expanded only in the comparison (and DATABASE_URL in
    # its emptiness check); no echo / printf line expands either.
    for line in code_lines:
        if line.startswith(("printf ", "echo ")) or " printf " in line or " echo " in line:
            assert not expands(line, "DATABASE_URL"), line
            assert not expands(line, name_of_output), line
    comparison = f'[[ "$DATABASE_URL" == "${name_of_output}" ]]'
    assert [line for line in code_lines if expands(line, name_of_output)] == [
        line for line in code_lines if comparison in line
    ]
    assert len([line for line in code_lines if comparison in line]) == 1
    database_url_lines = [line for line in code_lines if expands(line, "DATABASE_URL")]
    assert len(database_url_lines) == 2, database_url_lines
    assert any(comparison in line for line in database_url_lines)
    assert any('"${DATABASE_URL:-}"' in line and comparison not in line for line in database_url_lines)
    # The unset of the three publish variables is the function's first statement.
    first_statement = next(
        line for line in code_lines[code_lines.index(f"{GUARD_NAME}() {{") + 1 :] if line
    )
    assert first_statement == "unset " + " ".join(PUBLISH_NAMES)


def test_guard_block_is_byte_identical_in_both_scripts() -> None:
    assert _guard_block(_script_text("cycle")) == _guard_block(_script_text("smoke"))
