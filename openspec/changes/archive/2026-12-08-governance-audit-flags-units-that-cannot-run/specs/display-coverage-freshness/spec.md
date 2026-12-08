## REMOVED Requirements

### Requirement: Every node-27 coverage freshness unit SHALL be registered in the governance liveness inventory

**Reason**: Its second half ("Registration makes that state visible for periodic human reading; it is not an alert", scenario "Registration is visibility, not an alert") is reversed by owner decision (#3593): a registered unit that is not loaded or a registered timer that is not enabled now fails the governance audit.

**Migration**: Replaced by "The coverage freshness units SHALL be registered in the governance unit inventory" below, which keeps the registration and the receipt visibility and points to `node27-governance-unit-inventory` for the finding.

## ADDED Requirements

### Requirement: The coverage freshness units SHALL be registered in the governance unit inventory

The coverage freshness service and timer SHALL appear in the node-27 resource-governance audit's default service inventory, and the audit SHALL collect, for every unit in that inventory, the unit's load state and unit-file state, so that a disabled or masked timer is distinguishable in the governance receipt from one that was never installed, rather than being visible only in the alerting lane's own absence of mail. A registered unit that is not loaded, and a registered timer that is not enabled, SHALL be a critical finding of that audit as `node27-governance-unit-inventory` requires; the lane's documentation SHALL say so and SHALL NOT describe the state as something found only by reading the receipt. The installation documentation for the lane SHALL state that registration as part of its closure, as the sibling frontier-stall lane's documentation does.

#### Scenario: A disabled timer is visible to the governance oracle

- **WHEN** the governance audit collects systemd state over its default service inventory
- **THEN** the receipt carries an entry for both the coverage freshness service and its timer, including each unit's load state and unit-file state, so a timer that was installed and later disabled reads differently there from one that was never installed

#### Scenario: A disabled registered timer fails the audit

- **WHEN** the coverage freshness timer is loaded and disabled
- **THEN** the governance audit records a critical recommendation naming the timer and exits non-zero, and the lane's documentation states that the audit's failure mail reports it
