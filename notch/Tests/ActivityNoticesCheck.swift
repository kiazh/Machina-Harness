import Foundation

@MainActor
enum ActivityNoticesCheck {
    static func run() async {
        let suite = "machina.activity-check.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suite) else { preconditionFailure("Missing test defaults") }
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set(true, forKey: ActivityNotices.enabledKey)
        defaults.set(true, forKey: ActivityNotices.quietKey)
        defaults.set(22, forKey: ActivityNotices.quietStartKey)
        defaults.set(8, forKey: ActivityNotices.quietEndKey)

        var delivered: [String] = []
        let notices = ActivityNotices(defaults: defaults) { pending, canDeliver in
            guard canDeliver() else { return false }
            delivered.append(pending)
            return true
        }
        let quiet = Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 2, hour: 23))!
        let morning = Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 3, hour: 9))!
        notices.observe(["personal:baseline"], sessionID: "first", now: quiet)
        notices.observe(["personal:discovery", "personal:baseline"], sessionID: "first", now: quiet)
        await settle()
        precondition(delivered.isEmpty)

        notices.observe(["personal:discovery", "personal:baseline"], sessionID: "first", now: morning, canInterrupt: { false })
        await settle()
        precondition(delivered.isEmpty)
        notices.observe(["personal:discovery", "personal:baseline"], sessionID: "first", now: morning)
        await settle()
        precondition(delivered == ["personal:discovery"])

        let reopened = ActivityNotices(defaults: defaults) { pending, canDeliver in
            guard canDeliver() else { return false }
            delivered.append(pending)
            return true
        }
        reopened.observe(["worker:finished", "personal:discovery"], sessionID: "first", now: morning.addingTimeInterval(60))
        await settle()
        precondition(delivered == ["personal:discovery"])
        reopened.observe(["worker:finished", "personal:discovery"], sessionID: "first", now: morning.addingTimeInterval(1_801))
        await settle()
        precondition(delivered == ["personal:discovery", "worker:finished"])
        reopened.observe(["worker:finished", "personal:discovery"], sessionID: "first", now: morning.addingTimeInterval(5_400))
        await settle()
        precondition(delivered == ["personal:discovery", "worker:finished"])
        let afternoon = morning.addingTimeInterval(6 * 3_600)
        reopened.observe(["worker:old-pending"], sessionID: "first", now: afternoon, canInterrupt: { false })
        reopened.observe(["personal:existing"], sessionID: "second", now: afternoon)
        await settle()
        precondition(delivered == ["personal:discovery", "worker:finished"])
        reopened.observe(["personal:new", "personal:existing"], sessionID: "second", now: afternoon)
        // The delivery task has not started yet. A session switch must retire it.
        reopened.observe(["personal:existing"], sessionID: "third", now: afternoon)
        await settle()
        precondition(delivered == ["personal:discovery", "worker:finished"])
        reopened.observe(["personal:new", "personal:existing"], sessionID: "third", now: afternoon)
        await settle()
        precondition(delivered == ["personal:discovery", "worker:finished", "personal:new"])
        print("Activity notices respect quiet hours, availability, cooldown, restart, and session changes.")
    }

    private static func settle() async {
        for _ in 0..<8 { await Task.yield() }
    }
}
