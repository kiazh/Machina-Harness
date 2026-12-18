import AppKit
import OSLog

final class AppDelegate: NSObject, NSApplicationDelegate {
    private var controller: NotchPanelController?

    func applicationDidFinishLaunching(_ notification: Notification) {
        let diagnostics = Logger(subsystem: "com.machina.notch", category: "permissions")
        diagnostics.notice("Screen Recording granted=\(ScreenCapture.isAuthorized) Accessibility granted=\(FocusedControl.isAuthorized)")
        NSApp.setActivationPolicy(.accessory)
        let controller = NotchPanelController()
        self.controller = controller
        controller.show()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    func applicationWillTerminate(_ notification: Notification) {
        controller?.shutDown()
    }
}
