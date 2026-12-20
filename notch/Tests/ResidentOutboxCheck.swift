import Foundation

@main struct ResidentOutboxCheck {
    @MainActor static func main() async throws {
        ScreenRequestCheck.run()
        VoiceShortcutBindingCheck.run()
        VoicePrivacyCheck.run()
        MakiOperatorFixCheck.run()
        NotchPolishCheck.run()
        DesktopYieldCoverageCheck.run()
        IslandCadenceCheck.run()
        await ActivityNoticesCheck.run()
        let root = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
        let installation = root.appendingPathComponent("Setup Profile", isDirectory: true)
        let override = root.appendingPathComponent("Shell Profile", isDirectory: true)
        let setupOutbox = installation.appendingPathComponent("notch-outbox", isDirectory: true)
        let shellOutbox = override.appendingPathComponent("notch-outbox", isDirectory: true)
        for environmentHome in [nil, " ", "relative-profile"] {
            precondition(ResidentOutbox.installedDirectory(
                setupHome: installation.path, environmentHome: environmentHome
            ) == setupOutbox)
        }
        precondition(ResidentOutbox.installedDirectory(
            setupHome: installation.path, environmentHome: override.path
        ) == shellOutbox)
        let directory = root.appendingPathComponent("outbox", isDirectory: true)
        let outbox = ResidentOutbox(directory: directory)
        let queuedAt = Date(timeIntervalSince1970: 1)
        let earlier = entry(at: queuedAt)
        let later = entry(at: queuedAt.addingTimeInterval(1))

        try outbox.save(later)
        try outbox.save(earlier)
        let reopened = ResidentOutbox(directory: directory)
        precondition(reopened.load().map(\.id) == [earlier.id, later.id])
        let directoryMode = try mode(of: directory)
        let entryMode = try mode(of: directory.appendingPathComponent(earlier.id.uuidString + ".json"))
        precondition(directoryMode == 0o700 && entryMode == 0o600)
        try reopened.remove(earlier.id)
        precondition(outbox.load().map(\.id) == [later.id])

        let link = root.appendingPathComponent("outbox-link", isDirectory: true)
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: directory)
        let redirected = ResidentOutbox(directory: link)
        precondition((try? redirected.save(earlier)) == nil)
        precondition(redirected.load().isEmpty && reopened.load().map(\.id) == [later.id])

        precondition(!earlier.canReplay(at: queuedAt.addingTimeInterval(-1)))
        precondition(earlier.canReplay(at: queuedAt))
        precondition(earlier.canReplay(at: queuedAt.addingTimeInterval(86_399)))
        precondition(!earlier.canReplay(at: queuedAt.addingTimeInterval(86_400)))
        print("Outbox reload, ordering, private permissions, path containment, and replay limit passed.")
    }

    private static func entry(at time: Date) -> ResidentOutbox.Entry {
        .init(id: UUID(), sessionId: "test-session", text: "A follow-up", spoken: false, queuedAt: time)
    }

    private static func mode(of path: URL) throws -> Int? {
        let attributes = try FileManager.default.attributesOfItem(atPath: path.path)
        return (attributes[.posixPermissions] as? NSNumber)?.intValue
    }
}
