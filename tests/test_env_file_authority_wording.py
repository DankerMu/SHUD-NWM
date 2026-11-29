"""Wording pins for where a leftover ``infra/env/compute.env`` can be (issue #3480 item 3).

OpenSpec change ``name-where-a-leftover-compute-env-lives`` task 1.3.  The
requirement "The compute units' environment-file authority is documented" of
``compute-scheduler-operationalization`` and the ``compute.env`` bullet of
``infra/env/README.md`` used to say the file was "still present on the host",
which reads as a place after the compute role moved off the retired node-22
host.  These tests pin that neither text says "on the host", that the
requirement names both "a compute host" and "the retired node-22 host", and
that the README's dated 2026-09-02 verification names the retired node-22
host.

Every comparison is on whitespace-normalised text, so a line wrap cannot hide
a phrase.  Each extractor refuses a missing or duplicated anchor, so a renamed
requirement or a reworded bullet lead fails loudly instead of passing on an
empty string.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC = REPO_ROOT / "openspec" / "specs" / "compute-scheduler-operationalization" / "spec.md"
README = REPO_ROOT / "infra" / "env" / "README.md"

REQUIREMENT_HEADING = "### Requirement: The compute units' environment-file authority is documented"
BULLET_LEAD = "- **`infra/env/compute.env`,"
DATED_VERIFICATION = "2026-09-02"
RETIRED_HOST = "the retired node-22 host"


def _normalise(text: str) -> str:
    return " ".join(text.split())


def requirement_text(spec_text: str) -> str:
    """The requirement's body: its heading line up to the next requirement or end of file."""

    lines = spec_text.splitlines()
    starts = [index for index, line in enumerate(lines) if line.strip() == REQUIREMENT_HEADING]
    assert len(starts) == 1, f"requirement heading found {len(starts)} times, expected once"
    start = starts[0]
    end = next(
        (index for index in range(start + 1, len(lines)) if lines[index].startswith("### Requirement:")),
        len(lines),
    )
    body = "\n".join(lines[start:end])
    assert body.strip() != REQUIREMENT_HEADING, "requirement has no body"
    return body


def readme_bullet(readme_text: str) -> str:
    """The ``compute.env`` bullet: its lead line up to the next top-level bullet."""

    lines = readme_text.splitlines()
    starts = [index for index, line in enumerate(lines) if line.startswith(BULLET_LEAD)]
    assert len(starts) == 1, f"README bullet lead found {len(starts)} times, expected once"
    start = starts[0]
    end = next(
        (index for index in range(start + 1, len(lines)) if lines[index].startswith("- ")),
        len(lines),
    )
    bullet = "\n".join(lines[start:end])
    assert bullet.strip(), "README bullet is empty"
    return bullet


def sentences(text: str) -> list[str]:
    """Normalised sentences: a split after a full stop that whitespace follows."""

    return [sentence for sentence in re.split(r"(?<=\.)\s+", _normalise(text)) if sentence]


@pytest.fixture(scope="module")
def requirement() -> str:
    return requirement_text(SPEC.read_text())


@pytest.fixture(scope="module")
def bullet() -> str:
    return readme_bullet(README.read_text())


def test_w1_the_requirement_does_not_say_on_the_host(requirement: str) -> None:
    assert "on the host" not in _normalise(requirement).lower()


def test_w2_the_requirement_names_a_compute_host_and_the_retired_host(requirement: str) -> None:
    text = _normalise(requirement)

    assert "a compute host" in text
    assert RETIRED_HOST in text


def test_w3_the_readme_bullet_does_not_say_on_the_host(bullet: str) -> None:
    assert "on the host" not in _normalise(bullet).lower()


def test_w4_the_readme_bullet_says_wherever_it_is_still_present(bullet: str) -> None:
    assert "wherever it is still present" in _normalise(bullet)


def test_w5_the_dated_verification_names_the_retired_host(bullet: str) -> None:
    """Sentence-scoped: a later sentence of the bullet also names the retired
    host, so a bullet-wide search would stay green on a reverted date line."""

    dated = [sentence for sentence in sentences(bullet) if DATED_VERIFICATION in sentence]

    assert dated, f"no sentence of the bullet carries {DATED_VERIFICATION}"
    assert any(RETIRED_HOST in sentence for sentence in dated), dated
    assert "Verified on node-22" not in _normalise(bullet)


def test_w6_each_extraction_refuses_a_missing_or_duplicated_anchor() -> None:
    spec_text = SPEC.read_text()
    readme_text = README.read_text()

    with pytest.raises(AssertionError, match="found 0 times"):
        requirement_text(spec_text.replace(REQUIREMENT_HEADING, "### Requirement: Renamed"))
    with pytest.raises(AssertionError, match="found 2 times"):
        requirement_text(spec_text + "\n" + REQUIREMENT_HEADING + "\n\nbody\n")
    with pytest.raises(AssertionError, match="found 0 times"):
        readme_bullet(readme_text.replace(BULLET_LEAD, "- **`infra/env/compute.env` (leftover),"))
    with pytest.raises(AssertionError, match="found 2 times"):
        readme_bullet(readme_text + "\n" + BULLET_LEAD + " again\n")
