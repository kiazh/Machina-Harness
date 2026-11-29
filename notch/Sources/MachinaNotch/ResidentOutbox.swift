import Foundation
import OSLog

/// Pending text from the companion. Attachments and screen data never enter the outbox.
struct ResidentOutbox {
    struct Entry: Codable {
        let id: UUID
        let sessionId: String
        let text: String
        let spoken: Bool
        let queuedAt: Date

        // The gateway retains accepted request IDs for seven days.
        func canReplay(at now: Date) -> Bool {
            (0..<(24 * 60 * 60)).contains(now.timeIntervalSince(queuedAt))
        }
    }

    static let limit = 12
    private static let maxEntryBytes = 128 * 1024
    private static let logger = Logger(subsystem: "com.machina.notch", category: "outbox")
    let directory: URL?

    static func installedDirectory(
        setupHome: String? = nil, environmentHome: String? = ProcessInfo.processInfo.environment["MACHINA_HOME"]
    ) -> URL {
        let configured = [environmentHome, setupHome].compactMap { candidate -> URL? in
            guard let candidate else { return nil }
            let value = candidate.trimmingCharacters(in: .whitespacesAndNewlines) as NSString
            let path = value.expandingTildeInPath
            guard path.hasPrefix("/") else { return nil }
            return URL(fileURLWithPath: path, isDirectory: true)
        }.first
        let root = configured ?? FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".machina", isDirectory: true)
        return root.appendingPathComponent("notch-outbox", isDirectory: true)
    }

    func load() -> [Entry] {
        guard let directory, (try? verifyDirectory(directory)) != nil,
              let paths = try? FileManager.default.contentsOfDirectory(
                  at: directory, includingPropertiesForKeys: [.isRegularFileKey, .isSymbolicLinkKey],
                  options: .skipsHiddenFiles
              ) else { return [] }
        let entries: [Entry] = paths.compactMap { path in
            guard path.pathExtension == "json",
                  let id = UUID(uuidString: path.deletingPathExtension().lastPathComponent),
                  let values = try? path.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey]),
                  values.isRegularFile == true, values.isSymbolicLink != true,
                  let file = try? FileHandle(forReadingFrom: path) else { return nil }
            defer { try? file.close() }
            guard let data = try? file.read(upToCount: Self.maxEntryBytes + 1),
                  data.count <= Self.maxEntryBytes,
                  let entry = try? JSONDecoder().decode(Entry.self, from: data),
                  entry.id == id, !entry.sessionId.isEmpty, !entry.text.isEmpty else { return nil }
            return entry
        }
        let ordered = entries.sorted { ($0.queuedAt, $0.id.uuidString) < ($1.queuedAt, $1.id.uuidString) }
        Self.logger.debug("Recovered \(ordered.count) pending follow-ups")
        return Array(ordered.prefix(Self.limit))
    }

    func save(_ entry: Entry) throws {
        guard let directory else { return }
        try FileManager.default.createDirectory(
            at: directory, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700]
        )
        try verifyDirectory(directory)
        let data = try JSONEncoder().encode(entry)
        guard data.count <= Self.maxEntryBytes else { throw CocoaError(.fileWriteUnknown) }
        let path = file(for: entry.id, in: directory)
        try data.write(to: path, options: .atomic)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: path.path)
        Self.logger.debug("Saved follow-up \(entry.id.uuidString, privacy: .public)")
    }

    func remove(_ id: UUID) throws {
        guard let directory, FileManager.default.fileExists(atPath: directory.path) else { return }
        try verifyDirectory(directory)
        do {
            try FileManager.default.removeItem(at: file(for: id, in: directory))
            Self.logger.debug("Removed follow-up \(id.uuidString, privacy: .public)")
        } catch let error as CocoaError where error.code == .fileNoSuchFile {
            return
        }
    }

    private func verifyDirectory(_ directory: URL) throws {
        let attributes = try FileManager.default.attributesOfItem(atPath: directory.path)
        guard attributes[.type] as? FileAttributeType == .typeDirectory,
              (attributes[.ownerAccountID] as? NSNumber)?.uint32Value == getuid(),
              let mode = (attributes[.posixPermissions] as? NSNumber)?.intValue,
              mode & 0o077 == 0 else { throw CocoaError(.fileReadNoPermission) }
    }

    private func file(for id: UUID, in directory: URL) -> URL {
        directory.appendingPathComponent(id.uuidString).appendingPathExtension("json")
    }
}
