"""A ``raw_complete`` GFS cycle keeps its manifest until its content changes (#3551).

Contract: ``openspec/changes/archive/2026-12-07-keep-raw-complete-manifest-until-content-changes``
(design.md rules 1-3
and 5, the case table; tasks.md 2.1-2.10). One "command" is the production order of
``workers/data_adapters/cli.py``: ``build_manifest(cycle)`` then ``download_plan(manifest)``, on the
same adapter configuration, with a repository whose upsert keeps ``raw_complete`` as
``packages/common/met_store.py`` does. Files are fetched through the cloud-mirror idx path (s3 only,
injected downloader serving the ``.idx`` and the Range bytes, the cdo clip patched by
``tests.test_gfs_adapter._patch_cdo``), so the completing pass stores ``idx_selectors`` in the
manifest. The object store is a ``LocalObjectStore`` under ``tmp_path``; the manifest file is found
through ``LocalObjectStore.resolve_path`` and ``stat``-ed.

"Not replaced" pins the manifest's mtime to a sentinel before the "before" snapshot: two atomic
replaces in a row can hand the original inode back on ext4, with a coarse mtime, so the inode alone
does not prove that nothing was written.
"""

from __future__ import annotations

import importlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from packages.common.met_store import MetStoreError
from packages.common.object_store import LocalObjectStore, ObjectStoreError, sha256_bytes
from packages.common.status_vocab import CYCLE_UPSERT_PRESERVED
from tests.test_gfs_adapter import F000_IDX, FakeMetRepository, _patch_cdo

gfs_module = importlib.import_module("workers.data_adapters.gfs_adapter")
GFSAdapter = gfs_module.GFSAdapter
GFSAdapterConfig = gfs_module.GFSAdapterConfig

CYCLE = "2026050700"
MANIFEST_KEY = "raw/gfs/2026050700/manifest.json"
HOURS = [0, 3, 6]
SENTINEL_MTIME_NS = 1_000_000_000 * 1_000_000_000
# What the patched cdo clip writes for every bundle: the upstream bytes of every fetched file.
CLIPPED = b"GRIB clipped payload"
GRIB_BYTES = bytes(index % 251 for index in range(10_500))


@pytest.fixture(autouse=True)
def _gfs_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GFS_CYCLE_HOURS_UTC", raising=False)
    _patch_cdo(monkeypatch)


class RealUpsertRepository(FakeMetRepository):
    """``upsert_forecast_cycle`` like ``packages/common/met_store.py``: preserved statuses survive the upsert.

    ``upserts`` records the arguments of every call, as the adapter passed them.
    """

    def __init__(self) -> None:
        super().__init__()
        self.upserts: list[dict[str, Any]] = []

    def upsert_forecast_cycle(self, **kwargs: Any) -> dict[str, Any]:
        self.upserts.append(dict(kwargs))
        existing = self.cycles.get((kwargs["source_id"], kwargs["cycle_time"]))
        if existing is not None and existing.get("status") in CYCLE_UPSERT_PRESERVED:
            kwargs = {**kwargs, "status": existing["status"]}
        return super().upsert_forecast_cycle(**kwargs)


class CycleReadFailsRepository(RealUpsertRepository):
    """The cycle read fails the way ``PsycopgMetStore.get_forecast_cycle`` does: ``MetStoreError``."""

    def get_forecast_cycle(self, **kwargs: Any) -> dict[str, Any] | None:
        raise MetStoreError("cycle read failed")


def idx_text(hour: int) -> str:
    if hour == 0:
        return F000_IDX
    return "\n".join(
        [
            f"1:0:d=2026050700:TMP:2 m above ground:{hour} hour fcst:",
            f"2:1500:d=2026050700:RH:2 m above ground:{hour} hour fcst:",
            f"3:3000:d=2026050700:UGRD:10 m above ground:{hour} hour fcst:",
            f"4:4500:d=2026050700:VGRD:10 m above ground:{hour} hour fcst:",
            f"5:6000:d=2026050700:PRES:surface:{hour} hour fcst:",
            f"6:7500:d=2026050700:APCP:surface:0-{hour} hour acc fcst:",
            f"7:9000:d=2026050700:DSWRF:surface:0-{hour} hour ave fcst:",
        ]
    )


class Mirror:
    """The injected downloader: serves the ``.idx`` and Range bytes; one ``.idx`` GET = one fetched file."""

    def __init__(self) -> None:
        self.calls: list[int] = []

    def __call__(self, url: str) -> bytes:
        if "#range=" in url:
            _base, _, range_header = url.partition("#range=")
            start_text, _, end_text = range_header.split("=", 1)[1].partition("-")
            end = int(end_text) + 1 if end_text else len(GRIB_BYTES)
            return GRIB_BYTES[int(start_text) : end]
        assert url.endswith(".idx"), url
        match = re.search(r"\.f(\d{3})\.idx$", urlparse(url).path)
        assert match is not None, url
        hour = int(match.group(1))
        self.calls.append(hour)
        return idx_text(hour).encode("utf-8")


@dataclass(frozen=True)
class CountingObjectStore(LocalObjectStore):
    writes: list[str] = field(default_factory=list)

    def write_bytes_atomic(self, key_or_uri: str, content: bytes) -> str:
        self.writes.append(self.normalize_key(key_or_uri))
        return super().write_bytes_atomic(key_or_uri, content)


@dataclass(frozen=True)
class ManifestExistsFailsObjectStore(LocalObjectStore):
    def exists(self, key_or_uri: str) -> bool:
        if self.normalize_key(key_or_uri) == MANIFEST_KEY:
            raise ObjectStoreError("exists failed for the manifest")
        return super().exists(key_or_uri)


def make_adapter(
    store: LocalObjectStore,
    repository: RealUpsertRepository | None,
    mirror: Mirror,
    *,
    forecast_end_hour: int = 6,
) -> Any:
    config = GFSAdapterConfig(
        workspace_root=store.root,
        source_backends=("s3",),
        poll_interval_seconds=0,
        nomads_min_interval_seconds=0,
        max_wait_seconds=0,
        max_retries=1,
        retry_backoff_seconds=(0,),
        forecast_start_hour=0,
        forecast_end_hour=forecast_end_hour,
        forecast_resolution_segments=None,
    )
    return GFSAdapter(
        config=config,
        repository=repository,
        object_store=store,
        downloader=mirror,
        availability_checker=lambda _url: True,
        sleeper=lambda _seconds: None,
    )


def run_command(adapter: Any) -> tuple[Any, Any]:
    manifest = adapter.build_manifest(CYCLE)
    return manifest, adapter.download_plan(manifest)


def complete_cycle(tmp_path: Path) -> tuple[Any, RealUpsertRepository, Mirror]:
    repository = RealUpsertRepository()
    mirror = Mirror()
    adapter = make_adapter(LocalObjectStore(tmp_path), repository, mirror)
    _manifest, result = run_command(adapter)
    assert result.status == "raw_complete"
    assert sorted(mirror.calls) == HOURS
    assert row(repository)["status"] == "raw_complete"
    mirror.calls.clear()
    return adapter, repository, mirror


def row(repository: RealUpsertRepository) -> dict[str, Any]:
    (cycle_row,) = repository.cycles.values()
    return cycle_row


def bundle_key(adapter: Any, hour: int) -> str:
    return f"raw/gfs/2026050700/{adapter.raw_bundle_filename(gfs_module.parse_cycle_time(CYCLE), hour)}"


def manifest_path(adapter: Any) -> Path:
    return adapter.object_store.resolve_path(MANIFEST_KEY)


def pin_manifest_mtime(adapter: Any) -> None:
    os.utime(manifest_path(adapter), ns=(SENTINEL_MTIME_NS, SENTINEL_MTIME_NS))


def manifest_snapshot(adapter: Any) -> tuple[int, int, bytes]:
    path = manifest_path(adapter)
    stat_result = os.stat(path, follow_symlinks=False)
    return stat_result.st_ino, stat_result.st_mtime_ns, path.read_bytes()


def stored_manifest(adapter: Any) -> dict[str, Any]:
    return json.loads(adapter.object_store.read_bytes(MANIFEST_KEY).decode("utf-8"))


def stored_observation(adapter: Any, key: str) -> dict[str, Any]:
    identity = stored_manifest(adapter)["metadata"]["source_object_identity"]
    observation = identity["raw_entry_observation_digest_by_key"][key]
    return {name: observation[name] for name in ("status", "checksum", "size_bytes")}


def disk_observation(adapter: Any, key: str) -> dict[str, Any]:
    content = adapter.object_store.read_bytes(key)
    return {"status": "present", "checksum": sha256_bytes(content), "size_bytes": len(content)}


def stored_selector_keys(adapter: Any) -> set[str]:
    return {
        entry["local_key"] for entry in stored_manifest(adapter)["entries"] if entry["metadata"].get("idx_selectors")
    }


def metadata_without_identity(document: dict[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in document["metadata"].items() if name != "source_object_identity"}


def statuses_by_key(result: Any) -> dict[str, set[str]]:
    by_key: dict[str, set[str]] = {}
    for file in result.files:
        by_key.setdefault(file.local_key, set()).add(file.status)
    return by_key


def assert_replaced(adapter: Any, before: tuple[int, int, bytes]) -> None:
    after = manifest_snapshot(adapter)
    assert after[0] != before[0]
    assert after[1] != SENTINEL_MTIME_NS


# --- new behaviour (red against the unmodified adapter) ------------------------------------------


def test_2_1_raw_file_changed_after_completion_is_fetched_again(tmp_path: Path) -> None:
    adapter, repository, mirror = complete_cycle(tmp_path)
    changed = bundle_key(adapter, 3)
    assert adapter.object_store.read_bytes(changed) == CLIPPED
    tampered = b"X" * len(CLIPPED)
    adapter.object_store.write_bytes_atomic(changed, tampered)

    _manifest, result = run_command(adapter)

    assert result.status != "already_done"
    assert result.status == "raw_complete"
    assert mirror.calls == [3]
    assert statuses_by_key(result) == {
        bundle_key(adapter, 0): {"already_done"},
        changed: {"downloaded"},
        bundle_key(adapter, 6): {"already_done"},
    }
    assert adapter.object_store.read_bytes(changed) == CLIPPED
    assert row(repository)["status"] == "raw_complete"
    assert stored_observation(adapter, changed) == {
        "status": "present",
        "checksum": sha256_bytes(CLIPPED),
        "size_bytes": len(CLIPPED),
    }


def test_2_2_unchanged_complete_cycle_is_already_done_and_manifest_is_not_replaced(tmp_path: Path) -> None:
    adapter, repository, mirror = complete_cycle(tmp_path)
    all_bundles = {bundle_key(adapter, hour) for hour in HOURS}
    assert stored_selector_keys(adapter) == all_bundles
    pin_manifest_mtime(adapter)
    before = manifest_snapshot(adapter)

    _manifest, result = run_command(adapter)

    assert result.status == "already_done"
    assert mirror.calls == []
    assert row(repository)["status"] == "raw_complete"
    after = manifest_snapshot(adapter)
    assert after[0] == before[0]
    assert after[1] == before[1]
    assert after[2] == before[2]
    assert stored_selector_keys(adapter) == all_bundles


def test_2_2_build_on_complete_cycle_still_upserts_the_row_and_returns_the_full_manifest(tmp_path: Path) -> None:
    # design.md rule 2: skipping the write skips nothing else -- same upsert, same returned manifest.
    repository = RealUpsertRepository()
    adapter = make_adapter(LocalObjectStore(tmp_path), repository, Mirror())
    first = adapter.build_manifest(CYCLE)
    # Snapshot before download_plan: the download adds idx selectors to the in-memory entries.
    first_document = json.loads(json.dumps(first.as_dict()))
    assert adapter.download_plan(first).status == "raw_complete"
    assert row(repository)["status"] == "raw_complete"
    upserts_before = len(repository.upserts)
    upsert_calls_before = repository.cycle_upsert_calls
    pin_manifest_mtime(adapter)
    stored_before = manifest_snapshot(adapter)

    second = adapter.build_manifest(CYCLE)

    assert manifest_snapshot(adapter) == stored_before
    assert len(repository.upserts) == upserts_before + 1
    assert repository.cycle_upsert_calls == upsert_calls_before + 1
    assert repository.upserts[-1]["status"] == "discovered"
    assert repository.upserts[-1]["manifest_uri"] == second.manifest_uri
    assert row(repository)["status"] == "raw_complete"
    assert row(repository)["manifest_uri"] == second.manifest_uri
    second_document = json.loads(json.dumps(second.as_dict()))
    assert second.manifest_uri == first.manifest_uri == adapter.object_store.uri_for_key(MANIFEST_KEY)
    assert second_document["entries"] == first_document["entries"]
    assert second.metadata["source_policy"] == first.metadata["source_policy"]
    # Only the identity may differ: the first build observed no raw files, this one observes the bytes on disk.
    assert metadata_without_identity(second_document) == metadata_without_identity(first_document)
    recomputed = json.loads(json.dumps(adapter.source_object_identity(CYCLE, HOURS)))
    assert second_document["metadata"]["source_object_identity"] == recomputed


def test_cycle_read_error_in_build_manifest_propagates_and_writes_nothing(tmp_path: Path) -> None:
    # design.md rule 1: an error from _get_cycle propagates (_get_cycle logs and re-raises it unchanged).
    repository = CycleReadFailsRepository()
    adapter = make_adapter(LocalObjectStore(tmp_path), repository, Mirror())
    assert not adapter.object_store.exists(MANIFEST_KEY)

    with pytest.raises(MetStoreError, match="cycle read failed"):
        adapter.build_manifest(CYCLE)

    assert not adapter.object_store.exists(MANIFEST_KEY)
    assert repository.upserts == []


def test_2_3_policy_change_fetches_every_file_and_writes_the_new_policy(tmp_path: Path) -> None:
    adapter, repository, mirror = complete_cycle(tmp_path)
    rebuilt = make_adapter(adapter.object_store, repository, mirror, forecast_end_hour=9)

    manifest, result = run_command(rebuilt)

    assert result.status == "raw_complete"
    assert sorted(mirror.calls) == [0, 3, 6, 9]
    assert manifest.metadata["source_policy"]["forecast_hours"] == [0, 3, 6, 9]
    assert stored_manifest(rebuilt)["metadata"]["source_policy"] == manifest.metadata["source_policy"]
    assert row(repository)["status"] == "raw_complete"

    mirror.calls.clear()
    pin_manifest_mtime(rebuilt)
    before = manifest_snapshot(rebuilt)

    _manifest, third = run_command(rebuilt)

    assert third.status == "already_done"
    assert mirror.calls == []
    assert manifest_snapshot(rebuilt) == before


def test_2_5_unreadable_stored_manifest_is_kept_by_build_then_every_file_is_fetched(tmp_path: Path) -> None:
    adapter, _repository, mirror = complete_cycle(tmp_path)
    unreadable = b"not a manifest {"
    adapter.object_store.write_bytes_atomic(MANIFEST_KEY, unreadable)

    manifest = adapter.build_manifest(CYCLE)

    assert adapter.object_store.read_bytes(MANIFEST_KEY) == unreadable

    result = adapter.download_plan(manifest)

    assert result.status == "raw_complete"
    assert sorted(mirror.calls) == HOURS
    for hour in HOURS:
        key = bundle_key(adapter, hour)
        assert stored_observation(adapter, key) == disk_observation(adapter, key)

    mirror.calls.clear()
    _manifest, next_result = run_command(adapter)

    assert next_result.status == "already_done"
    assert mirror.calls == []


# --- controls (green before and after) -----------------------------------------------------------


def test_2_4_raw_file_deleted_after_completion_only_that_file_is_fetched(tmp_path: Path) -> None:
    adapter, repository, mirror = complete_cycle(tmp_path)
    deleted = bundle_key(adapter, 3)
    adapter.object_store.delete(deleted)

    _manifest, result = run_command(adapter)

    assert result.status == "raw_complete"
    assert mirror.calls == [3]
    assert statuses_by_key(result) == {
        bundle_key(adapter, 0): {"already_done"},
        deleted: {"downloaded"},
        bundle_key(adapter, 6): {"already_done"},
    }
    assert stored_observation(adapter, deleted) == disk_observation(adapter, deleted)
    assert row(repository)["status"] == "raw_complete"


def test_2_6_deleted_stored_manifest_is_written_again_and_nothing_is_fetched(tmp_path: Path) -> None:
    adapter, _repository, mirror = complete_cycle(tmp_path)
    adapter.object_store.delete(MANIFEST_KEY)

    _manifest, result = run_command(adapter)

    assert result.status == "already_done"
    assert mirror.calls == []
    assert adapter.object_store.exists(MANIFEST_KEY)
    for hour in HOURS:
        key = bundle_key(adapter, hour)
        assert stored_observation(adapter, key) == disk_observation(adapter, key)


def test_2_7_raw_complete_row_with_another_manifest_uri_gets_its_manifest_replaced(tmp_path: Path) -> None:
    adapter, repository, _mirror = complete_cycle(tmp_path)
    row(repository)["manifest_uri"] = "raw/gfs/2026050700/other-manifest.json"
    assert row(repository)["status"] == "raw_complete"
    assert adapter.object_store.exists(MANIFEST_KEY)
    pin_manifest_mtime(adapter)
    before = manifest_snapshot(adapter)

    adapter.build_manifest(CYCLE)

    assert_replaced(adapter, before)


@pytest.mark.parametrize("status", [None, "discovered", "downloading", "failed_download", "canonical_ready"])
def test_2_8_other_statuses_get_their_manifest_replaced(tmp_path: Path, status: str | None) -> None:
    adapter, repository, _mirror = complete_cycle(tmp_path)
    if status is None:
        repository.cycles.clear()
    else:
        row(repository)["status"] = status
        assert row(repository)["manifest_uri"] == adapter.object_store.uri_for_key(MANIFEST_KEY)
    assert adapter.object_store.exists(MANIFEST_KEY)
    pin_manifest_mtime(adapter)
    before = manifest_snapshot(adapter)

    adapter.build_manifest(CYCLE)

    assert_replaced(adapter, before)
    if status is not None:
        assert row(repository)["status"] == ("canonical_ready" if status == "canonical_ready" else "discovered")


def test_2_8_without_repository_the_manifest_is_replaced(tmp_path: Path) -> None:
    adapter, _repository, mirror = complete_cycle(tmp_path)
    no_repository = make_adapter(adapter.object_store, None, mirror)
    assert no_repository.repository is None
    pin_manifest_mtime(adapter)
    before = manifest_snapshot(adapter)

    no_repository.build_manifest(CYCLE)

    assert_replaced(adapter, before)


def test_manifest_exists_check_error_means_write_as_today(tmp_path: Path) -> None:
    adapter, repository, mirror = complete_cycle(tmp_path)
    failing_store = ManifestExistsFailsObjectStore(tmp_path)
    with pytest.raises(ObjectStoreError):
        failing_store.exists(MANIFEST_KEY)
    rebuilt = make_adapter(failing_store, repository, mirror)
    pin_manifest_mtime(adapter)
    before = manifest_snapshot(adapter)

    rebuilt.build_manifest(CYCLE)

    assert_replaced(adapter, before)


def test_2_9_first_completion_stores_the_observation_of_the_bytes_on_disk(tmp_path: Path) -> None:
    adapter = make_adapter(LocalObjectStore(tmp_path), RealUpsertRepository(), Mirror())

    _manifest, result = run_command(adapter)

    assert result.status == "raw_complete"
    stored = stored_manifest(adapter)
    for key in {entry["local_key"] for entry in stored["entries"]}:
        assert stored_observation(adapter, key) == disk_observation(adapter, key)
    recomputed = json.loads(json.dumps(adapter.source_object_identity(CYCLE, HOURS)))
    assert stored["metadata"]["source_object_identity"] == recomputed


# --- the refresh on its own (2.10a red, 2.10 controls) --------------------------------------------


def refresh_fixture(tmp_path: Path) -> tuple[Any, Any, CountingObjectStore]:
    store = CountingObjectStore(tmp_path)
    adapter = make_adapter(store, RealUpsertRepository(), Mirror())
    for hour in HOURS:
        store.write_bytes_atomic(bundle_key(adapter, hour), CLIPPED)
    manifest = adapter.build_manifest(CYCLE)
    assert store.exists(MANIFEST_KEY)
    return adapter, manifest, store


def manifest_writes(store: CountingObjectStore) -> int:
    return store.writes.count(MANIFEST_KEY)


def test_2_10a_refresh_with_equal_stored_identity_writes_nothing(tmp_path: Path) -> None:
    adapter, manifest, store = refresh_fixture(tmp_path)
    store.writes.clear()

    adapter._refresh_manifest_source_object_identity(manifest)

    assert manifest_writes(store) == 0


@pytest.mark.parametrize("case", ["different", "no_object", "unreadable", "no_identity"])
def test_2_10_refresh_writes_once_when_the_stored_identity_is_not_the_same(tmp_path: Path, case: str) -> None:
    adapter, manifest, store = refresh_fixture(tmp_path)
    if case == "different":
        store.write_bytes_atomic(bundle_key(adapter, 3), b"GRIB other payload")
    elif case == "no_object":
        store.delete(MANIFEST_KEY)
    elif case == "unreadable":
        store.write_bytes_atomic(MANIFEST_KEY, b"not a manifest {")
    else:
        document = stored_manifest(adapter)
        del document["metadata"]["source_object_identity"]
        store.write_bytes_atomic(MANIFEST_KEY, json.dumps(document).encode("utf-8"))
    store.writes.clear()

    adapter._refresh_manifest_source_object_identity(manifest)

    assert manifest_writes(store) == 1
    stored_identity = stored_manifest(adapter)["metadata"]["source_object_identity"]
    assert stored_identity == json.loads(json.dumps(manifest.metadata["source_object_identity"]))
