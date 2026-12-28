# Machina 2.10.26

Handle real on-screen prompts, make desktop delegation first-try reliable, and
prove it with a black-box real-world benchmark suite.

## What changed

- **Native prompt handling:** `computer action="prompt"` inspects open
  alert/sheet/popover/menu surfaces (or a dialog window), lists buttons and
  text when `text` is omitted, clicks a named choice, and verifies whether the
  prompt is dismissed. Works across foreground apps without needing an app name.
- **Browser cookie/consent prompt handling:** private-browser
  `browser command="prompt"` accepts `reject`, `accept`, `close`, or a label,
  matches only real short consent action labels (so headlines containing
  "allow" are never clicked), returns `clicked`/`matched`/`dismissed`, and caps
  element lookups at 12 s. `browser get text` without a selector now returns
  the page body text.
- **First-try reliability:** desktop assignments always get fresh worker
  context (no cross-task reuse); coordinator guards catch progress promises
  ("Calculator's working out…", "Xbox is loading…") and live-state answers
  given from memory without a worker; `computer run` accepts up to 16 steps so
  full Calculator expressions fit one batch; `read` includes selected
  buttons/checkboxes/radios and caps very large table cell lists; `launch`
  accepts `bundle`, `focus` supports app-only focus, and `click` falls back to
  semantic AX when a background alert cannot become main.
- **Speed:** provider rate-limit default raised from 10 to 120 calls/min
  (`~/.machina/config.yaml` updated locally) so workflow steps no longer wait
  ~5–6 s for a token after the first burst. `computer prompt`/browser prompt
  return a final dismissed receipt to avoid redundant verification rounds;
  worker guidance tells the model to stop after a prompt or page-open receipt.
- **Black-box benchmark runner:** `maki/bench/blackbox.py` (54 tasks)
  submits plain-language prompts through the resident RPC and verifies with
  external evidence only: Calculator display, real `osascript` dialog return
  values, System Settings appearance, Finder window status, visible app
  windows, page-title facts, and browser prompt receipts plus cookie-store
  deltas. Reports are written to `~/.machina/maki-bench/`.

## Live measurements (Mac test machine, 2026-12-27)

| Suite / task | Result |
| --- | --- |
| Full black-box real-world suite (54 tasks: 21 Calculator, 5 native dialogs, Settings, Finder, Discord, 7 public web reads, 4 cookie banners, 14 app launches) | **54/54 passed**, **49/54 clean first try**, median **19.1 s** |
| Category medians (suite 2) | Browser read **8.95 s** (1 tool call), cookie **15.0 s** (2 calls), Calculator **19.2 s** (6 calls), app launch **22.4 s** (3 calls) |
| Targeted check after prompt-dismissal receipt | Calculator `47×19+126` **20.2 s**, 5 calls, 0 errors; Xbox cookie reject **12.1 s**, 2 calls; Activity Monitor launch **13.9 s**, 2 calls, 0 errors |
| Pre-fix outlier | Calculator `47×19+126` **60.8 s**, 27 calls, 3 errors → **20.6 s**, 7 calls (suite 2) |

## Verification

- Local tests: `test_computer_tool.py`, `test_computer_guard.py`,
  `test_opencli.py`, `test_private_browser.py`,
  `test_unbacked_delegation_guard.py`, `test_subagent_followup.py`,
  `test_research_prompts.py`, `test_resident_life.py`,
  `test_token_bench.py`, `test_maki_blackbox_bench.py`.
- Live smoke: native `osascript` dialogs (Allow/Decline/Not Now/OK/Continue),
  fresh-profile private-browser cookie banners (Xbox reject, Office accept,
  Airbnb reject, NPR accept), and app launches all verified from external
  state.
- Benchmark artifacts: `~/.machina/maki-bench/20261227-191524-blackbox.json`
  and `20261227-191524-summary.md` (latest.json points at the newest run).

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

## Artifact hashes

- `machina-harness-2.10.26.tgz`: `49e434206ab531bd80b04c34ad43e1a1bc472c936bd4d76350536dca0fde28cf`
- `machina-setup-source-2.10.26.tar.gz`: `1cbf540c76032afb3d76ee55c2c59a08c37f8c02ee0a8b46c56117d74f0aee05`
