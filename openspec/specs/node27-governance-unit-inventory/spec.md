# node27-governance-unit-inventory Specification

## Purpose
The node-27 lanes are systemd user units installed by hand; a lane that was never installed, or whose timer was disabled and forgotten, is silent. This capability makes the daily resource-governance audit the place that notices: it keeps one inventory of the user-scope units node-27 is expected to run, accounts for every tracked node-27 unit file as either listed or excluded with a reason, and turns a listed unit that is not loaded or a listed timer that is not enabled into a critical finding that fails the audit and reaches the operator through the audit unit's failure mail. It governs only what the audit can observe with a user-scope query: a unit whose state could not be read raises nothing, a stopped but enabled timer is not reported, and system-scope units are outside it.

## Requirements

### Requirement: The governance audit's unit inventory SHALL account for every tracked node-27 unit file

The node-27 resource-governance audit SHALL keep one inventory of the units it expects to exist on node-27 and one table of tracked unit files it deliberately does not expect as a loaded unit, each excluded name with a stated reason. Every tracked `nhms-node27-*.service` and `*.timer` file under `infra/systemd/`, in any of its directories, SHALL be accounted for — listed by name, or excluded with a reason — and no name SHALL be both listed and excluded; a template file is excluded with the reason that it is audited through its instances, and each of its instances SHALL be listed; a system-scope unit file SHALL be excluded, not listed, because the audit's user-scope query cannot see it. A test SHALL fail when a unit file is tracked without being accounted for, and when an entry of the inventory is removed. Excluded names SHALL NOT be queried.

#### Scenario: A new lane's unit file must be registered

- **WHEN** a `nhms-node27-*.timer` or `*.service` file is tracked under `infra/systemd/` and is in neither the inventory nor the exclusion table
- **THEN** the inventory test fails and names the file

#### Scenario: An exclusion carries its reason

- **WHEN** a tracked unit file is excluded
- **THEN** the table states why, and the audit issues no systemd query for that name

### Requirement: A listed unit that cannot run SHALL be a critical finding of the governance audit

For every unit in the inventory whose state the audit observed, the audit SHALL raise a critical recommendation `SYSTEMD_UNIT_NOT_LOADED` when the unit's load state is anything other than `loaded`, and a critical recommendation `SYSTEMD_TIMER_NOT_ENABLED` when the unit is a timer that is loaded and whose unit-file state is anything other than `enabled`. Each recommendation SHALL carry the unit name, its load state and its unit-file state, SHALL make the audit exit non-zero like any critical recommendation, and SHALL put one line naming the unit and both states on the audit's error output, so that the failure mail names the unit. A service SHALL NOT be judged on its unit-file state. A unit whose state the audit could not observe SHALL NOT raise either recommendation: the query did not succeed, it reported no load state, or — for a loaded timer — it reported no unit-file state at all. A unit-file state reported as empty is observed and is not `enabled`.

#### Scenario: A lane that was never installed fails the audit

- **WHEN** a listed unit's observed load state is `not-found`
- **THEN** the audit records `SYSTEMD_UNIT_NOT_LOADED` as critical with that unit's name, exits 1, and its error output names the unit

#### Scenario: A masked unit fails the audit

- **WHEN** a listed unit's observed load state is `masked`
- **THEN** the audit records `SYSTEMD_UNIT_NOT_LOADED` as critical

#### Scenario: A disabled timer fails the audit

- **WHEN** a listed timer is loaded and its observed unit-file state is `disabled`
- **THEN** the audit records `SYSTEMD_TIMER_NOT_ENABLED` as critical and exits 1

#### Scenario: A static service is normal

- **WHEN** a listed service is loaded and its unit-file state is `static`
- **THEN** no unit recommendation is raised for it

#### Scenario: A healthy host raises nothing

- **WHEN** every listed unit is loaded and every listed timer is enabled
- **THEN** the audit raises no unit recommendation and its exit code is what it would be without the systemd observation

#### Scenario: Could not look is not missing

- **WHEN** the state query for a unit failed, timed out, was unavailable, or reported no load state, or the unit is a loaded timer and the query reported no unit-file state
- **THEN** the audit raises no unit recommendation for that unit

#### Scenario: A loaded timer with an empty unit-file state fails the audit

- **WHEN** a listed timer is loaded and the query reported its unit-file state as an empty value
- **THEN** the audit records `SYSTEMD_TIMER_NOT_ENABLED` as critical

#### Scenario: A removed inventory entry is caught

- **WHEN** any entry is removed from the inventory, an instance of the download template included
- **THEN** a test fails
