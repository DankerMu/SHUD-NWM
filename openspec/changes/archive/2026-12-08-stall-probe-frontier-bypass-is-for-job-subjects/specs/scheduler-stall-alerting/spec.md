## MODIFIED Requirements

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
