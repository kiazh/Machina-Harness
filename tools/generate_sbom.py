"""Generate a minimal CycloneDX 1.7 SBOM from the project metadata.

This is intentionally dependency-free: release CI runs it before uploading
artifacts, so the SBOM cannot drift when the build environment lacks an SBOM
library.

When ``uv.lock`` is available (the release checkout always has it), the SBOM
describes the resolved, hash-pinned dependency set. Only declared metadata is
used when no lock is present, which keeps the generator usable in tests and
minimal checkouts.
"""

from __future__ import annotations

import argparse
import json
import re
import tomllib
import uuid
from pathlib import Path
from typing import Any

_NAME_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)")


def _requirement_component(requirement: str) -> tuple[str, str] | None:
    match = _NAME_RE.match(requirement)
    if not match:
        return None
    name = match.group(1)
    version = ""
    remainder = requirement[match.end() :].strip()
    if remainder.startswith("=="):
        version = re.split(r"[;,\s]", remainder[2:], maxsplit=1)[0]
    return name, version


_CYCLONEDX_ALGORITHMS = {
    "md5": "MD5",
    "sha1": "SHA-1",
    "sha256": "SHA-256",
    "sha384": "SHA-384",
    "sha512": "SHA-512",
    "sha3-256": "SHA3-256",
    "sha3-384": "SHA3-384",
    "sha3-512": "SHA3-512",
}


def _hash_entry(value: str) -> dict[str, str] | None:
    algorithm, separator, content = value.partition(":")
    if not separator or not algorithm or not content:
        return None
    normalized = _CYCLONEDX_ALGORITHMS.get(algorithm.lower(), algorithm.upper())
    return {"alg": normalized, "content": content}


def _runtime_closure(lock: dict[str, Any]) -> set[str]:
    """Names reachable from the root project's base dependencies.

    The release wheel contains the base dependency closure only; dev, build,
    and unselected extras in uv.lock are not shipped. A source-tree SBOM that
    lists them is misleading to vulnerability scanners.
    """
    packages = {
        str(package.get("name") or "").strip(): package
        for package in lock.get("package", [])
        if isinstance(package, dict) and str(package.get("name") or "").strip()
    }
    root = None
    for package in packages.values():
        source = package.get("source") or {}
        if "editable" in source or "virtual" in source:
            root = package
            break
    if root is None:
        return set()
    selected: set[str] = set()

    def visit(name: str) -> None:
        if name in selected or name not in packages:
            return
        selected.add(name)
        for dependency in packages[name].get("dependencies", []):
            if isinstance(dependency, dict) and dependency.get("name"):
                visit(str(dependency["name"]))

    for dependency in root.get("dependencies", []):
        if isinstance(dependency, dict) and dependency.get("name"):
            visit(str(dependency["name"]))
    return selected


def _locked_components(lock_file: Path) -> dict[tuple[str, str], dict[str, Any]]:
    lock = tomllib.loads(lock_file.read_text(encoding="utf-8"))
    runtime = _runtime_closure(lock)
    components: dict[tuple[str, str], dict[str, Any]] = {}
    for package in lock.get("package", []):
        if not isinstance(package, dict):
            continue
        name = str(package.get("name") or "").strip()
        if not name:
            continue
        source = package.get("source") or {}
        # The root project is the SBOM subject, not one of its dependencies.
        if "editable" in source or "virtual" in source:
            continue
        if runtime and name not in runtime:
            continue
        version = str(package.get("version") or "")
        purl = f"pkg:pypi/{name.lower()}" + (f"@{version}" if version else "")
        hashes: dict[tuple[str, str], dict[str, str]] = {}
        references: set[str] = set()
        artifacts = []
        sdist = package.get("sdist")
        if isinstance(sdist, dict):
            artifacts.append(sdist)
        artifacts.extend(w for w in package.get("wheels", []) if isinstance(w, dict))
        for artifact in artifacts:
            entry = _hash_entry(str(artifact.get("hash") or ""))
            if entry is not None:
                hashes[(entry["alg"], entry["content"])] = entry
            url = str(artifact.get("url") or "")
            if url:
                references.add(url)
        component: dict[str, Any] = {
            "type": "library",
            "name": name,
            "version": version or "unknown",
            "purl": purl,
            "bom-ref": purl,
        }
        if hashes:
            component["hashes"] = [hashes[key] for key in sorted(hashes)]
        if references:
            component["externalReferences"] = [
                {"type": "distribution", "url": url} for url in sorted(references)
            ]
        registry = source.get("registry") if isinstance(source, dict) else None
        if registry:
            component["properties"] = [{"name": "machina:registry", "value": str(registry)}]
        components[(name.lower(), version)] = component
    return components


def _declared_components(project: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    components: dict[tuple[str, str], dict[str, Any]] = {}
    groups = [project.get("dependencies", [])]
    groups.extend((project.get("optional-dependencies") or {}).values())
    for group in groups:
        for requirement in group:
            parsed = _requirement_component(str(requirement))
            if parsed is None:
                continue
            name, version = parsed
            purl = f"pkg:pypi/{name.lower()}" + (f"@{version}" if version else "")
            components[(name.lower(), version)] = {
                "type": "library",
                "name": name,
                "version": version or "unknown",
                "purl": purl,
                "bom-ref": purl,
            }
    return components


def build_sbom(project_file: Path, lock_file: Path | None = None) -> dict[str, Any]:
    data = tomllib.loads(project_file.read_text(encoding="utf-8"))
    project = data.get("project", {})
    if lock_file is None:
        candidate = project_file.with_name("uv.lock")
        lock_file = candidate if candidate.is_file() else None
    components: dict[tuple[str, str], dict[str, Any]] = {}
    used_lock = False
    if lock_file is not None:
        components = _locked_components(lock_file)
        used_lock = bool(components)
    if not components:
        components = _declared_components(project)
    name = str(project.get("name") or "machina")
    version = str(project.get("version") or "unknown")
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.7",
        "serialNumber": f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, f'machina-sbom:{name}:{version}')}",
        "version": 1,
        "metadata": {
            "component": {
                "type": "application",
                "name": name,
                "version": version,
            },
            "properties": [
                {
                    "name": "machina:resolution",
                    "value": "uv.lock" if used_lock else "pyproject",
                }
            ],
        },
        "components": [components[key] for key in sorted(components)],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path("pyproject.toml"))
    parser.add_argument("--lock", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=Path("dist/sbom.cdx.json"))
    args = parser.parse_args()
    document = build_sbom(args.project, args.lock)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote {args.output} ({len(document['components'])} components)")


if __name__ == "__main__":
    main()
