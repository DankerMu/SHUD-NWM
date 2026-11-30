## MODIFIED Requirements

### Requirement: Model activation and deactivation

A model instance uses `active_flag` (BOOLEAN) to indicate whether it is eligible for forecast runs. Only model instances with `active_flag = true` SHALL be eligible for forecast runs. The `PUT /api/v1/models/{model_id}/active` endpoint MUST accept a JSON body `{"active": true}` or `{"active": false}` `{"active": true}` activates the model when the lifecycle preflight reports no blocker. `{"active": false}` on an active model does not deactivate it: an active model is by construction the current active model of its scope, so the preflight always reports `MISSING_ACTIVE_RISK`, and the request is answered with that blocker and changes nothing. Deactivation goes through the lifecycle endpoint with an override.

#### Scenario: Activate a model instance

- **WHEN** a client sends `PUT /api/v1/models/{model_id}/active` with body `{"active": true}` for a model instance with `active_flag = false` whose activation preflight reports no blocker
- **THEN** the `active_flag` column in `core.model_instance` MUST be updated to `true`
- **THEN** the response MUST return HTTP 200 with the updated model instance

#### Scenario: Deactivate an active model instance

- **WHEN** a client sends `PUT /api/v1/models/{model_id}/active` with body `{"active": false}` for a model instance with `active_flag = true`
- **THEN** the response MUST return HTTP 200 with `data.status` = `blocked`, `data.operation` = `deactivate` and the preflight blocker `MISSING_ACTIVE_RISK`
- **THEN** the `active_flag` column MUST remain `true`
- **THEN** leaving a scope without an active model takes `POST /api/v1/models/{model_id}/lifecycle` with operation `deactivate`, `override_missing_active: true` and a non-empty `reason`, sent by a `sys_admin`; without the reason the preflight reports `OVERRIDE_REASON_REQUIRED`, and for a `model_admin` it reports `OVERRIDE_REQUIRES_SYS_ADMIN`

#### Scenario: Activation of an already active model is idempotent

- **WHEN** a client sends `PUT /api/v1/models/{model_id}/active` with body `{"active": true}` for a model instance with `active_flag = true` whose activation preflight reports no blocker
- **THEN** the system MUST return HTTP 200 with `data.status` = `already_current`
- **THEN** the `active_flag` column MUST remain `true`

#### Scenario: Reject forecast run with inactive model

- **WHEN** a forecast run is submitted referencing a `model_id` whose `active_flag = false`
- **THEN** the system MUST reject the run with HTTP 422 and a message indicating the model is not active
