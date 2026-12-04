## ADDED Requirements

### Requirement: Source-segment discovery SHALL deduplicate the spellings of a per-source directory by filesystem identity

A cycle read is scoped to one source and resolves that source's directory segment to a primary alias list: the requested spelling and its lower-case and upper-case forms. Source-segment discovery SHALL collapse two spellings in that list into one only when some surface (`latest`, `journal`, `pipeline-events` or the by-cycle job surface) proves, by `(st_dev, st_ino)` under a no-follow stat, that they name one directory. On a case-insensitive filesystem this guarantees every per-source directory is enumerated once per cycle read, so record and file budgets are not silently doubled; on a case-sensitive filesystem no surface can prove identity, so both spellings are kept and both directories are read. A symlinked alias keeps its own inode under the no-follow stat and SHALL therefore stay in the list, where the read path's containment discipline fails it closed.

The primary alias list is the only source of segment spellings for a cycle read: a cycle read SHALL take its segment spellings only from the primary alias list of the source it is scoped to, and accepts no caller-supplied spelling.

#### Scenario: Mixed spellings across surfaces read one directory once

- **WHEN** on a case-insensitive filesystem the source's directory is spelled `latest/IFS` on one surface and `journal/ifs` on another
- **THEN** a public read for that source and cycle opens no `(st_dev, st_ino)` under two spellings, so every record is read exactly once

#### Scenario: Two real directories on a case-sensitive filesystem are both read

- **WHEN** `journal/gfs` and `journal/GFS` are distinct real directories each holding records
- **THEN** the read enumerates both and returns rows from both

#### Scenario: A symlinked alias is kept and fails closed

- **WHEN** one spelling of the segment is a symlink to a directory elsewhere
- **THEN** it is not collapsed into the real directory's entry, and the read through it fails closed under the containment discipline

## MODIFIED Requirements

### Requirement: Per-cycle journal event logs SHALL rotate into bounded segments and journal capacity faults SHALL NOT fail-close unrelated scheduler work

When appending a record (or record batch) to a per-cycle journal event log would exceed the configured per-file byte limit, the journal SHALL roll the write over to a new continuation segment of the same cycle instead of failing, keeping every segment within the limit; readers SHALL replay all segments of a cycle in segment order with a globally monotonic replay order equivalent to a single concatenated log. A record or batch that exceeds the byte limit by itself SHALL still fail exactly as before. During restart reconciliation, a journal capacity or integrity error raised while resolving one reserved-unbound row SHALL quarantine that row with recorded evidence (reason and offending file) and SHALL NOT abort resolution of the remaining rows or the scheduler pass.

#### Scenario: Append near the byte limit rolls over to a continuation segment

- **WHEN** a cycle's newest journal segment cannot fit the next event
  line within the per-file byte limit
- **THEN** the line is written to a new continuation segment of the same
  cycle, both segments remain within the limit, and a subsequent replay
  of the cycle yields the same rows and ordering as if all lines lived
  in one file

#### Scenario: Single-segment cycles read byte-identically to today

- **WHEN** a cycle's event log never overflowed
- **THEN** reads, replay order, and computed event ids are identical to
  the pre-rotation behavior

#### Scenario: Oversized single record still fails closed

- **WHEN** one record (or one batch) alone exceeds the per-file byte
  limit
- **THEN** the append fails with the existing byte-limit error and no
  partial content is written

#### Scenario: Reconcile quarantines a poisoned cycle instead of aborting the pass

- **WHEN** restart reconciliation hits a journal error while resolving
  one reserved-unbound row
- **THEN** that row is recorded as quarantined in the reconcile evidence
  with the error reason and offending file, the remaining reserved rows
  are still resolved, and the scheduler pass proceeds past restart
  reconcile

#### Scenario: Journal error evidence names the offending file

- **WHEN** a journal byte-limit or integrity error surfaces in
  restart-reconcile evidence
- **THEN** the evidence message includes the redacted offending file
  reference, not only the bare reason string

#### Scenario: Existing enumeration readers tolerate continuation segments

- **WHEN** a cycle has continuation segments and a journal-wide
  enumeration reader (pipeline-job queries by cycle/run/slurm-id,
  rollback-scope iteration, reconcile-inventory backfill) walks the
  journal surface
- **THEN** continuation segments resolve to their base cycle — no
  invalid-cycle-time error and no silently skipped segment records —
  replay and inventory backfill arbitrate records in segment order
  (never lexicographic path order), genuinely unparseable file names
  keep today's behavior, and an orphan (gapped) segment WITHIN the
  bounded probe window (indices up to the segment cap) fails closed
  with the same answer from every reader; an orphan BEYOND the probe
  window — unreachable by the writer, producible only by external
  corruption — still fails closed in the enumeration walkers and
  inventory backfill, while the cycle-level exact-path reader cannot
  observe it (no-globbing hot-path constraint), an asymmetry that is
  pinned by test and documented where operators diagnose it

#### Scenario: Latest-view precedence survives segmented replay order

- **WHEN** a latest-view row and a continuation-segment journal record
  tie on the same sequence
- **THEN** the latest view still wins, exactly as it does for
  single-segment cycles

#### Scenario: Segments per cycle are bounded

- **WHEN** a cycle has reached the configured maximum number of
  segments and another rollover would be required
- **THEN** the append fails closed with a distinct
  segment-limit-exceeded reason naming the cycle file, bounding a
  cycle's total journal capacity and keeping segment exhaustion
  distinguishable from an oversized single record

## REMOVED Requirements

### Requirement: Source-segment discovery SHALL deduplicate per-source directories by filesystem identity on every path that offers more than one spelling

**Reason**: Two of the three paths it named are deleted (#3518): no production caller passed a segment override list, and the cross-surface source discovery lost its last production caller when the all-sources stage-status read was removed (#3508). The surviving rule is restated for the primary alias list alone.

**Migration**: See "Source-segment discovery SHALL deduplicate the spellings of a per-source directory by filesystem identity". No caller migrates: cycle reads were already source-scoped.
