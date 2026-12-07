from __future__ import annotations

import importlib
import json
from dataclasses import replace
from datetime import datetime
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlparse

import pytest
import requests

from packages.common.object_store import LocalObjectStore, sha256_bytes

base = importlib.import_module("workers.data_adapters.base")
converter_module = importlib.import_module("workers.canonical_converter.converter")
cli_module = importlib.import_module("workers.data_adapters.cli")
ifs_module = importlib.import_module("workers.data_adapters.ifs_adapter")

CycleDiscovery = base.CycleDiscovery
DownloadManifest = base.DownloadManifest
ManifestEntry = base.ManifestEntry
parse_cycle_time = importlib.import_module("packages.common.contracts.time_normalization").parse_cycle_time
IFSCanonicalConverter = converter_module.IFSCanonicalConverter
IFSCanonicalConverterConfig = converter_module.IFSCanonicalConverterConfig
RawRecord = converter_module.RawRecord
FileUnavailableError = ifs_module.FileUnavailableError
FileTooLargeError = ifs_module.FileTooLargeError
IFSAdapter = ifs_module.IFSAdapter
IFSAdapterConfig = ifs_module.IFSAdapterConfig
DownloadedPayload = ifs_module.DownloadedPayload
RateLimitedError = ifs_module.RateLimitedError
NetworkDownloadError = ifs_module.NetworkDownloadError
ForbiddenSourceError = ifs_module.ForbiddenSourceError


@pytest.fixture(autouse=True)
def _reset_source_cooldowns_and_cycle_hours_env(monkeypatch: Any) -> Any:
    # The per-source cooldown table is module-level; reset around every test so a
    # rate-limit case cannot leak a cooldown into an unrelated case.
    monkeypatch.delenv("IFS_CYCLE_HOURS_UTC", raising=False)
    IFSAdapter.reset_source_cooldowns()
    yield
    IFSAdapter.reset_source_cooldowns()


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
        return self.cycles.get((kwargs["source_id"], kwargs["cycle_time"]))


class FakeCanonicalRepository:
    def __init__(self) -> None:
        self.products: dict[str, dict[str, Any]] = {}
        self.cycles: dict[tuple[str, datetime], dict[str, Any]] = {}

    def get_canonical_product(self, *, canonical_product_id: str) -> dict[str, Any] | None:
        product = self.products.get(canonical_product_id)
        return dict(product) if product is not None else None

    def list_canonical_products(self, *, source_id: str, cycle_time: datetime) -> list[dict[str, Any]]:
        return [
            dict(product)
            for product in self.products.values()
            if product.get("source_id") == source_id and product.get("cycle_time") == cycle_time
        ]

    def upsert_canonical_product(self, record: dict[str, Any]) -> dict[str, Any]:
        self.products[record["canonical_product_id"]] = dict(record)
        return self.products[record["canonical_product_id"]]

    def update_forecast_cycle(self, **kwargs: Any) -> dict[str, Any]:
        key = (kwargs["source_id"], kwargs["cycle_time"])
        cycle = self.cycles.setdefault(key, {"source_id": kwargs["source_id"], "cycle_time": kwargs["cycle_time"]})
        for field in ("status", "error_code", "error_message"):
            if kwargs.get(field) is not None:
                cycle[field] = kwargs[field]
        return cycle


def build_adapter(
    tmp_path: Path,
    *,
    repository: FakeMetRepository | None = None,
    downloader: Any | None = None,
    availability_checker: Any | None = None,
    max_retries: int = 1,
    max_file_size_bytes: int = 500 * 1024 * 1024,
    sleeper: Any | None = None,
    clock: Any | None = None,
    rate_limit_cooldown_seconds: int = 1800,
) -> IFSAdapter:
    config = IFSAdapterConfig(
        workspace_root=tmp_path,
        max_retries=max_retries,
        retry_backoff_seconds=(0,),
        max_file_size_bytes=max_file_size_bytes,
        rate_limit_cooldown_seconds=rate_limit_cooldown_seconds,
    )
    return IFSAdapter(
        config=config,
        repository=repository or FakeMetRepository(),
        object_store=LocalObjectStore(tmp_path),
        downloader=downloader or (lambda _url: b"GRIB IFS mock bytes 7777"),
        availability_checker=availability_checker or (lambda _url: True),
        sleeper=sleeper or (lambda _seconds: None),
        clock=clock,
    )


def one_entry_manifest(tmp_path: Path, expected_checksum: str | None = None) -> tuple[IFSAdapter, DownloadManifest]:
    adapter = build_adapter(tmp_path)
    cycle_time = parse_cycle_time("2026050100")
    entry = ManifestEntry(
        remote_url="ecmwf-opendata://ecmwf/ifs/2026050100/ifs.t00z.f000.2t.grib2",
        local_key="raw/IFS/2026050100/ifs.t00z.f000.2t.grib2",
        variable="2t",
        forecast_hour=0,
        expected_checksum=expected_checksum,
        metadata={"cycle_time": cycle_time.isoformat()},
    )
    return adapter, DownloadManifest(source_id="IFS", cycle_time=cycle_time, entries=(entry,))


def http_429(retry_after: str = "120") -> HTTPError:
    headers = Message()
    headers["Retry-After"] = retry_after
    return HTTPError("mock://ifs", 429, "too many requests", headers, None)


def test_discover_cycles_normal_date_range_and_all_day_unavailable(tmp_path: Path) -> None:
    repository = FakeMetRepository()
    adapter = build_adapter(tmp_path, repository=repository, availability_checker=lambda _url: True)

    cycles = adapter.discover_cycles("2026-05-01")
    ranged = adapter.discover_cycles("2026-05-01", end_date="2026-05-03")

    assert [cycle.cycle_hour for cycle in cycles] == [0, 6, 12, 18]
    assert all(cycle.available for cycle in cycles)
    assert len(ranged) == 12
    assert {cycle["status"] for cycle in repository.cycles.values()} == {"discovered"}

    unavailable_repository = FakeMetRepository()
    unavailable_adapter = build_adapter(
        tmp_path / "unavailable",
        repository=unavailable_repository,
        availability_checker=lambda _url: False,
    )
    unavailable = unavailable_adapter.discover_cycles("2026-05-01")

    assert len(unavailable) == 4
    assert not any(cycle.available for cycle in unavailable)
    assert unavailable_repository.cycles == {}


def test_cycle_hours_env_narrows_ifs_discovery_and_data_source_config(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("IFS_CYCLE_HOURS_UTC", "0,12")
    repository = FakeMetRepository()
    calls: list[str] = []

    def checker(url: str) -> bool:
        calls.append(url)
        return True

    config = IFSAdapterConfig(workspace_root=tmp_path, preferred_source="aws", fallback_sources=())
    adapter = IFSAdapter(
        config=config,
        repository=repository,
        object_store=LocalObjectStore(tmp_path),
        availability_checker=checker,
        sleeper=lambda _seconds: None,
    )

    cycles = adapter.discover_cycles("2026-05-01")

    assert config.cycle_hours_utc == (0, 12)
    assert [cycle.cycle_hour for cycle in cycles] == [0, 12]
    assert repository.data_sources["IFS"]["config_json"]["cycle_hours_utc"] == [0, 12]
    assert [("t00z" in url, "t12z" in url) for url in calls] == [(True, False), (False, True)]
    assert all("t06z" not in url and "t18z" not in url for url in calls)


@pytest.mark.parametrize("env_value", ["12,0,12", "12, 0,12"])
def test_cycle_hours_env_normalizes_duplicate_unordered_ifs_hours(
    tmp_path: Path,
    monkeypatch: Any,
    env_value: str,
) -> None:
    monkeypatch.setenv("IFS_CYCLE_HOURS_UTC", env_value)

    config = IFSAdapterConfig(workspace_root=tmp_path)

    assert config.cycle_hours_utc == (0, 12)


@pytest.mark.parametrize("env_value", ["", "0,,12", "abc", "24", "-1"])
def test_cycle_hours_env_rejects_malformed_ifs_hours(
    tmp_path: Path,
    monkeypatch: Any,
    env_value: str,
) -> None:
    monkeypatch.setenv("IFS_CYCLE_HOURS_UTC", env_value)

    with pytest.raises(ValueError, match="IFS_CYCLE_HOURS_UTC"):
        IFSAdapterConfig(workspace_root=tmp_path)


def test_cycle_hours_direct_config_normalizes_duplicate_unordered_ifs_hours(tmp_path: Path) -> None:
    config = IFSAdapterConfig(workspace_root=tmp_path, cycle_hours_utc=(12, 0, 12))

    assert config.cycle_hours_utc == (0, 12)


@pytest.mark.parametrize("cycle_hours_utc", [(True,), ("12",), (12.5,)])
def test_cycle_hours_direct_config_rejects_non_integer_ifs_hours(
    tmp_path: Path,
    cycle_hours_utc: tuple[Any, ...],
) -> None:
    with pytest.raises(ValueError, match="cycle_hours_utc must contain integer UTC cycle hours"):
        IFSAdapterConfig(workspace_root=tmp_path, cycle_hours_utc=cycle_hours_utc)


def test_cycle_hours_env_unset_preserves_legacy_ifs_default(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.delenv("IFS_CYCLE_HOURS_UTC", raising=False)

    config = IFSAdapterConfig(workspace_root=tmp_path)

    assert config.cycle_hours_utc == (0, 6, 12, 18)


def test_explicit_four_cycle_ifs_config_keeps_06_18_lead_time_policy(tmp_path: Path) -> None:
    config = IFSAdapterConfig(workspace_root=tmp_path, cycle_hours_utc=(0, 6, 12, 18))

    assert config.cycle_hours_utc == (0, 6, 12, 18)
    assert config.forecast_end_hour_for_cycle(6) == 144
    assert config.forecast_end_hour_for_cycle(18) == 144
    assert config.as_data_source_config()["lead_time_policy"]["06"] == 144
    assert config.as_data_source_config()["lead_time_policy"]["18"] == 144


def test_discover_cycles_switches_source_when_primary_probe_fails(tmp_path: Path) -> None:
    calls: list[str] = []

    def checker(url: str) -> bool:
        calls.append(url)
        if "://aws/" in url:
            raise NetworkDownloadError("aws index slowed down")
        return "://azure/" in url

    adapter = build_adapter(
        tmp_path,
        availability_checker=checker,
    )

    cycles = adapter.discover_cycles("2026-05-01")

    assert all(cycle.available for cycle in cycles)
    assert all(cycle.probe_uri.startswith("ecmwf-opendata://azure/") for cycle in cycles)
    attempts = cycles[0].evidence["attempted_sources"]
    assert [attempt["source"] for attempt in attempts] == ["aws", "azure"]
    assert [attempt["status"] for attempt in attempts] == ["probe_failed", "discovered"]
    assert any("://aws/" in call for call in calls)
    assert any("://azure/" in call for call in calls)


def test_discover_cycles_all_ifs_mirrors_dns_failure_is_probe_failed(tmp_path: Path) -> None:
    repository = FakeMetRepository()
    calls: list[str] = []

    def checker(url: str) -> bool:
        calls.append(url)
        raise NetworkDownloadError(
            f"NameResolutionError for {url}?token=super-secret&X-Amz-Signature=secret-signature"
        )

    adapter = build_adapter(tmp_path, repository=repository, availability_checker=checker)

    discovery = next(cycle for cycle in adapter.discover_cycles("2026-06-08") if cycle.cycle_hour == 0)

    assert discovery.available is False
    assert discovery.status == "probe_failed"
    assert discovery.reason == "source_cycle_probe_failed"
    assert discovery.classifier == "network_error"
    assert discovery.retryable is True
    assert repository.cycles == {}
    assert [urlparse(call).netloc for call in calls[:4]] == ["aws", "azure", "google", "ecmwf"]
    attempts = discovery.evidence["attempted_sources"]
    assert [attempt["source"] for attempt in attempts] == ["aws", "azure", "google", "ecmwf"]
    assert {attempt["status"] for attempt in attempts} == {"probe_failed"}
    assert {attempt["error_class"] for attempt in attempts} == {"NetworkDownloadError"}
    assert all(set(attempt) == {"source", "uri", "status", "error_class", "error_message"} for attempt in attempts)
    assert discovery.evidence["attempted_source_count"] == 4
    assert discovery.evidence["emitted_attempt_count"] == 4
    assert discovery.evidence["omitted_attempt_count"] == 0
    assert all(attempt["uri"] for attempt in attempts)
    assert all(attempt["error_message"] for attempt in attempts)
    rendered = json.dumps(discovery.as_dict())
    assert "super-secret" not in rendered
    assert "secret-signature" not in rendered


def test_discover_cycles_sanitizes_probe_source_labels_and_bounds_attempt_evidence(tmp_path: Path) -> None:
    unsafe_sources = tuple(f"mirror-{index}?token=super-secret-{index}" for index in range(12))
    long_detail = "x" * 2000

    def checker(url: str) -> bool:
        raise NetworkDownloadError(
            f"DNS failed for {url}?signature=secret-signature access_key=secret-access-key {long_detail}"
        )

    config = IFSAdapterConfig(
        workspace_root=tmp_path,
        preferred_source=unsafe_sources[0],
        fallback_sources=unsafe_sources,
        max_retries=1,
        retry_backoff_seconds=(0,),
    )
    adapter = IFSAdapter(
        config=config,
        repository=FakeMetRepository(),
        object_store=LocalObjectStore(tmp_path),
        availability_checker=checker,
        sleeper=lambda _seconds: None,
    )

    discovery = next(cycle for cycle in adapter.discover_cycles("2026-06-08") if cycle.cycle_hour == 0)

    probe = discovery.evidence["probe"]
    attempts = discovery.evidence["attempted_sources"]
    assert discovery.status == "probe_failed"
    assert probe["preferred_source"] == "mirror-0"
    assert probe["source"] == "mirror-11"
    assert discovery.evidence["attempted_source_count"] == 12
    assert discovery.evidence["emitted_attempt_count"] == 8
    assert discovery.evidence["attempted_source_limit"] == 8
    assert discovery.evidence["omitted_attempt_count"] == 4
    assert [attempt["source"] for attempt in attempts] == [f"mirror-{index}" for index in range(8)]
    assert {attempt["status"] for attempt in attempts} == {"probe_failed"}
    assert all(set(attempt) == {"source", "uri", "status", "error_class", "error_message"} for attempt in attempts)
    assert all(len(attempt["error_message"]) <= 512 for attempt in attempts)
    assert all("truncated" in attempt["error_message"] for attempt in attempts)
    rendered = json.dumps(discovery.as_dict())
    assert "super-secret" not in rendered
    assert "secret-signature" not in rendered
    assert "secret-access-key" not in rendered


def test_discover_cycles_all_ifs_mirrors_unpublished_stays_unavailable(tmp_path: Path) -> None:
    repository = FakeMetRepository()

    def checker(url: str) -> bool:
        raise FileUnavailableError(f"Remote IFS file is unavailable: {url}")

    adapter = build_adapter(tmp_path, repository=repository, availability_checker=checker)

    discovery = next(cycle for cycle in adapter.discover_cycles("2026-06-08") if cycle.cycle_hour == 0)

    assert discovery.available is False
    assert discovery.status == "unavailable"
    assert discovery.reason == "source_cycle_unavailable"
    assert discovery.classifier == "unavailable"
    assert discovery.retryable is True
    assert repository.cycles == {}
    attempts = discovery.evidence["attempted_sources"]
    assert [attempt["source"] for attempt in attempts] == ["aws", "azure", "google", "ecmwf"]
    assert {attempt["status"] for attempt in attempts} == {"unavailable"}
    assert {attempt["error_class"] for attempt in attempts} == {"FileUnavailableError"}


def test_discover_cycles_all_ifs_mirrors_rate_limited_is_not_network_error(tmp_path: Path) -> None:
    def checker(url: str) -> bool:
        raise RateLimitedError(f"IFS source rate limited while checking {url}", retry_after_seconds=60)

    adapter = build_adapter(tmp_path, availability_checker=checker)

    discovery = next(cycle for cycle in adapter.discover_cycles("2026-06-08") if cycle.cycle_hour == 0)

    assert discovery.available is False
    assert discovery.status == "rate_limited"
    assert discovery.reason == "source_cycle_rate_limited"
    assert discovery.classifier == "rate_limited"
    assert discovery.retryable is True
    attempts = discovery.evidence["attempted_sources"]
    assert [attempt["source"] for attempt in attempts] == ["aws", "azure", "google", "ecmwf"]
    assert {attempt["status"] for attempt in attempts} == {"rate_limited"}
    assert {attempt["error_class"] for attempt in attempts} == {"RateLimitedError"}
    assert discovery.evidence["attempted_source_count"] == 4
    assert discovery.evidence["omitted_attempt_count"] == 0


def test_discover_cycles_mixed_unpublished_and_dns_failure_is_probe_failed(tmp_path: Path) -> None:
    def checker(url: str) -> bool:
        source = urlparse(url).netloc
        if source in {"aws", "google"}:
            raise FileUnavailableError(f"{source} not published")
        raise NetworkDownloadError(f"{source} DNS timeout token=super-secret")

    adapter = build_adapter(tmp_path, availability_checker=checker)

    discovery = next(cycle for cycle in adapter.discover_cycles("2026-06-08") if cycle.cycle_hour == 0)

    assert discovery.available is False
    assert discovery.status == "probe_failed"
    assert discovery.reason == "source_cycle_probe_failed"
    assert discovery.classifier == "network_error"
    assert discovery.retryable is True
    attempts = discovery.evidence["attempted_sources"]
    assert [attempt["source"] for attempt in attempts] == ["aws", "azure", "google", "ecmwf"]
    assert [attempt["status"] for attempt in attempts] == [
        "unavailable",
        "probe_failed",
        "unavailable",
        "probe_failed",
    ]
    rendered = json.dumps(discovery.as_dict())
    assert "super-secret" not in rendered


def test_discover_cycles_forbidden_source_remains_non_retryable(tmp_path: Path) -> None:
    # #3536: a forbidden mirror no longer ends the probe; only "every mirror forbidden" is forbidden.
    calls: list[str] = []

    def checker(url: str) -> bool:
        calls.append(url)
        raise ForbiddenSourceError(f"Remote IFS file is forbidden: {url}")

    adapter = build_adapter(tmp_path, availability_checker=checker)

    discovery = next(cycle for cycle in adapter.discover_cycles("2026-06-08") if cycle.cycle_hour == 0)

    assert discovery.available is False
    assert discovery.status == "forbidden"
    assert discovery.reason == "source_cycle_forbidden"
    assert discovery.classifier == "forbidden"
    assert discovery.retryable is False
    assert [urlparse(call).netloc for call in calls[:4]] == ["aws", "azure", "google", "ecmwf"]
    assert discovery.evidence["attempted_sources"] == [
        {
            "source": source,
            "uri": f"ecmwf-opendata://{source}/ifs/2026060800/ifs.t00z.f000.2t.grib2",
            "status": "forbidden",
            "error_class": "ForbiddenSourceError",
            "error_message": f"Remote IFS file is forbidden: ecmwf-opendata://{source}/ifs/2026060800/ifs.t00z.f000.2t.grib2",
        }
        for source in ("aws", "azure", "google", "ecmwf")
    ]


def test_ifs_cli_unavailable_cycle_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cycle_time = parse_cycle_time("2026053000")

    class UnavailableIFSAdapter:
        @classmethod
        def from_env(cls) -> "UnavailableIFSAdapter":
            return cls()

        def discover_cycles(self, _cycle_date: object) -> list[CycleDiscovery]:
            return [
                CycleDiscovery(
                    cycle_id="ifs_2026053000",
                    source_id="IFS",
                    cycle_time=cycle_time,
                    cycle_hour=0,
                    available=False,
                    status="unavailable",
                    reason="source_cycle_unavailable",
                    classifier="unavailable",
                    retryable=True,
                )
            ]

    monkeypatch.setattr(cli_module, "IFSAdapter", UnavailableIFSAdapter)

    with pytest.raises(SystemExit) as exc_info:
        cli_module._download_ifs("2026053000")

    captured = capsys.readouterr()
    assert exc_info.value.code == 1
    assert "IFS data not yet available for 2026053000" in captured.err
    assert json.loads(captured.out) == {
        "available": False,
        "classifier": "unavailable",
        "cycle_time": "2026-05-30T00:00:00+00:00",
        "evidence": {},
        "files": 0,
        "reason": "source_cycle_unavailable",
        "retry_count": 0,
        "retryable": True,
        "source_id": "IFS",
        "status": "unavailable",
        "total_bytes_written": 0,
    }


def test_ifs_cli_probe_failure_payload_preserves_redacted_attempted_mirrors(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cycle_time = parse_cycle_time("2026060800")
    attempted = [
        {
            "source": source,
            "uri": (
                f"ecmwf-opendata://user:password@{source}/ifs/2026060800/"
                "ifs.t00z.f000.2t.grib2?token=super-secret&X-Amz-Signature=secret-signature"
            ),
            "status": "probe_failed",
            "error_class": "NetworkDownloadError",
            "error_message": (
                f"DNS failed for ecmwf-opendata://user:password@{source}/ifs/2026060800/"
                "ifs.t00z.f000.2t.grib2?token=super-secret&X-Amz-Signature=secret-signature "
                "access_key=secret-access-key"
            ),
        }
        for source in ("aws", "azure", "google", "ecmwf")
    ]

    class ProbeFailedIFSAdapter:
        @classmethod
        def from_env(cls) -> "ProbeFailedIFSAdapter":
            return cls()

        def discover_cycles(self, _cycle_date: object) -> list[CycleDiscovery]:
            return [
                CycleDiscovery(
                    cycle_id="ifs_2026060800",
                    source_id="IFS",
                    cycle_time=cycle_time,
                    cycle_hour=0,
                    available=False,
                    status="probe_failed",
                    reason="source_cycle_probe_failed",
                    classifier="network_error",
                    retryable=True,
                    evidence={"attempted_sources": attempted},
                )
            ]

    monkeypatch.setattr(cli_module, "IFSAdapter", ProbeFailedIFSAdapter)

    with pytest.raises(SystemExit) as exc_info:
        cli_module._download_ifs("2026060800")

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert exc_info.value.code == 1
    assert "IFS availability probe failed for 2026060800" in captured.err
    assert payload["status"] == "probe_failed"
    assert payload["reason"] == "source_cycle_probe_failed"
    assert payload["classifier"] == "network_error"
    assert payload["retryable"] is True
    assert payload["files"] == 0
    assert payload["total_bytes_written"] == 0
    assert [item["source"] for item in payload["evidence"]["attempted_sources"]] == [
        "aws",
        "azure",
        "google",
        "ecmwf",
    ]
    rendered = json.dumps(payload)
    assert "super-secret" not in rendered
    assert "secret-signature" not in rendered
    assert "password" not in rendered
    assert "secret-access-key" not in rendered


def test_ifs_public_cli_probe_failure_exits_nonzero_with_single_bounded_json_payload(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cycle_time = parse_cycle_time("2026060800")
    attempted = [
        {
            "source": f"{source}?token=super-secret",
            "uri": (
                f"ecmwf-opendata://user:password@{source}/ifs/2026060800/"
                "ifs.t00z.f000.2t.grib2?token=super-secret&X-Amz-Signature=secret-signature"
            ),
            "status": "probe_failed",
            "error_class": "NetworkDownloadError",
            "error_message": (
                "temporary failure in name resolution "
                f"{source} "
                + "x" * 2000
                + " access_key=secret-access-key"
            ),
        }
        for source in ("aws", "azure", "google", "ecmwf", "extra-a", "extra-b", "extra-c", "extra-d", "extra-e")
    ]

    class ProbeFailedIFSAdapter:
        @classmethod
        def from_env(cls) -> "ProbeFailedIFSAdapter":
            return cls()

        def discover_cycles(self, _cycle_date: object) -> list[CycleDiscovery]:
            return [
                CycleDiscovery(
                    cycle_id="ifs_2026060800",
                    source_id="IFS",
                    cycle_time=cycle_time,
                    cycle_hour=0,
                    available=False,
                    status="probe_failed",
                    reason="source_cycle_probe_failed",
                    classifier="network_error",
                    retryable=True,
                    evidence={"attempted_sources": attempted},
                )
            ]

    monkeypatch.setattr(cli_module, "IFSAdapter", ProbeFailedIFSAdapter)

    with pytest.raises(SystemExit) as exc_info:
        cli_module.ifs_main(["download", "--cycle-time", "2026060800"])

    captured = capsys.readouterr()
    stdout_lines = [line for line in captured.out.splitlines() if line.strip()]
    assert exc_info.value.code == 1
    assert len(stdout_lines) == 1
    payload = json.loads(stdout_lines[0])
    assert payload["status"] == "probe_failed"
    assert payload["reason"] == "source_cycle_probe_failed"
    assert payload["classifier"] == "network_error"
    assert payload["retryable"] is True
    assert payload["files"] == 0
    assert payload["total_bytes_written"] == 0
    evidence = payload["evidence"]
    attempts = evidence["attempted_sources"]
    assert evidence["attempted_source_count"] == 9
    assert evidence["emitted_attempt_count"] == 8
    assert evidence["attempted_source_limit"] == 8
    assert evidence["omitted_attempt_count"] == 1
    assert len(attempts) == 8
    assert all(attempt["source"] for attempt in attempts)
    assert all(attempt["uri"] for attempt in attempts)
    assert {attempt["status"] for attempt in attempts} == {"probe_failed"}
    assert {attempt["error_class"] for attempt in attempts} == {"NetworkDownloadError"}
    assert all(attempt["error_message"] for attempt in attempts)
    assert all(set(attempt) == {"source", "uri", "status", "error_class", "error_message"} for attempt in attempts)
    assert all(len(attempt["error_message"]) <= 512 for attempt in attempts)
    rendered = json.dumps(payload)
    assert "super-secret" not in rendered
    assert "secret-signature" not in rendered
    assert "password" not in rendered
    assert "secret-access-key" not in rendered


def test_build_manifest_uses_cycle_specific_lead_policy_and_custom_hours(tmp_path: Path) -> None:
    adapter = build_adapter(tmp_path)

    manifest_00 = adapter.build_manifest("2026050100")
    manifest_06 = adapter.build_manifest("2026050106")
    custom = adapter.build_manifest("2026050112", forecast_hours=[0, 3, 6])

    assert len(manifest_00.entries) == 53 * 8
    assert manifest_00.metadata["max_lead_hours"] == 168
    assert manifest_00.metadata["physical_file_layout"] == "per_forecast_hour_bundle"
    assert manifest_00.metadata["physical_file_count"] == 53
    assert len({entry.local_key for entry in manifest_00.entries}) == 53
    assert manifest_00.entries[0].local_key == "raw/IFS/2026050100/ifs.t00z.f000.bundle.grib2"
    assert manifest_00.entries[-1].local_key == "raw/IFS/2026050100/ifs.t00z.f168.bundle.grib2"
    assert all(entry.metadata["bundle"]["layout"] == "per_forecast_hour" for entry in manifest_00.entries)
    assert all("cfgrib_filter_by_keys" in entry.metadata for entry in manifest_00.entries)
    assert sorted({entry.forecast_hour for entry in manifest_00.entries if entry.forecast_hour > 144}) == [
        150,
        156,
        162,
        168,
    ]
    assert adapter.object_store.exists("raw/IFS/2026050100/manifest.json")

    assert len(manifest_06.entries) == 49 * 8
    assert len({entry.local_key for entry in manifest_06.entries}) == 49
    assert manifest_06.metadata["max_lead_hours"] == 144

    assert len(custom.entries) == 3 * 8
    assert len({entry.local_key for entry in custom.entries}) == 3
    assert sorted({entry.forecast_hour for entry in custom.entries}) == [0, 3, 6]


def test_build_manifest_with_split_workspace_and_object_store_uses_prefixed_manifest_uri(tmp_path: Path) -> None:
    workspace_root = tmp_path / "workspace"
    object_store_root = tmp_path / "object-store"
    adapter = IFSAdapter(
        config=IFSAdapterConfig(
            workspace_root=workspace_root,
            object_store_root=object_store_root,
            object_store_prefix="s3://nhms-prod",
        ),
        repository=FakeMetRepository(),
        downloader=lambda _url: b"GRIB IFS mock bytes 7777",
        availability_checker=lambda _url: True,
        sleeper=lambda _seconds: None,
    )

    manifest = adapter.build_manifest("2026050100", forecast_hours=[0])

    assert manifest.manifest_uri == "s3://nhms-prod/raw/IFS/2026050100/manifest.json"
    assert (object_store_root / "raw" / "IFS" / "2026050100" / "manifest.json").exists()
    assert not (workspace_root / "raw").exists()


def test_manifest_uses_one_physical_ifs_bundle_per_forecast_hour(tmp_path: Path) -> None:
    adapter = build_adapter(tmp_path)

    manifest = adapter.build_manifest("2026050100", forecast_hours=[0])

    assert len(manifest.entries) == 8
    assert {entry.local_key for entry in manifest.entries} == {"raw/IFS/2026050100/ifs.t00z.f000.bundle.grib2"}
    assert {entry.remote_url for entry in manifest.entries} == {
        adapter.remote_bundle_url("2026050100", 0, tuple(adapter.config.variables))
    }
    assert all(entry.metadata["bundle"]["variables"] == list(adapter.config.variables) for entry in manifest.entries)
    assert all(
        entry.metadata["logical_remote_url"] == adapter.remote_url("2026050100", 0, entry.variable)
        for entry in manifest.entries
    )


def test_download_plan_downloads_ifs_bundle_once_for_logical_entries(tmp_path: Path) -> None:
    content = b"GRIB bundled IFS payload 7777"
    calls: list[str] = []

    def downloader(url: str) -> bytes:
        calls.append(url)
        return content

    adapter = build_adapter(tmp_path, downloader=downloader)
    manifest = adapter.build_manifest("2026050100", forecast_hours=[0])

    result = adapter.download_plan(manifest)

    assert result.status == "raw_complete"
    assert len(result.files) == 8
    assert {file.local_key for file in result.files} == {"raw/IFS/2026050100/ifs.t00z.f000.bundle.grib2"}
    assert calls == [manifest.entries[0].remote_url]
    assert adapter.object_store.read_bytes(manifest.entries[0].local_key) == content


def test_build_manifest_honors_env_forecast_end_hour_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IFS_FORECAST_END_HOUR", "144")
    adapter = build_adapter(tmp_path)

    manifest = adapter.build_manifest("2026050100")

    assert len(manifest.entries) == 49 * 8
    assert manifest.metadata["max_lead_hours"] == 144
    assert manifest.entries[-1].local_key == "raw/IFS/2026050100/ifs.t00z.f144.bundle.grib2"


def test_segmented_forecast_end_hour_override_must_be_native_hour(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("IFS_FORECAST_RESOLUTION_SEGMENTS", "144:3,360:6")
    monkeypatch.setenv("IFS_FORECAST_END_HOUR", "147")
    adapter = build_adapter(tmp_path)

    with pytest.raises(ValueError, match="native resolution schedule"):
        adapter.build_manifest("2026050100")


def test_build_manifest_honors_env_forecast_start_hour_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("IFS_FORECAST_START_HOUR", "3")
    monkeypatch.setenv("IFS_FORECAST_END_HOUR", "144")
    adapter = build_adapter(tmp_path)

    manifest = adapter.build_manifest("2026050100")

    assert len(manifest.entries) == 48 * 8
    assert manifest.entries[0].local_key == "raw/IFS/2026050100/ifs.t00z.f003.bundle.grib2"
    assert manifest.entries[-1].local_key == "raw/IFS/2026050100/ifs.t00z.f144.bundle.grib2"


@pytest.mark.parametrize(
    ("cycle_time", "forecast_hours"),
    [
        ("2026050106", [147]),
        ("2026050118", [147]),
        ("2026050100", [171]),
        ("2026050112", [171]),
    ],
)
def test_build_manifest_rejects_cycle_specific_invalid_forecast_hours(
    tmp_path: Path,
    cycle_time: str,
    forecast_hours: list[int],
) -> None:
    adapter = build_adapter(tmp_path)

    with pytest.raises(ValueError, match="IFS forecast hour"):
        adapter.build_manifest(cycle_time, forecast_hours=forecast_hours)


def test_download_plan_normal_idempotent_retry_and_mirror_switch(tmp_path: Path) -> None:
    content = b"GRIB IFS payload 7777"
    calls: list[str] = []

    def flaky_downloader(url: str) -> bytes:
        calls.append(url)
        if len(calls) == 1:
            raise RuntimeError("temporary network failure")
        return content

    adapter, manifest = one_entry_manifest(tmp_path, expected_checksum=sha256_bytes(content))
    adapter.downloader = flaky_downloader
    adapter.config = IFSAdapterConfig(
        workspace_root=tmp_path,
        max_retries=2,
        retry_backoff_seconds=(0,),
    )

    result = adapter.download_plan(manifest)

    assert result.status == "raw_complete"
    assert result.retry_count == 1
    assert result.files[0].status == "downloaded"
    assert calls == ["ecmwf-opendata://aws/ifs/2026050100/ifs.t00z.f000.2t.grib2"] * 2

    repository = adapter.repository
    repository.cycles[("IFS", manifest.cycle_time)] = {
        "source_id": "IFS",
        "cycle_time": manifest.cycle_time,
        "status": "raw_complete",
    }
    calls.clear()
    second = adapter.download_plan(manifest)

    assert second.status == "already_done"
    assert second.files[0].status == "already_done"
    assert calls == []

    mirror_calls: list[str] = []

    def mirror_downloader(url: str) -> bytes:
        mirror_calls.append(url)
        # AWS is now the default primary; fail it so the switch to the next cloud
        # mirror (azure) is exercised.
        if "://aws/" in url:
            raise RuntimeError("primary failed")
        return b"GRIB mirror payload 7777"

    mirror_adapter, mirror_manifest = one_entry_manifest(tmp_path / "mirror")
    mirror_adapter.downloader = mirror_downloader
    mirror_result = mirror_adapter.download_plan(mirror_manifest)

    assert mirror_result.status == "raw_complete"
    assert "://aws/" in mirror_calls[0]
    assert mirror_calls[:2] == ["ecmwf-opendata://aws/ifs/2026050100/ifs.t00z.f000.2t.grib2"] * 2
    assert "://azure/" in mirror_calls[2]


def test_raw_complete_untrusted_existing_object_is_redownloaded_not_already_done(tmp_path: Path) -> None:
    stale = b"GRIB IFS stale collision bytes"
    fresh = b"GRIB IFS fresh source bytes"
    downloads = 0

    def downloader(_url: str) -> bytes:
        nonlocal downloads
        downloads += 1
        return fresh

    adapter, manifest = one_entry_manifest(tmp_path)
    adapter.downloader = downloader
    adapter.object_store.write_bytes_atomic(manifest.entries[0].local_key, stale)
    adapter.repository.cycles[("IFS", manifest.cycle_time)] = {
        "source_id": "IFS",
        "cycle_time": manifest.cycle_time,
        "status": "raw_complete",
    }

    result = adapter.download_plan(manifest)

    assert result.status == "raw_complete"
    assert result.files[0].status == "downloaded"
    assert result.files[0].checksum == sha256_bytes(fresh)
    assert adapter.object_store.read_bytes(manifest.entries[0].local_key) == fresh
    assert downloads == 1


def test_raw_complete_trusted_existing_object_reuses_already_done(tmp_path: Path) -> None:
    content = b"GRIB IFS trusted existing bytes"
    downloads = 0

    def downloader(_url: str) -> bytes:
        nonlocal downloads
        downloads += 1
        return b"GRIB IFS should not download"

    adapter = build_adapter(tmp_path)
    manifest = adapter.build_manifest("2026050100", forecast_hours=[0])
    adapter.downloader = downloader
    adapter.object_store.write_bytes_atomic(manifest.entries[0].local_key, content)
    manifest.metadata["source_policy"] = adapter.source_policy_identity(manifest.cycle_time, [0])
    manifest.metadata["source_object_identity"] = adapter.source_object_identity(manifest.cycle_time, [0])
    manifest = replace(manifest, manifest_uri="raw/IFS/2026050100/prior_manifest.json")
    adapter.object_store.write_bytes_atomic(
        manifest.manifest_uri,
        json.dumps(manifest.as_dict(), sort_keys=True).encode("utf-8"),
    )
    adapter.repository.cycles[("IFS", manifest.cycle_time)] = {
        "source_id": "IFS",
        "cycle_time": manifest.cycle_time,
        "status": "raw_complete",
        "manifest_uri": manifest.manifest_uri,
    }

    result = adapter.download_plan(manifest)

    assert result.status == "already_done"
    assert result.files[0].status == "already_done"
    assert result.files[0].checksum == sha256_bytes(content)
    assert downloads == 0


@pytest.mark.parametrize(
    "payload",
    [
        b"GRIB oversized",
        DownloadedPayload(content=b"GRIB oversized", checksum="sha", bytes_written=len(b"GRIB oversized")),
    ],
)
def test_injected_payload_enforces_max_size_before_object_store_write(tmp_path: Path, payload: Any) -> None:
    adapter = build_adapter(tmp_path, downloader=lambda _url: payload, max_file_size_bytes=4)
    manifest = adapter.build_manifest("2026050100", forecast_hours=[0])
    entry = manifest.entries[0]

    result = adapter.download_plan(DownloadManifest(source_id="IFS", cycle_time=manifest.cycle_time, entries=(entry,)))

    assert result.status == "failed_download"
    assert result.files[0].error_code == "FILE_TOO_LARGE"
    assert not adapter.object_store.exists(entry.local_key)


def test_direct_client_retrieval_enforces_max_size_before_object_store_write(tmp_path: Path) -> None:
    original_read_bytes = Path.read_bytes
    read_calls: list[Path] = []

    def tracking_read_bytes(self: Path) -> bytes:
        read_calls.append(self)
        return original_read_bytes(self)

    class OversizedClient:
        def retrieve(self, **kwargs: Any) -> None:
            Path(kwargs["target"]).write_bytes(b"GRIB oversized direct payload")

    adapter = build_adapter(tmp_path, max_file_size_bytes=4)
    adapter.downloader = adapter._download_url
    adapter._client_for_source = lambda _source: OversizedClient()  # type: ignore[method-assign]
    ifs_module.Path.read_bytes = tracking_read_bytes
    manifest = adapter.build_manifest("2026050100", forecast_hours=[0])
    entry = manifest.entries[0]

    try:
        result = adapter.download_plan(
            DownloadManifest(source_id="IFS", cycle_time=manifest.cycle_time, entries=(entry,))
        )
    finally:
        ifs_module.Path.read_bytes = original_read_bytes

    assert result.status == "failed_download"
    assert result.files[0].error_code == "FILE_TOO_LARGE"
    assert "exceeded maximum size" in (result.files[0].error_message or "")
    assert not adapter.object_store.exists(entry.local_key)
    assert read_calls == []


def test_cdo_clip_enforces_output_size_before_reading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = build_adapter(tmp_path, max_file_size_bytes=4)
    raw = tmp_path / "raw.grib2"
    raw.write_bytes(b"GRIB input")

    def fake_run(argv: list[str], **_kwargs: Any) -> Any:
        Path(argv[-1]).write_bytes(b"GRIB oversized clipped payload")
        return type("R", (), {"returncode": 0, "stderr": b""})()

    monkeypatch.setattr(ifs_module.shutil, "which", lambda _name: "/usr/bin/cdo")
    monkeypatch.setattr(ifs_module.subprocess, "run", fake_run)

    with pytest.raises(FileTooLargeError):
        adapter._clip_grib_to_bbox(str(raw), "ecmwf-opendata://aws/ifs/file.grib2")


def test_source_object_identity_changes_when_remote_or_policy_content_changes(tmp_path: Path) -> None:
    first = build_adapter(tmp_path / "first")
    second = build_adapter(tmp_path / "second")
    second.config = IFSAdapterConfig(
        workspace_root=tmp_path / "second",
        preferred_source="aws",
        fallback_sources=("google",),
    )

    first_identity = first.source_object_identity("2026050100", [0, 3])
    second_identity = second.source_object_identity("2026050100", [0, 3])
    changed_policy_identity = first.source_object_identity("2026050100", [0])

    assert first_identity["identity_schema_version"] == "nhms.source_object_identity.v2"
    assert first_identity["manifest_digest"] != second_identity["manifest_digest"]
    assert first_identity["raw_entry_digest"] != second_identity["raw_entry_digest"]
    assert first_identity["manifest_digest"] != changed_policy_identity["manifest_digest"]
    assert first_identity["raw_entry_count"] == 16
    assert len(first_identity["raw_entry_samples"]) == 2


def test_source_object_identity_changes_when_same_key_content_changes(tmp_path: Path) -> None:
    adapter = build_adapter(tmp_path)
    manifest = adapter.build_manifest("2026050100", forecast_hours=[0])
    entry = manifest.entries[0]

    before = adapter.source_object_identity("2026050100", [0])
    adapter.object_store.write_bytes_atomic(entry.local_key, b"GRIB first IFS payload 7777")
    first = adapter.source_object_identity("2026050100", [0])
    adapter.object_store.write_bytes_atomic(entry.local_key, b"GRIB second IFS payload 7777")
    second = adapter.source_object_identity("2026050100", [0])

    assert before["raw_entry_digest"] != first["raw_entry_digest"]
    assert first["raw_entry_digest"] != second["raw_entry_digest"]
    assert first["raw_entry_samples"][0]["observed_raw_object"]["status"] == "present"
    assert first["raw_entry_samples"][0]["observed_raw_object"]["checksum"] != (
        second["raw_entry_samples"][0]["observed_raw_object"]["checksum"]
    )


def test_source_object_identity_blocks_oversized_raw_before_checksum(tmp_path: Path) -> None:
    adapter = build_adapter(tmp_path, max_file_size_bytes=4)
    manifest = adapter.build_manifest("2026050100", forecast_hours=[0])
    entry = manifest.entries[0]
    adapter.object_store.write_bytes_atomic(entry.local_key, b"GRIB IFS oversized raw payload")
    original_store = adapter.object_store

    class NoChecksumStore:
        def exists(self, key_or_uri: str) -> bool:
            return original_store.exists(key_or_uri)

        def size(self, key_or_uri: str) -> int:
            return original_store.size(key_or_uri)

        def checksum(self, key_or_uri: str) -> str:
            del key_or_uri
            raise AssertionError("oversized raw object must block before checksum")

    adapter.object_store = NoChecksumStore()  # type: ignore[assignment]

    identity = adapter.source_object_identity(manifest.cycle_time, [0])
    observation = identity["raw_entry_observation_digest_by_key"][entry.local_key]

    assert observation["status"] == "oversized"
    assert observation["checksum"] is None


def test_downloaded_manifest_identity_feeds_ifs_canonical_readiness_and_blocks_stale_reuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = build_adapter(tmp_path)
    manifest = adapter.build_manifest("2026050100", forecast_hours=[0, 3])
    pre_download_identity = manifest.metadata["source_object_identity"]
    assert pre_download_identity["raw_entry_samples"][0]["observed_raw_object"]["status"] == "missing"

    adapter.downloader = lambda url: f"GRIB IFS fixture {url}".encode("utf-8")

    download = adapter.download_plan(manifest)

    observed_identity = adapter.source_object_identity(manifest.cycle_time, [0, 3])
    persisted_manifest = adapter.load_manifest(manifest.manifest_uri or "")
    assert download.status == "raw_complete"
    assert manifest.metadata["source_object_identity"] == observed_identity
    assert persisted_manifest.metadata["source_object_identity"] == observed_identity
    assert observed_identity["raw_entry_samples"][0]["observed_raw_object"]["status"] == "present"
    assert observed_identity["raw_entry_digest"] != pre_download_identity["raw_entry_digest"]

    repository = FakeCanonicalRepository()
    converter = IFSCanonicalConverter(
        config=IFSCanonicalConverterConfig(workspace_root=tmp_path),
        repository=repository,
        object_store=LocalObjectStore(tmp_path),
    )

    def read_record(entry: dict[str, Any]) -> Any:
        variable = str(entry["variable"])
        forecast_hour = int(entry["forecast_hour"])
        values_by_variable = {
            "2t": 285.0 + forecast_hour,
            "2d": 278.0,
            "10u": 3.0,
            "10v": 4.0,
            "tp": forecast_hour * 0.001,
            "sp": 101325.0,
            "ssr": forecast_hour * 3600.0 * 100.0,
            "str": forecast_hour * 3600.0 * -50.0,
        }
        return RawRecord(
            source_file=converter.object_store.uri_for_key(str(entry["local_key"])),
            native_variable=variable,
            forecast_hour=forecast_hour,
            values=(values_by_variable[variable],),
            longitudes=(0.0,),
            latitudes=(0.0,),
            shape=(1,),
        )

    monkeypatch.setattr(converter, "_read_record", read_record)

    conversion = converter.convert_manifest(manifest.as_dict())
    readiness = converter.canonical_readiness(
        cycle_time=manifest.cycle_time,
        forecast_hours=[0, 3],
        policy_identity=manifest.metadata["source_policy"],
        source_object_identity=observed_identity,
        canonical_product_id="canon_ifs_2026050100",
        model_id="model_a",
        basin_id="basin_a",
    )

    assert conversion.status == "canonical_ready"
    assert readiness.ready is True
    lineage_identity = repository.products["IFS_2026050100_air_temperature_2m_f000"]["lineage_json"][
        "source_object_identity"
    ]
    assert lineage_identity == observed_identity
    assert lineage_identity["raw_entry_samples"][0]["observed_raw_object"]["status"] == "present"

    changed_entry = manifest.entries[0]
    adapter.object_store.write_bytes_atomic(changed_entry.local_key, b"GRIB IFS changed fixture bytes")
    changed_identity = adapter.source_object_identity(manifest.cycle_time, [0, 3])
    stale_readiness = converter.canonical_readiness(
        cycle_time=manifest.cycle_time,
        forecast_hours=[0, 3],
        policy_identity=manifest.metadata["source_policy"],
        source_object_identity=changed_identity,
        canonical_product_id="canon_ifs_2026050100",
        model_id="model_a",
        basin_id="basin_a",
    )

    assert changed_identity["raw_entry_digest"] != observed_identity["raw_entry_digest"]
    assert stale_readiness.ready is False
    assert stale_readiness.evidence["reason"] == "canonical_identity_mismatch"
    assert stale_readiness.evidence["source_object_identity_matched"] is False


def test_download_plan_rate_limit_switches_mirror_without_sleeping_first(tmp_path: Path) -> None:
    sleeps: list[float] = []
    calls: list[str] = []

    def downloader(url: str) -> bytes:
        calls.append(url)
        if "://aws/" in url:
            raise http_429("120")
        return b"GRIB rate limit fallback 7777"

    adapter = build_adapter(
        tmp_path,
        downloader=downloader,
        sleeper=sleeps.append,
    )
    manifest = adapter.build_manifest("2026050100", forecast_hours=[0])
    single = DownloadManifest(source_id="IFS", cycle_time=manifest.cycle_time, entries=(manifest.entries[0],))

    result = adapter.download_plan(single)

    assert result.status == "raw_complete"
    assert sleeps == []
    assert "://aws/" in calls[0]
    assert "://azure/" in calls[1]


def test_download_plan_every_mirror_unavailable_records_http_404(tmp_path: Path) -> None:
    # #3536: no polling any more; a file no mirror has fails at once with HTTP_404, without sleeping.
    repository = FakeMetRepository()
    sleeps: list[float] = []

    def unavailable(_url: str) -> bytes:
        raise FileUnavailableError("not published", attempts=1)

    adapter, manifest = one_entry_manifest(tmp_path)
    adapter.repository = repository
    adapter.downloader = unavailable
    adapter.sleeper = sleeps.append

    result = adapter.download_plan(manifest)

    cycle = repository.cycles[("IFS", manifest.cycle_time)]
    assert result.status == "failed_download"
    assert cycle["status"] == "failed_download"
    assert cycle["error_code"] == "HTTP_404"
    assert sleeps == []


def test_download_plan_persistent_rate_limit_records_failure(tmp_path: Path) -> None:
    adapter = build_adapter(tmp_path, downloader=lambda _url: (_ for _ in ()).throw(http_429("10")))
    manifest = adapter.build_manifest("2026050100", forecast_hours=[0])
    single = DownloadManifest(source_id="IFS", cycle_time=manifest.cycle_time, entries=(manifest.entries[0],))

    result = adapter.download_plan(single)

    assert result.status == "failed_download"
    assert result.files[0].error_code == "RATE_LIMITED"
    assert "rate limited" in (result.files[0].error_message or "")


def test_verify_manifest_pass_missing_empty_and_checksum(tmp_path: Path) -> None:
    content = b"GRIB checksum payload 7777"
    checksum = sha256_bytes(content)
    adapter, manifest = one_entry_manifest(tmp_path, expected_checksum=checksum)
    entry = manifest.entries[0]
    adapter.object_store.write_bytes_atomic(entry.local_key, content)

    assert adapter.verify_manifest(manifest).passed is True

    missing = DownloadManifest(
        source_id="IFS",
        cycle_time=manifest.cycle_time,
        entries=(
            ManifestEntry(
                remote_url=entry.remote_url,
                local_key="raw/IFS/2026050100/missing.grib2",
                variable="2t",
                forecast_hour=0,
            ),
        ),
    )
    missing_result = adapter.verify_manifest(missing)
    assert missing_result.status == "failed"
    assert missing_result.failures[0].error_code == "MISSING_FILE"

    adapter.object_store.write_bytes_atomic(entry.local_key, b"")
    empty_result = adapter.verify_manifest(manifest)
    assert empty_result.status == "failed"
    assert empty_result.failures[0].error_code == "EMPTY_FILE"


def test_verify_manifest_checksum_mismatch(tmp_path: Path) -> None:
    content = b"GRIB checksum payload 7777"
    adapter, manifest = one_entry_manifest(tmp_path, expected_checksum="bad")
    entry = manifest.entries[0]
    adapter.object_store.write_bytes_atomic(entry.local_key, content)

    result = adapter.verify_manifest(manifest)

    assert result.status == "failed"
    assert result.failures[0].error_code == "CHECKSUM_MISMATCH"


def test_verify_manifest_invalid_grib(tmp_path: Path) -> None:
    adapter, manifest = one_entry_manifest(tmp_path)
    entry = manifest.entries[0]
    adapter.object_store.write_bytes_atomic(entry.local_key, b"<html>error</html>")

    result = adapter.verify_manifest(manifest)

    assert result.status == "failed"
    assert result.failures[0].error_code == "INVALID_GRIB"


def test_initialize_data_source_registers_correctly_and_is_idempotent(tmp_path: Path) -> None:
    repository = FakeMetRepository()
    adapter = build_adapter(tmp_path, repository=repository)

    adapter.initialize_data_source()
    adapter.initialize_data_source()

    assert len(repository.data_sources) == 1
    assert repository.ensure_calls == 2
    source = repository.data_sources["IFS"]
    assert source["source_name"] == "IFS Open Data"
    assert source["native_format"] == "GRIB2"
    assert source["adapter_name"] == "ifs_adapter"
    assert source["config_json"]["lead_time_policy"]["06"] == 144
    assert source["config_json"]["lead_time_policy"]["resolution_segments"] == [[144, 3], [360, 6]]


def http_503(message: str = "SlowDown") -> HTTPError:
    return HTTPError("mock://ifs", 503, message, Message(), None)


def requests_http_error(status_code: int, reason: str = "Slow Down") -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status_code
    response.reason = reason
    response.url = "mock://ifs"
    return requests.HTTPError(f"{status_code} {reason}", response=response)


def _single_entry_manifest(adapter: IFSAdapter) -> DownloadManifest:
    manifest = adapter.build_manifest("2026050100", forecast_hours=[0])
    return DownloadManifest(source_id="IFS", cycle_time=manifest.cycle_time, entries=(manifest.entries[0],))


def test_sources_default_order_is_cloud_first_ecmwf_last() -> None:
    assert IFSAdapterConfig().sources() == ("aws", "azure", "google", "ecmwf")


def test_sources_env_override_preserves_ecmwf_tail_with_all_four(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IFS_OPEN_DATA_SOURCE", "azure")
    monkeypatch.setenv("IFS_OPEN_DATA_FALLBACK_SOURCES", "google,aws,ecmwf")

    assert IFSAdapterConfig().sources() == ("azure", "google", "aws", "ecmwf")


def test_sources_pins_ecmwf_last_even_when_configured_first() -> None:
    config = IFSAdapterConfig(preferred_source="ecmwf", fallback_sources=("aws", "azure"))

    assert config.sources() == ("aws", "azure", "ecmwf")


def test_sources_omits_ecmwf_when_not_configured() -> None:
    # Explicit config without ecmwf must be respected; ecmwf is never force-injected.
    config = IFSAdapterConfig(preferred_source="aws", fallback_sources=("azure", "google"))

    assert config.sources() == ("aws", "azure", "google")
    assert "ecmwf" not in config.sources()


@pytest.mark.parametrize(
    ("raise_value", "aws_attempts", "cools"),
    [
        # #3536: any 503 is rate limiting, by status, whatever its reason phrase: one request, cooldown.
        (http_503("SlowDown"), 1, True),
        (requests_http_error(503, "Slow Down"), 1, True),
        (http_503("Backend Busy"), 1, True),
        (requests_http_error(503, ""), 1, True),
        # "503 SlowDown" only as message text, no status: a network error (retried, no cooldown).
        (RuntimeError("503 SlowDown: please reduce your request rate"), 2, False),
    ],
)
def test_http_503_or_slowdown_text_switches_mirror(
    tmp_path: Path, raise_value: Exception, aws_attempts: int, cools: bool
) -> None:
    calls: list[str] = []

    def downloader(url: str) -> bytes:
        calls.append(url)
        if "://aws/" in url:
            raise raise_value
        return b"GRIB slowdown fallback 7777"

    adapter = build_adapter(
        tmp_path,
        downloader=downloader,
        max_retries=1,
    )

    result = adapter.download_plan(_single_entry_manifest(adapter))

    assert result.status == "raw_complete"
    assert ["://aws/" in call for call in calls] == [True] * aws_attempts + [False]
    assert "://azure/" in calls[-1]
    assert ("aws" in ifs_module._IFS_SOURCE_COOLDOWN_UNTIL) is cools


def test_real_download_path_caps_multiurl_retries_for_outer_mirror_switch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    adapter = build_adapter(tmp_path)

    class FakeClient:
        use_sas_token = False
        verify = True
        session = _RecordingSession()
        preserve_request_order = False

        def _get_urls(self, _request: dict[str, Any], *, target: str, use_index: bool) -> Any:
            assert use_index is True
            return SimpleNamespace(urls=["https://example.test/file.grib2"], target=target)

    def fake_download(urls: Any, target: str, **kwargs: Any) -> int:
        calls.append({"urls": urls, "target": target, **kwargs})
        Path(target).write_bytes(b"GRIB capped retry payload")
        return 25

    monkeypatch.setattr("multiurl.download", fake_download)
    adapter._client_for_source = lambda _source: FakeClient()  # type: ignore[method-assign]

    payload = adapter._download_url("ecmwf-opendata://aws/ifs/2026050100/ifs.t00z.f000.2t.grib2", clip=False)

    assert payload.content == b"GRIB capped retry payload"
    assert calls[0]["maximum_retries"] == 1
    assert calls[0]["retry_after"] == 0
    assert calls[0]["timeout"] == adapter.config.request_timeout_seconds
    assert calls[0]["fake_headers"] == {}


def test_real_download_path_passes_slash_separated_bundle_params_to_ecmwf_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests_seen: list[dict[str, Any]] = []
    adapter = build_adapter(tmp_path)

    class FakeClient:
        use_sas_token = False
        verify = True
        session = _RecordingSession()
        preserve_request_order = False

        def _get_urls(self, request: dict[str, Any], *, target: str, use_index: bool) -> Any:
            requests_seen.append(dict(request))
            assert use_index is True
            return SimpleNamespace(urls=["https://example.test/file.grib2"], target=target)

    def fake_download(_urls: Any, target: str, **_kwargs: Any) -> int:
        Path(target).write_bytes(b"GRIB bundled params payload")
        return 27

    monkeypatch.setattr("multiurl.download", fake_download)
    adapter._client_for_source = lambda _source: FakeClient()  # type: ignore[method-assign]

    payload = adapter._download_url(
        "ecmwf-opendata://aws/ifs/2026050100/ifs.t00z.f000.2t,2d,10u,10v,tp,sp,ssr,str.grib2",
        clip=False,
    )

    assert payload.content == b"GRIB bundled params payload"
    assert requests_seen[0]["param"] == "2t/2d/10u/10v/tp/sp/ssr/str"


def test_all_cloud_mirrors_rate_limited_falls_back_to_ecmwf(tmp_path: Path) -> None:
    calls: list[str] = []

    def downloader(url: str) -> bytes:
        calls.append(url)
        if "://ecmwf/" in url:
            return b"GRIB ecmwf last-resort 7777"
        raise http_503("SlowDown")

    adapter = build_adapter(
        tmp_path,
        downloader=downloader,
        max_retries=0,
    )

    result = adapter.download_plan(_single_entry_manifest(adapter))

    assert result.status == "raw_complete"
    assert "://ecmwf/" in calls[-1]
    assert any("://aws/" in url for url in calls)


def test_all_sources_rate_limited_fails_without_sleeping(tmp_path: Path) -> None:
    now = {"t": 1000.0}
    sleeps: list[float] = []

    def clock() -> float:
        return now["t"]

    def sleeper(seconds: float) -> None:
        sleeps.append(seconds)
        now["t"] += seconds

    def downloader(_url: str) -> bytes:
        raise http_503("SlowDown")

    config = IFSAdapterConfig(
        workspace_root=tmp_path,
        preferred_source="aws",
        fallback_sources=("azure",),
        max_retries=0,
    )
    adapter = IFSAdapter(
        config=config,
        repository=FakeMetRepository(),
        object_store=LocalObjectStore(tmp_path),
        downloader=downloader,
        sleeper=sleeper,
        clock=clock,
    )

    result = adapter.download_plan(_single_entry_manifest(adapter))

    # #3536: no wait inside the command; every mirror rate limited fails the file at once.
    assert result.status == "failed_download"
    assert result.files[0].error_code == "RATE_LIMITED"
    assert sleeps == []


def test_rate_limited_source_is_skipped_until_cooldown_expires(tmp_path: Path) -> None:
    now = {"t": 1000.0}

    def clock() -> float:
        return now["t"]

    calls: list[str] = []

    def downloader(url: str) -> bytes:
        calls.append(url)
        if "://aws/" in url:
            raise http_503("SlowDown")
        return b"GRIB cooldown fallback 7777"

    adapter = build_adapter(
        tmp_path,
        downloader=downloader,
        max_retries=0,
        clock=clock,
        rate_limit_cooldown_seconds=1800,
    )

    first = adapter.download_plan(_single_entry_manifest(adapter))
    assert first.status == "raw_complete"
    assert calls[0].endswith("ifs.t00z.f000.2t,2d,10u,10v,tp,sp,ssr,str.grib2")
    assert "://aws/" in calls[0]

    # Second pass while still inside cooldown: aws must be skipped entirely.
    calls.clear()
    second_manifest = adapter.build_manifest("2026050106", forecast_hours=[0])
    second = adapter.download_plan(
        DownloadManifest(source_id="IFS", cycle_time=second_manifest.cycle_time, entries=(second_manifest.entries[0],))
    )
    assert second.status == "raw_complete"
    assert all("://aws/" not in url for url in calls)
    assert "://azure/" in calls[0]

    # Advance the clock past cooldown: aws is tried again (and 503s, then falls back).
    now["t"] += 1801.0
    calls.clear()
    third_manifest = adapter.build_manifest("2026050112", forecast_hours=[0])
    third = adapter.download_plan(
        DownloadManifest(source_id="IFS", cycle_time=third_manifest.cycle_time, entries=(third_manifest.entries[0],))
    )
    assert third.status == "raw_complete"
    assert "://aws/" in calls[0]


# #3537: urllib3 puts the request target without scheme into connection errors;
# the Azure SAS signature in its query must not reach any IFS evidence.
SIGNED_REQUEST_TARGET = "/c/f.grib2?a=1&sig=FAKESIG0000&se=2099-01-01"
SIGNED_CONNECTION_ERROR_TEXT = (
    "HTTPSConnectionPool(host='mirror.example.invalid', port=443): Max retries exceeded with url: "
    f"{SIGNED_REQUEST_TARGET} (Caused by ConnectTimeoutError())"
)


def _assert_signed_target_redacted(text: str | None) -> None:
    assert text
    assert "FAKESIG0000" not in text
    assert "se=2099-01-01" not in text


class _HeadResponse:
    def __init__(self, headers: dict[str, str]) -> None:
        self.ok = True
        self.headers = dict(headers)
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _RecordingSession:
    """A session for fake clients: ``head`` records its call and answers 200 (#3562).

    The adapter sends one HEAD itself before ``multiurl.download``; ``raised`` makes that HEAD fail.
    """

    def __init__(self, headers: dict[str, str] | None = None, raised: BaseException | None = None) -> None:
        self.answer_headers = dict(headers or {})
        self.raised = raised
        self.heads: list[tuple[str, dict[str, Any]]] = []
        self.responses: list[_HeadResponse] = []

    def head(self, url: str, **kwargs: Any) -> _HeadResponse:
        self.heads.append((url, kwargs))
        if self.raised is not None:
            raise self.raised
        response = _HeadResponse(self.answer_headers)
        self.responses.append(response)
        return response


class _SignedUrlFakeClient:
    use_sas_token = False
    verify = True
    session = _RecordingSession()
    preserve_request_order = False

    def _get_urls(self, _request: dict[str, Any], *, target: str, use_index: bool) -> Any:
        return SimpleNamespace(urls=["https://mirror.example.invalid/c/f.grib2"], target=target)


@pytest.mark.parametrize(
    ("raised", "message_prefix"),
    [
        pytest.param(
            requests.ConnectionError(SIGNED_CONNECTION_ERROR_TEXT),
            "Network error while downloading ",
            id="oserror-clause",
        ),
        pytest.param(
            Exception(SIGNED_CONNECTION_ERROR_TEXT),
            "Failed to retrieve IFS Open Data ",
            id="generic-clause",
        ),
    ],
)
def test_download_url_network_errors_drop_signed_request_target_query(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    raised: Exception,
    message_prefix: str,
) -> None:
    repository = FakeMetRepository()
    adapter = build_adapter(tmp_path, repository=repository, max_retries=0)
    adapter.downloader = adapter._download_url  # type: ignore[method-assign]
    adapter._client_for_source = lambda _source: _SignedUrlFakeClient()  # type: ignore[method-assign]

    def failing_download(_urls: Any, target: str, **_kwargs: Any) -> int:
        raise raised

    monkeypatch.setattr("multiurl.download", failing_download)

    with pytest.raises(NetworkDownloadError) as excinfo:
        adapter._download_url("ecmwf-opendata://azure/ifs/2026050100/ifs.t00z.f000.2t.grib2", clip=False)
    assert str(excinfo.value).startswith(message_prefix)
    _assert_signed_target_redacted(str(excinfo.value))
    assert "/c/f.grib2" in str(excinfo.value)

    manifest = _single_entry_manifest(adapter)
    result = adapter.download_plan(manifest)

    assert result.status == "failed_download"
    assert result.files[0].error_code == "NETWORK_ERROR"
    _assert_signed_target_redacted(result.files[0].error_message)
    assert "/c/f.grib2" in (result.files[0].error_message or "")
    cycle = repository.cycles[("IFS", manifest.cycle_time)]
    assert cycle["status"] == "failed_download"
    _assert_signed_target_redacted(cycle["error_message"])
    assert "/c/f.grib2" in cycle["error_message"]


def test_download_plan_unexpected_error_result_drops_signed_request_target_query(tmp_path: Path) -> None:
    repository = FakeMetRepository()
    adapter = build_adapter(tmp_path, repository=repository)

    def unexpected(_entry: Any) -> Any:
        raise RuntimeError(SIGNED_CONNECTION_ERROR_TEXT)

    adapter._download_entry = unexpected  # type: ignore[method-assign]
    manifest = _single_entry_manifest(adapter)

    result = adapter.download_plan(manifest)

    assert result.status == "failed_download"
    assert result.files[0].error_code == "UNEXPECTED_DOWNLOAD_ERROR"
    _assert_signed_target_redacted(result.files[0].error_message)
    assert "/c/f.grib2" in (result.files[0].error_message or "")
    cycle = repository.cycles[("IFS", manifest.cycle_time)]
    _assert_signed_target_redacted(cycle["error_message"])
    assert "/c/f.grib2" in cycle["error_message"]


def test_discovery_probe_error_evidence_drops_signed_request_target_query(tmp_path: Path) -> None:
    def checker(_url: str) -> bool:
        raise RuntimeError(SIGNED_CONNECTION_ERROR_TEXT)

    adapter = build_adapter(tmp_path, availability_checker=checker)

    discovery = next(cycle for cycle in adapter.discover_cycles("2026-06-08") if cycle.cycle_hour == 0)

    assert discovery.status == "probe_failed"
    attempts = discovery.evidence["attempted_sources"]
    assert attempts
    for attempt in attempts:
        _assert_signed_target_redacted(attempt["error_message"])
        assert "/c/f.grib2" in attempt["error_message"]
    assert "FAKESIG0000" not in json.dumps(discovery.as_dict())


# --- #3562: the adapter sends the one HEAD of an attempt ---
# Contract: openspec/changes/archive/2026-12-07-bound-ifs-attempt-to-one-timeout

FAKE_DATA_URL = "https://mirror.example.invalid/c/f.grib2"
FAKE_SAS_MARKER = "?sas=FAKE-SAS-MARKER"


class _SasFakeClient:
    """A fake azure client: ``_apply_sas_to_urls`` adds a marker to the URL of every entry, keeping its shape."""

    use_sas_token = True
    verify = True
    preserve_request_order = False

    def __init__(self, entry: Any, session: _RecordingSession) -> None:
        self.entry = entry
        self.session = session

    def _get_urls(self, _request: dict[str, Any], *, target: str, use_index: bool) -> Any:
        return SimpleNamespace(urls=[self.entry], target=target)

    def _apply_sas_to_urls(self, urls: list[Any]) -> list[Any]:
        return [
            (item[0] + FAKE_SAS_MARKER, *item[1:]) if isinstance(item, tuple) else item + FAKE_SAS_MARKER
            for item in urls
        ]


@pytest.mark.parametrize(
    ("entry", "signed_entry"),
    [
        pytest.param(FAKE_DATA_URL, FAKE_DATA_URL + FAKE_SAS_MARKER, id="plain-string"),
        pytest.param((FAKE_DATA_URL, [(0, 100)]), (FAKE_DATA_URL + FAKE_SAS_MARKER, [(0, 100)]), id="url-parts-tuple"),
    ],
)
def test_head_is_sent_to_the_sas_applied_url_and_its_headers_reach_multiurl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry: Any,
    signed_entry: Any,
) -> None:
    adapter = build_adapter(tmp_path)
    session = _RecordingSession(headers={"Accept-Ranges": "bytes", "Server": "AmazonS3", "Content-Length": "100"})
    calls: list[dict[str, Any]] = []

    def fake_download(urls: Any, target: str, **kwargs: Any) -> int:
        # Rule 5: the HEAD's response is closed before the transfer starts.
        calls.append({"urls": urls, "closed": [response.closed for response in session.responses], **kwargs})
        Path(target).write_bytes(b"GRIB sas payload")
        return 16

    monkeypatch.setattr("multiurl.download", fake_download)
    adapter._client_for_source = lambda _source: _SasFakeClient(entry, session)  # type: ignore[method-assign]

    payload = adapter._download_url("ecmwf-opendata://azure/ifs/2026050100/ifs.t00z.f000.2t.grib2", clip=False)

    assert payload.content == b"GRIB sas payload"
    assert session.heads == [
        (
            "https://mirror.example.invalid/c/f.grib2?sas=FAKE-SAS-MARKER",
            {"verify": True, "timeout": adapter.config.request_timeout_seconds, "allow_redirects": True},
        )
    ]
    assert len(calls) == 1
    assert calls[0]["urls"] == [signed_entry]
    assert calls[0]["closed"] == [True]
    assert calls[0]["fake_headers"] == {"accept-ranges": "bytes", "server": "AmazonS3", "content-length": "100"}
    assert calls[0]["maximum_retries"] == 1
    assert calls[0]["retry_after"] == 0
    assert calls[0]["timeout"] == adapter.config.request_timeout_seconds


def test_more_than_one_url_sends_no_head_and_no_fake_headers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = build_adapter(tmp_path)
    session = _RecordingSession()
    calls: list[dict[str, Any]] = []

    class TwoUrlClient:
        use_sas_token = False
        verify = True
        preserve_request_order = False

        def __init__(self) -> None:
            self.session = session

        def _get_urls(self, _request: dict[str, Any], *, target: str, use_index: bool) -> Any:
            urls = [("https://example.test/a.grib2", [(0, 10)]), ("https://example.test/b.grib2", [(0, 10)])]
            return SimpleNamespace(urls=urls, target=target)

    def fake_download(urls: Any, target: str, **kwargs: Any) -> int:
        calls.append({"urls": urls, **kwargs})
        Path(target).write_bytes(b"GRIB two urls")
        return 13

    monkeypatch.setattr("multiurl.download", fake_download)
    adapter._client_for_source = lambda _source: TwoUrlClient()  # type: ignore[method-assign]

    payload = adapter._download_url("ecmwf-opendata://aws/ifs/2026050100/ifs.t00z.f000.2t.grib2", clip=False)

    assert payload.content == b"GRIB two urls"
    assert session.heads == []
    assert len(calls) == 1
    assert "fake_headers" not in calls[0]
    assert calls[0]["maximum_retries"] == 1
    assert calls[0]["retry_after"] == 0
    assert calls[0]["timeout"] == adapter.config.request_timeout_seconds


def test_head_connection_error_drops_signed_request_target_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = build_adapter(tmp_path, max_retries=0)
    session = _RecordingSession(raised=requests.ConnectionError(SIGNED_CONNECTION_ERROR_TEXT))
    downloads: list[Any] = []

    class HeadFailingClient(_SignedUrlFakeClient):
        def __init__(self) -> None:
            self.session = session

    monkeypatch.setattr("multiurl.download", lambda *args, **kwargs: downloads.append((args, kwargs)))
    adapter._client_for_source = lambda _source: HeadFailingClient()  # type: ignore[method-assign]

    with pytest.raises(NetworkDownloadError) as excinfo:
        adapter._download_url("ecmwf-opendata://azure/ifs/2026050100/ifs.t00z.f000.2t.grib2", clip=False)

    assert str(excinfo.value).startswith("Network error while downloading ")
    _assert_signed_target_redacted(str(excinfo.value))
    assert "/c/f.grib2" in str(excinfo.value)
    assert isinstance(excinfo.value.__cause__, requests.ConnectionError)
    assert [url for url, _kwargs in session.heads] == ["https://mirror.example.invalid/c/f.grib2"]
    assert downloads == []


# --- #3565: every multiurl.download call passes the silent progress bar ---
# Contract: openspec/changes/archive/2026-12-07-silence-ifs-download-progress-bar
# (proposal.md rule 1, tasks.md 2.4).
# The several-URLs case pins that the keyword is passed; it does not show silence (the library's outer
# MultiDownloader is built without the keyword arguments and still writes a "<multiple>" bar line).


@pytest.mark.parametrize(
    "urls",
    [
        # The shape of the retry-cap fake (one URL: the only shape production reaches) ...
        pytest.param(["https://example.test/file.grib2"], id="one-url"),
        # ... and of #3562's several-URLs fake client (no HEAD, no fake_headers).
        pytest.param(
            [("https://example.test/a.grib2", [(0, 10)]), ("https://example.test/b.grib2", [(0, 10)])],
            id="several-urls",
        ),
    ],
)
def test_multiurl_download_is_called_with_the_silent_progress_bar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, urls: list[Any]
) -> None:
    adapter = build_adapter(tmp_path)
    calls: list[dict[str, Any]] = []

    class FakeClient:
        use_sas_token = False
        verify = True
        preserve_request_order = False

        def __init__(self) -> None:
            self.session = _RecordingSession()

        def _get_urls(self, _request: dict[str, Any], *, target: str, use_index: bool) -> Any:
            return SimpleNamespace(urls=list(urls), target=target)

    def fake_download(_urls: Any, target: str, **kwargs: Any) -> int:
        calls.append(kwargs)
        Path(target).write_bytes(b"GRIB silent bar")
        return 15

    monkeypatch.setattr("multiurl.download", fake_download)
    adapter._client_for_source = lambda _source: FakeClient()  # type: ignore[method-assign]

    payload = adapter._download_url("ecmwf-opendata://aws/ifs/2026050100/ifs.t00z.f000.2t.grib2", clip=False)

    assert payload.content == b"GRIB silent bar"
    assert len(calls) == 1
    assert "progress_bar" in calls[0], sorted(calls[0])
    assert calls[0]["progress_bar"] is getattr(ifs_module, "_SilentProgressBar", None)
