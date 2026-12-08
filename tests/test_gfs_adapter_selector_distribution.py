"""The index record selected for a GFS variable reaches that variable's manifest entry (#3567).

Contract: ``openspec/changes/archive/2026-12-07-carry-gfs-idx-selector-to-every-entry``
(proposal.md "What changes" rules 1-3, tasks.md 2.1-2.10). Every command is the production order
``build_manifest(cycle)`` then
``download_plan(manifest)`` with a repository whose upsert keeps preserved statuses
(``FakeMetRepository``). Files come through the cloud-mirror idx path of
``tests.test_gfs_adapter_resume`` (s3, scripted ``.idx`` and Range bytes, patched cdo), bundle layout:
one file per forecast hour carrying seven variables (five at f000). The cycle is f000-f009 unless a test
says otherwise; at f006 the ``.idx`` has no ``0-6`` APCP record, only the ``3-6`` interval bucket, whose width
is the adapter's expected interval for f006 (``_expected_interval_hours``: 6 - 3).
"""

from __future__ import annotations

import copy
import hashlib
import importlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from packages.common.object_store import LocalObjectStore
from tests.met_repository_helpers import FakeMetRepository
from tests.test_gfs_adapter import FakeCanonicalRepository, _patch_cdo
from tests.test_gfs_adapter_manifest_persistence import CountingObjectStore
from tests.test_gfs_adapter_resume import (
    CYCLE,
    MANIFEST_KEY,
    PROGRESS_KEY,
    Downloader,
    bundle_key,
    make_adapter,
    policy_digest,
    progress_bytes_or_none,
    row_status,
    run_killed_pass,
    run_pass,
    statuses_by_key,
    stored_manifest,
)

converter_module = importlib.import_module("workers.canonical_converter.converter")
CanonicalConversionError = converter_module.CanonicalConversionError
CanonicalConverter = converter_module.CanonicalConverter
CanonicalConverterConfig = converter_module.CanonicalConverterConfig
RawRecord = converter_module.RawRecord

HOURS = [0, 3, 6, 9]
BUCKET_HOUR = 6
F000_VARIABLES = {"tmp2m", "rh2m", "u10m", "v10m", "pressfc"}
NOMADS_BYTES = b"GRIB nomads server-side subset"
# The progress file the unmodified adapter (master 7e1989ef8) writes for the killed pass of
# test_2_4: f000, f003, f006 stored, killed on the f009 .idx GET. Captured before the change.
UNMODIFIED_PROGRESS_SIZE = 2611
UNMODIFIED_PROGRESS_SHA256 = "a339513db6f9df0a5a028878499ac11a1eb8e88e5115777f9ff5315cc2d7dd29"
# Everything GFSAdapterConfig / CanonicalConverterConfig read from the environment that make_adapter does not
# pass: the source policy digest (bbox, cooldowns, cycle hours), the identity (NOMADS base URL), the roots.
ENVIRONMENT = (
    "GFS_NOMADS_BASE_URL",
    "GFS_SOURCE_BACKENDS",
    "GFS_S3_BASE_URL",
    "GFS_GCS_BASE_URL",
    "GFS_AZURE_BASE_URL",
    "GFS_FTPPRD_BASE_URL",
    "GFS_NOMADS_403_COOLDOWN_MINUTES",
    "GFS_NOMADS_MIN_INTERVAL_SECONDS",
    "GFS_MIRROR_COOLDOWN_MINUTES",
    "WORKSPACE_ROOT",
    "OBJECT_STORE_ROOT",
    "OBJECT_STORE_PREFIX",
    "GFS_CYCLE_HOURS_UTC",
    "GFS_FORECAST_START_HOUR",
    "GFS_FORECAST_END_HOUR",
    "GFS_FORECAST_RESOLUTION_SEGMENTS",
    "GFS_DOWNLOAD_CHUNK_SIZE_BYTES",
    "GFS_MAX_FILE_SIZE_BYTES",
    "NHMS_DOWNLOAD_BBOX_SOUTH",
    "NHMS_DOWNLOAD_BBOX_NORTH",
    "NHMS_DOWNLOAD_BBOX_WEST",
    "NHMS_DOWNLOAD_BBOX_EAST",
)
PLANTED = {"step_range": "planted"}


@pytest.fixture(autouse=True)
def _gfs_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    _patch_cdo(monkeypatch)


class BucketDownloader(Downloader):
    """Resume's scripted mirror; the f006 ``.idx`` has only the ``3-6`` APCP bucket; NOMADS URLs are answered too.

    ``nomads_hour``: the mirror has no ``.idx`` for that hour (resume's ``missing_hour``), so the file comes
    from NOMADS when NOMADS is in the backend chain.
    """

    def __init__(self, *, nomads_hour: int | None = None, kill_on_call: int | None = None) -> None:
        super().__init__(kill_on_call=kill_on_call, missing_hour=nomads_hour)
        self.nomads_calls: list[str] = []

    def __call__(self, url: str) -> bytes:
        path = urlparse(url).path
        if "#range=" not in url and not path.endswith(".idx"):
            self.nomads_calls.append(url)
            return NOMADS_BYTES
        payload = super().__call__(url)
        if path.endswith(f".f{BUCKET_HOUR:03d}.idx"):
            text = payload.decode("utf-8")
            cumulative = f"APCP:surface:0-{BUCKET_HOUR} hour acc fcst:"
            assert text.count(cumulative) == 1
            payload = text.replace(cumulative, f"APCP:surface:3-{BUCKET_HOUR} hour acc fcst:").encode("utf-8")
        return payload


def new_adapter(root: Path, **kwargs: Any) -> Any:
    return make_adapter(LocalObjectStore(root), FakeMetRepository(), BucketDownloader(), **kwargs)


def complete_cycle(root: Path, **kwargs: Any) -> Any:
    adapter = new_adapter(root, **kwargs)
    downloader = BucketDownloader()
    _manifest, result = run_pass(adapter, downloader)
    assert result.status == "raw_complete"
    assert {file.status for file in result.files} == {"downloaded"}
    assert row_status(adapter) == "raw_complete"
    return adapter


def single_pass_manifest(root: Path, **kwargs: Any) -> dict[str, Any]:
    return stored_manifest(complete_cycle(root, **kwargs))


def entries_by_key(document: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for entry in document["entries"]:
        grouped.setdefault(entry["local_key"], []).append(entry)
    return grouped


def entry_of(document: dict[str, Any], hour: int, variable: str) -> dict[str, Any]:
    (entry,) = [item for item in entries_by_key(document)[bundle_key(hour)] if item["variable"] == variable]
    return entry


def assert_every_entry_carries_its_own_selection(entries: list[dict[str, Any]]) -> None:
    first, *siblings = entries
    selectors = first["metadata"]["idx_selectors"]
    assert set(selectors) == {entry["variable"] for entry in entries}
    for entry in entries:
        assert entry["metadata"]["idx_selector"] == selectors[entry["variable"]], entry["variable"]
    for sibling in siblings:
        assert "idx_selectors" not in sibling["metadata"]


def assert_no_selection(entries: list[dict[str, Any]]) -> None:
    for entry in entries:
        assert "idx_selector" not in entry["metadata"]
        assert "idx_selectors" not in entry["metadata"]


def write_stored_manifest(adapter: Any, document: dict[str, Any]) -> None:
    content = json.dumps(document, indent=2, sort_keys=True).encode("utf-8")
    adapter.object_store.write_bytes_atomic(MANIFEST_KEY, content)


# --- 2.1 single pass -------------------------------------------------------------------------------------------


def test_2_1_every_entry_of_every_fetched_file_carries_its_own_selection(tmp_path: Path) -> None:
    document = single_pass_manifest(tmp_path)

    grouped = entries_by_key(document)
    assert list(grouped) == [bundle_key(hour) for hour in HOURS]
    for key, entries in grouped.items():
        assert len(entries) == (5 if key == bundle_key(0) else 7)
        assert_every_entry_carries_its_own_selection(entries)
    for hour in (3, 9):
        selector = entry_of(document, hour, "apcp")["metadata"]["idx_selector"]
        assert selector["accumulation_type"] == "cumulative_since_cycle"
        assert selector["step_range"] == f"0-{hour}"
    bucket = entry_of(document, BUCKET_HOUR, "apcp")["metadata"]["idx_selector"]
    assert bucket["accumulation_type"] == "interval_bucket"
    assert bucket["step_range"] == "3-6"
    # f000 has no APCP entry, and its selection map invents none.
    assert {entry["variable"] for entry in grouped[bundle_key(0)]} == F000_VARIABLES
    assert set(grouped[bundle_key(0)][0]["metadata"]["idx_selectors"]) == F000_VARIABLES


# --- 2.2 / 2.3 adapter -> converter, no GRIB decoding -----------------------------------------------------------

APCP_BY_HOUR = {3: 3.0, 6: 5.0, 9: 9.0}


def convert_stored_manifest(adapter: Any, root: Path) -> tuple[Any, LocalObjectStore]:
    store = LocalObjectStore(root)
    converter = CanonicalConverter(
        config=CanonicalConverterConfig(workspace_root=root, object_store_root=root),
        repository=FakeCanonicalRepository(),
        object_store=store,
    )

    def read_record(entry: dict[str, Any]) -> Any:
        variable = str(entry["variable"])
        forecast_hour = int(entry["forecast_hour"])
        values = {"tmp2m": 285.0, "rh2m": 50.0, "u10m": 3.0, "v10m": 4.0, "pressfc": 101325.0, "dswrf": 100.0}
        value = APCP_BY_HOUR[forecast_hour] if variable == "apcp" else values[variable]
        return RawRecord(
            source_file=store.uri_for_key(str(entry["local_key"])),
            native_variable=variable,
            forecast_hour=forecast_hour,
            values=(value,),
            longitudes=(0.0,),
            latitudes=(0.0,),
            shape=(1,),
            metadata=dict(entry["metadata"]),
        )

    converter._read_record = read_record
    return converter.convert_manifest(stored_manifest(adapter)), store


def product_value(store: LocalObjectStore, product: Any) -> float:
    import xarray as xr

    dataset = xr.open_dataset(store.resolve_path(product.object_uri), engine="netcdf4")
    try:
        (value,) = dataset[product.variable].values.ravel().tolist()
        return float(value)
    finally:
        dataset.close()


def test_2_2_bucket_only_hour_is_converted_as_an_interval_amount(tmp_path: Path) -> None:
    adapter = complete_cycle(tmp_path, forecast_end_hour=BUCKET_HOUR)

    conversion, store = convert_stored_manifest(adapter, tmp_path)

    assert conversion.status == "canonical_ready"
    apcp = {
        product.lead_time_hours: product
        for product in conversion.products
        if product.lineage_json["conversion_params"]["native_variable"] == "apcp"
    }
    assert sorted(apcp) == [3, 6]
    bucket = apcp[BUCKET_HOUR].lineage_json["conversion_params"]
    assert bucket["accumulation_type"] == "interval_bucket"
    assert bucket["operation"] == "interval_bucket_mm_to_mm_day"
    assert bucket["step_range"] == "3-6"
    assert apcp[BUCKET_HOUR].lineage_json["source_files"] == [store.uri_for_key(bundle_key(BUCKET_HOUR))]
    # 5 mm over the 3-hour bucket, scaled to mm/day (not (5 - 3) mm against f003's accumulation = 16).
    assert product_value(store, apcp[BUCKET_HOUR]) == pytest.approx(5.0 * 24.0 / 3.0)
    cumulative = apcp[3].lineage_json["conversion_params"]
    assert cumulative["accumulation_type"] == "cumulative_since_cycle"
    assert cumulative["operation"] == "cumulative_to_mm_day"
    assert cumulative["step_range"] == "0-3"
    assert product_value(store, apcp[3]) == pytest.approx(3.0 * 24.0 / 3.0)


def test_2_3_cumulative_hour_after_the_bucket_only_hour_fails_conversion(tmp_path: Path) -> None:
    # The converter's existing guard (proposal.md "Consequences"), reachable once the selection reaches it.
    adapter = complete_cycle(tmp_path)

    with pytest.raises(CanonicalConversionError, match="after an interval-bucket gap at f009"):
        convert_stored_manifest(adapter, tmp_path)


# --- 2.4 resumed cycle ------------------------------------------------------------------------------------------


def test_2_4_resumed_cycle_equals_the_single_pass_and_its_progress_file_is_unchanged(tmp_path: Path) -> None:
    reference = single_pass_manifest(tmp_path / "single-pass")
    adapter = new_adapter(tmp_path / "resumed")
    first = BucketDownloader(kill_on_call=4)
    run_killed_pass(adapter, first)
    assert first.calls == HOURS

    progress = adapter.object_store.read_bytes(PROGRESS_KEY)
    assert len(progress) == UNMODIFIED_PROGRESS_SIZE
    assert hashlib.sha256(progress).hexdigest() == UNMODIFIED_PROGRESS_SHA256

    second = BucketDownloader()
    _manifest, result = run_pass(adapter, second)

    assert second.calls == [9]
    assert statuses_by_key(result) == {
        bundle_key(0): {"already_done"},
        bundle_key(3): {"already_done"},
        bundle_key(6): {"already_done"},
        bundle_key(9): {"downloaded"},
    }
    assert result.status == "raw_complete"
    assert progress_bytes_or_none(adapter) is None
    document = stored_manifest(adapter)
    for hour in (0, 3, BUCKET_HOUR):
        assert_every_entry_carries_its_own_selection(entries_by_key(document)[bundle_key(hour)])
    assert entry_of(document, BUCKET_HOUR, "apcp")["metadata"]["idx_selector"]["accumulation_type"] == (
        "interval_bucket"
    )
    assert document == reference


# --- 2.5 / 2.6 / 2.8 completed cycle, one file fetched again ----------------------------------------------------


def refetch_f003(adapter: Any) -> dict[str, Any]:
    adapter.object_store.delete(bundle_key(3))
    downloader = BucketDownloader()
    _manifest, result = run_pass(adapter, downloader)
    assert downloader.calls == [3]
    assert statuses_by_key(result) == {
        bundle_key(0): {"already_done"},
        bundle_key(3): {"downloaded"},
        bundle_key(6): {"already_done"},
        bundle_key(9): {"already_done"},
    }
    assert result.status == "raw_complete"
    assert row_status(adapter) == "raw_complete"
    return stored_manifest(adapter)


def test_2_5_completed_cycle_fetching_one_file_again_keeps_the_other_files_selections(tmp_path: Path) -> None:
    adapter = complete_cycle(tmp_path)
    before = stored_manifest(adapter)

    after = refetch_f003(adapter)

    grouped = entries_by_key(after)
    for hour in HOURS:
        assert_every_entry_carries_its_own_selection(grouped[bundle_key(hour)])
    assert entry_of(after, BUCKET_HOUR, "apcp")["metadata"]["idx_selector"]["accumulation_type"] == "interval_bucket"
    assert entry_of(after, 3, "apcp")["metadata"]["idx_selector"]["accumulation_type"] == "cumulative_since_cycle"
    assert after["entries"] == before["entries"]


def test_2_6_stored_manifest_of_the_old_shape_gives_the_siblings_their_selection_back(tmp_path: Path) -> None:
    adapter = complete_cycle(tmp_path)
    before = stored_manifest(adapter)
    old_shape = copy.deepcopy(before)
    for entry in old_shape["entries"]:
        entry["metadata"].pop("idx_selector", None)
    assert all("idx_selectors" in entries[0]["metadata"] for entries in entries_by_key(old_shape).values())
    write_stored_manifest(adapter, old_shape)

    after = refetch_f003(adapter)

    for hour in HOURS:
        assert_every_entry_carries_its_own_selection(entries_by_key(after)[bundle_key(hour)])
    assert after["entries"] == before["entries"]


def test_2_8_file_fetched_again_carries_only_what_this_fetch_selected(tmp_path: Path) -> None:
    adapter = complete_cycle(tmp_path)
    before = stored_manifest(adapter)
    planted = copy.deepcopy(before)
    f003 = entries_by_key(planted)[bundle_key(3)]
    f003[0]["metadata"]["idx_selectors"]["zz_planted"] = dict(PLANTED)
    apcp = next(entry for entry in f003 if entry["variable"] == "apcp")
    apcp["metadata"]["idx_selector"] = {"accumulation_type": "interval_bucket", "step_range": "1-3"}
    write_stored_manifest(adapter, planted)

    after = refetch_f003(adapter)

    assert entries_by_key(after)[bundle_key(3)] == entries_by_key(before)[bundle_key(3)]


# --- 2.7 policy change -----------------------------------------------------------------------------------------


def test_2_7_selections_are_not_inherited_across_a_source_policy_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = complete_cycle(tmp_path / "cycle")
    old_policy_manifest = adapter.build_manifest(CYCLE)
    planted = stored_manifest(adapter)
    for entry in planted["entries"]:
        if "idx_selectors" in entry["metadata"]:
            entry["metadata"]["idx_selectors"]["zz_planted"] = dict(PLANTED)
        entry["metadata"]["idx_selector"] = dict(PLANTED)
    write_stored_manifest(adapter, planted)
    # The bbox is in the source policy, not in a storage key or the manifest URI.
    monkeypatch.setenv("NHMS_DOWNLOAD_BBOX_SOUTH", "10.5")
    reference = single_pass_manifest(tmp_path / "reference")
    rebuilt = make_adapter(adapter.object_store, adapter.repository, BucketDownloader())

    first = BucketDownloader(kill_on_call=2)
    manifest = run_killed_pass(rebuilt, first)

    assert policy_digest(manifest) != policy_digest(old_policy_manifest)
    assert manifest.manifest_uri == old_policy_manifest.manifest_uri
    assert [entry.local_key for entry in manifest.entries] == [entry.local_key for entry in old_policy_manifest.entries]
    assert first.calls == [0, 3]
    assert row_status(rebuilt) == "downloading"
    assert progress_bytes_or_none(rebuilt) is None
    stored = entries_by_key(stored_manifest(rebuilt))
    reference_entries = entries_by_key(reference)
    assert stored[bundle_key(0)] == reference_entries[bundle_key(0)]
    for hour in (3, 6, 9):
        assert_no_selection(stored[bundle_key(hour)])

    second = BucketDownloader()
    _manifest, result = run_pass(rebuilt, second)

    assert second.calls == HOURS
    assert result.status == "raw_complete"
    assert stored_manifest(rebuilt)["entries"] == reference["entries"]


# --- 2.9 NOMADS-delivered file ----------------------------------------------------------------------------------


def test_2_9_nomads_delivered_file_has_no_selection(tmp_path: Path) -> None:
    adapter = new_adapter(tmp_path, source_backends=("s3", "nomads"))
    downloader = BucketDownloader(nomads_hour=3)

    _manifest, result = run_pass(adapter, downloader)

    assert result.status == "raw_complete"
    assert len(downloader.nomads_calls) == 1
    assert "f003" in downloader.nomads_calls[0]
    assert {file.source for file in result.files if file.local_key == bundle_key(3)} == {"nomads"}
    assert adapter.object_store.read_bytes(bundle_key(3)) == NOMADS_BYTES
    grouped = entries_by_key(stored_manifest(adapter))
    assert_no_selection(grouped[bundle_key(3)])
    for hour in (0, 6, 9):
        assert_every_entry_carries_its_own_selection(grouped[bundle_key(hour)])


# --- 2.9a / 2.10 nothing to fetch on a completed cycle ----------------------------------------------------------


def test_2_9a_nothing_to_fetch_carries_the_stored_selections_in_memory_and_writes_nothing(tmp_path: Path) -> None:
    store = CountingObjectStore(tmp_path)
    adapter = make_adapter(store, FakeMetRepository(), BucketDownloader())
    _manifest, completed = run_pass(adapter, BucketDownloader())
    assert completed.status == "raw_complete"
    stored_bytes = store.read_bytes(MANIFEST_KEY)
    stored = json.loads(stored_bytes)
    store.writes.clear()

    manifest = adapter.build_manifest(CYCLE)
    built = json.loads(json.dumps(manifest.as_dict()))
    assert_no_selection(built["entries"])
    downloader = BucketDownloader()
    adapter.downloader = downloader
    result = adapter.download_plan(manifest)

    assert result.status == "already_done"
    assert downloader.calls == []
    assert MANIFEST_KEY not in store.writes
    assert store.read_bytes(MANIFEST_KEY) == stored_bytes
    in_memory = json.loads(json.dumps(manifest.as_dict()))
    assert in_memory["entries"] == stored["entries"]
    assert entry_of(in_memory, BUCKET_HOUR, "apcp")["metadata"]["idx_selector"]["accumulation_type"] == (
        "interval_bucket"
    )
