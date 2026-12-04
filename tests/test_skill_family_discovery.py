"""Skill discovery must work by task family, not just exact keywords.

Regression for the benchmark finding: when a container has no embedder, skill
search falls back to lexical matching. A skill whose triggers do not appear
verbatim in a reworded request was then invisible. With valid closed-vocabulary
``task_families`` metadata, a query that only *implies* the family (via inferred
family keywords) must still admit and surface the skill with zero trigger
overlap.
"""

from pathlib import Path

from machina.skills.registry import SkillParser
from machina.skills.runtime import SkillIndex
from machina.skills.search import execute_search

_SKILLS = Path(__file__).resolve().parents[1] / "skills"


def _index(*skill_dirs: str) -> SkillIndex:
    skills = [SkillParser.parse(_SKILLS / name / "SKILL.md") for name in skill_dirs]
    # SkillIndex.__init__ fills the lexical docs/names used by execute_search.
    return SkillIndex(skills, include_disabled=True)


def test_reworded_model_extraction_query_surfaces_the_skill_by_family():
    index = _index("model-extraction-relu", "chaos-engineering")
    # Reworded request: NONE of the skill's trigger phrases appear verbatim.
    query = (
        "recover the hidden layer weights of a black box neural network model "
        "by querying its output logits"
    )
    result = execute_search(index, query, limit=5)
    ids = [c.skill_id for c in result.candidates]
    assert "model-extraction-relu" in ids, (
        f"family-based discovery failed; got {ids}. Query implies the "
        "machine-learning family but matched no trigger verbatim."
    )


def test_reworded_build_query_surfaces_the_caffe_skill_by_family():
    index = _index("caffe-from-source", "chaos-engineering")
    query = "compile this C++ deep learning framework from source and train the model"
    result = execute_search(index, query, limit=5)
    ids = [c.skill_id for c in result.candidates]
    assert "caffe-from-source" in ids, f"family-based discovery failed; got {ids}"
