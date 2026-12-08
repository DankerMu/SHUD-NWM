"""#3546: the QHH diagnostic scripts refuse an object-store root outside their own run root.

Both shell entrypoints carry the same guard between the marker comments
``# >>> qhh object-root guard`` / ``# <<< qhh object-root guard``. The tests here:

* run that block (plus each script's own ``RUN_ROOT=`` / ``OBJECT_ROOT=`` lines and its
  call line, all cut from the script text) in a bash harness on trees under ``tmp_path``;
* run a COPY of each script whole under ``tmp_path`` with a stub ``uv`` (and, for the smoke
  script, a stub ``.venv/bin/python``), no ``scripts/local_pg.sh`` and an explicit
  environment — never the real checkout, never a database or the network;
* pin the block's shape and the call's position statically.

Pass/refuse expectations come from the change's task list
(openspec/changes/archive/2026-12-08-qhh-diagnostic-refuses-foreign-object-root/tasks.md 2.1); expected
resolved paths come from ``os.path.realpath``.
"""

from __future__ import annotations

import os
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
BEGIN_MARKER = "# >>> qhh object-root guard"
END_MARKER = "# <<< qhh object-root guard"
GUARD_NAME = "qhh_require_object_root_below_run_root"
RULE = "the object-store root of the QHH diagnostic chain must be its run root or a directory below it."
STUB_EXIT = 7  # the stub's fixed failure code; the refusal's code is 2
CYCLE_TIME = "2026060800"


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


def _first_code_uv_run(text: str) -> int:
    """Offset of the first non-comment line that runs ``uv run``."""
    offset = 0
    for line in text.splitlines(keepends=True):
        if "uv run" in line and not line.lstrip().startswith(("#", "printf ")):
            return offset
        offset += len(line)
    raise AssertionError("no uv run line")


# --------------------------------------------------------------------------- 2.1 harness


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A work tree: run/ (with sub/, a file, links), run2/, outside/, an alias of run/."""
    work = tmp_path / "w"
    (work / "run" / "sub").mkdir(parents=True)
    (work / "run2").mkdir()
    (work / "outside" / "d").mkdir(parents=True)
    (work / "alias").symlink_to("run")
    (work / "run" / "linkout").symlink_to("../outside")
    (work / "run" / "dangling").symlink_to(str(tmp_path / "does-not-exist" / "x"))
    (work / "run" / "file").write_text("x", encoding="utf-8")
    (work / "run" / "linkfile").symlink_to("file")
    (work / "afile").write_text("x", encoding="utf-8")
    return work


def _harness(tmp_path: Path, name: str) -> Path:
    text = _script_text(name)
    body = (
        "set -euo pipefail\n"
        'ROOT_DIR="$PWD"\n'
        + _top_level_line(text, 'RUN_ROOT="${QHH_RUN_ROOT:-')
        + "\n"
        + _top_level_line(text, 'OBJECT_ROOT="${OBJECT_STORE_ROOT:-')
        + "\n"
        + _guard_block(text)
        + _call_line(text)
        + "\n"
        + "printf 'passed PWD=%s\\n' \"$PWD\"\n"
    )
    harness = tmp_path / f"harness-{name}.sh"
    harness.write_text(body, encoding="utf-8")
    return harness


@dataclass(frozen=True)
class Case:
    id: str
    run: str  # QHH_RUN_ROOT, relative to the work tree unless absolute or "/"
    obj: str | None  # OBJECT_STORE_ROOT; None = unset
    verdict: str  # "pass" | "outside" | "unverifiable"
    run_resolvable: bool = True
    obj_resolvable: bool = True


CASES = [
    # accepted
    Case("unset", "{w}/run", None, "pass"),
    Case("unset-run-root-not-yet-existing", "{w}/notyet/run", None, "pass"),
    Case("empty", "{w}/run", "", "pass"),
    Case("run-root-itself", "{w}/run", "{w}/run", "pass"),
    # The run root itself written as another string is resolved, then accepted as equal.
    Case("run-root-itself-trailing-slash", "{w}/run", "{w}/run/", "pass"),
    Case("run-root-itself-via-alias", "{w}/run", "{w}/alias", "pass"),
    Case("existing-below", "{w}/run", "{w}/run/sub", "pass"),
    Case("not-yet-existing-two-below", "{w}/run", "{w}/run/new1/new2", "pass"),
    Case("run-alias-object-physical", "{w}/alias", "{w}/run/sub", "pass"),
    Case("run-physical-object-alias", "{w}/run", "{w}/alias/sub", "pass"),
    Case("relative-below-relative", "run", "run/sub", "pass"),
    Case("run-root-slash-accepts-anything", "/", "{w}/outside", "pass"),
    # refused: resolved outside
    Case("absolute-outside", "{w}/run", "{w}/outside", "outside"),
    Case("prefix-sibling", "{w}/run", "{w}/run2", "outside"),
    Case("dotdot-out-existing", "{w}/run", "{w}/run/../outside", "outside"),
    Case("dotdot-out-not-yet-existing", "{w}/run", "{w}/run/../outside/new", "outside"),
    Case("link-inside-to-outside", "{w}/run", "{w}/run/linkout", "outside"),
    Case("below-link-to-outside", "{w}/run", "{w}/run/linkout/new", "outside"),
    # refused: cannot be verified
    Case("dangling-link", "{w}/run", "{w}/run/dangling", "unverifiable", obj_resolvable=False),
    Case("regular-file", "{w}/run", "{w}/run/file", "unverifiable", obj_resolvable=False),
    Case("below-regular-file", "{w}/run", "{w}/run/file/x", "unverifiable", obj_resolvable=False),
    Case("link-to-file", "{w}/run", "{w}/run/linkfile", "unverifiable", obj_resolvable=False),
    Case("remainder-dotdot-back-inside", "{w}/run", "{w}/run/new/../sub", "unverifiable", obj_resolvable=False),
    Case("remainder-dot", "{w}/run", "{w}/run/new/./x", "unverifiable", obj_resolvable=False),
    # A run root the guard cannot verify (proposal rule 3): the object root that is the very
    # string of the run root (unset, empty, identical) passes without resolving either side ...
    Case("unverifiable-run-dotdot-object-unset", "{w}/new/../run", None, "pass"),
    Case("unverifiable-run-dotdot-object-empty", "{w}/new/../run", "", "pass"),
    Case("unverifiable-run-dotdot-object-same", "{w}/new/../run", "{w}/new/../run", "pass"),
    Case("unverifiable-run-through-file-object-unset", "{w}/afile/run", None, "pass"),
    Case("unverifiable-run-through-file-object-empty", "{w}/afile/run", "", "pass"),
    Case("unverifiable-run-through-file-object-same", "{w}/afile/run", "{w}/afile/run", "pass"),
    # ... and any object root that differs as a string is judged and refused.
    Case(
        "unverifiable-run-dotdot-object-below",
        "{w}/new/../run",
        "{w}/new/../run/store",
        "unverifiable",
        run_resolvable=False,
        obj_resolvable=False,
    ),
    Case(
        "unverifiable-run-through-file-object-below",
        "{w}/afile/run",
        "{w}/afile/run/store",
        "unverifiable",
        run_resolvable=False,
        obj_resolvable=False,
    ),
    Case(
        "unverifiable-run-through-file-object-outside",
        "{w}/afile/run",
        "{w}/outside",
        "unverifiable",
        run_resolvable=False,
    ),
]


@pytest.mark.parametrize("bash", BASHES)
@pytest.mark.parametrize("name", sorted(SCRIPTS))
@pytest.mark.parametrize("case", CASES, ids=[case.id for case in CASES])
def test_guard_block_resolves_and_judges_the_object_root(
    tmp_path: Path, tree: Path, case: Case, name: str, bash: str
) -> None:
    harness = _harness(tmp_path, name)
    cwd = os.path.realpath(tree)
    run = case.run.format(w=tree)
    env = {"PATH": "/usr/bin:/bin", "QHH_RUN_ROOT": run}
    obj = None if case.obj is None else case.obj.format(w=tree)
    if obj is not None:
        env["OBJECT_STORE_ROOT"] = obj

    completed = subprocess.run(
        [bash, str(harness)],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )

    if case.verdict == "pass":
        assert completed.returncode == 0, completed.stderr
        assert completed.stderr == ""
        # The guard changed directory only inside a subshell.
        assert completed.stdout == f"passed PWD={cwd}\n"
        return

    assert completed.returncode == 2, (completed.returncode, completed.stderr)
    assert "passed" not in completed.stdout
    effective_obj = run if not obj else obj  # the script's own default rule

    def shown(given: str, resolvable: bool) -> str:
        return os.path.realpath(os.path.join(cwd, given)) if resolvable else given

    run_shown = shown(run, case.run_resolvable)
    obj_shown = shown(effective_obj, case.obj_resolvable)
    tag = TAGS[name]
    if case.verdict == "outside":
        expected = f"{tag} BLOCKED: object-store root {obj_shown} is outside the run root {run_shown}; {RULE}\n"
    else:
        expected = (
            f"{tag} BLOCKED: cannot verify that the object-store root {obj_shown} lies at or below the run root "
            f"{run_shown} (a path component exists but is not a directory, or a part that does not exist yet "
            f"contains . or ..); {RULE}\n"
        )
    assert completed.stderr == expected


# --------------------------------------------------------------------------- 2.2 / 2.3 whole script

UV_STUB = """#!/bin/bash
# Logs every call; answers with its last argument until call number UV_STUB_FAIL_AT,
# where it fails with a fixed code.
printf '%s\\n' "$*" >> "$UV_STUB_LOG"
cat > /dev/null
calls=$(wc -l < "$UV_STUB_LOG")
if [ "$calls" -ge "$UV_STUB_FAIL_AT" ]; then
  exit {code}
fi
printf '%s\\n' "${@: -1}"
""".replace("{code}", str(STUB_EXIT))

PYTHON_STUB = """#!/bin/bash
printf '%s\\n' "$*" >> "$PYTHON_STUB_LOG"
exit {code}
""".replace("{code}", str(STUB_EXIT))


@dataclass
class Isolated:
    repo: Path
    script: Path
    uv_log: Path
    python_log: Path
    env: dict[str, str]


def _isolated_copy(tmp_path: Path, name: str, *, fail_at: int) -> Isolated:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    script = repo / "scripts" / SCRIPTS[name].name
    shutil.copyfile(SCRIPTS[name], script)
    script.chmod(0o755)
    assert not (repo / "scripts" / "local_pg.sh").exists()

    stub_bin = tmp_path / "stub-bin"
    stub_bin.mkdir()
    uv = stub_bin / "uv"
    uv.write_text(UV_STUB, encoding="utf-8")
    uv.chmod(0o755)
    uv_log = tmp_path / "uv-calls.log"
    uv_log.touch()

    python_log = tmp_path / "python-calls.log"
    python_log.touch()
    env = {
        "PATH": f"{stub_bin}:/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
        "QHH_RUN_ROOT": str(tmp_path / "run-root"),
        "UV_STUB_LOG": str(uv_log),
        "UV_STUB_FAIL_AT": str(fail_at),
        "PYTHON_STUB_LOG": str(python_log),
    }
    if name == "cycle":
        env["QHH_CYCLE_TIME"] = CYCLE_TIME
        env["DATABASE_URL"] = "postgresql://stub:stub@127.0.0.1:9/stub"
        env["QHH_AUTO_START_PG"] = "0"
    else:
        python = repo / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text(PYTHON_STUB, encoding="utf-8")
        python.chmod(0o755)
    return Isolated(repo=repo, script=script, uv_log=uv_log, python_log=python_log, env=env)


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


# The cycle script answers two `uv run python -` snippets (source normalisation) before
# its first mkdir; the stub lets those through so "nothing created" is a real check, and
# fails on the call after the mkdir. The smoke script creates its roots before its first
# `uv` call, so failing on call 1 already comes after the mkdir.
REFUSAL_FAIL_AT = {"cycle": 3, "smoke": 1}
FIRST_UV_CALL = {
    "cycle": "run python - gfs",
    "smoke": "run nhms-model discover-basins --basins-root data/Basins --output {run}/basins-inventory.json",
}


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_whole_script_refuses_an_outside_object_root_before_doing_anything(tmp_path: Path, name: str) -> None:
    iso = _isolated_copy(tmp_path, name, fail_at=REFUSAL_FAIL_AT[name])
    outside = tmp_path / "production-raw" / "store"
    iso.env["OBJECT_STORE_ROOT"] = str(outside)
    run_root = Path(iso.env["QHH_RUN_ROOT"])

    completed = _run_whole(iso)

    # Compared as one record so a failure shows every way the run went wrong.
    observed = {
        "uv_calls": iso.uv_log.read_text(encoding="utf-8").splitlines(),
        "python_calls": iso.python_log.read_text(encoding="utf-8").splitlines(),
        "returncode": completed.returncode,
        "stderr_blocked_lines": [line for line in completed.stderr.splitlines() if "BLOCKED" in line],
        "stdout_blocked_lines": [line for line in completed.stdout.splitlines() if "BLOCKED" in line],
        "outside_parent_exists": outside.parent.exists(),
        "run_root_exists": run_root.exists(),
    }
    assert observed == {
        "uv_calls": [],
        "python_calls": [],
        "returncode": 2,
        "stderr_blocked_lines": observed["stderr_blocked_lines"][:1] or ["<none>"],
        "stdout_blocked_lines": [],
        "outside_parent_exists": False,
        "run_root_exists": False,
    }, (completed.stdout, completed.stderr)
    assert len(observed["stderr_blocked_lines"]) == 1
    line = observed["stderr_blocked_lines"][0]
    assert line.startswith(f"{TAGS[name]} BLOCKED: ")
    assert f"object-store root {os.path.realpath(outside)} " in line
    assert f"run root {os.path.realpath(run_root)};" in line


@pytest.mark.parametrize("name", sorted(SCRIPTS))
@pytest.mark.parametrize("object_root", ["unset", "run-root-other-spelling", "below"])
def test_whole_script_with_an_object_root_at_or_below_the_run_root_reaches_its_first_uv_call(
    tmp_path: Path, name: str, object_root: str
) -> None:
    iso = _isolated_copy(tmp_path, name, fail_at=1)
    if name == "cycle":
        # #3580: the stub URL is not the copy's helper's; the opt-in takes it without a helper.
        iso.env["QHH_ALLOW_FOREIGN_DATABASE"] = "1"
    run_root = Path(iso.env["QHH_RUN_ROOT"])
    if object_root == "run-root-other-spelling":
        # Not the same string, so it is resolved and judged equal to the run root.
        iso.env["OBJECT_STORE_ROOT"] = f"{run_root}/"
    elif object_root == "below":
        iso.env["OBJECT_STORE_ROOT"] = str(run_root / "object-store")

    completed = _run_whole(iso)

    assert "BLOCKED" not in completed.stdout + completed.stderr
    assert completed.returncode == STUB_EXIT, (completed.returncode, completed.stdout, completed.stderr)
    assert iso.uv_log.read_text(encoding="utf-8") == FIRST_UV_CALL[name].format(run=run_root) + "\n"
    assert iso.python_log.read_text(encoding="utf-8") == ""


# --------------------------------------------------------------------------- 2.4 static


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_guard_call_sits_after_the_roots_and_before_the_first_mkdir_and_uv_run(name: str) -> None:
    text = _script_text(name)
    call = _call_line(text)
    assert call == f'{GUARD_NAME} \'{TAGS[name]}\' "$RUN_ROOT" "$OBJECT_ROOT"'
    call_at = text.index("\n" + call + "\n")
    assert text.index('\nOBJECT_ROOT="${OBJECT_STORE_ROOT:-') < call_at
    assert text.index('\nRUN_ROOT="${QHH_RUN_ROOT:-') < call_at
    assert call_at < text.index('mkdir -p "$RUN_ROOT"')
    assert call_at < _first_code_uv_run(text)
    # The call is outside the markers.
    assert not text.index(BEGIN_MARKER) < call_at < text.index(END_MARKER)


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_guard_block_is_single_and_pure_bash(name: str) -> None:
    text = _script_text(name)
    assert text.count(BEGIN_MARKER) == 1
    assert text.count(END_MARKER) == 1
    assert text.index(BEGIN_MARKER) < text.index(END_MARKER)
    assert [line for line in text.splitlines() if line.startswith(GUARD_NAME + " ")] == [_call_line(text)]
    # One definition plus one call.
    assert text.count(GUARD_NAME) == 2
    block = _guard_block(text)
    for forbidden in ("uv run", "PYTHON", "python", "realpath", "readlink"):
        assert forbidden not in block, forbidden


def test_guard_block_is_byte_identical_in_both_scripts() -> None:
    assert _guard_block(_script_text("cycle")) == _guard_block(_script_text("smoke"))
