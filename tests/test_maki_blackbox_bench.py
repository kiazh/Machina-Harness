"""Sanity checks for the black-box real-world benchmark catalog."""

from __future__ import annotations

import re

from maki.bench.blackbox import (
    catalog,
    select_tasks,
)


def test_catalog_is_large_unique_and_black_box() -> None:
    tasks = catalog()
    assert len(tasks) >= 60
    ids = [task.id for task in tasks]
    assert len(ids) == len(set(ids))
    categories = {task.category for task in tasks}
    assert {
        "calculator",
        "dialog",
        "settings",
        "finder",
        "discord",
        "browser_read",
        "cookie",
        "files",
        "download",
        "search",
        "app_interact",
        "app_smoke",
    } <= categories
    for task in tasks:
        prompt = task.prompt
        assert prompt and prompt == prompt.strip()
        # Prompts must not leak selectors, accessibility refs, or coordinates.
        assert not re.search(r"@s\w+:e\d+", prompt)
        assert not re.search(r"\b(?:x|y)\s*=\s*\d", prompt, re.I)
        assert not re.search(r"\b(?:selector|css|ref_id|coordinate|pixel)\b", prompt, re.I)


def test_calculator_results_match_their_prompts_and_are_unique() -> None:
    tasks = [task for task in catalog() if task.category == "calculator"]
    assert len(tasks) >= 15
    expected_values = [task.params["expected"] for task in tasks]
    assert len(expected_values) == len(set(expected_values))
    for task in tasks:
        spoken = re.search(r"(?:compute|work out|calculate) (.+?)(?:\.\s| and tell)", task.prompt)
        assert spoken, task.prompt
        expression = (
            spoken.group(1)
            .replace(" times ", "*")
            .replace(" divided by ", "/")
            .replace(" plus ", "+")
            .replace(" minus ", "-")
        )
        # The calculator expressions are plain arithmetic with safe characters.
        assert re.fullmatch(r"[0-9+\-*/. ]+", expression), expression
        value = eval(expression, {"__builtins__": {}}, {})  # noqa: S307
        result = value if isinstance(value, int) else round(value, 6)
        if isinstance(result, float) and result.is_integer():
            result = int(result)
        expected = task.params["expected"]
        assert str(result) == expected or f"{float(result):g}" == expected


def test_select_tasks_filters_categories_and_limits_per_category() -> None:
    tasks = catalog()
    selected = select_tasks(tasks, categories=["calculator", "dialog"], max_per_category=2)
    assert len(selected) == 4
    assert {task.category for task in selected} == {"calculator", "dialog"}
    only = select_tasks(tasks, task_ids=["settings-appearance", "finder-downloads-count"])
    assert [task.id for task in only] == ["settings-appearance", "finder-downloads-count"]
