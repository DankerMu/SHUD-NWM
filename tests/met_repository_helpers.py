"""The met repository stand-in shared by the data adapter tests (#3549).

Like ``packages/common/met_store.PsycopgMetStore``: ``get_forecast_cycle`` returns a fresh
copy of the row, and ``upsert_forecast_cycle`` keeps a stored status that is in
``CYCLE_UPSERT_PRESERVED``. Not modelled: the terminal-status guard of ``update_forecast_cycle``,
the upsert clearing ``error_code`` / ``error_message``, ``upsert`` / ``update`` returning a
fresh row (they return the stored dict), and ``update_forecast_cycle`` of a missing row: here it
creates the row, the store raises ``MetStoreError`` (tests that hand a hand-built manifest to
``download_plan`` rely on this).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from packages.common.status_vocab import CYCLE_UPSERT_PRESERVED

# The statuses an upsert never overwrites, as in packages/common/met_store.py.
_UPSERT_PRESERVED_CYCLE_STATUSES = CYCLE_UPSERT_PRESERVED


class FakeMetRepository:
    def __init__(self) -> None:
        self.data_sources: dict[str, dict[str, Any]] = {}
        self.cycles: dict[tuple[str, datetime], dict[str, Any]] = {}
        self.ensure_calls = 0
        self.cycle_upsert_calls = 0
        self.update_calls = 0

    def ensure_data_source(self, **kwargs: Any) -> dict[str, Any]:
        self.ensure_calls += 1
        self.data_sources[kwargs["source_id"]] = dict(kwargs)
        return self.data_sources[kwargs["source_id"]]

    def upsert_forecast_cycle(self, **kwargs: Any) -> dict[str, Any]:
        self.cycle_upsert_calls += 1
        key = (kwargs["source_id"], kwargs["cycle_time"])
        existing = self.cycles.get(key, {})
        if existing.get("status") in _UPSERT_PRESERVED_CYCLE_STATUSES:
            kwargs = {**kwargs, "status": existing["status"]}
        existing.update(kwargs)
        self.cycles[key] = existing
        return existing

    def update_forecast_cycle(self, **kwargs: Any) -> dict[str, Any] | None:
        self.update_calls += 1
        key = (kwargs["source_id"], kwargs["cycle_time"])
        cycle = self.cycles.setdefault(key, {"source_id": kwargs["source_id"], "cycle_time": kwargs["cycle_time"]})
        for field in ("status", "manifest_uri", "retry_count", "error_code", "error_message"):
            if kwargs.get(field) is not None:
                cycle[field] = kwargs[field]
        return cycle

    def get_forecast_cycle(self, **kwargs: Any) -> dict[str, Any] | None:
        row = self.cycles.get((kwargs["source_id"], kwargs["cycle_time"]))
        return None if row is None else dict(row)
