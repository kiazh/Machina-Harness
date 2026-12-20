"""Cross-platform filesystem, locking, DPAPI, and host-capability helpers for Maki.

The resident backend runs on macOS, Linux, and Windows. POSIX file security
(owner/uid checks, 0600/0700 mode bits, ``O_NOFOLLOW``) is enforced only on
POSIX hosts; on Windows these helpers deliberately avoid those assumptions.
The vault wraps its key file with Windows DPAPI by default, local file locking
uses ``msvcrt`` byte-range locks, and atomic replacement retries transient
sharing violations. The functions are written so tests can substitute a fake
Windows platform / DPAPI boundary on any host without importing Windows-only
modules at module import time.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import os
import secrets
import stat
import sys
import time
from pathlib import Path
from typing import Any


class DpapiError(RuntimeError):
    """Windows DPAPI failed to protect or unprotect data."""


class DpapiUnavailable(RuntimeError):
    """Windows DPAPI cannot be loaded on this host."""


def is_windows() -> bool:
    """True on a Windows host (monkeypatchable for portability tests)."""
    return os.name == "nt"


def is_macos() -> bool:
    """True on macOS; native notch/Apple Speech integration is macOS-only."""
    return sys.platform == "darwin"


def binary_flag() -> int:
    return getattr(os, "O_BINARY", 0)


def nofollow_flag() -> int:
    return getattr(os, "O_NOFOLLOW", 0)


def is_link_like(path: Path) -> bool:
    """Reject symlinks and Windows junctions/reparse points on any host."""
    try:
        if path.is_symlink():
            return True
    except OSError:
        return False
    if not is_windows():
        return False
    try:
        is_junction = getattr(path, "is_junction", None)
        if callable(is_junction) and is_junction():
            return True
    except OSError:
        pass
    try:
        info = path.lstat()
    except OSError:
        return False
    attributes = getattr(info, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & reparse)


def check_secure_directory(path: Path, *, create: bool) -> None:
    """Validate/create a directory; apply POSIX owner/mode checks only there.

    Raises ``FileNotFoundError`` when missing and ``create`` is false,
    ``PermissionError`` for link-like or unsafe POSIX paths, and ``OSError``
    when the directory cannot be created or inspected.
    """
    if is_link_like(path):
        raise PermissionError("directory must not be a symlink or reparse point")
    if not path.exists():
        if not create:
            raise FileNotFoundError("directory is missing")
        try:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as error:
            raise OSError(f"directory could not be created: {error}") from None
        if is_link_like(path):
            raise PermissionError("directory must not be a symlink or reparse point")
    if not path.is_dir():
        raise PermissionError("path must be an ordinary directory")
    if is_windows():
        return
    try:
        info = path.stat()
    except OSError as error:
        raise OSError(f"directory cannot be inspected: {error}") from None
    if info.st_uid != os.getuid():
        raise PermissionError("directory must be owned by the current user")
    if info.st_mode & 0o077:
        raise PermissionError("directory permissions must be 0700")
    if create and (info.st_mode & 0o777) != 0o700:
        try:
            os.chmod(path, 0o700)
        except OSError as error:
            raise PermissionError(f"directory permissions could not be fixed: {error}") from None


def check_secure_file(path: Path, expected_mode: int) -> os.stat_result:
    """Validate an ordinary file; POSIX ownership/mode/single-link only on POSIX."""
    if is_link_like(path):
        raise PermissionError("file must not be a symlink or reparse point")
    try:
        info = path.stat()
    except FileNotFoundError:
        raise
    except OSError as error:
        raise OSError(f"file cannot be inspected: {error}") from None
    if not stat.S_ISREG(info.st_mode):
        raise PermissionError("file must be an ordinary single-link file")
    if is_windows():
        return info
    if info.st_nlink != 1:
        raise PermissionError("file must be an ordinary single-link file")
    if info.st_uid != os.getuid():
        raise PermissionError("file must be owned by the current user")
    if info.st_mode & 0o777 != expected_mode:
        raise PermissionError(f"file permissions must be {expected_mode:04o}")
    return info


def read_checked_bytes(
    path: Path, expected_mode: int = 0o600, *, max_bytes: int | None = None
) -> bytes:
    """Read a checked file without following links where the platform allows."""
    check_secure_file(path, expected_mode)
    flags = os.O_RDONLY | binary_flag()
    if not is_windows():
        flags |= nofollow_flag()
    try:
        fd = os.open(path, flags)
    except OSError as error:
        raise OSError(f"file cannot be read: {error}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise PermissionError("file must be an ordinary single-link file")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if max_bytes is not None and total > max_bytes:
                raise OSError("file exceeds the bounded read size")
        return b"".join(chunks)
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)


def replace_with_retry(
    source: Path,
    destination: Path,
    *,
    attempts: int | None = None,
    replace_fn: Any = None,
    sleep_fn: Any = None,
) -> None:
    """``os.replace`` with bounded retries for Windows sharing violations."""
    replace = replace_fn or os.replace
    sleep = sleep_fn or time.sleep
    if attempts is None:
        attempts = 8 if is_windows() else 1
    attempts = max(1, int(attempts))
    for attempt in range(attempts):
        try:
            replace(source, destination)
            return
        except OSError as error:
            retryable = is_windows() and (
                isinstance(error, PermissionError)
                or error.errno in (errno.EACCES, errno.EPERM, errno.EBUSY)
                or getattr(error, "winerror", None) in (5, 32, 33)
            )
            if not retryable or attempt + 1 >= attempts:
                raise
            sleep(0.02 * (attempt + 1))


def write_atomic_bytes(
    path: Path,
    data: bytes,
    *,
    mode: int = 0o600,
    create_parents: bool = False,
    parent_mode: int = 0o700,
) -> None:
    """Atomically replace ``path`` with ``data`` using a sibling temp file.

    POSIX applies 0600/0700 mode bits and O_NOFOLLOW; Windows skips mode bits
    and retries transient sharing violations on replace. Link-like targets are
    rejected on every platform.
    """
    if is_link_like(path):
        raise PermissionError("file must not be a symlink or reparse point")
    if create_parents:
        parent = path.parent
        if is_link_like(parent):
            raise PermissionError("directory must not be a symlink or reparse point")
        try:
            parent.mkdir(mode=parent_mode, parents=True, exist_ok=True)
        except OSError as error:
            raise OSError(f"directory could not be created: {error}") from None
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | binary_flag()
    if not is_windows():
        flags |= nofollow_flag()
    fd = -1
    try:
        fd = os.open(temporary, flags, mode)
        if not is_windows():
            with contextlib.suppress(AttributeError):
                os.fchmod(fd, mode)
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
        os.close(fd)
        fd = -1
        replace_with_retry(temporary, path)
        if is_link_like(path):  # pragma: no cover - replace target is a file
            raise PermissionError("file must not be a symlink or reparse point")
        if not is_windows():
            os.chmod(path, mode)
    except (PermissionError, OSError):
        raise
    finally:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            if temporary.exists() or is_link_like(temporary):
                temporary.unlink()


def _lock_with_msvcrt(
    fd: int,
    msvcrt_module: Any,
    *,
    timeout: float = 45.0,
    poll: float = 0.05,
    sleep: Any = time.sleep,
    monotonic: Any = time.monotonic,
) -> None:
    """Bounded msvcrt byte-range lock (Windows local file lock strategy)."""
    if os.fstat(fd).st_size == 0:
        os.write(fd, b"\0")
    deadline = monotonic() + float(timeout)
    while True:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt_module.locking(fd, msvcrt_module.LK_NBLCK, 1)
            return
        except OSError:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("timed out waiting for the local file lock") from None
            sleep(min(float(poll), remaining))


def _unlock_with_msvcrt(fd: int, msvcrt_module: Any) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    msvcrt_module.locking(fd, msvcrt_module.LK_UNLCK, 1)


def lock_file(fd: int) -> None:
    """Exclusive blocking file lock: POSIX flock or Windows msvcrt byte lock."""
    if is_windows():
        import msvcrt

        _lock_with_msvcrt(fd, msvcrt)
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_EX)


def unlock_file(fd: int) -> None:
    """Release a lock acquired by :func:`lock_file`."""
    if is_windows():
        import msvcrt

        _unlock_with_msvcrt(fd, msvcrt)
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)


def _dpapi_call(data: bytes, *, protect: bool, entropy: bytes | None = None) -> bytes:
    if not is_windows():
        raise DpapiUnavailable("Windows DPAPI is only available on Windows")
    try:
        from ctypes import wintypes

        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except Exception:
        raise DpapiUnavailable("Windows DPAPI could not be loaded") from None

    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    try:
        if protect:
            crypt32.CryptProtectData.argtypes = [
                ctypes.POINTER(_DataBlob),
                wintypes.LPCWSTR,
                ctypes.POINTER(_DataBlob),
                ctypes.c_void_p,
                ctypes.c_void_p,
                wintypes.DWORD,
                ctypes.POINTER(_DataBlob),
            ]
            crypt32.CryptProtectData.restype = wintypes.BOOL
        else:
            crypt32.CryptUnprotectData.argtypes = [
                ctypes.POINTER(_DataBlob),
                ctypes.POINTER(wintypes.LPWSTR),
                ctypes.POINTER(_DataBlob),
                ctypes.c_void_p,
                ctypes.c_void_p,
                wintypes.DWORD,
                ctypes.POINTER(_DataBlob),
            ]
            crypt32.CryptUnprotectData.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
    except Exception:
        raise DpapiUnavailable("Windows DPAPI entry points are unavailable") from None

    input_buffer = ctypes.create_string_buffer(bytes(data), max(1, len(data)))
    input_blob = _DataBlob(len(data), ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_char)))
    entropy_blob: Any = None
    entropy_buffer: Any = None
    entropy_pointer: Any = None
    if entropy:
        entropy_buffer = ctypes.create_string_buffer(bytes(entropy), len(entropy))
        entropy_blob = _DataBlob(
            len(entropy), ctypes.cast(entropy_buffer, ctypes.POINTER(ctypes.c_char))
        )
        entropy_pointer = ctypes.byref(entropy_blob)
    output_blob = _DataBlob()
    flags = 0x1  # CRYPTPROTECT_UI_FORBIDDEN
    try:
        if protect:
            ok = crypt32.CryptProtectData(
                ctypes.byref(input_blob),
                None,
                entropy_pointer,
                None,
                None,
                flags,
                ctypes.byref(output_blob),
            )
        else:
            ok = crypt32.CryptUnprotectData(
                ctypes.byref(input_blob),
                None,
                entropy_pointer,
                None,
                None,
                flags,
                ctypes.byref(output_blob),
            )
        if not ok:
            raise DpapiError(
                "Windows DPAPI failed to protect data"
                if protect
                else "Windows DPAPI failed to unprotect data"
            )
        try:
            return ctypes.string_at(output_blob.pbData, output_blob.cbData)
        finally:
            if output_blob.pbData:
                with contextlib.suppress(Exception):
                    kernel32.LocalFree(ctypes.cast(output_blob.pbData, ctypes.c_void_p))
    except DpapiError:
        raise
    except Exception:
        raise DpapiError(
            "Windows DPAPI failed to protect data"
            if protect
            else "Windows DPAPI failed to unprotect data"
        ) from None


def dpapi_available() -> bool:
    return is_windows()


def dpapi_protect(data: bytes, *, entropy: bytes | None = None) -> bytes:
    """Encrypt bytes for the current Windows user with DPAPI."""
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("data must be bytes")
    return _dpapi_call(bytes(data), protect=True, entropy=entropy)


def dpapi_unprotect(blob: bytes, *, entropy: bytes | None = None) -> bytes:
    """Decrypt bytes previously protected by :func:`dpapi_protect`."""
    if not isinstance(blob, (bytes, bytearray)):
        raise TypeError("blob must be bytes")
    return _dpapi_call(bytes(blob), protect=False, entropy=entropy)
