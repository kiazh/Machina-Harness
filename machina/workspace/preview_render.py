"""Bounded rasterization helpers for workspace previews.

The terminal can place PNG/JPEG/GIF/WebP directly. Everything else is
converted to a bounded PNG here so the preview pane never sends a format the
terminal protocol cannot place. PDFs are rendered with PDFium.
"""

from __future__ import annotations

import io

NATIVE_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
SVG_SUFFIXES = frozenset({".svg"})
MAX_EMBEDDED_IMAGE_EDGE = 2000
MAX_PDF_IMAGE_EDGE = 1600


def _bounded_png(data: bytes) -> bytes | None:
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            has_alpha = "A" in image.getbands() or image.mode in {"P", "LA"}
            converted = image.convert("RGBA" if has_alpha else "RGB")
            converted.thumbnail(
                (MAX_EMBEDDED_IMAGE_EDGE, MAX_EMBEDDED_IMAGE_EDGE),
                Image.Resampling.LANCZOS,
            )
            out = io.BytesIO()
            converted.save(out, format="PNG")
            return out.getvalue()
    except Exception:
        return None


def convert_image(data: bytes, *, mime: str, suffix: str) -> tuple[str, bytes] | None:
    """Return terminal-ready ``(mime, bytes)`` or None when conversion fails."""
    if mime in NATIVE_IMAGE_MIMES:
        return mime, data
    if suffix in SVG_SUFFIXES:
        try:
            import resvg_py
        except ImportError:
            return None
        try:
            png = resvg_py.svg_to_bytes(svg_string=data.decode("utf-8", "replace"))
        except Exception:
            return None
        bounded = _bounded_png(png)
        return ("image/png", bounded) if bounded else None
    bounded = _bounded_png(data)
    return ("image/png", bounded) if bounded else None


def render_pdf_page(data: bytes, page: int = 0) -> tuple[bytes | None, int, int, str]:
    """Render one PDF page to PNG.

    Returns ``(png, page_count, page_index, message)``. The page index is
    clamped into range; a missing renderer is an honest message, not a crash.
    """
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return None, 0, 0, "PDF page rendering is unavailable; press o to open it externally."
    try:
        document = pdfium.PdfDocument(data)
    except Exception as error:
        return None, 0, 0, f"Could not open PDF ({type(error).__name__})."
    try:
        pages = len(document)
        if pages <= 0:
            return None, 0, 0, "This PDF has no pages."
        index = max(0, min(int(page), pages - 1))
        pdf_page = document[index]
        width, height = pdf_page.get_size()
        scale = min(2.0, MAX_PDF_IMAGE_EDGE / max(float(width), float(height), 1.0))
        bitmap = pdf_page.render(scale=max(scale, 0.1))
        image = bitmap.to_pil()
        out = io.BytesIO()
        image.save(out, format="PNG")
        return out.getvalue(), pages, index, ""
    except Exception as error:
        return None, 0, 0, f"Could not render PDF page ({type(error).__name__})."
    finally:
        document.close()
