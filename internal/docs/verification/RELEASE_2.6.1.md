# Machina 2.6.1

Patch release for the default workspace layout.

## Change

- A new workspace now opens **chat-only** instead of split. The empty editor no
  longer takes half the screen before a file is opened.
- Opening a file still reveals the split editor automatically.
- `/workspace chat`, `/workspace split`, and `/workspace editor` remain
  explicit switches. Alt+1/2/3 and the Settings layout controls are unchanged.
- Invalid or missing persisted layout intent now falls back to chat-only.
  Existing saved workspace preferences are preserved; this only changes the
  default for new or unreadable state.

## Upgrade

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions. Workspaces that already saved a split/editor preference keep it.
To force chat-only in an existing workspace:

```text
/workspace chat
```

## Install

```bash
npm install -g machina-harness
machina
```

The launcher has no lifecycle script; the first `machina` launch runs guided
Setup.
