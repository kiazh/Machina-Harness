"""Work Receipt bundle export/load.

Bundle layout (deterministic):

- ``receipt.json`` — signed (or explicitly unsigned) Work Receipt v0.1 document
- ``bundle-manifest.json`` — SHA-256 + byte size for every bundled file
- ``README.md`` — human summary
- ``receipt.html`` — self-contained static viewer
- ``attestations/`` — in-toto Statement, SLSA-style provenance, in-toto
  test-result predicate, CycloneDX ABOM profile
- ``evidence/`` — only present with explicit opt-in (redacted diff excerpt)

Default export carries hashes, counts, and redacted summaries only.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from machina.receipts.canonical import (
    SCHEMA_VERSION,
    pretty_json,
    safe_relative_path,
    sha256_bytes,
)
from machina.receipts.reports import render_receipt_viewer_html
from machina.receipts.schema import (
    BUNDLE_VERSION,
    validate_bundle_manifest,
    validate_receipt,
)
from machina.receipts.signing import (
    SigningError,
    sign_receipt,
    sign_with_sigstore,
    unsigned_receipt_hash,
)
from machina.receipts.standards import export_attestations

MAX_BUNDLE_FILE_BYTES = 16 * 1024 * 1024
MAX_BUNDLE_FILES = 200


class BundleError(ValueError):
    """Bundle could not be read or written safely."""


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = value
    return out


def _reject_constant(value: str) -> Any:
    raise ValueError(f"non-canonical JSON constant: {value}")


def parse_strict_json(text: str) -> Any:
    """Parse JSON rejecting duplicate keys and NaN/Infinity."""
    return json.loads(
        text,
        object_pairs_hook=_reject_duplicates,
        parse_constant=_reject_constant,
    )


def _read_bounded(path: Path, limit: int) -> str:
    try:
        info = path.lstat()
    except OSError as error:
        raise BundleError(f"cannot read {path.name}: {type(error).__name__}") from error
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise BundleError(f"{path.name} must be a regular file (symlinks rejected)")
    if info.st_size > limit:
        raise BundleError(f"{path.name} exceeds size bound ({limit} bytes)")
    return path.read_text(encoding="utf-8")


@dataclass
class LoadedBundle:
    receipt: dict[str, Any]
    raw_receipt_hash: str | None = None
    manifest: dict[str, Any] | None = None
    manifest_errors: list[dict[str, str]] = field(default_factory=list)
    bundle_dir: Path | None = None
    source: str = "file"
    extra_files: list[str] = field(default_factory=list)
    symlinks: list[str] = field(default_factory=list)


def receipt_summary_markdown(receipt: dict[str, Any]) -> str:
    task = receipt.get("task") or {}
    workspace = receipt.get("workspace") or {}
    authority = receipt.get("authority") or {}
    usage = receipt.get("usage") or {}
    cost = usage.get("cost") or {}
    disclosures = receipt.get("disclosures") or {}
    checks = receipt.get("checks") or []
    actions = receipt.get("actions") or []
    lines = [
        "## Machina Work Receipt",
        "",
        f"- **Receipt:** `{receipt.get('receipt_id')}` ({receipt.get('receipt_version')})",
        f"- **Provenance:** `{receipt.get('provenance_level')}` via `{(receipt.get('provenance') or {}).get('capture')}`",
        f"- **Turn:** session `{task.get('session_id')}` / turn `{task.get('turn_id')}`",
        f"- **Task prompt hash:** `{task.get('prompt_sha256')}`",
        f"- **Repo/base:** `{workspace.get('repo') or workspace.get('workspace_name')}` @ `{workspace.get('base_commit') or 'n/a'}`",
        f"- **Diff binding:** `{workspace.get('diff_hash')}` over {len(workspace.get('files') or [])} file(s)",
        f"- **Authority:** mode `{authority.get('mode')}`, {len(authority.get('approvals') or [])} approval(s), {len(authority.get('grants') or [])} grant(s)",
        f"- **Checks:** {sum(1 for c in checks if c.get('result') == 'pass')}/{len(checks)} passing; "
        f"{sum(1 for c in checks if c.get('on_final_diff'))} on final diff",
        f"- **Actions:** {len(actions)}",
        f"- **Usage:** {usage.get('requests', 0)} request(s), {usage.get('usage_basis')} basis, "
        f"cost {'known' if cost.get('known') else 'unknown'}"
        + (f" (${cost.get('usd')})" if cost.get("usd") is not None else ""),
        f"- **Disclosures:** {', '.join(disclosures.get('flags') or []) or 'none'}",
        "",
        "What this proves: the harness recorded the bound files, approvals, actions, and check runs "
        "listed in the receipt. What this does not prove: program correctness, absence of secrets, "
        "or effects outside observed actions. See `limits_disclosed` in `receipt.json`.",
    ]
    return "\n".join(lines) + "\n"


def render_receipt_readme(receipt: dict[str, Any]) -> str:
    return (
        "# Machina Work Receipt bundle\n\n" + receipt_summary_markdown(receipt) + "\n## Files\n\n"
        "- `receipt.json` — canonical Work Receipt v0.1 document (hash excludes `signatures`/`receipt_hash`)\n"
        "- `bundle-manifest.json` — SHA-256 of each bundled file\n"
        "- `receipt.html` — static report; open in any browser (no scripts, no network)\n"
        "- `attestations/` — in-toto/SLSA/test-result/CycloneDX ABOM alignment profiles\n\n"
        "Verify with:\n\n```bash\nmachina receipt verify <bundle-dir> --policy <policy.json|policy.yaml> --repo .\n```\n"
    )


def _write_bundle_file(root: Path, relative: str, data: bytes) -> None:
    normalized = safe_relative_path(relative)
    if normalized is None:
        raise BundleError(f"unsafe bundle path: {relative!r}")
    current = root
    for part in normalized.split("/")[:-1]:
        current = current / part
        if current.is_symlink():
            raise BundleError("bundle output path contains a symlink")
        current.mkdir(mode=0o700, exist_ok=True)
    target = current / normalized.split("/")[-1]
    if target.is_symlink():
        raise BundleError("bundle output file is a symlink")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)


def build_bundle_files(
    receipt: dict[str, Any],
    *,
    sign: bool = True,
    signer: str = "local",
    key: Any | None = None,
    key_path: Path | None = None,
    runner: Any | None = None,
    include_evidence: bool = False,
    evidence_files: dict[str, str] | None = None,
    extra_limits: list[str] | None = None,
) -> tuple[dict[str, bytes], dict[str, Any]]:
    """Return ({relative path: bytes}, signed receipt) without touching disk."""
    document = dict(receipt)
    if extra_limits:
        document["limits_disclosed"] = [*(document.get("limits_disclosed") or []), *extra_limits]
    if signer == "none" or not sign:
        document.pop("signatures", None)
    elif signer == "local":
        document = sign_receipt(document, key=key, key_path=key_path)
    elif signer == "sigstore":
        document = sign_with_sigstore(document, runner=runner)
    else:
        raise SigningError(f"unknown signer: {signer!r}")
    errors = validate_receipt(document)
    if errors:
        first = errors[0]
        raise BundleError(f"refusing to export invalid receipt: {first['path']} {first['code']}")
    files: dict[str, bytes] = {}
    receipt_text = pretty_json(document)
    files["receipt.json"] = receipt_text.encode("utf-8")
    files["README.md"] = render_receipt_readme(document).encode("utf-8")
    files["receipt.html"] = render_receipt_viewer_html(document).encode("utf-8")
    for name, payload in export_attestations(document).items():
        files[f"attestations/{name}"] = pretty_json(payload).encode("utf-8")
    evidence = evidence_files or {}
    if include_evidence:
        for name, content in evidence.items():
            normalized = safe_relative_path(name)
            if normalized is None or not normalized.startswith("evidence/"):
                raise BundleError("evidence files must live under evidence/ with safe names")
            text = str(content)
            if len(text.encode("utf-8")) > 2_000_000:
                raise BundleError("evidence file exceeds 2 MB bound")
            files[normalized] = text.encode("utf-8")
    manifest_entries = [
        {"path": path, "sha256": sha256_bytes(data), "bytes": len(data)}
        for path, data in sorted(files.items())
    ]
    manifest = {
        "bundle_version": BUNDLE_VERSION,
        "receipt_version": SCHEMA_VERSION,
        "receipt_id": document.get("receipt_id"),
        "receipt_hash": unsigned_receipt_hash(document),
        "files": manifest_entries,
        "signature_labels": [
            {
                "alg": sig.get("alg"),
                "label": sig.get("label"),
                "trust_anchor": sig.get("trust_anchor"),
                "identity": sig.get("identity"),
            }
            for sig in (document.get("signatures") or [])
            if isinstance(sig, dict)
        ],
    }
    files["bundle-manifest.json"] = pretty_json(manifest).encode("utf-8")
    return files, document


def export_bundle(
    receipt: dict[str, Any],
    out_dir: str | Path,
    *,
    sign: bool = True,
    signer: str = "local",
    key: Any | None = None,
    key_path: Path | None = None,
    runner: Any | None = None,
    include_evidence: bool = False,
    evidence_files: dict[str, str] | None = None,
    extra_limits: list[str] | None = None,
) -> dict[str, Any]:
    """Write a deterministic bundle directory and return a summary."""
    files, document = build_bundle_files(
        receipt,
        sign=sign,
        signer=signer,
        key=key,
        key_path=key_path,
        runner=runner,
        include_evidence=include_evidence,
        evidence_files=evidence_files,
        extra_limits=extra_limits,
    )
    root = Path(out_dir).expanduser()
    if root.exists() and root.is_symlink():
        raise BundleError("output directory must not be a symlink")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Remove files listed by a previous bundle manifest that are not part of
    # this export so stale artifacts cannot linger next to the fresh bundle.
    previous_manifest = root / "bundle-manifest.json"
    if previous_manifest.is_file() and not previous_manifest.is_symlink():
        try:
            previous = parse_strict_json(previous_manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
        if isinstance(previous, dict):
            for item in previous.get("files") or []:
                if not isinstance(item, dict):
                    continue
                rel = safe_relative_path(item.get("path"))
                if not rel or rel in files:
                    continue
                stale = root / rel
                try:
                    if stale.is_file() and not stale.is_symlink():
                        stale.unlink()
                except OSError:
                    pass
    for relative, data in files.items():
        _write_bundle_file(root, relative, data)
    return {
        "outDir": str(root.resolve()),
        "receiptId": document.get("receipt_id"),
        "receiptHash": unsigned_receipt_hash(document),
        "files": sorted(files),
        "bytes": sum(len(data) for data in files.values()),
        "signatureLabels": [
            {"label": sig.get("label"), "identity": sig.get("identity")}
            for sig in (document.get("signatures") or [])
            if isinstance(sig, dict)
        ],
        "receipt": document,
    }


def _statement_receipt(document: Any) -> dict[str, Any] | None:
    if not isinstance(document, dict):
        return None
    predicate = document.get("predicate")
    if isinstance(predicate, dict) and isinstance(predicate.get("receipt"), dict):
        candidate = predicate["receipt"]
        if candidate.get("receipt_version") == SCHEMA_VERSION:
            return candidate
    return None


def load_bundle(path: str | Path, *, max_bytes: int = 8_000_000) -> LoadedBundle:
    """Load a bundle directory or receipt JSON file with strict parsing."""
    target = Path(path).expanduser()
    if target.is_dir():
        root = target
        receipt_path = root / "receipt.json"
        if not receipt_path.exists():
            raise BundleError("bundle directory has no receipt.json")
        text = _read_bounded(receipt_path, max_bytes)
        try:
            receipt = parse_strict_json(text)
        except (ValueError, UnicodeDecodeError) as error:
            raise BundleError(f"receipt.json is not valid JSON: {error}") from error
        if not isinstance(receipt, dict):
            raise BundleError("receipt.json must contain a JSON object")
        loaded = LoadedBundle(receipt=receipt, bundle_dir=root, source="bundle")
        raw_hash = receipt.get("receipt_hash")
        loaded.raw_receipt_hash = raw_hash if isinstance(raw_hash, str) else None
        manifest_path = root / "bundle-manifest.json"
        if manifest_path.exists():
            try:
                manifest_text = _read_bounded(manifest_path, max_bytes)
                manifest = parse_strict_json(manifest_text)
            except BundleError as error:
                loaded.manifest_errors.append(
                    {
                        "path": "bundle-manifest.json",
                        "code": "manifest_unreadable",
                        "detail": str(error),
                    }
                )
                manifest = None
            except (ValueError, UnicodeDecodeError) as error:
                loaded.manifest_errors.append(
                    {
                        "path": "bundle-manifest.json",
                        "code": "manifest_malformed",
                        "detail": str(error),
                    }
                )
                manifest = None
            if manifest is not None:
                if isinstance(manifest, dict):
                    loaded.manifest = manifest
                    errors = validate_bundle_manifest(manifest)
                    loaded.manifest_errors.extend(errors)
                    listed: set[str] = set()
                    for item in manifest.get("files") or []:
                        if not isinstance(item, dict):
                            continue
                        rel = safe_relative_path(item.get("path"))
                        if rel is None:
                            loaded.manifest_errors.append(
                                {
                                    "path": str(item.get("path")),
                                    "code": "manifest_path_unsafe",
                                    "detail": "unsafe manifest path",
                                }
                            )
                            continue
                        listed.add(rel)
                        file_path = root / rel
                        if not file_path.exists():
                            loaded.manifest_errors.append(
                                {
                                    "path": rel,
                                    "code": "manifest_file_missing",
                                    "detail": "listed bundle file is missing",
                                }
                            )
                            continue
                        try:
                            data = _read_bounded_bytes(file_path, max_bytes)
                        except BundleError as error:
                            loaded.manifest_errors.append(
                                {"path": rel, "code": "manifest_file_unsafe", "detail": str(error)}
                            )
                            continue
                        if sha256_bytes(data) != str(item.get("sha256")) or len(data) != item.get(
                            "bytes"
                        ):
                            loaded.manifest_errors.append(
                                {
                                    "path": rel,
                                    "code": "bundle_file_hash_mismatch",
                                    "detail": "bundled file differs from bundle-manifest.json",
                                }
                            )
                    if "receipt.json" not in listed:
                        loaded.manifest_errors.append(
                            {
                                "path": "receipt.json",
                                "code": "manifest_receipt_unlisted",
                                "detail": "receipt.json is not listed in bundle-manifest.json",
                            }
                        )
                    actual: set[str] = set()
                    for dirpath, dirnames, filenames in os.walk(root):
                        dirnames[:] = sorted(dirnames)
                        for filename in sorted(filenames):
                            full = Path(dirpath) / filename
                            rel = full.relative_to(root).as_posix()
                            if full.is_symlink():
                                loaded.symlinks.append(rel)
                                continue
                            actual.add(rel)
                    loaded.extra_files = sorted(actual - listed - {"bundle-manifest.json"})
                else:
                    loaded.manifest_errors.append(
                        {
                            "path": "bundle-manifest.json",
                            "code": "manifest_malformed",
                            "detail": "manifest must be an object",
                        }
                    )
        return loaded
    if not target.exists():
        raise BundleError(f"bundle not found: {target}")
    text = _read_bounded(target, max_bytes)
    try:
        document = parse_strict_json(text)
    except (ValueError, UnicodeDecodeError) as error:
        raise BundleError(f"receipt file is not valid JSON: {error}") from error
    if not isinstance(document, dict):
        raise BundleError("receipt file must contain a JSON object")
    receipt = document
    source = "file"
    if document.get("receipt_version") != SCHEMA_VERSION:
        wrapped = _statement_receipt(document)
        if wrapped is not None:
            receipt = wrapped
            source = "in-toto-statement"
    raw_hash = receipt.get("receipt_hash")
    return LoadedBundle(
        receipt=receipt,
        raw_receipt_hash=raw_hash if isinstance(raw_hash, str) else None,
        manifest=None,
        manifest_errors=[],
        bundle_dir=None,
        source=source,
    )


def _read_bounded_bytes(path: Path, limit: int) -> bytes:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise BundleError("must be a regular file (symlinks rejected)")
    if info.st_size > limit:
        raise BundleError(f"file exceeds size bound ({limit} bytes)")
    return path.read_bytes()


def receipt_digest_for_filename(receipt_id: Any) -> str:
    text = str(receipt_id or "receipt")
    safe = "".join(ch for ch in text if ch.isalnum() or ch in "-_.")
    return safe[:80] or "receipt"


__all__ = [
    "BundleError",
    "LoadedBundle",
    "build_bundle_files",
    "export_bundle",
    "load_bundle",
    "parse_strict_json",
    "receipt_digest_for_filename",
    "receipt_summary_markdown",
    "render_receipt_readme",
]
