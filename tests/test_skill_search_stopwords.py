"""Generic indefinite pronouns must not select a skill by name overlap."""

from machina.skills.registry import skill_registry
from machina.skills.runtime import automatic_skills
from machina.skills.search import normalize_tokens


def test_generic_indefinite_pronouns_are_not_search_tokens():
    for query in (
        "don't build anything, just explain how sites work",
        "review my landing page copy, don't change anything",
    ):
        tokens = normalize_tokens(query)
        assert "anything" not in tokens
        assert "something" not in tokens
        assert "everything" not in tokens
        assert "nothing" not in tokens


def test_exact_name_match_keeps_name_stopwords() -> None:
    skill_registry.load_all(refresh=True)
    extract = [
        s.name
        for s in automatic_skills(skill_registry, "extract the design system from stripe.com")[:1]
    ]
    review = [s.name for s in automatic_skills(skill_registry, "design review this screen")[:1]]
    assert extract == ["design-taste"]
    assert review == ["design-review"]
