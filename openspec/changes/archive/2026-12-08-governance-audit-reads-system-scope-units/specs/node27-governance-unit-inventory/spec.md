## ADDED Requirements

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

## MODIFIED Requirements

### Requirement: The governance audit's unit inventory SHALL account for every tracked node-27 unit file

The node-27 resource-governance audit SHALL keep one inventory of the user-scope units and one of the system-scope units it expects to exist on node-27, and one table of tracked unit files it deliberately does not expect as a loaded unit, each excluded name with a stated reason. Every tracked `nhms-node27-*.service` and `*.timer` file under `infra/systemd/`, in any of its directories, SHALL be accounted for — listed by name in the inventory of its scope, or excluded with a reason — and no name SHALL be both listed and excluded; a template file is excluded with the reason that it is audited through its instances (each of which SHALL be listed) or that it has no standing instance; a system-scope unit file SHALL be listed in the system-scope inventory or excluded with a reason, and SHALL NOT be listed in the user-scope inventory, whose query cannot see it. A test SHALL fail when a unit file is tracked without being accounted for, and when an entry of the inventory is removed. Excluded names SHALL NOT be queried.

#### Scenario: A new lane's unit file must be registered

- **WHEN** a `nhms-node27-*.timer` or `*.service` file is tracked under `infra/systemd/` and is in neither the inventory nor the exclusion table
- **THEN** the inventory test fails and names the file

#### Scenario: An exclusion carries its reason

- **WHEN** a tracked unit file is excluded
- **THEN** the table states why, and the audit issues no systemd query for that name
