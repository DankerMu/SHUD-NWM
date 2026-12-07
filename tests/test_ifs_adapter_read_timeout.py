"""Every network read of the IFS download is bounded (#3531).

The mirror is a local TCP server on 127.0.0.1, so the adapter's real path
(``_get_ifs_parts_once`` -> real ``multiurl`` -> real ``requests``) reaches the
read under test. Every call that can block runs in a daemon thread joined with a
hard cap, so a missing timeout fails the test instead of hanging the shard.
"""

from __future__ import annotations

import functools
import importlib
import json
import re
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import multiurl.http
import multiurl.multipart
import pytest
import requests
from ecmwf.opendata import Client as LibraryClient

from packages.common.object_store import LocalObjectStore, sha256_bytes

base = importlib.import_module("workers.data_adapters.base")
ifs_module = importlib.import_module("workers.data_adapters.ifs_adapter")

IFSAdapter = ifs_module.IFSAdapter
IFSAdapterConfig = ifs_module.IFSAdapterConfig
NetworkDownloadError = ifs_module.NetworkDownloadError
ManifestEntry = base.ManifestEntry

TIMEOUT = 0.5
CAP_SECONDS = 5.0

# Deterministic object: 2t at [0, 100), an unrequested 10u at [100, 200), 2d at
# [200, 300). The two requested ranges are not adjacent, so multiurl keeps them
# apart (adjacent ranges would be merged into one).
BLOB = bytes(range(256)) * 4
INDEX_LINES = (
    {"param": "2t", "type": "fc", "step": "0", "_offset": 0, "_length": 100},
    {"param": "10u", "type": "fc", "step": "0", "_offset": 100, "_length": 100},
    {"param": "2d", "type": "fc", "step": "0", "_offset": 200, "_length": 100},
)
FIRST_RANGE = "bytes=0-99"
SECOND_RANGE = "bytes=200-299"
SINGLE_RANGE_URL = "ecmwf-opendata://srv-a/ifs/2026120600/ifs.t00z.f000.2t.grib2"
SEVERAL_RANGE_URL = "ecmwf-opendata://srv-a/ifs/2026120600/ifs.t00z.f000.2t,2d.grib2"
CANNED_SAS_TOKEN = "st=2099-01-01&sv=canned-test-token"
_RANGE_RE = re.compile(r"^bytes=(\d+)-(\d+)$")
_INDEX_STEP_RE = re.compile(r"-(\d+)h-[^/]*\.index$")


@dataclass(frozen=True)
class Answer:
    """A non-2xx answer: status, reason phrase (``None`` = the standard one) and extra headers."""

    status: int
    reason: str | None = None
    headers: tuple[tuple[str, str], ...] = ()


class Mirror:
    """A local IFS mirror: ``.index``, HEAD and ranged GET of one data object.

    ``answers`` maps a path fragment to an ``Answer``: a GET whose path contains the
    fragment gets that answer instead (first match in insertion order; ``".index"``,
    ``".grib2"`` and ``"/token"`` select one endpoint, ``"-3h-"`` one forecast step).
    ``/token`` has no 2xx answer at all.

    Three switches for the HEAD before a transfer (#3562), all off by default:
    ``silent_head_paths`` (exact paths) never answer a HEAD; ``head_statuses`` maps a path
    fragment to the status a HEAD gets instead of 200 (the answer still carries ``Accept-Ranges``);
    ``whole_object_get`` answers a data GET without ``Range`` with 200 and the whole object
    instead of 404.
    """

    def __init__(
        self,
        *,
        stall_ranges: tuple[str, ...] = (),
        trickle_pieces: int = 0,
        trickle_interval: float = 0.0,
        silent_paths: tuple[str, ...] = (),
        answers: dict[str, Answer] | None = None,
        blob: bytes = BLOB,
        silent_head_paths: tuple[str, ...] = (),
        head_statuses: dict[str, int] | None = None,
        whole_object_get: bool = False,
    ) -> None:
        self.stall_ranges = stall_ranges
        self.trickle_pieces = trickle_pieces
        self.trickle_interval = trickle_interval
        self.silent_paths = silent_paths
        self.answers = dict(answers or {})
        self.blob = blob
        self.silent_head_paths = silent_head_paths
        self.head_statuses = dict(head_statuses or {})
        self.whole_object_get = whole_object_get
        self.release = threading.Event()
        self.requests: list[tuple[str, str, str | None]] = []
        self._connections: list[socket.socket] = []
        self._lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler_class())
        self.server.daemon_threads = True
        self.server.block_on_close = False
        # A short poll interval keeps shutdown() (it waits for the next poll) fast.
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def data_gets(self) -> list[str | None]:
        return [rng for method, path, rng in self.requests if method == "GET" and path.endswith(".grib2")]

    def data_heads(self) -> int:
        return sum(1 for method, path, _rng in self.requests if method == "HEAD" and path.endswith(".grib2"))

    def count(self, fragment: str, method: str = "GET") -> int:
        with self._lock:
            return sum(1 for seen, path, _rng in self.requests if seen == method and fragment in path)

    def answer_for(self, path: str) -> Answer | None:
        return next((answer for fragment, answer in self.answers.items() if fragment in path), None)

    def close(self) -> None:
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        with self._lock:
            connections = list(self._connections)
        for connection in connections:
            try:
                connection.close()
            except OSError:
                pass

    def _handler_class(self) -> type[BaseHTTPRequestHandler]:
        mirror = self

        class Handler(BaseHTTPRequestHandler):
            # send_response() emits the Server header from these two; multiurl
            # keys its S3 range handling on a value starting with "AmazonS3".
            server_version = "AmazonS3"
            sys_version = ""

            def setup(self) -> None:
                super().setup()
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                with mirror._lock:
                    mirror._connections.append(self.connection)

            def log_message(self, *_args: Any) -> None:
                return

            def _path(self) -> str:
                return self.path.split("?", 1)[0]

            def _record(self) -> None:
                with mirror._lock:
                    mirror.requests.append((self.command, self._path(), self.headers.get("Range")))

            def _head(self, status: int, length: int, extra: dict[str, str] | None = None) -> None:
                self.send_response(status)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(length))
                self.send_header("Connection", "close")
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()

            def do_HEAD(self) -> None:  # noqa: N802 - http.server dispatch name
                self._record()
                path = self._path()
                if path in mirror.silent_head_paths:
                    mirror.release.wait(60)
                    return
                status = next((code for fragment, code in mirror.head_statuses.items() if fragment in path), None)
                if status is not None:
                    self._head(status, 0)
                    return
                if path.endswith(".grib2"):
                    self._head(200, len(mirror.blob))
                    return
                self._head(404, 0)

            def do_GET(self) -> None:  # noqa: N802 - http.server dispatch name
                self._record()
                path = self._path()
                if path in mirror.silent_paths:
                    mirror.release.wait(60)
                    return
                answer = mirror.answer_for(path)
                if answer is not None:
                    self.send_response(answer.status, answer.reason)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    for key, value in answer.headers:
                        self.send_header(key, value)
                    self.end_headers()
                    return
                if path.endswith(".index"):
                    step_match = _INDEX_STEP_RE.search(path)
                    step = step_match.group(1) if step_match else "0"
                    lines = [{**line, "step": step} for line in INDEX_LINES]
                    body = "\n".join(json.dumps(line) for line in lines).encode()
                    self._head(200, len(body))
                    self.wfile.write(body)
                    return
                byte_range = self.headers.get("Range")
                if mirror.whole_object_get and byte_range is None and path.endswith(".grib2"):
                    self._head(200, len(mirror.blob))
                    self.wfile.write(mirror.blob)
                    return
                match = _RANGE_RE.match(byte_range or "")
                if not path.endswith(".grib2") or match is None:
                    self._head(404, 0)
                    return
                start, end = int(match.group(1)), int(match.group(2))
                body = mirror.blob[start : end + 1]
                self._head(206, len(body), {"Content-Range": f"bytes {start}-{end}/{len(mirror.blob)}"})
                if byte_range in mirror.stall_ranges:
                    self.wfile.write(body[: len(body) // 2])
                    self.wfile.flush()
                    mirror.release.wait(60)
                    return
                if mirror.trickle_pieces:
                    size = -(-len(body) // mirror.trickle_pieces)
                    for offset in range(0, len(body), size):
                        time.sleep(mirror.trickle_interval)
                        self.wfile.write(body[offset : offset + size])
                        self.wfile.flush()
                    return
                self.wfile.write(body)

        return Handler


@pytest.fixture(autouse=True)
def _isolated_network_and_cooldowns(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # multiurl's later ranges use the module-level requests.get, which reads the
    # environment (and, on macOS, the system proxy): force 127.0.0.1 direct.
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    IFSAdapter.reset_source_cooldowns()
    yield
    IFSAdapter.reset_source_cooldowns()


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


@pytest.fixture
def downloader_spy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record which multiurl stream implementation ran; every call delegates."""
    seen: list[str] = []

    def spy(owner: type, name: str, label: str) -> None:
        original = getattr(owner, name)

        def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
            seen.append(label)
            return original(self, *args, **kwargs)

        monkeypatch.setattr(owner, name, wrapper)

    spy(multiurl.http.SinglePartHTTPDownloader, "make_stream", "SinglePartHTTPDownloader")
    spy(multiurl.http.PartHTTPDownloader, "make_stream", "PartHTTPDownloader")
    spy(multiurl.multipart.S3Streamer, "__call__", "S3Streamer")
    return seen


def run_capped(call: Callable[[], Any], cap: float = CAP_SECONDS) -> tuple[dict[str, Any], float]:
    outcome: dict[str, Any] = {}

    def target() -> None:
        try:
            outcome["value"] = call()
        except BaseException as error:  # noqa: BLE001 - handed back to the test thread
            outcome["error"] = error

    thread = threading.Thread(target=target, daemon=True)
    started = time.monotonic()
    thread.start()
    thread.join(cap)
    elapsed = time.monotonic() - started
    if thread.is_alive():
        pytest.fail(f"call still blocked after the {cap:.1f}s hard cap: a network read has no timeout")
    return outcome, elapsed


def build_adapter(
    tmp_path: Path,
    *,
    sources: tuple[str, ...] = ("srv-a",),
    max_retries: int = 1,
    sleeps: list[float] | None = None,
) -> IFSAdapter:
    config = IFSAdapterConfig(
        workspace_root=tmp_path,
        preferred_source=sources[0],
        fallback_sources=tuple(sources[1:]),
        request_timeout_seconds=TIMEOUT,
        max_retries=max_retries,
        retry_backoff_seconds=(1.0, 2.0, 4.0),
    )
    recorded = sleeps if sleeps is not None else []
    return IFSAdapter(
        config=config,
        object_store=LocalObjectStore(tmp_path),
        sleeper=recorded.append,
    )


def route_sources(adapter: IFSAdapter, routes: dict[str, str]) -> None:
    """Point source names at local mirrors through the adapter's own client factory."""
    factory = adapter._client_for_source
    adapter._client_for_source = lambda source: factory(routes[source])  # type: ignore[method-assign]


def assert_read_timeout_cause(error: BaseException) -> None:
    cause = error.__cause__
    assert isinstance(cause, requests.exceptions.RequestException), repr(cause)
    assert isinstance(cause, OSError)
    assert "timed out" in str(cause).lower(), str(cause)


def test_single_range_stall_in_body_raises_network_error_within_cap(
    tmp_path: Path, mirrors: Callable[..., Mirror], downloader_spy: list[str]
) -> None:
    mirror = mirrors(stall_ranges=(FIRST_RANGE,))
    adapter = build_adapter(tmp_path)
    route_sources(adapter, {"srv-a": mirror.base_url})

    outcome, elapsed = run_capped(lambda: adapter._download_url(SINGLE_RANGE_URL, clip=False))

    error = outcome.get("error")
    assert isinstance(error, NetworkDownloadError), repr(outcome)
    assert_read_timeout_cause(error)
    assert elapsed >= TIMEOUT * 0.8
    assert mirror.data_gets() == [FIRST_RANGE]
    assert downloader_spy == ["SinglePartHTTPDownloader"]


def test_several_ranges_stall_in_second_range_raises_network_error_within_cap(
    tmp_path: Path, mirrors: Callable[..., Mirror], downloader_spy: list[str]
) -> None:
    mirror = mirrors(stall_ranges=(SECOND_RANGE,))
    adapter = build_adapter(tmp_path)
    route_sources(adapter, {"srv-a": mirror.base_url})

    outcome, elapsed = run_capped(lambda: adapter._download_url(SEVERAL_RANGE_URL, clip=False))

    error = outcome.get("error")
    assert isinstance(error, NetworkDownloadError), repr(outcome)
    assert_read_timeout_cause(error)
    assert elapsed >= TIMEOUT * 0.8
    # The first range came from the session GET; the second, which stalled, from
    # S3Streamer's module-level requests.get.
    assert mirror.data_gets() == [FIRST_RANGE, SECOND_RANGE]
    assert downloader_spy == ["PartHTTPDownloader", "S3Streamer"]


def test_several_ranges_healthy_download_returns_exact_bytes(
    tmp_path: Path, mirrors: Callable[..., Mirror], downloader_spy: list[str]
) -> None:
    mirror = mirrors()
    adapter = build_adapter(tmp_path)
    route_sources(adapter, {"srv-a": mirror.base_url})

    outcome, _elapsed = run_capped(lambda: adapter._download_url(SEVERAL_RANGE_URL, clip=False))

    assert "error" not in outcome, repr(outcome)
    expected = BLOB[0:100] + BLOB[200:300]
    assert outcome["value"].content == expected
    assert outcome["value"].checksum == sha256_bytes(expected)
    assert mirror.data_gets() == [FIRST_RANGE, SECOND_RANGE]
    assert downloader_spy == ["PartHTTPDownloader", "S3Streamer"]


def test_timeout_is_per_read_not_a_total_deadline(
    tmp_path: Path, mirrors: Callable[..., Mirror], downloader_spy: list[str]
) -> None:
    # 12 pieces 0.1 s apart (a fifth of the timeout): about 1.2 s in total.
    mirror = mirrors(trickle_pieces=12, trickle_interval=0.1)
    adapter = build_adapter(tmp_path)
    route_sources(adapter, {"srv-a": mirror.base_url})

    outcome, elapsed = run_capped(lambda: adapter._download_url(SINGLE_RANGE_URL, clip=False), cap=8.0)

    assert "error" not in outcome, repr(outcome)
    assert outcome["value"].content == BLOB[0:100]
    assert elapsed >= 2 * TIMEOUT
    assert mirror.data_gets() == [FIRST_RANGE]
    assert downloader_spy == ["SinglePartHTTPDownloader"]


def test_stalled_mirror_fails_over_to_next_source_without_cooldown(
    tmp_path: Path, mirrors: Callable[..., Mirror]
) -> None:
    stalled = mirrors(stall_ranges=(FIRST_RANGE,))
    healthy = mirrors()
    sleeps: list[float] = []
    adapter = build_adapter(tmp_path, sources=("srv-a", "srv-b"), max_retries=1, sleeps=sleeps)
    route_sources(adapter, {"srv-a": stalled.base_url, "srv-b": healthy.base_url})
    # Injected downloader with clip=False: the payload is not GRIB, cdo is not under test.
    adapter.downloader = functools.partial(adapter._download_url, clip=False)
    entry = ManifestEntry(
        remote_url=SINGLE_RANGE_URL,
        local_key="raw/IFS/2026120600/ifs.t00z.f000.2t.grib2",
        variable="2t",
        forecast_hour=0,
    )

    outcome, _elapsed = run_capped(lambda: adapter._download_entry(entry), cap=8.0)

    assert "error" not in outcome, repr(outcome)
    result, _retries = outcome["value"]
    assert result.status == "downloaded"
    assert adapter.object_store.read_bytes(entry.local_key) == BLOB[0:100]
    assert "srv-a" not in ifs_module._IFS_SOURCE_COOLDOWN_UNTIL
    assert stalled.data_gets() == [FIRST_RANGE] * (1 + adapter.config.max_retries)
    assert healthy.data_gets() == [FIRST_RANGE]
    assert sleeps == [1.0]


class _CannedTokenResponse:
    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, str]:
        return {"token": CANNED_SAS_TOKEN}


@pytest.fixture
def token_requests(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    calls: list[tuple[str, dict[str, Any]]] = []

    def recorder(url: str, **kwargs: Any) -> _CannedTokenResponse:
        calls.append((url, kwargs))
        return _CannedTokenResponse()

    monkeypatch.setattr(requests, "get", recorder)
    return calls


def test_azure_client_requests_sas_token_with_timeout(
    tmp_path: Path, token_requests: list[tuple[str, dict[str, Any]]]
) -> None:
    adapter = build_adapter(tmp_path)

    client = adapter._client_for_source("azure")

    assert isinstance(client, ifs_module._ifs_open_data_client_class())
    assert type(client) is not LibraryClient
    assert len(token_requests) == 1
    assert token_requests[0][1] == {"timeout": adapter.config.request_timeout_seconds}
    assert client.use_sas_token is True
    assert client.sas_token == CANNED_SAS_TOKEN
    assert client.session.get == client._get_with_sas
    assert client.session.head == client._head_with_sas


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"known_key": "nwm-test-unknown-key", "custom_url": "http://127.0.0.1:9/token"},
    ],
    ids=["default", "custom-url"],
)
def test_sas_token_override_requests_the_library_url(
    tmp_path: Path, token_requests: list[tuple[str, dict[str, Any]]], arguments: dict[str, Any]
) -> None:
    client = build_adapter(tmp_path)._client_for_source("azure")
    token_requests.clear()

    LibraryClient._get_azure_sas_token(client, **arguments)
    client._get_azure_sas_token(**arguments)

    assert len(token_requests) == 2
    assert token_requests[0][0] == token_requests[1][0]


def test_sas_token_override_rejects_unknown_key_without_url_like_the_library(
    tmp_path: Path, token_requests: list[tuple[str, dict[str, Any]]]
) -> None:
    client = build_adapter(tmp_path)._client_for_source("azure")
    token_requests.clear()

    with pytest.raises(ValueError):
        LibraryClient._get_azure_sas_token(client, known_key="nwm-test-unknown-key")
    with pytest.raises(ValueError):
        client._get_azure_sas_token(known_key="nwm-test-unknown-key")
    assert token_requests == []


def _silent_token_client(token_url: str) -> Any:
    client_class = ifs_module._ifs_open_data_client_class()
    return client_class(
        source="azure",
        sas_known_key="nwm-test-unknown-key",
        sas_custom_url=token_url,
        request_timeout_seconds=TIMEOUT,
    )


def test_silent_sas_token_endpoint_raises_requests_error_within_cap(mirrors: Callable[..., Mirror]) -> None:
    mirror = mirrors(silent_paths=("/token",))

    outcome, elapsed = run_capped(lambda: _silent_token_client(f"{mirror.base_url}/token"))

    error = outcome.get("error")
    assert isinstance(error, requests.exceptions.RequestException), repr(outcome)
    assert "timed out" in str(error).lower()
    assert elapsed >= TIMEOUT * 0.8
    assert mirror.requests == [("GET", "/token", None)]


def test_silent_sas_token_endpoint_surfaces_as_network_error_in_download_url(
    tmp_path: Path, mirrors: Callable[..., Mirror]
) -> None:
    mirror = mirrors(silent_paths=("/token",))
    adapter = build_adapter(tmp_path)
    adapter._client_for_source = lambda _source: _silent_token_client(f"{mirror.base_url}/token")  # type: ignore[method-assign]

    outcome, _elapsed = run_capped(
        lambda: adapter._download_url("ecmwf-opendata://azure/ifs/2026120600/ifs.t00z.f000.2t.grib2", clip=False)
    )

    error = outcome.get("error")
    assert isinstance(error, NetworkDownloadError), repr(outcome)
    assert_read_timeout_cause(error)
    assert mirror.requests == [("GET", "/token", None)]


# --- #3562: one HEAD per attempt, sent by the adapter --------------------------------------------------
# Contract: openspec/changes/archive/2026-12-07-bound-ifs-attempt-to-one-timeout
# (design.md rules 1-8, tasks.md 2.1-2.4, 2.12).
# The library's own HEAD is swallowed when it fails and is sent again by the downloader object
# ``mutate()`` builds; the adapter now sends one HEAD and hands its headers on as ``fake_headers``,
# so a HEAD reaching the mirror from the library shows up as a second HEAD here.

FileUnavailableError = ifs_module.FileUnavailableError
INDEX_PATH = "/20261206/00z/ifs/0p25/oper/20261206000000-0h-oper-fc.index"
DATA_PATH = "/20261206/00z/ifs/0p25/oper/20261206000000-0h-oper-fc.grib2"


def test_silent_data_object_costs_one_timeout_one_head_and_no_get(
    tmp_path: Path, mirrors: Callable[..., Mirror]
) -> None:
    # .index answers; HEAD and GET of the data object never answer.
    mirror = mirrors(silent_head_paths=(DATA_PATH,), silent_paths=(DATA_PATH,))
    adapter = build_adapter(tmp_path)
    route_sources(adapter, {"srv-a": mirror.base_url})

    outcome, elapsed = run_capped(lambda: adapter._download_url(SINGLE_RANGE_URL, clip=False))

    error = outcome.get("error")
    evidence = f"{mirror.requests} in {elapsed:.2f}s"
    assert isinstance(error, NetworkDownloadError), repr(outcome)
    assert_read_timeout_cause(error)
    assert str(error).startswith("Network error while downloading "), str(error)
    assert TIMEOUT * 0.8 <= elapsed < 2.5 * TIMEOUT, evidence
    assert mirror.requests == [("GET", INDEX_PATH, None), ("HEAD", DATA_PATH, None)], evidence


def test_answered_head_and_silent_data_get_cost_one_timeout_and_one_head(
    tmp_path: Path, mirrors: Callable[..., Mirror], downloader_spy: list[str]
) -> None:
    mirror = mirrors(silent_paths=(DATA_PATH,))
    adapter = build_adapter(tmp_path)
    route_sources(adapter, {"srv-a": mirror.base_url})

    outcome, elapsed = run_capped(lambda: adapter._download_url(SINGLE_RANGE_URL, clip=False))

    error = outcome.get("error")
    evidence = f"{mirror.requests} in {elapsed:.2f}s"
    assert isinstance(error, NetworkDownloadError), repr(outcome)
    assert_read_timeout_cause(error)
    assert TIMEOUT * 0.8 <= elapsed < 2.5 * TIMEOUT, evidence
    assert mirror.data_heads() == 1, evidence
    assert mirror.data_gets() == [FIRST_RANGE], evidence
    assert downloader_spy == ["SinglePartHTTPDownloader"]


def test_healthy_single_range_sends_one_head_and_stores_the_range(
    tmp_path: Path, mirrors: Callable[..., Mirror], downloader_spy: list[str]
) -> None:
    mirror = mirrors()
    adapter = build_adapter(tmp_path)
    route_sources(adapter, {"srv-a": mirror.base_url})

    outcome, _elapsed = run_capped(lambda: adapter._download_url(SINGLE_RANGE_URL, clip=False))

    assert "error" not in outcome, repr(outcome)
    assert outcome["value"].content == BLOB[0:100]
    assert outcome["value"].checksum == sha256_bytes(BLOB[0:100])
    assert downloader_spy == ["SinglePartHTTPDownloader"]
    assert mirror.requests == [
        ("GET", INDEX_PATH, None),
        ("HEAD", DATA_PATH, None),
        ("GET", DATA_PATH, FIRST_RANGE),
    ]


def test_healthy_several_ranges_on_amazon_s3_send_one_head_and_the_same_gets(
    tmp_path: Path, mirrors: Callable[..., Mirror], downloader_spy: list[str]
) -> None:
    # Control: the unmodified adapter also sends one HEAD here (PartHTTPDownloader keeps itself).
    mirror = mirrors()
    adapter = build_adapter(tmp_path)
    route_sources(adapter, {"srv-a": mirror.base_url})

    outcome, _elapsed = run_capped(lambda: adapter._download_url(SEVERAL_RANGE_URL, clip=False))

    assert "error" not in outcome, repr(outcome)
    assert outcome["value"].content == BLOB[0:100] + BLOB[200:300]
    assert downloader_spy == ["PartHTTPDownloader", "S3Streamer"]
    assert mirror.requests == [
        ("GET", INDEX_PATH, None),
        ("HEAD", DATA_PATH, None),
        ("GET", DATA_PATH, FIRST_RANGE),
        ("GET", DATA_PATH, SECOND_RANGE),
    ]


@pytest.mark.parametrize("head_status", [405, 403, 404, 503])
def test_head_error_status_falls_back_to_the_whole_file_get_and_classifies_nothing(
    tmp_path: Path, mirrors: Callable[..., Mirror], head_status: int
) -> None:
    mirror = mirrors(head_statuses={".grib2": head_status}, whole_object_get=True)
    sleeps: list[float] = []
    adapter = build_adapter(tmp_path, sleeps=sleeps)
    route_sources(adapter, {"srv-a": mirror.base_url})
    adapter.downloader = functools.partial(adapter._download_url, clip=False)
    entry = ManifestEntry(
        remote_url=SINGLE_RANGE_URL,
        local_key="raw/IFS/2026120600/ifs.t00z.f000.2t.grib2",
        variable="2t",
        forecast_hour=0,
    )

    outcome, _elapsed = run_capped(lambda: adapter._download_entry(entry))

    assert "error" not in outcome, repr(outcome)
    result, _retries = outcome["value"]
    evidence = repr(mirror.requests)
    # Delivered (no ForbiddenSourceError / FileUnavailableError / RateLimitedError from the HEAD) ...
    assert result.status == "downloaded", repr(result)
    assert adapter.object_store.read_bytes(entry.local_key) == BLOB[0:100]
    # ... with no cooldown and no retry ...
    assert ifs_module._IFS_SOURCE_COOLDOWN_UNTIL == {}
    assert sleeps == []
    # ... through the whole-file GET, the requested range cut out of the 200 body.
    assert mirror.data_gets() == [None], evidence
    assert mirror.data_heads() == 1, evidence


def test_head_404_and_whole_file_get_404_is_unavailable(tmp_path: Path, mirrors: Callable[..., Mirror]) -> None:
    mirror = mirrors(head_statuses={".grib2": 404})
    adapter = build_adapter(tmp_path)
    route_sources(adapter, {"srv-a": mirror.base_url})

    outcome, _elapsed = run_capped(lambda: adapter._download_url(SINGLE_RANGE_URL, clip=False))

    assert isinstance(outcome.get("error"), FileUnavailableError), repr(outcome)
    assert mirror.data_gets() == [None], repr(mirror.requests)


# --- #3565: the IFS download writes no progress bar to stderr ------------------------------------------
# Contract: openspec/changes/archive/2026-12-07-silence-ifs-download-progress-bar
# (proposal.md rules 1-3, tasks.md 2.1-2.3).
# multiurl's default bar is a tqdm bar written to stderr, described by the basename of the data URL; on
# the azure mirror that URL carries the SAS query, and the line (it starts with the file name) is not
# recognised by the runner's redaction. The token here is fake and every request stays on 127.0.0.1.

runner = importlib.import_module("scripts.node27_download_cycles")
RateLimitedError = ifs_module.RateLimitedError
FAKE_SIG = "FAKE-SIG-3565"
FAKE_SAS_QUERY = f"sv=2021&sr=c&sig={FAKE_SIG}"
SAS_QUERY_PIECES = (FAKE_SIG, "sig=", "sv=2021", "sr=c")
PROGRESS_MARK = "%|"


def _entry_url(entry: Any) -> str:
    return entry[0] if isinstance(entry, tuple) else entry


def route_sas_sources(adapter: IFSAdapter, routes: dict[str, str]) -> list[Any]:
    """``route_sources`` with the SAS shape of the azure mirror: a fake query on every data URL.

    The client is built for the local mirror (no token request leaves the process); ``use_sas_token``
    and ``_apply_sas_to_urls`` are set on it as the adapter reads them. Returns the list of entries the
    adapter hands on to ``multiurl.download`` (filled when the call happens).
    """
    factory = adapter._client_for_source
    signed: list[Any] = []

    def apply_fake_sas(urls: list[Any]) -> list[Any]:
        updated = [
            (f"{entry[0]}?{FAKE_SAS_QUERY}", *entry[1:]) if isinstance(entry, tuple) else f"{entry}?{FAKE_SAS_QUERY}"
            for entry in urls
        ]
        signed.extend(updated)
        return updated

    def sas_client(source: str) -> Any:
        client = factory(routes[source])
        client.use_sas_token = True
        client._apply_sas_to_urls = apply_fake_sas
        return client

    adapter._client_for_source = sas_client  # type: ignore[method-assign]
    return signed


def refused_base_url() -> str:
    """A 127.0.0.1 port nothing listens on: the connection is refused."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"http://127.0.0.1:{port}"


def download_sas_shaped(tmp_path: Path, mirror: Mirror, capfd: pytest.CaptureFixture[str]) -> tuple[Any, str, str]:
    """A successful real-path download of the SAS-shaped single-range URL; returns (payload, stdout, stderr)."""
    adapter = build_adapter(tmp_path)
    signed = route_sas_sources(adapter, {"srv-a": mirror.base_url})
    capfd.readouterr()

    outcome, _elapsed = run_capped(lambda: adapter._download_url(SINGLE_RANGE_URL, clip=False))

    out, err = capfd.readouterr()
    assert "error" not in outcome, repr(outcome)
    # The URL handed to multiurl did carry the fake query, so its absence from stderr means something.
    assert [_entry_url(entry) for entry in signed] == [f"{mirror.base_url}{DATA_PATH}?{FAKE_SAS_QUERY}"]
    assert mirror.data_gets() == [FIRST_RANGE]
    return outcome["value"], out, err


def runner_summary_json(stderr: str) -> str:
    """The stderr as the node-27 runner stores it: ``_bounded_text`` -> ``SourceDownloadResult.as_dict``."""
    result = runner.SourceDownloadResult(
        source="IFS",
        cycle_time="2026120600",
        status="downloaded",
        return_code=0,
        command=runner._download_command("IFS", "2026120600"),
        result=None,
        stdout_tail=runner._bounded_text(""),
        stderr_tail=runner._bounded_text(stderr),
    )
    return json.dumps(result.as_dict())


def test_sas_shaped_download_writes_no_progress_bar_and_no_query_to_stderr(
    tmp_path: Path, mirrors: Callable[..., Mirror], capfd: pytest.CaptureFixture[str]
) -> None:
    mirror = mirrors()

    payload, out, err = download_sas_shaped(tmp_path, mirror, capfd)

    assert payload.content == BLOB[0:100]
    assert payload.checksum == sha256_bytes(BLOB[0:100])
    for piece in SAS_QUERY_PIECES:
        assert piece not in err, err
    assert PROGRESS_MARK not in err, err
    assert out == ""


def test_runner_summary_of_a_sas_shaped_download_carries_no_signature(
    tmp_path: Path, mirrors: Callable[..., Mirror], capfd: pytest.CaptureFixture[str]
) -> None:
    # #3565: the runner's redaction does NOT remove a line of the default bar's shape (it starts with the
    # file name, and "sig" is not a sensitive key name), which is why the bar is silenced at the source.
    # If a change to packages/common/redaction.py starts catching this line, this assertion fails: update
    # the comment and the assertion, the source-side silence stays.
    bar_line = f"f.grib2?{FAKE_SAS_QUERY}:   0%|          | 0.00/100 [00:00<?, ?B/s]"
    assert FAKE_SIG in runner_summary_json(bar_line)

    _payload, _out, err = download_sas_shaped(tmp_path, mirrors(), capfd)

    assert FAKE_SIG not in runner_summary_json(err)


def test_sas_shaped_rate_limited_transfer_writes_no_progress_bar(
    tmp_path: Path, mirrors: Callable[..., Mirror], capfd: pytest.CaptureFixture[str]
) -> None:
    # HEAD answers 200, the data GET 503: the library has created its bar before the transfer fails.
    mirror = mirrors(answers={".grib2": Answer(503)})
    adapter = build_adapter(tmp_path)
    signed = route_sas_sources(adapter, {"srv-a": mirror.base_url})
    capfd.readouterr()

    outcome, _elapsed = run_capped(lambda: adapter._download_url(SINGLE_RANGE_URL, clip=False))

    _out, err = capfd.readouterr()
    assert isinstance(outcome.get("error"), RateLimitedError), repr(outcome)
    assert [_entry_url(entry) for entry in signed] == [f"{mirror.base_url}{DATA_PATH}?{FAKE_SAS_QUERY}"]
    assert mirror.data_heads() == 1, repr(mirror.requests)
    assert mirror.data_gets() == [FIRST_RANGE], repr(mirror.requests)
    assert ifs_module._IFS_SOURCE_COOLDOWN_UNTIL == {}
    # Tracebacks and the library's own error log line are #3547's; only the bar is asserted on here.
    assert PROGRESS_MARK not in err, err


def test_refused_sas_shaped_probe_writes_no_progress_bar(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    # Control: since #3562 the .index GET fails before the library is called, before and after #3565.
    adapter = build_adapter(tmp_path)
    route_sas_sources(adapter, {"srv-a": refused_base_url()})
    capfd.readouterr()

    outcome, _elapsed = run_capped(lambda: adapter._url_exists(SINGLE_RANGE_URL))

    _out, err = capfd.readouterr()
    assert isinstance(outcome.get("error"), NetworkDownloadError), repr(outcome)
    assert PROGRESS_MARK not in err, err
