"""The release SBOM is deterministic CycloneDX 1.7 metadata."""

from __future__ import annotations

from pathlib import Path

from tools.generate_sbom import _requirement_component, build_sbom


def test_sbom_is_cyclonedx_1_7_and_deterministic(tmp_path: Path) -> None:
    project = tmp_path / "pyproject.toml"
    project.write_text(
        """
[project]
name = "demo"
version = "1.2.3"
dependencies = ["httpx>=0.27", "rich==13.9.4"]
[project.optional-dependencies]
dev = ["pytest>=8"]
""",
        encoding="utf-8",
    )
    first = build_sbom(project)
    second = build_sbom(project)
    assert first == second
    assert first["bomFormat"] == "CycloneDX"
    assert first["specVersion"] == "1.7"
    assert first["serialNumber"].startswith("urn:uuid:")
    names = {component["name"] for component in first["components"]}
    assert names == {"httpx", "rich", "pytest"}
    assert next(c for c in first["components"] if c["name"] == "rich")["version"] == "13.9.4"


def test_requirement_parser_handles_extras_markers_and_versions() -> None:
    assert _requirement_component("httpx[http2]>=0.27; python_version >= '3.11'") == ("httpx", "")
    assert _requirement_component("mcp==2.3.0") == ("mcp", "2.3.0")


def test_sbom_prefers_locked_resolution_with_hashes(tmp_path: Path) -> None:
    project = tmp_path / "pyproject.toml"
    project.write_text(
        """
[project]
name = "demo"
version = "1.2.3"
dependencies = ["httpx>=0.27"]
""",
        encoding="utf-8",
    )
    lock = tmp_path / "uv.lock"
    lock.write_text(
        """
version = 1
revision = 3

[[package]]
name = "demo"
version = "1.2.3"
source = { editable = "." }
dependencies = [
    { name = "httpx" },
]

[[package]]
name = "httpx"
version = "0.28.1"
source = { registry = "https://pypi.org/simple" }
sdist = { url = "https://files.example/httpx-0.28.1.tar.gz", hash = "sha256:abc123" }
wheels = [
    { url = "https://files.example/httpx-0.28.1-py3-none-any.whl", hash = "sha256:def456" },
]

[[package]]
name = "pytest"
version = "8.4.0"
source = { registry = "https://pypi.org/simple" }
sdist = { url = "https://files.example/pytest-8.4.0.tar.gz", hash = "sha256:devonly" }
""",
        encoding="utf-8",
    )

    document = build_sbom(project)

    assert document["metadata"]["properties"] == [
        {"name": "machina:resolution", "value": "uv.lock"}
    ]
    assert [c["name"] for c in document["components"]] == ["httpx"]
    httpx = document["components"][0]
    assert httpx["version"] == "0.28.1"
    assert {h["content"] for h in httpx["hashes"]} == {"abc123", "def456"}
    assert all(h["alg"] == "SHA-256" for h in httpx["hashes"])
    assert [r["url"] for r in httpx["externalReferences"]] == [
        "https://files.example/httpx-0.28.1-py3-none-any.whl",
        "https://files.example/httpx-0.28.1.tar.gz",
    ]


def test_sbom_falls_back_when_lock_is_absent(tmp_path: Path) -> None:
    project = tmp_path / "pyproject.toml"
    project.write_text(
        """
[project]
name = "demo"
version = "1.2.3"
dependencies = ["rich==13.9.4"]
""",
        encoding="utf-8",
    )

    document = build_sbom(project)

    assert document["metadata"]["properties"] == [
        {"name": "machina:resolution", "value": "pyproject"}
    ]
    assert [c["name"] for c in document["components"]] == ["rich"]


def test_sbom_labels_an_empty_lock_fallback_as_pyproject(tmp_path: Path) -> None:
    project = tmp_path / "pyproject.toml"
    project.write_text(
        """
[project]
name = "demo"
version = "1.2.3"
dependencies = ["rich==13.9.4"]
""",
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    document = build_sbom(project)

    assert document["metadata"]["properties"] == [
        {"name": "machina:resolution", "value": "pyproject"}
    ]
    assert [c["name"] for c in document["components"]] == ["rich"]
