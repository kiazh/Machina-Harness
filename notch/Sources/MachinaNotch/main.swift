import AppKit

// One resident, one notch. Launching a stale copy from another bundle path
// used to leave two floating mascots and two approval surfaces. Unless the
// operator explicitly opts into a second instance, hand the launch to the
// copy that is already running.
if ProcessInfo.processInfo.environment["MACHINA_NOTCH_ALLOW_MULTIPLE"] != "1" {
    let current = ProcessInfo.processInfo.processIdentifier
    let bundleID = Bundle.main.bundleIdentifier ?? "com.machina.notch"
    if let existing = NSRunningApplication.runningApplications(withBundleIdentifier: bundleID)
        .first(where: { $0.processIdentifier != current })
    {
        existing.activate(options: [.activateIgnoringOtherApps])
        exit(0)
    }
}

let application = NSApplication.shared
application.setActivationPolicy(.accessory)
let delegate = AppDelegate()
application.delegate = delegate
application.run()
