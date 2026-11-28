import Foundation
import OSLog
import UserNotifications

@MainActor
final class ActivityNotices {
    static let enabledKey = "maki.activityNotices"
    static let quietKey = "maki.quietHoursEnabled"
    static let quietStartKey = "maki.quietHoursStart"
    static let quietEndKey = "maki.quietHoursEnd"

    private let defaults: UserDefaults
    private let deliver: @MainActor (String) async throws -> Bool
    private let logger = Logger(subsystem: "com.machina.notch", category: "activityNotices")
    private static let seenKey = "maki.activityNoticesSeen"
    private static let pendingKey = "maki.activityNoticePending"
    private static let queuedAtKey = "maki.activityNoticeQueuedAt"
    private static let deliveredAtKey = "maki.activityNoticeDeliveredAt"
    private var submitting = false
    private var lastAttempt = Date.distantPast

    init(
        defaults: UserDefaults = .standard,
        deliver: (@MainActor (String) async throws -> Bool)? = nil
    ) {
        self.defaults = defaults
        self.deliver = deliver ?? { pending in
            let center = UNUserNotificationCenter.current()
            let settings = await center.notificationSettings()
            guard defaults.bool(forKey: Self.enabledKey),
                  settings.authorizationStatus == .authorized,
                  defaults.string(forKey: Self.pendingKey) == pending else { return false }
            let content = UNMutableNotificationContent()
            let personal = pending.hasPrefix("personal:")
            content.title = personal ? "Maki saved something new" : "Maki finished a task"
            content.body = personal ? "Open My world to see it." : "Open For you to see the result."
            try await center.add(UNNotificationRequest(identifier: pending, content: content, trigger: nil))
            return true
        }
    }

    var enabled: Bool { defaults.bool(forKey: Self.enabledKey) }

    func setEnabled(_ enabled: Bool) async -> Bool {
        var allowed = false
        if enabled {
            do {
                allowed = try await UNUserNotificationCenter.current().requestAuthorization(options: [.alert])
            } catch {
                logger.error("Could not request activity notifications")
            }
        }
        defaults.set(allowed, forKey: Self.enabledKey)
        if !allowed { defaults.removeObject(forKey: Self.pendingKey) }
        return allowed
    }

    func observe(
        _ candidates: [String],
        now: Date = Date(),
        canInterrupt: @escaping @MainActor () -> Bool = { true }
    ) {
        let prior = defaults.stringArray(forKey: Self.seenKey)
        let seen = Set(prior ?? [])
        let fresh = candidates.filter { !seen.contains($0) }
        if !fresh.isEmpty || prior == nil {
            // A completed worker can stay visible while personal events
            // rotate. Keep visible IDs when trimming unrelated history.
            let visible = Array(candidates.prefix(80))
            let visibleIDs = Set(visible)
            let history = (prior ?? []).filter { !visibleIDs.contains($0) }
            defaults.set(Array(history.suffix(80 - visible.count)) + visible, forKey: Self.seenKey)
        }
        guard enabled else { return }
        if prior != nil, let latest = fresh.first {
            defaults.set(latest, forKey: Self.pendingKey)
            defaults.set(now, forKey: Self.queuedAtKey)
        }
        guard let pending = defaults.string(forKey: Self.pendingKey),
              let queuedAt = defaults.object(forKey: Self.queuedAtKey) as? Date else { return }
        if now.timeIntervalSince(queuedAt) > 86_400 {
            defaults.removeObject(forKey: Self.pendingKey)
            return
        }
        let lastNotice = defaults.object(forKey: Self.deliveredAtKey) as? Date ?? .distantPast
        guard canInterrupt(), !submitting, now.timeIntervalSince(lastAttempt) >= 60,
              now.timeIntervalSince(lastNotice) >= 1_800,
              interruptionsAllowed(at: now) else { return }

        submitting = true
        Task { @MainActor in
            defer { submitting = false }
            do {
                guard enabled, canInterrupt(), interruptionsAllowed(at: now) else { return }
                lastAttempt = now
                guard try await deliver(pending) else { return }
                defaults.set(now, forKey: Self.deliveredAtKey)
                if defaults.string(forKey: Self.pendingKey) == pending {
                    defaults.removeObject(forKey: Self.pendingKey)
                }
            } catch {
                logger.error("Could not deliver a Maki activity notification")
            }
        }
    }

    func interruptionsAllowed(at now: Date = Date()) -> Bool {
        let quiet = defaults.object(forKey: Self.quietKey) as? Bool ?? true
        let hour = Calendar.current.component(.hour, from: now)
        let start = defaults.object(forKey: Self.quietStartKey) as? Int ?? 22
        let end = defaults.object(forKey: Self.quietEndKey) as? Int ?? 8
        return !quiet || !Self.withinQuietHours(hour: hour, start: start, end: end)
    }

    nonisolated static func withinQuietHours(hour: Int, start: Int, end: Int) -> Bool {
        if start == end { return false }
        if start < end { return start <= hour && hour < end }
        return hour >= start || hour < end
    }
}
