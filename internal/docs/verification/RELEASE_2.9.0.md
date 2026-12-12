# Machina 2.9.0

Type-aware preview for the workspace viewer.

## PDFs, images, Markdown and LaTeX

The right-side viewer now opens the file type instead of always reading it as
text:

- **Markdown** renders headings, lists, tables, task lists, code and inline or
  display math. Local images referenced from the document render inline.
- **LaTeX** renders sections, lists, equations, verbatim blocks and
  `\includegraphics` images as terminal-friendly text. Inline and display math
  use Unicode.
- **PDFs** keep extracted text when a text layer exists; scanned pages render
  as page images. `[` and `]` move between pages.
- **Images** render through the terminal image protocol. PNG, JPEG, GIF and
  WebP pass through; BMP, ICO, TIFF and AVIF convert to PNG with Pillow; SVG
  renders with resvg.

Opening a previewable file from the explorer shows the rendered view. Press
`e` to switch to the source editor, `o` to open externally, and `esc` to close.
Quick Open still opens text documents in the editor.

## Dependencies

Pillow, pypdfium2 and resvg-py are now core dependencies. The preview service
degrades honestly when a renderer is unavailable rather than guessing.

## Verification

- Backend: 2070 passed, 125 skipped.
- UI: 1489 passed, 6 skipped.
- Architecture ratchet clean.
- Ruff, TypeScript, ESLint clean.
- Reproducible launcher and setup-source builds verified.

## Install

```bash
npm install -g machina-harness
machina
```

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions.
