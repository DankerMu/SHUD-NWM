"""The sharded full regression (#2710): partition and ci.yml wiring.

``Unit Tests (full)`` runs as a matrix; each shard runs the test files
``scripts/ci/shard_tests.py`` assigns to it. The partition must be complete and
disjoint for any file set, or the only whole-repo regression silently becomes a
partial one. Expected values here come from the partition rule itself (sets,
not a second implementation) and from ``git ls-files`` for the real tree.
"""

from __future__ import annotations

import fnmatch
import json
import random
import statistics
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.ci import shard_tests

CI_WORKFLOW = Path(".github/workflows/ci.yml")
MARKER_EXPRESSION = '-m "not e2e and not grib and not integration"'
LOCKED_SYNC = "uv sync --locked --all-extras --dev"


def _synthetic(count: int) -> tuple[list[str], dict[str, float]]:
    files = [f"tests/test_{index:03d}.py" for index in range(count)]
    # Every third file is unknown to the table: it must still land in one shard.
    durations = {path: float((index * 37) % 101 + 1) for index, path in enumerate(files) if index % 3}
    return files, durations


# --- the partition ---------------------------------------------------------------


@pytest.mark.parametrize(("count", "total"), [(4, 4), (5, 2), (57, 4), (200, 7), (9, 1)])
def test_partition_is_complete_and_disjoint(count: int, total: int) -> None:
    files, durations = _synthetic(count)

    shards = shard_tests.partition(files, durations, total)

    assert len(shards) == total
    flat = [path for shard in shards for path in shard]
    assert len(flat) == len(set(flat)) == count  # no file twice
    assert set(flat) == set(files)  # no file dropped


def test_partition_does_not_depend_on_the_input_order() -> None:
    files, durations = _synthetic(120)
    expected = shard_tests.partition(files, durations, 4)

    for seed in range(5):
        shuffled = files[:]
        random.Random(seed).shuffle(shuffled)
        assert shard_tests.partition(shuffled, durations, 4) == expected
    assert shard_tests.partition(reversed(files), durations, 4) == expected


def test_each_shard_is_listed_in_ascending_path_order() -> None:
    files, durations = _synthetic(120)

    for shard in shard_tests.partition(files, durations, 4):
        assert shard == sorted(shard)


def test_greedy_rule_heaviest_first_onto_the_lightest_shard_lowest_index_on_ties() -> None:
    durations = {"tests/test_a.py": 10.0, "tests/test_b.py": 7.0, "tests/test_c.py": 7.0, "tests/test_d.py": 2.0}

    # a(10) -> shard 1 (all empty, lowest index); b(7) -> shard 2; c(7) -> shard 2
    # is at 7 < 10 so c joins b (14); d(2) -> shard 1 (10 < 14).
    assert shard_tests.partition(list(durations), durations, 2) == [
        ["tests/test_a.py", "tests/test_d.py"],
        ["tests/test_b.py", "tests/test_c.py"],
    ]


def test_unknown_file_gets_the_median_weight() -> None:
    durations = {"tests/test_a.py": 1.0, "tests/test_b.py": 5.0, "tests/test_c.py": 100.0}
    assert shard_tests.default_weight(durations) == statistics.median(durations.values()) == 5.0

    # new(5, the median) ties with b(5): path order puts b first. c(100) -> shard 1,
    # b -> shard 2, new -> shard 2 (5 < 100), a -> shard 2 (10 < 100).
    shards = shard_tests.partition([*durations, "tests/test_new.py"], durations, 2)

    assert shards == [["tests/test_c.py"], ["tests/test_a.py", "tests/test_b.py", "tests/test_new.py"]]


def test_default_weight_of_an_empty_table_is_positive() -> None:
    assert shard_tests.default_weight({}) > 0


def test_partition_balances_within_one_heaviest_file() -> None:
    files, durations = _synthetic(200)
    default = shard_tests.default_weight(durations)

    shards = shard_tests.partition(files, durations, 4)
    loads = [sum(durations.get(path, default) for path in shard) for shard in shards]

    assert max(loads) - min(loads) <= max(durations.values())


# --- the real tree -----------------------------------------------------------------


def _tracked_test_files() -> set[str]:
    listed = subprocess.run(["git", "ls-files", "tests"], check=True, capture_output=True, text=True).stdout.split("\n")
    return {
        path
        for path in listed
        if any(fnmatch.fnmatch(path.rsplit("/", 1)[-1], pattern) for pattern in ("test_*.py", "*_test.py"))
    }


def test_collected_file_set_matches_pytests_rule_on_the_real_tree() -> None:
    collected = shard_tests.collect_test_files()

    assert collected == sorted(collected)
    assert Path(__file__).resolve().relative_to(Path.cwd().resolve()).as_posix() in collected
    assert "tests/conftest.py" not in collected
    # Every tracked test file is listed; anything else listed is an untracked
    # test file on disk, which pytest would collect too.
    assert _tracked_test_files() <= set(collected)
    assert all(Path(path).is_file() for path in collected)


def test_real_tree_partition_is_complete_disjoint_and_never_empty() -> None:
    workflow = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    total = len(workflow["jobs"]["unit-test"]["strategy"]["matrix"]["shard"])
    collected = shard_tests.collect_test_files()
    durations = shard_tests.load_durations()

    shards = shard_tests.partition(collected, durations, total)

    flat = [path for shard in shards for path in shard]
    assert sorted(flat) == collected
    assert len(flat) == len(set(flat))
    assert all(shards)


def test_collection_follows_python_files_and_nested_directories(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["checks"]\npython_files = ["check_*.py"]\n', encoding="utf-8"
    )
    for relative in (
        "checks/check_a.py",
        "checks/nested/deep/check_b.py",
        "checks/test_ignored_by_python_files.py",
        "checks/conftest.py",
        "checks/__pycache__/check_cached.py",
        "checks/.hidden/check_hidden.py",
        "elsewhere/check_outside_testpaths.py",
    ):
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / relative).write_text("", encoding="utf-8")

    assert shard_tests.collect_test_files(tmp_path) == ["checks/check_a.py", "checks/nested/deep/check_b.py"]


def test_collection_defaults_to_both_pytest_patterns(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', encoding="utf-8")
    for relative in ("tests/test_a.py", "tests/sub/b_test.py", "tests/helper.py"):
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / relative).write_text("", encoding="utf-8")

    assert shard_tests.collect_test_files(tmp_path) == ["tests/sub/b_test.py", "tests/test_a.py"]


def test_duration_table_is_a_flat_sorted_map_of_test_paths_to_seconds() -> None:
    durations = json.loads(shard_tests.DURATIONS_PATH.read_text(encoding="utf-8"))

    assert durations and list(durations) == sorted(durations)
    assert all(isinstance(seconds, (int, float)) and seconds >= 0 for seconds in durations.values())
    # No "every key still exists" pin: deleting a test file must not require
    # regenerating the table. A stale key is simply never looked up.
    assert all(path.startswith("tests/") and path.endswith(".py") for path in durations)


def test_stale_table_entries_are_ignored() -> None:
    durations = {"tests/test_a.py": 1.0, "tests/test_deleted.py": 500.0}

    assert shard_tests.partition(["tests/test_a.py", "tests/test_b.py"], durations, 2) == [
        ["tests/test_b.py"],
        ["tests/test_a.py"],
    ]


# --- the CLI ---------------------------------------------------------------------------


def _tree(tmp_path: Path, count: int) -> Path:
    (tmp_path / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', encoding="utf-8")
    (tmp_path / "tests").mkdir()
    for index in range(count):
        (tmp_path / "tests" / f"test_{index}.py").write_text("", encoding="utf-8")
    table = tmp_path / "durations.json"
    table.write_text(json.dumps({"tests/test_0.py": 9.0, "tests/test_1.py": 1.0}), encoding="utf-8")
    return table


def test_cli_prints_one_shard_and_the_shards_cover_the_tree(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    table = _tree(tmp_path, 7)
    printed: list[list[str]] = []

    for shard in (1, 2, 3):
        argv = ["--shard", str(shard), "--total", "3", "--root", str(tmp_path), "--durations", str(table)]
        assert shard_tests.main(argv) == 0
        printed.append(capsys.readouterr().out.splitlines())

    assert all(lines == sorted(lines) and lines for lines in printed)
    assert sorted(path for lines in printed for path in lines) == [f"tests/test_{index}.py" for index in range(7)]


def test_cli_exits_non_zero_and_prints_nothing_for_an_empty_shard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = _tree(tmp_path, 2)

    code = shard_tests.main(["--shard", "3", "--total", "3", "--root", str(tmp_path), "--durations", str(table)])

    captured = capsys.readouterr()
    assert code != 0
    assert captured.out == ""
    assert "empty" in captured.err


@pytest.mark.parametrize("shard", ["0", "5"])
def test_cli_rejects_a_shard_index_outside_the_matrix(shard: str, tmp_path: Path) -> None:
    table = _tree(tmp_path, 8)

    with pytest.raises(SystemExit) as excinfo:
        shard_tests.main(["--shard", shard, "--total", "4", "--root", str(tmp_path), "--durations", str(table)])
    assert excinfo.value.code != 0


def test_durations_subcommand_sums_testcase_time_per_file(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', encoding="utf-8")
    for relative in ("tests/test_a.py", "tests/sub/test_b.py"):
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / relative).write_text("", encoding="utf-8")
    junit = tmp_path / "full.xml"
    junit.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="5">
  <testcase classname="tests.test_a" name="test_one" time="1.25"/>
  <testcase classname="tests.test_a.TestThing" name="test_two" time="0.5"/>
  <testcase classname="tests.test_a.TestThing.TestInner" name="test_three[x.y]" time="0.25"><skipped/></testcase>
  <testcase classname="tests.sub.test_b" name="test_four" time="3.0004"/>
  <testcase classname="tests.test_gone" name="test_five" time="9"/>
</testsuite></testsuites>
""",
        encoding="utf-8",
    )
    output = tmp_path / "table.json"

    code = shard_tests.main(["durations", "--junit", str(junit), "--root", str(tmp_path), "--output", str(output)])

    assert code == 0
    text = output.read_text(encoding="utf-8")
    assert json.loads(text) == {"tests/sub/test_b.py": 3.0, "tests/test_a.py": 2.0}
    assert list(json.loads(text)) == ["tests/sub/test_b.py", "tests/test_a.py"]
    assert text.endswith("\n")


# --- ci.yml wiring ----------------------------------------------------------------------


def _unit_test_job() -> dict[str, Any]:
    return yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["unit-test"]


def _runs(job: dict[str, Any]) -> list[str]:
    return [str(step.get("run", "")) for step in job["steps"]]


def _step_run(name: str) -> str:
    (step,) = [step for step in _unit_test_job()["steps"] if step.get("name") == name]
    return str(step["run"])


def test_full_job_is_a_single_dimension_matrix_of_six_shards_that_do_not_cancel_each_other() -> None:
    strategy = _unit_test_job()["strategy"]

    assert strategy["fail-fast"] is False
    assert strategy["matrix"] == {"shard": [1, 2, 3, 4, 5, 6]}
    assert set(strategy) == {"fail-fast", "matrix"}


def test_full_job_name_is_static_and_its_timeout_is_a_literal_not_above_the_old_wall() -> None:
    job = _unit_test_job()

    assert job["name"] == "Unit Tests (full)"
    assert "${{" not in job["name"]
    assert type(job["timeout-minutes"]) is int
    assert job["timeout-minutes"] == 30
    assert job["timeout-minutes"] <= 60


def test_shard_total_comes_from_the_matrix_and_the_list_is_written_by_its_own_command() -> None:
    runs = _runs(_unit_test_job())
    lister = next(run for run in runs if "scripts/ci/shard_tests.py" in run)

    assert (
        "python scripts/ci/shard_tests.py --shard ${{ matrix.shard }} --total ${{ strategy.job-total }}"
        " > shard-files.txt"
    ) in lister
    assert "pytest" not in lister  # a failing lister fails its own step, before pytest starts
    assert lister == _step_run("List this shard's test files")
    # An empty list must fail here: pytest given no path would run all of `testpaths`.
    assert "test -s shard-files.txt" in lister.splitlines()
    assert runs.index(lister) < next(index for index, run in enumerate(runs) if "pytest" in run)


def test_no_command_substitution_feeds_pytest_anywhere_in_ci_yml() -> None:
    text = CI_WORKFLOW.read_text(encoding="utf-8")

    assert "pytest $(" not in text
    assert "pytest `" not in text


def test_shard_pytest_step_reads_the_file_and_keeps_the_flags_and_marker_expression() -> None:
    (pytest_run,) = [run for run in _runs(_unit_test_job()) if "pytest" in run]

    assert "shard-files.txt" in pytest_run
    assert "pytest tests/" not in pytest_run  # never the whole testpath in a shard
    for flag in ("-q", "--tb=short", "--durations=25", MARKER_EXPRESSION):
        assert flag in pytest_run
    assert pytest_run == _step_run("Run full unit test suite")
    # No command substitution at all in this step: the list comes from the file.
    assert "$(" not in pytest_run
    assert "`" not in pytest_run
    assert "mapfile -t shard_files < shard-files.txt" in pytest_run
    assert '"${shard_files[@]}"' in pytest_run


def test_full_job_keeps_its_gate_and_prerequisite_steps() -> None:
    job = _unit_test_job()
    runs = _runs(job)

    assert job["needs"] == "changes"
    gate = " ".join(job["if"].split())
    assert gate == "github.event_name == 'workflow_dispatch' || needs.changes.outputs.pytest == 'true'"
    assert job["steps"][0]["with"] == {"fetch-depth": 0}
    assert LOCKED_SYNC in runs
    assert 'echo "$PWD/.venv/bin" >> "$GITHUB_PATH"' in runs
    assert any("mkdir -p /scratch/frd_muziyao" in run for run in runs)


def test_ci_yml_still_has_exactly_three_locked_installs() -> None:
    text = CI_WORKFLOW.read_text(encoding="utf-8")

    assert text.count(f"run: {LOCKED_SYNC}\n") == 3


# --- ci.yml wiring: the sharded mocked-regression Playwright lane (#2844) ---------------

E2E_LANE_SCRIPT = "test:e2e:mocked-regression"


def _frontend_job(key: str) -> dict[str, Any]:
    return yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))["jobs"][key]


def test_mocked_lane_is_a_single_dimension_matrix_whose_shards_do_not_cancel_each_other() -> None:
    job = _frontend_job("frontend-e2e")
    strategy = job["strategy"]

    assert strategy["fail-fast"] is False
    assert set(strategy) == {"fail-fast", "matrix"}
    assert set(strategy["matrix"]) == {"shard"}
    shards = strategy["matrix"]["shard"]
    # Playwright shards are 1-based and contiguous; a gap would drop that shard's tests.
    assert shards == list(range(1, len(shards) + 1))
    assert len(shards) > 1
    assert job["name"] == "Frontend E2E (mocked)"  # GitHub appends " (<shard>)"
    assert type(job["timeout-minutes"]) is int


# --- runner images of the Playwright jobs (#3198) ------------------------------------------

M15_WORKFLOW = Path(".github/workflows/m15-visual-evidence.yml")
M15_PIN = "    runs-on: ubuntu-24.04\n"


def test_mocked_lane_runs_on_the_floating_ubuntu_image() -> None:
    # The lockfile's Playwright supports ubuntu-latest (26.04); a re-pin would hide the next drift.
    assert _frontend_job("frontend-e2e")["runs-on"] == "ubuntu-latest"


def test_m15_replay_stays_pinned_to_24_04_with_the_evidence_sha_reason() -> None:
    text = M15_WORKFLOW.read_text(encoding="utf-8")
    assert yaml.safe_load(text)["jobs"]["m15-visual-evidence"]["runs-on"] == "ubuntu-24.04"

    # Comments are lost by yaml.safe_load: read the comment block directly above the pin.
    assert text.count(M15_PIN) == 1
    comment: list[str] = []
    for line in reversed(text[: text.index(M15_PIN)].splitlines()):
        if not line.lstrip().startswith("#"):
            break
        comment.append(line)
    assert "evidence_sha" in "\n".join(comment)


def test_mocked_lane_shard_total_comes_from_the_matrix_so_the_shards_cover_the_lane() -> None:
    # `--shard=k/N` is complete and disjoint only when N is the number of jobs
    # that run; `strategy.job-total` is that number, a literal could drift.
    (lane,) = [run for run in _runs(_frontend_job("frontend-e2e")) if E2E_LANE_SCRIPT in run]

    assert lane == (
        f"cd apps/frontend && pnpm run {E2E_LANE_SCRIPT} --shard=${{{{ matrix.shard }}}}/${{{{ strategy.job-total }}}}"
    )


def test_mocked_lane_shard_failure_fails_the_check_and_keeps_one_worker() -> None:
    job = _frontend_job("frontend-e2e")
    text = yaml.safe_dump(job)

    assert "continue-on-error" not in text
    assert "--retries" not in text
    # One worker per shard: more would change the conditions the specs run under.
    assert "PLAYWRIGHT_WORKERS" not in text
    assert "--workers" not in text
    assert not any("if" in step for step in job["steps"])


def test_mocked_lane_keeps_the_frontend_gate_and_frontend_build_no_longer_runs_it() -> None:
    e2e = _frontend_job("frontend-e2e")
    build = _frontend_job("frontend-build")

    for job in (e2e, build):
        assert job["needs"] == "changes"
        assert job["if"] == "needs.changes.outputs.frontend == 'true'"
    assert not any("playwright" in run or "test:e2e" in run for run in _runs(build))
    assert "strategy" not in build
    build_runs = "\n".join(_runs(build))
    for command in ("pnpm typecheck", "pnpm run check:types", "pnpm build && pnpm test", "pnpm check:bundle"):
        assert command in build_runs
    # The dev server command is `corepack pnpm dev`; the browser must be installed.
    e2e_runs = "\n".join(_runs(e2e))
    assert "corepack prepare pnpm@" in e2e_runs
    assert "playwright install --with-deps chromium" in e2e_runs


# --- ci.yml wiring: the path-scoped node:test lane over scripts/__tests__ (#2856) --------

NODE_TEST_JOB = "script-node-tests"
NODE_TEST_OUTPUT = "node_tests"
NODE_TEST_GLOB = "scripts/__tests__/*.test.mjs"


def _node_test_run() -> str:
    (run,) = [run for run in _runs(_frontend_job(NODE_TEST_JOB)) if run]
    return run


def test_node_test_lane_is_gated_on_its_own_changes_output() -> None:
    workflow = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    job = workflow["jobs"][NODE_TEST_JOB]

    assert job["needs"] == "changes"
    assert job["if"] == f"needs.changes.outputs.{NODE_TEST_OUTPUT} == 'true'"
    assert workflow["jobs"]["changes"]["outputs"][NODE_TEST_OUTPUT] == (
        f"${{{{ steps.filter.outputs.{NODE_TEST_OUTPUT} }}}}"
    )
    assert type(job["timeout-minutes"]) is int
    # scripts/ci/full_regression_watch.py takes every "Unit Tests…" job for a full-regression shard.
    assert not job["name"].startswith("Unit Tests")


def test_node_test_lane_filter_covers_the_scripts_their_tests_and_this_workflow() -> None:
    changes = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["changes"]
    (filter_step,) = [step for step in changes["steps"] if step.get("id") == "filter"]
    paths = yaml.safe_load(filter_step["with"]["filters"])[NODE_TEST_OUTPUT]

    # ci.yml itself: a workflow-only PR that rewires the lane must run it.
    assert {"scripts/**/*.mjs", "scripts/__tests__/**", ".github/workflows/ci.yml"} <= set(paths)


def test_node_test_lane_hands_node_shell_expanded_files_and_fails_on_zero_matches() -> None:
    lines = [line.strip() for line in _node_test_run().splitlines() if line.strip()]

    # The shell expands the glob, so node gets file paths. A bare directory fails
    # on Node 22+, a quoted glob (expanded by node) fails on Node 20.
    assert f"node --test {NODE_TEST_GLOB}" in lines
    assert [line for line in lines if line.startswith("node ")] == [f"node --test {NODE_TEST_GLOB}"]
    # Without failglob a zero-match glob reaches Node 22+ as a literal pattern:
    # "tests 0", exit 0.
    assert "shopt -s failglob" in lines
    assert lines.index("shopt -s failglob") < lines.index(f"node --test {NODE_TEST_GLOB}")


def test_node_test_lane_is_checkout_node_20_and_one_run_with_no_install() -> None:
    job = _frontend_job(NODE_TEST_JOB)
    checkout, setup_node, run_step = job["steps"]

    assert checkout == {"uses": "actions/checkout@v4"}
    assert setup_node == {"uses": "actions/setup-node@v4", "with": {"node-version": "20"}}
    # No `if:` / `continue-on-error` / `shell:` on the step: default `bash -e`.
    assert set(run_step) <= {"name", "run"}
    assert "continue-on-error" not in job
    for word in ("npm", "pnpm", "npx", "install", "corepack", "yarn"):
        assert word not in run_step["run"]


# --- ci.yml wiring: the path-scoped actionlint lane over .github/workflows (#2863) ------

WORKFLOW_LINT_JOB = "workflow-lint"
WORKFLOW_LINT_OUTPUT = "workflows"
WORKFLOW_LINT_GLOB = ".github/workflows/**"
WORKFLOW_LINT_IMAGE = "docker://rhysd/actionlint:1.7.7"
_WORKFLOW_LINT_FILTER_KEY = f"            {WORKFLOW_LINT_OUTPUT}:\n"
_WORKFLOW_LINT_FILTER_ENTRY = f"              - '{WORKFLOW_LINT_GLOB}'\n"
_WORKFLOW_LINT_OUTPUT_LINE = f"      {WORKFLOW_LINT_OUTPUT}: ${{{{ steps.filter.outputs.{WORKFLOW_LINT_OUTPUT} }}}}\n"


def _needs(job: dict[str, Any]) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else list(needs)


def _assert_workflow_lint_wiring(text: str) -> None:
    """Every lookup is asserted before it is indexed, so a mutation fails as an AssertionError."""
    jobs = yaml.safe_load(text)["jobs"]

    assert WORKFLOW_LINT_JOB in jobs
    job = jobs[WORKFLOW_LINT_JOB]
    assert job.get("needs") == "changes"
    assert job.get("if") == f"needs.changes.outputs.{WORKFLOW_LINT_OUTPUT} == 'true'"

    changes = jobs["changes"]
    assert changes["outputs"].get(WORKFLOW_LINT_OUTPUT) == (f"${{{{ steps.filter.outputs.{WORKFLOW_LINT_OUTPUT} }}}}")
    (filter_step,) = [step for step in changes["steps"] if step.get("id") == "filter"]
    filters = yaml.safe_load(filter_step["with"]["filters"])
    assert filters.get(WORKFLOW_LINT_OUTPUT) == [WORKFLOW_LINT_GLOB]

    # A lint lane nothing waits on: a skipped or red lint never skips another job.
    dependants = sorted(key for key, other in jobs.items() if WORKFLOW_LINT_JOB in _needs(other))
    assert dependants == []


def _wired_ci_text() -> str:
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    _assert_workflow_lint_wiring(text)  # the mutations below start from a wiring that holds
    return text


def _replace_once(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, old
    return text.replace(old, new)


def test_workflow_lint_lane_is_gated_on_its_own_filter_and_nothing_needs_it() -> None:
    _assert_workflow_lint_wiring(CI_WORKFLOW.read_text(encoding="utf-8"))


def test_workflow_lint_lane_runs_the_pinned_actionlint_image_after_checkout() -> None:
    job = _frontend_job(WORKFLOW_LINT_JOB)

    assert job["name"] == "Workflow Lint"
    # scripts/ci/full_regression_watch.py takes every "Unit Tests…" job for a full-regression shard.
    assert not job["name"].startswith("Unit Tests")
    assert job["runs-on"] == "ubuntu-latest"
    assert type(job["timeout-minutes"]) is int
    assert job["timeout-minutes"] == 5
    assert job["steps"] == [
        {"uses": "actions/checkout@v4"},
        {"uses": WORKFLOW_LINT_IMAGE, "with": {"args": "-color"}},
    ]
    assert "continue-on-error" not in job
    assert "permissions" not in job


def test_workflow_lint_wiring_fails_when_the_filter_entry_is_deleted() -> None:
    mutated = _replace_once(_wired_ci_text(), _WORKFLOW_LINT_FILTER_ENTRY, "")

    with pytest.raises(AssertionError):
        _assert_workflow_lint_wiring(mutated)


def test_workflow_lint_wiring_fails_when_the_filter_entry_moves_under_an_earlier_filter() -> None:
    text = _wired_ci_text()
    without_block = _replace_once(text, _WORKFLOW_LINT_FILTER_KEY + _WORKFLOW_LINT_FILTER_ENTRY, "")
    docs_entry = "            docs:\n              - 'docs/**'\n"
    mutated = _replace_once(without_block, docs_entry, docs_entry + _WORKFLOW_LINT_FILTER_ENTRY)

    # The glob is still in the file and still parses — only under the wrong filter.
    changes = yaml.safe_load(mutated)["jobs"]["changes"]
    (filter_step,) = [step for step in changes["steps"] if step.get("id") == "filter"]
    assert WORKFLOW_LINT_GLOB in yaml.safe_load(filter_step["with"]["filters"])["docs"]
    with pytest.raises(AssertionError):
        _assert_workflow_lint_wiring(mutated)


def test_workflow_lint_wiring_fails_when_the_changes_output_is_dropped() -> None:
    mutated = _replace_once(_wired_ci_text(), _WORKFLOW_LINT_OUTPUT_LINE, "")

    with pytest.raises(AssertionError):
        _assert_workflow_lint_wiring(mutated)


def test_workflow_lint_wiring_fails_when_another_job_needs_the_lane() -> None:
    gate = "    name: Markdown Lint\n    needs: changes\n"
    for needs in (f"[changes, {WORKFLOW_LINT_JOB}]", WORKFLOW_LINT_JOB):
        mutated = _replace_once(_wired_ci_text(), gate, f"    name: Markdown Lint\n    needs: {needs}\n")

        with pytest.raises(AssertionError):
            _assert_workflow_lint_wiring(mutated)


# --- ci.yml wiring: strict validation of every capability spec (#3480) ------------------

OPENSPEC_JOB = "openspec-validate"
OPENSPEC_OUTPUT = "openspec"
# The exact command the gate runs; the version is the CLI the repo validates with locally.
OPENSPEC_RUN = "npx --yes @fission-ai/openspec@1.13.2 validate --specs --strict --no-interactive"


def test_openspec_lane_is_gated_on_its_own_changes_output() -> None:
    workflow = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    job = workflow["jobs"][OPENSPEC_JOB]

    assert job["needs"] == "changes"
    assert job["if"] == f"needs.changes.outputs.{OPENSPEC_OUTPUT} == 'true'"
    assert workflow["jobs"]["changes"]["outputs"][OPENSPEC_OUTPUT] == (
        f"${{{{ steps.filter.outputs.{OPENSPEC_OUTPUT} }}}}"
    )
    assert type(job["timeout-minutes"]) is int
    # scripts/ci/full_regression_watch.py takes every "Unit Tests…" job for a full-regression shard.
    assert not job["name"].startswith("Unit Tests")


def test_openspec_lane_filter_covers_the_spec_tree_and_this_workflow() -> None:
    changes = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["changes"]
    (filter_step,) = [step for step in changes["steps"] if step.get("id") == "filter"]
    paths = yaml.safe_load(filter_step["with"]["filters"])[OPENSPEC_OUTPUT]

    # ci.yml itself: a workflow-only PR that rewires the lane must run it.
    assert {"openspec/**", ".github/workflows/ci.yml"} <= set(paths)


def test_openspec_lane_runs_the_pinned_cli_in_strict_mode_and_cannot_swallow_a_failure() -> None:
    job = _frontend_job(OPENSPEC_JOB)
    checkout, setup_node, run_step = job["steps"]

    assert checkout == {"uses": "actions/checkout@v4"}
    assert setup_node == {"uses": "actions/setup-node@v4", "with": {"node-version": "20"}}
    # Strict mode turns warnings (the archive placeholder Purpose) into a non-zero exit;
    # no `if:` / `continue-on-error` / `shell:` on the step, so that exit fails the job.
    assert run_step == {"run": OPENSPEC_RUN}
    assert "continue-on-error" not in job
