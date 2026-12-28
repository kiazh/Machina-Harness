# Machina 2.10.27

Make everyday desktop and web workflows work first try, and stop runaway
worker loops from hanging tasks.

## What changed

- **Everyday workflows:** plain-language file operations (create nested file,
  move/rename, copy, delete), real PDF download to Downloads, natural-language
  site search (Wikipedia), and in-app search in Maps and Weather. File
  operations use the harness worker's file/terminal tools when appropriate;
  outcomes are verified on disk. App searches type into the live app and are
  verified from the live window text.
- **Loop safety:** `TaskRunPolicy` now detects consecutive observation-only
  calls (re-reading the same app/window with different refs) and consecutive
  website block/captcha pages. It sends one reflection nudge, then forces a
  bounded final answer using the evidence already gathered. Desktop workers
  have a 24-turn / 32-tool-call ceiling instead of the global 500-turn limit.
- **Browser prompt robustness:** `browser prompt` uses a 3 s Playwright click
  and falls back to a direct DOM click on the marked element or matching label
  when a banner re-renders between scan and click, eliminating 12 s click
  timeouts on Wikipedia's fundraising banner.
- **Software update:** 2.10.27 carries forward all 2.10.26 prompt handling,
  rate-limit (120 calls/min), fresh desktop-worker, cell-cap `read`, 16-step
  batch, and black-box benchmark runner changes.

## Live measurements (Mac test machine, 2026-12-27)

| Suite / task | Result |
| --- | --- |
| New everyday category subset (files 4, download 1, search 2, app_interact 2) | **9/9 passed**, all clean (0 worker errors), median **11.4 s**; files 8.9–12.0 s, download 10.1 s, search 8.4–15.7 s, Maps 26.5 s, Weather 32.9 s |
| Regression subset across existing categories (13 tasks) | **13/13 passed**, all clean, median **12.8 s** |
| Full 63-task black-box suite (first pass) | **61/63 passed**, 54/63 clean first try, median **17.64 s**. Both failures were Calculator decimals (`12.5 × 4`, `7.5 + 2.5`): the worker entered `1 . 2 5` instead of `1 2 . 5`, looped, and left a worker active past the 75 s timeout so the next task hit the desktop lock. |
| Post-fix targeted rerun | **3/3 passed**, all clean: `calc-14-12-5-times-4` **20.7 s**, `calc-15-7-5-plus-2-5` **19.7 s**, `browser-read-hacker-news` **9.4 s** (real browser tool call). Fixes: explicit decimal digit-order guidance, URL-navigation direct-answer guard, automatic `resident.prompt.cancel` on timeout, and browser-read verification requires an actual browser tool result. |

## Verification

- Unit tests: `test_task_run.py` (new observation-loop, web-block-loop and
  task-run-limit tests), `test_private_browser.py`, `test_opencli.py`,
  `test_research_prompts.py`, `test_maki_blackbox_bench.py` (63-task catalog),
  `test_unbacked_delegation_guard.py`.
- Live verification: file sandbox tasks verified on disk and cleaned up;
  downloaded `dummy.pdf` verified as a 13,264-byte PDF with `%PDF` magic and
  removed; Maps/Weather snapshots verified window text; Wikipedia search
  verified page content and required a real private-browser tool result.
- Benchmark report: `~/.machina/maki-bench/` latest JSON/summary.

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

## Artifact hashes

- `machina-harness-2.10.27.tgz`: `9b75a1662ef6420a63157b984efc52c9d832384c45279999bfd975621f6ce45a`
- `machina-setup-source-2.10.27.tar.gz`: `3bf9cebd2215fb5aaafafbf3a7b2eae8638217125c4706039a69744e8eabef39`
