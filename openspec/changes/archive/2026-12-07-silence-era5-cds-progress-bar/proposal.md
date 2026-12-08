# The ERA5 CDS client is built without a progress bar (#3569)

## Why

`CDSAPIClient.__init__` builds `cdsapi.Client()` with no arguments, so `progress` is its default `True`. On the current CDS client branch the download goes through `multiurl.download` with its default tqdm bar: one line on stderr per transfer, whose description is the `Content-Disposition` file name or the basename of the result URL **with its query**. Whether CDS result URLs carry a signed query cannot be settled offline; the channel is the one #3565 closed for IFS. The path is dormant (default backend `gcs`, no scheduler entry for ERA5 downloads), so this is preventive.

## What changes

- `workers/data_adapters/era5_adapter.py`: `cdsapi.Client(progress=False)` — the only argument that turns the bar off on both client branches (`quiet=True` does not on the current branch).
- `tests/test_era5_adapter.py`: a test with a fake `cdsapi` module injected into `sys.modules` whose `Client` records its constructor arguments; the existing `test_adapter_default_client_cds_fallback`, which swallows every exception and asserts nothing, is rewritten on the same fake.

## Must preserve

- `CDSAPIClient(client=<object>)` does not import `cdsapi` and uses the object as given.
- A missing `cdsapi` still raises `ERA5AdapterError("cdsapi is required for real ERA5 downloads.")`.
- The GCS backend, download semantics, retries, timeouts, stdout.
- No test needs `~/.cdsapirc`, a real `cdsapi.Client`, or the network.

## Consequences and residuals to state in the PR

- No `quiet=True`: the client's INFO lines (request id, status) stay, on purpose — they are what an operator needs when a CDS request hangs. On the old `cdsapi.api.Client` branch (keys of the form `UID:KEY`; the current branch is the library's `LegacyClient` wrapper) one of those INFO lines names the full result URL; `progress=False` cannot turn it off. The library prints it through a stream handler of its own at INFO, so a redacting handler on the root logger at WARNING (#3547, when merged) would not cover it either. Dormant twice over (non-default backend, old key format); left as a named residual.
- Also on the old branch, the library's `Result.__del__` prints an exception from its clean-up request with a bare `print` (stdout); that request addresses `tasks/<request id>`, not the result URL. Review found it; not changed.
- `pyproject.toml` allows `cdsapi>=0.7.0`; `uv.lock` pins 0.7.7, the version the keyword was checked against on both branches. Every environment of this project installs from the lock.
- On the current branch `multiurl`'s own WARNING / ERROR records can name the full result URL; they leave through the root logger and are #3547's subject.
- Deviation from the issue: it says no capability spec changes; this change adds one requirement to `era5-data-acquisition` so that the behaviour is pinned somewhere other than a test.
- Nothing to observe after deployment: no production path builds this client.

## Out of scope

Exception text of the CDS client reaching `error_message` unredacted (the CLI's stderr prints are #3547's subject; the stored record is not covered by either); wiring ERA5 into a scheduler; the default backend; IFS / GFS.

## Triage

Fixture level: compact (the issue's suggestion). Risk packs: Secrets / redaction (preventive); Legacy compatibility (constructor behaviour). Not selected: Data correctness, Concurrency, Config, Error handling, Public API.
