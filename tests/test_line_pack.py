"""Whole-line-or-pointer packing: no cut lines, exact pointer round-trip."""

from __future__ import annotations

from machina.core.line_pack import (
    LinePointer,
    pack_lines,
    parse_pointer,
    pointer_line,
    truncate_lines_safe,
)


def test_every_emitted_content_line_is_whole() -> None:
    lines = ["short", "x" * 400, "another short line"]
    packed = pack_lines(
        lines,
        120,
        pointer_for=lambda line: LinePointer("artifact", "abc", 0, len(line)),
    )
    for line in packed.text.splitlines():
        if line.startswith("[machina pointer:"):
            continue
        assert line in lines


def test_pointer_round_trip_recovers_exact_span() -> None:
    source = "alpha\n" + ("beta " * 100) + "\ngamma"
    beta = source.splitlines()[1]
    packed = pack_lines(
        source.splitlines(),
        120,
        pointer_for=lambda line: LinePointer(
            "artifact",
            "00000000-0000-0000-0000-000000000001",
            source.find(line),
            source.find(line) + len(line),
        ),
    )
    pointer_line_text = next(
        line for line in packed.text.splitlines() if line.startswith("[machina pointer:")
    )
    pointer = parse_pointer(pointer_line_text)
    assert pointer is not None
    assert pointer.kind == "artifact"
    assert pointer.identifier.startswith("00000000")
    assert source[pointer.char_start : pointer.char_end] == beta
    assert beta not in packed.text
    assert packed.omitted == 0


def test_budget_is_never_exceeded_and_omissions_are_counted() -> None:
    lines = [f"line-{index}" for index in range(100)]
    packed = pack_lines(lines, 40)
    assert len(packed.text) <= 40
    assert packed.omitted > 0
    assert packed.kept + packed.omitted == len(lines)


def test_disclosure_is_not_cut() -> None:
    text = "\n".join(f"line {index}" for index in range(20))
    result = truncate_lines_safe(text, 60, disclosure="[more lines retained elsewhere]")
    assert len(result) <= 60
    for line in result.splitlines():
        assert line in text.splitlines() or line == "[more lines retained elsewhere]"


def test_pointer_line_is_stable() -> None:
    pointer = LinePointer("artifact", "abc", 12, 34)
    assert pointer_line(pointer) == "[machina pointer: artifact=abc chars=12-34]"


def test_reducer_view_never_emits_a_cut_source_line() -> None:
    from machina.core.reducers import reduce_tool_result

    source = "\n".join(f"2026-01-01 INFO request {index} " + "detail " * 60 for index in range(40))
    result = reduce_tool_result(
        source,
        budget_chars=900,
        artifact_id="00000000-0000-0000-0000-000000000001",
    )
    assert result.changed
    source_lines = set(source.splitlines())
    for line in result.output.splitlines():
        if line.startswith("[machina view:") or line.startswith("[machina pointer:"):
            continue
        if line.startswith("x") or line.startswith("[logs]"):
            continue
        assert line in source_lines
    assert "[machina pointer:" in result.output


def test_assembler_preview_never_emits_a_cut_line() -> None:
    from machina.core.assembler import PromptAssembler

    result = "\n".join(f"row {index} " + "value " * 50 for index in range(80))
    rendered = PromptAssembler()._compress_chunk(
        {
            "type": "tool_call",
            "payload": {
                "tool": "compute",
                "result": result,
                "artifact_handle": "00000000-0000-0000-0000-000000000001",
            },
        },
        hot=True,
    )
    for line in rendered.splitlines():
        if (
            line.startswith("  -> ")
            or line.startswith("  [artifact")
            or line.startswith("[machina pointer:")
        ):
            continue
        assert line in result.splitlines() or line.startswith("[tool_call]")
