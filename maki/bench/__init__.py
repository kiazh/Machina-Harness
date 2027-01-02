"""Maki real-cursor dexterity, Paint fidelity, and OSWorld benchmarks (see README.md)."""

from maki.bench.osworld_adapter import (
    OSWorldRunResult,
    OSWorldTask,
    evaluate_postcondition,
    load_osworld_tasks,
    render_osworld_markdown,
    run_osworld_suite,
)
from maki.bench.paint_verify import SCENE_SPECS, parse_paint_trace, verify_paint_artifact

__all__ = [
    "OSWorldRunResult",
    "OSWorldTask",
    "SCENE_SPECS",
    "evaluate_postcondition",
    "load_osworld_tasks",
    "parse_paint_trace",
    "render_osworld_markdown",
    "run_osworld_suite",
    "verify_paint_artifact",
]
