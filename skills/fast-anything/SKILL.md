---
name: fast-anything
description: Speed up a slow app by profiling it, porting only its hottest pure
  functions to Rust, and proving each port returns the same results on real
  recorded calls. Use when the user wants code faster, asks about hot paths or
  profiling, or says "rewrite the slow part in Rust".
triggers:
- fast-anything
- rewrite in rust
- rewrite the slow part
- port to rust
- hot path
- hot paths
- profile the app
- profiling
- make it faster
- speed it up
- performance bottleneck
- whats slow
- optimize performance
version: 1.0.0
schema_version: 2
skill_id: fast-anything
task_families:
- performance-tuning
- native-build
capabilities:
- performance
- native-compilation
aliases:
- rust-port
- hot-function-port
- selective-rust
stack:
  languages:
  - python
  - rust
  frameworks:
  - fast-anything
  independent: true
preconditions:
- a representative runtime workload to profile (not the test suite)
- rustup/cargo installed for the porting step (fast-anything doctor checks it)
required_tools: []
exclusions:
- rewriting an entire codebase in Rust wholesale
- optimizing functions that are under 2 percent of total runtime
- porting impure functions (I/O, randomness, globals) without extracting pure logic first
sections:
- id: core-loop
  heading: Core Loop
  stage: implement
  requires_sections: []
- id: equivalence-rules
  heading: Equivalence Rules
  stage: verify
  requires_sections:
  - core-loop
- id: pitfalls
  heading: Pitfalls
  stage: review
  requires_sections: []
metadata_source: authored
---

# fast-anything: port the 5% that is slow to Rust

Do not rewrite an app in Rust. Profile it, find the few hot functions that
dominate runtime, port only those, and prove each port behaves identically on
real recorded calls before enabling it. One function at a time, reversible.

Upstream: https://github.com/EL4CTEO/fast-anything (Apache-2.0 or MIT). Install
with `npm i -g @el4cteo/fast-anything` or `cargo install fast-anything`; the
command is `fast-anything`, and `fast-anything doctor` checks the runtime and
Rust toolchain.

## Core Loop

1. **Scan** — `fast-anything scan -- <run command>` using the command you
   normally run the app with (e.g. `python app.py`, `node app.ts`), with a
   representative workload, not the test suite. Pick the top function marked
   "port it". Skip anything under ~2% of the run: porting it cannot make a
   visible difference.
2. **Port** — `fast-anything port <id>`. It re-runs the app, records up to 500
   real calls, and creates `.fast/ports/<id>/` with a stub and `TASK.md`. Read
   TASK.md fully: it names the editable file and may contain real argument and
   return values. If the workload has sensitive data, record with sanitized or
   synthetic values.
3. **Write the Rust** in the file TASK.md names (`src/lib.rs`, or `src/port.rs`
   for non-Python/JS targets; the other file is generated glue). Keep the
   function and module names; run `cargo check` in the crate.
4. **Verify** — `fast-anything verify <id>` builds in release mode and replays
   every recorded call. On mismatch, read the failing call, fix, verify again.
   Never edit the recordings.
5. **Enable** — `fast-anything enable <id>`, then `fast-anything bench` and
   `fast-anything report`. A port that is slower per call stays off.
6. Report the end-to-end speedup, the per-call speedup, and how to undo:
   `fast-anything disable <id>`, or `FAST_ANYTHING_DISABLE=1` for one run.

The same steps exist as MCP tools (`fast_scan`, `fast_port`, `fast_verify`,
`fast_enable`, `fast_bench`, `fast_report`, plus `fast_languages`,
`fast_doctor`).

## Equivalence Rules

A port must match the original exactly, or it will not pass verify:

- Unicode: iterate code points (`.chars()`); JavaScript compares UTF-16 units.
- Integer ranges and overflow behavior.
- Float operation order (sums/products are order-sensitive).
- Error cases: reproduce the same failures on the same inputs.
- Edge cases the verifier injects: NaN, ±infinity, -0.0, empty, non-ASCII,
  larger inputs. Every 5th recorded call is held out from the agent, so a port
  cannot special-case what it was shown.

For speed: borrow instead of cloning, avoid needless allocation, add ASCII fast
paths, and use `with_capacity`. Ports use `available_parallelism`, so whole-app
speedup scales with thread count.

## Pitfalls

- Do not edit the original function: the appended block does the swap.
- Do not enable a port that has not passed verify.
- A function marked ✗ (I/O, randomness, globals, or living in the entry script)
  cannot be ported yet — move its pure logic into its own module first, then
  port that.
- Porting a function under 2% of runtime is wasted effort; the whole-app number
  will not move.
