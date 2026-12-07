"""Generic indefinite pronouns must not select a skill by name overlap."""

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
