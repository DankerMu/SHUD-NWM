"""A ``raw_complete`` IFS cycle keeps its manifest until its content changes (#3551).

Contract: ``openspec/changes/archive/2026-12-07-keep-raw-complete-manifest-until-content-changes``
(design.md rules 1-3
and the case table; tasks.md 2.1-2.10). One "command" is the production order of
``workers/data_adapters/cli.py``: ``build_manifest(cycle)`` then ``download_plan(manifest)``, on the
same adapter configuration, with a repository whose upsert keeps ``raw_complete`` as
``packages/common/met_store.py`` does. The object store is a ``LocalObjectStore`` under ``tmp_path``;
the manifest file is found through ``LocalObjectStore.resolve_path`` and ``stat``-ed.

"Not replaced" pins the manifest's mtime to a sentinel before the "before" snapshot: two atomic
replaces in a row can hand the original inode back on ext4, with a coarse mtime, so the inode alone
does not prove that nothing was written.
"""

from __future__ import annotations

import importlib
import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from packages.common.met_store import MetStoreError
from packages.common.object_store import LocalObjectStore, ObjectStoreError, sha256_bytes
from tests.test_ifs_adapter_resume import RealUpsertRepository

ifs_module = importlib.import_module("workers.data_adapters.ifs_adapter")
IFSAdapter = ifs_module.IFSAdapter
IFSAdapterConfig = ifs_module.IFSAdapterConfig

CYCLE = "2026050100"
MANIFEST_KEY = "raw/IFS/2026050100/manifest.json"
HOURS = [0, 3, 6]
SENTINEL_MTIME_NS = 1_000_000_000 * 1_000_000_000


@pytest.fixture(autouse=True)
def _isolated_ifs_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("IFS_CYCLE_HOURS_UTC", raising=False)
    monkeypatch.delenv("IFS_FORECAST_RESOLUTION_SEGMENTS", raising=False)
    # With the default native segments (144:3, 360:6) this is forecast hours 0, 3, 6.
    monkeypatch.setenv("IFS_FORECAST_END_HOUR", "6")
    IFSAdapter.reset_source_cooldowns()
    assert ifs_module._IFS_SOURCE_COOLDOWN_UNTIL == {}
    yield
    assert ifs_module._IFS_SOURCE_COOLDOWN_UNTIL == {}
    IFSAdapter.reset_source_cooldowns()


def bundle_key(hour: int) -> str:
    return f"raw/IFS/2026050100/ifs.t00z.f{hour:03d}.bundle.grib2"


def payload(hour: int, tag: str) -> bytes:
    return f"GRIB IFS manifest persistence bundle f{hour:03d} {tag} 7777".encode()


class Upstream:
    """The injected downloader: counts fetches by forecast hour; ``tag`` picks the upstream bytes."""

    def __init__(self, tag: str = "first") -> None:
        self.tag = tag
        self.calls: list[int] = []

    def __call__(self, url: str) -> bytes:
        match = re.search(r"\.f(\d{3})\.", urlparse(url).path)
        assert match is not None, url
        hour = int(match.group(1))
        self.calls.append(hour)
        return payload(hour, self.tag)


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


class RecordingRepository(RealUpsertRepository):
    """``RealUpsertRepository`` that also records the arguments of every ``upsert_forecast_cycle`` call."""

    def __init__(self) -> None:
        super().__init__()
        self.upserts: list[dict[str, Any]] = []

    def upsert_forecast_cycle(self, **kwargs: Any) -> dict[str, Any]:
        self.upserts.append(dict(kwargs))
        return super().upsert_forecast_cycle(**kwargs)


class CycleReadFailsRepository(RecordingRepository):
    """The cycle read fails the way ``PsycopgMetStore.get_forecast_cycle`` does: ``MetStoreError``."""

    def get_forecast_cycle(self, **kwargs: Any) -> dict[str, Any] | None:
        raise MetStoreError("cycle read failed")


def make_adapter(
    store: LocalObjectStore,
    repository: RealUpsertRepository | None,
    upstream: Upstream,
) -> Any:
    config = IFSAdapterConfig(workspace_root=store.root, max_retries=1, retry_backoff_seconds=(0,))
    return IFSAdapter(
        config=config,
        repository=repository,
        object_store=store,
        downloader=upstream,
        availability_checker=lambda _url: True,
        sleeper=lambda _seconds: None,
    )


def run_command(adapter: Any) -> tuple[Any, Any]:
    manifest = adapter.build_manifest(CYCLE)
    return manifest, adapter.download_plan(manifest)


def complete_cycle(tmp_path: Path) -> tuple[Any, RealUpsertRepository, Upstream]:
    repository = RealUpsertRepository()
    upstream = Upstream()
    adapter = make_adapter(LocalObjectStore(tmp_path), repository, upstream)
    _manifest, result = run_command(adapter)
    assert result.status == "raw_complete"
    assert sorted(upstream.calls) == HOURS
    assert row(repository)["status"] == "raw_complete"
    upstream.calls.clear()
    return adapter, repository, upstream


def row(repository: RealUpsertRepository) -> dict[str, Any]:
    (cycle_row,) = repository.cycles.values()
    return cycle_row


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
    adapter, repository, upstream = complete_cycle(tmp_path)
    original = adapter.object_store.read_bytes(bundle_key(3))
    tampered = b"X" * len(original)
    adapter.object_store.write_bytes_atomic(bundle_key(3), tampered)
    upstream.tag = "again"

    _manifest, result = run_command(adapter)

    assert result.status != "already_done"
    assert result.status == "raw_complete"
    assert upstream.calls == [3]
    assert statuses_by_key(result) == {
        bundle_key(0): {"already_done"},
        bundle_key(3): {"downloaded"},
        bundle_key(6): {"already_done"},
    }
    assert adapter.object_store.read_bytes(bundle_key(3)) == payload(3, "again")
    assert adapter.object_store.read_bytes(bundle_key(0)) == payload(0, "first")
    assert adapter.object_store.read_bytes(bundle_key(6)) == payload(6, "first")
    assert row(repository)["status"] == "raw_complete"
    assert stored_observation(adapter, bundle_key(3)) == {
        "status": "present",
        "checksum": sha256_bytes(payload(3, "again")),
        "size_bytes": len(payload(3, "again")),
    }


def test_2_2_unchanged_complete_cycle_is_already_done_and_manifest_is_not_replaced(tmp_path: Path) -> None:
    adapter, repository, upstream = complete_cycle(tmp_path)
    pin_manifest_mtime(adapter)
    before = manifest_snapshot(adapter)

    _manifest, result = run_command(adapter)

    assert result.status == "already_done"
    assert upstream.calls == []
    assert row(repository)["status"] == "raw_complete"
    after = manifest_snapshot(adapter)
    assert after[0] == before[0]
    assert after[1] == before[1]
    assert after[2] == before[2]


def test_2_2_build_on_complete_cycle_still_upserts_the_row_and_returns_the_full_manifest(tmp_path: Path) -> None:
    # design.md rule 2: skipping the write skips nothing else -- same upsert, same returned manifest.
    repository = RecordingRepository()
    adapter = make_adapter(LocalObjectStore(tmp_path), repository, Upstream())
    first = adapter.build_manifest(CYCLE)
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
    adapter = make_adapter(LocalObjectStore(tmp_path), repository, Upstream())
    assert not adapter.object_store.exists(MANIFEST_KEY)

    with pytest.raises(MetStoreError, match="cycle read failed"):
        adapter.build_manifest(CYCLE)

    assert not adapter.object_store.exists(MANIFEST_KEY)
    assert repository.upserts == []


def test_2_3_policy_change_fetches_every_file_and_writes_the_new_policy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, repository, upstream = complete_cycle(tmp_path)
    monkeypatch.setenv("IFS_FORECAST_END_HOUR", "9")
    rebuilt = make_adapter(adapter.object_store, repository, upstream)

    manifest, result = run_command(rebuilt)

    assert result.status == "raw_complete"
    assert sorted(upstream.calls) == [0, 3, 6, 9]
    assert manifest.metadata["source_policy"]["forecast_hours"] == [0, 3, 6, 9]
    assert stored_manifest(rebuilt)["metadata"]["source_policy"] == manifest.metadata["source_policy"]
    assert row(repository)["status"] == "raw_complete"

    upstream.calls.clear()
    pin_manifest_mtime(rebuilt)
    before = manifest_snapshot(rebuilt)

    _manifest, third = run_command(rebuilt)

    assert third.status == "already_done"
    assert upstream.calls == []
    assert manifest_snapshot(rebuilt) == before


def test_2_5_unreadable_stored_manifest_is_kept_by_build_then_every_file_is_fetched(tmp_path: Path) -> None:
    adapter, _repository, upstream = complete_cycle(tmp_path)
    unreadable = b"not a manifest {"
    adapter.object_store.write_bytes_atomic(MANIFEST_KEY, unreadable)
    upstream.tag = "again"

    manifest = adapter.build_manifest(CYCLE)

    assert adapter.object_store.read_bytes(MANIFEST_KEY) == unreadable

    result = adapter.download_plan(manifest)

    assert result.status == "raw_complete"
    assert sorted(upstream.calls) == HOURS
    for hour in HOURS:
        assert stored_observation(adapter, bundle_key(hour)) == disk_observation(adapter, bundle_key(hour))

    upstream.calls.clear()
    _manifest, next_result = run_command(adapter)

    assert next_result.status == "already_done"
    assert upstream.calls == []


# --- controls (green before and after) -----------------------------------------------------------


def test_2_4_raw_file_deleted_after_completion_only_that_file_is_fetched(tmp_path: Path) -> None:
    adapter, repository, upstream = complete_cycle(tmp_path)
    adapter.object_store.delete(bundle_key(3))
    upstream.tag = "again"

    _manifest, result = run_command(adapter)

    assert result.status == "raw_complete"
    assert upstream.calls == [3]
    assert statuses_by_key(result) == {
        bundle_key(0): {"already_done"},
        bundle_key(3): {"downloaded"},
        bundle_key(6): {"already_done"},
    }
    assert stored_observation(adapter, bundle_key(3)) == disk_observation(adapter, bundle_key(3))
    assert adapter.object_store.read_bytes(bundle_key(3)) == payload(3, "again")
    assert row(repository)["status"] == "raw_complete"


def test_2_6_deleted_stored_manifest_is_written_again_and_nothing_is_fetched(tmp_path: Path) -> None:
    adapter, _repository, upstream = complete_cycle(tmp_path)
    adapter.object_store.delete(MANIFEST_KEY)

    _manifest, result = run_command(adapter)

    assert result.status == "already_done"
    assert upstream.calls == []
    assert adapter.object_store.exists(MANIFEST_KEY)
    for hour in HOURS:
        assert stored_observation(adapter, bundle_key(hour)) == disk_observation(adapter, bundle_key(hour))


def test_2_7_raw_complete_row_with_another_manifest_uri_gets_its_manifest_replaced(tmp_path: Path) -> None:
    adapter, repository, _upstream = complete_cycle(tmp_path)
    row(repository)["manifest_uri"] = "raw/IFS/2026050100/other-manifest.json"
    assert row(repository)["status"] == "raw_complete"
    assert adapter.object_store.exists(MANIFEST_KEY)
    pin_manifest_mtime(adapter)
    before = manifest_snapshot(adapter)

    adapter.build_manifest(CYCLE)

    assert_replaced(adapter, before)


@pytest.mark.parametrize("status", [None, "discovered", "downloading", "failed_download", "canonical_ready"])
def test_2_8_other_statuses_get_their_manifest_replaced(tmp_path: Path, status: str | None) -> None:
    adapter, repository, _upstream = complete_cycle(tmp_path)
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
    adapter, _repository, upstream = complete_cycle(tmp_path)
    no_repository = make_adapter(adapter.object_store, None, upstream)
    assert no_repository.repository is None
    pin_manifest_mtime(adapter)
    before = manifest_snapshot(adapter)

    no_repository.build_manifest(CYCLE)

    assert_replaced(adapter, before)


def test_manifest_exists_check_error_means_write_as_today(tmp_path: Path) -> None:
    adapter, repository, upstream = complete_cycle(tmp_path)
    failing_store = ManifestExistsFailsObjectStore(tmp_path)
    with pytest.raises(ObjectStoreError):
        failing_store.exists(MANIFEST_KEY)
    rebuilt = make_adapter(failing_store, repository, upstream)
    pin_manifest_mtime(adapter)
    before = manifest_snapshot(adapter)

    rebuilt.build_manifest(CYCLE)

    assert_replaced(adapter, before)


def test_2_9_first_completion_stores_the_observation_of_the_bytes_on_disk(tmp_path: Path) -> None:
    adapter = make_adapter(LocalObjectStore(tmp_path), RealUpsertRepository(), Upstream())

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
    adapter = make_adapter(store, RealUpsertRepository(), Upstream())
    for hour in HOURS:
        store.write_bytes_atomic(bundle_key(hour), payload(hour, "first"))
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
        store.write_bytes_atomic(bundle_key(3), payload(3, "other"))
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
