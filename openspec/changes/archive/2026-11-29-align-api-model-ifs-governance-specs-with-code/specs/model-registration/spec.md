## MODIFIED Requirements

### Requirement: Model activation and deactivation

A model instance uses `active_flag` (BOOLEAN) to indicate whether it is eligible for forecast runs. Only model instances with `active_flag = true` SHALL be eligible for forecast runs. The `PUT /api/v1/models/{model_id}/active` endpoint MUST accept a JSON body `{"active": true}` or `{"active": false}` to set the `active_flag` accordingly.

#### Scenario: Activate a model instance

- **WHEN** a client sends `PUT /api/v1/models/{model_id}/active` with body `{"active": true}` for a model instance with `active_flag = false`
- **THEN** the `active_flag` column in `core.model_instance` MUST be updated to `true`
- **THEN** the response MUST return HTTP 200 with the updated model instance

#### Scenario: Deactivate an active model instance

- **WHEN** a client sends `PUT /api/v1/models/{model_id}/active` with body `{"active": false}` for a model instance with `active_flag = true`
- **THEN** the `active_flag` column MUST be updated to `false`
- **THEN** the response MUST return HTTP 200

#### Scenario: Reject activation of already active model

- **WHEN** a client sends `PUT /api/v1/models/{model_id}/active` with body `{"active": true}` for a model instance with `active_flag = true` whose activation preflight reports no blocker
- **THEN** the system MUST return HTTP 200 with `data.status` = `already_current`
- **THEN** the `active_flag` column MUST remain `true`

#### Scenario: Reject forecast run with inactive model

- **WHEN** a forecast run is submitted referencing a `model_id` whose `active_flag = false`
- **THEN** the system MUST reject the run with HTTP 422 and a message indicating the model is not active
