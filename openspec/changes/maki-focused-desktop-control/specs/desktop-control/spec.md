## ADDED Requirements

### Requirement: Press a reviewed focused control once

A direct Maki worker SHALL request approval for the exact app and named focused control. Machina Notch SHALL use native Accessibility permission and report the result to the worker. The bridge SHALL decline expired or superseded requests and SHALL prevent duplicate claims.

#### Scenario: The reviewed app and control are focused

- **WHEN** the operator approves a press and the requested named control is focused in the requested foreground app
- **THEN** Machina Notch can claim one action and report whether macOS accepted the press

#### Scenario: The action loses authority

- **WHEN** the worker turn ends, the profile is paused, or its action is cancelled before the native client claims it
- **THEN** the native client cannot claim the action
