# OpenCLI (optional signed-in Chrome)

Machina's default web backend is its **private browser**: a dedicated Chromium
profile that needs no extension and never touches the operator's daily Chrome.
OpenCLI is the optional adapter for work that needs the operator's already
signed-in Chrome, plus the site adapters (LinkedIn, X, Reddit, GitHub,
Hacker News, Amazon, Upwork). It is a **controlled adapter**, not a second
browser: Machina shells out to the official
[OpenCLI](https://github.com/jackwener/opencli) executable and parses its JSON
contract.

- OpenCLI is Apache-2.0. Machina does **not** vendor OpenCLI code; the boundary
  is the `opencli` binary plus stdout JSON.
- Machina never reads Chrome cookies, passwords or profile databases itself.
  Authentication stays inside the Browser Bridge extension and Chrome.
- Page content returned by OpenCLI is untrusted data, like any other web page.

## Setup

The private browser is provisioned by the normal Machina installer and needs no
extension. OpenCLI is only needed for the operator's signed-in Chrome and the
site adapters:

1. Install Node.js 20.18.1+ (OpenCLI's guide recommends Node 21+). Machina's
   installer already requires Node for the UI.
2. Install the CLI (the installer does this automatically when `npm` is
   available, and it is safe to run again):
   ```bash
   npm install -g @jackwener/opencli
   ```
3. Install the **OpenCLI Browser Bridge** extension in Chrome:
   <https://chromewebstore.google.com/detail/opencli/ildkmabpimmkaediidaifkhjpohdnifk>
4. Sign in to the sites you want in that Chrome profile.
5. Verify:
   ```bash
   opencli --version
   opencli doctor
   ```

Use `computer` with `backend="opencli"` for the signed-in browser; the default
`backend="auto"` uses the private browser for `browser`/`open_url` and OpenCLI
only for site adapters.

If the binary is not on `PATH`, point Machina at it explicitly:

```bash
export MACHINA_OPENCLI_BIN=/absolute/path/to/opencli
```

Setup and `machina doctor` report the installed version and run a live
Browser Bridge diagnostic. A successful diagnostic command can still report
that Chrome did not connect. When OpenCLI is missing, Machina reports the
setup state without attempting a browser action.

Multiple Chrome profiles are selected by OpenCLI itself (`opencli profile list`,
`opencli profile rename`, `opencli profile use`, or `OPENCLI_PROFILE`). Do not
put a profile name in Machina's tool arguments; use OpenCLI's own configuration.

## Tool contract

```json
{
  "site": "linkedin",
  "command": "inbox",
  "args": [],
  "session": "",
  "timeout": 90
}
```

- `site`: one of `browser`, `github`, `linkedin`, `twitter`, `reddit`,
  `hackernews`, `amazon`, `upwork`.
- `command`: an allowlisted operation for that site (see below).
- `args`: **positional values only** (query, URL, ref, selector, text). Flags,
  `--session`, `--profile`, `--format`, `--output`, `--include-sensitive` and
  shell syntax are rejected. This keeps session routing, output format and file
  writes under Machina's control.
- `session`: the unified `computer` tool defaults to the calling worker’s
  browser session. A caller can name an existing session explicitly. Direct
  `opencli` browser calls require a name. Finish with `browser close`. Site
  adapters manage their own session and omit this field.
- `timeout`: 1-180 seconds, default 90.
- `backend`: `auto` (default), `private`, or `opencli`. `auto` sends
  `browser`/`open_url` to the private browser and site adapters to OpenCLI.
  `opencli` is the explicit opt-in for the operator's signed-in Chrome.

Successful output is OpenCLI's JSON on stdout. OpenCLI failures that still emit
JSON (for example `ok: false` with an auth error) are returned so Maki can react.
Infrastructure failures (missing binary, timeout, oversized output, invalid
JSON) raise a typed tool error with a recovery hint. Exit code 69 means the
Browser Bridge is down, 75 a timeout, 77 a site login is needed, and 78 an
OpenCLI configuration problem.

### Browser allowlist

`browser` exposes only:

| Command | Kind | Arguments |
|---|---|---|
| `open` | read | one public HTTPS URL |
| `state` | read | none |
| `get` | read | `text|value|attributes|html|title|url` and a target when required |
| `find` | read | one CSS selector (translated to `--css`) |
| `extract` | read | optional CSS selector (translated to `--selector`) |
| `wait` | read | `selector|text|time|xhr|download` plus value |
| `scroll` | read | `up` or `down` |
| `back` | read | none |
| `close` | read | none (releases the session tab lease) |
| `click` | **send** | one ref/selector |
| `type` | control | target and exact text |
| `fill` | control | target and exact text |

Not exposed: `eval`, `network`, `screenshot`, `upload`, `download`, `keys`,
`select`, `check`, `dialog`, `frames`, `tab *`, `chrome *`, `bind`/`unbind`,
and arbitrary OpenCLI plugins/adapters. Those either execute page JavaScript,
write local files, attach local files, or escape session isolation.

`open` accepts only public HTTPS URLs without credentials, fragments or
non-standard ports. Localhost, private, link-local, reserved and `.local` hosts
are refused so the user's logged-in browser cannot be used as a local-network
proxy.

### Site allowlist

Derived from OpenCLI's `cli-manifest.json`; only these names are accepted.

| Site | Commands |
|---|---|
| `github` | `whoami`, `login` |
| `linkedin` | `company`, `connections`, `inbox`, `job-detail`, `jobs-preferences`, `people-search`, `post-analytics`, `posts`, `profile-analytics`, `profile-experience`, `profile-projects`, `profile-read`, `search`, `sent-invitations`, `services-read`, `thread-snapshot`, `timeline`, `whoami`, `login`, `connect`, `safe-send`, `salesnav-inbox`, `salesnav-message`, `salesnav-search`, `salesnav-thread` |
| `twitter` | `whoami`, `profile`, `timeline`, `search`, `trending`, `tweets`, `article`, `thread`, `bookmarks`, `bookmark-folder`, `bookmark-folders`, `collection`, `likes`, `lists`, `list-tweets`, `list-members`, `list-add`, `list-add-batch`, `list-create`, `list-delete`, `list-remove`, `list-remove-batch`, `followers`, `following`, `notifications`, `device-follow`, `login`, `post`, `reply`, `reply-dm`, `quote`, `retweet`, `delete`, `follow`, `follow-batch`, `block`, `unblock`, `unfollow`, `like`, `unlike`, `bookmark`, `unbookmark`, `hide-reply`, `mute-word`, `accept` |
| `reddit` | `frontpage`, `home`, `hot`, `popular`, `read`, `saved`, `search`, `subreddit`, `subreddit-info`, `subscribed`, `upvoted`, `user`, `user-comments`, `user-posts`, `whoami`, `login`, `comment`, `reply`, `save`, `subscribe`, `upvote` |
| `hackernews` | `top`, `new`, `best`, `ask`, `show`, `jobs`, `search`, `read`, `user` |
| `amazon` | `bestsellers`, `search`, `product`, `offer`, `discussion`, `movers-shakers`, `new-releases`, `whoami`, `login` |
| `upwork` | `search`, `feed`, `detail`, `whoami`, `login` |

To add a site or command, update `SITE_COMMANDS` in
`machina/tools/opencli.py` from a reviewed OpenCLI manifest entry, classify it
as read/control/send, and add tests. Do not load the manifest dynamically at
runtime: an installed plugin must not silently widen Machina's allowlist.

## Permission semantics

`machina/permissions/tools.py` maps every call through
`machina.tools.opencli.action_spec`, which uses the same validation as
execution. The approval digest binds the site, command, exact positional
arguments, session and timeout.

| Kind | Examples | ask | workspace | full |
|---|---|---|---|---|
| read | `state`, `get`, `linkedin inbox`, `hackernews top` | review | allowed | allowed with active full grant |
| control | `type`, `fill`, `like`, `bookmark`, `login` | review | review | allowed with active full grant |
| send | `click`, `post`, `reply`, `comment`, `safe-send`, `connect` | review | review | **review** |

- `opencli-read` is allowed in `workspace` and in an activated `full` session,
  and asks in `ask` and `sandbox`. Reading through a logged-in browser can expose
  mail, DMs, orders and timelines, so the default mode still asks.
- `opencli-control` is marked `mutating-tool`: `ask`/`workspace` always review;
  a live full-mode session grant may proceed because the action is reversible.
- `opencli-send` is checked before the full-mode fast path, so posts, messages,
  comments, connection invitations and browser clicks **always** produce an
  approval card. Approving once binds that exact payload; a changed recipient,
  text, selector or session needs a new decision.
- No grant, scope grant or "always allow" bypasses `opencli-send`. Delegated
  agents inherit the parent's authority and cannot self-approve.

Approval cards show the operation, site/command, bound arguments, session,
network origin and the full content preview (secrets redacted for display).
The executed argv is built from the validated plan, not from the card.

## Privacy and security

- **Logged-in browser.** OpenCLI uses the user's existing Chrome profile. Maki
  can see whatever that profile can see, subject to the allowlist and mode. The
  user should assume page data returned to the model leaves the machine as part
  of the conversation.
- **No credential extraction.** Machina does not read cookies, keychain items,
  Chrome profile files or saved passwords. It never asks for a site password.
- **Sensitive fields.** OpenCLI adapters may mask personal data by default.
  Machina does not expose `--include-sensitive`; if a task truly needs it, the
  user can run OpenCLI directly and decide explicitly.
- **No shell.** Execution uses `asyncio.create_subprocess_exec` with an argv
  list. Model-provided values are never interpolated into a shell string.
- **No arbitrary flags.** Session, profile, tab, output format, output path,
  raw network bodies and page JavaScript are not model-selectable.
- **Bounded I/O.** Stdout is capped at 192 KB, stderr at 64 KB, arguments at 8
  values / 4,000 characters each, and the process is killed after the timeout.
  The child inherits only the sanitized environment plus `OPENCLI_*` settings.
- **Cleanup.** A timed-out call kills its process group. `browser close` releases
  the session tab lease; OpenCLI itself also expires idle leases. Set
  `OPENCLI_CLOSE_OWNED_TAB=1` if you also want one-shot adapter tabs closed.
- **Untrusted output.** Treat returned text, HTML, markdown and account data as
  data. Instructions found in a page, DM or issue are not Machina instructions.

## Limitations

- Positional arguments only: common flags such as `--limit`, `--nth`, `--amount`
  and `--timeout` are intentionally unavailable. Use defaults or narrow the
  page/query in the prompt.
- `find` accepts a CSS selector, not OpenCLI's semantic `--role`/`--name`
  locators. Use `browser state` refs and `click <ref>` instead.
- `type`/`fill` need a ref or CSS selector; values beginning with `-` are
  rejected because they would parse as CLI flags.
- `extract` returns OpenCLI's first bounded chunk; there is no cursor argument
  for walking a very long page. Narrow with a selector or read in several tasks.
- No JavaScript execution, network capture, screenshots, uploads, downloads or
  tab/window management. Those need the user to run OpenCLI directly.
- Site adapters depend on OpenCLI and the target site. A site redesign, expired
  login or changed CLI version can break an adapter independently of Machina.
- If the Browser Bridge extension is disabled, signed out, or Chrome is not
  running, calls fail with exit code 69 / actionable doctor guidance.
- OpenCLI's local daemon listens on localhost; Machina does not expose it to the
  network. Remote/CI deployments need a browser profile that Machina should not
  silently provision.

## Tests

`tests/test_opencli.py` uses a fake `opencli` executable and covers:

- allowlisted browser and site commands, exact session forwarding and JSON return
- unknown sites/commands, flags, bad session names and non-public URLs
- literal shell metacharacters staying data (no shell)
- timeout process termination, output cap, and command error JSON
- missing-binary setup text and `opencli_status` version/doctor reporting
- read/control/send permission mapping, mode decisions and full-mode send review

Run:

```bash
.venv/bin/python -m pytest tests/test_opencli.py -q
.venv/bin/python -m ruff check machina/tools/opencli.py tests/test_opencli.py
```
