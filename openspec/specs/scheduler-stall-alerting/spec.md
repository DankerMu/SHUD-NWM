# scheduler-stall-alerting Specification

## Purpose

A stalled compute lane must announce itself. This capability governs the compute role's side of
that: a read-only, database-free health probe that grades the DB-free scheduler's systemd
units, its governed pass artifacts and its no-progress tracker into one verdict per tick,
and exits non-zero for anything but healthy — the journal and a failed unit being the only
alerting signals it gives (the generic unit-failure alert of the compute control host mails a
failed unit).

It is the compute role's counterpart of `frontier-stall-alerting`, which watches node-27's
published frontier. The two differ where their sides differ: node-27 has a database and a
mail lane of its own; the compute role has no database and the probe sends nothing itself, so
this capability carries no persistent state and no outbound channel. Its detection-only boundary is load-bearing — the probe never starts,
stops or reconfigures the lane it watches.

## Requirements

### Requirement: A stalled DB-free scheduler SHALL become a non-zero unit without anyone reading an artifact

The system SHALL provide a read-only, database-free health probe for the
DB-free scheduler lane of the compute role that reads the scheduler timer and service state, the
governed pass artifacts under the configured evidence root, and the no-progress
tracker, grades them into exactly one verdict, writes a bounded receipt, and
exits non-zero for every verdict other than healthy. The probe SHALL be
detection only: it SHALL NOT start, stop, enable, disable, restart, or reload
any systemd unit, SHALL NOT write anything under the evidence root, and SHALL
NOT clear any lock.

The probe SHALL be self-contained standard-library code that imports no
repository package, so it can be staged and run from outside the deployed
checkout — checking a feature branch out in that tree would put unreviewed code
into the live scheduler tick. Any contract it therefore has to carry a second
copy of — the governed pass filename predicate, its prefix and accepted
suffixes, and the writer's maximum evidence size — SHALL be pinned to the
service-layer definitions by a parity test that asserts those constants
themselves and not merely that a sample of names is classified alike, because a
predicate later narrowed to a stricter name shape would still classify any fixed
sample alike while the copy silently grew permissive.

The verdicts SHALL be evaluated in a fixed precedence order with the first
matching condition winning: unreadable evidence, then the scheduler unit
signals, then the pass-artifact signals, then the no-progress tracker. The
healthy verdict SHALL be reachable only when no other condition matches, and
SHALL NOT be produced as a fallback for evidence the probe could not obtain.

Each non-healthy verdict SHALL name a runbook section, both in the receipt and
on the probe's error output, because the failed unit is what
the compute control host's `OnFailure=` alert lane forwards (`nhms-node22-unit-failure-alert@.service`,
with the unit's last journal lines). The receipt SHALL record every graded signal's observed
value beside the threshold it was compared against, so the verdict can be
re-derived from the receipt alone, and the receipt SHALL be written outside the
evidence root so the probe's own output never enters readiness discovery or
pass-evidence retention.

#### Scenario: The scheduler unit signals outrank the artifact signals

- **WHEN** the scheduler timer is not enabled, or is inactive while its service
  is also not running, or the service's last result was not success, or the last
  trigger is older than the configured bound while the service is not running —
  and the newest pass artifact simultaneously carries the resource-limit
  fallback status
- **THEN** the probe returns the corresponding unit verdict, not the artifact
  verdict, and exits non-zero, because once the lane has stopped running the
  artifact's statement describes a moment in the past
- **AND** the receipt records both observations, so the outranked one stays
  readable

#### Scenario: Missing or untrustworthy evidence is never graded healthy

- **WHEN** the systemd query cannot be executed, exits non-zero, or returns
  fields the probe cannot parse; or the evidence root cannot be listed, or holds
  more entries than the probe's bounded enumeration admits — an unordered
  truncation would silently invalidate the margin the bounded candidate scan
  relies on, so reaching that bound is a reported fact rather than a default; or a
  governed artifact in the graded window is a symlink, is not a regular file,
  exceeds the writer's own maximum evidence size, fails to parse, or records no
  start time; or the tracker is a symlink, is not a regular file, exceeds the
  read bound, fails to parse, carries an unrecognized schema version, or holds a
  malformed entry
- **THEN** the probe returns the probe-failed verdict and exits non-zero
- **AND** the healthy verdict is not reachable on that tick
- **AND** a tracker file that is simply absent is a determinate observation of
  zero entries rather than a failure, because the scheduler writes no tracker at
  all when its circuit is disabled and a missing tracker is the documented shape
  of a first enablement; the receipt records that it was absent

#### Scenario: Configuration is refused before any evidence is gathered

- **WHEN** a threshold falls outside its declared range, the candidate scan
  limit does not exceed the longest graded streak by more than one hour of
  passes (so the ordering-safe prefix the streak search walks would be no
  longer than the threshold, and one neutral pass inside it would make the
  verdict unreachable), or the evidence root is not a directory
- **THEN** the probe exits with the configuration-refusal status, distinct from
  the alert status
- **AND** no pass artifact is opened and no systemd query is executed

#### Scenario: Non-pass state in the evidence root is classified as the service layer classifies it

- **WHEN** the evidence root contains the permanent no-progress tracker,
  operator repair and stale-lock-clear receipts, a retention subdirectory, and
  pre-execution pass snapshots beside the governed terminal pass artifacts
- **THEN** only governed terminal pass artifacts enter the graded window
- **AND** the probe's own copy of the filename predicate and of the maximum
  evidence size agree with the service-layer definitions on every one of those
  names and values, asserted by a test that imports both

### Requirement: A pass that is running SHALL NOT be graded as a lane that has died

Liveness SHALL be taken from the scheduler units themselves, not inferred from
the age of the newest completed pass artifact. A healthy pass on this lane runs
for up to three and a quarter hours, so the newest completed artifact's age
conflates "the timer is dead" with "a long pass is in flight" and cannot carry
the liveness signal. The artifact-age signal SHALL remain as an independent
backstop for the case where the units are healthy but no artifact is being
produced, and its bound SHALL be derived from the measured inter-pass interval
with margin rather than from the timer's nominal cadence.

The scheduler service is a oneshot: while a pass runs it reports the activating
state and never the active state. Every verdict that is conditioned on the
service not running — the stopped-timer verdict, the not-triggering verdict and
the stale-evidence verdict — SHALL therefore treat both the active and the
activating state as running, and SHALL read the sub-state alongside the active
state. A verdict conditioned on equality with the active state alone would fire
during a healthy long pass, which is the exact failure this requirement exists
to prevent, and the stale-evidence verdict SHALL carry that condition
structurally rather than rely on its threshold happening to exceed the longest
observed pass.

The sub-state SHALL be tested against a named set of not-running values rather
than against inequality with the idle value: a oneshot whose run exited
non-zero reports a failed sub-state, and reading that as running would gate off
the stopped-timer verdict and report the lower-precedence service-failure
verdict in its place. An absent sub-state SHALL NOT be graded as either state:
a unit query that returns no sub-state is incomplete evidence and SHALL produce
the probe-failed verdict, which alarms at a higher precedence than any verdict
the sub-state would have gated.

The probe SHALL NOT grade a next-elapse signal, because this timer is armed
relative to its service becoming inactive and reports no realtime next elapse at
all. The timer itself stays active for the whole of a pass, so an inactive timer
SHALL be graded as stopped only when the service is also not running — a
conjunction that is conservative rather than a description of any reachable
in-flight geometry.

#### Scenario: A failed run is not mistaken for a running one

- **WHEN** the scheduler service reports a failed active state and a failed
  sub-state while the timer is inactive
- **THEN** the service counts as not running, so the stopped-timer verdict is
  reachable and is returned ahead of the lower-precedence service-failure
  verdict

#### Scenario: A long pass in flight is healthy

- **WHEN** the scheduler timer reports the active state with a running sub-state
  and the oneshot service reports the activating state with a start sub-state —
  the observed geometry of a pass in flight — while the last trigger time and
  the newest completed pass artifact are both older than their configured bounds
- **THEN** the probe does not return the stopped-timer verdict, does not return
  the not-triggering verdict, and does not return the stale-evidence verdict
- **AND** the remaining signals are still graded, so a genuine condition in the
  same tick still produces a non-healthy verdict

#### Scenario: Units healthy but artifacts stopped is its own verdict

- **WHEN** the timer is enabled and armed, the service's last result was
  success and the service is not running, but the newest completed pass
  artifact's recorded start time is older than the configured artifact-age bound
- **THEN** the probe returns the stale-evidence verdict and exits non-zero
- **AND** when no governed terminal pass artifact exists at all, the probe
  returns the distinct evidence-unavailable verdict rather than the stale one

### Requirement: The no-submission streak SHALL classify every pass shape it can meet, including the degraded ones

The sustained-no-submission signal SHALL classify each graded pass into exactly
one of: a pass that submitted work, which breaks the streak; a pass that
submitted nothing while holding at least one blocked candidate, which extends
it; a pass that submitted nothing and held no blocked candidate, which breaks it
because work that no longer appears blocked is no longer stalled; and a neutral
pass, which neither extends nor breaks it.

Neutral SHALL be decided by an observable the pass writer itself produces, not
by a list of pass status strings. The scheduler's own no-progress circuit
declares early-exit, pre-lock, lock-contended and resource-limit-aborted passes
neither-count-nor-clear, and those are four early-return sites rather than four
status values: the progress guard is constructed only after that region, so a
pass that returned earlier carries no progress-guard block at all. Neutral
SHALL therefore mean a pass whose artifact carries no progress-guard block,
whose submission or blocked-candidate count is absent, or whose status is the
resource-limit fallback. That last clause is not a return to a status allowlist
but a second reading of the same writer: the resource-limit path writes both
counts as zero and may still attach a progress-guard block, so a guard-tripped
resource-limit pass would otherwise read as idle and reset the streak — the
opposite of what the scheduler declares for that class.

A status allowlist SHALL NOT be used in its place, because it is wrong in both
directions on this lane: a reconciled-restart pass carrying dozens of blocked
candidates — the first pass of the very incident this probe exists for — would
be skipped as neutral, a post-candidate preflight-blocked pass (`evidence_preflight_blocked`,
`slurm_preflight_blocked`, bare `preflight_blocked`) is fully observed and counted by
the scheduler yet would also be skipped, and an early-exit pass has no status
string of its own and would fall through to the idle case and reset the streak.

A guard-less pre-candidate preflight-blocked pass (`execution_boundary` equal to
`scheduler_root_preflight_blocked`, `db_free_runtime_preflight_blocked`,
`scheduler_rollback_fence_prepared` or `db_free_registry_blocked`) carries no
progress-guard block and is therefore neutral under the rule above, for this streak,
for the in-flight time gate and for frontier selection; it SHALL NOT be re-classified
as blocked or idle, so the shape taxonomy stays closed and the receipt shape counts
are unchanged. Its condition is reported by the separate preflight-blocked run
predicate (the root-blocked and guard-less preflight-blocked requirements), which
reads `execution_boundary` directly instead of the counts.

The absent-count case is real and is concentrated exactly where the probe is
needed most: the resource-limit fallback artifact is the shape that omits those
counts. Such a pass SHALL NOT be read as having submitted nothing, and SHALL NOT
by itself make the whole tick probe-failed, because a legitimate degraded
artifact inside the window would then suppress every other signal. The neutral
count SHALL be recorded in the receipt.

#### Scenario: A degraded artifact neither advances nor blocks the streak

- **WHEN** the graded window contains a resource-limit fallback artifact whose submission and blocked-candidate counts are absent, surrounded by passes that submitted nothing while holding blocked candidates
- **THEN** the degraded artifact does not advance the streak and does not reset it, the tick is not graded probe-failed on its account, and the receipt records it as neutral
- **AND** the resource-limit condition is still reported, because it is carried by its own higher-precedence verdict

#### Scenario: A fully observed pass is classified by its counts whatever its status

- **WHEN** the graded window contains a pass that carries a progress-guard block, reports a status other than the ordinary submitted or planned ones (a reconciled restart, or a post-candidate preflight block) and records zero submissions with dozens of blocked candidates
- **THEN** that pass extends the streak as blocked work
- **AND** it is not treated as neutral, because the writer observed it fully

#### Scenario: A root-blocked pass stays neutral for every existing signal

- **WHEN** a pass with `execution_boundary: scheduler_root_preflight_blocked` and no progress-guard block sits between two passes that count toward the no-submission streak, or inside an in-flight-held run, or is the newest pass while a frontier entry is bypassed
- **THEN** the streak, the in-flight span and the frontier selection are the same as if that pass were absent, and the receipt counts it as neutral

#### Scenario: A neutral pass does not cost the streak a position

- **WHEN** the configured streak length is reached only by passes that are not
  adjacent, because neutral passes are interleaved among them, under the shipped
  default thresholds
- **THEN** the submission-stalled verdict is returned
- **AND** the receipt records how many neutral passes the search skipped

#### Scenario: The streak needs sustained blocked work

- **WHEN** the configured number of consecutive graded passes each submitted
  nothing while holding at least one blocked candidate
- **THEN** the probe returns the submission-stalled verdict and exits non-zero
- **AND** one pass inside that window that submitted work, or that held no
  blocked candidate at all, breaks the streak and the verdict is not returned

#### Scenario: A transient degraded pass is reported on a window, not on being newest

- **WHEN** a pass carrying the resource-limit fallback status falls inside the
  configured lookback window but is no longer the newest pass, the window being
  evaluated over every artifact the probe successfully read rather than only
  over the shorter streak window
- **THEN** the probe returns the resource-limit verdict and exits non-zero,
  because that status holds only while its pass is newest — minutes on this lane
  — and a point check against the newest pass would almost never observe it
- **AND** the same pass falling outside the lookback window does not produce the
  verdict

#### Scenario: Repeated lock contention is its own verdict

- **WHEN** the configured number of consecutive graded passes each report the
  lock-contended status
- **THEN** the probe returns the lock-contended verdict and exits non-zero,
  a shape this lane has reached before and that no other signal covers: the
  artifacts stay fresh, no candidate is blocked, and the tracker does not grow

### Requirement: Recency SHALL be decided by the artifact's own recorded time, and exclusion SHALL precede truncation

The probe SHALL order the graded window by the start time each artifact records,
SHALL NOT consult file modification times, and SHALL bound both the number of
directory entries it considers and the number of artifacts it opens. This is
load-bearing because the governed pass artifact names carry the cycle only to
the hour followed by a random suffix, so their lexical order contradicts the
order of the start times they record within any hour.

Pre-execution snapshots SHALL be excluded from the candidate set **before** the
lexical truncation that bounds it, not after: a pre-execution snapshot sorts
after the terminal artifact of the same pass, the two coexist on disk long-term,
and truncating first would keep the snapshot and discard the terminal artifact
at the boundary, defeating the margin that makes the bounded scan sound.

#### Scenario: Lexical order contradicts recorded order

- **WHEN** the evidence root holds governed artifacts whose lexical order
  contradicts the order of their recorded start times
- **THEN** the probe grades the artifact whose recorded start time is newest
- **AND** rewriting an old artifact's file modification time to the present
  changes no verdict

#### Scenario: A pre-execution snapshot does not displace its terminal artifact

- **WHEN** a pass's terminal artifact and its pre-execution snapshot both sit at
  the boundary of the bounded candidate scan
- **THEN** the terminal artifact enters the graded window
- **AND** the scan considers enough names that the arbitrary intra-hour
  selection at that boundary cannot displace a pass that belongs in the window;
  a configuration that does not guarantee this is refused before any artifact is
  opened

### Requirement: A structurally unconvergeable no-progress subject SHALL be suppressible by declared reason without suppressing anything else

The no-progress signal SHALL admit a declared set of suppressed reason strings,
matched exactly, whose entries are excluded from that verdict. The suppression
SHALL be stateless configuration whose shipped default is tracked in the
repository: the probe SHALL NOT decide on its own which subjects to ignore by
comparing against its own previous output, because a verdict that clears itself
on the next tick is the probe acknowledging its own alert, and a non-zero unit
must persist while the condition persists. Matching SHALL be on the reason and
not on the subject, because tracker subjects carry a cycle and a subject-keyed
list would need re-editing every cycle.

Suppression SHALL apply to the no-progress verdict alone and SHALL NOT affect
any other signal's grading. Every suppressed entry SHALL still be recorded in
the receipt with its subject, reason, consecutive-pass count, and the rule that
matched it. The operator documentation SHALL state, with its source, why each
shipped suppressed reason cannot converge.

#### Scenario: A chronic entry does not mask a new one

- **WHEN** the tracker holds a suppressed chronic entry at a very high
  consecutive-pass count alongside an unsuppressed entry at or above the
  threshold
- **THEN** the probe returns the no-progress verdict and exits non-zero

#### Scenario: Only chronic entries grade healthy but stay visible

- **WHEN** every tracker entry at or above the threshold matches a declared
  suppressed reason, and no other signal matches
- **THEN** the probe returns the healthy verdict and exits zero
- **AND** the receipt lists each suppressed entry with its consecutive-pass
  count and the matching rule

#### Scenario: Suppression never reaches the other signals

- **WHEN** a declared suppressed reason is present in the tracker while a
  scheduler unit signal, the stale-evidence signal, the resource-limit signal,
  the lock-contention signal, or the no-submission streak also matches
- **THEN** the corresponding verdict is returned unchanged and the exit status
  is non-zero

### Requirement: The watched scheduler units SHALL NOT be touched by the watcher

The probe's own systemd units SHALL query the scheduler units and never depend
on them: no ordering or requirement directive naming the scheduler timer or
service SHALL appear in the probe's unit files, so the watcher can never drag
the watched lane into its own start-up or failure path.

The probe service SHALL carry no environment file. Its thresholds and paths are
environment-overridable, and the shipped defaults are the production values; a
retune SHALL be a recorded drop-in rather than an untracked file that can
silently relax an alert threshold. The unit SHALL unset the database
environment variables it must never see, because this host connects to no
database and the probe requires none.

This change ships no installer. The precedent probe's installer enforces its
protected-state guarantee and rolls back on failure across four units; the
manual before-and-after comparison documented here is weaker on purpose, and the
documentation SHALL say what is given up — enforcement, automatic rollback, and
the coverage of the file-provider refresh units — rather than claim equivalence.

#### Scenario: The probe's units declare no relationship to the scheduler

- **WHEN** the probe's service and timer unit files are read
- **THEN** neither names the scheduler timer or service in any ordering or
  dependency directive
- **AND** neither carries an environment file, and the service unsets the
  database environment variables

#### Scenario: Installation does not disturb the scheduler

- **WHEN** an operator installs the probe by the documented procedure
- **THEN** the scheduler timer's and service's unit-file state and active state
  are recorded before and after and are unchanged
- **AND** the documentation states that this manual comparison replaces an
  enforced, self-rolling-back installer and names what that costs

### Requirement: In-flight-held passes do not clear the stall streak

The stall probe of the compute role SHALL classify a pass with `submitted_count == 0`, `blocked_candidate_count == 0` and at least one skipped candidate that is not a permanent exclusion (`status` `excluded`) and whose reason is outside the scheduler's terminal skip-reason set as in-flight-held. Such a pass SHALL NOT count as progress and SHALL NOT clear the streak. When every non-neutral pass since the last progress pass is blocked or in-flight-held and that span is at least `NHMS_SCHEDULER_STALL_IN_FLIGHT_MINUTES`, the verdict SHALL be non-`ok`. The probe's terminal skip-reason set SHALL be pinned equal to the scheduler's by an automated parity test. An unknown reason, or a non-zero skipped count with a missing or malformed skipped list, SHALL be treated as in-flight. When the last progress pass lies outside the scan window the span SHALL be measured from the oldest scanned pass of the run and reported as a lower bound. The receipt SHALL carry the in-flight-held count.

#### Scenario: All candidates skipped as active duplicates for longer than the gate
- **WHEN** the newest passes all have zero submissions, zero blocked candidates and candidates skipped as `active_duplicate_pipeline`, and the last progress pass is older than the gate
- **THEN** the verdict is not `ok` and the receipt shows the in-flight-held count

#### Scenario: Healthy forecast in flight
- **WHEN** in-flight-held passes span less than the gate since the last progress pass
- **THEN** the verdict stays `ok`

### Requirement: Suppression does not apply to the current frontier

The frontier is the set of lower-cased `<source>_<YYYYMMDDHH>` keys of the candidate, blocked and skipped cycles of the newest non-neutral pass (the whole discovery window of that pass). A no-progress tracker entry matching a suppressed reason is on the frontier when one of those keys appears in its lower-cased subject id, bounded by underscores or the ends of the id — the form in which a job id spells its cycle. Such an entry SHALL be graded as if unsuppressed and SHALL be marked `suppression_bypassed_frontier` in the receipt; an entry whose subject id holds none of the frontier's keys SHALL remain suppressed. The key is compared whole, source included: a subject of another source SHALL NOT be taken for one on the frontier because its cycle time is the same.

A candidate subject, whose id is `<source>:<time>:<model>:<scenario>`, never holds such a key and SHALL therefore stay suppressed while its reason is on the suppression list, whatever its cycle. In the scheduler's data flow a candidate entry exists, almost always, only while the candidate is blocked in the pass the frontier is read from, so a bypass for it would lift practically every suppression of a candidate reason; suppressing such a reason is the operator's explicit choice, and the submission-stall verdict, which suppression does not touch, remains the signal when nothing is submitted.

#### Scenario: Frontier entry with a suppressed reason
- **WHEN** a `comment_accounting_unproven` entry names a cycle present in the newest pass
- **THEN** it participates in the verdict and the receipt marks it `suppression_bypassed_frontier`

#### Scenario: Old-cycle entry with a suppressed reason
- **WHEN** the only matching entries name cycles absent from the newest pass
- **THEN** they stay in `suppressed[]` and the verdict is unaffected

#### Scenario: A candidate entry with a suppressed reason stays suppressed on the frontier

- **WHEN** a candidate subject's reason is on the suppression list, the entry is at the circuit threshold, and the source and cycle in its id are present in the newest pass
- **THEN** it stays in `suppressed[]`, it is not marked `suppression_bypassed_frontier`, and it does not open the circuit verdict

#### Scenario: Another source's job entry of the same cycle time stays suppressed

- **WHEN** a suppressed job entry's cycle time is on the frontier only for a different source
- **THEN** it stays in `suppressed[]`

### Requirement: A root-blocked scheduler SHALL become a non-zero unit

The probe SHALL read `execution_boundary` from each pass artifact into the pass record. The root-blocked verdict SHALL be graded on the preflight-blocked run defined by the next requirement: when that run's newest pass has `execution_boundary` exactly `scheduler_root_preflight_blocked` and the run's span is greater than or equal to `NHMS_SCHEDULER_STALL_ROOT_BLOCKED_MINUTES` (default 60), the verdict SHALL be `scheduler_root_blocked`, exit status 1, runbook section `stall-scheduler-root-blocked`, graded in slot 10, immediately after `lock_contended_persistent` and before `submission_stalled`. Configuration SHALL reject the threshold when it is below twice the minimum inter-pass interval or above the same reachable bound the in-flight gate uses.

The receipt SHALL keep recording `root_blocked_run` with `passes`, `span_minutes`, `threshold_minutes` and `newest_is_root_blocked`, measured exactly as before over the contiguous newest-first sequence of passes whose `execution_boundary` equals exactly `scheduler_root_preflight_blocked`, any other pass ending it. That root-exact run is a prefix of the graded run, so `newest_is_root_blocked` with `span_minutes >= threshold_minutes` SHALL remain sufficient for the verdict; the verdict SHALL be re-derivable from the receipt's `preflight_blocked_run` block alone.

#### Scenario: One hour of root-blocked passes

- **WHEN** the newest thirteen passes carry `execution_boundary: scheduler_root_preflight_blocked`, no progress-guard block and zero counts, with recorded times five minutes apart so the span is exactly 60 minutes, and no higher-precedence condition holds
- **THEN** the verdict is `scheduler_root_blocked`, the receipt names `stall-scheduler-root-blocked` and `root_blocked_run.span_minutes` is 60, and the exit status is 1

#### Scenario: A single transient refusal stays ok

- **WHEN** only the newest pass is root-blocked and the pass before it submitted normally within the window
- **THEN** the verdict is `ok` and `root_blocked_run.passes` is 1

#### Scenario: A non-root pass ends the run

- **WHEN** a `db_free_runtime_preflight_blocked` pass sits between two root-blocked groups and the three groups together span the threshold while the newer root group alone does not
- **THEN** `root_blocked_run` counts only the newer group, `preflight_blocked_run` counts all of them, and the verdict is `scheduler_root_blocked`
- **AND** when the splitter is instead `scheduler_timing_level_unrecognised` or a pass with no `execution_boundary`, both runs count only the newer group and the verdict is `ok`

#### Scenario: Dead lane and pass-limit outrank blocked root

- **WHEN** the scheduler timer is stopped, or a resource-limit pass is inside the pass-limit lookback, while the newest passes are root-blocked beyond the threshold
- **THEN** the verdict is `timer_stopped` or `pass_limit_blocked` respectively, and the receipt still records the root-blocked run

#### Scenario: Blocked root outranks a stalled submission streak

- **WHEN** the root-blocked run meets its threshold and the no-submission streak also meets its threshold
- **THEN** the verdict is `scheduler_root_blocked`

#### Scenario: Unreachable or trivial threshold is rejected

- **WHEN** `NHMS_SCHEDULER_STALL_ROOT_BLOCKED_MINUTES` is 5 or exceeds the reachable bound
- **THEN** configuration loading fails with a message naming the variable and the allowed range

### Requirement: The stall probe's default enumeration bound SHALL cover the evidence retention volume
`scripts/node22_scheduler_stall_health.py` SHALL default `NHMS_SCHEDULER_STALL_MAX_ENTRIES_SCANNED` to 65536, so an evidence root that holds more than 4096 entries within the 90-day evidence retention window is still graded. Reaching the configured bound SHALL remain a `probe_failed` error and SHALL NOT silently truncate the listing.

#### Scenario: Catch-up sized evidence root is graded with the default bound
- **WHEN** the evidence root holds more than 4096 entries, a healthy pass window is present, and no `NHMS_SCHEDULER_STALL_MAX_ENTRIES_SCANNED` override is set
- **THEN** the verdict is not `probe_failed` and no enumeration-bound error is reported

#### Scenario: An explicit bound below the entry count still fails closed
- **WHEN** `NHMS_SCHEDULER_STALL_MAX_ENTRIES_SCANNED` is set below the number of entries in the evidence root
- **THEN** the probe reports `probe_failed` with the enumeration-bound error

### Requirement: Every guard-less preflight-blocked boundary SHALL become a non-zero unit naming its remedy

The probe SHALL carry a pinned table of the guard-less pre-candidate `preflight_blocked` boundaries whose artifact lands, each mapped to the verdict of its remedy class: `scheduler_root_preflight_blocked` to `scheduler_root_blocked`, `db_free_runtime_preflight_blocked` to `scheduler_db_free_runtime_blocked`, `scheduler_rollback_fence_prepared` to `scheduler_rollback_fenced`, and `db_free_registry_blocked` to `scheduler_registry_blocked`; the runbook sections are `stall-scheduler-root-blocked`, `stall-scheduler-db-free-runtime-blocked`, `stall-scheduler-rollback-fenced` and `stall-scheduler-registry-blocked`, one per verdict.

The preflight-blocked run SHALL be the contiguous newest-first sequence, within the ordering-safe prefix, of passes whose `execution_boundary` equals exactly any key of that table; a change from one table boundary to another SHALL NOT end the run, because every member is a pass the scheduler refused before candidate selection, so the lane has submitted nothing across the whole span. Any other pass SHALL end it, including `scheduler_timing_level_unrecognised`, `scheduler_progress_guard_blocked`, a pass with no `execution_boundary`, and every pass that reached candidate selection. When the newest pass is in the run and the run's span is greater than or equal to `NHMS_SCHEDULER_STALL_ROOT_BLOCKED_MINUTES`, the verdict SHALL be the table verdict of the newest pass's boundary, exit status 1, in slot 10; the four verdicts are mutually exclusive because they are picked by the same newest pass. These passes SHALL stay neutral for the no-submission streak, the in-flight time gate and frontier selection.

The receipt SHALL record `preflight_blocked_run` on every verdict with `passes`, `span_minutes`, `threshold_minutes`, `newest_boundary`, `remedy_verdict` (the table verdict of `newest_boundary`, or null for an empty run) and `boundary_passes` (the number of run members per boundary), so slot 10 can be re-derived from the receipt alone: it fires `remedy_verdict` when that is not null and `span_minutes >= threshold_minutes`.

A parity test SHALL enumerate, from the writer source, every dict literal whose `status` is `preflight_blocked`, and SHALL assert that the boundaries of those without a `progress_guard` key equal the probe's table plus an explicit exemption set (`scheduler_timing_level_unrecognised`, whose artifact never lands), and that those with one equal the explicit guarded set (`scheduler_progress_guard_blocked`); a literal whose boundary cannot be read SHALL fail it.

#### Scenario: One hour of a sibling boundary raises its own verdict

- **WHEN** the newest thirteen passes, five minutes apart, all carry one of `db_free_runtime_preflight_blocked`, `scheduler_rollback_fence_prepared` or `db_free_registry_blocked`, no progress-guard block and zero counts, and no higher-precedence condition holds
- **THEN** the verdict is respectively `scheduler_db_free_runtime_blocked`, `scheduler_rollback_fenced` or `scheduler_registry_blocked`, the exit status is 1, the receipt names that verdict's runbook section, and `preflight_blocked_run` records 13 passes over 60 minutes with that boundary as `newest_boundary`
- **AND** twelve such passes span 55 minutes and the verdict is `ok`

#### Scenario: Repairing the roots while the NFS is unmounted never returns to ok

- **WHEN** a lane that has been `scheduler_root_preflight_blocked` for an hour flips to `db_free_runtime_preflight_blocked` because the `/scratch` roots were repaired while `/ghdc` stays unmounted
- **THEN** from the first tick after the flip the verdict is `scheduler_db_free_runtime_blocked`, not `ok`, and `preflight_blocked_run.boundary_passes` counts both boundaries
- **AND** after one pass that submits work the verdict is `ok` and `preflight_blocked_run.passes` is 0

#### Scenario: A flip back to the root boundary keeps the run

- **WHEN** an hour of `db_free_runtime_preflight_blocked` passes is followed by one `scheduler_root_preflight_blocked` pass
- **THEN** the verdict is `scheduler_root_blocked` although `root_blocked_run.span_minutes` is 0

#### Scenario: Higher slots outrank and the streak is outranked

- **WHEN** a sibling run meets the threshold while the timer is stopped, or while a resource-limit pass is inside the lookback, or while the no-submission streak also meets its threshold
- **THEN** the verdict is `timer_stopped`, `pass_limit_blocked`, or the sibling's own verdict respectively, and the receipt still records the run

#### Scenario: A new guard-less boundary in the writer turns the parity test red

- **WHEN** the writer source gains a `preflight_blocked` literal whose `execution_boundary` is neither in the table nor exempt, or a guarded literal outside the guarded set, or a literal whose boundary is not a string constant
- **THEN** the parity test fails

#### Scenario: The receipt block is written on a verdict with no records

- **WHEN** the tick is graded `probe_failed`
- **THEN** `preflight_blocked_run` is present with zero passes, null span, null `newest_boundary`, null `remedy_verdict` and empty `boundary_passes`

### Requirement: The lock-contended verdict names the lease refusal reason

The receipt's `signals` block SHALL carry `lock_contended_reason` beside `lock_contended_streak` on every tick. Its value SHALL be the `lock.reason` recorded by the newest graded pass when that pass reports the lock-contended status, and null otherwise. The receipt SHALL clip it the same way it clips every other evidence string, and SHALL record no path. An operator can then tell an ordinary contended lease from a lease guard that fails closed on configuration, for example `unsafe_lock_guard_mode` or `retired_lock_guard_mode_key:NHMS_SCHEDULER_LEASE_GUARD_MODE`. Both shapes write the same `lock_contended` status, and their remedies differ. The reason SHALL be informational only. The verdict, its precedence, its runbook anchor, its exit code and the lock-contended streak SHALL stay exactly as before. A missing or non-string reason SHALL be recorded as null and SHALL NOT make the tick probe-failed.

#### Scenario: A config-refused lease is distinguishable from contention

- **WHEN** the configured number of consecutive graded passes report the lock-contended status and the newest of them records `lock.reason` `retired_lock_guard_mode_key:NHMS_SCHEDULER_LEASE_GUARD_MODE`
- **THEN** the probe returns the lock-contended verdict with its unchanged exit code and runbook anchor
- **AND** `signals.lock_contended_reason` carries that reason string

#### Scenario: No contention records a null reason

- **WHEN** the newest graded pass does not report the lock-contended status
- **THEN** `signals.lock_contended_reason` is null and every other receipt field is unchanged

#### Scenario: An absent reason does not degrade the tick

- **WHEN** the lock-contended verdict is returned and the newest lock-contended pass carries no `lock.reason`, or carries one that is not a string
- **THEN** `signals.lock_contended_reason` is null and the verdict is unchanged

### Requirement: An instant ahead of the stall probe's clock SHALL be untrustworthy evidence

The stall probe SHALL treat the scheduler timer's last trigger, and the recorded start time of the newest pass
artifact in the graded window, as untrustworthy evidence when the instant lies more than five minutes after the
probe's own `now`: it SHALL return the probe-failed verdict and exit non-zero, and the healthy verdict SHALL NOT be
reachable on that tick. The check SHALL apply whether or not the scheduler service is running. An instant that is
ahead of `now` by five minutes or less SHALL be graded exactly as an instant in the past is; the comparison is
made on the time difference itself, not on a rounded age. The tolerance SHALL be
a constant of the probe, not a tunable. The receipt SHALL name the instant, the number of minutes it is ahead, and
the tolerance.

An age is graded against an upper bound only, and an instant in the future gives a negative age that no upper bound
can fail on; the probe's clock and the clock or zone behind the instant then disagree, which is the state in which
the age checks can no longer detect a lane that has died.

#### Scenario: A last trigger far ahead of now is not graded healthy

- **WHEN** the scheduler timer is enabled and active, the service's last result is success and it is not running,
  the pass artifacts are healthy, and the timer's last trigger is 238 minutes after `now`
- **THEN** the probe returns the probe-failed verdict and exits non-zero
- **AND** the receipt carries the last trigger, the minutes it is ahead and the five-minute tolerance

#### Scenario: The check is not skipped while a pass is running

- **WHEN** the scheduler service is running and the timer's last trigger is 30 minutes after `now`
- **THEN** the probe returns the probe-failed verdict and exits non-zero
- **AND** the same holds when the service is running and it is the newest pass artifact's start time that is
  more than five minutes after `now`

#### Scenario: A newest pass that starts in the future is not graded healthy

- **WHEN** the units are healthy and the newest pass artifact in the graded window records a start time more than
  five minutes after `now`
- **THEN** the probe returns the probe-failed verdict and exits non-zero

#### Scenario: An instant inside the tolerance is graded as before

- **WHEN** the timer's last trigger, or the newest pass artifact's start time, is ahead of `now` by five minutes or
  less and every other signal is healthy
- **THEN** the probe returns the healthy verdict and exits zero

### Requirement: The two work-stalled verdicts SHALL name the stuck cycles on the probe's error output

When the verdict is `submission_stalled` or `no_progress_circuit_open`, the probe SHALL write, before its verdict line, a bounded summary of the no-progress tracker's open subjects grouped by cycle and reason, so that the alert built from the unit's last journal lines says which cycle is stuck. For `no_progress_circuit_open` the subjects SHALL be exactly the entries that made the verdict; for `submission_stalled` they SHALL be the entries the same suppression rules leave open from one pass on. Each group line SHALL give the cycle, the reason, the number of subjects, the range of their consecutive passes and at most three example subjects. The summary SHALL be at most seven lines, the verdict line SHALL remain the last line the probe writes for its verdict, and no character outside printable ASCII SHALL be copied from a subject id or a reason into a line. When no subject can be named and the frontier pass names cycles, the probe SHALL write one line naming those cycles instead. The verdict, the exit code, the receipt and the error output of every other verdict SHALL NOT change.

#### Scenario: A cycle whose candidates are all blocked is named once

- **WHEN** the tracker holds 132 candidate subjects of one cycle with the reason `blocked:permanent_failure_guard` at or above the circuit threshold and the verdict is `no_progress_circuit_open`
- **THEN** the error output has one line naming that cycle, that reason and `subjects=132` with three example models, followed by the verdict line

#### Scenario: The earliest stuck cycle is listed first

- **WHEN** the open subjects belong to two cycles
- **THEN** the line of the cycle with the earlier cycle time comes first

#### Scenario: The summary stays within its bound

- **WHEN** the open subjects form more than six groups
- **THEN** six group lines are written and one line gives the number of groups and subjects not listed

#### Scenario: A stalled submission names what the tracker holds so far

- **WHEN** the verdict is `submission_stalled` and the tracker holds unsuppressed subjects that are below the circuit threshold
- **THEN** those subjects are summarized before the verdict line

#### Scenario: A suppressed reason stays out of the summary

- **WHEN** a tracker entry's reason is suppressed by configuration and the entry is not on the frontier
- **THEN** no line counts it

#### Scenario: Nothing to name falls back to the frontier

- **WHEN** the verdict is `submission_stalled`, no tracker subject is open and the frontier pass worked on two cycles
- **THEN** one line names those two cycles before the verdict line

#### Scenario: A subject id cannot add a line

- **WHEN** a tracker subject id or reason contains a line break or another character outside printable ASCII
- **THEN** each such character is written as `?` and the number of lines is unchanged

#### Scenario: Other verdicts are untouched

- **WHEN** the verdict is any other one, `ok` included
- **THEN** the error output is the same as without this requirement
