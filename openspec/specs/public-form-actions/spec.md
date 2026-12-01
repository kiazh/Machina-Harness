# public-form-actions

## Requirements
### Requirement: An authorized static form can be submitted once

Machina SHALL bind a public form submission to its inspected revision, approved values and origin. It SHALL preserve a durable receipt when the effect is dispatched.

#### Scenario: A connector is unavailable and the website offers a static form

- **WHEN** the operator authorizes the plain HTTPS form action and its fields
- **THEN** Machina can submit the inspected form and report the site's confirmation
- **AND** a repeat of the same receipt key cannot send a second request

#### Scenario: The job listing closes after its confirmation was verified

- **WHEN** a worker recovers a matching submitted action with a verified receipt
- **THEN** it can report the previously verified confirmation without opening the old form or sending it again
- **AND** a receipt for an uncertain submission still calls for a check with the service

#### Scenario: The form changes or points to another origin

- **WHEN** the page changes the reviewed form or attempts to move the submission to another origin
- **THEN** Machina rejects the action before sending any form data

