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
        let notices = ActivityNotices(defaults: defaults) {
            delivered.append($0)
            return true
        }
        let quiet = Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 2, hour: 23))!
        let morning = Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 3, hour: 9))!
        notices.observe(["personal:baseline"], now: quiet)
        notices.observe(["personal:discovery", "personal:baseline"], now: quiet)
        await settle()
        precondition(delivered.isEmpty)

        notices.observe(["personal:discovery", "personal:baseline"], now: morning, canInterrupt: { false })
        await settle()
        precondition(delivered.isEmpty)
        notices.observe(["personal:discovery", "personal:baseline"], now: morning)
        await settle()
        precondition(delivered == ["personal:discovery"])

        let reopened = ActivityNotices(defaults: defaults) {
            delivered.append($0)
            return true
        }
        reopened.observe(["worker:finished", "personal:discovery"], now: morning.addingTimeInterval(60))
        await settle()
        precondition(delivered == ["personal:discovery"])
        reopened.observe(["worker:finished", "personal:discovery"], now: morning.addingTimeInterval(1_801))
        await settle()
        precondition(delivered == ["personal:discovery", "worker:finished"])
        reopened.observe(["worker:finished", "personal:discovery"], now: morning.addingTimeInterval(5_400))
        await settle()
        precondition(delivered == ["personal:discovery", "worker:finished"])
        print("Activity notices respect quiet hours, availability, cooldown, and restart history.")
    }

    private static func settle() async {
        for _ in 0..<8 { await Task.yield() }
    }
}
