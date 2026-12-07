# Design

All names are symbols in `workers/data_adapters/ifs_adapter.py`.

## Rules

1. **State.** An instance attribute on `IFSAdapter`, `_network_failed_sources: list[str]`, created empty in `__init__`: the mirror names that exhausted their network retries in this instance's lifetime, in the order that happened. Not module state (the cooldown table is module state; the two are kept physically apart), not persisted, not part of any identity.

2. **Listing.** In `_download_entry`, the branch that handles a mirror's `NetworkDownloadError` appends the mirror to the list if it is not on it, and logs one WARNING with the fixed phrase `tried last for the rest of this command`, naming the mirror and the file. No other branch touches the list. The only `NetworkDownloadError` that reaches that branch is the one `_download_with_retries` raises after `1 + max_retries` unclassified attempts, so "exhausted" needs no counter of its own. The existing per-failure WARNING of that branch ("… trying next mirror") stays as it is.

   What ends there, and is therefore listed: timeouts, connection and DNS errors; any HTTP status other than 404 / 403 / 429 / 503; a SAS-token request error; an `.index` without the requested fields or one that does not parse; a missing download library; a URL the adapter cannot parse. What does not: a classified status (404, 403, 429, 503), a `cdo` error, a checksum mismatch, an oversize file, an object-store error.

3. **Order.** For each file, `_download_entry` walks: the mirrors of `config.sources()` that are not on the list, in configured order; then the mirrors of `config.sources()` that are on the list, in the order they were listed. The walk is generated from `config.sources()` only: a name on the list that is not in `config.sources()` is ignored. The cooldown check stays first inside the walk: a cooling mirror is skipped wherever it stands and counts as rate limited, as today. Every mirror of `config.sources()` appears exactly once per file.

   `config.sources()` pins the directly served `ecmwf` source to the end of the configured order. That pin is part of the configured order and nothing more: an unlisted `ecmwf` is tried before every listed mirror. Production configures `ecmwf` (order aws, azure, google, ecmwf), so once all three cloud mirrors are listed, the remaining files of the command ask `ecmwf` first — the three mirrors ahead of it have each just failed `1 + max_retries` times. If `ecmwf` answers with rate limiting it cools and is skipped, as today.

4. **No re-admission.** Nothing removes a mirror from the list. A listed mirror that delivers a file stays listed.

5. **Nothing else changes.** The final-error table (when no mirror delivered, its code depends on which outcomes were seen, not on the order; a `cdo` error, a checksum mismatch, an oversize file or a store error still ends the file at the mirror that produced it, as today, so which mirror is asked first decides whether such an error is met), `attempts` bookkeeping, the cooldown table, `config.sources()`, `source_policy_identity`, discovery (`_discover_cycle_availability` neither reads nor writes the list). In the final error's message, mirror names appear in walk order, and "the last network error" is that of the last mirror walked.

## What it bounds

A mirror that fails with network errors for a whole command is given `1 + max_retries` attempts on the first file it is asked for, and after that only on files that every unlisted mirror failed to deliver. With one dead mirror and healthy others that is 4 attempts per command instead of 4 per file.

When every mirror ends up listed, the order is the order in which they failed; nothing is excluded, and the command behaves as it does today.

`download_plan` returns at the first file no mirror delivered, so inside one pass a "next file" exists only after a file that some mirror delivered.

## One process, one instance

`workers/data_adapters/cli.py::_download_ifs` builds one adapter per command; the node-27 runner (`scripts/node27_download_cycles.py`) and the diagnostic runner (`scripts/run_qhh_cycle.sh`) each start one command per cycle as a child process. So "for the rest of the command" is the instance's lifetime, and no production path carries the list from one cycle to another. Tests that run several `download_plan` passes on one instance see the list carried over; that is the stated behaviour, and a test pins that a new instance starts empty.

## Review focus

- Any path on which a mirror of `config.sources()` is not tried for a file although it is neither cooling nor has it delivered — reordering must never become exclusion.
- Any write to `_IFS_SOURCE_COOLDOWN_UNTIL`, or any "rate limited" accounting, caused by a network failure or by the list.
- The walk when a mirror is both cooling and listed; when all are listed; when `adapter.config` is reassigned so that the list holds a name no longer configured.
- Log wording.
