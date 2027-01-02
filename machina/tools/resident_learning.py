"""Resident-only tool for Maki's learn-what-you-don't-know loop."""

from __future__ import annotations

from machina.resident import learning
from machina.tools.base import _core_symbol, registry


@registry.register(
    name="resident_learn",
    description=(
        "Recall what Maki already learned, or learn it now from the public web. Call this "
        "FIRST whenever you do not know how to do the operator's request, or a game, app, "
        "procedure, fact, or current detail is missing or uncertain. Do not guess, bluff, "
        "or assume something is unsupported before calling it. It checks saved lessons, "
        "then searches the web, reads real pages, distils a reusable note with steps and "
        "sources, saves it across sessions, and returns it. Use the returned note to answer "
        "or to brief a worker; pass refresh=true for stale or time-sensitive topics."
    ),
    parameters={
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": (
                    "The concrete thing you do not know or need to verify, phrased as a "
                    "search question, e.g. 'How can I play Fortnite on a MacBook?' or "
                    "'How do I set up X on macOS?'"
                ),
            },
            "refresh": {
                "type": "boolean",
                "default": False,
                "description": (
                    "Re-search the web even if a saved note exists. Use for stale notes, "
                    "fast-changing facts, or when the operator says the old answer was wrong."
                ),
            },
        },
        "required": ["question"],
        "additionalProperties": False,
    },
    effects=("net", "memory"),
)
async def resident_learn(question: str, refresh: bool = False) -> str:
    from machina.tools.resident import _resident_session

    await _resident_session()
    try:
        result = await learning.learn(question, refresh=bool(refresh))
    except learning.LearningError as error:
        raise _core_symbol("machina.core.exceptions", "ToolError")(str(error)) from None
    return learning.format_result(result)


registry.declare_effects({"resident_learn": ("net", "memory")})
