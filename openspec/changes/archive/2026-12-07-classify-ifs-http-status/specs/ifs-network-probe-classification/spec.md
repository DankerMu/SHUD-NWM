## MODIFIED Requirements

### Requirement: IFS probe failure classification

The system SHALL distinguish IFS source-cycle absence from compute-node DNS, network, timeout, or equivalent probe failures during availability discovery and source-cycle download preflight. A mirror answering HTTP 404 SHALL count as not-found, HTTP 403 as forbidden, HTTP 429 or 503 as rate limited, whichever HTTP library raised the error. A forbidden mirror SHALL NOT end the probe: the remaining mirrors are still asked.

#### Scenario: Published cycle discovered through a mirror

WHEN IFS availability discovery probes a configured mirror for forecast hour 0
AND the mirror confirms the object exists
THEN the returned discovery has `available=true`
AND `status=discovered`
AND existing forecast-cycle upsert behavior is preserved.

#### Scenario: Source cycle genuinely unpublished

WHEN every configured IFS mirror responds with a not-found/unpublished result for the same source cycle
THEN the returned discovery has `available=false`
AND `status=unavailable`
AND `reason=source_cycle_unavailable`
AND `classifier=unavailable`
AND no forecast-cycle row is created for that cycle.

#### Scenario: All mirrors fail due to DNS or network

WHEN every configured IFS mirror probe fails due to DNS/name-resolution, network, timeout, or equivalent connectivity errors
THEN the returned discovery has `available=false`
AND `status=probe_failed`
AND `reason=source_cycle_probe_failed`
AND `classifier=network_error`
AND `retryable=true`
AND evidence includes bounded attempted mirrors with redacted URI, source, concrete error class, and redacted error message
AND evidence reports the total attempted count and omitted attempted count when configured sources exceed the emitted evidence limit.

#### Scenario: All mirrors are rate limited

WHEN every configured IFS mirror probe is rate limited
AND no configured mirror confirms the object exists
THEN the returned discovery has `available=false`
AND `status=rate_limited`
AND `reason=source_cycle_rate_limited`
AND `classifier=rate_limited`
AND `retryable=true`
AND evidence includes bounded redacted attempted mirror evidence.

#### Scenario: Mixed not-found and network failures

WHEN at least one configured IFS mirror reports not-found/unpublished
AND at least one configured mirror fails due to DNS/name-resolution, network, timeout, or equivalent connectivity errors
AND no configured mirror confirms the object exists
THEN the returned discovery has `status=probe_failed`
AND `reason=source_cycle_probe_failed`
AND `classifier=network_error`
AND `retryable=true`
AND evidence preserves both not-found and network/probe attempts.

#### Scenario: A forbidden mirror does not end the probe

WHEN an IFS availability probe is forbidden by a configured mirror
AND a later configured mirror confirms the object exists
THEN the returned discovery has `available=true`
AND `status=discovered`
AND evidence preserves the forbidden attempt.

#### Scenario: Forbidden source remains non-retryable

WHEN every configured IFS mirror forbids the availability probe
THEN the returned discovery has `available=false`
AND `status=forbidden`
AND `reason=source_cycle_forbidden`
AND `classifier=forbidden`
AND `retryable=false`.

#### Scenario: Forbidden mixed with other outcomes

WHEN at least one configured IFS mirror forbids the probe
AND no configured mirror confirms the object exists
AND at least one other mirror reports not-found, is rate limited, or fails with a network error
THEN the returned discovery is classified by the other outcomes: `probe_failed` if any mirror failed with a network error, else `rate_limited` if any mirror was rate limited, else `unavailable`.
