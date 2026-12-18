# Maki motion and surface specification

Reference prototype: `/Users/shadow/Downloads/maki_motion.html`.

This specification supersedes the earlier UI direction. Build the native surface
from this, delete the superseded UI, and keep the real resident runtime,
permissions, approvals, and stable signing.

## 2. Absolute visual rules

- Pure black notch body, white/grey UI, subtle graphite surfaces and borders.
  The only semantic accent is restrained warm amber for permission/listening
  states. Do not reintroduce sage/green, full-panel gradients, heavy glass,
  neon, glows, decorative cards, or unreadable ASCII navigation.
- Match the HTML's primary typography, spacing and hierarchy: system/SF fonts,
  14 pt base, 29 pt major heading, 22 pt section heading, 15 pt subheading,
  12–13 pt secondary labels. Reserve monospace for identity labels, artwork and
  the age display; no monospace for long reading or task progress. Respect
  contrast, system text size and VoiceOver.
- Normal expanded panel reference width 520 pt; deeper sections 650; glance
  354; collapsed camera width 184, each wing 40, total 264, height 32. These are
  illustrative dimensions, not hardcoded real camera geometry. Main corners
  ~24 pt, collapsed ~13, glance ~19. Respect the actual display and available
  space. Keep the panel centered on the camera, not centered on an unrelated
  floating desktop window. No detached stem or gap between shapes.
- Avatar in expanded hero is roughly 86×86 pt (72 in narrow layouts). A
  circular matte white porcelain sphere, exactly two simple rounded black
  vertical eyes, no mouth, ears, robotic head, text, pixelation through the
  sphere, or cartoon body. Dither and ASCII outside the mascot; keep its
  silhouette clean.
- Keep the waveform a softly flowing dotted sinusoidal ribbon. Not an ECG,
  vertical-bar equalizer, random noise or jagged spikes. It breathes and flows,
  never flashes.
- Age uses tiny dot-matrix digits followed by a readable “days old” label.
  Production age comes from persistent creation time, not a hardcoded 12, and
  does not reset when the app or model restarts.

## 3. Notch geometry and interaction hierarchy

One continuous notch-shaped panel with three presentation levels: ambient,
glance, expanded. Everything, including deep personal-world views, fits inside
this expandable notch surface. No separate desktop app window.

**Ambient:** one small white eye on the left of the physical camera region, one
on the right. The camera region stays fixed and unobstructed; the black shape
merges with the hardware. Eyes occupy only the side wings. No white ball,
status sentence, action buttons, waveform, banner or chevron in the collapsed
face. The split eyes are the face. They blink together and track nearby pointer
movement; the wing geometry does not shift when an expression changes. Use one
large accessible hit target. Hovering 520 ms reveals a glance. Pointer exit
from the entire panel closes unpinned glance after 320 ms, not when moving from
the eyes into the glance. Touch/keyboard users can open directly. Do not steal
focus on hover or proactive notification.

**Glance:** one brief sentence plus useful context and at most two actions.
Expands downward from the same top anchor and widens smoothly to ~354 pt. A
short dither ribbon conveys state. For personal time, show what he is exploring
and a link to its project. Focused: actual delegated task and progress if
known. Resting: quiet presence. Suspended: clear operator-controlled status and
control link. Listening: visible real capture state only when authorized.
Discovery: “Tell me more”/“Later”; permission: “Review draft”/“Later”. No
approval directly from an abbreviated glance. Review exact action and effect
first. Later dismisses the notification, not the underlying approval. New
meaningful events can open a pinned glance if allowed by quiet hours, focus and
notification settings; don't reopen the same event repeatedly. Proactive events
must be durable, deduplicated and grounded in actual activity. Suppress
reopening after explicit dismissal until pointer leaves or a genuinely new
event occurs. Clicking a glance action routes to the relevant expanded view.

**Expanded:** click either eye/the notch opens the existing view or home;
clicking the notch again closes it. One continuous black silhouette grows down
from the physical camera; do not detach into a second pill or popup. Top header
has maki. brand, small resident label, runtime status, settings, collapse. Eyes
remain aligned with the camera while width expands. Scrolling is inside content
only; header and composer/navigation remain visible. Content can grow to
available screen height and scroll when needed; adapt to smaller displays and
multiple monitors. Calculate native geometry using actual NSScreen
safe-area/auxiliary top area and screen coordinate conversion where available;
handle no-notch displays, menu bar settings, fullscreen, changing displays,
scale factors and monitor disconnects. Don't claim illustrative dimensions
match every Mac.

**Keyboard:** Escape dismisses glance or navigates back within expanded
subviews, then collapses home. Option+Space is the proposed conversation
shortcut, subject to conflicts and user configuration. Focus composer on
explicit conversation opening, restore focus on dismissal. Provide accessible
names, selected navigation states, controls, and announcements only for
meaningful status changes; no per-frame accessibility events.

## 4. Motion design — inspect the HTML, not just screenshots

Motion must make the UI feel like a single persistent character. Use shared
animation tokens, interruptible transitions and a time-based clock; don't create
overlapping timers that snap during rapid input. Adapt the HTML timings to
native physics with equivalent perception. Standard easing
cubic-bezier(0.2, 0.78, 0.25, 1); subtle spring-like ease for small control
feedback (0.18, 1.15, 0.38, 1). Fast 140 ms, medium 250 ms, slow 420 ms.

- **Notch:** width and corner radius morph together over 420 ms; expansion
  height same duration, opacity ~180 ms opening/~125 ms closing. Glance height
  300 ms, content opacity 180 ms, short 250 ms 4 pt entrance. Top center stays
  anchored, including interrupted/reversed animations. No lateral camera
  displacement. Native panel resizing must not clip content mid-transition or
  steal focus.
- **Avatar:** draw the circular silhouette in one layer with soft contact shadow
  and analytic radial lighting. Light source upper-left, highlights
  white/ivory, lower edges grey, no exterior neon halo. Reference stops: #fff,
  #f7f7f5, #e1e1df, #b9b9b7, #929290. Light position shifts subtly with gaze,
  not a rotating globe. Soft reflected rim. Sphere remains perfectly circular;
  breathing/hover movement is vertical, ~1.4% diameter amplitude with slow
  sinusoidal phase. Preview reaction adds a gentle ~2.4% lift and opens eyes
  slightly; no wild jumps. Mini chat avatars carry the same matte shading.
- **Eyes:** normalized positions ±0.126 of avatar size from center, width
  ~0.077, height ~0.19 in curiosity. Gaze target clamped to ±6.5% horizontal,
  ±4% vertical; smoothly interpolate with exponential response ~11 per second.
  Eyes don't leave the sphere or their wing bounds. Subtle tilt for focus.
  Blink together with ~170 ms triangular closure, random intervals ~2.7–7.5 s.
  No forced blinking in rest/suspend/reduced motion. Do not generate new random
  timings every frame. Collapsed eye widths 6 pt (7 attentive), heights:
  curious 11, focused 8, listening/news 15, approval 13, resting/suspended 2.
  Dampen pointer movement and stop gaze on suspension. Expressions blend rather
  than snap. Define state precedence and ensure old asynchronous events cannot
  animate a cancelled task.
- **Dither signal:** study `wave()` in the HTML. Sparse 2.7–3.3 pt dot grid with
  sinusoidal centerline, secondary wave, Gaussian falloff and horizontal edge
  envelope. Dot size/opacity encode the envelope. Idle ~0.16 height amplitude,
  focus 0.21, news 0.25, listening 0.28, approval 0.10, rest 0.025, suspension
  0. Continuous phase during real state transitions to avoid phase jumps.
  Production microphone/speech amplitude can modulate the wave only when real
  capture/output exists; otherwise it is ambient state animation, not a fake
  audio meter. Suspension freezes the wave. No artificial cognitive telemetry.
- **Navigation:** persistent bottom bar with four plain labels Now / Talk / His
  world / Work, readable icons, active task count. Rounded dark selection
  surface slides between measured button bounds over 280 ms. Do not animate the
  entire bar or rebuild it on every navigation. Hide selection on
  settings/inspector when appropriate. Keep active section selected in its
  drill-down views; maintain navigation stack and back semantics.
- **Page transition:** fade and 8 pt horizontal move ~240 ms, reverse on back.
  Small tile entrances staggered by 24 ms (max five delays). Content state
  updates must not restart page animation or reset scroll, focus, open
  disclosures or typed input. Preserve state and animation identity on streamed
  changes. No entrance animation every token.
- **Controls:** buttons compress to ~96% on press, 140 ms return; icons move 2 pt
  on hover or scale slightly; settings icon turns 24 degrees on hover; row
  chevron moves 3 pt; tiles rise 2 pt; artwork brightens slightly. Use native
  accessibility/focus state, no decorative interaction without functional
  action. Avoid geometry shifts that move click targets away; stable hit
  regions matter more than exact CSS padding changes.
- **Disclosure:** plain-language progress details expand height and fade in
  ~240 ms, close ~180 ms. Keep expansion state across task updates. Progress
  changes animate ~550 ms and, while genuinely running, a subtle ~3 s light
  sweep. Never invent a percentage for unmeasured work; use an indeterminate
  state or step counts. Pause/stop freezes active animation; do not claim
  completion until confirmed.
- **Conversation:** new message bubbles rise/fade ~210 ms; slight stagger for
  response (65 ms). Production streaming updates the same message in place,
  supports cancel/stop, errors, retry, history, text selection,
  Markdown/code/math where supported, attachments only when implemented. Keep
  scroll pinned to bottom only if the user was already at bottom; never
  interrupt someone reading history. Composer focus ring ~180 ms. Voice button
  can breathe on real capture; actual mic state and permission must drive it.
  No simulated listening in production. Ensure return/shift-return, IME,
  keyboard shortcuts and long text behave correctly.
- **Settings switches** slide over ~230 ms; background ~180 ms. Toast appears
  with 10 pt upward movement over 220 ms and disappears after ~2.6 s;
  meaningful errors remain visible longer or until resolved. Status dot
  breathes over ~4.2 s when online; resting and suspension static. Avoid a
  constant notification pulse.
- **Motion accessibility:** respect system Reduce Motion AND local preference,
  including implicit animations, Canvas, progress sweeps, notification
  transitions, gaze, blinks and artwork motion. A static state must still
  communicate all information. Pause rendering when app hidden/display asleep;
  when collapsed render only the two eyes, and glance wave if shown. Avoid
  redrawing static age, hidden pages, constant full-window renders, unnecessary
  layout passes and excessive battery use. Use display clock / low-power
  rendering; cap ambient work to ~30 fps or less, allow native display-rate
  transitions as needed. Stop actual work separately from stopping animation.

## 5. Behavioral states, events and priority

Define a typed view model separating connectivity, operator suspension, user
interaction (listening/speaking/typing), attention, activity origin (personal
versus delegated), work status and pending notifications/approvals. Do not
encode everything as one mode enum. Map real resident events into a derived
presentation state. Suspension and disconnected states override active visuals;
active user interaction can override resting/curious. Pending approvals remain
accessible while other work continues. Focused, curious, resting, has news,
approval and listening are in the HTML. Add speaking, thinking,
error/reconnect and offline states as needed without fabricating experience.
Distinguish resting (resident selected) from paused task and operator
suspension. The demo controls are not production controls. All actual effects
are enforced by Machina; no UI state implies authorization.

## 6. Reproduce all routes and actions

Inspect `renderPage()`, `home()`, `world()`, `chat()`, `work()`, `task()`,
`live()`, `project()`, `interests()`, `settings()`, `approval()`, `inspector()`
and `action()` in the HTML. Preserve the complete surface, not just the Now
page. Native empty states and errors for unavailable services are mandatory. Do
not keep sample artifacts, dates, interests or hardcoded task data in
production. All personal-world experiences must have actual persisted
provenance.

- **Now:** hero with avatar, mode, age and wave; context-sensitive current
  personal project, resting, listening, work, discovery or approval; personal
  artwork; delegated work summary; meaningful proactive discovery. Show only
  relevant content. Avoid a dashboard when resting.
- **Talk:** persistent conversation with the existing resident session,
  composer always available across views, actual streaming and cancellation,
  voice entry when supported. A user can chat or delegate work naturally. Don't
  force an action-type selector. A conversation can reference a real artifact or
  task. Show meaningful events, not raw chain-of-thought.
- **His world:** home with ongoing creation and six destinations: Projects,
  Interests, Journal, Collections, Memories, Workspace. Detail routes include
  personal project, actual project notes and artifact, interest detail with
  evidence, chronological journal, collection item, personal workspace,
  artifact preview and export. Production displays an actual resident artifact
  or explicitly labels an example. If Maki makes something, it must exist.
  Personal and user memory are distinguished, inspectable, correctable,
  forgettable via existing memory APIs. Authorized file export, safe paths, no
  blind file access.
- **Work:** all/active/finished filters, task details, meaningful progress,
  pause/resume/stop, live activity and saved partial/final artifacts. Separate
  delegated work from personal projects. Task pause doesn't automatically
  suspend independent activity. Render authoritative acknowledged status; do not
  optimistically claim irreversible success. Stop retains partial results when
  the backend has them. Live execution view shows actual authorized tool events
  or a real preview where supported, not a fake browser. Provide cancel/recovery;
  do not stream screen content without permission and visible indicator.
- **Settings:** independent activity, daily monetary/token budgets, cycle
  interval, allowed network, quiet mode, notifications, screen/microphone
  permission status, reduce motion, permissions/approvals and optional
  technical inspector. Operator suspension/resume and suspend/revoke grants must
  call real runtime methods. Distinguish implemented settings from proposed
  features. Clearly label unavailable features. Use existing grants and
  permission review, never create grants on Maki's behalf.
- **Approval:** exact recipient/target, reviewed operation, parameters/effect,
  status, applicable diff or preview, clear approve-once/decline. Use existing
  digest-bound approvals, validate revision and scope; don't authorize from
  cached UI text, proxy unrestricted approval or re-submit automatically. If
  review becomes stale, request a new review. Pending approval is not lost on
  dismiss/collapse. Show failure/expired/rejected/already-consumed state.
- **Research inspector:** optional, separate from normal interaction. Actual
  measurable cognitive/scheduler information, last activity, budgets and state
  provenance. Do not present invented feelings, unverified sentience, or
  arbitrary numbers as scientific measures. Show unavailable data honestly.

## 7. Integration and security

Verify available names and exact schemas from current source: resident.status,
resident.prompt, resident.context, resident.events, resident.profile.set,
resident.memory.get/set/forget, resident.grant.create/list/revoke,
resident.approval.list/resolve, resident.kill. The notch communicates over the
existing local gateway using the resident-specific token. Do not expose tokens
to logs, clients, or model prompts; preserve loopback-only restrictions and
scoped authority. Use the current protocol event stream for progress,
cancellations, errors and approvals. If an actual personal-life endpoint is
missing, implement a narrow typed gateway extension backed by durable state
using the existing permission/lifecycle architecture, or explicitly mark
unavailable. Do not pretend mock data is live. Do not infer tool authorization
from a UI mode. No permission bypass, unrestricted terminal, screen capture,
data exfiltration or self-granted privileges. Defer high-impact external
actions to the existing human approval process.

Handle initial sync, reconnect, duplicate or out-of-order events, reconnect
during active turn, stale requests, cancelled streams, app termination and
model failure. Maintain stable task/turn/message IDs; reconcile with
authoritative backend state. A disconnected UI must not silently imply
successful operation. Do not persist private transcripts separately in UI
caches without a deliberate policy. The prototype's localStorage, demo data,
control buttons and generated response strings must not be copied into
production.

## 8. Acceptance / verification

1. Build the existing native target and run tests; use the repository's
   supported build path. Record actual commands and results.
2. Compare real rendered screenshots of collapsed, glance, expanded Now, Talk,
   His world, Work, approval, resting and suspension against the HTML
   reference. Test real notch hardware when available and report when
   unavailable. Check display geometry at different scale factors and without a
   notch. Eyes must flank the actual camera and the window must stay attached.
3. Test hover enter/exit, click expansion, rapid reversal, proactive glance,
   later/review/approve/decline, quiet mode, Escape, shortcut, keyboard and
   VoiceOver. Confirm no focus stealing on passive hover, no repeated
   notification on dismissal, no disappearing approval.
4. Test avatar expression continuity, random blink, gaze bounds, dither wave and
   reduced motion. Use a deterministic clock/seed for animation tests; verify
   paused and suspended states don't render misleading activity. Profile
   CPU/energy collapsed and expanded.
5. Test menu movement, disclosure animation, focus/scroll preservation, task
   progress, streamed messages, interruption, cancellation, reconnect, memory
   correction/forget, artifact export, state recovery. Test empty/error/
   unsupported states. Confirm effects occur only through the permission broker
   and mock examples never appear as facts.
6. Keep demo/testing controls out of release builds; provide a debug fixture
   mode if useful. Add design tokens, reusable components and mapping docs.
   Return changed files, interactions, known limitations, integration gaps,
   tests and remaining hardware checks.

The result must not merely resemble the HTML at rest. The movement, response to
attention, shape of the physical notch, stable identity, and continuity across
actual runtime events are the design.
