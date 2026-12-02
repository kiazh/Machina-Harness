## Tasks

- [x] Stop native helper descendants on cancellation and bound helper output. Verify through `computer` with a fixture executable that forks and exits, a real stdin exchange, and an oversized stream.
- [x] Stop the browser helper group after its launcher exits. Verify via `computer` with a fixture child that inherits the group and would otherwise perform a delayed write.
- [x] Bind native references to the calling worker session. Verify that another worker cannot act on the first worker’s reference and that the original worker still can.
- [x] Bind the default browser session to the caller and its approval. Verify concurrent unnamed calls, explicitly named calls, and exact-action continuation.
- [x] Report stale references and unknown outcomes through `computer` without repeating the operation. Verify using an executable fixture with counted invocations.
- [x] Report verified browser readiness in Setup and Doctor. Exercise a successful diagnostic with a failed transport check and a connected transport.
- [x] Run the existing desktop permission, browser, worker, project handoff, and personal-life acceptance checks. Record live coverage and compare results against the definition of done.
- [x] Verify a real native accessibility click in an isolated macOS app. Keep an opt-in test that can repeat it.
- [ ] Verify the complete signed-in Chrome workflow and physical input through the installed companion, including recovery after an interrupted action. The local Chrome bridge was disconnected during this pass.

## Verification

- All 113 targeted Python tests passed, including the native and browser process fixtures, approval continuation, worker coordination, project handoff, personal-life acceptance and subprocess compatibility. The database tests used a disposable PostgreSQL database.
- Ruff lint and format checks, the architecture ratchet, OpenSpec delta validation, and the whitespace check passed.
- The installed macOS accessibility driver answered application inventory. The opt-in live test launched an isolated Swift app, observed its button, verified a second worker could not click with the other worker’s reference, and confirmed the authorized click by reading the app’s saved receipt. The live test invokes the `computer` tool directly through the installed driver. [Live test](../../../tests/test_computer_native_live.py)
- A live probe against installed OpenCLI 2.0.3 returned a disconnected Chrome bridge even though the CLI exited zero. Machina reported that the bridge was unavailable.
