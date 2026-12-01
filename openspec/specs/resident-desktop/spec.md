# resident-desktop

## Requirements
### Requirement: Setup provisions the native Mac companion

Machina Setup SHALL install and launch the native companion on supported Macs unless the operator explicitly chooses a headless installation.

#### Scenario: The native tools are missing

- **WHEN** Setup needs to build Maki and Apple developer tools are unavailable
- **THEN** Setup presents Apple's installation consent and waits for the tools to become available
- **AND** it proceeds with the same Setup invocation after installation

#### Scenario: Maki is installed and the gateway can be reached

- **WHEN** Setup finds a valid existing app for the current installation
- **THEN** it retains that bundle and its signing identity
- **AND** it verifies the app process and the authenticated resident endpoint before reporting readiness

