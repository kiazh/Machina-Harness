"""Exercise the native artifact reader against files in a disposable workspace."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS native artifact reader")
def test_native_reader_requires_a_verified_regular_artifact(tmp_path):
    swiftc = shutil.which("swiftc")
    if swiftc is None:
        pytest.skip("Swift compiler unavailable")
    source = (
        Path(__file__).resolve().parents[1] / "notch/Sources/MachinaNotch/PersonalArtifact.swift"
    )
    fixture = tmp_path / "fixture.swift"
    fixture.write_text(
        """
import CryptoKit
import Foundation

@main
struct ArtifactFixture {
    static func main() throws {
        let workspace = ProcessInfo.processInfo.arguments[1]
        let name = "8b675382-b4eb-45b3-a7aa-3127bd6af709.txt"
        let text = "A result Maki really saved."
        let data = Data(text.utf8)
        let digest = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
        let file = URL(fileURLWithPath: workspace).appendingPathComponent(name)
        try data.write(to: file, options: .atomic)
        let result = try PersonalArtifact.read(workspace: workspace, artifact: name, revision: digest)
        precondition(result == text)

        for extensionName in ["md", "py", "js", "json", "html", "svg"] {
            let fileName = "8b675382-b4eb-45b3-a7aa-3127bd6af709." + extensionName
            try data.write(to: URL(fileURLWithPath: workspace).appendingPathComponent(fileName))
            let savedSource = try PersonalArtifact.read(workspace: workspace, artifact: fileName, revision: digest)
            precondition(savedSource == text)
        }
        let outsideFormat = "8b675382-b4eb-45b3-a7aa-3127bd6af709.command"
        try data.write(to: URL(fileURLWithPath: workspace).appendingPathComponent(outsideFormat))
        do {
            _ = try PersonalArtifact.read(workspace: workspace, artifact: outsideFormat, revision: digest)
            preconditionFailure("Accepted an unsupported format")
        } catch PersonalArtifact.ReadError.unavailable {}

        do {
            _ = try PersonalArtifact.read(workspace: workspace, artifact: "../" + name, revision: digest)
            preconditionFailure("Accepted a traversal")
        } catch PersonalArtifact.ReadError.unavailable {}

        do {
            _ = try PersonalArtifact.read(workspace: workspace, artifact: name, revision: String(repeating: "0", count: 64))
            preconditionFailure("Accepted an incorrect revision")
        } catch PersonalArtifact.ReadError.changed {}

        let alias = "df0299f0-b75d-43fd-bbce-c464952e267b.txt"
        try FileManager.default.createSymbolicLink(
            at: URL(fileURLWithPath: workspace).appendingPathComponent(alias),
            withDestinationURL: file
        )
        do {
            _ = try PersonalArtifact.read(workspace: workspace, artifact: alias, revision: digest)
            preconditionFailure("Followed a symbolic link")
        } catch PersonalArtifact.ReadError.unavailable {}
    }
}
""",
        encoding="utf-8",
    )
    executable = tmp_path / "fixture"
    subprocess.run(
        [swiftc, "-swift-version", "6", str(source), str(fixture), "-o", str(executable)],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    subprocess.run(
        [str(executable), str(tmp_path.resolve())],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
