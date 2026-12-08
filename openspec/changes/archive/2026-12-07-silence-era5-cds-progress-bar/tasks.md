# Tasks

Fixture level: compact. Risk packs: Secrets / redaction (preventive); Legacy compatibility.

## 1. Implementation (implementer)

- [x] 1.1 `workers/data_adapters/era5_adapter.py`: `cdsapi.Client(progress=False)`. Nothing else in the file.

## 2. Tests (implementer) — `tests/test_era5_adapter.py`

- [x] 2.1 New: a fake `cdsapi` module put in `sys.modules` with `monkeypatch.setitem`; its `Client` records `args` / `kwargs`. `CDSAPIClient()` → exactly one construction, no positional argument, `kwargs == {"progress": False}`; `.client` is the fake's instance. Red before (`kwargs == {}`).
- [x] 2.2 New: `CDSAPIClient(client=obj)` with a fake `cdsapi` module whose `Client` raises if called, and (separately) with `monkeypatch.setitem(sys.modules, "cdsapi", None)` → no import error, `.client is obj` (control, green before).
- [x] 2.3 New: `monkeypatch.setitem(sys.modules, "cdsapi", None)` and no client → `ERA5AdapterError` with the existing message (control, green before).
- [x] 2.4 The one edited existing test: `test_adapter_default_client_cds_fallback` loses its `except Exception: assert True` and asserts, on the fake module, that `ERA5Adapter._default_client("cds")` returns a `CDSAPIClient` whose client was built with `progress=False`. No other existing test changes.
- [x] 2.5 Mutations, each red and reverted (sha checked): the argument removed (2.1, 2.4); `progress=True` (2.1); `quiet=True` passed instead or in addition (2.1's exact `kwargs`); the supplied client replaced by a constructed one (2.2).

## 3. Evidence floor

- [x] 3.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; `openspec validate silence-era5-cds-progress-bar --strict --no-interactive` before archive and `openspec validate --specs --strict --no-interactive` after it.
- [x] 3.2 Local: `tests/test_era5_adapter.py`, the other adapter test files, the scanner guards and entropy-audit tests.
- [ ] 3.3 node-27, temporary worktree: `tests/test_era5_adapter.py`; receipt on the PR and on #3569.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
- [x] 3.5 Docs (orchestrator): none expected (grep for a runbook that describes the CDS client's stderr); spec delta; archive in the last push.
