"""Bounded workspace selection for hosted/mobile sessions.

Sessions may pin a working directory in ``state["desktop_workspace_root"]``
(the same field the desktop UI uses). A remote client must not be able to
point that pin at an arbitrary host directory: hosted selection is a relative
folder inside the configured workspace root, with symlink/``..`` escapes
resolved and checked before anything is persisted.
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["normalize_hosted_workspace"]


def normalize_hosted_workspace(
    raw: str | None,
    *,
    base: Path | None = None,
    allow_absolute: bool = False,
) -> str | None:
    """Return a safe relative workspace pin (or ``None`` for the root default).

    Raises ``ValueError`` with a user-facing message for anything outside the
    host workspace root, missing folders, or malformed input.
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text in {".", "./"}:
        return None
    if "\x00" in text or "\n" in text or "\r" in text:
        raise ValueError("workspace must be a single folder name without control characters")
    if len(text) > 500:
        raise ValueError("workspace is too long (max 500 characters)")

    if base is None:
        from machina.core.execution_context import configured_workspace

        root = configured_workspace().resolve()
    else:
        root = base.expanduser().resolve()
    candidate = Path(text).expanduser()
    if candidate.is_absolute():
        if not allow_absolute:
            raise ValueError("workspace must be a relative folder inside the host workspace")
        resolved = candidate.resolve()
    else:
        parts = candidate.parts
        if any(part == ".." for part in parts):
            raise ValueError("workspace must stay inside the host workspace")
        resolved = (root / candidate).resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        raise ValueError("workspace must stay inside the host workspace") from None
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError("workspace folder does not exist on the host")
    if resolved == root:
        return None
    return resolved.relative_to(root).as_posix()
