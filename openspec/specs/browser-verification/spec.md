# browser-verification

## Requirements
### Requirement: Browser verification is ready after full Setup

Full Setup SHALL provide the existing Harness browser verifier and verify that it can render a loopback fixture before reporting success.

#### Scenario: A supported browser is available

- **WHEN** Chrome, Edge or Chromium can already run the loopback verifier
- **THEN** Setup uses the existing browser and verifies the fixture

#### Scenario: The default browser search cannot launch a verifier

- **WHEN** full Setup finds no usable browser without an explicit channel override
- **THEN** Setup installs Playwright Chromium and repeats the smoke check
- **AND** Setup reports a failure if the verifier still cannot run

