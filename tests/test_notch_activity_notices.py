"""Run the real macOS activity notice policy without desktop notifications."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS notification API")
def test_activity_notices_defer_new_events_and_suppress_repeats(tmp_path):
    swiftc = shutil.which("swiftc")
    if swiftc is None:
        pytest.skip("Swift compiler unavailable")
    source = (
        Path(__file__).resolve().parents[1] / "notch/Sources/MachinaNotch/ActivityNotices.swift"
    )
    fixture = tmp_path / "fixture.swift"
    fixture.write_text(
        r"""
import Foundation

@main
struct NoticeFixture {
    @MainActor
    static func main() async {
        let suite = UUID().uuidString
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set(true, forKey: ActivityNotices.enabledKey)
        var delivered: [String] = []
        let delivery: @MainActor (String, @MainActor () -> Bool) async throws -> Bool = { event, canDeliver in
            guard canDeliver() else { return false }
            delivered.append(event)
            return true
        }
        let now = Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 12, hour: 23))!
        let wake = Calendar.current.date(byAdding: .hour, value: 10, to: now)!
        let original = ActivityNotices(defaults: defaults, deliver: delivery)
        precondition(!original.interruptionsAllowed(at: now))
        precondition(original.interruptionsAllowed(at: wake))
        original.observe(["worker:previous"], sessionID: "resident", now: now)
        original.observe(["worker:new", "worker:previous"], sessionID: "resident", now: now)
        precondition(delivered.isEmpty)

        // The deferred notice survives an application restart.
        let restarted = ActivityNotices(defaults: defaults, deliver: delivery)
        restarted.observe(["worker:new", "worker:previous"], sessionID: "resident", now: wake)
        for _ in 0..<50 where delivered.isEmpty { await Task.yield() }
        precondition(delivered == ["worker:new"])
        restarted.observe(["personal:new"], sessionID: "resident", now: wake.addingTimeInterval(60))
        for _ in 0..<5 { await Task.yield() }
        precondition(delivered == ["worker:new"])

        restarted.observe(["personal:new"], sessionID: "resident", now: wake.addingTimeInterval(1_801))
        for _ in 0..<50 where delivered.count < 2 { await Task.yield() }
        precondition(delivered == ["worker:new", "personal:new"])
        var available = true
        restarted.observe(["worker:later", "personal:new"], sessionID: "resident", now: wake.addingTimeInterval(3_602)) { available }
        available = false
        for _ in 0..<5 { await Task.yield() }
        precondition(delivered.count == 2, "Starting a conversation should defer the pending notice")
        restarted.observe(["worker:later", "personal:new"], sessionID: "resident", now: wake.addingTimeInterval(3_663)) { available }
        for _ in 0..<5 { await Task.yield() }
        precondition(delivered.count == 2, "An active conversation should keep deferring the notice")
        available = true
        restarted.observe(["worker:later", "personal:new"], sessionID: "resident", now: wake.addingTimeInterval(3_664)) { available }
        for _ in 0..<50 where delivered.count < 3 { await Task.yield() }
        precondition(delivered.last == "worker:later")
        precondition(!ActivityNotices.withinQuietHours(hour: 8, start: 22, end: 8))
        precondition(ActivityNotices.withinQuietHours(hour: 7, start: 22, end: 8))
        precondition(ActivityNotices.withinQuietHours(hour: 13, start: 12, end: 15))

        let secondSuite = UUID().uuidString
        let quietDefaults = UserDefaults(suiteName: secondSuite)!
        defer { quietDefaults.removePersistentDomain(forName: secondSuite) }
        quietDefaults.set(false, forKey: ActivityNotices.enabledKey)
        quietDefaults.set(false, forKey: ActivityNotices.quietKey)
        let olderWorker = "worker:previously-shown"
        let rotating = ActivityNotices(defaults: quietDefaults, deliver: delivery)
        rotating.observe([olderWorker], sessionID: "resident", now: wake)
        for index in 0..<80 {
            rotating.observe([olderWorker, "personal:cycle-\(index)"], sessionID: "resident", now: wake)
        }
        quietDefaults.set(true, forKey: ActivityNotices.enabledKey)
        rotating.observe([olderWorker], sessionID: "resident", now: wake)
        for _ in 0..<50 { await Task.yield() }
        precondition(delivered.count == 3, "A visible old result appeared as new")

        let boundarySuite = UUID().uuidString
        let boundaryDefaults = UserDefaults(suiteName: boundarySuite)!
        defer { boundaryDefaults.removePersistentDomain(forName: boundarySuite) }
        boundaryDefaults.set(true, forKey: ActivityNotices.enabledKey)
        var clock = Calendar.current.date(from: DateComponents(
            year: 2026, month: 1, day: 12, hour: 21, minute: 59, second: 59
        ))!
        var checked = 0
        let boundary = ActivityNotices(defaults: boundaryDefaults, deliver: { event, canDeliver in
            checked += 1
            if checked == 1 { clock = clock.addingTimeInterval(2) }
            return try await delivery(event, canDeliver)
        }, clock: { clock })
        boundary.observe(["worker:baseline"], sessionID: "boundary")
        boundary.observe(["worker:boundary", "worker:baseline"], sessionID: "boundary")
        for _ in 0..<50 where checked == 0 { await Task.yield() }
        precondition(checked == 1)
        precondition(delivered.count == 3, "A notification escaped after quiet hours began")
        clock = wake
        boundary.observe(["worker:boundary", "worker:baseline"], sessionID: "boundary")
        for _ in 0..<50 where delivered.count < 4 { await Task.yield() }
        precondition(delivered.last == "worker:boundary")
    }
}
""",
        encoding="utf-8",
    )
    binary = tmp_path / "fixture"
    subprocess.run(
        [swiftc, "-swift-version", "6", str(source), str(fixture), "-o", str(binary)],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    executed = subprocess.run([str(binary)], capture_output=True, text=True, timeout=10)
    assert executed.returncode == 0, executed.stderr
