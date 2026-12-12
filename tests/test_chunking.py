"""Structural chunking: line-safe spans, heading paths, and whole fences."""

from __future__ import annotations

from machina.core.chunking import chunk_text, heading_path_text


def test_chunks_are_exact_line_safe_spans() -> None:
    text = "\n".join(f"line {index} " + "x" * 180 for index in range(80))
    chunks = chunk_text(text, target_chars=800, hard_max_chars=1600)
    assert chunks
    for chunk in chunks:
        assert text[chunk.char_start : chunk.char_end] == chunk.content
        assert chunk.content.endswith("\n") or chunk.char_end == len(text)
        assert chunk.content.count("\n") >= 1
    assert sum(chunk.size for chunk in chunks) >= len(text) - 1


def test_markdown_heading_path_is_preserved() -> None:
    text = "# Guide\n\nIntro line.\n\n## Install\n\nRun the installer.\n\n### Linux\n\nUse apt.\n"
    chunks = chunk_text(text, target_chars=80, hard_max_chars=160)
    by_heading = {heading_path_text(chunk.heading_path): chunk for chunk in chunks}
    assert "Guide" in by_heading
    assert "Guide > Install" in by_heading
    assert "Guide > Install > Linux" in by_heading
    assert by_heading["Guide > Install > Linux"].content.strip().endswith("Use apt.")


def test_fenced_block_is_not_split_when_it_fits_the_hard_bound() -> None:
    body = "\n".join(f"print({index})" for index in range(40))
    text = f"# Code\n\n```python\n{body}\n```\n\nAfter the fence.\n"
    chunks = chunk_text(text, target_chars=120, hard_max_chars=1200)
    fence_chunk = next(chunk for chunk in chunks if "```python" in chunk.content)
    assert "```python" in fence_chunk.content
    assert "```" in fence_chunk.content.split("```python", 1)[1]
    assert "print(39)" in fence_chunk.content


def test_oversized_fence_splits_at_lines_without_truncation() -> None:
    body = "\n".join(f"value_{index} = {index}" for index in range(400))
    text = f"```\n{body}\n```\n"
    chunks = chunk_text(text, target_chars=200, hard_max_chars=400)
    assert len(chunks) > 1
    joined = "".join(chunk.content for chunk in chunks)
    assert joined == text
    for chunk in chunks:
        assert all(line in text for line in chunk.content.splitlines())


def test_single_huge_line_is_its_own_chunk_not_cut() -> None:
    line = "a" * 5000
    chunks = chunk_text(line, target_chars=100, hard_max_chars=200)
    assert len(chunks) == 1
    assert chunks[0].content == line
