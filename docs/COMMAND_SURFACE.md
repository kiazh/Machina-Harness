# Slash-command surface

This is the audited catalog of every TUI slash command. The live source of
truth is `ui/src/features/index.ts`; `/help` renders this registry and
`/help <command>` renders one command's usage, aliases, description, and
options.

## Contract

- **One parser.** `parseCommand` accepts `/name args`, is case-insensitive for
  the name, preserves argument case, and returns `undefined` for `//…` and
  bare `/`.
- **One lookup.** `findCommand` resolves canonical names and aliases from a
  single `COMMAND_ALIASES` map. The in-flight turn guard canonicalizes the
  same way, so `/compress` takes exactly the `/compact` path.
- **One detail view.** Every command with an argument vocabulary gets
  `/command help`, `/command ?`, or `/command --help` for free. Free-text
  commands keep `help` as data (for example, `/rename help` renames the chat
  to "help").
- **Typo recovery.** Unknown commands, and unknown subcommands in commands
  that use the shared `rejectChoice` helper, suggest the closest valid name.
- **Bare commands act.** They open the picker, run the report, or prompt for
  the missing field. They do not print a manual unless there is nothing safe
  to do.
- **Compact help.** `/help` lists names by category only; descriptions and
  options are on demand. Autocomplete carries the one-line descriptions.

## Measured surface

| Metric | Before | After | Change |
|---|---:|---:|---:|
| `/help` output | 1,163 tokens / 4,461 chars | **173 tokens / 596 chars** | **−85.1% tokens** |
| Commands | 57 | 61 | no dead registry entries |
| Aliases | 1 (`quit`) | 8 (`quit`, `q`, `cls`, `h`, `?`, `config`, `model`, `compress`) | real dispatch + help |
| Commands with argument completion | 25 | 32 | `/help`, `/activity`, `/rsi`, `/profile`, `/usage`, `/fleet`, `/agent` |
| Commands with `/command help` | 0 | 32 | same metadata as autocomplete |
| Parse cost | — | 0.150 µs/op | — |
| Lookup cost | — | 0.843 µs/op | linear over 61 is below noise |
| Help index render | — | 11.5 µs/op | 0.06% of a 20 ms frame |
| Help detail render | — | 5.5 µs/op (models: 39 tokens; plan: 116; jobs: 132) | — |

The `/help` saving is terminal/UI text, not billed model input: slash commands
are UI actions and are not injected into the provider prompt. The first-request
token result (4,226 → 2,101) is separate and unchanged by this catalog.

## Every command

All commands below are canonical; aliases are listed in their row. Usage shows
only the first-level vocabulary; `/help <command>` lists the complete option
set with descriptions.

### Chat (5)

| Command | Usage | Bare behavior / notes |
|---|---|---|
| `/activity` | `[list]` | Opens the live status tab; `list` inspects actions |
| `/changes` | — | Opens the per-prompt Changes screen |
| `/clear` | — | Clears the terminal and starts a new chat (alias `cls`) |
| `/exit` | — | Quits (aliases `quit`, `q`) |
| `/help` | `[command]` | Category index; `help <command>` shows usage, aliases, options (aliases `h`, `?`) |

### Sessions (10)

| Command | Usage | Bare behavior / notes |
|---|---|---|
| `/sessions` | `[words] [--all]` | Words search titles; empty opens the resume picker; `--all` includes workers |
| `/new` | `[title]` | Starts a blank session with an optional title |
| `/resume` | `[id]` | Opens a session by id/prefix; empty opens the picker |
| `/search` | `<words> [--all]` | Prompts for words, then opens a matching session |
| `/recall` | `<words>` | Prompts for words, then opens an anchored transcript window |
| `/rename` | `<title>` | Prompts for a title, then renames this session |
| `/goal` | `[goal]` | Shows the goal; text sets it |
| `/fork` | `[title]` | Copies this session and continues in the copy |
| `/delete` | `[id] [--all]` | Multi-picker plus one confirmation; `--all` includes workers |
| `/export` | `[file.md]` | Writes this conversation and its subagents as Markdown |

### Context (3)

| Command | Usage | Bare behavior / notes |
|---|---|---|
| `/context` | `[count\|cleanup]` | Shows retained chunks (default 15, count 1–100); `cleanup` prunes cold context/archive rows |
| `/compact` | — | Summarizes older context (alias `compress`) |
| `/artifacts` | `[tool-id]` | Opens the artifact menu; an id opens one artifact |

### Learning (7)

| Command | Usage | Bare behavior / notes |
|---|---|---|
| `/memory` | `[action]` | Opens the interactive menu (Memories, Learned notes, Pending) with live edit/add/forget; list/search/add/edit/forget/share/pending/approve/reject/stats/cleanup remain scriptable |
| `/growth` | `[action]` | Shows learned notes and
RSI evidence; teach, feedback, forget, rollback |
| `/rsi` | `[versions]` | Opens RSI review; `versions` opens rollback |
| `/skills` | `[action]` | Opens the searchable skills directory; list/search/show/learn/curator |
| `/agent` | `[setup|status|open|inbox|memory|grants|autonomy|kill]` | Maki resident companion: status, open, inbox, memory, grants, goals, autonomy, kill |
| `/agents` | `[action]` | Lists agents; show/delete pick an agent when no name is given |
| `/delegate` | `[agent] [task]` | Agent picker, then a task prompt; never guesses either |

### Models (7)

| Command | Usage | Bare behavior / notes |
|---|---|---|
| `/models` | `[query|catalog]` | Opens the model picker (alias `model`) |
| `/provider` | `[provider name]` | Opens the provider editor; list/add/remove remain available |
| `/effort` | `[tier]` | Shows effort; a tier sets it |
| `/route` | `<prompt>` | Prompts for a prompt, then explains the route without a model call |
| `/mode` | `[single|multi|auto|status]` | Opens the routing picker; status reports |
| `/login` | `[provider] [action]` | Opens the sign-in menu; provider/action flows straight through |
| `/keys` | `[list|set|clear]` | Opens the key editor; list/set/clear are scriptable |

### Controls (13)

| Command | Usage | Bare behavior / notes |
|---|---|---|
| `/reload` | — | Reloads config/.env, skills, provider caches, MCP connections, and plugin hooks in place |
| `/restart` | `[reason]` | Stops and replaces the Python gateway, keeps the terminal UI open, and reconnects to the current session with draft/queued input preserved |
| `/permission` | `[mode|rules]` | Shows the current permission mode; rules lists policy |
| `/approvals` | `[list|allow|deny]` | Lists pending approvals; allow/deny pick one when no id is given |
| `/grants` | `[revoke]` | Shows grants; revoke clears reusable grants |
| `/settings` | `[list|key value]` | Opens settings; list dumps keys; key/value reads or writes one |
| `/persona` | `[description|--clear]` | Opens the persona menu; text sets it |
| `/profile` | `[list|use <id>|key value]` | Opens the profile menu; list/use/assignment are direct |
| `/status` | — | Database, counts, model, and configuration health |
| `/usage` | `[session|details]` | Opens the usage dashboard; session/details print the breakdown |
| `/theme` | `[skin]` | Live preview picker; a skin previews directly |
| `/music` | `[action]` | Opens the playback menu; actions go straight through |
| `/fleet` | `[status|help]` | Opens Activity › Fleet as live cards (name, doing, permissions, steer; Enter opens details/actions for harnesses, ACP sessions, worktrees/ships, triggers, team); hosts without the panel print a live summary |

### Workspace (7)

| Command | Usage | Bare behavior / notes |
|---|---|---|
| `/workspace` | `[action]` | Shows workspace status; split/chat/editor/ratio/side/open/close |
| `/editor` | `[action]` | Bare toggles the editor layout; maximize/restore/complete/close |
| `/explorer` | `[action]` | Bare toggles the explorer; open/close are direct |
| `/lsp` | `[action] [profile]` | Shows per-profile language-server state; start/stop/restart |
| `/problems` | — | Opens the Problems pane |
| `/find` | — | Opens Quick Open (Ctrl+P) |
| `/attach` | — | Attaches the editor selection to the next message |

### Automation (4)

| Command | Usage | Bare behavior / notes |
|---|---|---|
| `/jobs` | `[action]` | Lists jobs; on/off/delete pick a job when no id is given |
| `/plan` | `[action]` | Shows this chat’s plan, or starts a guided interview; list/show/approve/start/done/archive |
| `/init` | — | Writes AGENTS.md through the non-overwriting host path |
| `/review` | `[focus]` | Submits a review turn, optionally focused |

### Integrations (5)

| Command | Usage | Bare behavior / notes |
|---|---|---|
| `/mcp` | `[url|add|list|status]` | Opens the provider/tool picker; add/list/status are direct |
| `/plugins` | `[list]` | Lists installed plugin manifests and capabilities |
| `/interop` | `[status|enable|disable]` | Shows cached harness state; enable/disable edit platform config with confirmation |
| `/harnesses` | `[harness]` | Opens Activity › Fleet live cards (per-harness state, running jobs, streamed ACP sessions, plus fleet control-plane work); Enter opens detail/actions and a key focuses one. Hosts without pages fall back to the action picker |
| `/host` | `[status|setup|...]` | Opens the remote-host menu; status/setup/start/stop/restart are direct |

## Deliberate limits

- `/help` is an index, not a manual. Repeating every description made the
  common call 6.7× larger and pushed the useful names off the first screen.
- Commands that need a free-text value prompt instead of failing, but they do
  not invent a value: Escape cancels, and blank input is rejected.
- Unknown subcommands are errors with a suggestion and a usage line. They are
  not silently reinterpreted as free text, except in `/plan`, where any
  non-subcommand text is a legitimate revision request. A single-word typo
  there gets a suggestion first.
- `/init` uses the host's non-overwriting write path; an existing `AGENTS.md`
  is never replaced by this command.
- `/skills learn` refuses a GitHub repository link. Installing a repo needs the
  agent's digest-bound `repo_stage` → `repo_activate` review; a single skill
  file or page URL still uses `/skills learn`.
