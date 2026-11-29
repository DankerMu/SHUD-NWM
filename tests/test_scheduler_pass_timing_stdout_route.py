"""The pass-timing lines are read from the scheduler unit's stdout file (#3473).

Capability ``scheduler-pass-timing-instrumentation``, requirement "Stdout emission
uses one flushed JSON line per event, versioned". Three bindings:

1. the compute role's tracked scheduler unit routes stdout and stderr with
   ``append:`` to two distinct absolute files (so stdout never reaches the journal);
2. the capability spec sends an operator to that file, not to the journal, for the
   timing lines, and names the unit file read by binding 1;
3. a line emitted by the timing collector is in a file-backed stdout while the
   emitting process is still running (the flush clause).
"""

from __future__ import annotations

import json
import os
import re
import select
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parents[1]
UNIT_RELATIVE_PATH = "infra/systemd/node22/nhms-compute-scheduler.service"
UNIT_PATH = REPO_ROOT / UNIT_RELATIVE_PATH
SPEC_PATH = REPO_ROOT / "openspec/specs/scheduler-pass-timing-instrumentation/spec.md"

REQUIREMENT_NAME = "Stdout emission uses one flushed JSON line per event, versioned"
OLD_REQUIREMENT_NAME = "Stdout emission uses one JSON line per event, versioned"
TIMING_SCHEMA_VERSION = "nhms.scheduler_pass_timing.v1"

# Values that would send the scheduler's output to the journal (or leave it to the
# service manager's default, which is the journal).
_JOURNAL_ROUTES = {"", "journal", "journal+console", "inherit", "kmsg", "kmsg+console"}


# -- unit parsing -----------------------------------------------------------


def parse_unit_section(text: str, section: str) -> list[tuple[str, str]]:
    """Return ``(key, value)`` directives of one ``[section]``, comments skipped."""

    directives: list[tuple[str, str]] = []
    current: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            continue
        if current != section or "=" not in line:
            continue
        key, value = line.split("=", 1)
        directives.append((key.strip(), value.strip()))
    return directives


def check_unit_routes_output_to_append_files(text: str) -> None:
    directives = parse_unit_section(text, "Service")
    paths: dict[str, str] = {}
    for key in ("StandardOutput", "StandardError"):
        values = [value for name, value in directives if name == key]
        assert len(values) == 1, f"[Service] must set {key}= exactly once, found {values!r}"
        value = values[0]
        assert value not in _JOURNAL_ROUTES, f"{key}={value!r} routes the output to the journal"
        assert value.startswith("append:"), f"{key}={value!r} is not append:<file>"
        path = value[len("append:") :]
        assert path and PurePosixPath(path).is_absolute(), f"{key}={value!r}: append: path is not absolute"
        paths[key] = path
    assert paths["StandardOutput"] != paths["StandardError"], (
        f"stdout and stderr are appended to the same file {paths['StandardOutput']!r}"
    )


# -- spec parsing -----------------------------------------------------------


@dataclass
class Clause:
    kind: str  # WHEN or THEN; an AND takes the kind of the clause it follows
    text: str


@dataclass
class Scenario:
    title: str
    clauses: list[Clause] = field(default_factory=list)

    @property
    def whens(self) -> list[str]:
        return [clause.text for clause in self.clauses if clause.kind == "WHEN"]

    @property
    def outcomes(self) -> list[str]:
        return [clause.text for clause in self.clauses if clause.kind == "THEN"]

    @property
    def text(self) -> str:
        return "\n".join([self.title, *(clause.text for clause in self.clauses)])


@dataclass
class Requirement:
    name: str
    body: list[str] = field(default_factory=list)
    scenarios: list[Scenario] = field(default_factory=list)


_CLAUSE_RE = re.compile(r"^- \*\*(WHEN|THEN|AND)\*\*\s+(.*)$")


def parse_requirements(text: str) -> list[Requirement]:
    requirements: list[Requirement] = []
    scenario: Scenario | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            scenario = None
            continue
        if line.startswith("### Requirement:"):
            requirements.append(Requirement(line[len("### Requirement:") :].strip()))
            scenario = None
            continue
        if not requirements:
            continue
        requirement = requirements[-1]
        if line.startswith("#### Scenario:"):
            scenario = Scenario(line[len("#### Scenario:") :].strip())
            requirement.scenarios.append(scenario)
            continue
        if scenario is None:
            requirement.body.append(raw)
            continue
        match = _CLAUSE_RE.match(line)
        if match is None:
            continue
        keyword, clause_text = match.groups()
        if keyword == "AND":
            assert scenario.clauses, f"scenario {scenario.title!r} starts with AND"
            keyword = scenario.clauses[-1].kind
        scenario.clauses.append(Clause(keyword, clause_text))
    return requirements


_NEGATION_RE = re.compile(r"\b(no|zero|none|not|never)\b", re.IGNORECASE)
_LINE_WORD_RE = re.compile(r"\b(lines?|records?|entry|entries)\b", re.IGNORECASE)
# Marks an outcome clause that is about the timing lines themselves.
_TIMING_MARKER_RE = re.compile(
    r"schema_version|nhms\.scheduler_pass_timing|\bstage (entry|entries)\b|\btiming lines?\b",
    re.IGNORECASE,
)


def shows_timing_lines(clause: str) -> bool:
    """An outcome clause that says timing lines are shown (not denied)."""

    return bool(_TIMING_MARKER_RE.search(clause)) and not _NEGATION_RE.search(clause)


def denies_lines(clause: str) -> bool:
    """An outcome clause that says some lines are not shown."""

    return bool(_NEGATION_RE.search(clause)) and bool(_LINE_WORD_RE.search(clause))


def _requirement(text: str, name: str) -> Requirement:
    matches = [requirement for requirement in parse_requirements(text) if requirement.name == name]
    assert len(matches) == 1, f"expected one requirement named {name!r}, found {len(matches)}"
    return matches[0]


def check_requirement_renamed(text: str) -> None:
    names = [requirement.name for requirement in parse_requirements(text)]
    assert REQUIREMENT_NAME in names, f"requirement {REQUIREMENT_NAME!r} missing; requirements: {names!r}"
    assert OLD_REQUIREMENT_NAME not in names, f"old requirement {OLD_REQUIREMENT_NAME!r} still present"


def check_live_scenario_reads_unit_stdout_file(text: str) -> None:
    requirement = _requirement(text, REQUIREMENT_NAME)
    # The scenario where an operator reads the lines: its WHEN names the unit's stdout
    # setting and nothing in it points at the journal.
    live = [
        scenario.title
        for scenario in requirement.scenarios
        if any("StandardOutput=append:" in when for when in scenario.whens) and "journal" not in scenario.text.lower()
    ]
    assert live, (
        "no scenario of the requirement names StandardOutput=append: in its WHEN without pointing at the journal; "
        f"scenarios: {[s.title for s in requirement.scenarios]!r}"
    )


def check_no_journal_scenario_shows_timing_lines(text: str) -> None:
    problems: list[str] = []
    for requirement in parse_requirements(text):
        for scenario in requirement.scenarios:
            if "journal" not in scenario.text.lower():
                continue
            shown = [outcome for outcome in scenario.outcomes if shows_timing_lines(outcome)]
            if shown:
                problems.append(f"{scenario.title!r} ({requirement.name}) shows timing lines: {shown!r}")
            if not any(denies_lines(outcome) for outcome in scenario.outcomes):
                problems.append(f"{scenario.title!r} ({requirement.name}) names the journal but denies no line")
    assert not problems, "journal scenarios that send an operator to the journal: " + "; ".join(problems)


def check_requirement_names_the_unit_file(text: str) -> None:
    requirement = _requirement(text, REQUIREMENT_NAME)
    named = set(re.findall(r"`(infra/[^`\s]+\.service)`", "\n".join(requirement.body)))
    assert named == {UNIT_RELATIVE_PATH}, (
        f"requirement names unit files {sorted(named)!r}, the unit test reads {UNIT_RELATIVE_PATH!r}"
    )


# -- tests: the unit and the spec -----------------------------------------


def test_scheduler_unit_appends_stdout_and_stderr_to_distinct_absolute_files() -> None:
    check_unit_routes_output_to_append_files(UNIT_PATH.read_text(encoding="utf-8"))


def test_spec_requirement_carries_the_flushed_name_and_not_the_old_one() -> None:
    check_requirement_renamed(SPEC_PATH.read_text(encoding="utf-8"))


def test_spec_live_scenario_reads_the_unit_stdout_file() -> None:
    check_live_scenario_reads_unit_stdout_file(SPEC_PATH.read_text(encoding="utf-8"))


def test_spec_no_journal_scenario_shows_timing_lines() -> None:
    check_no_journal_scenario_shows_timing_lines(SPEC_PATH.read_text(encoding="utf-8"))


def test_spec_requirement_names_the_unit_file_the_unit_test_reads() -> None:
    check_requirement_names_the_unit_file(SPEC_PATH.read_text(encoding="utf-8"))


# -- test: the flush ------------------------------------------------------

_STAGE_NAME = "flush_probe_stage"

_CHILD = f"""
import os
import sys

if sys.stdout.write_through or sys.stdout.line_buffering or sys.stdout.isatty():
    sys.stderr.write("child stdout is not a block-buffered file; the flush is not under test\\n")
    sys.exit(3)

from services.orchestrator.scheduler_timing import SchedulerPassTiming

emitted_fd = int(sys.argv[1])
timing = SchedulerPassTiming("scheduler_flush_probe_000000000000", "stage")
with timing.stage_span({_STAGE_NAME!r}, source_id="gfs", cycle_id="2026112900"):
    os.write(emitted_fd, b"E")
    os.close(emitted_fd)
    sys.stdin.read()
"""


def test_stage_line_is_in_file_backed_stdout_while_the_process_runs(tmp_path: Path) -> None:
    script = tmp_path / "emit_one_stage.py"
    script.write_text(_CHILD, encoding="utf-8")
    stdout_path = tmp_path / "scheduler.log"
    stdout_path.write_bytes(b"")
    stderr_path = tmp_path / "scheduler.err"

    env = {key: value for key, value in os.environ.items() if key != "PYTHONUNBUFFERED"}
    env["PYTHONPATH"] = str(REPO_ROOT)
    argv = [sys.executable, str(script)]
    assert "-u" not in argv

    read_fd, write_fd = os.pipe()
    with stdout_path.open("ab") as stdout_file, stderr_path.open("wb") as stderr_file:
        proc = subprocess.Popen(
            [*argv, str(write_fd)],
            cwd=REPO_ROOT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=stdout_file,
            stderr=stderr_file,
            pass_fds=(write_fd,),
        )
    os.close(write_fd)
    try:
        ready, _, _ = select.select([read_fd], [], [], 20.0)
        assert ready, f"child did not signal within 20 s; stderr: {stderr_path.read_text(errors='replace')!r}"
        signal = os.read(read_fd, 1)
        assert signal == b"E", (
            f"child exited before emitting (rc={proc.poll()}); stderr: {stderr_path.read_text(errors='replace')!r}"
        )
        assert proc.poll() is None, "child must still be running when the file is read"

        content = stdout_path.read_bytes()
        assert content.endswith(b"\n"), f"no complete line in the stdout file while the child runs: {content!r}"
        records = [json.loads(line) for line in content.decode("utf-8").splitlines()]
        stage_started = [
            record
            for record in records
            if record.get("schema_version") == TIMING_SCHEMA_VERSION
            and record.get("phase") == "stage:started"
            and record.get("stage_name") == _STAGE_NAME
        ]
        assert len(stage_started) == 1, f"expected one stage:started timing line, got {records!r}"
    finally:
        os.close(read_fd)
        if proc.stdin is not None:
            proc.stdin.close()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    assert proc.returncode == 0, f"child rc={proc.returncode}; stderr: {stderr_path.read_text(errors='replace')!r}"
