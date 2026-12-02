import AppKit

@MainActor
final class DesktopFixture: NSObject, NSApplicationDelegate {
    private var window: NSWindow?

    func applicationDidFinishLaunching(_ notification: Notification) {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 320, height: 140),
            styleMask: [.titled, .closable],
            backing: .buffered,
            defer: false
        )
        window.title = "Maki Desktop Fixture"
        let button = NSButton(title: "Record fixture click", target: self, action: #selector(clicked))
        button.frame = NSRect(x: 40, y: 40, width: 220, height: 40)
        window.contentView?.addSubview(button)
        window.center()
        window.orderFrontRegardless()
        self.window = window
    }

    @objc private func clicked() {
        guard let path = ProcessInfo.processInfo.environment["MAKI_FIXTURE_MARKER"] else { return }
        try? "verified\n".write(toFile: path, atomically: true, encoding: .utf8)
    }
}

@main
struct RunFixture {
    @MainActor static func main() {
        let app = NSApplication.shared
        let fixture = DesktopFixture()
        app.setActivationPolicy(.accessory)
        app.delegate = fixture
        app.run()
    }
}
