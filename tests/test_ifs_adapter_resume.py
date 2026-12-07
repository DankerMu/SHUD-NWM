"""An interrupted IFS download pass keeps the files it stored (#3533).

A pass that ends before the cycle is complete records, per stored raw bundle, its
size and sha256 in ``raw/IFS/<cycle>/download-progress.json``; the next pass of a
cycle that is absent / ``discovered`` / ``downloading`` / ``failed_download``
trusts a stored bundle only when that progress file belongs to the same schema,
source, cycle and ``source_policy`` digest and the bundle's size and sha256 equal
its record. Contract: ``openspec/changes/archive/2026-12-06-resume-interrupted-ifs-download``.

Counts ("n bundles", "k stored") are per distinct ``local_key``; every forecast
hour is one bundle shared by the eight IFS variables.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from packages.common.object_store import LocalObjectStore, ObjectStoreError, sha256_bytes
from packages.common.status_vocab import CYCLE_UPSERT_PRESERVED
from tests.test_ifs_adapter import FakeMetRepository, build_adapter

ifs_module = importlib.import_module("workers.data_adapters.ifs_adapter")
IFSAdapter = ifs_module.IFSAdapter

CYCLE = "2026050100"
CYCLE_ISO = "2026-05-01T00:00:00+00:00"
PROGRESS_KEY = "raw/IFS/2026050100/download-progress.json"
PROGRESS_SCHEMA = "nhms.ifs.download_progress.v1"
PROGRESS_READ_LIMIT_BYTES = 256 * 1024
VARIABLES_PER_BUNDLE = 8
ADAPTER_LOGGER = "workers.data_adapters.ifs_adapter"


class Killed(BaseException):
    """Stands in for SIGKILL / the runner's timeout: passes every ``except Exception``."""


@pytest.fixture(autouse=True)
def _reset_source_cooldowns_and_cycle_hours_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("IFS_CYCLE_HOURS_UTC", raising=False)
    IFSAdapter.reset_source_cooldowns()
    yield
    IFSAdapter.reset_source_cooldowns()


def bundle_key(hour: int) -> str:
    return f"raw/IFS/2026050100/ifs.t00z.f{hour:03d}.bundle.grib2"


def payload(hour: int, tag: str = "first") -> bytes:
    return f"GRIB IFS resume bundle f{hour:03d} {tag} 7777".encode()


def policy_digest(manifest: Any) -> str:
    # design.md: the digest is the sha256 of the canonical JSON of the manifest's source_policy.
    policy = manifest.metadata["source_policy"]
    text = json.dumps(policy, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()


class Downloader:
    """Counting downloader: one call per mirror attempt, keyed by forecast hour."""

    def __init__(self, *, tag: str = "first", kill_on_call: int | None = None, fail_hour: int | None = None) -> None:
        self.tag = tag
        self.kill_on_call = kill_on_call
        self.fail_hour = fail_hour
        self.calls: list[int] = []

    def __call__(self, url: str) -> bytes:
        match = re.search(r"\.f(\d{3})\.", urlparse(url).path)
        assert match is not None, url
        hour = int(match.group(1))
        self.calls.append(hour)
        if self.kill_on_call is not None and len(self.calls) == self.kill_on_call:
            raise Killed(f"killed while fetching f{hour:03d}")
        if hour == self.fail_hour:
            raise RuntimeError(f"mirror failure for f{hour:03d}")
        return payload(hour, self.tag)


def new_adapter(tmp_path: Path) -> Any:
    return build_adapter(tmp_path, repository=FakeMetRepository())


def row_status(adapter: Any) -> str:
    (row,) = adapter.repository.cycles.values()
    return row["status"]


def set_row_status(adapter: Any, status: str) -> None:
    # In place, so the manifest_uri written by build_manifest survives.
    (row,) = adapter.repository.cycles.values()
    row["status"] = status


def run_pass(adapter: Any, hours: list[int], downloader: Downloader) -> tuple[Any, Any]:
    manifest = adapter.build_manifest(CYCLE, forecast_hours=hours)
    adapter.downloader = downloader
    return manifest, adapter.download_plan(manifest)


def run_killed_pass(adapter: Any, hours: list[int], downloader: Downloader) -> Any:
    manifest = adapter.build_manifest(CYCLE, forecast_hours=hours)
    adapter.downloader = downloader
    with pytest.raises(Killed):
        adapter.download_plan(manifest)
    return manifest


def read_progress(adapter: Any) -> dict[str, Any]:
    return json.loads(adapter.object_store.read_bytes(PROGRESS_KEY).decode("utf-8"))


def progress_bytes_or_none(adapter: Any) -> bytes | None:
    if not adapter.object_store.exists(PROGRESS_KEY):
        return None
    return adapter.object_store.read_bytes(PROGRESS_KEY)


def record_for(content: bytes) -> dict[str, Any]:
    return {"size_bytes": len(content), "checksum": sha256_bytes(content)}


def progress_document(manifest: Any, files: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    document = {
        "schema": PROGRESS_SCHEMA,
        "source_id": "IFS",
        "cycle_time": CYCLE_ISO,
        "source_policy_digest": policy_digest(manifest),
        "files": files,
    }
    document.update(overrides)
    return document


def write_progress(adapter: Any, document: Any) -> None:
    adapter.object_store.write_bytes_atomic(PROGRESS_KEY, json.dumps(document).encode("utf-8"))


def statuses_by_key(result: Any) -> dict[str, set[str]]:
    by_key: dict[str, set[str]] = {}
    for file in result.files:
        by_key.setdefault(file.local_key, set()).add(file.status)
    return by_key


def stage_stored_bundles(adapter: Any, hours: list[int], stored_hours: list[int]) -> Any:
    """A fresh cycle (row ``discovered``) with ``stored_hours`` bundles on disk; returns its manifest."""

    manifest = adapter.build_manifest(CYCLE, forecast_hours=hours)
    for hour in stored_hours:
        adapter.object_store.write_bytes_atomic(bundle_key(hour), payload(hour))
    return manifest


def patch_progress_write(
    monkeypatch: pytest.MonkeyPatch,
    *,
    on_write: int | None = None,
    error: BaseException | None = None,
) -> list[bytes]:
    """Record the content of every progress-file write; the ``on_write``-th one raises ``error``.

    Every other write is real. A pass that reaches verification deletes the progress file (design.md
    rule 8), so what such a pass wrote is observed here, at the object-store boundary.
    """

    original = LocalObjectStore.write_bytes_atomic
    progress_writes: list[bytes] = []

    def write_bytes_atomic(self: LocalObjectStore, key_or_uri: str, content: bytes) -> str:
        if key_or_uri == PROGRESS_KEY:
            progress_writes.append(content)
            if error is not None and len(progress_writes) == on_write:
                raise error
        return original(self, key_or_uri, content)

    monkeypatch.setattr(LocalObjectStore, "write_bytes_atomic", write_bytes_atomic)
    return progress_writes


class RealUpsertRepository(FakeMetRepository):
    """``upsert_forecast_cycle`` like ``packages/common/met_store.py``: preserved statuses survive the upsert."""

    def upsert_forecast_cycle(self, **kwargs: Any) -> dict[str, Any]:
        existing = self.cycles.get((kwargs["source_id"], kwargs["cycle_time"]))
        if existing is not None and existing.get("status") in CYCLE_UPSERT_PRESERVED:
            kwargs = {**kwargs, "status": existing["status"]}
        return super().upsert_forecast_cycle(**kwargs)


# --- 2.1 the progress file ---------------------------------------------------------------


def test_pass_that_reaches_raw_complete_in_one_go_leaves_no_progress_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6]
    progress_writes = patch_progress_write(monkeypatch)

    manifest, result = run_pass(adapter, hours, Downloader())

    assert result.status == "raw_complete"
    assert progress_bytes_or_none(adapter) is None
    # While it ran, the pass recorded every stored bundle (last write before the rule-8 delete).
    assert len(progress_writes) == len(hours)
    assert json.loads(progress_writes[-1]) == {
        "schema": PROGRESS_SCHEMA,
        "source_id": "IFS",
        "cycle_time": CYCLE_ISO,
        "source_policy_digest": policy_digest(manifest),
        "files": {bundle_key(hour): record_for(payload(hour)) for hour in hours},
    }
    for hour in hours:
        stored = adapter.object_store.read_bytes(bundle_key(hour))
        assert json.loads(progress_writes[-1])["files"][bundle_key(hour)] == {
            "size_bytes": len(stored),
            "checksum": hashlib.sha256(stored).hexdigest(),
        }


@pytest.mark.parametrize("ending", ["killed", "failed"])
def test_interrupted_pass_leaves_progress_file_with_records_of_the_stored_bundles_only(
    tmp_path: Path,
    ending: str,
) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6, 9]

    if ending == "killed":
        manifest = run_killed_pass(adapter, hours, Downloader(kill_on_call=3))
        assert row_status(adapter) == "downloading"
    else:
        manifest, result = run_pass(adapter, hours, Downloader(fail_hour=6))
        assert result.status == "failed_download"
        assert row_status(adapter) == "failed_download"
    assert not adapter.object_store.exists(bundle_key(6))
    assert read_progress(adapter) == {
        "schema": PROGRESS_SCHEMA,
        "source_id": "IFS",
        "cycle_time": CYCLE_ISO,
        "source_policy_digest": policy_digest(manifest),
        "files": {bundle_key(0): record_for(payload(0)), bundle_key(3): record_for(payload(3))},
    }


# --- 2.2 resume ----------------------------------------------------------------------------


@pytest.mark.parametrize("ending", ["killed", "failed"])
def test_resumed_pass_fetches_only_the_bundles_the_interrupted_pass_did_not_store(
    tmp_path: Path,
    ending: str,
) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6, 9]
    stored, missing = [0, 3], [6, 9]
    if ending == "killed":
        run_killed_pass(adapter, hours, Downloader(kill_on_call=3))
        assert row_status(adapter) == "downloading"
    else:
        _, first = run_pass(adapter, hours, Downloader(fail_hour=6))
        assert first.status == "failed_download"
        assert row_status(adapter) == "failed_download"
    assert [adapter.object_store.exists(bundle_key(hour)) for hour in hours] == [True, True, False, False]

    manifest = adapter.build_manifest(CYCLE, forecast_hours=hours)
    assert row_status(adapter) == "discovered"
    second_downloader = Downloader(tag="second")
    adapter.downloader = second_downloader
    result = adapter.download_plan(manifest)

    assert result.status == "raw_complete"
    assert second_downloader.calls == missing
    already_done = [file for file in result.files if file.status == "already_done"]
    assert len(already_done) == len(stored) * VARIABLES_PER_BUNDLE
    assert {file.local_key for file in already_done} == {bundle_key(hour) for hour in stored}
    expected_checksums = {bundle_key(hour): sha256_bytes(payload(hour)) for hour in stored}
    assert all(file.checksum == expected_checksums[file.local_key] for file in already_done)
    assert statuses_by_key(result) == {
        bundle_key(0): {"already_done"},
        bundle_key(3): {"already_done"},
        bundle_key(6): {"downloaded"},
        bundle_key(9): {"downloaded"},
    }
    assert result.total_bytes_written == len(payload(6, "second")) + len(payload(9, "second"))
    assert adapter.object_store.read_bytes(bundle_key(0)) == payload(0)
    assert adapter.object_store.read_bytes(bundle_key(6)) == payload(6, "second")
    assert adapter.verify_manifest(manifest).passed
    assert row_status(adapter) == "raw_complete"
    assert progress_bytes_or_none(adapter) is None


# --- 2.4 two interruptions -----------------------------------------------------------------


def test_third_pass_fetches_only_what_neither_interrupted_pass_stored(tmp_path: Path) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6, 9, 12]

    first = Downloader(kill_on_call=2)
    run_killed_pass(adapter, hours, first)
    assert first.calls == [0, 3]

    second = Downloader(tag="second", kill_on_call=2)
    run_killed_pass(adapter, hours, second)
    assert second.calls == [3, 6]

    third = Downloader(tag="third")
    manifest, result = run_pass(adapter, hours, third)

    assert third.calls == [6, 9, 12]
    assert result.status == "raw_complete"
    assert statuses_by_key(result) == {
        bundle_key(0): {"already_done"},
        bundle_key(3): {"already_done"},
        bundle_key(6): {"downloaded"},
        bundle_key(9): {"downloaded"},
        bundle_key(12): {"downloaded"},
    }
    assert adapter.object_store.read_bytes(bundle_key(0)) == payload(0)
    assert adapter.object_store.read_bytes(bundle_key(3)) == payload(3, "second")
    assert adapter.verify_manifest(manifest).passed


def test_resumed_pass_killed_before_storing_anything_leaves_progress_file_byte_identical(tmp_path: Path) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6, 9]
    run_killed_pass(adapter, hours, Downloader(kill_on_call=3))
    before = adapter.object_store.read_bytes(PROGRESS_KEY)

    second = Downloader(tag="second", kill_on_call=1)
    run_killed_pass(adapter, hours, second)

    assert second.calls == [6]
    assert adapter.object_store.read_bytes(PROGRESS_KEY) == before

    third = Downloader(tag="third")
    _, result = run_pass(adapter, hours, third)
    assert third.calls == [6, 9]
    assert result.status == "raw_complete"


# --- 2.3 a stored bundle without a record ------------------------------------------------------


def test_stored_bundle_without_record_is_fetched_again_and_overwritten(tmp_path: Path) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6, 9]
    run_killed_pass(adapter, hours, Downloader(kill_on_call=3))
    planted = b"GRIB IFS planted foreign bytes 7777"
    adapter.object_store.write_bytes_atomic(bundle_key(6), planted)
    assert bundle_key(6) not in read_progress(adapter)["files"]

    second = Downloader(tag="second")
    manifest, result = run_pass(adapter, hours, second)

    assert second.calls == [6, 9]
    assert statuses_by_key(result)[bundle_key(6)] == {"downloaded"}
    assert adapter.object_store.read_bytes(bundle_key(6)) == payload(6, "second")
    assert statuses_by_key(result)[bundle_key(0)] == {"already_done"}
    assert result.status == "raw_complete"


@pytest.mark.parametrize("start_state", ["discovered", "downloading", "failed_download", "no-row"])
def test_hand_written_progress_file_of_this_pass_identity_is_trusted(tmp_path: Path, start_state: str) -> None:
    # Positive control for the one-field deltas in 2.6 / 2.7, for every start state of design.md rule 1.
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6]
    manifest = stage_stored_bundles(adapter, hours, [0, 3])
    write_progress(
        adapter,
        progress_document(manifest, {bundle_key(0): record_for(payload(0)), bundle_key(3): record_for(payload(3))}),
    )
    if start_state == "no-row":
        adapter.repository.cycles.clear()
    elif start_state != "discovered":
        set_row_status(adapter, start_state)
    downloader = Downloader(tag="second")
    adapter.downloader = downloader

    result = adapter.download_plan(manifest)

    assert downloader.calls == [6]
    assert statuses_by_key(result)[bundle_key(0)] == {"already_done"}
    assert statuses_by_key(result)[bundle_key(3)] == {"already_done"}
    assert result.status == "raw_complete"
    assert row_status(adapter) == "raw_complete"


def test_resumed_pass_with_every_bundle_recorded_fetches_nothing_and_deletes_the_progress_file(tmp_path: Path) -> None:
    # k = n: every bundle stored and recorded -> the existing verify-only branch; rule 8 deletes the file first.
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6]
    manifest = stage_stored_bundles(adapter, hours, hours)
    write_progress(
        adapter,
        progress_document(manifest, {bundle_key(hour): record_for(payload(hour)) for hour in hours}),
    )
    downloader = Downloader(tag="second")
    adapter.downloader = downloader

    result = adapter.download_plan(manifest)

    assert downloader.calls == []
    assert result.status == "raw_complete"
    assert result.total_bytes_written == 0
    assert statuses_by_key(result) == {bundle_key(hour): {"already_done"} for hour in hours}
    assert row_status(adapter) == "raw_complete"
    assert progress_bytes_or_none(adapter) is None


# --- 2.5 a record without matching bytes; a crash between store and record ----------------------


@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param(b"GRIB IFS resume bundle f000 OTHER 7777", id="same-size"),
        pytest.param(b"GRIB IFS resume bundle f000 first 7777 longer", id="other-size"),
    ],
)
def test_recorded_bundle_whose_bytes_changed_is_fetched_again(tmp_path: Path, replacement: bytes) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6, 9]
    run_killed_pass(adapter, hours, Downloader(kill_on_call=3))
    assert read_progress(adapter)["files"][bundle_key(0)] == record_for(payload(0))
    if replacement.startswith(b"GRIB IFS resume bundle f000 OTHER"):
        assert len(replacement) == len(payload(0))
        assert replacement != payload(0)
    else:
        assert len(replacement) != len(payload(0))
    adapter.object_store.write_bytes_atomic(bundle_key(0), replacement)

    second = Downloader(tag="second")
    _, result = run_pass(adapter, hours, second)

    assert second.calls == [0, 6, 9]
    assert statuses_by_key(result)[bundle_key(0)] == {"downloaded"}
    assert statuses_by_key(result)[bundle_key(3)] == {"already_done"}
    assert adapter.object_store.read_bytes(bundle_key(0)) == payload(0, "second")
    assert result.status == "raw_complete"


def test_crash_between_storing_a_bundle_and_recording_it_fetches_that_bundle_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6, 9]
    first = Downloader()
    with monkeypatch.context() as patch:
        patch_progress_write(patch, on_write=2, error=Killed("killed while recording f003"))
        run_killed_pass(adapter, hours, first)

    # Intermediate state: the bytes of f003 are under their final key, the record of f003 is not.
    assert first.calls == [0, 3]
    assert adapter.object_store.exists(bundle_key(3))
    assert adapter.object_store.read_bytes(bundle_key(3)) == payload(3)
    assert set(read_progress(adapter)["files"]) == {bundle_key(0)}

    second = Downloader(tag="second")
    _, result = run_pass(adapter, hours, second)

    assert second.calls == [3, 6, 9]
    assert statuses_by_key(result)[bundle_key(0)] == {"already_done"}
    assert statuses_by_key(result)[bundle_key(3)] == {"downloaded"}
    assert adapter.object_store.read_bytes(bundle_key(3)) == payload(3, "second")
    assert result.status == "raw_complete"


# --- 2.6 a progress file of another policy / cycle / source / schema ------------------------------


def test_changed_source_policy_invalidates_the_progress_of_the_unfinished_pass(tmp_path: Path) -> None:
    adapter = new_adapter(tmp_path)
    first_manifest = run_killed_pass(adapter, [0, 3, 6, 9], Downloader(kill_on_call=3))
    assert set(read_progress(adapter)["files"]) == {bundle_key(0), bundle_key(3)}

    wider_hours = [0, 3, 6, 9, 12]
    second = Downloader(tag="second")
    manifest, result = run_pass(adapter, wider_hours, second)

    assert policy_digest(manifest) != policy_digest(first_manifest)
    assert second.calls == wider_hours
    assert {status for statuses in statuses_by_key(result).values() for status in statuses} == {"downloaded"}
    assert adapter.object_store.read_bytes(bundle_key(0)) == payload(0, "second")
    assert result.status == "raw_complete"


@pytest.mark.parametrize(
    "override",
    [
        pytest.param({"cycle_time": "2026-05-01T06:00:00+00:00"}, id="another-cycle"),
        pytest.param({"source_id": "GFS"}, id="another-source"),
        pytest.param({"schema": "nhms.ifs.download_progress.v0"}, id="another-schema"),
        pytest.param({"source_policy_digest": "0" * 64}, id="another-policy-digest"),
    ],
)
def test_progress_file_of_another_identity_trusts_nothing(tmp_path: Path, override: dict[str, Any]) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6]
    manifest = stage_stored_bundles(adapter, hours, [0, 3])
    write_progress(
        adapter,
        progress_document(
            manifest,
            {bundle_key(0): record_for(payload(0)), bundle_key(3): record_for(payload(3))},
            **override,
        ),
    )
    downloader = Downloader(tag="second")
    adapter.downloader = downloader

    result = adapter.download_plan(manifest)

    assert downloader.calls == hours
    assert {status for statuses in statuses_by_key(result).values() for status in statuses} == {"downloaded"}
    assert result.status == "raw_complete"


# --- 2.7 an unusable progress file --------------------------------------------------------------


def _good_files() -> dict[str, Any]:
    return {bundle_key(0): record_for(payload(0)), bundle_key(3): record_for(payload(3))}


def _valid_text(manifest: Any) -> str:
    return json.dumps(progress_document(manifest, _good_files()))


UNUSABLE_PROGRESS_FILES = {
    "missing": None,
    "empty": lambda manifest: b"",
    "not-json": lambda manifest: b"{not json",
    "not-utf8": lambda manifest: b"\xff\xfe" + _valid_text(manifest).encode("utf-8"),
    "json-list": lambda manifest: json.dumps([progress_document(manifest, _good_files())]).encode(),
    "files-not-a-mapping": lambda manifest: json.dumps(
        progress_document(manifest, [[bundle_key(0), record_for(payload(0))]])
    ).encode(),
    "record-missing-checksum": lambda manifest: json.dumps(
        progress_document(manifest, {**_good_files(), bundle_key(6): {"size_bytes": 10}})
    ).encode(),
    "record-size-as-text": lambda manifest: json.dumps(
        progress_document(
            manifest,
            {**_good_files(), bundle_key(6): {"size_bytes": "10", "checksum": sha256_bytes(b"x")}},
        )
    ).encode(),
    "record-checksum-not-text": lambda manifest: json.dumps(
        progress_document(manifest, {**_good_files(), bundle_key(6): {"size_bytes": 10, "checksum": 7}})
    ).encode(),
    "record-not-a-mapping": lambda manifest: json.dumps(
        progress_document(manifest, {**_good_files(), bundle_key(6): [10, "abc"]})
    ).encode(),
    "deeply-nested": lambda manifest: b"[" * 100000,
    "larger-than-read-limit": lambda manifest: (
        _valid_text(manifest) + " " * (PROGRESS_READ_LIMIT_BYTES + 1)
    ).encode("utf-8"),
}


@pytest.mark.parametrize("variant", list(UNUSABLE_PROGRESS_FILES))
def test_unusable_progress_file_counts_as_absent_and_is_replaced(
    tmp_path: Path,
    variant: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6]
    manifest = stage_stored_bundles(adapter, hours, [0, 3])
    make = UNUSABLE_PROGRESS_FILES[variant]
    if make is not None:
        content = make(manifest)
        adapter.object_store.write_bytes_atomic(PROGRESS_KEY, content)
        if variant == "larger-than-read-limit":
            assert len(content) > PROGRESS_READ_LIMIT_BYTES
            # Apart from its size the file would be trusted.
            assert json.loads(content) == progress_document(manifest, _good_files())
    downloader = Downloader(tag="second")
    adapter.downloader = downloader
    progress_writes = patch_progress_write(monkeypatch)

    result = adapter.download_plan(manifest)

    assert downloader.calls == hours
    assert {status for statuses in statuses_by_key(result).values() for status in statuses} == {"downloaded"}
    assert result.status == "raw_complete"
    # The pass wrote a fresh valid progress file (seen at the store boundary) and deleted it before verification.
    assert json.loads(progress_writes[-1]) == progress_document(
        manifest,
        {bundle_key(hour): record_for(payload(hour, "second")) for hour in hours},
    )
    assert progress_bytes_or_none(adapter) is None


# --- 2.8 a progress-file write error --------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(OSError("disk full"), id="OSError"),
        pytest.param(ObjectStoreError("Failed to write object: disk full"), id="ObjectStoreError"),
    ],
)
def test_progress_file_write_error_keeps_the_download_and_warns_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6, 9]
    progress_writes = patch_progress_write(monkeypatch, on_write=2, error=error)
    downloader = Downloader()

    with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
        manifest, result = run_pass(adapter, hours, downloader)

    assert result.status == "raw_complete"
    assert downloader.calls == hours
    assert statuses_by_key(result) == {bundle_key(hour): {"downloaded"} for hour in hours}
    for hour in hours:
        assert adapter.object_store.read_bytes(bundle_key(hour)) == payload(hour)
    assert row_status(adapter) == "raw_complete"
    warnings = [
        record for record in caplog.records if record.name == ADAPTER_LOGGER and record.levelno >= logging.WARNING
    ]
    assert len(warnings) == 1
    # Recording stopped after the failed write: one good write (first bundle only), one failed, no more.
    assert len(progress_writes) == 2
    assert set(json.loads(progress_writes[0])["files"]) == {bundle_key(0)}
    assert progress_bytes_or_none(adapter) is None


# --- 2.10 / 2.11 / 2.12 end of use (design.md rule 8) --------------------------------------------


def adapter_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == ADAPTER_LOGGER and record.levelno >= logging.WARNING]


def test_download_run_again_after_a_later_stage_failure_fetches_every_bundle(tmp_path: Path) -> None:
    repository = RealUpsertRepository()
    adapter = build_adapter(tmp_path, repository=repository)
    hours = [0, 3, 6]
    _, first = run_pass(adapter, hours, Downloader())
    assert first.status == "raw_complete"
    # The stand-in upsert behaves like met_store's for the statuses involved.
    adapter.build_manifest(CYCLE, forecast_hours=hours)
    assert row_status(adapter) == "raw_complete"
    set_row_status(adapter, "failed_convert")

    manifest = adapter.build_manifest(CYCLE, forecast_hours=hours)
    assert row_status(adapter) == "discovered"
    second = Downloader(tag="second")
    adapter.downloader = second
    result = adapter.download_plan(manifest)

    assert second.calls == hours
    assert [file for file in result.files if file.status == "already_done"] == []
    assert statuses_by_key(result) == {bundle_key(hour): {"downloaded"} for hour in hours}
    assert adapter.object_store.read_bytes(bundle_key(0)) == payload(0, "second")
    assert result.status == "raw_complete"


class InvalidGribDownloader(Downloader):
    """Stores intact bytes that ``verify_manifest`` rejects as INVALID_GRIB (as test_verify_manifest_invalid_grib)."""

    def __call__(self, url: str) -> bytes:
        return b"NOT" + super().__call__(url)


def test_failed_verification_leaves_no_progress_file_and_the_next_pass_fetches_every_bundle(tmp_path: Path) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6]
    first = InvalidGribDownloader()

    _, result = run_pass(adapter, hours, first)

    assert first.calls == hours
    assert result.status == "failed_download"
    assert row_status(adapter) == "failed_download"
    assert all(adapter.object_store.exists(bundle_key(hour)) for hour in hours)
    assert progress_bytes_or_none(adapter) is None

    second = Downloader(tag="second")
    manifest, result = run_pass(adapter, hours, second)

    assert second.calls == hours
    assert statuses_by_key(result) == {bundle_key(hour): {"downloaded"} for hour in hours}
    assert result.status == "raw_complete"
    assert adapter.verify_manifest(manifest).passed


def test_failed_verification_in_the_verify_only_branch_leaves_no_progress_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6]
    invalid = {hour: b"NOT" + payload(hour) for hour in hours}

    # A real earlier pass stores and records every bundle, then is killed at the rule-8 delete
    # (after the last record, before verification): row `downloading`, progress file complete.
    with monkeypatch.context() as patch:
        original_delete = LocalObjectStore.delete

        def delete(self: LocalObjectStore, key_or_uri: str) -> None:
            if key_or_uri == PROGRESS_KEY:
                raise Killed("killed between the last record and verification")
            original_delete(self, key_or_uri)

        patch.setattr(LocalObjectStore, "delete", delete)
        run_killed_pass(adapter, hours, InvalidGribDownloader())
    assert row_status(adapter) == "downloading"
    assert read_progress(adapter)["files"] == {bundle_key(hour): record_for(invalid[hour]) for hour in hours}
    assert all(adapter.object_store.read_bytes(bundle_key(hour)) == invalid[hour] for hour in hours)

    manifest = adapter.build_manifest(CYCLE, forecast_hours=hours)
    assert row_status(adapter) == "discovered"
    trusted_pass = Downloader(tag="second")
    adapter.downloader = trusted_pass
    result = adapter.download_plan(manifest)

    # Every bundle trusted by rule 3 -> the verify-only branch; verification rejects the bytes.
    assert trusted_pass.calls == []
    assert statuses_by_key(result) == {bundle_key(hour): {"already_done"} for hour in hours}
    assert result.status == "failed_download"
    assert row_status(adapter) == "failed_download"
    assert progress_bytes_or_none(adapter) is None

    third = Downloader(tag="third")
    manifest, result = run_pass(adapter, hours, third)

    assert third.calls == hours
    assert statuses_by_key(result) == {bundle_key(hour): {"downloaded"} for hour in hours}
    assert result.status == "raw_complete"
    assert row_status(adapter) == "raw_complete"


def test_progress_file_delete_error_at_completion_keeps_the_pass_and_warns_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6]
    original = LocalObjectStore.delete
    deletes: list[str] = []

    def delete(self: LocalObjectStore, key_or_uri: str) -> None:
        if key_or_uri == PROGRESS_KEY:
            deletes.append(key_or_uri)
            raise ObjectStoreError(f"Failed to delete object {key_or_uri}: permission denied")
        original(self, key_or_uri)

    monkeypatch.setattr(LocalObjectStore, "delete", delete)
    downloader = Downloader()

    with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
        _, result = run_pass(adapter, hours, downloader)

    assert result.status == "raw_complete"
    assert downloader.calls == hours
    assert statuses_by_key(result) == {bundle_key(hour): {"downloaded"} for hour in hours}
    assert result.total_bytes_written == sum(len(payload(hour)) for hour in hours)
    assert row_status(adapter) == "raw_complete"
    assert deletes == [PROGRESS_KEY]
    assert len(adapter_warnings(caplog)) == 1
    # Left over only because the delete failed.
    assert progress_bytes_or_none(adapter) is not None


def test_progress_file_of_an_earlier_pass_is_deleted_at_completion_after_recording_stopped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6, 9]
    run_killed_pass(adapter, hours, Downloader(kill_on_call=3))
    assert set(read_progress(adapter)["files"]) == {bundle_key(0), bundle_key(3)}

    second = Downloader(tag="second")
    with monkeypatch.context() as patch:
        progress_writes = patch_progress_write(patch, on_write=1, error=OSError("disk full"))
        _, result = run_pass(adapter, hours, second)

    # Recording stopped at the first write of this pass, so the earlier pass's file was never rewritten ...
    assert len(progress_writes) == 1
    assert second.calls == [6, 9]
    assert result.status == "raw_complete"
    # ... and it is still deleted before verification.
    assert progress_bytes_or_none(adapter) is None


# --- 2.9 every other status: the progress file is neither read nor written ------------------------


def test_raw_complete_cycle_ignores_a_progress_record_of_untrusted_bytes(tmp_path: Path) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3]
    manifest = adapter.build_manifest(CYCLE, forecast_hours=hours)
    set_row_status(adapter, "raw_complete")
    untrusted = b"GRIB IFS untrusted bytes planted after build_manifest 7777"
    adapter.object_store.write_bytes_atomic(bundle_key(0), untrusted)
    write_progress(adapter, progress_document(manifest, {bundle_key(0): record_for(untrusted)}))
    before = adapter.object_store.read_bytes(PROGRESS_KEY)
    downloader = Downloader(tag="fresh")
    adapter.downloader = downloader

    result = adapter.download_plan(manifest)

    assert downloader.calls == [0, 3]
    assert statuses_by_key(result)[bundle_key(0)] == {"downloaded"}
    assert adapter.object_store.read_bytes(bundle_key(0)) == payload(0, "fresh")
    assert result.status == "raw_complete"
    assert progress_bytes_or_none(adapter) == before


def test_bundle_trusted_through_the_manifest_identity_is_never_recorded(tmp_path: Path) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3, 6]
    adapter.object_store.write_bytes_atomic(bundle_key(0), payload(0))
    manifest = adapter.build_manifest(CYCLE, forecast_hours=hours)
    set_row_status(adapter, "raw_complete")
    first = Downloader(kill_on_call=2)
    adapter.downloader = first

    with pytest.raises(Killed):
        adapter.download_plan(manifest)

    # A was trusted through the manifest identity (not fetched); B stored; killed on C.
    assert first.calls == [3, 6]
    assert adapter.object_store.read_bytes(bundle_key(3)) == payload(3)
    assert progress_bytes_or_none(adapter) is None

    second = Downloader(tag="second")
    manifest = adapter.build_manifest(CYCLE, forecast_hours=hours)
    assert row_status(adapter) == "discovered"
    adapter.downloader = second
    result = adapter.download_plan(manifest)

    assert adapter.object_store.read_bytes(bundle_key(0)) == payload(0, "second")
    assert second.calls == [0, 3, 6]
    assert statuses_by_key(result)[bundle_key(0)] == {"downloaded"}
    assert result.status == "raw_complete"


def test_canonical_ready_cycle_ignores_a_matching_progress_file(tmp_path: Path) -> None:
    adapter = new_adapter(tmp_path)
    hours = [0, 3]
    manifest = stage_stored_bundles(adapter, hours, hours)
    write_progress(
        adapter,
        progress_document(manifest, {bundle_key(hour): record_for(payload(hour)) for hour in hours}),
    )
    set_row_status(adapter, "canonical_ready")
    before = adapter.object_store.read_bytes(PROGRESS_KEY)
    downloader = Downloader(tag="second")
    adapter.downloader = downloader

    result = adapter.download_plan(manifest)

    assert downloader.calls == hours
    assert statuses_by_key(result) == {bundle_key(hour): {"downloaded"} for hour in hours}
    assert len(result.files) == len(hours) * VARIABLES_PER_BUNDLE
    assert progress_bytes_or_none(adapter) == before
