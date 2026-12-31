"""Tool → ActionRequest mapping (Phase D).

Centralizes how each registered tool maps to operations/capabilities so the
agent loop gates every invocation uniformly. Validation errors (malformed
paths, unknown binaries) stay distinct from authorization: approval can never
make an invalid action valid.
"""

from __future__ import annotations

import difflib
import json

from machina.connectors.execution import call_spec
from machina.connectors.management import connect_spec, disconnect_spec


def action_for_tool(name: str, args: dict, *, session_id: str = "") -> dict:
    """Return broker kwargs for tool *name* with *args* (operation/targets/...)."""
    args = args or {}
    if name == "mcp_call":
        from machina.core.runtime import runtime_services

        return call_spec(runtime_services.get_connector_service(), args)
    if name == "resident_desktop_run":
        from machina.resident.desktop import sequence_spec

        return sequence_spec(args)
    if name == "resident_desktop_press":
        from machina.resident.desktop import action_spec

        return action_spec(args)
    if name == "web_form_submit":
        from machina.tools.web_form import submit_spec

        return submit_spec(args)
    if name == "computer":
        from machina.tools.computer import action_spec as computer_action_spec

        return computer_action_spec(args, session_id=session_id)
    if name == "opencli":
        # Validation is shared with execution: unknown sites/commands, flags,
        # session names and URLs fail before authorization. Read-only calls
        # carry `opencli-read`; reversible writes carry `mutating-tool`;
        # irreversible sends carry `opencli-send` and are reviewed even in
        # full mode (see permissions.policy).
        from machina.tools.opencli import action_spec

        return action_spec(args)
    if name == "apple_mail_send":
        to = str(args.get("to", "")).strip()
        subject = str(args.get("subject", ""))
        body = str(args.get("body", ""))
        return {
            "operation": "tool.apple_mail_send",
            "targets": [to],
            "content": f"To: {to}\nSubject: {subject}\n\n{body}",
        }
    if name in ("mcp_list", "mcp_describe", "mcp_receipt_status"):
        return {"operation": "context.read", "targets": []}
    if name == "mcp_connect":
        # Adding a server grants new tools + network/process reach: the exact
        # request (transport destination, trust, allowlists) always requires
        # explicit approval (mcp_external_review) in ask/workspace/sandbox.
        return connect_spec(args)
    if name == "mcp_disconnect":
        # Removal closes reach and deletes durable configuration; same review
        # capability as adding, never implicit.
        return disconnect_spec(args)
    if name == "resident_learn":
        # Resident-only learning tool: public web reads go through the same
        # validated search + SSRF-safe extractor as the built-in web tools; the
        # only write is Maki's own bounded learned-notes table.
        return {
            "operation": "network.fetch",
            "network": [str(args.get("question", ""))],
            "content": json.dumps(args, sort_keys=True, ensure_ascii=False),
        }
    if name in ("browser_verify", "web_verify"):
        # These launch a real Chromium process (and, for web_verify, a loopback
        # HTTP server over the workspace). They are host effects, never
        # unclassified in-process work. Bind the full check list/arguments.
        return {
            "operation": f"tool.{name}",
            "targets": [str(args.get("url", args.get("path", "")))],
            "capabilities": ["mutating-tool", "fx:exec"],
            "content": json.dumps(args, sort_keys=True, ensure_ascii=False),
        }
    if name in ("read_file",):
        return {"operation": "file.read", "targets": [str(args.get("path", ""))]}
    if name == "openspec_inspect":
        return {"operation": "file.read", "targets": ["openspec"]}
    if name == "plan_write":
        change_id = str(args.get("change_id", "")).strip()
        return {
            "operation": "file.write",
            "targets": [f"openspec/changes/{change_id}"],
            "content": json.dumps(args, sort_keys=True, ensure_ascii=False),
        }
    if name == "code_intelligence":
        # T10 least-risk mapping: a read-only query of the workspace's own
        # code intelligence is the same *kind* of action as read_file — a
        # named file inside the request-bound workspace root — so it maps to
        # file.read and inherits the existing "trusted project read" /
        # "routine project file operation" decisions (allowed inside the
        # root; anything outside falls into the sensitive approval path).
        # It declares no mutating effect, and the workspace service
        # independently re-enforces its own authorized root plus the editor
        # buffer/disk distinction, so this mapping widens no authority and
        # needs no new operation or policy change.
        return {"operation": "file.read", "targets": [str(args.get("path", ""))]}
    if name in ("write_file",):
        content = args.get("content", "")
        return {
            "operation": "file.write",
            "targets": [str(args.get("path", ""))],
            # FM3-F4: the FULL content is digested/authorized. Truncation (and
            # its `…(+N chars)` marker) is display-only, applied by the
            # preview/card builders, never before the digest is computed.
            "content": str(content),
        }
    if name == "edit_file":
        try:
            count = max(1, int(args.get("count", 1) or 1))
        except (TypeError, ValueError):
            count = 1
        old = str(args.get("old_text", ""))
        new = str(args.get("new_text", ""))
        diff = "\n".join(
            difflib.unified_diff(
                old.splitlines(),
                new.splitlines(),
                fromfile="before",
                tofile="after",
                lineterm="",
            )
        )
        body = diff or f"{old}\n---\n{new}"
        return {
            "operation": "file.write",
            "targets": [str(args.get("path", ""))],
            # The digest binds the count too: a session grant for one
            # replacement must not authorize a different occurrence count.
            "content": f"{body}\ncount: {count}",
            "old_text": old,
            "count": count,
        }
    if name in ("list_files", "search_files"):
        return {"operation": "file.read", "targets": [str(args.get("path", "."))]}
    if name == "compute":
        # Bind the actual program text, language, cwd, argv, and deadline. The
        # digest includes content, so an approval for one program can never
        # authorize a different one.
        from machina.tools.compute import build_compute_argv

        language = str(args.get("language", "")).strip().lower()
        code = str(args.get("code", ""))
        try:
            timeout = int(args.get("timeout", 60))
        except Exception:
            timeout = 60
        try:
            from machina.core.config import config
            from machina.tools.sandbox import container_backend

            container = container_backend(str(config.get("terminal_sandbox") or "disabled"))
        except Exception:
            container = False
        argv, shell_payload = build_compute_argv(language, code, container=container)
        return {
            "operation": "process.exec",
            "argv": argv,
            "shell_payload": shell_payload,
            "cwd": str(args.get("workdir", ".")),
            "timeout": timeout,
            "content": code,
        }
    if name in ("terminal",):
        cmd = str(args.get("command", ""))
        from machina.permissions.shell import parse_terminal_command

        parsed = parse_terminal_command(cmd)
        try:
            timeout = int(args.get("timeout", 60))
        except Exception:
            timeout = 60
        return {
            "operation": "process.exec",
            "argv": parsed.argv,
            "shell_payload": parsed.payload,
            "cwd": str(args.get("workdir", ".")),
            "timeout": 0 if args.get("background") is True else timeout,
            "capabilities": ["background-process"] if args.get("background") is True else [],
        }
    if name == "index_document":
        # Indexing chunks, embeddings and metadata is a durable write to the
        # RAG store, not a file read. Bind the source path and all arguments so
        # an approval cannot be replayed for a different document or metadata.
        return {
            "operation": "tool.index_document",
            "targets": [str(args.get("path", ""))],
            "capabilities": ["mutating-tool", "fx:rag.write", "fx:fs.read"],
            "content": json.dumps(args, sort_keys=True, ensure_ascii=False),
        }
    if name == "search_documents":
        return {"operation": "context.read", "targets": []}
    if name == "design_extract":
        return {
            "operation": "network.fetch",
            "network": [str(args.get("url", ""))],
            "content": json.dumps(args, sort_keys=True, ensure_ascii=False),
        }
    if name in (
        "web_search",
        "web_extract",
        "web_research",
        "web_crawl",
        "web_browse",
        "web_form_inspect",
    ):
        return {
            "operation": "network.fetch",
            # FM3-F4: the full URL/query is bound and digested; the card
            # truncates for display with an explicit hidden-count marker.
            "network": [str(args.get("url", args.get("query", "")))],
        }
    if name in ("delegate",):
        # Delegation inherits the parent's tools and spends provider budget;
        # it is an external effect, not harmless in-process computation. The
        # full task is bound so one approval cannot authorize a different task.
        from machina.tools.agents import _INLINE_WAIT_MAX, _SETUP_WAIT_SECONDS

        return {
            "operation": "delegate",
            "targets": [str(args.get("agent", ""))],
            "capabilities": ["mutating-tool", "fx:delegate"],
            "content": json.dumps(args, sort_keys=True, ensure_ascii=False),
            "timeout": _SETUP_WAIT_SECONDS + _INLINE_WAIT_MAX,
        }
    if name in ("share_memory", "remember", "learn_personality"):
        # These mutate the durable shared/growth store. `recall` is a pure read
        # and stays on the in-process path.
        return {
            "operation": "memory",
            "targets": [],
            "capabilities": ["mutating-tool", "fx:memory"],
            "content": json.dumps(args, sort_keys=True, ensure_ascii=False),
        }
    if name == "recall":
        return {
            "operation": "memory",
            "targets": [],
            "content": json.dumps(args, sort_keys=True, ensure_ascii=False),
        }
    if name in ("skill_list", "skill_read", "skill_resource"):
        return {"operation": "skill.read", "targets": [str(args.get("skill_name", ""))]}
    # Observing/stopping an already authorized session-owned process cannot
    # launch new effects; terminal_job enforces session ownership itself.
    if name in (
        "session_recall",
        "session_recall_window",
        "list_agents",
        "harness_status",
        "terminal_job",
        "ask_user",
        "tool_load",
    ):
        return {"operation": "context.read", "targets": []}
    # Unknown/extensible tools: declared mutating effects become approval
    # capabilities instead of silent in-process execution. Effect-free tools
    # stay in-process work.
    effects = _declared_effects(name)
    if _MUTATING_EFFECTS.intersection(effects):
        return {
            "operation": f"tool.{name}",
            "targets": [],
            "capabilities": ["mutating-tool", *(f"fx:{e}" for e in effects)],
            # Approval must bind the actual extension arguments too.
            "content": json.dumps(args, sort_keys=True, ensure_ascii=False),
        }
    return {"operation": f"tool.{name}", "targets": []}


def _declared_effects(name: str) -> tuple[str, ...]:
    from machina.tools.base import registry

    tool = registry._tools.get(name)
    return tuple(getattr(tool, "effects", None) or ())


_MUTATING_EFFECTS = frozenset({"fs.write", "exec", "net", "delegate", "rag.write", "memory"})
