"""A GFS file no source has yet fails the command at once instead of being polled (#3555).

Contract: ``openspec/changes/archive/2026-12-07-gfs-download-fails-fast-on-unpublished-file``
(tasks.md 2.1, 2.4a, 2.5, 2.5a).
Sleeps are recorded by the injected sleeper (nothing sleeps for real); the one real-network test talks to a
local server on 127.0.0.1 only.
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from packages.common.object_store import LocalObjectStore
from tests.met_repository_helpers import FakeMetRepository
from tests.test_gfs_adapter import F003_IDX, _patch_cdo
from tests.test_ifs_adapter_read_timeout import Answer, Mirror

base = importlib.import_module("workers.data_adapters.base")
gfs_module = importlib.import_module("workers.data_adapters.gfs_adapter")

GFSAdapter = gfs_module.GFSAdapter
GFSAdapterConfig = gfs_module.GFSAdapterConfig
ManifestEntry = base.ManifestEntry

CYCLE = "2026050700"
NOW = datetime(2026, 5, 7, 6, 0, tzinfo=UTC)
# Every environment variable the source policy identity or the manifest identity reads (GFSAdapterConfig's
# default factories and packages/common/contracts/region.py), plus the object-store roots of the config.
IDENTITY_ENV_KEYS = (
    "GFS_SOURCE_BACKENDS",
    "GFS_S3_BASE_URL",
    "GFS_GCS_BASE_URL",
    "GFS_AZURE_BASE_URL",
    "GFS_FTPPRD_BASE_URL",
    "GFS_NOMADS_BASE_URL",
    "GFS_NOMADS_403_COOLDOWN_MINUTES",
    "GFS_NOMADS_MIN_INTERVAL_SECONDS",
    "GFS_MIRROR_COOLDOWN_MINUTES",
    "GFS_CYCLE_HOURS_UTC",
    "GFS_FORECAST_START_HOUR",
    "GFS_FORECAST_END_HOUR",
    "GFS_FORECAST_RESOLUTION_SEGMENTS",
    "GFS_MAX_FILE_SIZE_BYTES",
    "GFS_DOWNLOAD_CHUNK_SIZE_BYTES",
    "NHMS_DOWNLOAD_BBOX_SOUTH",
    "NHMS_DOWNLOAD_BBOX_NORTH",
    "NHMS_DOWNLOAD_BBOX_WEST",
    "NHMS_DOWNLOAD_BBOX_EAST",
    "WORKSPACE_ROOT",
    "OBJECT_STORE_ROOT",
    "OBJECT_STORE_PREFIX",
)


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in IDENTITY_ENV_KEYS:
        monkeypatch.delenv(name, raising=False)
    # urllib reads the proxy from the environment (and, on macOS, the system settings when the
    # environment names none): no proxy variable, and 127.0.0.1 bypasses any proxy.
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    yield


@pytest.fixture
def mirrors() -> Iterator[Callable[..., Mirror]]:
    started: list[Mirror] = []

    def start(**kwargs: Any) -> Mirror:
        mirror = Mirror(**kwargs)
        started.append(mirror)
        return mirror

    yield start
    for mirror in started:
        mirror.close()


def entry_for(hour: int, remote_url: str = "https://nomads.example/grib-filter") -> ManifestEntry:
    return ManifestEntry(
        remote_url=remote_url,
        local_key=f"raw/gfs/2026050700/gfs.t00z.pgrb2.0p25.f{hour:03d}.tmp2m.grib2",
        variable="tmp2m",
        forecast_hour=hour,
        metadata={"cycle_time": "2026-05-07T00:00:00+00:00"},
    )


# --- 2.1 identity pin ------------------------------------------------------------------------------

# Computed at commit 35e880c57 (the commit this change starts from), before any code change, with the
# IDENTITY_ENV_KEYS removed: GFSAdapter(config=GFSAdapterConfig(workspace_root=<empty dir>)) ->
# _stable_digest(source_policy_identity()) and build_manifest("2026050700")'s
# metadata["source_object_identity"]["manifest_digest"].
# A changed literal is a rollout decision: a raw_complete cycle is trusted only while its stored policy digest
# matches, and lineage compares the manifest digest.
SOURCE_POLICY_DIGEST = "94e04954ffd2cc35c2df9615c098bd9839a3aa6a769ffc62a311b4d996551052"
MANIFEST_DIGEST = "fa39f56412d785a613f62755e2a8b9592098036bde2c63dba5efcf076d3d3b32"


def test_source_policy_identity_and_manifest_digest_are_unchanged(tmp_path: Path) -> None:
    adapter = GFSAdapter(config=GFSAdapterConfig(workspace_root=tmp_path), object_store=LocalObjectStore(tmp_path))

    identity = adapter.source_policy_identity()
    manifest = adapter.build_manifest(CYCLE)

    assert identity["max_wait_seconds"] == 21600.0
    assert isinstance(identity["max_wait_seconds"], float)
    assert gfs_module._stable_digest(identity) == SOURCE_POLICY_DIGEST
    assert manifest.metadata["source_policy"] == identity
    assert manifest.metadata["source_object_identity"]["manifest_digest"] == MANIFEST_DIGEST


# --- 2.4a the real urllib path: a mirror answers 404 for the .idx --------------------------------


def test_idx_404_from_the_only_mirror_fails_the_pass_at_once(
    tmp_path: Path, mirrors: Callable[..., Mirror]
) -> None:
    mirror = mirrors(answers={".idx": Answer(404)})
    sleeps: list[float] = []
    repository = FakeMetRepository()
    config = GFSAdapterConfig(
        workspace_root=tmp_path,
        source_backends=("s3",),
        mirror_base_urls={"s3": mirror.base_url},
        nomads_min_interval_seconds=0,
        max_retries=3,
        request_timeout_seconds=5.0,
    )
    adapter = GFSAdapter(
        config=config,
        repository=repository,
        object_store=LocalObjectStore(tmp_path),
        sleeper=sleeps.append,
    )
    manifest = adapter.build_manifest(CYCLE, forecast_hours=[3])

    result = adapter.download_plan(manifest)

    local_key = manifest.entries[0].local_key
    row = repository.cycles[("gfs", manifest.cycle_time)]
    assert result.status == "failed_download"
    assert [(file.local_key, file.status, file.error_code) for file in result.files] == [
        (local_key, "failed", "HTTP_404")
    ]
    assert row["status"] == "failed_download"
    assert row["error_code"] == "HTTP_404"
    assert row["retry_count"] == 0
    assert local_key in row["error_message"]
    assert "across sources s3 for" in row["error_message"]
    assert sleeps == []
    assert mirror.count(".idx") == 1
    assert mirror.requests == [("GET", "/gfs.20260507/00/atmos/gfs.t00z.pgrb2.0p25.f003.idx", None)]
    assert not adapter.object_store.exists(local_key)


# --- 2.5 removed surface -------------------------------------------------------------------------


def test_wait_fields_clock_and_polling_timeout_are_gone(tmp_path: Path) -> None:
    data_source_config = GFSAdapterConfig(workspace_root=tmp_path).as_data_source_config()

    assert "poll_interval_seconds" not in data_source_config
    assert "max_wait_seconds" not in data_source_config
    with pytest.raises(TypeError):
        GFSAdapterConfig(workspace_root=tmp_path, poll_interval_seconds=0)
    with pytest.raises(TypeError):
        GFSAdapterConfig(workspace_root=tmp_path, max_wait_seconds=0)
    with pytest.raises(TypeError):
        GFSAdapter(
            config=GFSAdapterConfig(workspace_root=tmp_path),
            object_store=LocalObjectStore(tmp_path),
            clock=lambda: 0.0,
        )
    assert not hasattr(gfs_module, "PollingTimeoutError")


# --- 2.5a waits and cooldowns that stay ----------------------------------------------------------


def test_nomads_network_errors_sleep_the_configured_backoff_before_each_retry(tmp_path: Path) -> None:
    sleeps: list[float] = []
    calls: list[str] = []

    def downloader(url: str) -> bytes:
        calls.append(url)
        if len(calls) <= 2:
            raise gfs_module.NetworkDownloadError("connection reset", attempts=1)
        return b"GRIB nomads payload"

    config = GFSAdapterConfig(
        workspace_root=tmp_path,
        source_backends=("nomads",),
        nomads_min_interval_seconds=0,
        max_retries=3,
        retry_backoff_seconds=(1.5, 2.5, 4.5),
    )
    adapter = GFSAdapter(
        config=config,
        repository=FakeMetRepository(),
        object_store=LocalObjectStore(tmp_path),
        downloader=downloader,
        sleeper=sleeps.append,
    )

    result, retries = adapter._download_entry(entry_for(3))

    assert result.status == "downloaded"
    assert retries == 2
    assert len(calls) == 3
    assert sleeps == [1.5, 2.5]


def test_nomads_throttle_sleeps_the_rest_of_the_minimum_interval(tmp_path: Path) -> None:
    sleeps: list[float] = []
    config = GFSAdapterConfig(
        workspace_root=tmp_path,
        source_backends=("nomads",),
        nomads_min_interval_seconds=7.5,
        max_retries=1,
    )
    adapter = GFSAdapter(
        config=config,
        repository=FakeMetRepository(),
        object_store=LocalObjectStore(tmp_path),
        downloader=lambda _url: b"GRIB nomads payload",
        sleeper=sleeps.append,
        wall_clock=lambda: NOW,
    )

    first, _ = adapter._download_entry(entry_for(3))
    assert sleeps == []
    second, _ = adapter._download_entry(entry_for(6))

    assert (first.status, second.status) == ("downloaded", "downloaded")
    assert sleeps == [7.5]


def test_mirror_503_opens_its_cooldown_and_the_chain_goes_on_without_sleeping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_cdo(monkeypatch)
    sleeps: list[float] = []
    idx_calls: list[str] = []

    def downloader(url: str) -> bytes:
        if "#range=" in url:
            return b"GRIB range bytes"
        idx_calls.append(url)
        if url.startswith("https://s3.mirror.test/"):
            raise gfs_module.RateLimitedError("Mirror rate limited (HTTP 503)", attempts=1)
        return F003_IDX.encode("utf-8")

    config = GFSAdapterConfig(
        workspace_root=tmp_path,
        source_backends=("s3", "gcs"),
        mirror_base_urls={"s3": "https://s3.mirror.test/gfs", "gcs": "https://gcs.mirror.test/gfs"},
        nomads_min_interval_seconds=0,
        mirror_cooldown_minutes=30,
        max_retries=3,
    )
    adapter = GFSAdapter(
        config=config,
        repository=FakeMetRepository(),
        object_store=LocalObjectStore(tmp_path),
        downloader=downloader,
        sleeper=sleeps.append,
        wall_clock=lambda: NOW,
    )

    result, retries = adapter._download_entry(entry_for(3))

    assert result.status == "downloaded"
    assert retries == 0
    assert [url.split("/")[2] for url in idx_calls] == ["s3.mirror.test", "gcs.mirror.test"]
    assert sleeps == []
    state = json.loads((tmp_path / "state" / "source_circuit" / "gfs_s3.json").read_text(encoding="utf-8"))
    assert state["cooldown_until"] == (NOW + timedelta(minutes=30)).isoformat()
    assert state["last_status"] == "RATE_LIMITED"
    assert adapter._mirror_cooldown_active("s3") is True
    assert adapter._mirror_cooldown_active("gcs") is False
