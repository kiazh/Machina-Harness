import CryptoKit
import Darwin
import Foundation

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

