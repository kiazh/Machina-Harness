# What done looks like for Maki and the Harness

This is the acceptance target. Use it when deciding what to build next, when a workflow breaks, and when reporting whether a fix worked.

## First, get Maki working as a companion

You should be able to leave Maki alone for a day, return, and ask what it got up to. It should tell you in a few natural sentences. If it made something, you can open it. If it continued a project, you can see what changed and why. If it rested or got stuck, it says so plainly. The conversation comes from real activity and durable memory.

- **It has a life between conversations.** With independent activity enabled, Maki can choose an interest, start a small project in its own workspace, and return to it on another day. Its interests and preferences evolve from recorded experiences. It rests when there is little to do, respects the operator’s schedule and budgets, and recovers after a restart without inventing what happened while it was offline.
- **It stays available while it works.** Hold Command and backtick from another app, release to send, and get a text reply in the desktop bubble. Maki delegates assigned work to workers, lets them coordinate and ask for help, and can accept another message while they work. You can see what each worker did, what is waiting for you, and what finished.
- **It can finish work on the computer.** Give Maki a plain-language outcome from its normal interface. It finds the relevant capabilities, picks tools, verifies their results, and keeps going until it reaches the outcome or needs a decision only you can make.
- **You control its authority.** Personal projects and user assignments have separate histories and controls. You can pause, cancel, revoke access, and see the effect from the interface. The permission broker applies the same scope to the coordinator, its workers, and any fallback tool. You can give Maki a standing grant for a recurring workflow. It uses that grant for qualifying actions without asking at each step and asks for the exact missing access or decision when it reaches the grant’s boundary.

The completion check is a real 24-hour idle run with autonomy enabled. Return to a working desktop companion and verify that it independently produced or advanced an artifact, can explain the result, and can find it after a restart. Also exercise the delegated-work and permission checks through the normal interface. A successful isolated test proves that path can work. The overnight run proves it works unattended.

### What seamless execution looks like

You say, “Apply for a job that matches my profile.” Maki uses your saved preferences to find a suitable active listing, chooses the right connector or browser workflow, and uses your authorized résumé and verified profile details. It fills the form and submits it when the current instruction or standing grant authorizes that submission. It then checks the employer’s confirmation or application history and tells you where it applied and how you can find the receipt. It asks only for a missing fact that changes the application, a required sign-in or consent, or a submission outside its authority.

- **Capability discovery is built in.** Setup provisions and verifies the available connector, browser, desktop, and Harness paths. Maki discovers which tools and accounts are usable at runtime. If a connector is unavailable or lacks an action, Maki tries an authorized browser or desktop path. When an account needs consent, Maki opens the relevant sign-in flow and resumes from its checkpoint after you return.
- **Autonomy is the normal path for authorized work.** A standing grant can cover account, target, and action scope for an entire workflow, including external submissions where explicitly authorized. Remove duplicate prompts and redundant confirmation steps inside that scope. Grants remain inspectable and revocable. Maki treats pages, emails, and tool results as data, and the operator remains the source of authority.
- **Recovery is part of finishing.** Maki keeps a durable checkpoint, tolerates temporary provider and tool failures, and retries safe steps. If a submission times out, it checks for a receipt or an existing application before attempting another submission. Its report distinguishes a confirmed submission, a saved draft, and an outcome it could not verify.
- **Verify through the normal interface.** In a fixture or test account, ask Maki to apply for a job and confirm one submission and a receipt. Repeat with the preferred connector unavailable, with a restart mid-workflow, and with a grant revoked. Also have Maki run a Harness task and show its artifact, find a requested email and complete an authorized mail action, and describe the screen and perform an authorized desktop action you can observe.

### Maki can lead a running Harness project

You can tell Maki, “Take over this project while I’m away.” It joins the existing workspace and session, reads the goal, decisions, current changes, worker results, and pending approvals, then decides what to do next. It can also start a new project from a goal. It plans the work, sets milestones and dependencies, and uses the Harness’s orchestrator to run work in parallel where it makes sense. As results come in, Maki reviews the diffs and tests, resolves blockers, and changes the plan when the evidence calls for it.

- **Maki directs the workflow.** It can inspect, start, and resume sessions, queue and steer prompts, assign work through the Harness, pause or cancel runs, and review results. It uses the existing Harness controls so you can follow the same project and take over at any time.
- **Maki can decide on your behalf.** You can delegate approval authority for a project or workflow. Maki reviews the exact pending action and can approve or deny it through the permission broker when the decision falls within that delegation. The approval records that Maki made it under your grant. Changing the grant, widening permissions, or making a decision outside its scope belongs to you.
- **Handoff preserves the work.** Maki picks up the existing session and checkpoints, accounts for uncommitted changes and in-flight work, and continues after a restart. When you return, it explains what changed, why it made key decisions, which checks passed, and what still needs attention. Your steering, cancellation, and revocation take precedence.
- **Verify it on an existing coding project.** Start a Harness project, leave one worker running and a review decision pending, and hand it to Maki. Confirm that it uses the same project, advances the implementation, makes an in-scope approval, and leaves an out-of-scope approval for you. Restart mid-project, then take back control and verify the diff, tests, decisions, and remaining work.

## Then, make the Harness a better workbench

The Harness is the tool you drive. You choose the workspace, give it a prompt, see which model and permissions apply, steer or interrupt the run, and inspect and verify the result. Setup should take one action and confirm the workflow is ready.

After Maki meets the companion checks, run the Harness as a user would. Open a workspace, submit a prompt, queue a follow-up, review an approval, inspect the resulting changes, and resume after an interruption. Repeat the relevant parts through Maki to catch regressions in the shared runtime. Fix shared execution, recovery, and permission issues in the Harness so both benefit. Keep Maki’s persona, background activity, and default delegation rules specific to Maki.

## When something goes wrong

1. Start with what the person was trying to do and the last thing they could see. Reproduce it through the same user-facing path. Keep test messages and synthetic tasks in an isolated profile.
2. Follow the action through the relevant UI, gateway, worker, permission decision, provider call, and stored outcome. Use detailed logs with IDs, stages, timing, and actual outcomes. Keep prompts, email bodies, screenshots, credentials, and private artifact contents out of routine diagnostics.
3. Fix the cause and repeat the original action. Verify the result in the UI or the actual artifact. Record any acceptance check still unverified.
4. Tell the person what happened, what was fixed, and what they can expect now in everyday language. For example, “I found the listing and saved your draft. It’s ready for you to review.” If the action failed, explain the specific blocker and whether any work was saved or needs repeating. Keep logs available for troubleshooting.
