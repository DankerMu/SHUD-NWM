# production-topology-contract Specification

## Purpose
Keep the facts of the current production topology stated the same way in every active
runbook, role-boundary document, script and verification instruction, and have a static
guard report text that contradicts them.

## Requirements

### Requirement: Static guardrails block topology drift

The project SHALL provide automated or scripted checks that flag active
compute-role database-writer and display-env-writer drift in current operational
surfaces.

The guard reports on the compute role under each of its names: the codename,
the two host names (`w3`, `w2`) and the role terms. The role terms are "compute
role", "compute control host", "compute host" and "compute node" (the words joined by
one space or one hyphen, in any letter case; "host" and "node" also in the
plural) and
计算角色, 计算控制主机, 计算主机, 计算节点.
The local-PostgreSQL check SHALL have a compute-host leg that recognises the two
host names and the role terms. Its other legs SHALL NOT recognise them.
A host name SHALL be matched on the original text as a lower-case whole token
that is not adjacent to an ASCII letter, digit or underscore, is not part of a
dotted name and is not part of a hyphenated longer name, the ssh alias form
`nwm-` plus host name aside. An upper-case spelling,
a domain name, a longer word that contains the letters and a hyphenated
identifier that contains them are not host names.
An English role term SHALL be matched inside one line as a whole token with the
same boundaries: inside an identifier, a dotted name or a hyphenated longer name
it is not a name of the role, and a term broken across a line end is not matched.
A path segment that is exactly a term is read as the term, as a path segment
that is exactly a host name is. A role term and
host names joined only by the separators that join host names are one name.

#### Scenario: Active node-22 DB writer assumptions are flagged

- **WHEN** an active script, runbook, or governance entry describes
  the compute role, by its codename, as the current NHMS active DB writer or
  asks operators to use a local PostgreSQL named with the codename as current
  production state
- **THEN** the guard reports a finding unless the reference is clearly
  historical, archived, or compatibility-only context

#### Scenario: A database-writer claim about a compute host is flagged

- **WHEN** an active script, runbook, or governance entry describes a compute
  host, by host name, as the current NHMS active database writer or as the host
  of the active primary database
- **THEN** the guard reports the same finding it reports for the codename
- **AND** a negative wording that is allowed for the codename is allowed when it
  uses a host name instead, alone or as a pair of both host names

#### Scenario: A compute host's local PostgreSQL is flagged unless denied

- **WHEN** a clause of an active surface names a compute host, by host name,
  together with a local PostgreSQL
- **THEN** the guard reports a finding unless that same clause denies that such
  a database exists or forbids its use; wording that only calls it inactive or
  outside today's topology is not a denial
- **AND** the archived, stopped or rollback wording that excuses a reference to
  the retired host's own PostgreSQL does not excuse it

#### Scenario: The guard reports a database-writer claim made with a role term

- **WHEN** an active script, runbook, or governance entry uses a role term for
  the subject of a current NHMS active database-writer claim or of an
  active-primary claim
- **THEN** the guard reports the same finding it reports for the codename
- **AND** a negative wording that is allowed for the codename is allowed when it
  uses a role term instead
- **AND** a line that holds only a role term opens a claim the way a line that
  holds only the codename does

#### Scenario: The compute-host leg reads role terms

- **WHEN** a clause of an active surface uses a role term, and the same clause
  names a local PostgreSQL
- **THEN** the guard reports what it reports for a host name in that clause,
  with the same denials; the table-row and scenario-title scenarios are the
  only other exceptions, for a role term and for a host name
- **AND** the legs for the retired host's mirror and port do not read role
  terms

#### Scenario: A scenario title that says what is flagged is not a claim

- **WHEN** the text of a line starts with `#### Scenario:` and contains "is
  flagged" or "are flagged" after it (any letter case), in any scanned file
- **THEN** the guard reports no database-writer finding for that line, whichever
  name of the role it uses, and no compute-host-leg finding
- **AND** the same words without the title prefix are still reported
- **AND** a title that says something "is not flagged" is read as any other
  line
- **AND** the rule excuses no other line: a claim on a neighbouring line is
  judged as it would be without the rule

#### Scenario: A role term inside a longer name is not a name of the role

- **WHEN** a line names a database writer and contains the words of a role term
  only inside an identifier, a dotted name or a hyphenated longer name
- **THEN** the guard reports no compute-role finding for it

#### Scenario: A table row about node-27 is not a claim about the compute role

- **WHEN** a line starts with `|` and its first cell, asterisks and code
  font aside, is exactly `node-27`
- **THEN** the compute-host leg reads each cell of the row on its own, so a name
  of the role in one cell and node-27's own PostgreSQL in a different cell are
  not a claim
- **AND** a cell that holds both is still reported
- **AND** a cell ends at a `|` that is not escaped
- **AND** a row with any other first cell (a name of the role, a longer name
  that contains `node-27`, both, neither) is read as a whole line

#### Scenario: Text that only looks like a host name is not flagged

- **WHEN** a line names a database writer and contains a host name's letters
  only in upper case, inside a domain name, or inside a longer word
- **THEN** the guard reports no compute-role finding for it

#### Scenario: Slurm's accounting database is not an NHMS database

- **WHEN** a clause says that slurmdbd or Slurm accounting on a compute host
  writes to its own accounting store, and names no PostgreSQL, primary, NHMS or
  current, active or production state
- **THEN** the guard reports no database-writer finding for it, whichever name
  of the role the clause uses
- **AND** a clause that names slurmdbd and also claims the PostgreSQL or NHMS
  primary for the host is still reported

#### Scenario: Display env is not reused for data-plane writer jobs

- **WHEN** active scripts or runbooks configure data-plane writer or archived
  rollback mirror jobs
- **THEN** the guard reports a finding if they source `infra/env/display.env` as
  the writer/mirror authority
- **AND** display API restart and readonly object-store reads may still use
  display runtime env where appropriate

### Requirement: The compute role's scheduler consumes node-27 NFS raw manifests

The system SHALL keep the compute role as the production scheduler/control point
after node-27 owns GFS/IFS source downloads, and SHALL make shared NFS raw
manifests the source acquisition handoff between node-27 and the compute role.

#### Scenario: Scheduler validates NFS raw before downstream start

- **WHEN** the compute role's scheduler evaluates a production GFS or IFS source
  cycle
- **THEN** it checks the configured shared NFS object-store for the node-27 raw
  manifest
- **AND** it verifies manifest source, cycle, URI suffix, entry list, and
  referenced local raw files
- **AND** it records the NFS raw-manifest evidence with the candidate state.

#### Scenario: Raw-ready cycle skips node-22 download

- **WHEN** the compute role's scheduler finds node-27 NFS raw ready for a cycle
  whose canonical rows are absent
- **THEN** it builds a downstream restart candidate with `restart_stage=convert`
- **AND** it marks fresh ingestion as not required for that candidate
- **AND** it does not submit a `download_source_cycle` of its own for that cycle.

#### Scenario: Raw-ready cycle is staged for compute nodes before submit

- **WHEN** the compute role's scheduler is configured to stage node-27 NFS raw
  inputs
- **AND** it is about to submit a raw-ready downstream restart candidate
- **THEN** it copies the manifest's referenced raw files from shared NFS to the
  configured compute-visible object-store root
- **AND** it copies the raw manifest last
- **AND** it records raw-input staging evidence before calling Slurm.

#### Scenario: Missing required NFS raw blocks fallback download

- **WHEN** the scheduler is configured to require node-27 NFS raw manifests
- **AND** the expected raw manifest is missing, invalid, or references missing
  raw files
- **THEN** the candidate is blocked with NFS raw-manifest evidence
- **AND** the scheduler does not fall back to a download by the compute role.

### Requirement: Historical node-22 PostgreSQL retirement remains separately gated

The system SHALL treat the local PostgreSQL `:55433` of the retired node-22 host
as historical, do-not-connect, archived/stopped rollback-only state after #837;
this node-27 download / NFS handoff change SHALL NOT reintroduce it as an active
DB dependency.

#### Scenario: Retirement stop gate is bounded by archive and DB-free proof

- **WHEN** an operator stops the historical PostgreSQL of the retired node-22 host
- **THEN** an archive/dump path and checksum have been recorded
- **AND** a replacement for scheduler locks, candidate state, job state, and
  required operational receipts has been implemented
- **AND** post-stop evidence shows no `:55433` listener on the retired node-22 host
- **AND** scheduler runtime evidence remains DB-free with compute API and Slurm
  gateway health still passing
- **AND** a rollback note identifies the emergency restore path.

#### Scenario: Full post-retirement E2E remains separately tracked

- **WHEN** operators claim full post-retirement production handoff closure
- **THEN** live production cycles covering GFS and IFS have advanced through
  node-27 download, NFS-gated scheduling by the compute role, downstream compute,
  node-27 ingest, and public display readiness
- **AND** the evidence is recorded under the pending full E2E task rather than
  the historical PostgreSQL stop/archive gate.

#### Scenario: Guardrails block node-22 DB drift

- **WHEN** active env templates, scripts, runbooks, or verification instructions
  reintroduce `:55433` of the retired node-22 host or `10.0.2.100:55433` as active
  business DB state
- **THEN** static topology guardrails report a failure unless the reference is
  clearly historical, archived, or compatibility-only with sunset wording
- **AND** current download ownership examples do not instruct the compute role
  to perform production GFS/IFS source downloads when the NFS raw-manifest gate
  is enabled.

### Requirement: Current production topology is a governed contract that names the compute hosts

The project SHALL keep current production topology facts consistent across
active runbooks, role-boundary docs, scripts, and verification instructions.

The compute role SHALL be hosted on two dedicated LAN hosts behind node-27:
`w3` (Slurm controller, compute, scheduler timers, Slurm Gateway, scheduler
journal) and `w2` (compute, `workspace/runs`). The host `210.77.77.22` SHALL be
treated as retired from NHMS compute and kept only as a rollback archive.
`node-22` and `node22` SHALL remain the codename of the compute role in
identifiers (script names, unit names, env keys, receipt schema ids and
capability names); an identifier carrying that codename denotes the compute
role, not the retired host. A requirement title is prose, not an identifier.

#### Scenario: Active docs describe the current split

- **WHEN** an operator follows current production docs
- **THEN** the compute role is described as compute/Slurm/artifact producer only
- **AND** node-27 is described as active DB, ingest writer, display API, and
  frontend host
- **AND** historical material about the database or the writer role of
  the retired node-22 host is clearly marked as historical or out of current
  NHMS production topology

#### Scenario: The compute role names its hosts

- **WHEN** agent instructions, `docs/governance/ROLE_BOUNDARY.md`, or
  `docs/runbooks/current-production-ops.md` state where compute runs
- **THEN** they name `w3` and `w2` as the hosts of the compute role
- **AND** they state that the host `210.77.77.22` is retired from NHMS compute
  and is a rollback archive only
- **AND** they link `docs/runbooks/w2-w3-compute-topology.md` for the host
  layout

#### Scenario: Compute hosts inherit every compute-role boundary

- **WHEN** a rule in this contract, in agent instructions, or in a current
  runbook restricts the compute role, under a role term or under its codename
  (no connection to any active NHMS database, no writer role, exact-interpreter
  execution, changes only at a scheduler pass boundary)
- **THEN** the rule applies to `w3` and to `w2`
- **AND** no current doc presents `w3` or `w2` as an NHMS database host, an
  ingest writer, or a display host

#### Scenario: Only the control host runs the production user's units

- **WHEN** agent instructions or the host-layout runbook describe access to
  `w2`
- **THEN** they state that the production user's systemd user manager runs
  on `w3` only, because the home directory holding the user units is shared
  with `w2` over NFS
- **AND** they forbid logging in to `w2` as the production user and enabling
  linger for it there

#### Scenario: Retired-host material keeps its meaning

- **WHEN** a doc or spec speaks of node-22 local PostgreSQL, port `:55433`, or
  the Python 3.12.7 environment of #1831
- **THEN** "node-22" there denotes the retired host `210.77.77.22`, not the
  compute role, and the archived/stopped do-not-connect wording stays

#### Scenario: Node-22 local PostgreSQL is marked do-not-connect

- **WHEN** active docs, scripts, env templates, or verification instructions
  mention the local PostgreSQL of the retired node-22 host, port `:55433`, or
  an archived rollback DB mirror of that host
- **THEN** that PostgreSQL MUST be marked historical, do-not-connect
  for current NHMS production state, archived/stopped rollback-only, and
  sunset-bound
- **AND** any archived rollback mirror reference MUST state explicit DSN only,
  archived-rollback allow flag, compatibility-only purpose, and removal/sunset
  condition

#### Scenario: Verification routes to the correct oracle

- **WHEN** a change modifies ingest, display, DB writes, object-store display
  readiness, or frontend live behavior
- **THEN** validation instructions route live DB/display evidence to node-27
- **AND** validation instructions route Slurm scheduling behavior to the
  compute role's control host `w3`
- **AND** local-only checks are not presented as substitutes for required
  node-27 live receipts

### Requirement: Live text names the compute role and keeps the codename for names

Live documentation, capability specs, agent instructions, env templates, unit files and the
human-read text of code SHALL say where compute work happens with the terms that
`openspec/glossary.md` defines: the compute role, the compute control host, the compute hosts, the
compute node, or a host name (`w3`, `w2`) where the particular host matters. The codename (`node22`,
`node-22`, also written `node 22`) and its shorthand (`22 节点`, `22-node`, `22 compute-control`)
SHALL NOT stand for the place where compute work happens. The codename SHALL remain only:

- as part of a name;
- as a persisted or compared value, and in the comment text of an applied migration;
- in a sentence that defines the codename;
- in a statement about the retired host `210.77.77.22`, and in a dated observation of that host;
- in the topology gate's match vocabulary, also where a finding text lists the names it matches,
  and in a test's own input;
- in the title of a scenario of a capability spec: the spec tooling matches a scenario by its title,
  so a title is changed only when its requirement is removed and added again;
- in history records.

#### Scenario: The glossary is the source of the terms

- **WHEN** `openspec/glossary.md` is read
- **THEN** it defines the compute role, the compute control host, the compute hosts, the compute
  node, the host names `w3` and `w2`, the codename, and the retired node-22 host
- **AND** it states that the runtime service role `compute_control` is an identifier and is not the
  compute role

#### Scenario: Live text does not use the codename as a place

- **WHEN** a live runbook, a capability spec, an agent instruction file, an env template, a unit
  file, or a message, help text, docstring or comment in code says who does compute work or where it
  runs
- **THEN** it uses a glossary term
- **AND** a line where the codename or its shorthand stands alone belongs to one of the classes the
  requirement lists

#### Scenario: Names keep the codename

- **WHEN** a file, script, unit, module, function, env key, schema id, capability name, CLI flag,
  marker, check id or path contains the codename
- **THEN** it keeps its name
- **AND** running prose that mentions it writes the name in code font

#### Scenario: A requirement title is not a name

- **WHEN** a requirement title uses the codename for the compute role or for something the role owns
- **THEN** the title uses a glossary term instead
- **AND** a title about the retired host or its database keeps the codename

#### Scenario: A scenario title is a key

- **WHEN** the title of a scenario of a capability spec carries the codename or its shorthand
- **THEN** the title keeps its wording until its requirement is removed and added again
- **AND** the text under it does not use the codename or its shorthand for the compute role

#### Scenario: The production-ops pages carry no command addressed to the retired host

- **WHEN** `docs/runbooks/current-production-ops.md` or a page under
  `docs/runbooks/production-ops/` gives a command
- **THEN** no command is a literal `ssh` to `210.77.77.22`
- **AND** a step that runs on the compute control host says so, and the page links the section of
  `docs/runbooks/w2-w3-compute-topology.md` that says how the compute hosts are reached

#### Scenario: History is not rewritten

- **WHEN** an archived change, a receipt, a plan, an ADR, a review log or `progress.md` uses the
  codename
- **THEN** its text is left as written
