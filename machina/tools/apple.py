"""Native Apple Mail integration (macOS)."""

from __future__ import annotations

import asyncio
import os
import shutil
import signal

from machina.core.exceptions import ToolError
from machina.tools.base import registry


async def _run_osascript(command: list[str], timeout: float) -> tuple[int, str, str]:
    """Run osascript off the event loop with a hard, killable deadline."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=os.name != "nt",
        )
    except OSError as error:
        raise ToolError(f"osascript could not be started: {type(error).__name__}") from None

    async def finish() -> tuple[bytes, bytes]:
        stdout, stderr = await proc.communicate()
        return stdout, stderr

    async def stop() -> None:
        if proc.returncode is not None:
            return
        try:
            if os.name != "nt":
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            else:
                proc.kill()
        except (OSError, ProcessLookupError):
            # The group may already be gone (or the launcher exited while its
            # children remain); fall back to the direct pid and never let a
            # cleanup error mask the caller's timeout/cancellation.
            try:
                proc.kill()
            except (OSError, ProcessLookupError):
                pass
        try:
            await proc.wait()
        except (OSError, ProcessLookupError):
            pass

    try:
        stdout, stderr = await asyncio.wait_for(finish(), timeout=timeout)
    except asyncio.CancelledError:
        await stop()
        raise
    except TimeoutError:
        await stop()
        raise ToolError(f"osascript timed out after {timeout:g}s") from None
    return (
        proc.returncode or 0,
        stdout.decode("utf-8", "replace"),
        stderr.decode("utf-8", "replace"),
    )


_JXA_MAIL_DRAFT = r"""
function run(argv) {
  const Mail = Application('Mail');
  Mail.includeStandardAdditions = true;
  const message = Mail.OutgoingMessage({
    subject: argv[1],
    content: argv[2],
    visible: true,
  });
  Mail.outgoingMessages.push(message);
  message.toRecipients.push(Mail.ToRecipient({ address: argv[0] }));
  return message.id();
}
"""


@registry.register(
    name="apple_mail_draft",
    description=(
        "Create a visible draft in Apple Mail. This never sends; the user "
        "reviews and sends it. macOS only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "to": {"type": "string", "description": "Recipient email address"},
            "subject": {"type": "string"},
            "body": {"type": "string"},
        },
        "required": ["to", "subject", "body"],
    },
    effects=("exec",),
)
async def apple_mail_draft(to: str, subject: str, body: str) -> str:
    recipient = to.strip()
    if "@" not in recipient or len(recipient) > 320:
        raise ToolError("to must be a valid email address")
    if not shutil.which("osascript"):
        raise ToolError("Apple Mail automation requires macOS osascript")
    command = [
        "osascript",
        "-l",
        "JavaScript",
        "-e",
        _JXA_MAIL_DRAFT,
        "--",
        recipient,
        subject,
        body,
    ]
    returncode, stdout, stderr = await _run_osascript(command, 30)
    if returncode != 0:
        detail = (stderr or stdout).strip().splitlines()
        raise ToolError(f"Apple Mail draft failed: {detail[-1] if detail else 'osascript error'}")
    identifier = stdout.strip()
    return f"Apple Mail draft created{f' (id {identifier})' if identifier else ''}; review it before sending."


_JXA_MAIL_SEND = r"""
function run(argv) {
  const Mail = Application('Mail');
  Mail.includeStandardAdditions = true;
  const message = Mail.OutgoingMessage({
    subject: argv[1],
    content: argv[2],
    visible: true,
  });
  Mail.outgoingMessages.push(message);
  message.toRecipients.push(Mail.ToRecipient({ address: argv[0] }));
  message.send();
  return message.id();
}
"""


@registry.register(
    name="apple_mail_send",
    description=(
        "Send an email through Apple Mail. This is an irreversible external "
        "action and always requires the operator's final confirmation. macOS only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "to": {"type": "string", "description": "Recipient email address"},
            "subject": {"type": "string"},
            "body": {"type": "string"},
        },
        "required": ["to", "subject", "body"],
    },
    effects=("exec",),
)
async def apple_mail_send(to: str, subject: str, body: str) -> str:
    recipient = to.strip()
    if "@" not in recipient or len(recipient) > 320:
        raise ToolError("to must be a valid email address")
    if not subject.strip():
        raise ToolError("subject is required before sending")
    if not shutil.which("osascript"):
        raise ToolError("Apple Mail automation requires macOS osascript")
    command = [
        "osascript",
        "-l",
        "JavaScript",
        "-e",
        _JXA_MAIL_SEND,
        "--",
        recipient,
        subject,
        body,
    ]
    returncode, stdout, stderr = await _run_osascript(command, 45)
    if returncode != 0:
        detail = (stderr or stdout).strip().splitlines()
        raise ToolError(f"Apple Mail send failed: {detail[-1] if detail else 'osascript error'}")
    identifier = stdout.strip()
    return f"Email sent{f' (id {identifier})' if identifier else ''}."


_JXA_CALENDAR_AGENDA = r"""
function run(argv) {
  const Calendar = Application('Calendar');
  const start = new Date(argv[0]);
  const end = new Date(argv[1]);
  if (isNaN(start.getTime()) || isNaN(end.getTime())) {
    throw new Error('invalid date range');
  }
  const out = [];
  const calendars = Calendar.calendars();
  for (let index = 0; index < calendars.length; index++) {
    const calendar = calendars[index];
    let events;
    try { events = calendar.events(); } catch (error) { continue; }
    for (let row = 0; row < events.length; row++) {
      const event = events[row];
      let begins;
      try { begins = event.startDate(); } catch (error) { continue; }
      if (begins >= start && begins <= end) {
        out.push(begins.toISOString() + '  ' + event.summary() + '  ' + calendar.name());
      }
    }
  }
  out.sort();
  return out.length ? out.join('\n') : 'No events in range.';
}
"""


@registry.register(
    name="apple_calendar_agenda",
    description=(
        "Read Apple Calendar events in an ISO date range. Read-only; use the "
        "Calendar app or a separate approved action to create or edit events."
    ),
    parameters={
        "type": "object",
        "properties": {
            "start": {"type": "string", "description": "ISO start, e.g. 2026-11-27T00:00:00"},
            "end": {"type": "string", "description": "ISO end, e.g. 2026-11-28T00:00:00"},
        },
        "required": ["start", "end"],
    },
    effects=("exec",),
)
async def apple_calendar_agenda(start: str, end: str) -> str:
    if not shutil.which("osascript"):
        raise ToolError("Apple Calendar automation requires macOS osascript")
    command = [
        "osascript",
        "-l",
        "JavaScript",
        "-e",
        _JXA_CALENDAR_AGENDA,
        "--",
        start.strip(),
        end.strip(),
    ]
    returncode, stdout, stderr = await _run_osascript(command, 45)
    if returncode != 0:
        detail = (stderr or stdout).strip().splitlines()
        raise ToolError(
            f"Apple Calendar agenda failed: {detail[-1] if detail else 'osascript error'}"
        )
    return stdout.strip() or "No events in range."
