## ADDED Requirements

### Requirement: Run an approved native desktop sequence

Machina SHALL execute an exact sequence for one installed application through the local notch. The notch SHALL check the active approval and worker before each action, stop when the scope changes, and report the number of steps dispatched.

#### Scenario: Search from the Chrome address bar

- **WHEN** the operator reviews an exact sequence that opens Chrome, opens a fresh tab, enters a query, and presses Return
- **THEN** the local notch dispatches those inputs in order and reports the result to the worker

#### Scenario: Open a specific address in the requested browser

- **WHEN** the operator approves an exact HTTP or HTTPS address in a named desktop app
- **THEN** the notch opens that address directly in the app, with no keyboard injection
- **AND** any later step still requires live authorization

#### Scenario: The operator approves reading the result

- **WHEN** the sequence ends with a reviewed read step and the target app is still in front
- **THEN** the notch captures only the target window, transcribes it on-device, and gives the worker one bounded, redacted observation
- **AND** canceling the worker prevents any remaining steps and discards unread observation text

#### Scenario: A later turn arrives without a new capture

- **WHEN** Maki or its worker receives a later turn without an attached screenshot
- **THEN** the turn uses its current inputs without reattaching an earlier desktop image
