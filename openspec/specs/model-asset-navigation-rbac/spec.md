# model-asset-navigation-rbac Specification

## Purpose
Restrict the model asset page at `/system/model-assets` to the `model_admin` and `sys_admin` roles, and give every
other role a stable denied or hidden state that loads no sensitive model detail. The design term `version_admin` maps
onto those two roles or is documented as unsupported; no untested role is introduced.
## Requirements
### Requirement: Model asset navigation RBAC
The app SHALL expose system/model asset navigation only to accepted admin roles and render stable denied states for others.

#### Scenario: Admin access
WHEN role is model_admin or sys_admin
THEN the user can open `/system/model-assets` and see the model asset shell

#### Scenario: Viewer denied
WHEN role is viewer/operator
THEN the route is denied or hidden without loading sensitive model detail

#### Scenario: Legacy role term
WHEN design references `version_admin`
THEN the implementation maps access to `model_admin`/`sys_admin` or documents the term as unsupported without adding an untested role

