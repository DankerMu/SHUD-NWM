## MODIFIED Requirements

### Requirement: Forcing provenance SHALL be read through aligned witnessed tiers with a visible source

The DB-free candidate-state read SHALL resolve forcing provenance for a (source, cycle, model) through the journal tiers in order: when the journal row is absent it SHALL fall back to the journal direct file, materializing the recovered provenance into the candidate state, and the recovered forcing version identity SHALL be the one the direct file records (the separate forcing-context read that applied the same fallback was removed by #3508, so the candidate-state read is the only consumer of the direct file), with URI values in the candidate-state read subject to the public-read redaction boundary (a redacted URI is the documented placeholder, not a disagreement with the direct file, and downstream decision logic treats it as a withheld — not probeable — reference). Every consumer-visible provenance record SHALL carry a source marker naming the tier that produced it (journal row, journal direct file, or object-store sidecar; absent when no tier yielded a witness), so an operator can distinguish a missing journal row from a missing package. When no witnessed tier yields provenance, the read SHALL report the absence honestly (null provenance, absent source marker) and SHALL NOT fabricate a synthetic provenance record on the recovery path.

#### Scenario: Candidate state applies the direct-file fallback the context read already has

- **WHEN** the journal has no forcing-version row for a cycle but the
  journal direct file for that (source, cycle, model) exists
- **THEN** the candidate state materializes the direct-file provenance
  (marked with the direct-file source), its forcing version identity
  is the one the direct file records, and the package URI in the
  candidate-state read is subject to the public-read redaction
  boundary (a redaction placeholder there is the documented boundary
  value, not a disagreement with the direct file)

#### Scenario: Both journal tiers empty yields honest null

- **WHEN** neither a journal forcing-version row nor a journal direct
  file exists for the (source, cycle, model)
- **THEN** the candidate state carries null forcing provenance with no
  fabricated record, and the decision layer's sidecar tier is the only
  remaining witness source

#### Scenario: Evidence exposes the provenance source tier

- **WHEN** a failure-state decision on the DB-free read path consulted
  the provenance tiers (recovered a witness from one of them, or
  exhausted them)
- **THEN** the decision evidence names the provenance source tier as
  one of journal, direct, object_store_sidecar, or absent, readable by
  an operator triaging a blocked recovery (a decision whose probed
  reference came from another state container without any tier
  consultation carries no tier marker)
