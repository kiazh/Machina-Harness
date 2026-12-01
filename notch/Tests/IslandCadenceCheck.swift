import Foundation

/// Pure guard for the island's background poll cadence. Compact idle must not
/// pay for a full status decode on every timer tick, while an open surface must
/// always refresh immediately.
enum IslandCadenceCheck {
    static func run() {
        precondition(IslandCadence.statusPoll == 5, "Status poll drifted")
        precondition(IslandCadence.compactIdleStatus == 45, "Compact idle cadence drifted")
        precondition(IslandCadence.contextPoll == 10, "Context cadence drifted")
        precondition(IslandCadence.goalsPoll == 15, "Goals cadence drifted")

        precondition(
            IslandCadence.statusDue(expanded: true, glance: false, secondsSinceRefresh: 0),
            "An expanded shell must always poll"
        )
        precondition(
            IslandCadence.statusDue(expanded: false, glance: true, secondsSinceRefresh: 0),
            "A visible glance must always poll"
        )
        precondition(
            !IslandCadence.statusDue(expanded: false, glance: false, secondsSinceRefresh: 44.9),
            "Compact idle must stay quiet inside the 45 s window"
        )
        precondition(
            IslandCadence.statusDue(expanded: false, glance: false, secondsSinceRefresh: 45),
            "Compact idle must refresh once the window elapses"
        )
        print("Island cadence keeps compact idle quiet and open surfaces fresh.")
    }
}
