"""Static contract: the compute role's active entrypoints preserve the shared .venv of the compute hosts.

#1103 partition: the governed-surface guards (systemd units, the production-ops
runbook tree, failed-basin retry, the ci-test-routing node-27 lane, the QHH
surfaces, the generated instruction roots and the sibling bare-`uv` scan). The
substituted-python classifier and its mutation proofs live in
``tests/test_node22_entrypoint_invariant_python_scan.py``; the shared constants
and ``_read`` live in ``tests/node22_entrypoint_helpers.py``.
"""

from __future__ import annotations

import re
import shlex

from tests.node22_entrypoint_helpers import (
    NODE22_ACTIVE,
    NODE22_VENV_PY,
    NODE27_PY,
    _read,
)
from tests.production_ops_runbook import INDEX_PATH as PRODUCTION_OPS_INDEX
from tests.production_ops_runbook import combined_text as production_ops_text
from tests.production_ops_runbook import surfaces as production_ops_surfaces

# --- 1. systemd units use exact interpreters, no bare uv ExecStart ----------


def test_retention_unit_uses_exact_interpreter_and_absolute_script() -> None:
    unit = _read("infra/systemd/nhms-scheduler-evidence-retention.service")
    execstart = [
        line.strip() for line in unit.splitlines() if line.strip().startswith("ExecStart=")
    ]
    # Exactly one complete ExecStart; extra or partial directives fail.
    expected = (
        f"ExecStart={NODE22_VENV_PY} "
        f"{NODE22_ACTIVE}/scripts/node22_scheduler_evidence_retention.py"
    )
    assert execstart == [expected], (
        f"retention ExecStart must be exactly the exact directive; got: {execstart}"
    )


def test_scheduler_journal_retention_units_pin_the_active_runtime_and_schedule() -> None:
    service = _read("infra/systemd/nhms-scheduler-journal-retention.service")
    timer = _read("infra/systemd/nhms-scheduler-journal-retention.timer")
    fields = (
        "Type=oneshot", f"WorkingDirectory={NODE22_ACTIVE}",
        f"EnvironmentFile={NODE22_ACTIVE}/infra/env/compute.scheduler-dbfree.env",
        f"ExecStart={NODE22_VENV_PY} {NODE22_ACTIVE}/scripts/node22_scheduler_journal_retention.py",
        "TimeoutStartSec=1800", "OnCalendar=*-*-* 04:45:00 UTC",
        "RandomizedDelaySec=15m", "Persistent=true",
        "Unit=nhms-scheduler-journal-retention.service", "WantedBy=default.target",
    )
    joined = f"{service}\n{timer}"
    assert all(field in joined and field not in joined.replace(field, "", 1) for field in fields)
    assert service.count("ExecStart=") == 1 and "uv" not in service.lower()
    assert re.search(r"(?<![./])python3?(?:\s|$)", service) is None
    assert "uv" in service.replace("Type=oneshot", "ExecStart=uv run python").lower()
    assert re.search(r"(?<![./])python3?(?:\s|$)", service.replace(NODE22_VENV_PY, "python3"))


def test_state_index_capacity_watch_units_pin_the_module_entrypoint_and_schedule() -> None:
    # #2653: `-m` form, not a script path -- `scripts/` is not a package on the
    # editable-install path, so only WorkingDirectory-on-sys.path imports
    # `scripts.scheduler_state_index_repair`. No enforce anywhere in the unit.
    service = _read("infra/systemd/nhms-scheduler-state-index-capacity.service")
    timer = _read("infra/systemd/nhms-scheduler-state-index-capacity.timer")
    execstart = [line.strip() for line in service.splitlines() if line.strip().startswith("ExecStart=")]
    assert execstart == [f"ExecStart={NODE22_VENV_PY} -m scripts.node22_state_index_capacity_watch"]
    fields = (
        "Type=oneshot", f"WorkingDirectory={NODE22_ACTIVE}",
        f"EnvironmentFile={NODE22_ACTIVE}/infra/env/compute.scheduler-dbfree.env",
        "Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin",
        "Environment=NHMS_STATE_INDEX_CAPACITY_WATCH_RECEIPT_ROOT="
        "/scratch/frd_muziyao/nhms-prod/workspace/state-index-repair/capacity-watch",
        "TimeoutStartSec=900", "OnCalendar=*-*-* 05:30:00 UTC",
        "RandomizedDelaySec=15m", "Persistent=true",
        "Unit=nhms-scheduler-state-index-capacity.service", "WantedBy=default.target",
    )
    joined = f"{service}\n{timer}"
    assert all(field in joined and field not in joined.replace(field, "", 1) for field in fields)
    assert service.count("EnvironmentFile=") == 1 and "enforce" not in joined.lower()
    assert "uv" not in service.lower() and re.search(r"(?<![./])python3?(?:\s|$)", service) is None


def test_state_index_auto_prune_units_pin_the_module_entrypoint_and_schedule() -> None:
    # #3121: same `-m` module form as the watch. The unit additionally names the
    # repair archive/receipt roots (enforce writes both) and the SIGTERM /
    # timeout budget that lets the module restore the timers it stopped.
    service = _read("infra/systemd/nhms-scheduler-state-index-prune.service")
    timer = _read("infra/systemd/nhms-scheduler-state-index-prune.timer")
    execstart = [line.strip() for line in service.splitlines() if line.strip().startswith("ExecStart=")]
    assert execstart == [f"ExecStart={NODE22_VENV_PY} -m scripts.node22_state_index_auto_prune"]
    receipts = "/scratch/frd_muziyao/nhms-prod/workspace/state-index-repair"
    fields = (
        "Type=oneshot", f"WorkingDirectory={NODE22_ACTIVE}",
        f"EnvironmentFile={NODE22_ACTIVE}/infra/env/compute.scheduler-dbfree.env",
        "Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin",
        f"Environment=NHMS_STATE_INDEX_AUTO_PRUNE_RECEIPT_ROOT={receipts}/auto-prune",
        f"Environment=NHMS_SCHEDULER_STATE_INDEX_REPAIR_ARCHIVE_ROOT={receipts}/archives",
        f"Environment=NHMS_SCHEDULER_STATE_INDEX_REPAIR_RECEIPT_ROOT={receipts}/receipts",
        "TimeoutStartSec=21600", "TimeoutStopSec=300", "KillSignal=SIGTERM",
        "OnCalendar=*-*-* 06:30:00 UTC", "RandomizedDelaySec=15m", "Persistent=true",
        "Unit=nhms-scheduler-state-index-prune.service", "WantedBy=default.target",
    )
    joined = f"{service}\n{timer}"
    assert all(field in joined and field not in joined.replace(field, "", 1) for field in fields)
    assert service.count("EnvironmentFile=") == 1
    assert "uv" not in service.lower() and re.search(r"(?<![./])python3?(?:\s|$)", service) is None


def test_slurm_gateway_unit_uses_exact_interpreter() -> None:
    unit = _read("infra/systemd/nhms-slurm-gateway.service")
    execstart = [line.strip() for line in unit.splitlines() if line.strip().startswith("ExecStart=")]
    assert execstart, "gateway unit must declare ExecStart"
    # The compute role's key entry: exact shared-venv interpreter, never a
    # template path or bare uv.
    assert (
        execstart[0] == "ExecStart=/opt/SHUD-NWM/.venv/bin/python -m services.slurm_gateway"
    ), f"gateway ExecStart must be the exact shared-venv interpreter: {execstart[0]}"
    for line in execstart:
        assert "uv run" not in line
        assert "uv sync" not in line


# --- 2. current-production-ops: the compute role's active commands use exact venv ---


def _command_lines(text: str) -> list[tuple[int, str]]:
    """Return lines that look like an executable command, excluding prose."""
    out = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if "uv run" not in line and "uv sync" not in line:
            continue
        # Prose merely naming the prohibition ("禁止 `uv run`") is not a command.
        if "禁止" in line or "不要" in line or "不是" in line or "不得" in line:
            continue
        if line.strip().startswith((">", "#", "-", "*")):
            continue
        out.append((lineno, line))
    return out


def test_current_production_ops_node22_active_uses_exact_venv() -> None:
    # #1103 moved the commands out of `current-production-ops.md` into the
    # `production-ops/` sub-runbooks; the index page carries none. A reader
    # left on the index alone would find nothing to classify and report
    # `remaining == []` vacuously, so scan every surface and pin that the scan
    # actually reached commands before trusting an empty report.
    commands = [
        (relative, lineno, line)
        for relative in production_ops_surfaces()
        for lineno, line in _command_lines(_read(relative))
    ]
    assert commands, "no `uv run` / `uv sync` command on any production-ops surface"
    # node-27 commands and the disposable rollback-worktree sync stay unchanged.
    remaining = [
        (relative, lineno, line)
        for relative, lineno, line in commands
        if not (
            NODE27_PY in line
            or "nwm@210.77.77.27" in line
            or "node-27" in line
            or "/home/nwm/" in line
            or ("ROLLBACK_CHECKOUT" in line and "uv sync" in line)
        )
    ]
    # Every active executable command of the compute role now uses the exact venv.
    assert remaining == [], f"active bare uv of the compute role in production-ops: {remaining}"
    text = production_ops_text()
    # node-27 exact-venv commands and the rollback worktree sync stay preserved.
    assert NODE27_PY in text
    assert '(cd "$ROLLBACK_CHECKOUT" && uv sync --all-extras --dev)' in text
    # #1944 §8.11: the scanner above only inspects lines containing `uv run` /
    # `uv sync`, so a command of the compute role written with a bare interpreter would pass
    # it by being invisible.  Positive pin, same shape as the failed-basin
    # check: the census command must exist and must carry the exact venv.
    assert f"{NODE22_VENV_PY} -m services.orchestrator.cli census-job-id-scope" in text


def test_merged_registry_publish_commands_run_the_in_repo_interpreter_from_the_active_checkout() -> None:
    # #2738: the `uv` scanner above never sees these lines, and the relative
    # `.venv/bin/python` is the active interpreter only after the `cd` on the
    # same line. Every command naming the publish tool must have exactly that
    # shape, and the three runbooks that used to carry a prose recipe must
    # each carry the dry-run and the apply.
    module = "scripts.node22_publish_merged_scheduler_registry"
    prefix = f"cd {NODE22_ACTIVE} && .venv/bin/python -m {module} "
    for relative in ("recalibration-and-archive.md", "service-bringup.md", "operating-scope.md"):
        commands = [line for line in _read(f"docs/runbooks/production-ops/{relative}").splitlines() if module in line]
        assert len(commands) == 2, f"{relative}: expected a dry-run and an apply command, got {commands}"
        assert all(line.startswith(prefix) for line in commands), f"{relative}: {commands}"
        assert [line.endswith(" --apply") for line in commands] == [False, True], f"{relative}: {commands}"


def test_model_succession_commands_run_the_in_repo_interpreter_from_the_active_checkout() -> None:
    # #2739: same shape as the publish tool's guard above. The command that stops and starts the
    # production scheduler timer appears on exactly two lines of the 5.7.1 runbook -- the dry-run, and the
    # apply, which is detached -- both from the active checkout with the in-repo interpreter; the two
    # runbooks that only point to it carry no command line of it.
    module = "scripts.node22_model_succession"
    invocation = f'.venv/bin/python -m {module} "${{SUCCESSION_ARGS[@]}}"'
    text = _read("docs/runbooks/production-ops/recalibration-and-archive.md")
    commands = [line for line in text.splitlines() if module in line]
    assert commands == [
        f"cd {NODE22_ACTIVE} && {invocation}",
        f'cd {NODE22_ACTIVE} && {{ setsid nohup {invocation} --apply > "$LOG" 2>&1 < /dev/null & }}',
    ], commands
    for relative in ("service-bringup.md", "gateway-and-services.md"):
        pointer = _read(f"docs/runbooks/production-ops/{relative}")
        assert module not in pointer, f"{relative}: a pointer names the script by path, not a command line"
        assert "scripts/node22_model_succession.py" in pointer, relative


# --- 3. failed-basin demotion and placeholder repair use exact venv ---------


def test_failed_basin_demotion_uses_exact_venv() -> None:
    text = _read("docs/runbooks/failed-basin-retry.md")
    # Generic/local validation (fake-slurm, pytest) is not bound to the compute hosts; the
    # demotion and recovery commands use the exact interpreter.
    for lineno, line in _command_lines(text):
        if "fake-slurm" in line or "pytest -q" in line:
            continue  # generic validation, not an active command of the compute role
        if "/scratch/frd_muziyao/NWM/.venv/bin/python" in line:
            continue
        assert False, f"bare uv command in failed-basin-retry: {lineno}: {line.strip()}"
    assert f"{NODE22_VENV_PY} -m services.orchestrator.cli" in text


def test_placeholder_repair_usage_uses_exact_venv() -> None:
    text = _read("scripts/ops/node22_repair_placeholder_hydro_uris.py")
    assert "uv run python scripts/ops/node22_repair_placeholder_hydro_uris.py" not in text
    assert NODE22_VENV_PY in text


# --- 4. ci-test-routing node-27 oracle + conftest pointer --------------------


def _node27_bash_fence(text: str) -> list[str]:
    """Return the fenced bash block running the e2e/grib lane on node-27."""
    blocks = re.findall(r"```bash\n(.*?)```", text, re.DOTALL)
    for block in blocks:
        if "nwm@210.77.77.27" in block and "uv run --no-sync pytest" in block:
            return block.splitlines()
    raise AssertionError("node-27 bash fence (ssh + uv run --no-sync pytest) not found")


def test_ci_test_routing_uses_node27_oracle() -> None:
    text = _read("docs/runbooks/ci-test-routing.md")
    # node-27 oracle runs `uv run --no-sync` (active venv is already 3.11);
    # the shared checkout of the compute hosts must not be the execution site. The 3.11
    # guard must be executable, not a comment-only `python -V`.
    assert "node-27" in text
    assert "uv run --no-sync" in text
    assert "uv run --no-sync python -c" in text
    assert "sys.version_info[:2] == (3, 11)" in text
    assert "sys.version" in text
    assert "uv run --no-sync pytest" in text
    assert "uv sync" not in text
    assert "cd /scratch/frd_muziyao/NWM" not in text
    assert "/home/nwm/NWM/.venv/bin/python" not in text
    assert "tee artifacts/ci-routing/e2e-grib" in text


# --- 4c. node-27 governed-lane status-swallowing classifier ------------------


def _fence_logical(fence_lines: list[str]) -> list[str]:
    """Rebuild backslash continuations in the fence into complete commands."""
    out: list[str] = []
    buf: list[str] = []
    for line in fence_lines:
        buf.append(line.rstrip().rstrip("\\").rstrip())
        if line.rstrip().endswith("\\"):
            continue
        out.append(" ".join(part.strip() for part in buf))
        buf = []
    return out + ([" ".join(part.strip() for part in buf)] if buf else [])


def _fence_tokens(command: str) -> list[str]:
    """shlex(posix=False, punctuation_chars=";&|"): unquoted ; & | operators."""
    lexer = shlex.shlex(command, posix=False, punctuation_chars=";&|")
    lexer.whitespace_split = False
    lexer.commenters = "#"
    lexer.wordchars += "+"  # keep `set +e`/`+o` flags glued like Bash
    return [tok for tok in lexer if tok is not None]


# ``set +euo`` / ``set +o errexit`` disable fail-fast; the lane has no ``||``.
_SET_DISABLE_RE = re.compile(r"\+[euo]+")
_SET_DISABLE_OPTS = frozenset({"errexit", "nounset", "pipefail"})
_SEPARATORS = (";", "&&", "|", "&", ">", "<", ">>", ";;", "||")


def _segments(tokens: list[str]) -> list[list[str]]:
    """Split token runs into command segments at separator operator tokens."""
    segments: list[list[str]] = []
    seg: list[str] = []
    for tok in tokens:
        if tok in _SEPARATORS:
            if seg:
                segments.append(seg)
                seg = []
            continue
        seg.append(tok)
    return segments + ([seg] if seg else [])


def _node27_lane_swallow_violations(fence_lines: list[str]) -> list[tuple[str, str]]:
    """Lane-wide status swallow scan: unquoted ``||`` and ``set`` fail-fast disables."""
    violations: list[tuple[str, str]] = []
    for command in _fence_logical(fence_lines):
        tokens = _fence_tokens(command)
        if not tokens:
            continue
        # The lexer emits a bare ``||`` only for unquoted, unescaped chars.
        if "||" in tokens:
            violations.append((command, "|| swallows failure"))
        for seg in _segments(tokens):
            if len(seg) < 2 or seg[0] != "set":
                continue
            for j, tok in enumerate(seg[1:], 1):
                # `+e`/`+u`/`+euo` disable fail-fast; lone `+o` only names one.
                if _SET_DISABLE_RE.fullmatch(tok) and tok != "+o":
                    violations.append((command, f"fail-fast disabled by set {tok}"))
                elif tok == "+o" and j + 1 < len(seg) and seg[j + 1] in _SET_DISABLE_OPTS:
                    violations.append((command, f"fail-fast disabled by set +o {seg[j + 1]}"))
    return violations


def test_ci_routing_fence_failfast_ordering() -> None:
    """Fail-fast, ordered lane: ssh < set -euo pipefail < cd < guard < pytest."""
    lines = _node27_bash_fence(_read("docs/runbooks/ci-test-routing.md"))

    def idx(pred: object, what: str) -> int:
        for i, line in enumerate(lines):
            if pred(line):  # type: ignore[operator]
                return i
        raise AssertionError(f"node-27 bash fence is missing: {what}")

    i_ssh = idx(lambda ln: "ssh -p 32099 nwm@210.77.77.27" in ln, "interactive ssh")
    i_set = idx(lambda ln: ln.strip() == "set -euo pipefail", "set -euo pipefail")
    i_cd = idx(lambda ln: ln.strip().startswith("cd /home/nwm/NWM"), "cd /home/nwm/NWM")
    i_pull = idx(lambda ln: "git pull --ff-only" in ln, "git pull --ff-only")
    i_guard = idx(
        lambda ln: "uv run --no-sync python -c" in ln and "(3, 11)" in ln, "3.11 guard"
    )
    i_pytest = idx(lambda ln: "uv run --no-sync pytest" in ln, "uv run --no-sync pytest")

    # set -euo pipefail runs in the remote shell: after ssh, before cd/pull, guard, pytest.
    assert i_ssh < i_set, "set -euo pipefail must come after the ssh line (remote shell)"
    assert i_set < i_cd < i_pull, "set -euo pipefail must precede cd / git pull"
    assert i_set < i_guard < i_pytest, "set -euo pipefail then 3.11 guard must precede pytest"

    # pytest still pipes into the tee receipt (the `\` joins one logical command).
    commands = _fence_logical(lines)
    pytest_logical = next(cmd for cmd in commands if "uv run --no-sync pytest" in cmd)
    assert "tee artifacts/ci-routing/e2e-grib" in pytest_logical, "pytest must still be piped to tee"

    # The whole lane must stay synchronization-free.
    assert "uv sync" not in "\n".join(lines)

    # Status-swallowing is a lane-wide property: a `|| true` on the guard or
    # pytest/tee, or a fail-fast disable, would let a failed lane exit 0.
    violations = _node27_lane_swallow_violations(lines)
    assert violations == [], f"node-27 governed lane swallows status: {violations}"


def test_ci_routing_lane_rejects_status_swallowing_mutations() -> None:
    """Mutations must be red; authoritative, quoted, and benign controls green."""
    lines = _node27_bash_fence(_read("docs/runbooks/ci-test-routing.md"))
    fence = "\n".join(lines)
    assert _node27_lane_swallow_violations(lines) == [], "authoritative fence must be green"

    guard = 'uv run --no-sync python -c "import sys; assert sys.version_info[:2] == (3, 11), sys.version"'
    tee = "| tee artifacts/ci-routing/e2e-grib-$(date +%F).log"
    set_failfast = "set -euo pipefail"
    # (anchor, append, expected reason substring; the splice text must be
    # flagged). Every ``||`` shape and every fail-fast disable goes red.
    mutations = [
        (tee, "||true", "|| swallows failure"), (tee, "|| true", "|| swallows failure"),
        (tee, "||:", "|| swallows failure"), (guard, "||true", "|| swallows failure"),
        (guard, " || true", "|| swallows failure"), (tee, " || true", "|| swallows failure"),
        (tee, " || echo receipt", "|| swallows failure"), (tee, " || exit 0", "|| swallows failure"),
        (set_failfast, "\nset +e", "fail-fast disabled by set +e"),
        (set_failfast, "\nset +o pipefail", "set +o pipefail"),
        (set_failfast, "\nset +euo pipefail", "set +euo"),
        (set_failfast, "\nset +eu", "set +eu"),
        (set_failfast, " +e", "set +e"), (set_failfast, " +o pipefail", "set +o pipefail"),
        (set_failfast, "\nset -euo pipefail +e", "set +e"),
        (set_failfast, "\nset -euo pipefail +u", "set +u"),
        (set_failfast, "\nset -euo pipefail +o pipefail", "set +o pipefail"),
        (set_failfast, "\nset -euo pipefail +o errexit", "set +o errexit"),
        (set_failfast, "\nset +e\n" + tee + " || true", "|| swallows failure"),
    ]
    for anchor, append, expected_reason in mutations:
        assert anchor in fence, f"anchor not found: {anchor!r}"
        flagged = _node27_lane_swallow_violations(
            fence.replace(anchor, anchor + append, 1).splitlines()
        )
        splice = append.strip().splitlines()[0]
        assert flagged and any(expected_reason in r for _, r in flagged) and any(
            splice in cmd for cmd, _ in flagged
        ), f"{append!r}: expected red ({expected_reason!r}, {splice!r}), got {flagged}"

    # Green controls: quoted/escaped literals are not operators, comments are
    # stripped, lone ``set +o`` disables nothing, ``set -euo pipefail`` is the
    # lane's own fail-fast set.
    for cmd in ("echo 'a||b'", 'echo "a||b"', r"echo a\|\|b", "true # || true",
                "set +o", "set -euo pipefail", "set -eu"):
        assert _node27_lane_swallow_violations([cmd]) == [], f"green control flagged: {cmd}"


def test_glued_operator_tokens_isolated() -> None:
    """``||`` glued to a word is an operator token, never absorbed."""
    for cmd in ("cmd >/tmp/log||true", "cmd >/tmp/log|| true", "cmd >/tmp/log||:",
                'python -c "print(1)"||true'):
        tokens = _fence_tokens(cmd)
        assert "||" in tokens and not any(t != "||" and "||" in t for t in tokens), (
            f"{cmd}: glued || not isolated: {tokens!r}"
        )
    # Separator-glued set disables land in a scanned segment and go red.
    for cmd in ("cmd; set +e", "cmd && set +e", "cmd | set +e", "cmd & set +e",
                "cmd;; set +e", "cmd; set +o pipefail", "cmd; set -euo pipefail +e",
                "cmd && set -euo pipefail +o pipefail"):
        assert _node27_lane_swallow_violations([cmd]), f"{cmd}: separator set disable must be red"


def test_conftest_skip_guidance_points_to_runbook() -> None:
    text = _read("tests/conftest.py")
    # Skip guidance points at the runbook authority only, no bare-command
    # duplicate; the generic NHMS_RUN_INTEGRATION opt-in hint stays.
    assert "uv run pytest -m" not in text
    assert "ci-test-routing.md" in text
    assert "node-27" in text
    assert "node-22" not in text


# --- 5. QHH README Production Replacement exact interpreter -----------------


def test_qhh_readme_production_replacement_uses_exact_interpreter() -> None:
    """QHH Production Replacement must use the exact interpreter, never bare uv."""
    text = _read("scripts/diagnostic/qhh/README.md")
    # Bounded section: the Production Replacement heading to the next heading.
    match = re.search(
        r"^## Production Replacement\n(.*?)(?=^## )",
        text,
        re.MULTILINE | re.DOTALL,
    )
    assert match, "QHH README Production Replacement section missing"
    fence = re.search(r"```bash\n(.*?)```", match.group(1), re.DOTALL)
    assert fence, "Production Replacement code fence missing"
    lines = [ln.strip() for ln in fence.group(1).splitlines() if ln.strip()]
    prefix = f"{NODE22_VENV_PY} -m services.orchestrator.cli plan-production "
    assert len(lines) == 3, f"expected 3 plan-production lines, got: {lines}"
    for line in lines:
        assert line.startswith(prefix), f"Production Replacement line must use exact interpreter: {line}"
        assert "uv run" not in line, f"bare uv run in Production Replacement: {line}"
    # All three modes present with their arguments preserved.
    joined = "\n".join(lines)
    assert "--dry-run --source gfs --source IFS --workspace-root" in joined
    assert "--submit --source gfs --source IFS --workspace-root" in joined
    assert "--continuous --submit --max-passes" in joined


# --- 6. instructions source + generated roots byte-exact ---------------------


def _composition(header_lines: list[str], tail: str | None = None) -> str:
    header = "".join(header_lines)
    shared = _read("instructions/agents/shared.md")
    if tail is None:
        return header + shared
    return header + shared + tail + _read("instructions/agents/codex.md")


def test_generated_roots_byte_exact() -> None:
    hdr_c = [
        "<!--\n",
        "Generated from instructions/agents/shared.md and instructions/agents/claude.md\n",
        "by the project-instruction-bootstrap skill. Edit those sources, then re-run the skill.\n",
        "Do not hand-edit this file.\n",
        "-->\n\n",
    ]
    hdr_a = [
        "<!--\n",
        "Generated from instructions/agents/shared.md and instructions/agents/codex.md\n",
        "by the project-instruction-bootstrap skill. Edit those sources, then re-run the skill.\n",
        "Do not hand-edit this file.\n",
        "-->\n\n",
    ]
    assert _read("CLAUDE.md") == _composition(hdr_c)
    assert _read("AGENTS.md") == _composition(hdr_a, tail="\n")


def _single_contract_line(text: str, relative: str, anchor: str, label: str) -> str:
    hits = [ln for ln in text.splitlines() if anchor in ln]
    assert len(hits) == 1, f"{relative}: expected one {label} line (anchor {anchor!r}), found {len(hits)}"
    return hits[0]


def test_instruction_roots_contain_command_contract() -> None:
    # #3345: the compute role moved to w3 / w2 on 2026-11-23. Their shared
    # `.venv` (the repository's 3.11 pin) is reached over NFS by Slurm jobs on
    # both hosts and by the scheduler timers, so routine syncing stays
    # forbidden; the one sync window is a deploy that changes `uv.lock`. The
    # 3.12.7 environment of #1831 survives only on the retired node-22 host.
    for relative in ("instructions/agents/shared.md", "CLAUDE.md", "AGENTS.md"):
        text = _read(relative)
        compute = _single_contract_line(text, relative, "**计算节点（w3 / w2）例外**", "compute-role")
        for term in ("w3", "w2", "uv sync", "uv run --no-sync", "--active", "系统 Python", "禁止"):
            assert term in compute, f"{relative}: compute-role line missing '{term}'"
        # The compute role is not on 3.12.7; the #1831 "stays for good" rule
        # must not be re-attached to it.
        for stale in ("长期保持", "3.12.7"):
            assert stale not in compute, f"{relative}: compute-role line carries retired-host wording '{stale}'"

        deploy = _single_contract_line(text, relative, "`uv.lock`", "uv.lock deploy-window")
        for term in (
            "uv sync",
            "`nhms-compute-scheduler.timer` 已停",
            "没有在跑的 pass",
            "Slurm 队列里没有 NWM 作业",
        ):
            assert term in deploy, f"{relative}: deploy-window line missing '{term}'"

        retired = _single_contract_line(text, relative, "3.12.7", "retired-host")
        for term in ("node-22", "3.12.7", "#1831", "不要", "`uv`"):
            assert term in retired, f"{relative}: retired-host line missing '{term}'"

        for line in (compute, deploy, retired):
            # A pending maintenance-window switch must not come back either.
            for stale in ("维护窗口", "切换仅在", "窗口前", "断言 `uv run python -V` 为 3.11.x"):
                assert stale not in line, f"{relative}: stale pending-switch wording '{stale}'"
            assert "openspec/changes/" not in line, f"{relative}: active-change link"
        assert "node-22 例外" not in text, f"{relative}: the retired node-22 3.12.7 exception block is back"


# --- 7. sibling-surface scan: any newly introduced bare uv on governed files -


def test_sibling_scan_no_new_bare_uv_on_governed_node22_surfaces() -> None:
    governed = [
        "infra/systemd/nhms-scheduler-evidence-retention.service",
        "infra/systemd/nhms-scheduler-journal-retention.service",
        "infra/systemd/nhms-scheduler-journal-retention.timer",
        "infra/systemd/nhms-scheduler-state-index-capacity.service",
        "infra/systemd/nhms-scheduler-state-index-capacity.timer",
        "infra/systemd/nhms-scheduler-state-index-prune.service",
        "infra/systemd/nhms-scheduler-state-index-prune.timer",
        "infra/systemd/nhms-slurm-gateway.service",
        # #1103: the index page plus every `production-ops/` sub-runbook, so a
        # bare `uv` added to a sub-runbook still reddens this scan.
        *production_ops_surfaces(),
        "docs/runbooks/failed-basin-retry.md",
        "docs/runbooks/ci-test-routing.md",
        "scripts/ops/node22_repair_placeholder_hydro_uris.py",
        "tests/conftest.py",
        "instructions/agents/shared.md",
        "CLAUDE.md",
        "AGENTS.md",
    ]
    bad = []
    for relative in governed:
        text = _read(relative)
        for lineno, line in enumerate(text.splitlines(), 1):
            if "uv run" not in line and "uv sync" not in line:
                continue
            if "uv run --no-sync" in line:
                continue  # observation-only, explicitly allowed
            if "uv run --python" in line:
                continue  # explicit cross-version, not an active command of the compute role
            if NODE27_PY in line or "node-27" in line or "nwm@210.77.77.27" in line or "/home/nwm/" in line:
                continue
            if "ROLLBACK_CHECKOUT" in line:
                continue  # isolated disposable worktree, intentionally synced
            # Prose naming the prohibition is not an executable command.
            if "禁止" in line or "不要" in line or "不是" in line or "不得" in line or "不会" in line:
                continue
            if line.strip().startswith((">", "#", "-", "*")):
                continue
            # Root-instruction "关键命令" summary lines are generic guidance,
            # not active operations of the compute role.
            if (
                relative in ("instructions/agents/shared.md", "CLAUDE.md", "AGENTS.md")
                and line.startswith("- 关键命令")
            ):
                continue
            # conftest NHMS_RUN_INTEGRATION opt-in and failed-basin generic
            # validation examples are local guidance, not active commands of the compute role.
            if relative == "tests/conftest.py" and "NHMS_RUN_INTEGRATION" in line:
                continue
            if relative == "docs/runbooks/failed-basin-retry.md" and (
                "fake-slurm" in line or "pytest -q" in line
            ):
                continue
            bad.append(f"{relative}:{lineno}: {line.strip()}")
    assert bad == [], "new bare uv on governed surfaces of the compute role:\n" + "\n".join(bad)


# --- 8. explicit non-findings stay classified (not asserted as violations) ---

def test_historical_and_generic_surfaces_not_overreached() -> None:
    # Historical/generic surfaces may still contain bare uv; this scan does not.
    historical = _read("docs/runbooks/forcing-copyback-backfill.md")
    assert "historical" in historical or "归档" in historical


# --- 9. retired compute host: no command to it; the index states the hosts --


# #3414: the retired node-22 host left NWM compute on 2026-11-23 and is a
# rollback archive only. The address itself stays legal in prose (the index
# page names it); what may not occur is a command addressed to it. Digits and
# dots cannot extend the match, so `210.77.77.227` / `1210.77.77.22` are other
# hosts, while a sentence-ending full stop does not hide a hit.
_RETIRED_HOST_ADDR = r"(?<![\d.])210\.77\.77\.22(?!\d|\.\d)"
_RETIRED_HOST_RE = re.compile(_RETIRED_HOST_ADDR)
# ASCII boundaries: Python counts CJK characters as `\w`, so `\bssh\b` would
# miss `经ssh登录`.
_REMOTE_COMMAND_RE = re.compile(r"(?<![A-Za-z0-9_])(?:ssh|scp|rsync|sftp)(?![A-Za-z0-9_])")
# `@` directly before the address: any user name, `${USER}` included.
_RETIRED_HOST_LOGIN_RE = re.compile("@" + _RETIRED_HOST_ADDR)
_NODE27_SSH = "ssh -p 32099 nwm@210.77.77.27"


def _logical_lines(text: str) -> list[tuple[int, str]]:
    """Every line of a surface, a ``\\`` continuation joined into one command.

    Fenced or not: a command can sit outside a fence, so prose is classified
    too, line by line. Each logical line carries the number of its first line.
    """
    lines = text.splitlines()
    starts = [n for n in range(1, len(lines) + 1) if n == 1 or not lines[n - 2].rstrip().endswith("\\")]
    # strict: the continuation join and its line numbers must agree.
    return list(zip(starts, _fence_logical(lines), strict=True))


def _is_retired_host_command(line: str) -> bool:
    """A line that addresses the retired host with a remote command or a login."""
    if not _RETIRED_HOST_RE.search(line):
        return False
    return bool(_REMOTE_COMMAND_RE.search(line) or _RETIRED_HOST_LOGIN_RE.search(line))


def test_retired_host_command_classifier_reads_the_literal_examples() -> None:
    bad = (
        "ssh -p 32099 frd_muziyao@210.77.77.22",
        "ssh -p 32099 frd_muziyao@210.77.77.22 \\",
        "  'squeue' # on 210.77.77.22 via ssh",
        "rsync -a x someone@210.77.77.22:/y",
        "scp ${USER}@210.77.77.22:/x .",
        "sftp 210.77.77.22",
        "经ssh登录 210.77.77.22",
        "ssh 210.77.77.22.",
        # A login with no command word: the `@` rule alone must catch it.
        "git clone frd_muziyao@210.77.77.22:/repo",
    )
    good = (
        "原 node-22 主机 `210.77.77.22` 已退出 NWM 计算",
        _NODE27_SSH,
        "210.77.77.227",
        "1210.77.77.22",
        "ssh -p 32099 nwm@210.77.77.227",
        "ssh 1210.77.77.22",
        "ssh 210.77.77.22.5",
        "sshd 配置留在 210.77.77.22",
    )
    assert [line for line in bad if not _is_retired_host_command(line)] == []
    assert [line for line in good if _is_retired_host_command(line)] == []
    # A command continued with `\` is one command, reported by its first line.
    assert _logical_lines("x\nssh -p 32099 \\\n  210.77.77.22 'squeue'\ny\n") == [
        (1, "x"), (2, "ssh -p 32099 210.77.77.22 'squeue'"), (4, "y"),
    ]


def test_production_ops_pages_hold_no_command_to_the_retired_host() -> None:
    scanned = [
        (relative, lineno, line)
        for relative in production_ops_surfaces()
        for lineno, line in _logical_lines(_read(relative))
    ]
    # Vacuity guards, from what the scan actually read: a scan that reads
    # nothing, or a classifier that matches nothing, cannot pass silently.
    assert len({relative for relative, _, _ in scanned}) > 1, "the scan read at most one surface"
    assert any(_NODE27_SSH in line for _, _, line in scanned), f"no `{_NODE27_SSH}` on any surface"
    bad = [f"{relative}:{lineno}: {line}" for relative, lineno, line in scanned if _is_retired_host_command(line)]
    assert bad == [], "command addressed to the retired host 210.77.77.22:\n" + "\n".join(bad)


def _paragraphs_outside_blockquotes(text: str) -> list[str]:
    """Paragraphs (consecutive non-blank lines, joined) of the page's body.

    Blockquote lines and fenced blocks are dropped as breaks, so the text on
    either side of them never fuses into one paragraph.
    """
    paragraphs: list[str] = []
    current: list[str] = []
    in_fence = False
    for line in [*text.splitlines(), ""]:
        stripped = line.strip()
        fence = stripped.startswith(("```", "~~~"))
        in_fence = in_fence != fence
        if fence or in_fence or not stripped or stripped.startswith(">"):
            if current:
                paragraphs.append("".join(current))
            current = []
            continue
        current.append(stripped)
    return paragraphs


def _names_the_compute_hosts(paragraph: str) -> bool:
    # With backticks: the file name `w2-w3-compute-topology.md` does not count.
    return "计算角色" in paragraph and "`w3`" in paragraph and "`w2`" in paragraph


def _names_the_retired_host(paragraph: str) -> bool:
    return bool(_RETIRED_HOST_RE.search(paragraph) and re.search(r"rollback\s*archive", paragraph))


def _says_no_command_runs_on_the_retired_host(paragraph: str) -> bool:
    return re.search(_RETIRED_HOST_ADDR + r".*不得.*执行", paragraph) is not None


def _links_the_compute_topology(paragraph: str) -> bool:
    return re.search(r"\]\(w2-w3-compute-topology\.md[)#]", paragraph) is not None


def test_index_page_states_the_compute_hosts_outside_a_blockquote() -> None:
    paragraphs = _paragraphs_outside_blockquotes(_read(PRODUCTION_OPS_INDEX))
    # One paragraph must carry all four clauses, so that the statement stays
    # together: each clause narrows the candidates the previous one left.
    statement = [paragraph for paragraph in paragraphs if _names_the_compute_hosts(paragraph)]
    assert statement, (
        f"{PRODUCTION_OPS_INDEX}: no body paragraph names 计算角色 with the hosts `w3` and `w2`"
    )
    statement = [paragraph for paragraph in statement if _names_the_retired_host(paragraph)]
    assert statement, (
        f"{PRODUCTION_OPS_INDEX}: the host statement does not name 210.77.77.22 as a rollback archive"
    )
    statement = [paragraph for paragraph in statement if _says_no_command_runs_on_the_retired_host(paragraph)]
    assert statement, (
        f"{PRODUCTION_OPS_INDEX}: the host statement does not say that no command (不得 ... 执行) "
        "is run on 210.77.77.22"
    )
    statement = [paragraph for paragraph in statement if _links_the_compute_topology(paragraph)]
    assert statement, f"{PRODUCTION_OPS_INDEX}: the host statement does not link w2-w3-compute-topology.md"
