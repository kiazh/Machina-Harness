"""Build a nightly npm launcher pinned to an immutable main source archive.

The stable ``latest`` channel stays checksum-pinned to a release. This script
produces a separate ``nightly`` package whose source URL names the commit, so
an already-published nightly keeps verifying against the bytes it shipped with
even after a newer nightly is uploaded.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from build_distributions import build_npm_launcher, build_setup_source

REPO = "kiazh/Machina-Harness"
NIGHTLY_TAG = "nightly"


def _version(root: Path) -> str:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    return str(project["project"]["version"])


def _commit(root: Path) -> str:
    return subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "--short=7", "HEAD"],
        text=True,
    ).strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, default=Path("dist"))
    args = parser.parse_args()
    root = args.root.resolve()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)

    base_version = _version(root)
    commit = _commit(root)
    date = datetime.now(UTC).strftime("%Y%m%d")
    nightly_version = f"0.0.0-nightly.{date}.{commit}"
    source_name = f"machina-setup-source-nightly-{commit}.tar.gz"

    source, source_hash = build_setup_source(root)
    (output / source_name).write_bytes(source)

    package_dir = root / "distribution" / "npm"
    package_path = package_dir / "package.json"
    source_path = package_dir / "source.json"
    original_package = package_path.read_text(encoding="utf-8")
    original_source = source_path.read_text(encoding="utf-8")
    try:
        package = json.loads(original_package)
        package["version"] = nightly_version
        package_path.write_text(json.dumps(package, indent=2) + "\n", encoding="utf-8")
        source_manifest = json.loads(original_source)
        source_manifest["url"] = (
            f"https://github.com/{REPO}/releases/download/{NIGHTLY_TAG}/{source_name}"
        )
        source_manifest["sha256"] = source_hash
        source_path.write_text(json.dumps(source_manifest, indent=2) + "\n", encoding="utf-8")
        launcher, launcher_hash = build_npm_launcher(root)
    finally:
        package_path.write_text(original_package, encoding="utf-8")
        source_path.write_text(original_source, encoding="utf-8")

    launcher_name = f"machina-harness-{nightly_version}.tgz"
    (output / launcher_name).write_bytes(launcher)
    report = {
        "base_version": base_version,
        "nightly_version": nightly_version,
        "commit": commit,
        "source_name": source_name,
        "source_sha256": source_hash,
        "launcher_name": launcher_name,
        "launcher_sha256": launcher_hash,
    }
    (output / "nightly.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
