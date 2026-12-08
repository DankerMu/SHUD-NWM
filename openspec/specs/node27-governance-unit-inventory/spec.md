# node27-governance-unit-inventory Specification

## Purpose
The node-27 lanes are systemd units installed by hand — user units of the service account and, for canonical retention, system units installed by root; a lane that was never installed, or whose timer was disabled and forgotten, is silent. This capability makes the daily resource-governance audit the place that notices: it keeps one inventory of the user-scope units and one of the system-scope units node-27 is expected to run, accounts for every tracked node-27 unit file as either listed in the inventory of its scope or excluded with a reason, and turns a listed unit that is not loaded or a listed timer that is not enabled into a critical finding that fails the audit and reaches the operator through the audit unit's failure mail. It governs only what the audit can observe, each scope with its own query: a unit whose state could not be read raises nothing, and a stopped but enabled timer is not reported.

## Requirements

### Requirement: The governance audit's unit inventory SHALL account for every tracked node-27 unit file

The node-27 resource-governance audit SHALL keep one inventory of the user-scope units and one of the system-scope units it expects to exist on node-27, and one table of tracked unit files it deliberately does not expect as a loaded unit, each excluded name with a stated reason. Every tracked `nhms-node27-*.service` and `*.timer` file under `infra/systemd/`, in any of its directories, SHALL be accounted for — listed by name in the inventory of its scope, or excluded with a reason — and no name SHALL be both listed and excluded; a template file is excluded with the reason that it is audited through its instances (each of which SHALL be listed) or that it has no standing instance; a system-scope unit file SHALL be listed in the system-scope inventory or excluded with a reason, and SHALL NOT be listed in the user-scope inventory, whose query cannot see it. A test SHALL fail when a unit file is tracked without being accounted for, and when an entry of the inventory is removed. Excluded names SHALL NOT be queried.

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

### Requirement: The governance audit SHALL read system-scope lane units with a system-scope query

The node-27 resource-governance audit SHALL keep a second inventory of the system-scope lane units it expects on node-27 and SHALL read each one's load state and unit-file state with a query addressed to the system manager, never with the user-scope query. It SHALL record them in the receipt beside, not inside, the user-scope unit states, whose shape SHALL NOT change. A listed system-scope unit that is not loaded and a listed system-scope timer that is not enabled SHALL raise the same critical recommendations as a user-scope unit, marked as system scope, with a remedy that names the operator's root step instead of a user-scope command. A system-scope unit whose state could not be observed SHALL NOT raise a recommendation. A tracked system-scope unit file SHALL be in the system-scope inventory or excluded with a reason, and SHALL NOT be in the user-scope inventory.

#### Scenario: A system-scope timer that was never installed fails the audit

- **WHEN** a listed system-scope timer's observed load state is `not-found`
- **THEN** the audit records `SYSTEMD_UNIT_NOT_LOADED` as critical for it, marked as system scope, exits 1, and its error output names the unit and its scope

#### Scenario: A disabled system-scope timer fails the audit

- **WHEN** a listed system-scope timer is loaded and its observed unit-file state is `disabled`
- **THEN** the audit records `SYSTEMD_TIMER_NOT_ENABLED` as critical for it, and the remedy does not name a user-scope command

#### Scenario: The two scopes are queried each in its own way

- **WHEN** the audit collects unit state
- **THEN** every user-scope unit is queried with the user-scope query and every system-scope unit without it, and the receipt's user-scope unit states are what they were before this requirement

#### Scenario: A system manager that cannot be read raises nothing

- **WHEN** the system-scope query fails, times out, is unavailable or reports no load state
- **THEN** the audit raises no unit recommendation for that unit and the receipt carries the failed query

#### Scenario: A healthy host raises nothing in either scope

- **WHEN** every listed unit of both scopes is loaded and every listed timer is enabled
- **THEN** the audit raises no unit recommendation

#### Scenario: A system-scope unit file cannot be listed as a user unit

- **WHEN** a unit file tracked only in the system-scope directory is added to the user-scope inventory, or is in neither the system-scope inventory nor the exclusion table
- **THEN** a test fails
