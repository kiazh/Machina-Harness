import CryptoKit
import Darwin
import Foundation
import SwiftUI

enum PersonalArtifact {
    private static let formats: Set<Substring> = ["txt", "md", "py", "js", "json", "html", "svg"]

    enum ReadError: LocalizedError {
        case unavailable
        case changed

        var errorDescription: String? {
            switch self {
            case .unavailable: return "This artifact is unavailable."
            case .changed: return "The saved file has changed since Maki recorded it."
            }
        }
    }

    static func read(workspace: String, artifact: String, revision: String) throws -> String {
        let parts = artifact.split(separator: ".", omittingEmptySubsequences: false)
        guard workspace.hasPrefix("/"), parts.count == 2, formats.contains(parts[1]),
              let name = parts.first.map(String.init),
              UUID(uuidString: name)?.uuidString.lowercased() == name,
              revision.count == 64 else { throw ReadError.unavailable }

        let directory = open(workspace, O_RDONLY | O_DIRECTORY | O_NOFOLLOW)
        guard directory >= 0 else { throw ReadError.unavailable }
        defer { close(directory) }
        let descriptor = openat(directory, artifact, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
        guard descriptor >= 0 else { throw ReadError.unavailable }
        let file = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
        var info = stat()
        guard fstat(descriptor, &info) == 0, info.st_mode & S_IFMT == S_IFREG,
              info.st_size <= 4_096 else { throw ReadError.unavailable }
        guard let data = try file.read(upToCount: 4_097), data.count <= 4_096,
              let text = String(data: data, encoding: .utf8) else { throw ReadError.unavailable }
        let digest = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
        guard digest == revision else { throw ReadError.changed }
        return text
    }
}

struct PersonalArtifactButton: View {
    let workspace: String
    let artifact: String
    let revision: String
    @State private var contents: String?
    @State private var isLoading = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Button(contents == nil ? "Read saved artifact" : "Hide saved artifact") {
                if contents != nil {
                    contents = nil
                    return
                }
                isLoading = true
                let (root, name, hash) = (workspace, artifact, revision)
                Task { @MainActor in
                    let result = await Task.detached {
                        Result { try PersonalArtifact.read(workspace: root, artifact: name, revision: hash) }
                    }.value
                    switch result {
                    case .success(let text): contents = text
                    case .failure(let error): contents = error.localizedDescription
                    }
                    isLoading = false
                }
            }
            .disabled(isLoading)
            if let contents {
                Text(verbatim: contents)
                    .font(.system(size: 13, design: .monospaced))
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }
}
