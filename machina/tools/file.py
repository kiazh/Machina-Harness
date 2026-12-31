"""File tools — read_file, write_file, list_files."""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import logging
import os
import secrets
import stat
import tempfile
from collections.abc import Callable
from fnmatch import fnmatch
from itertools import islice
from pathlib import Path

from machina import fsops
from machina.core.config import config
from machina.core.exceptions import ToolError
from machina.tools.base import registry

logger = logging.getLogger(__name__)

# Base directory for all file operations. Defaults to the current working
# directory; override via the machina_home config key.
_BASE_DIR = Path(config.get("machina_home") or os.getcwd()).resolve()
_IMPORT_BASE_DIR = _BASE_DIR
_PRIVATE_PARTS = {".git", ".aws", ".ssh", ".machina", "__pycache__"}
_PRIVATE_FILES = {".env", ".env.local", ".npmrc", ".pypirc", "id_rsa", "id_ed25519"}


def _post_edit_warning(path: Path) -> str:
    """Fast local parse check; never let a checker failure block the write."""
    try:
        from machina.core.post_edit import check_written_file

        return check_written_file(path)
    except Exception:
        return ""


def _private_parts_blocked(parts: tuple[str, ...]) -> bool:
    """Whether any path component names private material (one policy)."""
    lowered = [part.lower() for part in parts]
    if any(part in _PRIVATE_PARTS for part in lowered):
        return True
    return any(
        part in _PRIVATE_FILES or part.startswith(".env.")
        for part in lowered
        if part != ".env.example"
    )


def _base_dir() -> Path:
    from machina.core.execution_context import execution_context

    override = Path(_BASE_DIR) if Path(_BASE_DIR) != _IMPORT_BASE_DIR else None
    return execution_context(workspace_override=override).workspace


def _realpath_inside_base(path: Path) -> Path:
    """Return realpath of *path* or raise if it escapes the base."""
    base = _base_dir()
    try:
        real = Path(os.path.realpath(path)).resolve()
    except OSError:
        real = path.resolve()
    if not real.is_relative_to(base):
        raise ValueError(f"Path '{path}' escapes the allowed base directory")
    return real


def _reject_symlink_components(candidate: Path) -> None:
    """Reject paths whose ancestor chain contains a symlink escaping the base.

    Handles ancestor symlinks, not only the final component (AH-003). Each
    component from the base to the candidate is lstat-checked; if any is a
    symlink, the fully-resolved realpath must still stay inside the base.
    """
    base = _base_dir()
    try:
        rel = candidate.relative_to(base)
    except ValueError:
        raise ValueError(f"Path '{candidate}' escapes the allowed base directory") from None
    cur = base
    for part in rel.parts:
        cur = cur / part
        try:
            if cur.is_symlink():
                # Resolve the full candidate (follows the ancestor link) and
                # require it to stay inside the base.
                _realpath_inside_base(candidate)
                return
        except OSError:
            # Unreadable component: fail closed only if it exists as symlink?
            # lstat failure on missing leaf is fine (new file creation).
            continue


def _verify_fd_matches_path(fd: int, candidate: Path, *, check_base: bool = True) -> None:
    """Verify an opened descriptor still refers to *candidate* (TOCTOU guard).

    Uses fstat dev/ino comparison on POSIX (no /proc needed, so macOS and
    Linux without procfs work — AH-004). Falls back to realpath containment
    when stat info is unavailable (e.g. Windows).
    """
    try:
        st_fd = os.fstat(fd)
        st_path = os.lstat(candidate)
        # If the path is a symlink, O_NOFOLLOW open would already have
        # failed; a mismatch here means the file was swapped.
        import stat as _stat

        if _stat.S_ISLNK(st_path.st_mode):
            raise ValueError(f"Path '{candidate}' is a symlink")
        if (st_fd.st_ino, st_fd.st_dev) != (st_path.st_ino, st_path.st_dev):
            raise ValueError(f"Path '{candidate}' changed during access (TOCTOU)")
    except ValueError:
        raise
    except OSError:
        pass
    if not check_base:
        return
    # Best-effort realpath containment (covers ancestor swaps that keep ino
    # comparison blind on platforms without meaningful ino, e.g. Windows).
    try:
        _realpath_inside_base(candidate)
    except ValueError:
        raise


def _full_mode() -> bool:
    from machina.core.execution_context import execution_context

    return execution_context().mode == "full"


def resolve_path(path: str, *, allow_outside: bool = False, probe: bool = True) -> Path:
    """Resolve *path* relative to the base directory and verify it stays inside.

    In full mode (explicit session grant) with ``allow_outside=True``, absolute
    host paths outside the workspace are permitted — private files
    (.ssh/.aws/.env/credentials) stay blocked everywhere. Returns the
    resolved :class:`~pathlib.Path` on success.

    ``probe=False`` skips the descriptor probe for callers that immediately
    repeat the same regular-file/identity check through
    :func:`_open_secure_read` (``read_file``, ``search_files``) or that only
    classify directory entries (``list_files``). Containment, private-name,
    and symlink-canonicalization policy still always run.
    """
    base = _base_dir()
    raw = Path(path)
    if allow_outside and _full_mode() and raw.is_absolute():
        candidate = raw.resolve()
    else:
        # Resolve the candidate path (handles .., symlinks, etc.). A
        # concurrent symlink swap can make realpath fail with EINVAL; that is
        # a refused path, not an internal error.
        try:
            candidate = (base / path).resolve()
        except OSError as error:
            raise ValueError(f"Path '{path}' cannot be resolved safely") from error

        # Ensure the resolved path is within the allowed root
        if not candidate.is_relative_to(base):
            raise ValueError(f"Path '{path}' escapes the allowed base directory '{base}'")

    if not allow_outside or not _full_mode():
        parts = candidate.relative_to(base).parts
    else:
        try:
            parts = candidate.relative_to(base).parts
        except ValueError:
            parts = candidate.parts
    if _private_parts_blocked(parts):
        raise ValueError(f"Path '{path}' is private")

    outside = not candidate.is_relative_to(base)
    if not outside:
        # Ancestor-symlink check (no /proc dependency — AH-004).
        _reject_symlink_components(candidate)

    # Re-stat with O_NOFOLLOW semantics where possible to catch TOCTOU swaps.
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if probe and nofollow and candidate.exists() and not candidate.is_dir():
        # F13: reject non-regular files (FIFO/device/socket) before any
        # blocking open. A writer-less named pipe blocks a plain O_RDONLY
        # open forever, freezing the event loop; the async tool timeout
        # cannot fire while that synchronous open is stuck.
        try:
            st_pre = os.lstat(candidate)
        except OSError as e:
            raise ValueError(f"Path '{path}' is not accessible") from e
        if not stat.S_ISREG(st_pre.st_mode):
            raise ValueError(f"Path '{path}' is not a regular file")
        # Open nonblocking AND re-check the type on the descriptor so a swap
        # between the stat and the open (regular -> FIFO) cannot reintroduce
        # the block. O_NONBLOCK is a no-op for regular files.
        nonblock = getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(candidate, os.O_RDONLY | nofollow | nonblock)
        except OSError as e:
            raise ValueError(f"Path '{path}' is not accessible (symlink?)") from e
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError(f"Path '{path}' is not a regular file")
            # Cross-platform verification: fstat dev/ino match (+ realpath
            # containment for workspace paths; full-mode outside paths skip
            # containment since the broker already authorized them).
            try:
                _verify_fd_matches_path(fd, candidate, check_base=not outside)
            except ValueError as ve:
                raise ValueError(str(ve).replace(str(candidate), path)) from ve
        finally:
            os.close(fd)

    return candidate


def _open_secure_read(candidate: Path, *, check_base: bool = True):
    """Open *candidate* for reading, returning an owned descriptor.

    Uses O_NOFOLLOW where available and verifies the descriptor matches the
    path to close the check-then-open race (AH-003). Callers must os.close
    the fd (or fdopen it, which takes ownership).

    F13: the descriptor is opened nonblocking and must be a regular file, so
    a FIFO/device swapped in after path validation cannot block the caller
    (a writer-less FIFO's blocking O_RDONLY open would freeze the loop).

    Inside-base paths are opened by :func:`_open_read_fd_anchored` — the
    read-path counterpart of the F01 write walk: every component is pinned
    to the previous descriptor, so a concurrently swapped ancestor cannot
    redirect the read outside the base even when the post-open realpath
    re-check races. Paths outside the base (full-mode broker grants) keep
    the documented weaker pathname open.
    """
    if check_base and _dir_fd_supported() and candidate.is_relative_to(_base_dir()):
        fd = _open_read_fd_anchored(candidate, display=str(candidate))
    else:
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = _os_open(candidate, flags)
        except OSError as e:
            raise ValueError(f"Path '{candidate}' is not accessible (symlink?)") from e
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"Path '{candidate}' is not a regular file")
        _verify_fd_matches_path(fd, candidate, check_base=check_base)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    return fd


# Indirection for deterministic race tests (swap hooks monkeypatch these,
# never real user files).
_os_open = os.open


def _secure_mkdir_parents(file_path: Path, *, inside_base: bool) -> None:
    """Create missing parents one level at a time without following symlinks.

    os.mkdir fails on symlink-to-dir with FileExistsError; every level is
    lstat-verified afterwards. Raises ValueError on any symlink component.
    """
    root = _base_dir() if inside_base else Path(file_path.anchor)
    try:
        rel = file_path.parent.relative_to(root)
    except ValueError:
        rel = None
    cur = root
    parts = list(rel.parts) if rel is not None else []
    for part in parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
            import stat as _stat

            if _stat.S_ISLNK(st.st_mode):
                raise ValueError(f"Path '{file_path}' traverses a symlink")
            if not _stat.S_ISDIR(st.st_mode):
                raise ValueError(f"Path '{file_path}' traverses a non-directory")
        except FileNotFoundError:
            try:
                os.mkdir(cur)
            except FileExistsError:
                # Raced creation: re-verify rather than assuming success.
                st2 = os.lstat(cur)
                import stat as _stat2

                if _stat2.S_ISLNK(st2.st_mode):
                    raise ValueError(f"Path '{file_path}' traverses a symlink") from None
            except OSError as e:
                raise ValueError(f"Cannot create directory '{cur}': {e}") from e
        except OSError as e:
            raise ValueError(f"Cannot access '{cur}': {e}") from e


def _fsync_dir_best_effort(directory: Path) -> None:
    """Persist a rename on POSIX; unavailable directory fsync is not fatal."""
    fsops.fsync_dir_best_effort(directory)


def _dir_fd_supported() -> bool:
    """Whether this platform supports dir_fd-anchored file operations."""
    return fsops.dir_fd_supported(os.open, os.rename, os.stat, os.unlink, os.mkdir)


def _traversal_error(display: str, part: str, dir_fd: int) -> ValueError:
    """Classify a failed no-follow component open (symlink vs non-directory)."""
    try:
        st = os.lstat(part, dir_fd=dir_fd)
    except OSError:
        st = None
    if st is not None and stat.S_ISLNK(st.st_mode):
        return ValueError(f"Path '{display}' traverses a symlink")
    return ValueError(f"Path '{display}' traverses a non-directory")


def _open_parent_dir_fd(parent: Path, *, display: str) -> int:
    """Open the validated parent directory by walking from the trusted root.

    F01: the previous implementation checked ancestor containment by pathname
    (``_realpath_inside_base`` + ``lstat``) before opening. An ancestor could
    be swapped to a symlink pointing outside between the check and the open:
    ``lstat`` resolves the ancestor link and ``O_NOFOLLOW`` only rejects the
    *final* component, so both operations saw the outside directory and the
    dev/ino comparison still matched — subsequent writes escaped the base.

    This walks every component from the trusted workspace root with
    ``openat`` + ``O_NOFOLLOW|O_DIRECTORY`` relative to the previous
    descriptor, creating missing levels with ``mkdirat``. No pathname
    containment check runs after the root: the chain is anchored to
    descriptors, so a concurrently swapped ancestor fails closed. The
    returned descriptor is owned by the caller.
    """
    base = _base_dir()
    try:
        rel = parent.relative_to(base)
    except ValueError:
        raise ValueError(f"Path '{display}' escapes the allowed base directory") from None
    dflags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        cur_fd = _os_open(base, dflags)
    except OSError as e:
        raise ValueError(f"Path '{display}' is not accessible: {e}") from e
    try:
        for part in rel.parts:
            if part in ("", "."):
                continue
            try:
                next_fd = _os_open(part, dflags, dir_fd=cur_fd)
            except FileNotFoundError:
                try:
                    os.mkdir(part, dir_fd=cur_fd)
                except FileExistsError:
                    # Raced creation: re-open below and let O_NOFOLLOW decide.
                    pass
                except OSError as e:
                    raise ValueError(f"Cannot create directory for '{display}': {e}") from e
                try:
                    next_fd = _os_open(part, dflags, dir_fd=cur_fd)
                except OSError:
                    raise _traversal_error(display, part, cur_fd) from None
            except OSError:
                raise _traversal_error(display, part, cur_fd) from None
            os.close(cur_fd)
            cur_fd = next_fd
    except BaseException:
        try:
            os.close(cur_fd)
        except OSError:
            pass
        raise
    return cur_fd


def _open_read_fd_anchored(candidate: Path, *, display: str) -> int:
    """Open *candidate* for reading by walking from the trusted base root.

    Read-path counterpart of :func:`_open_parent_dir_fd` (F01): every
    directory component is opened with ``openat`` + ``O_NOFOLLOW|O_DIRECTORY``
    relative to the previous descriptor and the leaf is opened with
    ``O_NOFOLLOW`` from its parent descriptor, so an ancestor concurrently
    swapped for a symlink fails closed with ELOOP/ENOTDIR instead of
    redirecting the read outside the base.

    *candidate* must already be resolved (``resolve_path`` output): symlinks
    that stayed inside the base were canonicalized to their targets, so this
    walk preserves the previous follow-inside-links behavior while removing
    the check-then-open race. The returned descriptor is owned by the caller.
    """
    base = _base_dir()
    try:
        rel = candidate.relative_to(base)
    except ValueError:
        raise ValueError(f"Path '{display}' escapes the allowed base directory") from None
    dflags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    parts = [part for part in rel.parts if part not in ("", ".")]
    try:
        dir_fd = _os_open(base, dflags)
    except OSError as e:
        raise ValueError(f"Path '{display}' is not accessible: {e}") from e
    try:
        for part in parts[:-1]:
            try:
                next_fd = _os_open(part, dflags, dir_fd=dir_fd)
            except FileNotFoundError as e:
                raise ValueError(f"Path '{display}' is not accessible: {e}") from e
            except OSError:
                raise _traversal_error(display, part, dir_fd) from None
            try:
                os.close(dir_fd)
            except OSError:
                pass
            dir_fd = next_fd
        if not parts:
            # The base root itself: never a regular file. Hand the directory
            # descriptor over so the caller's regular-file check refuses it.
            fd = dir_fd
            dir_fd = -1
            return fd
        try:
            return _os_open(parts[-1], flags, dir_fd=dir_fd)
        except OSError as e:
            raise ValueError(f"Path '{display}' is not accessible (symlink?)") from e
    finally:
        if dir_fd >= 0:
            try:
                os.close(dir_fd)
            except OSError:
                pass


def _verify_fd_at(fd: int, dir_fd: int, name: str, *, display: str) -> None:
    """Verify an openat descriptor still refers to *name* under *dir_fd*.

    Directory-fd-anchored counterpart of :func:`_verify_fd_matches_path`
    for the atomic-write path (R5-B): the comparison stat never leaves the
    pinned directory, so a concurrent ancestor swap fails closed instead of
    redirecting the write.
    """
    try:
        st_fd = os.fstat(fd)
        st_path = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        if stat.S_ISLNK(st_path.st_mode):
            raise ValueError(f"Path '{display}' is a symlink")
        if (st_fd.st_ino, st_fd.st_dev) != (st_path.st_ino, st_path.st_dev):
            raise ValueError(f"Path '{display}' changed during access (TOCTOU)")
    except ValueError:
        raise
    except OSError as e:
        raise ValueError(f"Path '{display}' changed during access (TOCTOU)") from e


def _unlink_temp(tmp_name: str, dir_fd: int | None) -> None:
    """Best-effort removal of a temp file, anchored (dir_fd) or by pathname."""
    try:
        if dir_fd is not None:
            os.unlink(tmp_name, dir_fd=dir_fd)
        else:
            os.unlink(tmp_name)
    except OSError:
        pass


def _atomic_write_file_at(
    dir_fd: int | None,
    leaf: str,
    content: str,
    *,
    mode: int | None = None,
    display: str = "",
    parent: Path | None = None,
) -> None:
    """Write *content* to *leaf* atomically — the single implementation.

    The complete content is written and fsynced on a random-name temp file in
    the target directory and only replaced once it is whole, so a mid-write
    failure (ENOSPC, crash, cancellation) cannot destroy the original; the
    caller's mode bits are preserved and a failed write leaves no temp behind.

    When *dir_fd* is an int, every operation is relative to that validated
    directory descriptor (openat/renameat), so temp creation and replacement
    cannot resolve through a concurrently swapped ancestor symlink (R5-B/F01).
    When *dir_fd* is ``None`` (platforms without dir_fd support), *parent*
    supplies the directory and pathname syscalls are used — the explicit
    non-dir_fd platform fallback :func:`_atomic_write_file` delegates with.
    """
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    tmp_fd: int | None = None
    tmp_name: str | None = None
    if dir_fd is not None:
        for _ in range(8):
            candidate = f".{leaf}.{secrets.token_hex(8)}.tmp"
            try:
                tmp_fd = _os_open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow,
                    0o600,
                    dir_fd=dir_fd,
                )
            except FileExistsError:
                continue
            except OSError as e:
                raise ValueError(f"Cannot write '{display}': {e}") from e
            tmp_name = candidate
            break
    else:
        if parent is None:
            raise ValueError(f"Cannot write '{display}': no target directory")
        try:
            tmp_fd, tmp_name = tempfile.mkstemp(prefix=f".{leaf}.", suffix=".tmp", dir=str(parent))
        except OSError as e:
            raise ValueError(f"Cannot write '{display}': {e}") from e
    if tmp_fd is None or tmp_name is None:
        raise ValueError(f"Cannot write '{display}': temp file unavailable")
    try:
        if mode is not None:
            if hasattr(os, "fchmod"):
                os.fchmod(tmp_fd, mode)
            elif dir_fd is None:
                os.chmod(tmp_name, mode)
            else:
                os.chmod(tmp_name, mode, dir_fd=dir_fd)
        # os.fdopen takes ownership (same seam the legacy path uses, so the
        # established ENOSPC fault-injection tests keep exercising this code).
        # Binary mode writes UTF-8 bytes verbatim: text mode would translate
        # newlines on Windows (LF -> CRLF) and change the exact file content.
        handle = os.fdopen(tmp_fd, "wb")
    except BaseException:
        try:
            os.close(tmp_fd)
        except OSError:
            pass
        _unlink_temp(tmp_name, dir_fd)
        raise
    try:
        with handle:
            handle.write(content.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        if dir_fd is not None:
            os.rename(tmp_name, leaf, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        else:
            os.replace(tmp_name, parent / leaf)
    except BaseException:
        _unlink_temp(tmp_name, dir_fd)
        raise
    if dir_fd is not None:
        try:
            os.fsync(dir_fd)
        except OSError:
            pass
    elif parent is not None:
        _fsync_dir_best_effort(parent)


def _atomic_write_file(file_path: Path, content: str, *, mode: int | None = None) -> None:
    """Write *content* to *file_path* through temp + fsync + replace.

    Thin delegate to the single authoritative :func:`_atomic_write_file_at`.
    On dir_fd-capable platforms the parent directory is pinned as a descriptor
    (the same anchoring the workspace path uses); on platforms without dir_fd
    support the parent path is passed instead so the body uses pathname
    syscalls — the unchanged non-dir_fd fallback.
    """
    parent = file_path.parent
    dir_fd: int | None = None
    if _dir_fd_supported():
        dflags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        dir_fd = _os_open(parent, dflags)
    try:
        _atomic_write_file_at(
            dir_fd,
            file_path.name,
            content,
            mode=mode,
            display=str(file_path),
            parent=parent if dir_fd is None else None,
        )
    finally:
        if dir_fd is not None:
            try:
                os.close(dir_fd)
            except OSError:
                pass


_WORKER_JOIN_TIMEOUT_SECONDS = 30.0


async def _run_worker_joined(
    operation: Callable[[], str], *, capture_result: bool = False, label: str = "file-worker"
) -> str:
    """Run *operation* in a worker thread, joining it on cancellation.

    Cancelling the await of ``asyncio.to_thread`` stops the *await*, not the
    worker thread. A cancelled write can therefore still perform its final
    ``os.replace`` after the turn reported cancelled and released ownership,
    clobbering an edit from a newer turn or a user. The worker future is
    created explicitly so caller cancellation cannot detach it, and the join
    is *bounded*: a wedged filesystem worker is quarantined at the deadline
    instead of holding the turn open forever (finding P1-09).
    """
    from machina.core.background_tasks import CompletedOnCancellation, await_joined

    try:
        joined = await await_joined(
            asyncio.to_thread(operation),
            capture_result=capture_result,
            timeout=_WORKER_JOIN_TIMEOUT_SECONDS,
            label=label,
        )
    except CompletedOnCancellation as cancellation:
        # ``CompletedOnCancellation`` subclasses ``CancelledError``, but
        # Python 3.12+ ``asyncio.timeout``/``wait_for`` only converts an
        # exact ``CancelledError`` into ``TimeoutError`` on deadline. Surface
        # a plain ``CancelledError`` carrying the completed result instead, so
        # deadline callers see ``TimeoutError`` while result-saving boundary
        # consumers (tool_batch) can still recover ``.result``.
        error = asyncio.CancelledError()
        error.result = cancellation.result  # type: ignore[attr-defined]
        raise error from None
    if joined is False:
        return f"Error: {label} exceeded its join deadline; verify the result on disk"
    return joined


# read_file paging bounds: the byte gate applies to the selected lines (not
# the whole file) so large files can be read a page at a time. Lines are
# consumed in bounded pieces so a pathological single-line file is never
# buffered whole.
_READ_LINE_CHUNK = 1 << 16
_READ_MAX_PAGE_BYTES = 5_242_880
_EDIT_MAX_BYTES = 2_097_152
# Code-review P2 #4: stop counting the total after this many lines past the
# selected window. Reaching EOF within the budget yields an exact total (small
# files, unchanged); otherwise the marker reports a lower bound instead of
# reading a multi-GB file to EOF for a `limit=10` page.
_READ_TOTAL_SCAN_LINES = 1000
_READ_TOTAL_SCAN_BYTES = 1 << 20
# Absolute budget for lines skipped before the requested window. Without this,
# `offset=1000000000` on a large file scans to EOF (finding P1-07).
_READ_OFFSET_SCAN_BYTES = 1 << 20


def _read_page(
    stream, *, offset: int, limit: int, max_bytes: int, path: str
) -> tuple[str, int, int, bool, bool]:
    """Apply offset/limit to *stream* under per-line and per-page byte caps.

    Returns ``(page_text, shown_lines, total_lines, total_exact, scan_limited)``.
    Lines outside the requested window are consumed piece by piece and
    discarded under an absolute byte budget; a window whose encoded size
    exceeds *max_bytes* is rejected (fail closed) instead of returned. Counting
    stops ``_READ_TOTAL_SCAN_LINES`` past the window or at
    ``_READ_TOTAL_SCAN_BYTES`` of trailing text, so ``total_exact`` is ``False``
    for very large files.
    """
    page: list[str] = []
    page_bytes = 0
    total_lines = 0
    total_exact = True
    scan_limited = False
    scan_cap = offset + limit - 1 + _READ_TOTAL_SCAN_LINES
    scan_bytes = 0
    discarded_bytes = 0
    while True:
        piece = stream.readline(_READ_LINE_CHUNK)
        if piece == "":
            break
        total_lines += 1
        parts: list[str] | None = [] if offset <= total_lines < offset + limit else None
        size = 0
        while True:
            encoded_size = len(piece.encode("utf-8", errors="replace"))
            if parts is None:
                discarded_bytes += encoded_size
                if discarded_bytes > _READ_OFFSET_SCAN_BYTES:
                    scan_limited = True
                    break
            if total_lines >= offset + limit:
                scan_bytes += encoded_size
                if scan_bytes >= _READ_TOTAL_SCAN_BYTES:
                    return "".join(page), len(page), total_lines, False, True
            if parts is not None:
                size += len(piece)
                if size > max_bytes:
                    raise ValueError(f"File '{path}' exceeds max size during read")
                parts.append(piece)
            if piece.endswith("\n"):
                break
            piece = stream.readline(_READ_LINE_CHUNK)
            if piece == "":
                break
        if scan_limited:
            total_exact = False
            break
        if parts is None:
            if total_lines >= scan_cap:
                total_exact = False
                break
            continue
        text = "".join(parts)
        page_bytes += len(text.encode("utf-8", errors="replace"))
        if page_bytes > max_bytes:
            raise ValueError(f"File '{path}' exceeds max size during read")
        page.append(text)
    return "".join(page), len(page), total_lines, total_exact, scan_limited


@registry.register(
    name="read_file",
    description=(
        "Read the contents of a file. Returns the file content as text. Large files "
        "can be paged with offset/limit; a result truncated at limit ends with a "
        "marker reporting the total line count (or a lower bound for very large "
        "files) and the next offset."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path to the file to read"},
            "offset": {
                "type": "integer",
                "minimum": 1,
                "description": "Line number to start reading from (1-indexed, default 1)",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "description": (
                    "Maximum number of lines to return (default 2000); when more "
                    "lines follow, the result ends with a truncation marker"
                ),
            },
            "max_size": {
                "type": "integer",
                "minimum": 1,
                "description": (
                    "Maximum bytes for the returned page (default: 1048576 = 1 MB, "
                    "hard cap 5242880 = 5 MB); applies to the selected lines, so "
                    "larger files can still be paged"
                ),
            },
        },
        "required": ["path"],
    },
)
async def read_file(
    path: str, offset: int = 1, limit: int = 2000, max_size: int = 1_048_576
) -> str:
    """Read a file with optional offset and limit.

    Offset/limit are applied before the size gate: only the selected page
    counts against ``max_size``, so an oversized file can be paged instead of
    rejected. When the page is cut off at ``limit`` and more lines follow, a
    final marker reports the total line count and the next offset; for very
    large files the total is a lower bound (the scan stops a bounded number of
    lines past the page rather than reading the file to EOF).

    Args:
        path: Path to the file to read.
        offset: Line number to start reading from (1-indexed).
        limit: Maximum number of lines to read.
        max_size: Maximum number of bytes in the returned page.
    """
    if offset < 1:
        raise ToolError(f"offset must be >= 1, got {offset}")
    if limit < 1:
        raise ToolError(f"limit must be >= 1, got {limit}")
    if max_size < 1:
        raise ToolError(f"max_size must be >= 1, got {max_size}")
    effective_max = min(max_size, _READ_MAX_PAGE_BYTES)
    try:
        # Full mode: broker-authorized absolute host paths permitted. The
        # secure open below repeats the descriptor identity and regular-file
        # checks, so resolve_path's probe open would be a duplicate open.
        file_path = resolve_path(path, allow_outside=True, probe=False)
    except ValueError as e:
        raise ToolError(f"{e}") from e

    try:
        file_status = file_path.stat()
    except OSError:
        raise ToolError(f"File not found: {path}") from None
    if stat.S_ISDIR(file_status.st_mode):
        raise ToolError(f"Not a file: {path}")
    if not stat.S_ISREG(file_status.st_mode):
        raise ToolError(f"Path '{path}' is not a regular file")

    try:

        def _read() -> str:
            # Secure open via descriptor (AH-003): do not reopen the
            # pathname after validation — read from the verified fd.
            outside = not file_path.is_relative_to(_base_dir())
            fd = _open_secure_read(file_path, check_base=not outside)
            try:
                with os.fdopen(fd, encoding="utf-8", errors="replace") as f:
                    # fdopen owns the descriptor now; the context manager
                    # closes it on every exit. Clear our copy so the error
                    # handler cannot close a reused descriptor number.
                    fd = -1
                    page, shown, total, total_exact, scan_limited = _read_page(
                        f, offset=offset, limit=limit, max_bytes=effective_max, path=path
                    )
            except BaseException:
                if fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                raise
            if not page:
                if scan_limited:
                    return f"Error: offset exceeds the read scan budget; file has at least {total} lines"
                return ""
            if total > offset + shown - 1:
                next_offset = offset + shown
                total_label = f"{total}" if total_exact else f"at least {total}"
                return page + (
                    f"\n[read_file: showing lines {offset}-{next_offset - 1} of "
                    f"{total_label}; use offset={next_offset} to continue]"
                )
            return page

        return await _run_worker_joined(_read, label="read_file")
    except ToolError:
        raise
    except Exception as e:
        raise ToolError(f"Error reading file: {e}") from e


def _write_probe_flags() -> int:
    """Probe/write flags shared by the anchored and pathname write paths.

    ``O_CREAT`` without ``O_TRUNC``: the descriptor is validated before any
    content changes. ``O_NONBLOCK`` keeps a FIFO swapped in after the stat
    from blocking the open; ``O_NOFOLLOW`` fails closed on a symlink target.
    """
    return os.O_WRONLY | os.O_CREAT | fsops.nonblock() | fsops.nofollow()


def _reject_unsafe_leaf(info: os.stat_result, display: str) -> None:
    """Refuse a pre-existing symlink or non-regular write target."""
    if stat.S_ISLNK(info.st_mode):
        raise ValueError(f"Path '{display}' is not accessible (symlink?)")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Path '{display}' is not a regular file")


def _check_writable_fd(fd: int, *, display: str, existed_before: bool) -> int | None:
    """Validate the write-probe descriptor; return the mode to preserve.

    Shared by both write paths: the target must be a regular file and must
    not be a hard-link alias to outside content. An existing file's
    permission bits survive the atomic replace. An fstat failure is
    tolerated (the open itself already succeeded).
    """
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Path '{display}' is not a regular file")
        if info.st_nlink > 1:
            raise ValueError(f"Path '{display}' has multiple hard links; refusing write")
        return stat.S_IMODE(info.st_mode) if existed_before else None
    except ValueError:
        raise
    except OSError:
        return None


def _remove_rejected_empty_leaf(
    stat_leaf: Callable[[], os.stat_result], unlink_leaf: Callable[[], None]
) -> None:
    """Best-effort removal of an empty file O_CREAT created at a rejected target."""
    try:
        if stat_leaf().st_size == 0:
            unlink_leaf()
    except OSError:
        pass


def _write_anchored_inside(file_path: Path, content: str, display: str) -> str:
    """Write *content* to an inside-base *file_path* via a pinned dir fd.

    Directory-fd-anchored counterpart of the legacy probe + atomic-write
    sequence in :func:`write_file` (R5-B finding 3). The parent directory is
    acquired by walking from the trusted workspace root (:func:`_open_parent_dir_fd`,
    F01) — creating missing levels with ``mkdirat`` — and bound to those
    descriptors; the existence probe, temp creation, and final replacement all
    run relative to the final descriptor (openat/renameat), so a concurrent
    rename of a workspace ancestor to a symlink cannot redirect the write
    outside the base. Platforms without dir_fd support keep the legacy
    pathname sequence.
    """
    parent = file_path.parent
    leaf = file_path.name
    dir_fd = _open_parent_dir_fd(parent, display=display)
    try:
        try:
            st_before = os.stat(leaf, dir_fd=dir_fd, follow_symlinks=False)
        except OSError:
            existed_before = False
        else:
            existed_before = True
            _reject_unsafe_leaf(st_before, display)
        try:
            fd = _os_open(leaf, _write_probe_flags(), 0o600, dir_fd=dir_fd)
        except OSError as e:
            # ELOOP = symlink with O_NOFOLLOW; EEXIST races, etc.
            raise ValueError(f"Path '{display}' is not accessible (symlink?)") from e
        try:
            _verify_fd_at(fd, dir_fd, leaf, display=display)
            mode = _check_writable_fd(fd, display=display, existed_before=existed_before)
            # Close the probe descriptor before the rename: Windows cannot
            # replace a file that is still open.
            try:
                os.close(fd)
            except OSError:
                pass
            fd = None
            _atomic_write_file_at(dir_fd, leaf, content, mode=mode, display=display)
        except BaseException:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if not existed_before:
                # Best-effort removal of an empty file O_CREAT may have
                # created at a rejected target; never touches content.
                _remove_rejected_empty_leaf(
                    lambda: os.stat(leaf, dir_fd=dir_fd, follow_symlinks=False),
                    lambda: os.unlink(leaf, dir_fd=dir_fd),
                )
            raise
        return f"Successfully wrote {len(content)} characters to {display}"
    finally:
        try:
            os.close(dir_fd)
        except OSError:
            pass


def _approved_base_revision() -> str:
    """Pre-write file identity captured when the action was reviewed."""
    try:
        from machina.permissions.broker import get_execution_context

        snapshot = get_execution_context() or {}
        return str(snapshot.get("base_revision") or "")
    except Exception:
        return ""


def _verify_base_revision(file_path: Path, *, data: bytes | None = None) -> None:
    """Refuse a write when the target changed after the human approved it.

    The approval digest binds ``base_revision`` at review time. Re-hashing
    here closes the window between review and execution, including a long
    approval wait and a same-text edit that moved to another occurrence.
    Direct (unbrokered) calls have no snapshot and are unchanged.
    """
    expected = _approved_base_revision()
    if not expected:
        return
    if data is None:
        try:
            info = os.lstat(file_path)
        except FileNotFoundError:
            actual = "missing"
        except OSError:
            actual = "unreadable"
        else:
            if not stat.S_ISREG(info.st_mode):
                actual = "non-regular"
            elif info.st_size > 8 * 1024 * 1024:
                actual = f"large:{info.st_size}:{info.st_mtime_ns}"
            else:
                try:
                    data = file_path.read_bytes()
                except OSError:
                    actual = "unreadable"
                else:
                    actual = f"sha256:{hashlib.sha256(data).hexdigest()}"
    elif len(data) > 8 * 1024 * 1024:
        try:
            info = os.lstat(file_path)
        except OSError:
            actual = "unreadable"
        else:
            actual = f"large:{info.st_size}:{info.st_mtime_ns}"
    else:
        actual = f"sha256:{hashlib.sha256(data).hexdigest()}"
    if actual != expected:
        raise ToolError(
            "file changed after the action was approved; read the current file "
            "and request a fresh approval"
        )


@registry.register(
    name="write_file",
    description="Write content to a file. Creates the file if it doesn't exist.",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path to the file to write"},
            "content": {"type": "string", "description": "Content to write to the file"},
        },
        "required": ["path", "content"],
    },
)
async def write_file(path: str, content: str) -> str:
    """Write content to a file."""
    try:
        file_path = resolve_path(path, allow_outside=True)
    except ValueError as e:
        raise ToolError(f"{e}") from e

    try:

        def _write():
            # Capture and hash in the worker, never on the event loop: a large
            # workspace file or slow manifest I/O must not block other sessions
            # (finding P1-06). The snapshot manager ignores paths outside the
            # active workspace and oversized files.
            try:
                from machina.workspace.snapshots import record_before_write

                record_before_write(file_path)
            except Exception:
                # Snapshotting must never prevent the user's write; an
                # unavailable snapshot store is reported by `machina
                # snapshots`, not by data loss.
                pass
            _verify_base_revision(file_path)
            inside = file_path.is_relative_to(_base_dir())
            if inside and _dir_fd_supported():
                # R5-B/F01: create missing parents and anchor the probe, temp
                # creation, and replacement to descriptors walked from the
                # trusted workspace root (openat/mkdirat/renameat). No pathname
                # containment check runs after the root, so a concurrently
                # swapped ancestor symlink cannot redirect the write outside.
                message = _write_anchored_inside(file_path, content, path)
                warning = _post_edit_warning(file_path)
                return f"{message}\n{warning}".rstrip() if warning else message
            # Fallback path: full-mode outside paths, or platforms without
            # dir_fd support. Verify ancestors (symlink-aware) before and
            # after creating parents one level at a time, never through
            # symlinks.
            if inside:
                _reject_symlink_components(file_path)
            _secure_mkdir_parents(file_path, inside_base=inside)
            if inside:
                # Re-check after mkdir (a component could have been swapped).
                _reject_symlink_components(file_path)
            # Shared probe/write policy (no O_TRUNC, nonblocking, nofollow):
            # the descriptor is validated before any content changes, and the
            # complete content only replaces the target after fsync.
            flags = _write_probe_flags()
            # Existence probe BEFORE O_CREAT: if validation below rejects the
            # open, a newly created empty file is removed so rejection has no
            # residual effects (best effort; content is never written first).
            try:
                st_before = os.lstat(file_path)
                existed_before = True
            except OSError:
                existed_before = False
            if existed_before:
                _reject_unsafe_leaf(st_before, path)
            try:
                fd = _os_open(file_path, flags, 0o600)
            except OSError as e:
                # ELOOP = symlink with O_NOFOLLOW; EEXIST races, etc.
                raise ValueError(f"Path '{path}' is not accessible (symlink?)") from e
            try:
                _verify_fd_matches_path(fd, file_path, check_base=inside)
                mode = _check_writable_fd(fd, display=path, existed_before=existed_before)
                # Close the probe descriptor before the rename: Windows cannot
                # replace a file that is still open.
                try:
                    os.close(fd)
                except OSError:
                    pass
                fd = None
                _atomic_write_file(file_path, content, mode=mode)
            except BaseException:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                if not existed_before:
                    _remove_rejected_empty_leaf(
                        lambda: os.lstat(file_path), lambda: os.unlink(file_path)
                    )
                raise
            message = f"Successfully wrote {len(content)} characters to {path}"
            from machina.workspace.formatting import format_file

            formatted = format_file(file_path)
            if formatted:
                message = f"{message} ({formatted})"
            warning = _post_edit_warning(file_path)
            return f"{message}\n{warning}".rstrip() if warning else message

        return await _run_worker_joined(_write, capture_result=True, label="write_file")
    except Exception as e:
        raise ToolError(f"Error writing file: {e}") from e


@registry.register(
    name="edit_file",
    description=(
        "Replace an exact block of text in a UTF-8 file. Use this for focused "
        "edits instead of rewriting the whole file. The block must occur exactly "
        "count times. Returns the changed region as a unified diff."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path to the file to edit"},
            "old_text": {
                "type": "string",
                "description": "Exact text to replace",
            },
            "new_text": {
                "type": "string",
                "description": "Replacement text (empty deletes the block)",
            },
            "count": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
                "description": "Expected number of exact occurrences (default 1)",
            },
        },
        "required": ["path", "old_text", "new_text"],
    },
)
async def edit_file(path: str, old_text: str, new_text: str, count: int = 1) -> str:
    """Replace an exact text block in a UTF-8 file."""
    if not isinstance(old_text, str) or not old_text:
        raise ToolError("old_text must not be empty")
    if not isinstance(new_text, str):
        raise ToolError("new_text must be a string")
    if len(old_text) > 200_000 or len(new_text) > 200_000:
        raise ToolError("edit block exceeds the 200,000 character limit")
    try:
        expected = int(count)
    except (TypeError, ValueError):
        raise ToolError("count must be an integer") from None
    if not 1 <= expected <= 100:
        raise ToolError("count must be between 1 and 100")
    try:
        file_path = resolve_path(path, allow_outside=True)
    except ValueError as e:
        raise ToolError(f"{e}") from e

    def _edit() -> str:
        # Snapshot capture hashes up to 8 MiB and rewrites a manifest; keep it
        # in the worker with the edit so cancellation owns both effects.
        try:
            from machina.workspace.snapshots import record_before_write

            record_before_write(file_path)
        except Exception:
            pass
        inside = file_path.is_relative_to(_base_dir())
        fd = _open_secure_read(file_path, check_base=inside)
        try:
            info = os.fstat(fd)
            if info.st_size > _EDIT_MAX_BYTES:
                raise ValueError(
                    f"file is larger than the {_EDIT_MAX_BYTES // 1_048_576} MiB edit limit"
                )
            chunks: list[bytes] = []
            remaining = _EDIT_MAX_BYTES + 1
            while remaining > 0:
                chunk = os.read(fd, min(65_536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            data = b"".join(chunks)
            if len(data) > _EDIT_MAX_BYTES:
                raise ValueError(
                    f"file is larger than the {_EDIT_MAX_BYTES // 1_048_576} MiB edit limit"
                )
            mode = stat.S_IMODE(info.st_mode)
        finally:
            os.close(fd)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as e:
            raise ValueError(f"file is not valid UTF-8: {e}") from e
        _verify_base_revision(file_path, data=data)
        found = text.count(old_text)
        if found != expected:
            raise ValueError(
                f"expected {expected} exact match(es), found {found}; "
                "read the current file and retry with the exact block"
            )
        updated = text.replace(old_text, new_text, expected)
        if updated == text:
            raise ValueError("replacement did not change the file")
        inside = file_path.is_relative_to(_base_dir())
        if inside and _dir_fd_supported():
            _write_anchored_inside(file_path, updated, path)
        else:
            if inside:
                _reject_symlink_components(file_path)
                _secure_mkdir_parents(file_path, inside_base=True)
                _reject_symlink_components(file_path)
            _atomic_write_file(file_path, updated, mode=mode)
        diff = "\n".join(
            difflib.unified_diff(
                text.splitlines(),
                updated.splitlines(),
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
                lineterm="",
            )
        )
        if len(diff) > 8_000:
            diff = diff[:8_000] + "\n... diff truncated"
        warning = _post_edit_warning(file_path)
        result = f"Edited {path} ({expected} replacement(s)).\n{diff}"
        return f"{result}\n{warning}".rstrip() if warning else result

    try:
        return await _run_worker_joined(_edit, capture_result=True, label="edit_file")
    except ToolError:
        raise
    except Exception as e:
        raise ToolError(f"Error editing file: {e}") from e


def _bounded_glob(directory: Path, pattern: str):
    """Match glob components while bounding entries inspected across the tree."""
    if not pattern:
        raise ValueError("empty glob pattern")
    parts = tuple(part for part in Path(pattern).parts if part and part != ".")
    if not parts:
        yield directory
        return
    if any("**" in part and part != "**" for part in parts):
        raise ValueError("recursive glob must be a complete path component")

    def closure(states):
        states = set(states)
        for index in range(len(parts)):
            if index in states and parts[index] == "**":
                states.add(index + 1)
        return states

    initial_states = closure({0})
    stack = [(directory, initial_states)]
    inspected = 0
    yielded = 0
    directories_only = pattern.endswith("/") or parts[-1] == "**"
    if len(parts) in initial_states:
        yield directory
        yielded += 1
    while stack and inspected < 4096 and yielded < 200:
        current, states = stack.pop()
        with os.scandir(current) as entries:
            for entry in islice(entries, 4096 - inspected):
                inspected += 1
                if entry.is_symlink():
                    continue
                next_states = closure(
                    {
                        index if parts[index] == "**" else index + 1
                        for index in states
                        if index < len(parts)
                        and (parts[index] == "**" or fnmatch(entry.name, parts[index]))
                    }
                )
                candidate = Path(entry.path)
                is_directory = entry.is_dir(follow_symlinks=False)
                if len(parts) in next_states and (not directories_only or is_directory):
                    yield candidate
                    yielded += 1
                    if yielded >= 200:
                        return
                if is_directory and any(index < len(parts) for index in next_states):
                    stack.append((candidate, next_states))


@registry.register(
    name="list_files",
    description="List files in a directory. Returns filenames with sizes.",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Directory path to list"},
            "pattern": {
                "type": "string",
                "description": "Glob pattern to filter files (e.g., '*.py')",
            },
        },
        "required": ["path"],
    },
)
async def list_files(path: str = ".", pattern: str = "*") -> str:
    """List files in a directory."""
    # Sanitize glob pattern: reject traversal, absolute, drive/namespace, backslash.
    if (
        ".." in pattern
        or ":" in pattern
        or "\\" in pattern
        or Path(pattern).is_absolute()
        or pattern.startswith(("/", "\\"))
    ):
        raise ToolError(f"Invalid glob pattern: {pattern}")
    try:
        dir_path = resolve_path(path, allow_outside=True)
    except ValueError as e:
        raise ToolError(f"{e}") from e

    if not dir_path.exists():
        raise ToolError(f"Directory not found: {path}")
    if not dir_path.is_dir():
        raise ToolError(f"Not a directory: {path}")
    try:

        def _list():
            files = list(_bounded_glob(dir_path, pattern))
            if not files:
                return f"No files found matching '{pattern}' in {path} (inspection limited to 4096 entries)"
            lines = []
            for f in sorted(files)[:200]:
                try:
                    # This listing only names/classifies entries; the probe
                    # open is unnecessary (containment, private-name, and
                    # symlink policy still run).
                    resolve_path(str(f), allow_outside=True, probe=False)
                except ValueError:
                    continue
                try:
                    entry_status = os.lstat(f)
                except OSError:
                    continue
                # Skip symlink dirs (and any symlink) to avoid escape.
                if stat.S_ISLNK(entry_status.st_mode):
                    continue
                if stat.S_ISREG(entry_status.st_mode):
                    lines.append(f"{f.relative_to(dir_path)} ({entry_status.st_size} bytes)")
                elif stat.S_ISDIR(entry_status.st_mode):
                    lines.append(f"{f.relative_to(dir_path)}/ (dir)")
            lines.append("(Listing limited to 200 matches and 4096 inspected entries.)")
            return "\n".join(lines)

        return await asyncio.to_thread(_list)
    except ToolError:
        raise
    except Exception as e:
        raise ToolError(f"Error listing files: {e}") from e


# Declared side-effect capabilities for the permission broker (addendum:
# extensible tools need explicit effect declarations; trusted in-process
# plugins run inside the host process and are NOT a sandbox).
registry.declare_effects(
    {
        "read_file": ("fs.read",),
        "write_file": ("fs.write",),
        "edit_file": ("fs.read", "fs.write"),
        "list_files": ("fs.read",),
    }
)
