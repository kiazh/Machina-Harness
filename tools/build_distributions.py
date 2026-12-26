"""Build the reproducible npm launcher and setup-source release artifacts.

The npm launcher downloads a source tarball, verifies its SHA-256, extracts it,
and runs the checkout's installer. Both tarballs must be byte-reproducible so
the hash committed in ``distribution/npm/source.json`` and the Homebrew formula
match the assets uploaded by the release workflow on every platform.

The setup-source archive intentionally excludes ``distribution/`` (including
``source.json`` itself), so its hash does not depend on the hash it records.
"""

from __future__ import annotations

import argparse
import binascii
import hashlib
import io
import json
import os
import struct
import subprocess
import tarfile
import tomllib
from pathlib import Path

SOURCE_FILES = (
    ".env.example",
    "docker-compose.yml",
    "install.ps1",
    "install.sh",
    "LICENSE",
    "README.md",
    "THIRD_PARTY_NOTICES.md",
    "package-lock.json",
    "package.json",
    "pyproject.toml",
    "uv.lock",
)
SOURCE_DIRS = ("machina", "maki", "packages", "skills", "tools", "ui", "web")
SKIP_PARTS = frozenset(
    {
        ".git",
        ".venv",
        ".build",
        "build",
        "__pycache__",
        "node_modules",
        "target",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".DS_Store",
    }
)
SKIP_SUFFIXES = (".pyc", ".pyo")
# Maintainer-only tooling must not ride along in installed source copies.
EXCLUDE_TREES = frozenset({"tools/harness_optimize", "maki/bench"})
_FIXED_MTIME = 1_704_067_200  # 2024-01-01T00:00:00Z


def _version(root: Path) -> str:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    return str(project["project"]["version"])


def _add_file(tar: tarfile.TarFile, source: Path, name: str, *, mode: int = 0o644) -> None:
    info = tar.gettarinfo(str(source), arcname=name)
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.mtime = _FIXED_MTIME
    info.pax_headers = {}
    # Never derive the mode from the local checkout: git does not preserve
    # executable bits consistently across platforms, which would make the
    # published hash differ from CI's rebuild.
    info.mode = mode
    with source.open("rb") as handle:
        tar.addfile(info, handle)


def _tracked_files(root: Path) -> set[str] | None:
    """Return tracked relative paths, or None outside a git checkout."""
    try:
        raw = subprocess.check_output(
            ["git", "-C", str(root), "ls-files", "-z"],
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return {part for part in raw.decode("utf-8", "replace").split("\0") if part}


def _add_tree(
    tar: tarfile.TarFile,
    root: Path,
    directory: Path,
    prefix: str,
    tracked: set[str] | None,
) -> None:
    for current, dirs, files in os.walk(directory):
        dirs[:] = sorted(
            name for name in dirs if name not in SKIP_PARTS and not name.endswith(SKIP_SUFFIXES)
        )
        current_path = Path(current)
        relative = current_path.relative_to(root)
        if relative.as_posix() in EXCLUDE_TREES:
            dirs[:] = []
            continue
        included = []
        for name in sorted(files):
            if name in SKIP_PARTS or name.endswith(SKIP_SUFFIXES):
                continue
            source = current_path / name
            relative_name = (relative / name).as_posix()
            if not source.is_file():
                continue
            if tracked is not None and relative_name not in tracked:
                continue
            included.append((source, relative_name))
        if not included:
            continue
        info = tarfile.TarInfo(f"{prefix}/{relative.as_posix()}")
        info.type = tarfile.DIRTYPE
        info.mode = 0o755
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        info.mtime = _FIXED_MTIME
        info.pax_headers = {}
        tar.addfile(info)
        for source, relative_name in included:
            _add_file(tar, source, f"{prefix}/{relative_name}")


def _store_gzip(data: bytes) -> bytes:
    """Emit a gzip stream using stored deflate blocks (no zlib output).

    Stored blocks are part of the deflate wire format, so this is independent
    of the local zlib implementation and produces identical bytes on macOS,
    Linux, and Windows.
    """
    output = bytearray(b"\x1f\x8b\x08\x00" + b"\x00\x00\x00\x00" + b"\x00\xff")
    total = len(data)
    if total == 0:
        output += b"\x01\x00\x00\xff\xff"
    else:
        offset = 0
        while offset < total:
            chunk = data[offset : offset + 65535]
            offset += len(chunk)
            final = offset >= total
            output.append(0x01 if final else 0x00)
            length = len(chunk)
            output += struct.pack("<HH", length, length ^ 0xFFFF)
            output += chunk
    output += struct.pack("<I", binascii.crc32(data) & 0xFFFFFFFF)
    output += struct.pack("<I", total & 0xFFFFFFFF)
    return bytes(output)


def _gzip_tar(build) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        build(tar)
    return _store_gzip(buffer.getvalue())


def build_setup_source(root: Path) -> tuple[bytes, str]:
    version = _version(root)
    prefix = f"machina-harness-{version}"
    tracked = _tracked_files(root)

    def build(tar: tarfile.TarFile) -> None:
        info = tarfile.TarInfo(prefix)
        info.type = tarfile.DIRTYPE
        info.mode = 0o755
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        info.mtime = _FIXED_MTIME
        info.pax_headers = {}
        tar.addfile(info)
        for name in SOURCE_FILES:
            source = root / name
            if source.is_file() and (tracked is None or name in tracked):
                _add_file(tar, source, f"{prefix}/{name}")
        for name in SOURCE_DIRS:
            directory = root / name
            if directory.is_dir():
                _add_tree(tar, root, directory, prefix, tracked)

    payload = _gzip_tar(build)
    return payload, hashlib.sha256(payload).hexdigest()


def build_npm_launcher(root: Path) -> tuple[bytes, str]:
    package_dir = root / "distribution" / "npm"

    def build(tar: tarfile.TarFile) -> None:
        for name in ("package.json", "source.json"):
            _add_file(tar, package_dir / name, f"package/{name}")
        _add_file(
            tar,
            package_dir / "bin" / "machina.cjs",
            "package/bin/machina.cjs",
            mode=0o755,
        )

    payload = _gzip_tar(build)
    return payload, hashlib.sha256(payload).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--output", type=Path, default=Path("dist"))
    args = parser.parse_args()
    root = args.root.resolve()
    version = _version(root)
    args.output.mkdir(parents=True, exist_ok=True)

    source, source_hash = build_setup_source(root)
    source_name = f"machina-setup-source-{version}.tar.gz"
    (args.output / source_name).write_bytes(source)

    launcher, launcher_hash = build_npm_launcher(root)
    launcher_name = f"machina-harness-{version}.tgz"
    (args.output / launcher_name).write_bytes(launcher)

    recorded = json.loads((root / "distribution/npm/source.json").read_text(encoding="utf-8"))
    if recorded.get("sha256") != source_hash:
        raise SystemExit(
            "distribution/npm/source.json does not match the built setup source: "
            f"recorded {recorded.get('sha256')!r}, built {source_hash!r}"
        )
    print(
        json.dumps(
            {
                source_name: source_hash,
                launcher_name: launcher_hash,
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
