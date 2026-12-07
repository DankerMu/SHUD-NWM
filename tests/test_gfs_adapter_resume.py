"""An interrupted GFS download pass keeps the files it stored (#3550).

A pass of a cycle whose row is absent / ``discovered`` / ``downloading`` / ``failed_download`` records,
per stored raw bundle, its size and sha256 (and the idx selector metadata the fetch produced) in
``raw/gfs/<cycle>/download-progress.json``; the next pass of such a cycle trusts a stored bundle only
when that progress file belongs to the same schema, source, cycle and ``source_policy`` digest and the
bundle's size and sha256 equal its record. Contract:
``openspec/changes/archive/2026-12-07-resume-interrupted-gfs-download``
(design.md rules 1-9, tasks.md 2.1-2.8).

Every command is the production order ``build_manifest(cycle)`` then ``download_plan(manifest)`` with a
repository whose upsert keeps preserved statuses as ``packages/common/met_store.py`` does (the one
exception: the start-state test sets the row after ``build_manifest``). Files come through the
cloud-mirror idx path (s3, an injected downloader serving the ``.idx`` and the Range bytes, the cdo clip
patched by ``tests.test_gfs_adapter._patch_cdo``), so every bundle is the same clipped bytes and
"fetched again" is observed through the downloader's ``.idx`` calls per forecast hour. Counts are per
distinct ``local_key``: every forecast hour is one bundle shared by its variables.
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
from tests.test_gfs_adapter import F000_IDX, _patch_cdo
from tests.test_gfs_adapter_manifest_persistence import RealUpsertRepository

gfs_module = importlib.import_module("workers.data_adapters.gfs_adapter")
GFSAdapter = gfs_module.GFSAdapter
GFSAdapterConfig = gfs_module.GFSAdapterConfig

CYCLE = "2026050700"
CYCLE_ISO = "2026-05-07T00:00:00+00:00"
PROGRESS_KEY = "raw/gfs/2026050700/download-progress.json"
MANIFEST_KEY = "raw/gfs/2026050700/manifest.json"
PROGRESS_SCHEMA = "nhms.gfs.download_progress.v1"
PROGRESS_READ_LIMIT_BYTES = 256 * 1024
ADAPTER_LOGGER = "workers.data_adapters.gfs_adapter"
HOURS = [0, 3, 6, 9]
# What the patched cdo clip writes for every bundle.
CLIPPED = b"GRIB clipped payload"
GRIB_BYTES = bytes(index % 251 for index in range(10_500))
MIRROR_BASE_URLS = {
    "s3": "https://s3.mirror.test/noaa-gfs",
    "gcs": "https://gcs.mirror.test/gfs",
    "azure": "https://azure.mirror.test/gfs",
    "ftpprd": "https://ftpprd.mirror.test/gfs",
}


class Killed(BaseException):
    """Stands in for SIGKILL / the runner's timeout: passes every ``except Exception``."""


@pytest.fixture(autouse=True)
def _gfs_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("GFS_CYCLE_HOURS_UTC", raising=False)
    _patch_cdo(monkeypatch)
    yield


def bundle_key(hour: int) -> str:
    return f"raw/gfs/2026050700/gfs.t00z.pgrb2.0p25.f{hour:03d}.bundle.grib2"


def idx_text(hour: int, *, duplicate_apcp: bool = False) -> str:
    if hour == 0:
        return F000_IDX
    lines = [
        f"1:0:d=2026050700:TMP:2 m above ground:{hour} hour fcst:",
        f"2:1500:d=2026050700:RH:2 m above ground:{hour} hour fcst:",
        f"3:3000:d=2026050700:UGRD:10 m above ground:{hour} hour fcst:",
        f"4:4500:d=2026050700:VGRD:10 m above ground:{hour} hour fcst:",
        f"5:6000:d=2026050700:PRES:surface:{hour} hour fcst:",
        f"6:7500:d=2026050700:APCP:surface:0-{hour} hour acc fcst:",
    ]
    if duplicate_apcp:
        lines.append(f"7:8200:d=2026050700:APCP:surface:0-{hour} hour acc fcst:")
        lines.append(f"8:9000:d=2026050700:DSWRF:surface:0-{hour} hour ave fcst:")
    else:
        lines.append(f"7:9000:d=2026050700:DSWRF:surface:0-{hour} hour ave fcst:")
    return "\n".join(lines)


class Downloader:
    """The injected mirror: serves ``.idx`` and Range bytes; one ``.idx`` GET = one fetched bundle.

    ``kill_on_call``: the n-th ``.idx`` GET raises ``Killed`` (nothing of that bundle is stored).
    ``fail_hour``: the ``.idx`` GET of that hour fails as a network error of the mirror.
    ``missing_hour``: the mirror has no ``.idx`` record for that hour yet (not published).
    """

    def __init__(
        self,
        *,
        kill_on_call: int | None = None,
        fail_hour: int | None = None,
        missing_hour: int | None = None,
        duplicate_apcp: bool = False,
    ) -> None:
        self.kill_on_call = kill_on_call
        self.fail_hour = fail_hour
        self.missing_hour = missing_hour
        self.duplicate_apcp = duplicate_apcp
        self.calls: list[int] = []

    def __call__(self, url: str) -> bytes:
        if "#range=" in url:
            _base, _, range_header = url.partition("#range=")
            start_text, _, end_text = range_header.split("=", 1)[1].partition("-")
            end = int(end_text) + 1 if end_text else len(GRIB_BYTES)
            return GRIB_BYTES[int(start_text) : end]
        match = re.search(r"\.f(\d{3})\.idx$", urlparse(url).path)
        assert match is not None, url
        hour = int(match.group(1))
        self.calls.append(hour)
        if self.kill_on_call is not None and len(self.calls) == self.kill_on_call:
            raise Killed(f"killed while fetching f{hour:03d}")
        if hour == self.fail_hour:
            raise gfs_module.NetworkDownloadError(f"mirror failure for f{hour:03d}", attempts=1)
        if hour == self.missing_hour:
            raise gfs_module.IdxRecordNotFoundError(f"no .idx for f{hour:03d} yet", attempts=1)
        return idx_text(hour, duplicate_apcp=self.duplicate_apcp).encode("utf-8")


def make_adapter(
    store: LocalObjectStore,
    repository: RealUpsertRepository | None,
    downloader: Downloader,
    *,
    forecast_end_hour: int = 9,
    source_backends: tuple[str, ...] = ("s3",),
    mirror_base_urls: dict[str, str] | None = None,
    max_retries: int = 1,
    variables: tuple[str, ...] | None = None,
) -> Any:
    config = GFSAdapterConfig(
        workspace_root=store.root,
        source_backends=source_backends,
        mirror_base_urls=dict(mirror_base_urls or MIRROR_BASE_URLS),
        nomads_min_interval_seconds=0,
        max_retries=max_retries,
        retry_backoff_seconds=(0,),
        forecast_start_hour=0,
        forecast_end_hour=forecast_end_hour,
        forecast_resolution_segments=None,
        max_file_size_bytes=500 * 1024 * 1024,
        **({"variables": variables} if variables is not None else {}),
    )
    return GFSAdapter(
        config=config,
        repository=repository,
        object_store=store,
        downloader=downloader,
        availability_checker=lambda _url: True,
        sleeper=lambda _seconds: None,
    )


def new_adapter(tmp_path: Path, **kwargs: Any) -> Any:
    return make_adapter(LocalObjectStore(tmp_path), RealUpsertRepository(), Downloader(), **kwargs)


def row_status(adapter: Any) -> str:
    (row,) = adapter.repository.cycles.values()
    return row["status"]


def set_row_status(adapter: Any, status: str) -> None:
    (row,) = adapter.repository.cycles.values()
    row["status"] = status


def run_pass(adapter: Any, downloader: Downloader) -> tuple[Any, Any]:
    manifest = adapter.build_manifest(CYCLE)
    adapter.downloader = downloader
    return manifest, adapter.download_plan(manifest)


def run_killed_pass(adapter: Any, downloader: Downloader) -> Any:
    manifest = adapter.build_manifest(CYCLE)
    adapter.downloader = downloader
    with pytest.raises(Killed):
        adapter.download_plan(manifest)
    return manifest


def policy_digest(manifest: Any) -> str:
    # design.md: the digest is the sha256 of the canonical JSON of the manifest's source_policy.
    text = json.dumps(manifest.metadata["source_policy"], sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def read_progress(adapter: Any) -> dict[str, Any]:
    return json.loads(adapter.object_store.read_bytes(PROGRESS_KEY).decode("utf-8"))


def progress_bytes_or_none(adapter: Any) -> bytes | None:
    if not adapter.object_store.exists(PROGRESS_KEY):
        return None
    return adapter.object_store.read_bytes(PROGRESS_KEY)


def record_for(content: bytes, entry_metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    record: dict[str, Any] = {"size_bytes": len(content), "checksum": sha256_bytes(content)}
    if entry_metadata is not None:
        record["entry_metadata"] = entry_metadata
    return record


def progress_document(manifest: Any, files: Any, **overrides: Any) -> dict[str, Any]:
    document = {
        "schema": PROGRESS_SCHEMA,
        "source_id": "gfs",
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


def all_statuses(result: Any) -> set[str]:
    return {file.status for file in result.files}


def stage_stored_bundles(adapter: Any, stored_hours: list[int], content: bytes = CLIPPED) -> Any:
    """A fresh cycle (row ``discovered``) with ``stored_hours`` bundles on disk; returns its manifest."""

    for hour in stored_hours:
        adapter.object_store.write_bytes_atomic(bundle_key(hour), content)
    return adapter.build_manifest(CYCLE)


def stored_manifest(adapter: Any) -> dict[str, Any]:
    return json.loads(adapter.object_store.read_bytes(MANIFEST_KEY).decode("utf-8"))


def selector_metadata_by_key(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Per bundle: the selector keys of its first manifest entry (the entry the fetch annotates)."""

    by_key: dict[str, dict[str, Any]] = {}
    for entry in document["entries"]:
        if entry["local_key"] in by_key:
            continue
        by_key[entry["local_key"]] = {
            name: entry["metadata"][name] for name in ("idx_selectors", "idx_selector") if name in entry["metadata"]
        }
    return by_key


def single_pass_manifest(tmp_path: Path, **kwargs: Any) -> dict[str, Any]:
    """The stored manifest of the same cycle completed in one uninterrupted pass on a separate store."""

    reference = make_adapter(LocalObjectStore(tmp_path / "single-pass"), RealUpsertRepository(), Downloader(), **kwargs)
    downloader = Downloader()
    _manifest, result = run_pass(reference, downloader)
    assert result.status == "raw_complete"
    assert all_statuses(result) == {"downloaded"}
    return stored_manifest(reference)


def patch_progress_write(
    monkeypatch: pytest.MonkeyPatch,
    *,
    on_write: int | None = None,
    error: BaseException | None = None,
) -> list[bytes]:
    """Record the content of every progress-file write; the ``on_write``-th one raises ``error``."""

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


def kill_at_progress_delete(patch: pytest.MonkeyPatch) -> None:
    original_delete = LocalObjectStore.delete

    def delete(self: LocalObjectStore, key_or_uri: str) -> None:
        if key_or_uri == PROGRESS_KEY:
            raise Killed("killed between the last record and verification")
        original_delete(self, key_or_uri)

    patch.setattr(LocalObjectStore, "delete", delete)


def adapter_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == ADAPTER_LOGGER and record.levelno >= logging.WARNING]


def complete_cycle(tmp_path: Path) -> Any:
    adapter = new_adapter(tmp_path)
    downloader = Downloader()
    _manifest, result = run_pass(adapter, downloader)
    assert result.status == "raw_complete"
    assert downloader.calls == HOURS
    assert row_status(adapter) == "raw_complete"
    return adapter


# --- 2.1 / 2.2 resume after an interruption ------------------------------------------------------


@pytest.mark.parametrize("ending", ["killed", "failed"])
def test_resumed_pass_fetches_only_the_bundles_the_interrupted_pass_did_not_store(
    tmp_path: Path,
    ending: str,
) -> None:
    adapter = new_adapter(tmp_path)
    missing = [6, 9]
    if ending == "killed":
        first = Downloader(kill_on_call=3)
        run_killed_pass(adapter, first)
        assert row_status(adapter) == "downloading"
    else:
        first = Downloader(fail_hour=6)
        _manifest, first_result = run_pass(adapter, first)
        assert first_result.status == "failed_download"
        assert row_status(adapter) == "failed_download"
    assert first.calls == [0, 3, 6]
    assert [adapter.object_store.exists(bundle_key(hour)) for hour in HOURS] == [True, True, False, False]

    manifest = adapter.build_manifest(CYCLE)
    assert row_status(adapter) == "discovered"
    second = Downloader()
    adapter.downloader = second
    result = adapter.download_plan(manifest)

    assert second.calls == missing
    assert result.status == "raw_complete"
    assert statuses_by_key(result) == {
        bundle_key(0): {"already_done"},
        bundle_key(3): {"already_done"},
        bundle_key(6): {"downloaded"},
        bundle_key(9): {"downloaded"},
    }
    already_done = [file for file in result.files if file.status == "already_done"]
    assert {file.checksum for file in already_done} == {sha256_bytes(CLIPPED)}
    assert result.total_bytes_written == 2 * len(CLIPPED)
    assert adapter.verify_manifest(manifest).passed
    assert row_status(adapter) == "raw_complete"
    assert progress_bytes_or_none(adapter) is None


def test_unpublished_hour_fails_the_pass_at_once_and_the_next_pass_fetches_only_the_rest(tmp_path: Path) -> None:
    # #3555: no poll inside the command; the files stored before the unpublished hour stay recorded.
    adapter = new_adapter(tmp_path)
    sleeps: list[float] = []
    adapter.sleeper = sleeps.append
    first = Downloader(missing_hour=6)

    manifest, first_result = run_pass(adapter, first)

    assert first_result.status == "failed_download"
    assert (first_result.files[-1].local_key, first_result.files[-1].status, first_result.files[-1].error_code) == (
        bundle_key(6),
        "failed",
        "HTTP_404",
    )
    (row,) = adapter.repository.cycles.values()
    assert (row["status"], row["error_code"], row["retry_count"]) == ("failed_download", "HTTP_404", 0)
    assert sleeps == []
    assert first.calls == [0, 3, 6]
    assert [adapter.object_store.exists(bundle_key(hour)) for hour in HOURS] == [True, True, False, False]
    document = read_progress(adapter)
    assert document["source_policy_digest"] == policy_digest(manifest)
    assert set(document["files"]) == {bundle_key(0), bundle_key(3)}

    second = Downloader()
    _manifest, result = run_pass(adapter, second)

    assert second.calls == [6, 9]
    assert result.status == "raw_complete"
    assert statuses_by_key(result) == {
        bundle_key(0): {"already_done"},
        bundle_key(3): {"already_done"},
        bundle_key(6): {"downloaded"},
        bundle_key(9): {"downloaded"},
    }
    assert row_status(adapter) == "raw_complete"
    assert progress_bytes_or_none(adapter) is None
    assert sleeps == []


def test_killed_pass_leaves_a_progress_file_recording_exactly_the_stored_bundles(tmp_path: Path) -> None:
    reference = selector_metadata_by_key(single_pass_manifest(tmp_path))
    adapter = new_adapter(tmp_path / "resumed")
    manifest = run_killed_pass(adapter, Downloader(kill_on_call=3))

    document = read_progress(adapter)

    files = {}
    for hour in (0, 3):
        stored = adapter.object_store.read_bytes(bundle_key(hour))
        files[bundle_key(hour)] = {
            "size_bytes": len(stored),
            "checksum": hashlib.sha256(stored).hexdigest(),
            "entry_metadata": {"idx_selectors": reference[bundle_key(hour)]["idx_selectors"]},
        }
    assert reference[bundle_key(3)]["idx_selectors"]
    assert document == {
        "schema": PROGRESS_SCHEMA,
        "source_id": "gfs",
        "cycle_time": CYCLE_ISO,
        "source_policy_digest": policy_digest(manifest),
        "files": files,
    }


def test_pass_that_completes_in_one_go_records_every_bundle_and_leaves_no_progress_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = new_adapter(tmp_path)
    progress_writes = patch_progress_write(monkeypatch)

    manifest, result = run_pass(adapter, Downloader())

    assert result.status == "raw_complete"
    assert progress_bytes_or_none(adapter) is None
    assert len(progress_writes) == len(HOURS)
    last = json.loads(progress_writes[-1])
    assert set(last["files"]) == {bundle_key(hour) for hour in HOURS}
    assert last["source_policy_digest"] == policy_digest(manifest)


# --- 2.3 two interruptions ------------------------------------------------------------------------


def test_third_pass_fetches_only_what_neither_interrupted_pass_stored(tmp_path: Path) -> None:
    reference = single_pass_manifest(tmp_path, forecast_end_hour=12)
    adapter = new_adapter(tmp_path / "resumed", forecast_end_hour=12)

    first = Downloader(kill_on_call=2)
    run_killed_pass(adapter, first)
    assert first.calls == [0, 3]

    second = Downloader(kill_on_call=2)
    run_killed_pass(adapter, second)
    assert second.calls == [3, 6]

    third = Downloader()
    manifest, result = run_pass(adapter, third)

    assert third.calls == [6, 9, 12]
    assert result.status == "raw_complete"
    assert statuses_by_key(result) == {
        bundle_key(0): {"already_done"},
        bundle_key(3): {"already_done"},
        bundle_key(6): {"downloaded"},
        bundle_key(9): {"downloaded"},
        bundle_key(12): {"downloaded"},
    }
    assert adapter.verify_manifest(manifest).passed
    assert progress_bytes_or_none(adapter) is None
    # f000's record was carried over by the second pass's rewrite: its selector metadata survives two interruptions.
    assert stored_manifest(adapter) == reference


def test_resumed_pass_killed_before_storing_anything_leaves_progress_file_byte_identical(tmp_path: Path) -> None:
    adapter = new_adapter(tmp_path)
    run_killed_pass(adapter, Downloader(kill_on_call=3))
    before = adapter.object_store.read_bytes(PROGRESS_KEY)

    second = Downloader(kill_on_call=1)
    run_killed_pass(adapter, second)

    assert second.calls == [6]
    assert adapter.object_store.read_bytes(PROGRESS_KEY) == before

    third = Downloader()
    _manifest, result = run_pass(adapter, third)
    assert third.calls == [6, 9]
    assert result.status == "raw_complete"


# --- 2.4 every unfinished start state ----------------------------------------------------------------


@pytest.mark.parametrize("start_state", ["no-row", "discovered", "downloading", "failed_download"])
def test_hand_written_progress_file_of_this_pass_identity_is_trusted(tmp_path: Path, start_state: str) -> None:
    # The row is set after build_manifest (the real upsert would turn every leg into `discovered`).
    adapter = new_adapter(tmp_path)
    manifest = stage_stored_bundles(adapter, [0, 3])
    write_progress(adapter, progress_document(manifest, _good_files()))
    if start_state == "no-row":
        adapter.repository.cycles.clear()
    elif start_state != "discovered":
        set_row_status(adapter, start_state)
    downloader = Downloader()
    adapter.downloader = downloader

    result = adapter.download_plan(manifest)

    assert downloader.calls == [6, 9]
    assert statuses_by_key(result)[bundle_key(0)] == {"already_done"}
    assert statuses_by_key(result)[bundle_key(3)] == {"already_done"}
    assert result.status == "raw_complete"
    assert row_status(adapter) == "raw_complete"
    assert progress_bytes_or_none(adapter) is None


# --- 2.5 / 2.6 everything recorded; selector metadata ---------------------------------------------------


def record_every_bundle_then_kill_before_verification(adapter: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real pass stores and records every bundle and is killed at the rule-8 delete (row `downloading`)."""

    with monkeypatch.context() as patch:
        kill_at_progress_delete(patch)
        run_killed_pass(adapter, Downloader())
    assert row_status(adapter) == "downloading"
    assert set(read_progress(adapter)["files"]) == {bundle_key(hour) for hour in HOURS}


def test_every_bundle_recorded_fetches_nothing_and_deletes_the_progress_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = new_adapter(tmp_path)
    record_every_bundle_then_kill_before_verification(adapter, monkeypatch)

    manifest = adapter.build_manifest(CYCLE)
    assert row_status(adapter) == "discovered"
    downloader = Downloader()
    adapter.downloader = downloader
    result = adapter.download_plan(manifest)

    assert downloader.calls == []
    assert result.status == "raw_complete"
    assert result.total_bytes_written == 0
    assert statuses_by_key(result) == {bundle_key(hour): {"already_done"} for hour in HOURS}
    assert row_status(adapter) == "raw_complete"
    assert progress_bytes_or_none(adapter) is None


@pytest.mark.parametrize(
    "variables",
    [pytest.param(None, id="seven-variable-bundles"), pytest.param(("tmp2m",), id="one-variable-bundles")],
)
def test_resumed_manifest_equals_the_single_pass_manifest_after_fetching_the_rest(
    tmp_path: Path,
    variables: tuple[str, ...] | None,
) -> None:
    reference = single_pass_manifest(tmp_path, variables=variables)
    adapter = new_adapter(tmp_path / "resumed", variables=variables)
    run_killed_pass(adapter, Downloader(kill_on_call=3))

    second = Downloader()
    _manifest, result = run_pass(adapter, second)

    assert second.calls == [6, 9]
    assert statuses_by_key(result)[bundle_key(0)] == {"already_done"}
    assert statuses_by_key(result)[bundle_key(3)] == {"already_done"}
    assert result.status == "raw_complete"
    if variables is not None:
        assert "idx_selector" in selector_metadata_by_key(reference)[bundle_key(3)]
    assert selector_metadata_by_key(stored_manifest(adapter)) == selector_metadata_by_key(reference)
    assert stored_manifest(adapter) == reference


def test_resumed_manifest_equals_the_single_pass_manifest_when_nothing_is_fetched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reference = single_pass_manifest(tmp_path)
    adapter = new_adapter(tmp_path / "resumed")
    record_every_bundle_then_kill_before_verification(adapter, monkeypatch)

    second = Downloader()
    _manifest, result = run_pass(adapter, second)

    assert second.calls == []
    assert result.status == "raw_complete"
    assert all_statuses(result) == {"already_done"}
    assert selector_metadata_by_key(stored_manifest(adapter)) == selector_metadata_by_key(reference)
    assert stored_manifest(adapter) == reference


def test_resumed_manifest_keeps_selectors_when_a_record_check_fails_once_and_nothing_is_stored(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2.6a: the check of f003's record fails for its first manifest entry and succeeds for the next one, so
    # the pass enters the fetch branch although every bundle ends up done; the fetch loop stores nothing.
    reference = single_pass_manifest(tmp_path)
    adapter = new_adapter(tmp_path / "resumed")
    record_every_bundle_then_kill_before_verification(adapter, monkeypatch)
    manifest = adapter.build_manifest(CYCLE)
    assert row_status(adapter) == "discovered"
    downloader = Downloader()
    adapter.downloader = downloader
    original = LocalObjectStore.size_and_checksum
    failed: list[str] = []

    def size_and_checksum(self: LocalObjectStore, key_or_uri: str, **kwargs: Any) -> tuple[int, str]:
        if key_or_uri == bundle_key(3) and not failed:
            failed.append(key_or_uri)
            raise OSError("transient read error")
        return original(self, key_or_uri, **kwargs)

    # Installed after build_manifest, so the injected error is raised inside download_plan.
    monkeypatch.setattr(LocalObjectStore, "size_and_checksum", size_and_checksum)

    result = adapter.download_plan(manifest)

    assert failed == [bundle_key(3)]
    assert downloader.calls == []
    assert all_statuses(result) == {"already_done"}
    assert result.status == "raw_complete"
    assert row_status(adapter) == "raw_complete"
    assert progress_bytes_or_none(adapter) is None
    assert selector_metadata_by_key(stored_manifest(adapter)) == selector_metadata_by_key(reference)
    assert stored_manifest(adapter) == reference


def test_record_without_entry_metadata_is_trusted_and_restores_nothing(tmp_path: Path) -> None:
    adapter = new_adapter(tmp_path)
    manifest = stage_stored_bundles(adapter, [0, 3])
    write_progress(adapter, progress_document(manifest, _good_files()))
    downloader = Downloader()
    adapter.downloader = downloader

    result = adapter.download_plan(manifest)

    assert downloader.calls == [6, 9]
    assert statuses_by_key(result)[bundle_key(0)] == {"already_done"}
    assert result.status == "raw_complete"
    selectors = selector_metadata_by_key(stored_manifest(adapter))
    assert selectors[bundle_key(0)] == {}
    assert selectors[bundle_key(3)] == {}
    assert selectors[bundle_key(6)]["idx_selectors"]
    assert selectors[bundle_key(9)]["idx_selectors"]


# --- 2.7 not trusted -> fetched again and overwritten, no exception ------------------------------------


OTHER_BYTES_SAME_SIZE = b"X" * len(CLIPPED)


@pytest.mark.parametrize(
    "case",
    ["no-record", "other-size", "other-sha256-same-size", "bytes-changed-after-record", "file-missing"],
)
def test_bundle_without_a_matching_record_is_fetched_again_and_the_others_stay_done(
    tmp_path: Path,
    case: str,
) -> None:
    adapter = new_adapter(tmp_path)
    run_killed_pass(adapter, Downloader(kill_on_call=3))
    document = read_progress(adapter)
    assert set(document["files"]) == {bundle_key(0), bundle_key(3)}
    if case == "no-record":
        target = 6
        adapter.object_store.write_bytes_atomic(bundle_key(6), OTHER_BYTES_SAME_SIZE)
    else:
        target = 0
        record = document["files"][bundle_key(0)]
        if case == "other-size":
            record["size_bytes"] += 1
        elif case == "other-sha256-same-size":
            record["checksum"] = sha256_bytes(OTHER_BYTES_SAME_SIZE)
        elif case == "bytes-changed-after-record":
            adapter.object_store.write_bytes_atomic(bundle_key(0), OTHER_BYTES_SAME_SIZE)
        else:
            adapter.object_store.delete(bundle_key(0))
        write_progress(adapter, document)

    second = Downloader()
    _manifest, result = run_pass(adapter, second)

    assert second.calls == sorted({target, 6, 9})
    assert statuses_by_key(result)[bundle_key(target)] == {"downloaded"}
    assert statuses_by_key(result)[bundle_key(3)] == {"already_done"}
    assert adapter.object_store.read_bytes(bundle_key(target)) == CLIPPED
    assert result.status == "raw_complete"


def _good_files() -> dict[str, Any]:
    return {bundle_key(0): record_for(CLIPPED), bundle_key(3): record_for(CLIPPED)}


def _with_record(manifest: Any, record: Any) -> bytes:
    return json.dumps(progress_document(manifest, {**_good_files(), bundle_key(6): record})).encode()


SELECTORS = {"tmp2m": {"idx_record_number": 1}}
UNUSABLE_PROGRESS_FILES = {
    "missing": None,
    "empty": lambda manifest: b"",
    "not-json": lambda manifest: b"{not json",
    "not-utf8": lambda manifest: b"\xff\xfe" + json.dumps(progress_document(manifest, _good_files())).encode(),
    "not-an-object": lambda manifest: json.dumps([progress_document(manifest, _good_files())]).encode(),
    "deeply-nested": lambda manifest: b"[" * 100000,
    "larger-than-read-limit": lambda manifest: (
        json.dumps(progress_document(manifest, _good_files())) + " " * (PROGRESS_READ_LIMIT_BYTES + 1)
    ).encode("utf-8"),
    "ifs-schema": lambda manifest: json.dumps(
        progress_document(manifest, _good_files(), schema="nhms.ifs.download_progress.v1")
    ).encode(),
    "another-schema": lambda manifest: json.dumps(
        progress_document(manifest, _good_files(), schema="nhms.gfs.download_progress.v0")
    ).encode(),
    "another-source": lambda manifest: json.dumps(progress_document(manifest, _good_files(), source_id="IFS")).encode(),
    "another-cycle": lambda manifest: json.dumps(
        progress_document(manifest, _good_files(), cycle_time="2026-05-07T06:00:00+00:00")
    ).encode(),
    "another-policy-digest": lambda manifest: json.dumps(
        progress_document(manifest, _good_files(), source_policy_digest="0" * 64)
    ).encode(),
    "files-not-a-mapping": lambda manifest: json.dumps(
        progress_document(manifest, [[bundle_key(0), record_for(CLIPPED)]])
    ).encode(),
    "record-not-a-mapping": lambda manifest: _with_record(manifest, [20, "abc"]),
    "record-missing-checksum": lambda manifest: _with_record(manifest, {"size_bytes": 20}),
    "record-size-as-text": lambda manifest: _with_record(manifest, {"size_bytes": "20", "checksum": "ab"}),
    "record-checksum-not-text": lambda manifest: _with_record(manifest, {"size_bytes": 20, "checksum": 7}),
    "entry-metadata-not-an-object": lambda manifest: _with_record(manifest, record_for(CLIPPED, [SELECTORS])),
    "entry-metadata-foreign-key": lambda manifest: _with_record(
        manifest, record_for(CLIPPED, {"idx_selectors": SELECTORS, "bundle": {"variables": ["tmp2m"]}})
    ),
    "selector-not-an-object": lambda manifest: _with_record(manifest, record_for(CLIPPED, {"idx_selectors": "x"})),
    "single-selector-not-an-object": lambda manifest: _with_record(
        manifest, record_for(CLIPPED, {"idx_selector": ["x"]})
    ),
}


@pytest.mark.parametrize("variant", list(UNUSABLE_PROGRESS_FILES))
def test_unusable_progress_file_counts_as_absent(
    tmp_path: Path,
    variant: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = new_adapter(tmp_path)
    # The records describe the bytes on disk, so only the progress file's usability decides.
    manifest = stage_stored_bundles(adapter, [0, 3])
    make = UNUSABLE_PROGRESS_FILES[variant]
    if make is not None:
        content = make(manifest)
        adapter.object_store.write_bytes_atomic(PROGRESS_KEY, content)
        if variant == "larger-than-read-limit":
            assert len(content) > PROGRESS_READ_LIMIT_BYTES
            assert json.loads(content) == progress_document(manifest, _good_files())
    downloader = Downloader()
    adapter.downloader = downloader
    progress_writes = patch_progress_write(monkeypatch)

    result = adapter.download_plan(manifest)

    assert downloader.calls == HOURS
    assert all_statuses(result) == {"downloaded"}
    assert result.status == "raw_complete"
    assert progress_bytes_or_none(adapter) is None
    assert len(progress_writes) == len(HOURS)
    assert set(json.loads(progress_writes[-1])["files"]) == {bundle_key(hour) for hour in HOURS}


def test_valid_entry_metadata_with_both_selector_keys_is_trusted(tmp_path: Path) -> None:
    # Positive control for the entry_metadata variants above.
    adapter = new_adapter(tmp_path)
    manifest = stage_stored_bundles(adapter, [0, 3])
    metadata = {"idx_selectors": SELECTORS, "idx_selector": SELECTORS["tmp2m"]}
    write_progress(
        adapter,
        progress_document(manifest, {bundle_key(0): record_for(CLIPPED), bundle_key(3): record_for(CLIPPED, metadata)}),
    )
    downloader = Downloader()
    adapter.downloader = downloader

    result = adapter.download_plan(manifest)

    assert downloader.calls == [6, 9]
    assert result.status == "raw_complete"
    assert selector_metadata_by_key(stored_manifest(adapter))[bundle_key(3)] == metadata


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"source_backends": ("s3", "gcs")}, id="source-backends"),
        pytest.param(
            {"mirror_base_urls": {**MIRROR_BASE_URLS, "s3": "https://other.mirror.test/gfs"}}, id="mirror-urls"
        ),
        pytest.param({"variables": ("tmp2m", "rh2m", "u10m", "v10m", "pressfc", "apcp")}, id="variables"),
        pytest.param({"forecast_end_hour": 12}, id="hours"),
        pytest.param({"max_retries": 2}, id="max-retries"),
    ],
)
def test_changed_source_policy_trusts_nothing_of_the_unfinished_pass(tmp_path: Path, change: dict[str, Any]) -> None:
    store = LocalObjectStore(tmp_path)
    repository = RealUpsertRepository()
    first_manifest = run_killed_pass(make_adapter(store, repository, Downloader()), Downloader(kill_on_call=3))
    assert set(read_progress_from(store)["files"]) == {bundle_key(0), bundle_key(3)}

    rebuilt = make_adapter(store, repository, Downloader(), **change)
    second = Downloader()
    manifest, result = run_pass(rebuilt, second)

    assert policy_digest(manifest) != policy_digest(first_manifest)
    hours = [0, 3, 6, 9, 12] if change.get("forecast_end_hour") == 12 else HOURS
    assert second.calls == hours
    assert all_statuses(result) == {"downloaded"}
    assert result.status == "raw_complete"


def read_progress_from(store: LocalObjectStore) -> dict[str, Any]:
    return json.loads(store.read_bytes(PROGRESS_KEY).decode("utf-8"))


# --- 2.8 lifecycle and failure handling -----------------------------------------------------------------


def test_crash_between_storing_a_bundle_and_recording_it_fetches_that_bundle_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = new_adapter(tmp_path)
    first = Downloader()
    with monkeypatch.context() as patch:
        patch_progress_write(patch, on_write=2, error=Killed("killed while recording f003"))
        run_killed_pass(adapter, first)

    assert first.calls == [0, 3]
    assert adapter.object_store.read_bytes(bundle_key(3)) == CLIPPED
    assert set(read_progress(adapter)["files"]) == {bundle_key(0)}

    second = Downloader()
    _manifest, result = run_pass(adapter, second)

    assert second.calls == [3, 6, 9]
    assert statuses_by_key(result)[bundle_key(0)] == {"already_done"}
    assert statuses_by_key(result)[bundle_key(3)] == {"downloaded"}
    assert result.status == "raw_complete"


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(OSError("disk full"), id="OSError"),
        pytest.param(ObjectStoreError("Failed to write object: disk full"), id="ObjectStoreError"),
    ],
)
def test_progress_write_error_keeps_the_download_and_warns_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    adapter = new_adapter(tmp_path)
    progress_writes = patch_progress_write(monkeypatch, on_write=2, error=error)
    downloader = Downloader()

    with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
        _manifest, result = run_pass(adapter, downloader)

    assert result.status == "raw_complete"
    assert downloader.calls == HOURS
    assert all_statuses(result) == {"downloaded"}
    for hour in HOURS:
        assert adapter.object_store.read_bytes(bundle_key(hour)) == CLIPPED
    assert row_status(adapter) == "raw_complete"
    warnings = adapter_warnings(caplog)
    assert len(warnings) == 1
    assert "download progress file" in warnings[0].getMessage()
    # One good write (first bundle), one failed, no more.
    assert len(progress_writes) == 2
    assert set(json.loads(progress_writes[0])["files"]) == {bundle_key(0)}
    assert progress_bytes_or_none(adapter) is None


def test_progress_delete_error_keeps_the_pass_and_warns_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    adapter = new_adapter(tmp_path)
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
        _manifest, result = run_pass(adapter, downloader)

    assert result.status == "raw_complete"
    assert downloader.calls == HOURS
    assert all_statuses(result) == {"downloaded"}
    assert row_status(adapter) == "raw_complete"
    assert deletes == [PROGRESS_KEY]
    warnings = adapter_warnings(caplog)
    assert len(warnings) == 1
    assert "download progress file" in warnings[0].getMessage()
    assert progress_bytes_or_none(adapter) is not None


def test_progress_file_is_deleted_at_completion_after_recording_stopped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = new_adapter(tmp_path)
    run_killed_pass(adapter, Downloader(kill_on_call=3))
    assert set(read_progress(adapter)["files"]) == {bundle_key(0), bundle_key(3)}

    second = Downloader()
    with monkeypatch.context() as patch:
        progress_writes = patch_progress_write(patch, on_write=1, error=OSError("disk full"))
        _manifest, result = run_pass(adapter, second)

    assert len(progress_writes) == 1
    assert second.calls == [6, 9]
    assert result.status == "raw_complete"
    assert progress_bytes_or_none(adapter) is None


def test_raw_complete_cycle_ignores_a_progress_record_of_untrusted_bytes(tmp_path: Path) -> None:
    adapter = complete_cycle(tmp_path)
    manifest = adapter.build_manifest(CYCLE)
    assert row_status(adapter) == "raw_complete"
    untrusted = b"GRIB untrusted bytes planted after build_manifest"
    adapter.object_store.write_bytes_atomic(bundle_key(0), untrusted)
    write_progress(adapter, progress_document(manifest, {bundle_key(0): record_for(untrusted)}))
    before = adapter.object_store.read_bytes(PROGRESS_KEY)
    downloader = Downloader()
    adapter.downloader = downloader

    result = adapter.download_plan(manifest)

    assert downloader.calls == [0]
    assert statuses_by_key(result)[bundle_key(0)] == {"downloaded"}
    assert adapter.object_store.read_bytes(bundle_key(0)) == CLIPPED
    assert result.status == "raw_complete"
    assert progress_bytes_or_none(adapter) == before


def test_raw_complete_cycle_with_nothing_to_download_leaves_a_matching_progress_file_alone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2.8a: the raw_complete early return of the nothing-to-download branch neither writes nor deletes.
    adapter = complete_cycle(tmp_path)
    manifest = adapter.build_manifest(CYCLE)
    assert row_status(adapter) == "raw_complete"
    write_progress(adapter, progress_document(manifest, {bundle_key(hour): record_for(CLIPPED) for hour in HOURS}))
    before = adapter.object_store.read_bytes(PROGRESS_KEY)
    progress_writes = patch_progress_write(monkeypatch)
    downloader = Downloader()
    adapter.downloader = downloader

    result = adapter.download_plan(manifest)

    assert result.status == "already_done"
    assert downloader.calls == []
    assert progress_bytes_or_none(adapter) == before
    assert progress_writes == []


def test_untrusted_record_restores_none_of_its_selector_metadata(tmp_path: Path) -> None:
    # 2.8b: f000's bytes changed after its record, and the record carries `idx_selectors["zz_planted"]`, a key
    # neither the fetch nor the #3567 distribution writes (a planted `idx_selector` would now be overwritten by
    # the distribution and prove nothing); fetched again, the manifest must not carry anything from that record.
    reference = single_pass_manifest(tmp_path)
    assert "zz_planted" not in selector_metadata_by_key(reference)[bundle_key(0)]["idx_selectors"]
    adapter = new_adapter(tmp_path / "resumed")
    run_killed_pass(adapter, Downloader(kill_on_call=3))
    document = read_progress(adapter)
    document["files"][bundle_key(0)]["entry_metadata"]["idx_selectors"]["zz_planted"] = {"step_range": "planted"}
    write_progress(adapter, document)
    adapter.object_store.write_bytes_atomic(bundle_key(0), OTHER_BYTES_SAME_SIZE)

    second = Downloader()
    _manifest, result = run_pass(adapter, second)

    assert second.calls == [0, 6, 9]
    assert statuses_by_key(result)[bundle_key(0)] == {"downloaded"}
    assert statuses_by_key(result)[bundle_key(3)] == {"already_done"}
    assert result.status == "raw_complete"
    assert selector_metadata_by_key(stored_manifest(adapter)) == selector_metadata_by_key(reference)
    assert stored_manifest(adapter) == reference


def test_bundle_trusted_through_the_manifest_identity_is_never_recorded(tmp_path: Path) -> None:
    adapter = complete_cycle(tmp_path)
    # A (f000) stays as the completed manifest recorded it; B (f003) and C (f006) are missing.
    adapter.object_store.delete(bundle_key(3))
    adapter.object_store.delete(bundle_key(6))
    manifest = adapter.build_manifest(CYCLE)
    assert row_status(adapter) == "raw_complete"
    first = Downloader(kill_on_call=2)
    adapter.downloader = first

    with pytest.raises(Killed):
        adapter.download_plan(manifest)

    # A and f009 were trusted through the manifest identity (not fetched); B stored; killed on C.
    assert first.calls == [3, 6]
    assert adapter.object_store.read_bytes(bundle_key(3)) == CLIPPED
    assert progress_bytes_or_none(adapter) is None

    manifest = adapter.build_manifest(CYCLE)
    assert row_status(adapter) == "discovered"
    second = Downloader()
    adapter.downloader = second
    result = adapter.download_plan(manifest)

    assert second.calls == HOURS
    assert all_statuses(result) == {"downloaded"}
    assert result.status == "raw_complete"


def test_canonical_ready_cycle_ignores_a_matching_progress_file(tmp_path: Path) -> None:
    adapter = complete_cycle(tmp_path)
    set_row_status(adapter, "canonical_ready")
    manifest = adapter.build_manifest(CYCLE)
    assert row_status(adapter) == "canonical_ready"
    write_progress(adapter, progress_document(manifest, {bundle_key(hour): record_for(CLIPPED) for hour in HOURS}))
    before = adapter.object_store.read_bytes(PROGRESS_KEY)
    downloader = Downloader()
    adapter.downloader = downloader

    result = adapter.download_plan(manifest)

    # What the unmodified adapter does: one fetch per distinct local_key.
    assert downloader.calls == HOURS
    assert all_statuses(result) == {"downloaded"}
    assert progress_bytes_or_none(adapter) == before


def test_download_run_again_after_a_later_stage_failure_fetches_every_bundle(tmp_path: Path) -> None:
    adapter = complete_cycle(tmp_path)
    assert progress_bytes_or_none(adapter) is None
    set_row_status(adapter, "failed_convert")

    manifest = adapter.build_manifest(CYCLE)
    assert row_status(adapter) == "discovered"
    second = Downloader()
    adapter.downloader = second
    result = adapter.download_plan(manifest)

    assert second.calls == HOURS
    assert all_statuses(result) == {"downloaded"}
    assert result.status == "raw_complete"


def patch_checksum_failure(patch: pytest.MonkeyPatch) -> None:
    """``verify_manifest`` checksums every raw bundle; make that read fail (VERIFY_IO_ERROR)."""

    original = LocalObjectStore.checksum

    def checksum(self: LocalObjectStore, key_or_uri: str) -> str:
        if key_or_uri.endswith(".bundle.grib2"):
            raise OSError("read error during verification")
        return original(self, key_or_uri)

    patch.setattr(LocalObjectStore, "checksum", checksum)


def test_failed_verification_leaves_no_progress_file_and_the_next_pass_fetches_every_bundle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = new_adapter(tmp_path)
    manifest = adapter.build_manifest(CYCLE)
    first = Downloader()
    adapter.downloader = first
    with monkeypatch.context() as patch:
        patch_checksum_failure(patch)
        result = adapter.download_plan(manifest)

    assert first.calls == HOURS
    assert result.status == "failed_download"
    assert row_status(adapter) == "failed_download"
    assert all(adapter.object_store.exists(bundle_key(hour)) for hour in HOURS)
    assert progress_bytes_or_none(adapter) is None

    second = Downloader()
    _manifest, result = run_pass(adapter, second)

    assert second.calls == HOURS
    assert all_statuses(result) == {"downloaded"}
    assert result.status == "raw_complete"


def test_failed_verification_in_the_nothing_to_download_branch_leaves_no_progress_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = new_adapter(tmp_path)
    record_every_bundle_then_kill_before_verification(adapter, monkeypatch)

    manifest = adapter.build_manifest(CYCLE)
    trusted_pass = Downloader()
    adapter.downloader = trusted_pass
    with monkeypatch.context() as patch:
        patch_checksum_failure(patch)
        result = adapter.download_plan(manifest)

    assert trusted_pass.calls == []
    assert all_statuses(result) == {"already_done"}
    assert result.status == "failed_download"
    assert row_status(adapter) == "failed_download"
    assert progress_bytes_or_none(adapter) is None

    third = Downloader()
    _manifest, result = run_pass(adapter, third)

    assert third.calls == HOURS
    assert all_statuses(result) == {"downloaded"}
    assert result.status == "raw_complete"


def test_uninterrupted_pass_result_and_manifest_do_not_depend_on_the_progress_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = new_adapter(tmp_path / "recorded")
    recorded_manifest, recorded_result = run_pass(recorded, Downloader())
    assert progress_bytes_or_none(recorded) is None

    unrecorded = new_adapter(tmp_path / "unrecorded")
    with monkeypatch.context() as patch:
        patch_progress_write(patch, on_write=1, error=OSError("disk full"))
        unrecorded_manifest, unrecorded_result = run_pass(unrecorded, Downloader())

    assert recorded_result.status == "raw_complete"
    assert recorded_result == unrecorded_result
    assert recorded.repository.cycles == unrecorded.repository.cycles
    assert stored_manifest(recorded) == stored_manifest(unrecorded)
    assert recorded_manifest.as_dict() == unrecorded_manifest.as_dict()


# --- cost (tasks.md 1.5) ----------------------------------------------------------------------------------


def test_progress_file_of_a_default_57_bundle_cycle_stays_below_half_the_read_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = new_adapter(tmp_path, forecast_end_hour=168)
    progress_writes = patch_progress_write(monkeypatch)
    # Duplicate cumulative APCP records: every bundle but f000 carries the longest selector warning.
    _manifest, result = run_pass(adapter, Downloader(duplicate_apcp=True))

    assert result.status == "raw_complete"
    assert len(progress_writes) == 57
    last = json.loads(progress_writes[-1])
    assert len(last["files"]) == 57
    assert last["files"][bundle_key(168)]["entry_metadata"]["idx_selectors"]["apcp"]["selector_warning"]
    assert len(progress_writes[-1]) < PROGRESS_READ_LIMIT_BYTES // 2
