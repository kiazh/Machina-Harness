# Design

Full Setup installs the existing browser extra. A shared setup entry point uses the same loopback verifier as the Harness to check an isolated static fixture. It uses an installed Chrome, Edge, or Chromium when available.

When the default browser search finds no usable browser, Setup installs the official Playwright Chromium headless shell and verifies the fixture again. Linux also provisions the browser's system dependencies through Playwright. An explicitly configured browser channel remains authoritative.

Backend-only installs can continue to omit the browser and terminal UI dependencies.
