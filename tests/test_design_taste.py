"""Deterministic taste derivation and design-taste skill routing (zero tokens)."""

from __future__ import annotations

from machina.skills.registry import skill_registry
from machina.skills.runtime import automatic_skills, search_skills
from machina.tools.design_rules import derive_taste, design_map

# A Linear-like system: near-black background, gray text, one font many weights,
# 6px radius, inset border-as-depth, short eased motion.
_LINEAR = {
    "page_background": "rgb(8, 9, 10)",
    "page_text": "rgb(247, 248, 248)",
    "backgrounds": [
        {"value": "rgb(8, 9, 10)", "count": 40},
        {"value": "rgba(255, 255, 255, 0.05)", "count": 10},
    ],
    "text_colors": [
        {"value": "rgb(247, 248, 248)", "count": 50},
        {"value": "rgb(150, 150, 150)", "count": 20},
    ],
    "fonts": [{"value": "Inter, sans-serif", "count": 60}],
    "font_weights": [
        {"value": "400", "count": 30},
        {"value": "510", "count": 15},
        {"value": "590", "count": 8},
    ],
    "radii": [{"value": "6px", "count": 20}],
    "shadows": [{"value": "rgb(35, 37, 42) 0px 0px 0px 1px inset", "count": 12}],
    "transitions": [{"value": "160ms cubic-bezier(0.25, 0.46, 0.45, 0.94)", "count": 9}],
    "border_colors": [{"value": "rgb(35, 37, 42)", "count": 14}],
}


def test_taste_is_deterministic_and_grounded() -> None:
    taste = derive_taste(_LINEAR)
    names = [p["principle"] for p in taste["principles"]]
    assert any("RESTRAINT" in n and "neutrals" in n for n in names), names
    assert any("FLAT" in n for n in names), names
    assert any("hierarchy by weight" in n for n in names), names
    # Every principle must cite evidence (a counted value), never float free.
    for p in taste["principles"]:
        assert p["evidence"] and p["trade_off"] and p["trigger"] and p["decision"]
    # Deterministic: same input, same output.
    assert derive_taste(_LINEAR) == taste


def test_spacing_and_type_scale_rules_fire_on_evidence() -> None:
    system = {
        "gaps": [
            {"value": "8px", "count": 30},
            {"value": "16px", "count": 20},
            {"value": "24px", "count": 10},
        ],
        "font_sizes": [
            {"value": "14px", "count": 40},
            {"value": "16px", "count": 30},
            {"value": "24px", "count": 10},
            {"value": "48px", "count": 4},
        ],
    }
    names = [p["principle"] for p in derive_taste(system)["principles"]]
    assert any("RHYTHM" in n for n in names), names
    assert any("type scale" in n for n in names), names


def test_system_merges_multiple_pages_and_counts_them() -> None:
    from machina.tools.design_extract import _system

    page_a = {
        "pageBackground": "rgb(8, 9, 10)",
        "pageColor": "rgb(247, 248, 248)",
        "sampled": 50,
        "values": {"bg": ["rgb(8, 9, 10)"] * 10, "radius": ["6px"] * 5},
    }
    page_b = {
        "pageBackground": "rgb(8, 9, 10)",
        "pageColor": "rgb(247, 248, 248)",
        "sampled": 40,
        "values": {"bg": ["rgb(8, 9, 10)"] * 8, "radius": ["6px"] * 3},
    }
    system = _system([page_a, page_b])
    assert system["pages_analyzed"] == 2
    assert system["sampled_elements"] == 90
    # The shared background is counted across both pages (10 + 8).
    assert system["backgrounds"][0] == {"value": "rgb(8, 9, 10)", "count": 18}


def test_no_false_principle_on_an_empty_system() -> None:
    taste = derive_taste(
        {"page_background": "", "page_text": "", "backgrounds": [], "text_colors": []}
    )
    assert taste["principles"] == []
    assert taste["sharpest"] == ""


def test_accent_restraint_does_not_fire_on_a_colorful_site() -> None:
    colorful = {
        "backgrounds": [{"value": "rgb(10, 10, 10)", "count": 30}],
        "text_colors": [
            {"value": "rgb(255, 80, 120)", "count": 20},  # pink — a real accent
            {"value": "rgb(80, 160, 255)", "count": 18},  # blue
            {"value": "rgb(240, 240, 240)", "count": 15},
        ],
    }
    names = [p["principle"] for p in derive_taste(colorful)["principles"]]
    assert not any("neutrals" in n for n in names), "restraint must not fire with real accents"


def test_design_map_summarizes_one_value_per_role() -> None:
    m = design_map(_LINEAR)
    assert m["font"] == "Inter"
    assert m["radius"] == "6px"
    assert m["background"] == "rgb(8, 9, 10)"


def test_design_taste_skill_loads_with_bound_sections() -> None:
    skill_registry.load_all(refresh=True)
    skill = skill_registry.get("design-taste")
    assert skill is not None
    assert skill.skill_metadata is not None
    assert "design-extraction" in skill.skill_metadata.task_families
    # Every declared section must bind to a real heading (reliability gate).
    assert all(section.anchor is not None for section in skill.skill_metadata.sections)


def test_explicit_design_queries_route_to_the_skill() -> None:
    skill_registry.load_all(refresh=True)
    # On phrasing that is unambiguously about extracting/cloning a design,
    # design-taste is the top deterministic pick.
    for query in ("clone the look of this site", "extract the design system from stripe.com"):
        top = [s.name for s in automatic_skills(skill_registry, query)[:1]]
        assert top == ["design-taste"], (query, top)
    # On a query that also names the web domain, a domain-named skill may rank
    # first on exact-name — that is correct — but design-taste must still be
    # auto-disclosed (in the delivered set the agent sees), not dropped.
    disclosed = [
        s.name for s in automatic_skills(skill_registry, "reverse engineer this website design")
    ]
    assert "design-taste" in disclosed, disclosed
    result = search_skills(skill_registry, "get me the design taste of linear", limit=5)
    assert "design-taste" in {c.skill_id for c in result.candidates}
