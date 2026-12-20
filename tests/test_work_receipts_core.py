"""Pure/core tests for Work Receipt v0.1: canonicalization, redaction, signing,
bundle export, standards, policy, re-execution, wrapper, GitHub flows, CLI."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from machina.receipts import (
    bundle as bundle_mod,
)
from machina.receipts import (
    fraud_bench,
    github,
    reexecute,
    reports,
    rules,
    schema,
    signing,
    standards,
    verify,
    wrapper,
)
from machina.receipts import (
    policy as policy_mod,
)
from machina.receipts.canonical import (
    CanonicalError,
    canonical_bytes,
    canonical_json,
    pretty_json,
    redact_text,
    resolve_inside,
    safe_relative_path,
    sha256_bytes,
    sha256_file,
    sha256_json,
    sha256_text,
)
from machina.receipts.rules import compute_diff_hash, compute_manifest_hash

ROOT = Path(__file__).resolve().parents[1]


def _key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


def _repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True)
    fraud_bench._git(repo, "init", "-q", "-b", "main")
    fraud_bench._git(repo, "config", "user.email", "core@example.test")
    fraud_bench._git(repo, "config", "user.name", "Core")
    (repo / "app.py").write_text("value = 1\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "other.py").write_text("other = 1\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    fraud_bench._git(repo, "add", ".")
    fraud_bench._git(repo, "commit", "-qm", "base")
    return repo


def _clean_context(tmp_path: Path, *, test_edit: bool = False, approval: dict | None = None):
    repo = _repo(tmp_path)
    receipt = fraud_bench._build_receipt(repo, test_edit=test_edit, approval=approval)
    bundle = tmp_path / "bundle"
    key = _key()
    bundle_mod.export_bundle(receipt, bundle, signer="local", key=key)
    return repo, receipt, bundle, key


def _tree_snapshot(root: Path) -> dict[str, tuple[int, str]]:
    out: dict[str, tuple[int, str]] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(root).as_posix()
        if rel.startswith(".git/"):
            continue
        out[rel] = (path.stat().st_size, sha256_file(path))
    return out


# ─── canonicalization / hashing ─────────────────────────────────────────────


def test_canonical_json_is_strict_and_deterministic():
    value = {"b": 1, "a": [True, None, "x", {"z": 1.5}]}
    assert canonical_json(value) == '{"a":[true,null,"x",{"z":1.5}],"b":1}'
    assert canonical_json({"a": 1, "b": 2}) == canonical_json({"b": 2, "a": 1})
    assert canonical_bytes(value) == canonical_json(value).encode("utf-8")
    assert pretty_json({"b": 1, "a": 2}).endswith("\n")
    with pytest.raises(CanonicalError):
        canonical_json({"x": float("nan")})
    with pytest.raises(CanonicalError):
        canonical_json({1: "int key"})
    with pytest.raises(CanonicalError):
        canonical_json({"x": 2**60})
    with pytest.raises(CanonicalError):
        canonical_json({"x": object()})
    # sha256_file streams large files and enforces an optional size bound.
    target = Path(os.environ.get("TMPDIR", "/tmp")) / f"wr-big-{os.getpid()}.bin"
    try:
        target.write_bytes(b"a" * (2 * 1024 * 1024 + 7))
        assert sha256_file(target) == sha256_bytes(b"a" * (2 * 1024 * 1024 + 7))
        with pytest.raises(ValueError):
            sha256_file(target, max_bytes=1024)
    finally:
        target.unlink(missing_ok=True)
    assert sha256_json({"a": 1}) == sha256_text('{"a":1}')


def test_redaction_and_minimization_scrub_secrets():
    samples = [
        "Authorization: Bearer abcdefghijklmnop12345",
        "api_key=\x73k-live-1234567890abcdef",
        "https://user:supersecret@example.test/path",
        "token \x67hp_abcdefghijklmnopqrstuvwxyz0123456789",
        "\x2d----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBg\n-----END PRIVATE KEY-----",
    ]
    for sample in samples:
        redacted = redact_text(sample)
        assert "supersecret" not in redacted
        assert "abcdefghijklmnop" not in redacted
        assert "sk-live" not in redacted
        assert "PRIVATE KEY" not in redacted
        assert len(redact_text("x" * 5000, limit=240)) == 240
    assert redact_text("") == ""
    assert redact_text(None) == ""


def test_safe_path_and_symlink_containment(tmp_path):
    for unsafe in (
        "../etc/passwd",
        "/etc/passwd",
        "a/../../b",
        "a\\b",
        "C:/x",
        "x\x00y",
        "",
        None,
        ".",
    ):
        assert safe_relative_path(unsafe) is None
    assert safe_relative_path("./a//b/./c") == "a/b/c"
    root = tmp_path / "root"
    root.mkdir()
    (root / "ok.txt").write_text("ok")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (root / "link.txt").symlink_to(outside)
    (root / "dir").mkdir()
    (root / "dir" / "escape").symlink_to(tmp_path)
    assert resolve_inside(root, "ok.txt") == (root / "ok.txt").resolve()
    assert resolve_inside(root, "link.txt") is None
    assert resolve_inside(root, "dir/escape/outside.txt") is None
    assert resolve_inside(root, "../outside.txt") is None


# ─── signing / trust anchors ────────────────────────────────────────────────


def test_local_key_permissions_labels_and_signature_verification(tmp_path, monkeypatch):
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path / "home"))
    info = signing.local_public_key_info()
    key_path = Path(info["key_path"])
    assert key_path == tmp_path / "home" / "keys" / "receipt_ed25519.key"
    assert (key_path.stat().st_mode & 0o777) == 0o600
    assert (key_path.parent.stat().st_mode & 0o777) == 0o700
    assert info["label"] == "unsigned-local"
    assert info["identity"] == "untrusted-local-identity"
    receipt = fraud_bench._build_receipt(_repo(tmp_path))
    signed_a = signing.sign_receipt(receipt)
    signed_b = signing.sign_receipt(receipt)
    assert (
        signed_a["receipt_hash"]
        == signed_b["receipt_hash"]
        == signing.unsigned_receipt_hash(receipt)
    )
    sig = signed_a["signatures"][0]
    assert sig["label"] == "unsigned-local"
    assert sig["identity"] == "untrusted-local-identity"
    assert sig["trust_anchor"] == "local-key"
    assert sig["signature"] == signed_b["signatures"][0]["signature"]
    ok, detail = signing.verify_ed25519_signature(signed_a, sig)
    assert ok, detail
    tampered = copy.deepcopy(signed_a)
    tampered["actions"][0]["duration_ms"] = 1
    ok, _ = signing.verify_ed25519_signature(tampered, sig)
    assert not ok
    wrong_scheme = {**sig, "scheme": "other"}
    ok, _ = signing.verify_ed25519_signature(signed_a, wrong_scheme)
    assert not ok
    # Symlink keys are refused, and existing broad permissions are tightened.
    os.chmod(key_path, 0o644)
    signing.load_or_create_local_key()
    assert (key_path.stat().st_mode & 0o777) == 0o600
    link = key_path.parent / "linked.key"
    link.symlink_to(key_path)
    with pytest.raises(signing.SigningError):
        signing.load_or_create_local_key(link)
    # Sigstore path fails closed without explicit opt-in/tooling.
    monkeypatch.delenv("MACHINA_RECEIPT_SIGSTORE", raising=False)
    with pytest.raises(signing.SigningError):
        signing.sign_with_sigstore(receipt)


def test_trust_anchor_policy_rows(tmp_path, monkeypatch):
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path / "home"))
    repo = _repo(tmp_path)
    receipt = fraud_bench._build_receipt(repo)
    bundle = tmp_path / "bundle"
    bundle_mod.export_bundle(receipt, bundle, signer="local")
    loaded = bundle_mod.load_bundle(bundle)
    pub = loaded.receipt["signatures"][0]["public_key"]
    key_id = loaded.receipt["signatures"][0]["key_id"]
    base = {"name": "trust-test", "required_checks": ["pytest -q"], "test_edit_policy": "forbid"}
    good = verify.verify_bundle(
        bundle, policy={**base, "trust": {"local_public_keys": [key_id]}}, repo=repo
    )
    assert not [row for row in good["rows"] if row["status"] == "fail"]
    wrong_pin = verify.verify_bundle(
        bundle, policy={**base, "trust": {"local_public_keys": ["deadbeef"]}}, repo=repo
    )
    rows = {row["id"]: row for row in wrong_pin["rows"]}
    assert rows["receipt.trust_anchor"]["status"] == "fail"
    assert "local_key_not_pinned" in rows["receipt.trust_anchor"]["detail"]
    no_local = verify.verify_bundle(
        bundle, policy={**base, "trust": {"allow_local_identity": False}}, repo=repo
    )
    assert {row["id"]: row for row in no_local["rows"]}["receipt.trust_anchor"]["status"] == "fail"
    unsigned_bundle = tmp_path / "unsigned"
    # Export without signatures directly (unsigned receipt still labeled).
    unsigned = copy.deepcopy(receipt)
    unsigned["receipt_hash"] = signing.unsigned_receipt_hash(unsigned)
    unsigned_bundle.mkdir()
    (unsigned_bundle / "receipt.json").write_text(pretty_json(unsigned), encoding="utf-8")
    no_sig = verify.verify_bundle(unsigned_bundle, policy=base, repo=repo)
    assert {row["id"]: row for row in no_sig["rows"]}["receipt.signature"]["status"] == "fail"
    allowed_unsigned = verify.verify_bundle(
        unsigned_bundle, policy={**base, "trust": {"require_signature": False}}, repo=repo
    )
    assert {row["id"]: row for row in allowed_unsigned["rows"]}["receipt.signature"][
        "status"
    ] == "warn"
    del pub


# ─── bundle / standards / HTML / SARIF ──────────────────────────────────────


def test_bundle_export_layout_standards_html_sarif_and_no_secret_leak(tmp_path):
    repo, receipt, bundle, _key = _clean_context(tmp_path)
    files = sorted(
        path.relative_to(bundle).as_posix() for path in bundle.rglob("*") if path.is_file()
    )
    assert files == [
        "README.md",
        "attestations/cyclonedx-abom.json",
        "attestations/in-toto-statement.json",
        "attestations/slsa-provenance.json",
        "attestations/test-result.json",
        "bundle-manifest.json",
        "receipt.html",
        "receipt.json",
    ]
    total = sum((bundle / rel).stat().st_size for rel in files)
    assert total < 50_000
    loaded = bundle_mod.load_bundle(bundle)
    assert loaded.manifest_errors == []
    assert loaded.extra_files == []
    assert loaded.receipt["provenance_level"] == "runtime_bound"
    # Standards exporters.
    standard_docs = standards.export_attestations(loaded.receipt)
    statement = standard_docs["in-toto-statement.json"]
    assert statement["_type"] == "https://in-toto.io/Statement/v1"
    assert statement["subject"][0]["name"] == "app.py"
    assert statement["subject"][0]["digest"]["sha256"] == sha256_text("value = 2\n")
    slsa = standard_docs["slsa-provenance.json"]
    assert slsa["predicateType"] == "https://slsa.dev/provenance/v1"
    assert slsa["predicate"]["buildDefinition"]["externalParameters"]["workspace"]["baseCommit"]
    assert slsa["predicate"]["runDetails"]["builder"]["id"].endswith("/machina")
    assert "not a" in slsa["predicate"]["machina"]["note"].lower()
    test_result = standard_docs["test-result.json"]
    assert test_result["predicateType"] == "https://in-toto.io/attestation/test-result/v0.1"
    assert test_result["predicate"]["result"] == "passed"
    assert test_result["predicate"]["tests"][0]["command"] == "pytest -q"
    abom = standard_docs["cyclonedx-abom.json"]
    assert abom["bomFormat"] == "CycloneDX"
    assert abom["metadata"]["component"]["properties"]
    assert any(
        prop["name"] == "machina:certified" and prop["value"] == "false"
        for prop in abom["properties"]
    )
    assert abom["components"]  # artifact component is included with SHA-256
    # Static HTML has no scripts/external URLs.
    html_text = (bundle / "receipt.html").read_text(encoding="utf-8")
    assert "<script" not in html_text.lower()
    assert "http://" not in html_text and "https://" not in html_text
    assert "What this proves / does not prove" in html_text
    assert "unsigned-local" not in html_text or "Provenance" in html_text
    # SARIF shape.
    result = verify.verify_bundle(bundle, policy=fraud_bench._base_policy(), repo=repo)
    assert result["status"] == "pass"
    sarif = reports.to_sarif(result)
    assert sarif["version"] == "2.1.0"
    assert sarif["runs"][0]["tool"]["driver"]["name"] == "machina-receipts"
    assert sarif["runs"][0]["results"] == []
    human = reports.render_human(result)
    assert "Work Receipt verification: PASS" in human
    assert "[PASS] receipt.schema" in human
    # Report HTML escapes adversarial text.
    evil = copy.deepcopy(result)
    evil["rows"].append(
        {
            "id": "x",
            "category": "c",
            "status": "fail",
            "detail": "<script>alert(1)</script>",
            "title": "x",
        }
    )
    html_bad = reports.render_html(evil, loaded.receipt)
    assert "<script>alert(1)</script>" not in html_bad
    assert "&lt;script&gt;" in html_bad
    # Evidence is opt-in only.
    evidence_bundle = tmp_path / "evidence-bundle"
    ev = bundle_mod.export_bundle(
        loaded.receipt,
        evidence_bundle,
        signer="none",
        include_evidence=True,
        evidence_files={"evidence/manifest.json": "{}"},
    )
    assert "evidence/manifest.json" in ev["files"]
    assert "evidence/manifest.json" not in files
    with pytest.raises(bundle_mod.BundleError):
        bundle_mod.build_bundle_files(
            loaded.receipt,
            signer="none",
            include_evidence=True,
            evidence_files={"../escape.txt": "x"},
        )


def test_bundle_tamper_and_strict_json_parsing(tmp_path):
    repo, receipt, bundle, _key = _clean_context(tmp_path)
    (bundle / "extra.txt").write_text("unlisted", encoding="utf-8")
    result = verify.verify_bundle(bundle, policy=fraud_bench._base_policy(), repo=repo)
    rows = {row["id"]: row for row in result["rows"]}
    assert rows["bundle.manifest"]["status"] == "fail"
    assert "unlisted_files" in rows["bundle.manifest"]["detail"]
    # Duplicate keys and non-finite constants are rejected by strict parsing.
    with pytest.raises(ValueError):
        bundle_mod.parse_strict_json('{"a": 1, "a": 2}')
    with pytest.raises(ValueError):
        bundle_mod.parse_strict_json('{"a": NaN}')
    # Path traversal inside manifest is rejected.
    bad_manifest = {
        "bundle_version": "work-receipt-bundle-v0.1",
        "receipt_hash": signing.unsigned_receipt_hash(receipt),
        "files": [{"path": "../secret", "sha256": "0" * 64, "bytes": 1}],
    }
    (bundle / "bundle-manifest.json").write_text(json.dumps(bad_manifest), encoding="utf-8")
    loaded = bundle_mod.load_bundle(bundle)
    assert any(err["code"] == "manifest_path_unsafe" for err in loaded.manifest_errors)
    # Symlinked bundle file is rejected.
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    (bundle / "link.json").symlink_to(outside)
    loaded2 = bundle_mod.load_bundle(bundle)
    assert "link.json" in loaded2.symlinks


# ─── policy loading / base-branch semantics ────────────────────────────────


def test_policy_loading_yaml_json_validation_and_base_branch(tmp_path):
    policy, source = policy_mod.default_policy()
    assert source["kind"] == "default"
    assert policy["test_edit_policy"] == "require_approval"
    json_path = tmp_path / "policy.json"
    json_path.write_text(
        json.dumps({"name": "p-json", "required_checks": ["pytest -q"]}), encoding="utf-8"
    )
    loaded, src = policy_mod.load_policy_file(json_path)
    assert loaded["name"] == "p-json" and src["kind"] == "file" and len(src["policy_hash"]) == 64
    yaml_path = tmp_path / "policy.yaml"
    yaml_path.write_text(
        "name: p-yaml\nrequired_checks:\n  - pytest -q\ntest_edit_policy: forbid\n",
        encoding="utf-8",
    )
    yaml_loaded, src_yaml = policy_mod.load_policy_file(yaml_path)
    assert yaml_loaded["name"] == "p-yaml" and src_yaml["format"] == "yaml"
    with pytest.raises(policy_mod.PolicyError):
        policy_mod.parse_policy_text("not: a policy: [")
    with pytest.raises(policy_mod.PolicyError):
        policy_mod.parse_policy_text('{"unknown_key": 1}')
    with pytest.raises(policy_mod.PolicyError):
        policy_mod.parse_policy_text('{"policy_version": "v9"}')
    assert schema.validate_policy({"name": "x", "test_edit_policy": "bogus"})
    assert schema.validate_policy({"name": "x", "required_checks": ["ok"]}) == []
    # Base-branch policy semantics: feature branch edits its own policy file,
    # but the gate reads the policy blob from the base ref/commit.
    repo = _repo(tmp_path)
    (repo / ".machina").mkdir()
    (repo / ".machina" / "policy.json").write_text(
        json.dumps(
            {"name": "base-strict", "required_checks": ["pytest -q"], "test_edit_policy": "forbid"}
        ),
        encoding="utf-8",
    )
    fraud_bench._git(repo, "add", ".")
    fraud_bench._git(repo, "commit", "-qm", "base policy")
    base_commit = fraud_bench._git(repo, "rev-parse", "HEAD")
    fraud_bench._git(repo, "checkout", "-qb", "feature")
    (repo / ".machina" / "policy.json").write_text(
        json.dumps({"name": "head-loose", "test_edit_policy": "allow"}), encoding="utf-8"
    )
    fraud_bench._git(repo, "add", ".")
    fraud_bench._git(repo, "commit", "-qm", "loosen policy on feature branch")
    base_policy, base_source = policy_mod.load_policy_from_git(repo, "main", ".machina/policy.json")
    assert base_policy["name"] == "base-strict"
    assert base_source["kind"] == "git" and base_source["ref"] == "main"
    assert base_source["commit"] == base_commit
    with pytest.raises(policy_mod.PolicyError):
        policy_mod.load_policy_from_git(repo, "--output=/tmp/x", ".machina/policy.json")
    with pytest.raises(policy_mod.PolicyError):
        policy_mod.load_policy_from_git(repo, "main", "../outside.json")
    with pytest.raises(policy_mod.PolicyError):
        policy_mod.load_policy_from_git(repo, "no-such-ref", ".machina/policy.json")


# ─── verification rules / policy gates ──────────────────────────────────────


def test_verification_rule_rows_and_policy_gates(tmp_path):
    repo = _repo(tmp_path)
    base_policy = fraud_bench._base_policy()
    receipt = fraud_bench._build_receipt(repo)
    bundle = tmp_path / "bundle"
    bundle_mod.export_bundle(receipt, bundle, signer="local", key=_key())
    clean = verify.verify_bundle(bundle, policy=base_policy, repo=repo)
    assert clean["status"] == "pass"
    row_ids = {row["id"] for row in clean["rows"]}
    for required in (
        "bundle.manifest",
        "receipt.schema",
        "receipt.canonical",
        "receipt.signature",
        "receipt.trust_anchor",
        "receipt.provenance",
        "workspace.base_binding",
        "workspace.files",
        "workspace.manifest_hash",
        "workspace.coverage",
        "workspace.diff_binding",
        "authority.approvals",
        "authority.grants",
        "artifacts.binding",
        "checks.final_diff",
        "checks.test_edits",
        "disclosures.integrity",
        "disclosures.completeness",
        "policy.allowed_provenance",
        "policy.required_checks",
        "policy.max_unsandboxed_actions",
        "policy.models_routes",
        "policy.cost",
    ):
        assert required in row_ids, required

    def _run_with(mutate, policy=None, repo_override=None, *, sign=True):
        r = copy.deepcopy(receipt)
        mutate(r)
        b = tmp_path / f"b-{time.monotonic_ns()}"
        if sign:
            bundle_mod.export_bundle(r, b, signer="local", key=_key())
        else:
            b.mkdir()
            (b / "receipt.json").write_text(pretty_json(r), encoding="utf-8")
        return verify.verify_bundle(b, policy=policy or base_policy, repo=repo_override or repo)

    # Provenance inflation: self_reported capture claiming runtime_bound.
    def inflate(r):
        r["producer"]["surface"] = "wrapper"
        r["provenance"]["capture"] = "external_manifest"

    inflated = _run_with(inflate)
    by_id = {row["id"]: row for row in inflated["rows"]}
    assert by_id["receipt.provenance"]["status"] == "fail"
    assert "inflation" in by_id["receipt.provenance"]["detail"]

    # Honest self_reported is accepted only if policy allows the level.
    def self_reported(r):
        r["producer"]["name"] = "external"
        r["producer"]["surface"] = "external"
        r["provenance_level"] = "self_reported"
        r["provenance"]["level"] = "self_reported"
        r["provenance"]["capture"] = "external_manifest"
        r["provenance"]["finalization"] = "external"

    honest = _run_with(self_reported)
    by_id = {row["id"]: row for row in honest["rows"]}
    assert by_id["receipt.provenance"]["status"] == "pass"
    assert by_id["policy.allowed_provenance"]["status"] == "fail"
    allowed = _run_with(self_reported, {**base_policy, "allowed_provenance": ["self_reported"]})
    assert {row["id"]: row for row in allowed["rows"]}["policy.allowed_provenance"][
        "status"
    ] == "pass"
    # Required check failure / missing.
    failed_check = _run_with(
        lambda r: r["checks"][0].update({"exit_code": 1, "result": "fail"}),
        {**base_policy, "required_checks": ["pytest -q"]},
    )
    by_id = {row["id"]: row for row in failed_check["rows"]}
    assert by_id["policy.required_checks"]["status"] == "fail"
    missing_check = _run_with(lambda r: r["checks"].clear(), base_policy)
    by_id = {row["id"]: row for row in missing_check["rows"]}
    assert by_id["policy.required_checks"]["status"] == "fail"
    assert by_id["checks.final_diff"]["status"] == "warn"
    # Unsandboxed max and require_sandbox.
    many = _run_with(
        lambda r: r["actions"].append(
            {**copy.deepcopy(r["actions"][0]), "index": 1, "request_id": "req-2"}
        ),
        {**base_policy, "max_unsandboxed_actions": 1},
    )
    assert {row["id"]: row for row in many["rows"]}["policy.max_unsandboxed_actions"][
        "status"
    ] == "fail"
    sandboxed = _run_with(
        lambda r: r["actions"][0].update({"backend": "sandbox", "mode": "sandbox"}),
        {**base_policy, "require_sandbox": True},
    )
    assert {row["id"]: row for row in sandboxed["rows"]}["policy.require_sandbox"][
        "status"
    ] == "pass"
    assert {row["id"]: row for row in sandboxed["rows"]}["policy.max_unsandboxed_actions"][
        "status"
    ] == "pass"
    # Model/route allowlists.
    bad_model = _run_with(lambda r: None, {**base_policy, "allowed_models": ["otherprovider/*"]})
    assert {row["id"]: row for row in bad_model["rows"]}["policy.models_routes"]["status"] == "fail"
    bad_route = _run_with(lambda r: None, {**base_policy, "allowed_routes": ["planner"]})
    assert {row["id"]: row for row in bad_route["rows"]}["policy.models_routes"]["status"] == "fail"
    # Skill/plugin hashes and revocation.
    skill_hash = sha256_text("skill-body")

    def add_components(r):
        r["context"]["components"]["skills"] = [
            {"name": "review", "content_sha256": skill_hash, "version": "1", "source": "builtin"}
        ]
        r["context"]["components"]["plugins"] = [
            {
                "name": "tool-plugin",
                "content_sha256": sha256_text("plugin-body"),
                "version": "1",
                "source": "local",
            }
        ]

    skill_ok = _run_with(
        add_components,
        {
            **base_policy,
            "skill_hashes": {"allowed": [skill_hash], "revoked": []},
            "plugin_hashes": {"allowed": [], "revoked": [sha256_text("plugin-body")]},
        },
    )
    by_id = {row["id"]: row for row in skill_ok["rows"]}
    assert by_id["policy.skills_hashes"]["status"] == "pass"
    assert by_id["policy.plugins_hashes"]["status"] == "fail"
    assert "revoked" in by_id["policy.plugins_hashes"]["detail"]
    # Approval requirement for consequential actions.
    needs_approval = _run_with(
        lambda r: None, {**base_policy, "require_approval_for_consequential": True}
    )
    assert {row["id"]: row for row in needs_approval["rows"]}["policy.approval_requirements"][
        "status"
    ] == "fail"
    # Cost requirements.
    unknown_cost = _run_with(
        lambda r: (
            r["usage"].update({"usage_basis": "missing"}),
            r["usage"]["cost"].update({"known": False, "usd": None, "unknown_calls": 1}),
            r["disclosures"].update(
                {"complete": False, "flags": ["unknown_cost"], "unknown_cost": True}
            ),
        )
    )
    by_id = {row["id"]: row for row in unknown_cost["rows"]}
    assert by_id["policy.cost"]["status"] == "skip"
    assert by_id["disclosures.completeness"]["status"] == "warn"
    cost_fail = _run_with(
        lambda r: None,
        {**base_policy, "require_known_cost": True, "max_cost_usd": 0.001},
    )
    assert {row["id"]: row for row in cost_fail["rows"]}["policy.cost"]["status"] == "fail"
    # False complete claim is a failure.
    false_complete = _run_with(
        lambda r: r["context"]["projection"].update({"omitted": 2, "omission_disclosed": False}),
    )
    by_id = {row["id"]: row for row in false_complete["rows"]}
    assert by_id["disclosures.integrity"]["status"] == "fail"
    assert "false_complete_claim" in by_id["disclosures.integrity"]["detail"]
    # Stale check (completed before final diff time).
    stale_check = _run_with(
        lambda r: r["checks"][0].update({"completed_at": r["task"]["started_at"]})
    )
    assert {row["id"]: row for row in stale_check["rows"]}["checks.final_diff"]["status"] == "fail"
    # Missing mandatory limits.
    no_limits = _run_with(lambda r: r["limits_disclosed"].clear(), sign=False)
    by_id = {row["id"]: row for row in no_limits["rows"]}
    assert by_id["receipt.schema"]["status"] == "fail"
    assert by_id["disclosures.integrity"]["status"] == "fail"
    # Base-branch policy: receipt base commit must be ancestor of base policy commit,
    # and the policy must come from the base ref (not a feature branch ref).
    (repo / ".machina").mkdir(exist_ok=True)
    (repo / ".machina" / "policy.json").write_text(
        json.dumps(
            {"name": "base-policy", "required_checks": ["pytest -q"], "test_edit_policy": "forbid"}
        ),
        encoding="utf-8",
    )
    fraud_bench._git(repo, "add", ".")
    fraud_bench._git(repo, "commit", "-qm", "add policy")
    # Move base forward on a sibling commit, then feature base becomes ancestor.
    fraud_bench._git(repo, "checkout", "-qb", "advance")
    (repo / "README.md").write_text("advance\n", encoding="utf-8")
    fraud_bench._git(repo, "add", ".")
    fraud_bench._git(repo, "commit", "-qm", "advance base")
    base_policy2, source2 = policy_mod.load_policy_from_git(repo, "advance", ".machina/policy.json")
    gate_ok = verify.verify_bundle(
        bundle,
        policy=base_policy2,
        policy_source=source2,
        repo=repo,
    )
    rows = {row["id"]: row for row in gate_ok["rows"]}
    # The receipt's base commit is an ancestor of the advanced branch -> pass.
    assert rows["policy.base_branch"]["status"] == "pass"
    wrong_source = {**source2, "ref": "some-other-ref"}
    gate_bad = verify.verify_bundle(
        bundle,
        policy={**base_policy2, "base_branch": "main"},
        policy_source={**source2, "ref": "feature"},
        repo=repo,
    )
    assert {row["id"]: row for row in gate_bad["rows"]}["policy.base_branch"]["status"] == "fail"
    del wrong_source


# ─── re-execution ───────────────────────────────────────────────────────────


def _reexec_receipt(
    repo: Path, check_command: str, *, exit_code: int = 0, result: str = "pass"
) -> dict:
    receipt = fraud_bench._build_receipt(repo)
    receipt["checks"][0].update(
        {
            "command": check_command,
            "argv": check_command.split(),
            "exit_code": exit_code,
            "result": result,
            "declared": True,
            "on_final_diff": True,
            "started_by": "model",
        }
    )
    return receipt


def test_reexecute_runs_declared_checks_in_clean_copy_only(tmp_path):
    repo = _repo(tmp_path)
    (repo / "check_ok.py").write_text(
        "from pathlib import Path\nassert Path('app.py').read_text() == 'value = 2\\n'\n"
        "Path('temp_only.txt').write_text('created by check')\nprint('ok')\n",
        encoding="utf-8",
    )
    receipt = _reexec_receipt(repo, f"{sys.executable} check_ok.py")
    bundle = tmp_path / "bundle"
    key = _key()
    bundle_mod.export_bundle(receipt, bundle, signer="local", key=key)
    before = _tree_snapshot(repo)
    policy = {**fraud_bench._base_policy(), "required_checks": [f"{sys.executable} check_ok.py"]}
    result = verify.verify_bundle(bundle, policy=policy, repo=repo, reexecute=True)
    after = _tree_snapshot(repo)
    assert before == after, "verify --reexecute must never mutate the workspace"
    assert not (repo / "temp_only.txt").exists()
    rows = {row["id"]: row for row in result["rows"]}
    assert rows["reexecute.check_0"]["status"] == "pass"
    assert rows["reexecute.network_isolation"]["status"] in ("pass", "warn")
    assert result["effective_provenance"] == "reexecuted"
    assert rows["policy.required_checks"]["status"] == "pass"
    # A failing re-execution is a fail row and downgrades effective provenance.
    failing_receipt = _reexec_receipt(repo, f"{sys.executable} missing_script.py")
    failing_bundle = tmp_path / "failing"
    bundle_mod.export_bundle(failing_receipt, failing_bundle, signer="local", key=key)
    failed = verify.verify_bundle(
        failing_bundle, policy=fraud_bench._base_policy(), repo=repo, reexecute=True
    )
    assert {row["id"]: row for row in failed["rows"]}["reexecute.check_0"]["status"] == "fail"
    assert failed["effective_provenance"] == "runtime_bound"
    # Copy helper skips symlinks/large files and reports them honestly.
    (repo / "link-out").symlink_to(tmp_path / "outside.py")
    dest = tmp_path / "copied"
    state = reexecute.copy_workspace_clean(repo, dest)
    assert "link-out" in state.skipped_symlinks
    assert not (dest / "link-out").exists()
    assert not (dest / ".git").exists()
    # Checks with shell syntax are refused as checks (no shell execution).
    shell_bundle = tmp_path / "shell-check"
    shell_receipt = _reexec_receipt(repo, "echo hi; rm -rf /")
    shell_receipt["checks"][0].pop("argv", None)
    bundle_mod.export_bundle(shell_receipt, shell_bundle, signer="local", key=key)
    shell_result = verify.verify_bundle(
        shell_bundle, policy=fraud_bench._base_policy(), repo=repo, reexecute=True
    )
    assert {row["id"]: row for row in shell_result["rows"]}["reexecute.check_0"]["status"] == "fail"
    assert (
        "refusing shell"
        in {row["id"]: row for row in shell_result["rows"]}["reexecute.check_0"]["detail"]
    )


# ─── wrapper / hook / provenance labels ─────────────────────────────────────


def test_wrapper_labels_hooks_and_no_provenance_inflation(tmp_path, monkeypatch):
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path / "home"))
    repo = _repo(tmp_path)
    hooks = tmp_path / "hooks.jsonl"
    hooks.write_text(
        json.dumps({"type": "PreToolUse", "tool_name": "Edit", "ts": "2026-12-20T12:00:01Z"})
        + "\n"
        + json.dumps({"type": "PostToolUse", "tool_name": "Bash", "ts": "2026-12-20T12:00:02Z"})
        + "\n",
        encoding="utf-8",
    )
    script = "import pathlib; pathlib.Path('app.py').write_text('value = 9\\n')"
    (repo / "verify_app.py").write_text(
        "import pathlib\nassert pathlib.Path('app.py').read_text() == 'value = 9\\n'\n",
        encoding="utf-8",
    )
    result = wrapper.wrap_command(
        [sys.executable, "-c", script],
        harness="claude-code",
        task="update app value with token \x73k-secret1234567890",
        repo=repo,
        out_dir=tmp_path / "wrapped",
        hooks_file=hooks,
        checks=[f"{sys.executable} verify_app.py"],
        signer="local",
        stream=False,
    )
    receipt = result["receipt"]
    assert result["provenanceLevel"] == "observed_hook"
    assert receipt["provenance_level"] == "observed_hook"
    assert receipt["provenance"]["capture"] == "process_wrap"
    assert receipt["provenance"]["signals"][:3] == [
        "process_start_exit",
        "git_workspace_diff",
        "hook_events",
    ]
    assert receipt["task"]["external"]["harness"] == "claude-code"
    assert receipt["task"]["external"]["hook_events_count"] == 2
    assert [action["tool"] for action in receipt["actions"]] == ["Edit", "Bash"]
    assert all(
        action["status"] == "unknown" and action["operation"] == "hook.observed"
        for action in receipt["actions"]
    )
    assert schema.validate_receipt(receipt) == []
    assert "sk-secret" not in json.dumps(receipt)
    assert receipt["workspace"]["files"][0]["path"] == "app.py"
    assert (
        receipt["checks"][0]["started_by"] == "wrapper" and receipt["checks"][0]["result"] == "pass"
    )
    # Wrapper labels can never be minted as runtime_bound.
    assert not rules.provenance_honest("runtime_bound", "machina", "process_wrap")
    assert rules.wrap_provenance(observed=True, self_reported=True) == "observed_hook"
    assert rules.wrap_provenance(observed=False, self_reported=True) == "self_reported"
    # Verification preserves the observed_hook label; policy may require runtime_bound.
    verified = verify.verify_bundle(
        tmp_path / "wrapped",
        policy={
            **fraud_bench._base_policy(),
            "allowed_provenance": ["observed_hook"],
            "required_checks": [f"{sys.executable} verify_app.py"],
        },
        repo=repo,
    )
    rows = {row["id"]: row for row in verified["rows"]}
    assert rows["receipt.provenance"]["status"] == "pass"
    assert rows["policy.allowed_provenance"]["status"] == "pass"
    assert not [row for row in verified["rows"] if row["status"] == "fail"]
    strict = verify.verify_bundle(
        tmp_path / "wrapped",
        policy={**fraud_bench._base_policy(), "allowed_provenance": ["runtime_bound"]},
        repo=repo,
    )
    assert {row["id"]: row for row in strict["rows"]}["policy.allowed_provenance"][
        "status"
    ] == "fail"
    # Self-reported manifest is labeled self_reported and not trusted as runtime evidence.
    manifest = {
        "task": "external agent did work",
        "files": [{"path": "app.py", "after_sha256": sha256_text("value = 9\n")}],
        "checks": [{"command": "pytest -q", "exit_code": 0, "result": "pass"}],
    }
    sr = wrapper.wrap_self_reported_manifest(
        manifest, harness="codex", repo=repo, out_dir=tmp_path / "self-reported", signer="local"
    )
    assert sr["provenanceLevel"] == "self_reported"
    assert sr["receipt"]["provenance"]["capture"] == "external_manifest"
    assert all(check["self_reported"] for check in sr["receipt"]["checks"])
    assert any(
        "self-reported" in line.lower() or "self-reported claims" in line.lower()
        for line in sr["receipt"]["limits_disclosed"]
    )
    assert schema.validate_receipt(sr["receipt"]) == []
    # A forged self-reported file hash is disclosed as a gap, not hidden.
    bad_manifest = copy.deepcopy(manifest)
    bad_manifest["files"][0]["after_sha256"] = sha256_text("forged")
    bad = wrapper.wrap_self_reported_manifest(
        bad_manifest, harness="codex", repo=repo, signer="none"
    )
    assert any(
        gap["code"] == "self_reported_file_mismatch"
        for gap in bad["receipt"]["workspace"]["coverage_gaps"]
    )


# ─── GitHub attach / PR gate ────────────────────────────────────────────────


def test_attach_pr_requires_confirmation_and_uses_fixed_gh_argv(tmp_path):
    repo, receipt, bundle, _key = _clean_context(tmp_path)
    calls: list[list[str]] = []

    def runner(argv, cwd):
        calls.append(list(argv))
        return "https://github.com/example/repo/pull/7#issuecomment-1"

    with pytest.raises(github.GateError):
        github.attach_receipt_to_pr(repo, bundle, pr_number=7, runner=runner)
    assert calls == []
    with pytest.raises(github.GateError):
        github.attach_receipt_to_pr(
            repo,
            bundle,
            pr_number=7,
            confirmed=False,
            confirm_fn=lambda _prompt: False,
            runner=runner,
        )
    assert calls == []
    result = github.attach_receipt_to_pr(repo, bundle, pr_number=7, confirmed=True, runner=runner)
    assert result["pr"] == 7 and result["confirmed"] is True
    assert len(calls) == 1
    argv = calls[0]
    assert argv[:4] == ["gh", "pr", "comment", "7"]
    assert argv[4] == "--body"
    assert "machina-work-receipt-json:start" in argv[5]
    assert receipt["receipt_id"] in argv[5]
    assert not any(token in argv[0] for token in (";", "|", "&", "`", "$("))
    # Round-trip receipt JSON from the posted comment.
    extracted = github.extract_receipts_from_comment_bodies([argv[5]])
    assert len(extracted) == 1 and extracted[0]["receipt_id"] == receipt["receipt_id"]
    # Invalid PR number rejected before any command.
    with pytest.raises(github.GateError):
        github.attach_receipt_to_pr(
            repo, bundle, pr_number="7; rm -rf /", confirmed=True, runner=runner
        )


def test_pr_gate_reads_base_branch_policy_posts_rows_never_merges(tmp_path):
    repo, receipt, bundle, key = _clean_context(tmp_path)
    # Base branch strict policy; feature branch loosens it. Gate must use base.
    (repo / ".machina").mkdir(exist_ok=True)
    base_policy_doc = {
        "name": "org-base-policy",
        "required_checks": ["pytest -q"],
        "test_edit_policy": "forbid",
        "allowed_provenance": ["runtime_bound"],
        "max_unsandboxed_actions": 2,
    }
    (repo / ".machina" / "policy.json").write_text(json.dumps(base_policy_doc), encoding="utf-8")
    fraud_bench._git(repo, "add", ".")
    fraud_bench._git(repo, "commit", "-qm", "base policy")
    fraud_bench._git(repo, "checkout", "-qb", "feature")
    (repo / ".machina" / "policy.json").write_text(json.dumps({"name": "loose"}), encoding="utf-8")
    fraud_bench._git(repo, "add", ".machina/policy.json")
    fraud_bench._git(repo, "commit", "-qm", "loosen policy on feature branch")
    # The receipt base commit is the commit before "base policy"; it remains an
    # ancestor of main, and the workspace diff matches base -> verify passes.
    # Make a fresh bundle for the current receipt state with a new key.
    bundle = tmp_path / "gate-bundle"
    bundle_mod.export_bundle(receipt, bundle, signer="local", key=key)
    signed_receipt = bundle_mod.load_bundle(bundle).receipt
    calls: list[list[str]] = []

    def runner(argv, cwd):
        calls.append(list(argv))
        if argv[:3] == ["git", "-C", str(repo.resolve())] and "rev-parse" in argv:
            out = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
            if out.returncode != 0:
                raise github.GateError(out.stderr[:200])
            return out.stdout.strip()
        if argv[:3] == ["git", "-C", str(repo.resolve())] and "show" in argv:
            out = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
            if out.returncode != 0:
                raise github.GateError(out.stderr[:200])
            return out.stdout
        if argv[:3] == ["gh", "pr", "view"]:
            return json.dumps(
                {
                    "number": 12,
                    "baseRefName": "main",
                    "headRefName": "feature",
                    "headRefOid": "a" * 40,
                    "comments": [{"body": github.render_receipt_comment_body(signed_receipt)}],
                }
            )
        if argv[:2] == ["gh", "pr"] and argv[2] == "comment":
            return "https://github.com/example/repo/pull/12#issuecomment-1"
        if argv[:2] == ["gh", "api"]:
            return json.dumps({"id": 1})
        if argv[:2] == ["gh", "repo"]:
            return "example/repo"
        raise AssertionError(f"unexpected argv: {argv}")

    # Gate via PR context + comment-attached receipt, with posting.
    gate = github.run_gate(
        repo=repo,
        bundle_path=None,
        policy_path=".machina/policy.json",
        pr_number=12,
        post_comment=True,
        post_check=True,
        head_sha="a" * 40,
        runner=runner,
    )
    assert gate["status"] == "pass", gate["verify"]["rows"]
    assert gate["verify"]["policy"]["name"] == "org-base-policy"
    assert gate["verify"]["policy"]["source"]["ref"] == "main"
    assert gate["posted"]["comment"]["posted"] is True
    assert gate["posted"]["check"]["conclusion"] == "success"
    assert gate["exitCode"] == 0
    # Fixed argv only; gate must never invoke merge/approve/push commands.
    for argv in calls:
        prefix = " ".join(argv[:4]).lower()
        assert "merge" not in prefix and "approve" not in prefix and "push" not in prefix, argv[:4]
    assert any(argv[:3] == ["gh", "pr", "comment"] for argv in calls)
    assert any(argv[:3] == ["gh", "api", "--method"] for argv in calls)
    assert any(
        "show" in argv and "main" in " ".join(argv) or ".machina/policy.json" in " ".join(argv)
        for argv in calls
    )
    # Direct bundle gate with base-ref input; policy-load failure becomes a fail row.
    direct = github.run_gate(
        repo=repo,
        bundle_path=bundle,
        policy_path=".machina/policy.json",
        base_ref="main",
        runner=runner,
    )
    assert direct["status"] == "pass"
    bad_policy = github.run_gate(
        repo=repo,
        bundle_path=bundle,
        policy_path=".machina/missing-policy.json",
        base_ref="main",
        runner=runner,
    )
    assert bad_policy["status"] == "fail"
    assert any(
        row["id"] == "policy.load" and row["status"] == "fail"
        for row in bad_policy["verify"]["rows"]
    )
    # Missing bundle is a deterministic failed row, not a crash.
    missing_bundle = github.run_gate(
        repo=repo,
        bundle_path=tmp_path / "nope",
        policy_path=".machina/policy.json",
        base_ref="main",
        runner=runner,
    )
    assert missing_bundle["status"] == "fail"
    assert any(row["id"] == "bundle.missing" for row in missing_bundle["verify"]["rows"])


# ─── CLI ────────────────────────────────────────────────────────────────────


def test_cli_verify_formats_wrap_and_error_codes(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from machina.cli.receipt import app as receipt_cli

    monkeypatch.setenv("MACHINA_HOME", str(tmp_path / "home"))
    repo, receipt, bundle, _key = _clean_context(tmp_path)
    policy_file = tmp_path / "policy.json"
    policy_file.write_text(json.dumps(fraud_bench._base_policy()), encoding="utf-8")
    runner = CliRunner()
    for fmt in ("json", "human", "sarif", "html"):
        out_file = tmp_path / f"report.{fmt}"
        result = runner.invoke(
            receipt_cli,
            [
                "verify",
                str(bundle),
                "--policy",
                str(policy_file),
                "--repo",
                str(repo),
                "--format",
                fmt,
                "--out",
                str(out_file),
            ],
        )
        assert result.exit_code == 0, result.output
        assert out_file.is_file() and out_file.stat().st_size > 100
    json_result = runner.invoke(
        receipt_cli,
        [
            "verify",
            str(bundle),
            "--policy",
            str(policy_file),
            "--repo",
            str(repo),
            "--format",
            "json",
        ],
    )
    assert json_result.exit_code == 0
    assert json.loads(json_result.output)["status"] == "pass"
    # Tampered repo -> exit code 1; non-green review -> exit code 2.
    (repo / "app.py").write_text("value = 999\n", encoding="utf-8")
    failed = runner.invoke(
        receipt_cli,
        [
            "verify",
            str(bundle),
            "--policy",
            str(policy_file),
            "--repo",
            str(repo),
            "--format",
            "json",
        ],
    )
    assert failed.exit_code == 1
    assert json.loads(failed.output)["status"] == "fail"
    # Missing bundle path is a non-green fail, not a traceback.
    missing = runner.invoke(receipt_cli, ["verify", str(tmp_path / "nope"), "--repo", str(repo)])
    assert missing.exit_code == 1
    # Wrap parses command args after `--` including dash flags.
    repo2 = _repo(tmp_path, "repo2")
    wrapped = runner.invoke(
        receipt_cli,
        [
            "wrap",
            "--harness",
            "hermes",
            "--repo",
            str(repo2),
            "--out",
            str(tmp_path / "cli-wrap"),
            "--check",
            f"{sys.executable} --version",
            "--json",
            "--",
            sys.executable,
            "-c",
            "import pathlib; pathlib.Path('app.py').write_text('value = 5\\n')",
        ],
    )
    assert wrapped.exit_code == 0, wrapped.output
    payload = json.loads(wrapped.output)
    assert payload["provenanceLevel"] == "observed_hook"
    assert (tmp_path / "cli-wrap" / "receipt.json").is_file()
    assert payload["exitCode"] == 0
    # Invalid signer / format fail cleanly.
    bad = runner.invoke(receipt_cli, ["export", "--signer", "bogus"])
    assert bad.exit_code == 1
    bad_fmt = runner.invoke(receipt_cli, ["verify", str(bundle), "--format", "xml"])
    assert bad_fmt.exit_code == 1
    wrapped_text = (tmp_path / "cli-wrap" / "receipt.json").read_text(encoding="utf-8")
    assert "hermes" in wrapped_text
    assert "unsigned-local" in wrapped_text


def test_verify_is_deterministic_and_does_not_mutate_workspace(tmp_path):
    repo, receipt, bundle, _key = _clean_context(tmp_path)
    policy = fraud_bench._base_policy()
    before = _tree_snapshot(repo)
    status_before = fraud_bench._git(repo, "status", "--porcelain")
    first = verify.verify_bundle(bundle, policy=policy, repo=repo)
    second = verify.verify_bundle(bundle, policy=policy, repo=repo)
    assert reports.render_json(first) == reports.render_json(second)
    assert github.render_pr_comment(first, receipt) == github.render_pr_comment(second, receipt)
    after = _tree_snapshot(repo)
    assert before == after
    assert fraud_bench._git(repo, "status", "--porcelain") == status_before
    assert first["status"] == "pass"
    # Malformed inputs never raise from verify_bundle.
    bad = verify.verify_bundle(tmp_path / "missing", policy=policy, repo=repo)
    assert bad["status"] == "fail"
    assert any(row["id"] == "bundle.load" and row["status"] == "fail" for row in bad["rows"])
    bad_policy = verify.verify_bundle(bundle, policy={"unknown_key": True}, repo=repo)
    assert bad_policy["status"] == "fail"
    assert any(
        row["id"] == "policy.schema" and row["status"] == "fail" for row in bad_policy["rows"]
    )


def test_public_spec_schema_corpus_action_and_plugin_assets(tmp_path, monkeypatch):
    spec_dir = ROOT / "spec" / "work-receipt-v0.1"
    schema_doc = json.loads((spec_dir / "schema.json").read_text(encoding="utf-8"))
    policy_schema = json.loads((spec_dir / "policy.schema.json").read_text(encoding="utf-8"))
    assert schema_doc["$schema"].startswith("https://json-schema.org/")
    assert schema_doc["properties"]["receipt_version"]["const"] == "work-receipt-v0.1"
    assert policy_schema["properties"]["allowed_provenance"]["items"]["enum"] == list(
        rules.PROVENANCE_LEVELS
    )
    corpus = spec_dir / "test-corpus"
    valid = json.loads((corpus / "valid" / "clean-receipt.json").read_text(encoding="utf-8"))
    assert schema.validate_receipt(valid) == []
    assert valid["receipt_hash"] == signing.unsigned_receipt_hash(valid)
    assert valid["workspace"]["manifest_hash"] == compute_manifest_hash(valid["workspace"]["files"])
    assert valid["workspace"]["diff_hash"] == compute_diff_hash(
        valid["workspace"]["base_commit"], valid["workspace"]["files"]
    )
    valid_policy, fmt = policy_mod.parse_policy_text(
        (corpus / "valid" / "policy.json").read_text(encoding="utf-8")
    )
    assert fmt == "json"
    assert schema.validate_policy(valid_policy) == []
    missing_limits = json.loads(
        (corpus / "invalid" / "missing-limits.json").read_text(encoding="utf-8")
    )
    assert any(err["path"] == "limits_disclosed" for err in schema.validate_receipt(missing_limits))
    unsafe = json.loads((corpus / "invalid" / "unsafe-path.json").read_text(encoding="utf-8"))
    assert any(
        err["path"] == "workspace.files[0].path" and err["code"] == "path"
        for err in schema.validate_receipt(unsafe)
    )
    wrong_version = json.loads(
        (corpus / "invalid" / "wrong-version.json").read_text(encoding="utf-8")
    )
    assert any(err["path"] == "receipt_version" for err in schema.validate_receipt(wrong_version))
    with pytest.raises(ValueError):
        bundle_mod.parse_strict_json(
            (corpus / "invalid" / "duplicate-key.json").read_text(encoding="utf-8")
        )
    with pytest.raises(ValueError):
        bundle_mod.parse_strict_json(
            (corpus / "invalid" / "malformed.json").read_text(encoding="utf-8")
        )
    expired = json.loads(
        (corpus / "invalid" / "expired-replayed-approval.json").read_text(encoding="utf-8")
    )
    assert schema.validate_receipt(expired) == []
    codes = {
        item["code"]
        for item in rules.approval_action_violations(
            expired["actions"], expired["authority"]["approvals"], expired["authority"]["grants"]
        )
    }
    assert {"approval_expired", "approval_replay"} <= codes
    # GitHub Action and Agent Plugin assets: fixed argv, no merge, valid JSON.
    action_dir = ROOT / ".github" / "actions" / "machina-receipts-gate"
    action_yml = (action_dir / "action.yml").read_text(encoding="utf-8")
    action_readme = (action_dir / "README.md").read_text(encoding="utf-8")
    import yaml

    parsed_action = yaml.safe_load(action_yml)
    assert parsed_action["runs"]["using"] == "composite"
    assert "machina.receipts.github_gate" in action_yml
    assert "gh pr merge" not in action_yml and "gh pr merge" not in action_readme
    assert "policy-path" in action_yml and "base-ref" in action_yml
    plugin_dir = ROOT / "integrations" / "agent-plugin"
    plugin = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    mcp = json.loads((plugin_dir / "mcp.json").read_text(encoding="utf-8"))
    hooks = json.loads((plugin_dir / "hooks.json").read_text(encoding="utf-8"))
    assert plugin["name"] == "machina-receipts"
    assert set(plugin["compatible_harnesses"]) == {"claude-code", "codex", "opencode", "hermes"}
    assert set(mcp["mcpServers"]["machina"]["tools"]) == {
        "receipt_status",
        "receipt_verify",
        "receipt_emit",
    }
    assert {"PreToolUse", "PostToolUse", "Stop"} <= set(hooks["hooks"])
    # Hook recorder keeps only safe metadata, never tool args/output or secrets.
    home = tmp_path / "hook-home"
    event = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "echo \x73k-secret1234567890"},
        "tool_response": "secret output",
        "session_id": "session-abc",
    }
    completed = subprocess.run(
        [sys.executable, str(plugin_dir / "hooks" / "machina_receipt_hook.py")],
        input=json.dumps(event),
        text=True,
        capture_output=True,
        env={**os.environ, "MACHINA_HOME": str(home)},
        timeout=10,
        check=False,
    )
    assert completed.returncode == 0
    hook_file = home / "receipts" / "hooks" / "current.jsonl"
    assert hook_file.is_file()
    assert (hook_file.stat().st_mode & 0o777) == 0o600
    recorded = json.loads(hook_file.read_text(encoding="utf-8").strip())
    assert recorded["type"] == "PreToolUse" and recorded["tool_name"] == "Bash"
    assert len(recorded["session_hash"]) == 16
    text = hook_file.read_text(encoding="utf-8")
    assert "sk-secret" not in text and "secret output" not in text and "session-abc" not in text


def test_large_file_bundle_stays_small_and_symlinks_are_rejected(tmp_path):
    repo = _repo(tmp_path)
    large_text = "line of text for a large diff\n" * 60_000
    (repo / "big.txt").write_text(large_text, encoding="utf-8")
    receipt = fraud_bench._build_receipt(repo)
    big_entry = {
        "path": "big.txt",
        "change": "added",
        "before_sha256": None,
        "after_sha256": sha256_text(large_text),
        "binary": False,
        "size_after": len(large_text.encode("utf-8")),
        "additions": 60000,
        "deletions": 0,
    }
    receipt["workspace"]["files"].append(big_entry)
    receipt["workspace"]["stats"] = {"files": 2, "additions": 60001, "deletions": 1}
    receipt["workspace"]["manifest_hash"] = compute_manifest_hash(receipt["workspace"]["files"])
    receipt["workspace"]["diff_hash"] = compute_diff_hash(
        receipt["workspace"]["base_commit"], receipt["workspace"]["files"]
    )
    receipt["deliverables"]["files"].append(
        {"path": "big.txt", "change": "added", "after_sha256": big_entry["after_sha256"]}
    )
    bundle = tmp_path / "big-bundle"
    export = bundle_mod.export_bundle(receipt, bundle, signer="local", key=_key())
    assert export["bytes"] < 50_000, "large diff must not be embedded in the default bundle"
    assert "line of text for a large diff" not in (bundle / "receipt.json").read_text(
        encoding="utf-8"
    )
    result = verify.verify_bundle(bundle, policy=fraud_bench._base_policy(), repo=repo)
    assert result["status"] == "pass", [row for row in result["rows"] if row["status"] != "pass"]
    # Symlink inside the repo is never followed or hashed into a receipt.
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("outside\n", encoding="utf-8")
    (repo / "link.txt").symlink_to(outside)
    symlinked = verify.verify_bundle(bundle, policy=fraud_bench._base_policy(), repo=repo)
    rows = {row["id"]: row for row in symlinked["rows"]}
    assert rows["workspace.coverage"]["status"] == "fail"
    assert "link.txt" in rows["workspace.coverage"]["detail"]
    # A receipt that lists a symlink target path as a delivered file fails closed.
    bad = copy.deepcopy(receipt)
    bad["workspace"]["files"].append(
        {
            "path": "link.txt",
            "change": "added",
            "before_sha256": None,
            "after_sha256": sha256_text("outside\n"),
            "binary": False,
            "size_after": 8,
            "additions": 1,
            "deletions": 0,
        }
    )
    bad["workspace"]["manifest_hash"] = compute_manifest_hash(bad["workspace"]["files"])
    bad["workspace"]["diff_hash"] = compute_diff_hash(
        bad["workspace"]["base_commit"], bad["workspace"]["files"]
    )
    bad_bundle = tmp_path / "symlink-bundle"
    bundle_mod.export_bundle(bad, bad_bundle, signer="local", key=_key())
    bad_result = verify.verify_bundle(bad_bundle, policy=fraud_bench._base_policy(), repo=repo)
    bad_rows = {row["id"]: row for row in bad_result["rows"]}
    assert bad_rows["workspace.files"]["status"] == "fail"
    assert "symlink_rejected" in bad_rows["workspace.files"]["detail"]
