# maki-companion

## Requirements
### Requirement: Guided companion setup
The first bare /agent command SHALL offer profile setup. It SHALL save
operator-confirmed details to Maki's memory and offer the existing connectors
menu.

#### Scenario: First use
- **WHEN** the operator enters /agent with no saved operator name
- **THEN** Maki asks for a name and an optional contact email before saving

### Requirement: Distinct companion conversation
Maki SHALL treat a greeting as a short conversation and SHALL use current
screen contents only when the operator requests or attaches a screen capture.

#### Scenario: Greeting after a screen task
- **WHEN** the operator sends an ordinary greeting after a screen task
- **THEN** the greeting prompt omits prior screen details and asks for a short reply

### Requirement: Text replies with optional dictation
The native companion SHALL use Command–Backtick for dictation and render
Maki's replies as text.

#### Scenario: Push-to-talk while another app is active
- **WHEN** the operator holds Command–Backtick in another app
- **THEN** Maki records dictation and sends the resulting text on release
- **AND** the frontmost app retains keyboard focus

