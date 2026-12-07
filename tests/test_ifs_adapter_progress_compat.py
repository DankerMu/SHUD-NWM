"""The IFS download progress file and its warnings are unchanged by the move to a shared module (#3550).

Contract: ``openspec/changes/archive/2026-12-07-resume-interrupted-gfs-download`` (tasks.md 2.10 (a) / (b)). The six
progress helpers of ``workers/data_adapters/ifs_adapter.py`` moved to
``workers/data_adapters/download_progress.py``; IFS still writes the same bytes and logs the same
records. Every literal below was captured by running these tests against the unmodified adapter
(``e5a6da9ae``).

The progress file's ``source_policy_digest`` depends on environment-read defaults (IFS sources,
forecast end hour, segments, bbox), so the captured bytes carry a placeholder for that one field,
filled from ``ifs_module._stable_digest(manifest.metadata["source_policy"])``; every other byte is
pinned.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from packages.common.object_store import LocalObjectStore, ObjectStoreError
from tests.test_ifs_adapter_resume import (
    PROGRESS_KEY,
    VARIABLES_PER_BUNDLE,
    Downloader,
    bundle_key,
    new_adapter,
    patch_progress_write,
    payload,
    progress_document,
    record_for,
    run_killed_pass,
    run_pass,
    stage_stored_bundles,
    statuses_by_key,
    write_progress,
)

ifs_module = importlib.import_module("workers.data_adapters.ifs_adapter")
IFSAdapter = ifs_module.IFSAdapter

DIGEST_PLACEHOLDER = b"@SOURCE_POLICY_DIGEST@"

# Captured at e5a6da9ae: the progress file a pass over f000-f009 writes when it is killed on its third fetch.
KILLED_PASS_PROGRESS_BYTES = (
    b'{\n  "cycle_time": "2026-05-01T00:00:00+00:00",\n  "files": {\n'
    b'    "raw/IFS/2026050100/ifs.t00z.f000.bundle.grib2": {\n'
    b'      "checksum": "719e4d98777c09eb6c281d89dadae50158d7ea5df6e27c17cfbe24be8a729b84",\n'
    b'      "size_bytes": 38\n    },\n'
    b'    "raw/IFS/2026050100/ifs.t00z.f003.bundle.grib2": {\n'
    b'      "checksum": "8076d624e682d702cd12e13e22c9f1ba3862c6bf7b315aa0609693ac74d8d5f6",\n'
    b'      "size_bytes": 38\n    }\n  },\n'
    b'  "schema": "nhms.ifs.download_progress.v1",\n  "source_id": "IFS",\n'
    b'  "source_policy_digest": "@SOURCE_POLICY_DIGEST@"\n}'
)

# Captured at e5a6da9ae: (logger name, level, record.getMessage(), exc_info present) of each progress warning.
ADAPTER_LOGGER = "workers.data_adapters.ifs_adapter"
UNREADABLE_WARNINGS = [
    (
        ADAPTER_LOGGER,
        logging.WARNING,
        "Ignoring unreadable IFS download progress file raw/IFS/2026050100/download-progress.json: JSONDecodeError",
        False,
    )
]
FOREIGN_WARNINGS = [
    (
        ADAPTER_LOGGER,
        logging.WARNING,
        "Ignoring IFS download progress file raw/IFS/2026050100/download-progress.json"
        " of another pass identity or format",
        False,
    )
]
RECORD_CHECK_WARNINGS = [
    (
        ADAPTER_LOGGER,
        logging.WARNING,
        "Failed to check recorded IFS raw object raw/IFS/2026050100/ifs.t00z.f000.bundle.grib2; fetching it again",
        True,
    )
] * VARIABLES_PER_BUNDLE
WRITE_FAILURE_WARNINGS = [
    (
        ADAPTER_LOGGER,
        logging.WARNING,
        "Failed to write IFS download progress file raw/IFS/2026050100/download-progress.json;"
        " this pass stops recording",
        True,
    )
]
DELETE_FAILURE_WARNINGS = [
    (
        ADAPTER_LOGGER,
        logging.WARNING,
        "Failed to delete IFS download progress file raw/IFS/2026050100/download-progress.json",
        True,
    )
]


@pytest.fixture(autouse=True)
def _reset_source_cooldowns_and_cycle_hours_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("IFS_CYCLE_HOURS_UTC", raising=False)
    IFSAdapter.reset_source_cooldowns()
    assert ifs_module._IFS_SOURCE_COOLDOWN_UNTIL == {}
    yield
    IFSAdapter.reset_source_cooldowns()
    assert ifs_module._IFS_SOURCE_COOLDOWN_UNTIL == {}


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[tuple[str, int, str, bool]]:
    """Every progress-file WARNING-or-above record of any ``workers.*`` logger, as (name, level, message, exc_info).

    Selected by text, not by logger name, so a record logged under another logger is still compared.
    """

    return [
        (record.name, record.levelno, record.getMessage(), record.exc_info is not None)
        for record in caplog.records
        if record.name.startswith("workers.")
        and record.levelno >= logging.WARNING
        and (
            "download progress file" in record.getMessage()
            or "recorded ifs raw object" in record.getMessage().lower()
        )
    ]


def with_digest(template: bytes, manifest: Any) -> bytes:
    digest = ifs_module._stable_digest(manifest.metadata["source_policy"])
    assert template.count(DIGEST_PLACEHOLDER) == 1
    return template.replace(DIGEST_PLACEHOLDER, digest.encode("ascii"))


# --- (a) the bytes of the progress file ------------------------------------------------------------


def test_killed_pass_writes_the_progress_bytes_of_the_code_before_the_move(tmp_path: Path) -> None:
    adapter = new_adapter(tmp_path)
    manifest = run_killed_pass(adapter, [0, 3, 6, 9], Downloader(kill_on_call=3))

    content = adapter.object_store.read_bytes(PROGRESS_KEY)

    assert content == with_digest(KILLED_PASS_PROGRESS_BYTES, manifest)


def test_progress_file_written_by_the_code_before_the_move_is_honoured(tmp_path: Path) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6, 9]
    manifest = stage_stored_bundles(adapter, hours, [0, 3])
    adapter.object_store.write_bytes_atomic(PROGRESS_KEY, with_digest(KILLED_PASS_PROGRESS_BYTES, manifest))
    downloader = Downloader(tag="second")
    adapter.downloader = downloader

    result = adapter.download_plan(manifest)

    assert downloader.calls == [6, 9]
    assert statuses_by_key(result)[bundle_key(0)] == {"already_done"}
    assert statuses_by_key(result)[bundle_key(3)] == {"already_done"}
    assert result.status == "raw_complete"


# --- (b) the warnings --------------------------------------------------------------------------------


def test_unreadable_progress_file_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    adapter = new_adapter(tmp_path)
    manifest = stage_stored_bundles(adapter, [0, 3], [0])
    adapter.object_store.write_bytes_atomic(PROGRESS_KEY, b"{not json")
    adapter.downloader = Downloader(tag="second")

    with caplog.at_level(logging.WARNING):
        result = adapter.download_plan(manifest)

    assert result.status == "raw_complete"
    assert warnings_of(caplog) == UNREADABLE_WARNINGS


def test_foreign_progress_file_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    adapter = new_adapter(tmp_path)
    manifest = stage_stored_bundles(adapter, [0, 3], [0])
    write_progress(adapter, progress_document(manifest, {bundle_key(0): record_for(payload(0))}, source_id="GFS"))
    adapter.downloader = Downloader(tag="second")

    with caplog.at_level(logging.WARNING):
        result = adapter.download_plan(manifest)

    assert result.status == "raw_complete"
    assert warnings_of(caplog) == FOREIGN_WARNINGS


def test_failed_check_of_a_recorded_object_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    adapter = new_adapter(tmp_path)
    manifest = stage_stored_bundles(adapter, [0, 3], [0])
    write_progress(adapter, progress_document(manifest, {bundle_key(0): record_for(payload(0))}))
    downloader = Downloader(tag="second")
    adapter.downloader = downloader
    original = LocalObjectStore.size_and_checksum
    failed: list[str] = []

    def size_and_checksum(self: LocalObjectStore, key_or_uri: str) -> tuple[int, str]:
        if key_or_uri == bundle_key(0) and 0 not in downloader.calls:
            failed.append(key_or_uri)
            raise OSError("read error")
        return original(self, key_or_uri)

    monkeypatch.setattr(LocalObjectStore, "size_and_checksum", size_and_checksum)

    with caplog.at_level(logging.WARNING):
        result = adapter.download_plan(manifest)

    # Before the fetch, the first loop asks the record path once per manifest entry of a key that is not done.
    assert failed == [bundle_key(0)] * VARIABLES_PER_BUNDLE
    assert downloader.calls == [0, 3]
    assert result.status == "raw_complete"
    assert warnings_of(caplog) == RECORD_CHECK_WARNINGS


def test_progress_write_failure_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    adapter = new_adapter(tmp_path)
    patch_progress_write(monkeypatch, on_write=1, error=OSError("disk full"))

    with caplog.at_level(logging.WARNING):
        _manifest, result = run_pass(adapter, [0, 3], Downloader())

    assert result.status == "raw_complete"
    assert warnings_of(caplog) == WRITE_FAILURE_WARNINGS


def test_progress_delete_failure_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    adapter = new_adapter(tmp_path)
    original = LocalObjectStore.delete

    def delete(self: LocalObjectStore, key_or_uri: str) -> None:
        if key_or_uri == PROGRESS_KEY:
            raise ObjectStoreError(f"Failed to delete object {key_or_uri}: permission denied")
        original(self, key_or_uri)

    monkeypatch.setattr(LocalObjectStore, "delete", delete)

    with caplog.at_level(logging.WARNING):
        _manifest, result = run_pass(adapter, [0, 3], Downloader())

    assert result.status == "raw_complete"
    assert warnings_of(caplog) == DELETE_FAILURE_WARNINGS
