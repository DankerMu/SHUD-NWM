# Proposal: the env-file authority requirement names where a leftover `compute.env` can be (#3480 item 3)

## Why

`compute-scheduler-operationalization`, requirement "The compute units' environment-file authority is documented",
says `infra/env/README.md` SHALL state that "an `infra/env/compute.env` still present on the host is a leftover of
the retired docker/compose lane". Since the topology sweep the subject of that requirement is the compute role, which
runs on two hosts, so "the host" refers to nothing. `infra/env/README.md` carries the same phrase ("where it is still
present on the host") and, in the same paragraph, uses the codename as a place ("Verified on node-22 read-only
2026-09-02").

Where such a file is today is already recorded in that README paragraph: the retired node-22 host still has one, kept
by owner decision (#3164); the compute hosts' checkout has none (read 2026-11-27, receipt
`docs/runbooks/receipts/2026-11-27-w3-env-dir-and-copyback-root.md`). #3480 proposed "still present on a compute
host". That would be a true conditional, but it leaves out the one host that does have the file, so the requirement
names both.

## What changes

- The requirement is MODIFIED: "still present on the host" becomes "wherever one is still present (on a compute host
  or on the retired node-22 host)". Its scenario is unchanged.
- `infra/env/README.md`: the paragraph's lead says "wherever it is still present", and the dated verification says it
  was read on the retired node-22 host, which was the compute host on that date.
- Tests in the new `tests/test_env_file_authority_wording.py` bind the wording: the README paragraph and the
  requirement carry no "on the host", and the README's dated verification sentence names the retired host in the
  glossary's words.

Carried in the same PR, outside this change (no capability spec is touched by them): #3480 item 1 (a test that pins
the stall probe's timestamp parser under named host zones) and item 2 (present-tense statements inside dated blocks
of `docs/runbooks/production-ops/operating-scope.md` and `known-issues-state-index.md`).

## What does not change

- No code, unit file, env template or script changes. No statement about what any unit loads changes.
- The scenario "Reader resolves the scheduler's basin configuration" and every other requirement of the capability.
- #3480 items 4 (placeholder Purposes) and 5 (scenario titles with the codename) wait for an owner decision.
