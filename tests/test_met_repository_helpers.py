"""Contract of the shared met repository stand-in (#3549).

``tests/met_repository_helpers.FakeMetRepository`` must agree with
``packages/common/met_store.PsycopgMetStore`` on the two points the adapter tests lean on:
``get_forecast_cycle`` hands out a fresh row, and ``upsert_forecast_cycle`` keeps a stored
status that is in ``CYCLE_UPSERT_PRESERVED``.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import pytest

from packages.common import met_store
from packages.common import status_vocab as vocab
from tests import met_repository_helpers
from tests.met_repository_helpers import FakeMetRepository

SOURCE_ID = "IFS"
CYCLE_TIME = datetime(2026, 5, 1, tzinfo=UTC)
FIRST_MANIFEST = "s3://raw/IFS/2026050100/manifest.json"
SECOND_MANIFEST = "s3://raw/IFS/2026050100/manifest-second.json"


def upsert(repository: FakeMetRepository, *, status: str, manifest_uri: str) -> None:
    repository.upsert_forecast_cycle(
        cycle_id="IFS:2026050100",
        source_id=SOURCE_ID,
        cycle_time=CYCLE_TIME,
        issue_time=CYCLE_TIME,
        status=status,
        manifest_uri=manifest_uri,
    )


def read(repository: FakeMetRepository) -> dict[str, Any] | None:
    return repository.get_forecast_cycle(source_id=SOURCE_ID, cycle_time=CYCLE_TIME)


def stored_row(repository: FakeMetRepository) -> dict[str, Any]:
    row = read(repository)
    assert row is not None
    return row


# --- get_forecast_cycle returns a copy --------------------------------------------------------


def test_get_of_a_missing_cycle_returns_none() -> None:
    assert read(FakeMetRepository()) is None


def test_a_row_read_does_not_change_after_a_later_upsert() -> None:
    repository = FakeMetRepository()
    upsert(repository, status="discovered", manifest_uri=FIRST_MANIFEST)
    held = stored_row(repository)
    before = dict(held)

    upsert(repository, status="discovered", manifest_uri=SECOND_MANIFEST)

    assert held == before
    assert stored_row(repository)["manifest_uri"] == SECOND_MANIFEST


def test_a_row_read_does_not_change_after_a_later_update() -> None:
    repository = FakeMetRepository()
    upsert(repository, status="discovered", manifest_uri=FIRST_MANIFEST)
    held = stored_row(repository)
    before = dict(held)

    repository.update_forecast_cycle(source_id=SOURCE_ID, cycle_time=CYCLE_TIME, status="downloading")

    assert held == before
    assert stored_row(repository)["status"] == "downloading"


def test_changing_a_row_read_does_not_change_the_next_read() -> None:
    repository = FakeMetRepository()
    upsert(repository, status="discovered", manifest_uri=FIRST_MANIFEST)
    held = stored_row(repository)

    held["status"] = "complete"
    held["manifest_uri"] = SECOND_MANIFEST

    row = stored_row(repository)
    assert row["status"] == "discovered"
    assert row["manifest_uri"] == FIRST_MANIFEST


# --- upsert_forecast_cycle keeps a preserved status -------------------------------------------


@pytest.mark.parametrize("status", vocab.CYCLE_STATUS_ORDER)
def test_upsert_keeps_a_preserved_status_and_overwrites_any_other(status: str) -> None:
    repository = FakeMetRepository()
    upsert(repository, status="discovered", manifest_uri=FIRST_MANIFEST)
    repository.update_forecast_cycle(source_id=SOURCE_ID, cycle_time=CYCLE_TIME, status=status)

    upsert(repository, status="discovered", manifest_uri=SECOND_MANIFEST)

    row = stored_row(repository)
    assert row["status"] == (status if status in vocab.CYCLE_UPSERT_PRESERVED else "discovered")
    # The rest of the upsert still lands, preserved status or not.
    assert row["manifest_uri"] == SECOND_MANIFEST
    assert repository.cycle_upsert_calls == 2
    assert repository.update_calls == 1


def test_the_status_parametrisation_covers_both_outcomes() -> None:
    preserved = [status for status in vocab.CYCLE_STATUS_ORDER if status in vocab.CYCLE_UPSERT_PRESERVED]
    overwritten = [status for status in vocab.CYCLE_STATUS_ORDER if status not in vocab.CYCLE_UPSERT_PRESERVED]
    assert "raw_complete" in preserved
    assert "failed_convert" in overwritten


def test_the_preserved_set_is_the_vocabulary_tuple() -> None:
    assert met_repository_helpers._UPSERT_PRESERVED_CYCLE_STATUSES is vocab.CYCLE_UPSERT_PRESERVED


# --- the stand-in and the real store use the same preserved set ---------------------------------

_PRESERVED_CASE = re.compile(
    r"status\s*=\s*CASE\s+WHEN\s+met\.forecast_cycle\.status::text\s*=\s*ANY\(%s\)\s+"
    r"THEN\s+met\.forecast_cycle\.status\s+ELSE\s+EXCLUDED\.status\s+END"
)


def test_met_store_upsert_binds_the_same_preserved_set_as_the_stand_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """``PsycopgMetStore.upsert_forecast_cycle`` binds the preserved tuple to its status ``CASE``.

    The database is the boundary: ``_fetch_one`` is replaced by a recorder, so the SQL text and
    the parameters the store would send are inspected without a connection.
    """

    captured: list[tuple[str, tuple[Any, ...]]] = []

    def record(_self: Any, statement: str, parameters: tuple[Any, ...]) -> dict[str, Any]:
        captured.append((statement, parameters))
        return {}

    monkeypatch.setattr(met_store.PsycopgMetStore, "_fetch_one", record)
    met_store.PsycopgMetStore("postgresql://unused").upsert_forecast_cycle(
        cycle_id="IFS:2026050100",
        source_id=SOURCE_ID,
        cycle_time=CYCLE_TIME,
        issue_time=CYCLE_TIME,
        status="discovered",
    )

    ((statement, parameters),) = captured
    case = _PRESERVED_CASE.search(statement)
    assert case is not None, "the status CASE of the upsert changed shape"
    placeholder_index = statement[: case.start()].count("%s")
    assert statement.count("%s") == len(parameters)
    bound = parameters[placeholder_index]
    assert bound == list(vocab.CYCLE_UPSERT_PRESERVED)
    assert bound == list(met_repository_helpers._UPSERT_PRESERVED_CYCLE_STATUSES)
