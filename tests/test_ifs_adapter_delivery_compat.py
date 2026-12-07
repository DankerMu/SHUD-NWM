"""The IFS delivery record file and its warnings are unchanged by the move to a shared module (#3561).

Contract: ``openspec/changes/archive/2026-12-07-record-gfs-delivering-backend``
(tasks.md 1.0 / 2.12). The delivery record
helpers of ``workers/data_adapters/ifs_adapter.py`` moved to ``workers/data_adapters/delivery_record.py``;
IFS still writes the same bytes and logs the same records. Every literal below was captured by running
these tests against the unmodified adapter (``20e10f12c``, ``ifs_adapter.py`` sha1
``0de13b15c170832988a12d5477a241a376327af8``).

Adapters, the scripted mirrors and the store watcher come from ``tests/test_ifs_adapter_delivery_record.py``;
the imported autouse fixture of ``tests/test_ifs_adapter_http_status.py`` keeps requests on 127.0.0.1 and
clears the identity environment.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from packages.common.object_store import ObjectStoreError
from tests.test_ifs_adapter_delivery_record import (
    SIDECAR_KEY,
    _document,
    run,
    scripted,
    seed_sidecar,
    sidecar_path,
    watch_store,
)
from tests.test_ifs_adapter_http_status import (
    _isolated_network_env_and_cooldowns,  # noqa: F401 - the autouse isolation fixture, applied here too
)
from tests.test_ifs_adapter_mirror_order import Script

ifs_module = importlib.import_module("workers.data_adapters.ifs_adapter")
IFSAdapter = ifs_module.IFSAdapter

# Captured at 20e10f12c: the delivery file a pass over f000 and f003 writes when srv-a answers 404 for f003.
TWO_FILE_PASS_BYTES = (
    b'{\n  "cycle_time": "2026-12-06T00:00:00+00:00",\n  "files": {\n'
    b'    "raw/IFS/2026120600/ifs.t00z.f000.bundle.grib2": {\n'
    b'      "checksum": "59393ed916228e56222f9f67b514c5e3a91b84e082da736e6fc111538d08800a",\n'
    b'      "size_bytes": 20,\n      "source": "srv-a"\n    },\n'
    b'    "raw/IFS/2026120600/ifs.t00z.f003.bundle.grib2": {\n'
    b'      "checksum": "5567aa98c5342e2562917bcea5c3b57e0fd8fd5f50480a3c305d8a8a9b89ba22",\n'
    b'      "size_bytes": 20,\n      "source": "srv-b"\n    }\n  },\n'
    b'  "schema": "nhms.ifs.delivery.v1",\n  "source_id": "IFS"\n}'
)

# Captured at 20e10f12c: (logger name, level, record.getMessage(), exc_info present) of each delivery warning.
ADAPTER_LOGGER = "workers.data_adapters.ifs_adapter"
CANNOT_READ_WARNINGS = [
    (
        ADAPTER_LOGGER,
        logging.WARNING,
        "Cannot read IFS delivery record file raw/IFS/2026120600/delivery.json (ObjectStoreError);"
        " this pass records no deliveries",
        False,
    )
]
UNPARSABLE_WARNINGS = [
    (
        ADAPTER_LOGGER,
        logging.WARNING,
        "Replacing unparsable IFS delivery record file raw/IFS/2026120600/delivery.json: JSONDecodeError",
        False,
    )
]
FOREIGN_WARNINGS = [
    (
        ADAPTER_LOGGER,
        logging.WARNING,
        "Replacing IFS delivery record file raw/IFS/2026120600/delivery.json of another cycle or format",
        False,
    )
]
WRITE_FAILURE_WARNINGS = [
    (
        ADAPTER_LOGGER,
        logging.WARNING,
        "Failed to write IFS delivery record file raw/IFS/2026120600/delivery.json;"
        " this pass stops recording deliveries",
        True,
    )
]


@pytest.fixture(autouse=True)
def _empty_cooldown_table_around_each_test() -> Iterator[None]:
    IFSAdapter.reset_source_cooldowns()
    assert ifs_module._IFS_SOURCE_COOLDOWN_UNTIL == {}
    yield
    IFSAdapter.reset_source_cooldowns()
    assert ifs_module._IFS_SOURCE_COOLDOWN_UNTIL == {}


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[tuple[str, int, str, bool]]:
    """Every delivery-record WARNING-or-above record of any logger, as (name, level, message, exc_info).

    Selected by text, not by logger name, so a record logged under another logger is still compared.
    """

    return [
        (record.name, record.levelno, record.getMessage(), record.exc_info is not None)
        for record in caplog.records
        if record.levelno >= logging.WARNING and "delivery record file" in record.getMessage()
    ]


def all_mirrors_ok(tmp_path: Path) -> Any:
    return scripted(tmp_path, Script({"srv-a": "ok", "srv-b": "ok"}))


# --- (a) the bytes of the delivery file ----------------------------------------------------------------


def test_two_file_pass_writes_the_delivery_bytes_of_the_code_before_the_move(tmp_path: Path) -> None:
    adapter = scripted(tmp_path, Script({"srv-a": {3: "404"}, "srv-b": "ok"}))

    _manifest, result = run(adapter, hours=[0, 3])

    assert result.status == "raw_complete"
    assert sidecar_path(tmp_path).read_bytes() == TWO_FILE_PASS_BYTES


# --- (b) the four warnings -------------------------------------------------------------------------------


def test_cannot_read_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seed_sidecar(tmp_path, _document())
    adapter = all_mirrors_ok(tmp_path)
    watch_store(monkeypatch, (SIDECAR_KEY,), fail={("exists", SIDECAR_KEY): ObjectStoreError("injected: cannot stat")})

    with caplog.at_level(logging.WARNING):
        _manifest, result = run(adapter)

    assert result.status == "raw_complete"
    assert warnings_of(caplog) == CANNOT_READ_WARNINGS


def test_unparsable_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    seed_sidecar(tmp_path, b"{not json")
    adapter = all_mirrors_ok(tmp_path)

    with caplog.at_level(logging.WARNING):
        _manifest, result = run(adapter)

    assert result.status == "raw_complete"
    assert warnings_of(caplog) == UNPARSABLE_WARNINGS


def test_another_cycle_or_format_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    seed_sidecar(tmp_path, _document(cycle_time="2026-12-05T00:00:00+00:00"))
    adapter = all_mirrors_ok(tmp_path)

    with caplog.at_level(logging.WARNING):
        _manifest, result = run(adapter)

    assert result.status == "raw_complete"
    assert warnings_of(caplog) == FOREIGN_WARNINGS


def test_write_failure_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    adapter = all_mirrors_ok(tmp_path)
    watch_store(monkeypatch, (SIDECAR_KEY,), fail={("write_bytes_atomic", SIDECAR_KEY): OSError(28, "injected")})

    with caplog.at_level(logging.WARNING):
        _manifest, result = run(adapter)

    assert result.status == "raw_complete"
    assert warnings_of(caplog) == WRITE_FAILURE_WARNINGS
