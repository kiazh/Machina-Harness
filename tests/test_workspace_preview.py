"""Workspace side-pane preview: text, Markdown, images and refusals."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from types import SimpleNamespace

import pytest

from machina.workspace.models import WorkspaceError
from machina.workspace.service import WorkspaceService

# 1x1 transparent PNG.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


def _service(root: Path) -> WorkspaceService:
    service = WorkspaceService()
    service.open(str(root), trust=False)
    return service


def test_markdown_preview_returns_text_and_kind(tmp_path: Path) -> None:
    target = tmp_path / "plans" / "PLAN.md"
    target.parent.mkdir()
    target.write_text("# Plan\n\n$x^2$ renders as x².\n", encoding="utf-8")
    result = _service(tmp_path).preview(target.as_uri())
    assert result["kind"] == "markdown"
    assert result["name"] == "PLAN.md"
    assert "$x^2$" in result["text"]
    assert result["mime"].startswith("text/markdown")


def test_image_preview_returns_base64_and_mime(tmp_path: Path) -> None:
    target = tmp_path / "shot.png"
    target.write_bytes(PNG)
    result = _service(tmp_path).preview(target.as_uri())
    assert result["kind"] == "image"
    assert result["mime"] == "image/png"
    assert base64.b64decode(result["base64"]) == PNG
    assert result["sizeBytes"] == len(PNG)


def test_binary_preview_is_an_honest_fallback(tmp_path: Path) -> None:
    target = tmp_path / "blob.bin"
    target.write_bytes(b"\x00\x01\x02")
    result = _service(tmp_path).preview(target.as_uri())
    assert result["kind"] == "binary"
    assert "refusing" in result["message"].lower()


def test_workspace_preview_rpc_requires_the_open_workspace_binding(tmp_path: Path) -> None:
    from machina.gateway.features.workspace import workspace_preview

    target = tmp_path / "PLAN.md"
    target.write_text("# Plan\n", encoding="utf-8")
    service = _service(tmp_path)
    gw = SimpleNamespace(workspace_service=service)
    result = asyncio.run(
        workspace_preview(
            gw,
            {"workspaceId": service.workspace_id, "uri": target.as_uri()},
        )
    )
    assert result["kind"] == "markdown"
    assert result["name"] == "PLAN.md"


def test_preview_refuses_paths_outside_the_workspace(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside-preview.txt"
    outside.write_text("secret\n", encoding="utf-8")
    with pytest.raises(WorkspaceError):
        _service(tmp_path).preview(outside.as_uri())


def _bmp_bytes() -> bytes:
    from io import BytesIO

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (8, 8), "red").save(buffer, format="BMP")
    return buffer.getvalue()


def _blank_pdf(pages: int = 1) -> bytes:
    from io import BytesIO

    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_latex_preview_returns_kind_and_embedded_images(tmp_path: Path) -> None:
    (tmp_path / "figure.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20">'
        '<rect width="20" height="20" fill="blue"/></svg>',
        encoding="utf-8",
    )
    target = tmp_path / "paper.tex"
    target.write_text(
        "\\section{Intro}\nInline $x^2$.\n\\includegraphics{figure.svg}\n",
        encoding="utf-8",
    )
    result = _service(tmp_path).preview(target.as_uri())
    assert result["kind"] == "latex"
    assert result["languageId"] == "latex"
    assert result["images"][0]["source"] == "figure.svg"
    assert result["images"][0]["mime"] == "image/png"


def test_markdown_preview_includes_local_images_and_skips_traversal(tmp_path: Path) -> None:
    (tmp_path / "shot.bmp").write_bytes(_bmp_bytes())
    outside = tmp_path.parent / "outside-preview.png"
    outside.write_bytes(PNG)
    target = tmp_path / "PLAN.md"
    target.write_text(
        "![shot](shot.bmp)\n![secret](../outside-preview.png)\n",
        encoding="utf-8",
    )
    result = _service(tmp_path).preview(target.as_uri())
    assert result["kind"] == "markdown"
    assert len(result["images"]) == 1
    assert result["images"][0]["path"] == "shot.bmp"
    assert result["images"][0]["mime"] == "image/png"


def test_scanned_pdf_preview_renders_the_first_page_as_png(tmp_path: Path) -> None:
    target = tmp_path / "scan.pdf"
    target.write_bytes(_blank_pdf())
    result = _service(tmp_path).preview(target.as_uri())
    assert result["kind"] == "pdf"
    assert result["mime"] == "image/png"
    assert result["page"] == 0
    assert result["pages"] == 1
    assert base64.b64decode(result["base64"])[:8] == b"\x89PNG\r\n\x1a\n"


def test_pdf_preview_renders_the_requested_page(tmp_path: Path) -> None:
    target = tmp_path / "scan.pdf"
    target.write_bytes(_blank_pdf(pages=2))
    result = _service(tmp_path).preview(target.as_uri(), page=1)
    assert result["kind"] == "pdf"
    assert result["page"] == 1
    assert result["pages"] == 2
    assert base64.b64decode(result["base64"])[:8] == b"\x89PNG\r\n\x1a\n"


def test_workspace_preview_rpc_forwards_the_requested_pdf_page(tmp_path: Path) -> None:
    from machina.gateway.features.workspace import workspace_preview

    target = tmp_path / "scan.pdf"
    target.write_bytes(_blank_pdf(pages=2))
    service = _service(tmp_path)
    gw = SimpleNamespace(workspace_service=service)
    result = asyncio.run(
        workspace_preview(
            gw,
            {"workspaceId": service.workspace_id, "uri": target.as_uri(), "page": 1},
        )
    )
    assert result["kind"] == "pdf"
    assert result["page"] == 1
    assert result["pages"] == 2
