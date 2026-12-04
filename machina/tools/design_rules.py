"""Deterministic taste rules over an extracted design system (zero model tokens).

Given the frequency-ranked token set from :mod:`machina.tools.design_extract`,
these pure functions derive the *why* behind the tokens — principles and
trade-offs — the way senlindesign/taste and pbakaus/impeccable do, but as
if/then heuristics over measured values rather than a model pipeline. Each
principle names a trigger, a decision, the evidence that supports it, and the
trade-off it accepts, so an agent can make the right call on a page it has not
seen instead of copying numbers.

Nothing here calls a provider. Every claim is grounded in a counted value.
"""

from __future__ import annotations

import re
from typing import Any

_RGB = re.compile(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)")


def _rgb(value: str) -> tuple[int, int, int] | None:
    match = _RGB.search(value or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _is_grayish(value: str, *, tolerance: int = 12) -> bool:
    """True when r≈g≈b — a gray/near-neutral, not a brand color."""
    rgb = _rgb(value)
    if rgb is None:
        return False
    r, g, b = rgb
    return max(r, g, b) - min(r, g, b) <= tolerance


def _top(rows: list[dict[str, Any]]) -> str:
    return str(rows[0]["value"]) if rows else ""


def _principle(
    name: str, trigger: str, decision: str, evidence: str, trade_off: str
) -> dict[str, str]:
    return {
        "principle": name,
        "trigger": trigger,
        "decision": decision,
        "evidence": evidence,
        "trade_off": trade_off,
    }


def _accent_restraint(system: dict[str, Any]) -> dict[str, str] | None:
    """Brand lives in neutrals, not color — when accent candidates are all gray."""
    colors = system.get("text_colors", []) + system.get("backgrounds", [])
    candidates = [row for row in colors if row.get("value")]
    if len(candidates) < 3:
        return None
    gray = [row for row in candidates if _is_grayish(str(row["value"]))]
    if len(gray) / len(candidates) < 0.85:
        return None
    return _principle(
        "Brand lives in neutrals, not color — RESTRAINT",
        "Deciding whether to introduce an accent color.",
        "Don't. Carry emphasis with weight, size and spacing on near-neutral tones.",
        f"{len(gray)} of {len(candidates)} dominant colors are grays/near-neutrals.",
        "Can't differentiate tiers by hue; hierarchy comes from weight and scale alone.",
    )


def _flat_depth(system: dict[str, Any]) -> dict[str, str] | None:
    """1px border instead of shadow — flat depth language."""
    shadows = system.get("shadows", [])
    borders = system.get("border_colors", [])
    inset = any("inset" in str(row.get("value", "")) for row in shadows)
    if borders and (not shadows or inset):
        return _principle(
            "Depth from borders, not drop shadows — FLAT",
            "Separating a surface from its background.",
            "Use a 1px border or inset line, not a floating drop shadow.",
            (
                f"{len(borders)} border color(s) in use"
                + (" and shadows are inset, not cast" if inset else " with no cast shadows")
                + "."
            ),
            "Less literal elevation; the interface reads as paper, not stacked cards.",
        )
    return None


def _type_hierarchy(system: dict[str, Any]) -> dict[str, str] | None:
    """Hierarchy by weight when the font family is near-singular."""
    fonts = system.get("fonts", [])
    weights = system.get("font_weights", [])
    if len(fonts) <= 2 and len(weights) >= 3:
        primary = _top(fonts).split(",")[0].strip().strip('"')
        used = ", ".join(str(row["value"]) for row in weights[:4])
        return _principle(
            "One family, many weights — hierarchy by weight",
            "Establishing visual hierarchy across headings and body.",
            f"Stay in {primary or 'one family'} and vary weight, not typeface.",
            f"{len(fonts)} font family(ies); weights in use: {used}.",
            "No typographic contrast from mixing faces; relies on a good weight range.",
        )
    return None


def _tight_radius(system: dict[str, Any]) -> dict[str, str] | None:
    """A single small radius signals a crisp, technical system."""
    radii = system.get("radii", [])
    if not radii:
        return None
    top = _top(radii)
    px = re.search(r"(\d+)px", top)
    if px and int(px.group(1)) <= 8:
        return _principle(
            "Small, consistent corner radius — CRISP",
            "Choosing corner rounding for surfaces and controls.",
            f"Use one small radius ({top}) everywhere, not soft pills.",
            f"The dominant radius is {top} across {radii[0]['count']} elements.",
            "Reads precise/technical rather than friendly/soft; pills would feel off-system.",
        )
    return None


def _motion_restraint(system: dict[str, Any]) -> dict[str, str] | None:
    """Short, eased transitions — quiet motion."""
    transitions = system.get("transitions", [])
    if not transitions:
        return None
    top = _top(transitions)
    ms = re.search(r"([\d.]+)s", top)
    if ms and float(ms.group(1)) <= 0.3:
        return _principle(
            "Quiet, short motion — RESTRAINT",
            "Deciding how interactive elements should animate.",
            f"Keep transitions short and eased ({top.split(',')[0]}), not bouncy.",
            f"The dominant transition is ~{top}.",
            "No playful spring/overshoot; motion is feedback, not personality.",
        )
    return None


def _spacing_rhythm(system: dict[str, Any]) -> dict[str, str] | None:
    """A small set of repeated gaps signals a spacing scale, not ad-hoc padding."""
    gaps = system.get("gaps", [])
    if len(gaps) < 2:
        return None
    distinct = len(gaps)
    top = ", ".join(str(row["value"]) for row in gaps[:4])
    if distinct <= 6:
        return _principle(
            "A spacing scale, not ad-hoc gaps — RHYTHM",
            "Choosing spacing between and inside sections.",
            f"Reuse a small set of gap values ({top}); don't invent one-off spacing.",
            f"Layout repeats {distinct} gap value(s) rather than scattering many.",
            "Less pixel-level freedom per component; the page reads evenly spaced.",
        )
    return None


def _type_scale(system: dict[str, Any]) -> dict[str, str] | None:
    """A wide, ordered font-size set signals a deliberate type scale."""
    sizes = system.get("font_sizes", [])
    pxs = []
    for row in sizes:
        match = re.search(r"([\d.]+)px", str(row.get("value", "")))
        if match:
            pxs.append(float(match.group(1)))
    if len(pxs) >= 4:
        spread = max(pxs) - min(pxs)
        if spread >= 20:
            return _principle(
                "A deliberate type scale — CONTRAST",
                "Sizing headings against body text.",
                "Use a wide, stepped size range so hierarchy is obvious at a glance.",
                f"{len(pxs)} sizes spanning {min(pxs):.0f}-{max(pxs):.0f}px.",
                "More tokens to maintain; hierarchy leans on size, not just weight.",
            )
    return None


_RULES = (
    _accent_restraint,
    _flat_depth,
    _type_hierarchy,
    _type_scale,
    _tight_radius,
    _spacing_rhythm,
    _motion_restraint,
)


def design_map(system: dict[str, Any]) -> dict[str, str]:
    """The concrete token summary (the 'what'), one readable value per role."""
    return {
        "background": str(system.get("page_background", "")),
        "text": str(system.get("page_text", "")),
        "surface": _top(system.get("backgrounds", [])),
        "font": _top(system.get("fonts", [])).split(",")[0].strip().strip('"'),
        "radius": _top(system.get("radii", [])),
        "shadow": _top(system.get("shadows", [])),
        "transition": _top(system.get("transitions", [])),
    }


def derive_taste(system: dict[str, Any]) -> dict[str, Any]:
    """Derive the full taste DNA (map + principles) from a design system.

    Pure and deterministic: the same token set always yields the same taste.
    Returns ``{"map": {...}, "principles": [...], "sharpest": "..."}``.
    """
    principles = [rule(system) for rule in _RULES]
    principles = [p for p in principles if p is not None]
    sharpest = principles[0]["principle"] if principles else ""
    return {
        "map": design_map(system),
        "principles": principles,
        "sharpest": sharpest,
    }


__all__ = ["derive_taste", "design_map"]
