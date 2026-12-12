# Self-knowledge answers

Questions about Machina itself should not turn into source-file exploration or a
read-only/verification disclaimer. They are answered from the canonical catalog.

## Detection

`machina.core.self_query.is_self_knowledge_question` is a token-free regex
classifier for prompts such as:

- "What is Machina?"
- "What can you do?"
- "What is every feature it has?"
- "List your tools and providers"
- "Tell me about yourself"
- "How do you work?"

Ordinary engineering prompts containing "feature" or "you" do not match.

## Prompt

When a self-knowledge question is detected, `build_capability_section` uses the
full `capability_context` instead of the compact pointer:

- Every feature group from `self_knowledge.FEATURES`.
- The generated capability index: surfaces, mechanisms, tools, providers,
  vocabularies, and the currently offered tools.
- The live session/configuration flags.
- One direct instruction: answer from the brief; do not inspect source files,
  page docs, call tools to discover its own features, or add a read-only or
  verification disclaimer.

`capability_router.route_prompt` returns `self_knowledge=True`, no playbook, no
tools, no ambiguity, and no clarification for the same prompts. This prevents the
repair/verification path from firing.

Normal prompts keep the compact ~500-character orientation and `harness_catalog`
for on-demand detail, so the full feature manual is not paid on every turn.

## Verification

`tests/test_self_knowledge.py` covers detection, routing, the full vs compact
prompt section, and the absence of a playbook. `machina/core/capability_catalog.py`
and `tests/test_capability_catalog.py` pin the catalog names to the live
registries.
