# maki-notifications

## Requirements
### Requirement: Activity notices follow genuine completion

Maki SHALL offer optional notices for its own completed work and saved personal artifacts.

#### Scenario: A worker finishes during quiet hours

- **WHEN** an enabled notice becomes due during quiet hours
- **THEN** the latest notice is deferred until the quiet window ends
- **AND** it is eligible for delivery once, subject to macOS notification and Focus settings

#### Scenario: Old completion is visible at startup

- **WHEN** the application first sees existing activity after installation
- **THEN** it establishes a baseline without notifying for that history

