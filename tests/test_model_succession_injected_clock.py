"""The step receipts' ``generated_at`` follow the step order even when the host wall clock runs backwards (#3458).

``build_space`` gives the receipts' clock (``scripts.model_succession.model.utc_now``) an injected, strictly
increasing clock.  Here the host wall clock behind ``packages.common.contracts.time_normalization.utc_now``,
which every ``utc_now`` of ``scripts/model_succession`` is, steps back on every read, and a full apply still
yields step receipts in step order with strictly increasing ``generated_at``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any

import pytest

from packages.common.contracts import time_normalization
from tests.model_succession_helpers import (  # noqa: F401 - fixtures
    STEPS,
    Space,
    no_database,
    report,
    space_fixture,
)


class BackwardsHostClock:
    """Stands in for ``datetime`` in ``time_normalization``: ``now`` is 1 ms earlier on every call."""

    def __init__(self) -> None:
        self.calls = 0
        self._start = datetime.now(UTC)

    def now(self, tz: Any = None) -> datetime:
        self.calls += 1
        value = self._start - timedelta(milliseconds=self.calls)
        return value if tz is None else value.astimezone(tz)

    def __getattr__(self, name: str) -> Any:
        return getattr(datetime, name)

    def __instancecheck__(self, instance: Any) -> bool:
        return isinstance(instance, datetime)


def test_step_receipts_follow_the_step_order_when_the_host_wall_clock_runs_backwards(
    space: Space, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = BackwardsHostClock()
    monkeypatch.setattr(time_normalization, "datetime", clock)
    first, second = time_normalization.utc_now(), time_normalization.utc_now()
    assert second < first and second.tzinfo is UTC

    assert space.main("--apply") == 0

    assert report(capsys)["steps"] == dict.fromkeys(STEPS, "completed")
    # The run read the backwards host clock (the refresh step's start, at least), beyond the two reads above.
    assert clock.calls > 2
    receipts = [space.receipt(f"step-{step}.json") for step in STEPS]
    assert [receipt["step"] for receipt in receipts] == list(STEPS)
    stamps = [receipt["generated_at"] for receipt in receipts]
    assert all(earlier < later for earlier, later in pairwise(stamps)), stamps
    times = [time_normalization.parse_iso_utc(stamp) for stamp in stamps]
    assert all(earlier < later for earlier, later in pairwise(times)), stamps
