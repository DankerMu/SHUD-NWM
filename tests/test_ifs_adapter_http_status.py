"""IFS download errors are classified by HTTP status, and a file no mirror delivers fails at once (#3536).

Real path throughout: local mirrors on 127.0.0.1 (``Mirror`` / ``route_sources`` of
``tests/test_ifs_adapter_read_timeout.py``), real ``ecmwf-opendata`` -> ``multiurl`` ->
``requests``. Contract: ``openspec/changes/archive/2026-12-07-classify-ifs-http-status`` (design.md rules 1-8).
Sleeps are recorded by the injected sleeper, the clock is fixed, and no test lets a SAS-token
request succeed: with a token the azure data URL would leave 127.0.0.1.
"""

from __future__ import annotations

import functools
import importlib
import json
import os
import socket
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

import pytest
import requests

from packages.common.object_store import LocalObjectStore
from tests.met_repository_helpers import FakeMetRepository
from tests.test_ifs_adapter_read_timeout import (
    BLOB,
    TIMEOUT,
    Answer,
    Mirror,
    _silent_token_client,
    route_sources,
    run_capped,
)

base = importlib.import_module("workers.data_adapters.base")
ifs_module = importlib.import_module("workers.data_adapters.ifs_adapter")

IFSAdapter = ifs_module.IFSAdapter
IFSAdapterConfig = ifs_module.IFSAdapterConfig
FileUnavailableError = ifs_module.FileUnavailableError
ForbiddenSourceError = ifs_module.ForbiddenSourceError
NetworkDownloadError = ifs_module.NetworkDownloadError
RateLimitedError = ifs_module.RateLimitedError
ManifestEntry = base.ManifestEntry

NOW = 1000.0
COOLDOWN = 1800
CYCLE = "2026120600"
CYCLE_DATE = "2026-12-06"
PROBE_URL = "ecmwf-opendata://srv-a/ifs/2026120600/ifs.t00z.f000.2t.grib2"
AZURE_URL = "ecmwf-opendata://azure/ifs/2026120600/ifs.t00z.f000.2t.grib2"
PROGRESS_KEY = "raw/IFS/2026120600/download-progress.json"
# Served bytes pass the adapter's GRIB verification (variables=("2t",): range 0-99).
GRIB_BLOB = b"GRIB" + BLOB[4:]
TOKEN_QUERY_SECRET = "sig=TOKEN-URL-SECRET"
IDENTITY_ENV_KEYS = (
    "IFS_CYCLE_HOURS_UTC",
    "IFS_FORECAST_START_HOUR",
    "IFS_FORECAST_END_HOUR",
    "IFS_FORECAST_RESOLUTION_SEGMENTS",
    "IFS_OPEN_DATA_SOURCE",
    "IFS_OPEN_DATA_FALLBACK_SOURCES",
)


@pytest.fixture(autouse=True)
def _isolated_network_env_and_cooldowns(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # Same isolation as test_ifs_adapter_read_timeout.py: every request goes to 127.0.0.1 directly.
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    for name in IDENTITY_ENV_KEYS:
        monkeypatch.delenv(name, raising=False)
    for name in list(os.environ):
        if name.startswith("NHMS_DOWNLOAD_BBOX_"):
            monkeypatch.delenv(name, raising=False)
    IFSAdapter.reset_source_cooldowns()
    yield
    IFSAdapter.reset_source_cooldowns()


@pytest.fixture
def mirrors() -> Iterator[Callable[..., Mirror]]:
    started: list[Mirror] = []

    def start(**kwargs: Any) -> Mirror:
        mirror = Mirror(blob=GRIB_BLOB, **kwargs)
        started.append(mirror)
        return mirror

    yield start
    for mirror in started:
        mirror.close()


def refused_url() -> str:
    """A 127.0.0.1 port nothing listens on: the connection is refused."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"http://127.0.0.1:{port}"


def build_adapter(
    tmp_path: Path,
    routes: dict[str, str],
    *,
    sleeps: list[float],
    max_retries: int = 1,
    repository: FakeMetRepository | None = None,
) -> IFSAdapter:
    sources = tuple(routes)
    config = IFSAdapterConfig(
        workspace_root=tmp_path,
        cycle_hours_utc=(0,),
        preferred_source=sources[0],
        fallback_sources=sources[1:],
        variables=("2t",),
        request_timeout_seconds=TIMEOUT,
        max_retries=max_retries,
        retry_backoff_seconds=(1.0, 2.0, 4.0),
        rate_limit_cooldown_seconds=COOLDOWN,
    )
    adapter = IFSAdapter(
        config=config,
        repository=repository or FakeMetRepository(),
        object_store=LocalObjectStore(tmp_path),
        sleeper=sleeps.append,
        clock=lambda: NOW,
    )
    route_sources(adapter, routes)
    # No cdo: the payload is the mirror's bytes (as in the #3531 tests).
    adapter.downloader = functools.partial(adapter._download_url, clip=False)
    return adapter


def entry_for(hour: int) -> Any:
    return ManifestEntry(
        remote_url=f"ecmwf-opendata://srv-a/ifs/2026120600/ifs.t00z.f{hour:03d}.2t.grib2",
        local_key=f"raw/IFS/2026120600/ifs.t00z.f{hour:03d}.bundle.grib2",
        variable="2t",
        forecast_hour=hour,
    )


def cycle_row(adapter: IFSAdapter) -> dict[str, Any]:
    manifest_cycle = ifs_module.parse_cycle_time(CYCLE)
    return adapter.repository.cycles[("IFS", manifest_cycle)]


def cooldowns() -> dict[str, float]:
    return dict(ifs_module._IFS_SOURCE_COOLDOWN_UNTIL)


RATE_LIMITED_ANSWERS = {
    "429 Retry-After 7": (Answer(429, headers=(("Retry-After", "7"),)), 7.0),
    "503 Slow Down": (Answer(503, "Slow Down"), None),
    "503 Backend Busy": (Answer(503, "Backend Busy"), None),
    "503 empty reason": (Answer(503, ""), None),
    "503 Retry-After 7": (Answer(503, headers=(("Retry-After", "7"),)), 7.0),
}


# --- 2.1 _download_url: one classification by status, on the .index GET and on the data GET ---


@pytest.mark.parametrize("endpoint", [".index", ".grib2"], ids=["index-get", "data-get"])
@pytest.mark.parametrize(
    ("answer", "expected", "retry_after"),
    [
        pytest.param(Answer(404), FileUnavailableError, None, id="404"),
        pytest.param(Answer(403), ForbiddenSourceError, None, id="403"),
        *(
            pytest.param(answer, RateLimitedError, retry_after, id=name)
            for name, (answer, retry_after) in RATE_LIMITED_ANSWERS.items()
        ),
        pytest.param(Answer(500), NetworkDownloadError, None, id="500"),
    ],
)
def test_download_url_classifies_by_status(
    tmp_path: Path,
    mirrors: Callable[..., Mirror],
    endpoint: str,
    answer: Answer,
    expected: type,
    retry_after: float | None,
) -> None:
    mirror = mirrors(answers={endpoint: answer})
    adapter = build_adapter(tmp_path, {"srv-a": mirror.base_url}, sleeps=[])

    with pytest.raises(ifs_module.IFSAdapterError) as excinfo:
        adapter._download_url(PROBE_URL, clip=False)

    assert type(excinfo.value) is expected, repr(excinfo.value)
    if expected is RateLimitedError:
        assert excinfo.value.retry_after_seconds == retry_after
    assert mirror.count(endpoint) == 1
    assert cooldowns() == {}


# --- 2.2 _download_with_retries: a classified status is not retried; 500 is -------------------


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        pytest.param(Answer(404), FileUnavailableError, id="404"),
        pytest.param(Answer(403), ForbiddenSourceError, id="403"),
        pytest.param(Answer(429), RateLimitedError, id="429"),
        pytest.param(Answer(503), RateLimitedError, id="503"),
        pytest.param(Answer(503, "Backend Busy"), RateLimitedError, id="503-backend-busy"),
    ],
)
def test_download_with_retries_sends_one_request_for_a_classified_status(
    tmp_path: Path, mirrors: Callable[..., Mirror], answer: Answer, expected: type
) -> None:
    mirror = mirrors(answers={".index": answer})
    sleeps: list[float] = []
    adapter = build_adapter(tmp_path, {"srv-a": mirror.base_url}, sleeps=sleeps, max_retries=3)

    with pytest.raises(ifs_module.IFSAdapterError) as excinfo:
        adapter._download_with_retries(PROBE_URL)

    assert type(excinfo.value) is expected, repr(excinfo.value)
    assert mirror.count(".index") == 1
    assert sleeps == []


def test_urllib_rate_limit_without_headers_has_no_retry_after(tmp_path: Path) -> None:
    # Rule 1: a urllib HTTPError may carry headers=None; Retry-After is then None, not an error.
    sleeps: list[float] = []
    adapter = build_adapter(tmp_path, {"srv-a": refused_url()}, sleeps=sleeps)

    def downloader(url: str) -> bytes:
        raise HTTPError(url, 429, "Too Many Requests", None, None)  # type: ignore[arg-type]

    adapter.downloader = downloader

    with pytest.raises(RateLimitedError) as excinfo:
        adapter._download_with_retries(PROBE_URL)

    assert excinfo.value.retry_after_seconds is None
    assert sleeps == []


def test_download_with_retries_retries_status_500_as_network_error(
    tmp_path: Path, mirrors: Callable[..., Mirror]
) -> None:
    mirror = mirrors(answers={".index": Answer(500)})
    sleeps: list[float] = []
    adapter = build_adapter(tmp_path, {"srv-a": mirror.base_url}, sleeps=sleeps, max_retries=2)

    with pytest.raises(NetworkDownloadError):
        adapter._download_with_retries(PROBE_URL)

    assert mirror.count(".index") == 1 + 2
    assert sleeps == [1.0, 2.0]


# --- 2.9 network errors stay network errors: retried with backoff, no cooldown -----------------

# The .index path ecmwf-opendata builds for PROBE_URL (cycle 2026120600, step 0); Mirror's
# silent_paths match the exact path.
PROBE_INDEX_PATH = "/20261206/00z/ifs/0p25/oper/20261206000000-0h-oper-fc.index"


@pytest.mark.parametrize("failure", ["index-read-stall", "connection-refused"])
def test_network_error_is_retried_with_backoff_then_fails_without_cooldown(
    tmp_path: Path, mirrors: Callable[..., Mirror], failure: str
) -> None:
    # File-level outcome: _download_entry with the one failing mirror (the cooldown table is
    # written only there).
    stalled = mirrors(silent_paths=(PROBE_INDEX_PATH,)) if failure == "index-read-stall" else None
    sleeps: list[float] = []
    adapter = build_adapter(
        tmp_path, {"srv-a": refused_url() if stalled is None else stalled.base_url}, sleeps=sleeps, max_retries=1
    )

    outcome, _elapsed = run_capped(lambda: adapter._download_entry(entry_for(0)))

    error = outcome.get("error")
    assert type(error) is NetworkDownloadError, repr(outcome)
    assert error.error_code == "NETWORK_ERROR"
    assert sleeps == [1.0]
    assert cooldowns() == {}
    if stalled is not None:
        assert "timed out" in str(error).lower()
        assert stalled.count(".index") == 1 + adapter.config.max_retries
    else:
        assert "refused" in str(error).lower() or "connection" in str(error).lower()


# --- 2.3 _download_entry / download_plan with several mirrors ---------------------------------


@pytest.mark.parametrize(
    ("answer", "cools"),
    [
        pytest.param(Answer(404), False, id="404"),
        pytest.param(Answer(403), False, id="403"),
        pytest.param(Answer(429), True, id="429"),
        pytest.param(Answer(503), True, id="503"),
        pytest.param(Answer(503, "Backend Busy"), True, id="503-backend-busy"),
    ],
)
def test_download_entry_asks_a_failing_mirror_once_then_the_next(
    tmp_path: Path, mirrors: Callable[..., Mirror], answer: Answer, cools: bool
) -> None:
    # File-level outcome: _download_entry.
    failing = mirrors(answers={".index": answer})
    healthy = mirrors()
    sleeps: list[float] = []
    adapter = build_adapter(tmp_path, {"srv-a": failing.base_url, "srv-b": healthy.base_url}, sleeps=sleeps)
    entry = entry_for(0)

    result, _retries = adapter._download_entry(entry)

    assert result.status == "downloaded"
    assert adapter.object_store.read_bytes(entry.local_key) == GRIB_BLOB[0:100]
    assert failing.count(".index") == 1
    assert healthy.count(".index") == 1
    assert sleeps == []
    assert ("srv-a" in cooldowns()) is cools


@pytest.mark.parametrize(
    ("retry_after", "cooled_for"),
    [pytest.param("7200", 7200.0, id="retry-after-above-config"), pytest.param("7", COOLDOWN, id="config-above")],
)
def test_download_plan_cools_a_rate_limited_mirror_for_the_rest_of_the_pass(
    tmp_path: Path, mirrors: Callable[..., Mirror], retry_after: str, cooled_for: float
) -> None:
    # Through download_plan: two files of one pass.
    limited = mirrors(answers={".index": Answer(429, headers=(("Retry-After", retry_after),))})
    healthy = mirrors()
    sleeps: list[float] = []
    adapter = build_adapter(tmp_path, {"srv-a": limited.base_url, "srv-b": healthy.base_url}, sleeps=sleeps)
    manifest = adapter.build_manifest(CYCLE, forecast_hours=[0, 3])

    result = adapter.download_plan(manifest)

    assert result.status == "raw_complete"
    assert cooldowns() == {"srv-a": NOW + cooled_for}
    assert limited.count(".index") == 1  # the second file sent nothing to the cooling mirror
    assert healthy.count(".index") == 2
    assert sleeps == []


def test_download_plan_every_mirror_404_fails_the_file_at_once(tmp_path: Path, mirrors: Callable[..., Mirror]) -> None:
    # Through download_plan.
    first = mirrors(answers={".index": Answer(404)})
    second = mirrors(answers={".index": Answer(404)})
    sleeps: list[float] = []
    adapter = build_adapter(tmp_path, {"srv-a": first.base_url, "srv-b": second.base_url}, sleeps=sleeps)
    manifest = adapter.build_manifest(CYCLE, forecast_hours=[0])

    result = adapter.download_plan(manifest)

    assert result.status == "failed_download"
    assert result.files[0].error_code == "HTTP_404"
    row = cycle_row(adapter)
    assert row["status"] == "failed_download"
    assert row["error_code"] == "HTTP_404"
    assert first.count(".index") == 1
    assert second.count(".index") == 1
    assert sleeps == []
    assert cooldowns() == {}


def test_download_entry_every_mirror_rate_limited_fails_and_the_next_file_asks_nobody(
    tmp_path: Path, mirrors: Callable[..., Mirror]
) -> None:
    # File-level outcome: _download_entry, two files in one process.
    first = mirrors(answers={".index": Answer(429)})
    second = mirrors(answers={".index": Answer(429)})
    sleeps: list[float] = []
    adapter = build_adapter(tmp_path, {"srv-a": first.base_url, "srv-b": second.base_url}, sleeps=sleeps)

    with pytest.raises(RateLimitedError) as excinfo:
        adapter._download_entry(entry_for(0))

    assert excinfo.value.error_code == "RATE_LIMITED"
    assert "rate limited" in str(excinfo.value)
    assert "srv-a" in str(excinfo.value) and "srv-b" in str(excinfo.value)
    assert sleeps == []
    assert (first.count(".index"), second.count(".index")) == (1, 1)

    with pytest.raises(RateLimitedError) as cooling:
        adapter._download_entry(entry_for(3))

    assert cooling.value.error_code == "RATE_LIMITED"
    assert "rate limited" in str(cooling.value)
    assert "srv-a" in str(cooling.value) and "srv-b" in str(cooling.value)
    assert (len(first.requests), len(second.requests)) == (1, 1)
    assert sleeps == []


def test_download_plan_every_mirror_403_fails_and_keeps_the_stored_key(
    tmp_path: Path, mirrors: Callable[..., Mirror]
) -> None:
    # Through download_plan.
    first = mirrors(answers={".index": Answer(403)})
    second = mirrors(answers={".index": Answer(403)})
    adapter = build_adapter(tmp_path, {"srv-a": first.base_url, "srv-b": second.base_url}, sleeps=[])
    manifest = adapter.build_manifest(CYCLE, forecast_hours=[0])
    stored = b"GRIB bytes stored before the pass"
    key = manifest.entries[0].local_key
    adapter.object_store.write_bytes_atomic(key, stored)

    result = adapter.download_plan(manifest)

    assert result.status == "failed_download"
    assert result.files[0].error_code == "HTTP_403"
    assert cycle_row(adapter)["error_code"] == "HTTP_403"
    assert (first.count(".index"), second.count(".index")) == (1, 1)
    assert adapter.object_store.exists(key)
    assert adapter.object_store.read_bytes(key) == stored


@pytest.mark.parametrize(
    ("third_mirror", "first_two", "expected_code"),
    [
        pytest.param("refused", (Answer(404), Answer(403)), "NETWORK_ERROR", id="404+403+refused"),
        pytest.param("refused", (Answer(429), Answer(429)), "NETWORK_ERROR", id="429+429+refused"),
        pytest.param(Answer(429), (Answer(404), Answer(403)), "RATE_LIMITED", id="404+403+429"),
        pytest.param(Answer(403), (Answer(404), Answer(403)), "HTTP_404", id="404+403+403"),
    ],
)
def test_download_plan_final_error_precedence(
    tmp_path: Path,
    mirrors: Callable[..., Mirror],
    third_mirror: Answer | str,
    first_two: tuple[Answer, Answer],
    expected_code: str,
) -> None:
    # Through download_plan, three mirrors.
    routes = {
        "srv-a": mirrors(answers={".index": first_two[0]}).base_url,
        "srv-b": mirrors(answers={".index": first_two[1]}).base_url,
        "srv-c": refused_url() if third_mirror == "refused" else mirrors(answers={".index": third_mirror}).base_url,
    }
    sleeps: list[float] = []
    adapter = build_adapter(tmp_path, routes, sleeps=sleeps)
    manifest = adapter.build_manifest(CYCLE, forecast_hours=[0])

    result = adapter.download_plan(manifest)

    assert result.status == "failed_download"
    assert result.files[0].error_code == expected_code
    assert cycle_row(adapter)["error_code"] == expected_code
    # Only a network error is retried (1 + max_retries attempts, backoff (1.0, ...)); it never cools a mirror.
    if third_mirror == "refused":
        assert sleeps == [1.0]
        assert "srv-c" not in cooldowns()
    else:
        assert sleeps == []


# --- 2.4 discovery on the real path --------------------------------------------------------------


def discover(adapter: IFSAdapter) -> Any:
    discoveries = adapter.discover_cycles(CYCLE_DATE)
    assert len(discoveries) == 1
    return discoveries[0]


def attempt_statuses(discovery: Any) -> list[str]:
    return [attempt["status"] for attempt in discovery.evidence["attempted_sources"]]


def test_discovery_every_mirror_404_is_unavailable(tmp_path: Path, mirrors: Callable[..., Mirror]) -> None:
    repository = FakeMetRepository()
    routes = {name: mirrors(answers={".index": Answer(404)}).base_url for name in ("srv-a", "srv-b")}
    adapter = build_adapter(tmp_path, routes, sleeps=[], repository=repository)

    discovery = discover(adapter)

    assert discovery.available is False
    assert discovery.status == "unavailable"
    assert discovery.classifier == "unavailable"
    assert attempt_statuses(discovery) == ["unavailable", "unavailable"]
    assert repository.cycles == {}


def test_discovery_continues_after_a_forbidden_mirror(tmp_path: Path, mirrors: Callable[..., Mirror]) -> None:
    forbidden = mirrors(answers={".index": Answer(403)})
    healthy = mirrors()
    adapter = build_adapter(tmp_path, {"srv-a": forbidden.base_url, "srv-b": healthy.base_url}, sleeps=[])

    discovery = discover(adapter)

    assert discovery.available is True
    assert discovery.status == "discovered"
    assert attempt_statuses(discovery) == ["forbidden", "discovered"]
    assert forbidden.count(".index") == 1


def test_discovery_every_mirror_403_is_forbidden_and_not_retryable(
    tmp_path: Path, mirrors: Callable[..., Mirror]
) -> None:
    started = [mirrors(answers={".index": Answer(403)}) for _ in range(2)]
    adapter = build_adapter(tmp_path, {"srv-a": started[0].base_url, "srv-b": started[1].base_url}, sleeps=[])

    discovery = discover(adapter)

    assert discovery.available is False
    assert discovery.status == "forbidden"
    assert discovery.reason == "source_cycle_forbidden"
    assert discovery.classifier == "forbidden"
    assert discovery.retryable is False
    assert attempt_statuses(discovery) == ["forbidden", "forbidden"]
    assert [mirror.count(".index") for mirror in started] == [1, 1]


@pytest.mark.parametrize(
    ("second", "status", "attempt_status"),
    [
        pytest.param(Answer(404), "unavailable", "unavailable", id="403+404"),
        pytest.param(Answer(429), "rate_limited", "rate_limited", id="403+429"),
        pytest.param("refused", "probe_failed", "probe_failed", id="403+refused"),
    ],
)
def test_discovery_forbidden_mixed_with_other_outcomes_is_classified_by_the_others(
    tmp_path: Path, mirrors: Callable[..., Mirror], second: Answer | str, status: str, attempt_status: str
) -> None:
    forbidden = mirrors(answers={".index": Answer(403)})
    other = None if second == "refused" else mirrors(answers={".index": second})
    routes = {"srv-a": forbidden.base_url, "srv-b": refused_url() if other is None else other.base_url}
    adapter = build_adapter(tmp_path, routes, sleeps=[])

    discovery = discover(adapter)

    assert discovery.available is False
    assert discovery.status == status
    assert discovery.retryable is True
    assert attempt_statuses(discovery) == ["forbidden", attempt_status]
    assert forbidden.count(".index") == 1
    if other is not None:
        assert other.count(".index") == 1


def test_discovery_404_and_connection_refused_is_probe_failed(
    tmp_path: Path, mirrors: Callable[..., Mirror]
) -> None:
    routes = {"srv-a": mirrors(answers={".index": Answer(404)}).base_url, "srv-b": refused_url()}
    adapter = build_adapter(tmp_path, routes, sleeps=[])

    discovery = discover(adapter)

    assert discovery.status == "probe_failed"
    assert discovery.classifier == "network_error"
    assert attempt_statuses(discovery) == ["unavailable", "probe_failed"]


@pytest.mark.parametrize(
    "answer",
    [pytest.param(Answer(429), id="429"), pytest.param(Answer(503, "Backend Busy"), id="503-backend-busy")],
)
def test_discovery_every_mirror_rate_limited_is_rate_limited_without_cooldown(
    tmp_path: Path, mirrors: Callable[..., Mirror], answer: Answer
) -> None:
    routes = {name: mirrors(answers={".index": answer}).base_url for name in ("srv-a", "srv-b")}
    adapter = build_adapter(tmp_path, routes, sleeps=[])

    discovery = discover(adapter)

    assert discovery.status == "rate_limited"
    assert discovery.classifier == "rate_limited"
    assert attempt_statuses(discovery) == ["rate_limited", "rate_limited"]
    assert cooldowns() == {}


# --- 2.5 the Azure SAS-token request -------------------------------------------------------------

TOKEN_ANSWERS = [
    pytest.param(Answer(403), id="403"),
    pytest.param(Answer(404), id="404"),
    pytest.param(Answer(429), id="429"),
    pytest.param(Answer(503, "Service Unavailable"), id="503-service-unavailable"),
    pytest.param(Answer(503, "Backend Busy"), id="503-backend-busy"),
]


def token_url(mirror: Mirror) -> str:
    return f"{mirror.base_url}/token?{TOKEN_QUERY_SECRET}"


def assert_no_token_or_query(message: str) -> None:
    assert TOKEN_QUERY_SECRET not in message
    assert "/token?" not in message


@pytest.mark.parametrize("answer", TOKEN_ANSWERS)
def test_token_request_error_is_a_network_error_in_download_url(
    tmp_path: Path, mirrors: Callable[..., Mirror], answer: Answer
) -> None:
    # /token never answers 2xx, so the azure data URL is never requested.
    mirror = mirrors(answers={"/token": answer})
    adapter = build_adapter(tmp_path, {"azure": mirror.base_url}, sleeps=[])
    adapter._client_for_source = lambda _source: _silent_token_client(token_url(mirror))  # type: ignore[method-assign]

    with pytest.raises(ifs_module.IFSAdapterError) as excinfo:
        adapter._download_url(AZURE_URL, clip=False)

    assert type(excinfo.value) is NetworkDownloadError, repr(excinfo.value)
    assert isinstance(excinfo.value.__cause__, requests.HTTPError)
    assert_no_token_or_query(str(excinfo.value))
    assert mirror.requests == [("GET", "/token", None)]


@pytest.mark.parametrize("answer", TOKEN_ANSWERS)
def test_token_request_error_is_retried_then_the_next_mirror_without_cooldown(
    tmp_path: Path, mirrors: Callable[..., Mirror], answer: Answer
) -> None:
    # File-level outcome: _download_entry; the azure client is built with a 127.0.0.1 token URL.
    token_mirror = mirrors(answers={"/token": answer})
    healthy = mirrors()
    sleeps: list[float] = []
    adapter = build_adapter(tmp_path, {"azure": token_mirror.base_url, "srv-b": healthy.base_url}, sleeps=sleeps)
    routed = adapter._client_for_source
    adapter._client_for_source = lambda source: (  # type: ignore[method-assign]
        _silent_token_client(token_url(token_mirror)) if source == "azure" else routed(source)
    )
    entry = entry_for(0)

    result, retries = adapter._download_entry(entry)

    assert result.status == "downloaded"
    assert "azure" not in cooldowns()
    assert token_mirror.count("/token") == 1 + adapter.config.max_retries
    assert token_mirror.requests == [("GET", "/token", None)] * (1 + adapter.config.max_retries)
    assert retries == adapter.config.max_retries
    assert sleeps == [1.0]
    assert healthy.count(".index") == 1


# --- 2.6 identity and config ---------------------------------------------------------------------

# Computed at commit f30f8ec41 (the commit this change starts from), before any code change, with
# the identity env keys removed:
#   uv run --no-sync python -I <scratch>/literals.py
# (IFSAdapter(config=IFSAdapterConfig(workspace_root=<empty dir>)) for cycle 2026120612:
#  _stable_digest(source_policy_identity(cycle)) and build_manifest(cycle)'s
#  metadata["source_object_identity"]["manifest_digest"]).
# A changed literal is a rollout decision, whichever identity field moved it: lineage compares it, and an explicit
# run of a complete cycle after a policy change fetches it again and writes the new identity (automatic passes don't).
IDENTITY_CYCLE = "2026120612"
SOURCE_POLICY_DIGEST = "303d9d3fd5847faa5492567fccd1f0963505ad15c7df80f2527f9a5e4ad31901"
MANIFEST_DIGEST = "12a89b09ac557799efcba2b87108effe5161c4d4c77cb99f2767f5e258c5ddf4"


def test_source_policy_identity_and_manifest_digest_are_unchanged(tmp_path: Path) -> None:
    adapter = IFSAdapter(config=IFSAdapterConfig(workspace_root=tmp_path), object_store=LocalObjectStore(tmp_path))

    identity = adapter.source_policy_identity(IDENTITY_CYCLE)
    manifest = adapter.build_manifest(IDENTITY_CYCLE)

    assert identity["max_wait_seconds"] == 14400.0
    assert isinstance(identity["max_wait_seconds"], float)
    assert ifs_module._stable_digest(identity) == SOURCE_POLICY_DIGEST
    assert manifest.metadata["source_policy"] == identity
    assert manifest.metadata["source_object_identity"]["manifest_digest"] == MANIFEST_DIGEST


def test_wait_fields_are_gone_from_the_config(tmp_path: Path) -> None:
    data_source_config = IFSAdapterConfig(workspace_root=tmp_path).as_data_source_config()

    assert "max_wait_seconds" not in data_source_config
    assert "poll_interval_seconds" not in data_source_config
    with pytest.raises(TypeError):
        IFSAdapterConfig(workspace_root=tmp_path, max_wait_seconds=0)
    with pytest.raises(TypeError):
        IFSAdapterConfig(workspace_root=tmp_path, poll_interval_seconds=0)


# --- 2.8 with #3533: a fast failure keeps the stored files ---------------------------------------


def test_failed_pass_on_404_keeps_stored_files_and_the_next_pass_fetches_the_rest(
    tmp_path: Path, mirrors: Callable[..., Mirror]
) -> None:
    hours = [0, 3, 6]
    started = [mirrors(answers={"-3h-": Answer(404)}) for _ in range(2)]
    sleeps: list[float] = []
    adapter = build_adapter(tmp_path, {"srv-a": started[0].base_url, "srv-b": started[1].base_url}, sleeps=sleeps)

    first = adapter.download_plan(adapter.build_manifest(CYCLE, forecast_hours=hours))

    assert first.status == "failed_download"
    assert first.files[-1].error_code == "HTTP_404"
    assert cycle_row(adapter)["error_code"] == "HTTP_404"
    progress = json.loads(adapter.object_store.read_bytes(PROGRESS_KEY).decode("utf-8"))
    assert set(progress["files"]) == {entry_for(0).local_key}
    assert sleeps == []

    for mirror in started:
        mirror.answers.clear()
        mirror.requests.clear()

    second = adapter.download_plan(adapter.build_manifest(CYCLE, forecast_hours=hours))

    assert second.status == "raw_complete"
    assert cycle_row(adapter)["status"] == "raw_complete"
    index_gets =[path for method, path, _rng in started[0].requests if method == "GET" and path.endswith(".index")]
    assert [step for step in hours if any(f"-{step}h-" in path for path in index_gets)] == [3, 6]
    assert len(index_gets) == len(hours) - 1
    assert started[1].requests == []
