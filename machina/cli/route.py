"""Token-free capability routing preview."""

from __future__ import annotations

import json

import typer

from machina.core.capability_router import route_prompt


def route(
    prompt: str = typer.Argument(..., help="Prompt to classify"),
    json_output: bool = typer.Option(False, "--json", help="Emit the full decision"),
) -> None:
    """Show the deterministic playbook/tool route for a prompt."""
    decision = route_prompt(prompt)
    if json_output:
        typer.echo(json.dumps(decision.to_dict(), indent=2))
        return
    line = (
        f"class={decision.task_class} playbook={decision.playbook or '-'} "
        f"scope={decision.scope} confidence={decision.confidence:.2f} "
        f"ambiguous={'yes' if decision.ambiguous else 'no'}"
    )
    typer.echo(line)
    typer.echo("tools=" + (", ".join(decision.tools) or "-"))
    typer.echo("skills=" + (", ".join(decision.skills) or "-"))
    typer.echo(f"agent={decision.agent}")
    if decision.clarify:
        typer.echo("clarify=" + decision.clarify)
