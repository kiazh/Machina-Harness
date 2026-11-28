## ADDED Requirements

### Requirement: Run an approved native desktop sequence

Machina SHALL execute an exact sequence for one installed application through the local notch. The notch SHALL check the active approval and worker before each action, stop when the scope changes, and report the number of steps dispatched.

#### Scenario: Search from the Chrome address bar

- **WHEN** the operator reviews an exact sequence that opens Chrome, opens a fresh tab, enters a query, and presses Return
- **THEN** the local notch dispatches those inputs in order and reports the result to the worker
