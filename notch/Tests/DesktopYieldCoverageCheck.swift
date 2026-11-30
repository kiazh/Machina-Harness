import Foundation
import AppKit

enum DesktopYieldCoverageCheck {
    static func run() {
        var metrics = IslandMetrics()
        metrics.hasNotch = true
        metrics.notchHeight = 38
        metrics.cameraWidth = 209
        metrics.cameraHeight = 38
        metrics.compactWidth = metrics.cameraWidth + metrics.wingWidth * 2
        metrics.compactHeight = metrics.notchHeight
        metrics.expandedWidth = 520
        metrics.expandedHeight = 760

        let appKitFrame = CGRect(x: 0, y: 0, width: 1710, height: 1112)
        let frame = DesktopYieldCoverage.desktopFrame(
            fromAppKit: appKitFrame, mainDisplayHeight: appKitFrame.height
        )
        precondition(frame == appKitFrame, "Main display must stay in Quartz coordinates")
        precondition(
            DesktopYieldCoverage.appKitPoint(
                CGPoint(x: 855, y: 19), mainDisplayHeight: appKitFrame.height
            ).y == 1093,
            "Camera point must flip into AppKit coordinates"
        )

        // The fixed panel canvas is 730 x 838 pt. A worker target near its
        // left edge looks transparent but still owns the click unless the
        // panel is ordered out or physically shrunk.
        let workerTarget = CGPoint(x: 492, y: 112)
        precondition(
            DesktopYieldCoverage.coversDesktop(workerTarget, metrics: metrics, in: frame),
            "Full panel bounds must be treated as intercepting"
        )
        precondition(
            !DesktopYieldCoverage.expandedDesktopRects(metrics: metrics, in: frame)
                .contains(where: { $0.contains(workerTarget) }),
            "The point is outside the visible shell but still inside panel bounds"
        )
        precondition(
            !DesktopYieldCoverage.coversDeliveryFrame(workerTarget, metrics: metrics, in: frame),
            "The compact delivery frame must not intercept the worker target"
        )
        precondition(
            DesktopYieldCoverage.coversDeliveryFrame(
                CGPoint(x: 855, y: 19), metrics: metrics, in: frame
            ),
            "The camera target itself stays inside the compact frame"
        )

        print("Desktop yield coverage and compact delivery frame passed.")
    }
}
