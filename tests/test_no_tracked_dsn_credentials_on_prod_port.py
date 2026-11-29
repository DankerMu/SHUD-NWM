"""#3479: tracked scripts and runbooks carry no ``user:password`` DSN on node-27's production port.

Port 55432 is node-27's production postmaster. A tracked ``postgresql://`` URL that
pairs it with a literal user name and password is either a credential in the
repository or a command that logs in with the wrong one; either way an operator
can copy it. Examples write ``<user>:<password>`` (or a ``$VAR``, or ``***``).

The pattern matches the shape only, so this file holds no credential. Frozen
history is out of scope: ``docs/runbooks/reach-geom-rollout-receipt.md`` and
everything under ``docs/runbooks/receipts/``.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCANNED_TREES = ("scripts", "docs/runbooks")
FROZEN_FILES = frozenset({"docs/runbooks/reach-geom-rollout-receipt.md"})
FROZEN_PREFIXES = ("docs/runbooks/receipts/",)

# user and password are literal (no `<`, `$`, `*`, `@`, whitespace); host may be empty.
LITERAL_PAIR_ON_PROD_PORT = re.compile(r"postgresql://([^<$*@\s:]+):([^<$*@\s]+)@[^/\s]*:55432")
# The password placeholder of the tracked env templates (infra/env/*.example),
# copied verbatim into a runbook's env-file listing; it is not a credential.
TEMPLATE_PLACEHOLDER_PASSWORDS = frozenset({"change-me"})


def _scanned_files() -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", *SCANNED_TREES],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
    ).stdout.decode()
    return [
        path
        for path in listed.split("\0")
        if path and path not in FROZEN_FILES and not path.startswith(FROZEN_PREFIXES)
    ]


def _literal_pairs(text: str) -> list[re.Match[str]]:
    return [
        match
        for match in LITERAL_PAIR_ON_PROD_PORT.finditer(text)
        if match.group(2) not in TEMPLATE_PLACEHOLDER_PASSWORDS
    ]


def test_the_pattern_tells_a_literal_pair_from_a_placeholder() -> None:
    scheme, host = "postgresql://", "@127.0.0.1:55432/nhms"
    assert _literal_pairs(scheme + "u" + ":" + "p" + host)
    assert _literal_pairs(scheme + "u" + ":" + "p" + "@:55432/nhms")
    for placeholder in ("<user>:<password>", "$PGUSER:$PGPASSWORD", "***", "u:<password>", "u:change-me"):
        assert not _literal_pairs(scheme + placeholder + host), placeholder
    # Another port is not node-27's production postmaster.
    assert not _literal_pairs(scheme + "u" + ":" + "p" + "@127.0.0.1:55440/nhms")


def test_no_tracked_script_or_runbook_pairs_the_prod_port_with_a_literal_credential() -> None:
    files = _scanned_files()
    assert any(path.startswith("scripts/") for path in files)
    assert any(path.startswith("docs/runbooks/") for path in files)
    hits: list[str] = []
    for path in files:
        file_path = REPO_ROOT / path
        if not file_path.is_file():
            continue
        text = file_path.read_text(encoding="utf-8", errors="ignore")
        for match in _literal_pairs(text):
            line = text.count("\n", 0, match.start()) + 1
            hits.append(f"{path}:{line}")
    # Only file:line is reported, never the matched text.
    assert hits == [], "literal user:password DSN on port 55432 in: " + ", ".join(hits)
