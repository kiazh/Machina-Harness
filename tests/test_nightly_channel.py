"""The nightly channel tracks main without weakening the stable release pin."""

from __future__ import annotations

import json
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_nightly_workflow_tracks_green_main_and_uses_the_nightly_tag() -> None:
    workflow = (ROOT / ".github" / "workflows" / "nightly.yml").read_text(encoding="utf-8")

    assert 'workflows: ["CI"]' in workflow
    assert "github.event.workflow_run.conclusion == 'success'" in workflow
    assert "github.event.workflow_run.head_sha || 'main'" in workflow
    assert "python tools/build_nightly.py --output dist" in workflow
    assert "machina-setup-source-nightly-*.tar.gz" in workflow
    assert "--tag nightly" in workflow
    assert "id-token: write" in workflow
    assert "NPM_TOKEN" not in workflow
    assert "npm publish ./dist/machina-harness-*.tgz" in workflow


def test_release_publishing_uses_trusted_publishing() -> None:
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")

    assert "id-token: write" in workflow
    assert "NPM_TOKEN" not in workflow
    assert "npm publish ./distribution/npm --access public --provenance" in workflow


def test_nightly_launcher_pins_an_immutable_source_archive(tmp_path: Path) -> None:
    package = ROOT / "distribution" / "npm" / "package.json"
    source = ROOT / "distribution" / "npm" / "source.json"
    before = (package.read_bytes(), source.read_bytes())

    output = tmp_path / "dist"
    subprocess.run(
        [sys.executable, "tools/build_nightly.py", "--output", str(output)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )

    report = json.loads((output / "nightly.json").read_text(encoding="utf-8"))
    commit = report["commit"]
    assert report["nightly_version"].endswith(commit)
    assert report["source_name"] == f"machina-setup-source-nightly-{commit}.tar.gz"
    assert report["nightly_version"].startswith("0.0.0-nightly.")
    assert report["base_version"] == json.loads(before[0])["version"]

    with tarfile.open(output / report["launcher_name"], "r:gz") as archive:
        manifest = json.load(archive.extractfile("package/source.json"))
        packaged = json.load(archive.extractfile("package/package.json"))
    assert manifest["url"].endswith(f"/nightly/{report['source_name']}")
    assert manifest["sha256"] == report["source_sha256"]
    assert packaged["version"] == report["nightly_version"]

    assert (package.read_bytes(), source.read_bytes()) == before
