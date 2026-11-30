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
        metrics.screenWidth = 1710
        metrics.screenHeight = 1112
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

        // The physical window is the full display width. A worker target in the
        // upper-left body still belongs to the panel unless delivery shrinks
        // and orders it out.
        let workerTarget = CGPoint(x: 492, y: 112)
        let panelRect = DesktopYieldCoverage.panelDesktopRect(metrics: metrics, in: frame)
        precondition(panelRect.minX == 0 && panelRect.width == 1710, "Panel window must be flush edge to edge")
        precondition(panelRect.contains(workerTarget), "Full panel bounds must be treated as intercepting")
        precondition(
            DesktopYieldCoverage.expandedDesktopRects(metrics: metrics, in: frame)
                .contains(where: { $0.contains(workerTarget) }),
            "The upper body of the full-width sheet must be visible shell"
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

        // The shoulder is a real path: transparent wedges beside the flare must
        // pass through, while the camera cap and full-width body stay hittable.
        let shellHeight = metrics.expandedTop + metrics.expandedShoulder + metrics.expandedHeight
        let shellRect = CGRect(
            x: 0, y: appKitFrame.height - shellHeight,
            width: appKitFrame.width, height: shellHeight
        )
        let geometry = ExpandedShellGeometry(
            topWidth: metrics.cameraWidth,
            topHeight: metrics.expandedTop,
            shoulderHeight: metrics.expandedShoulder
        )
        precondition(
            geometry.contains(CGPoint(x: 855, y: 1093), in: shellRect),
            "The camera cap must stay hittable"
        )
        precondition(
            !geometry.contains(CGPoint(x: 100, y: 1062), in: shellRect),
            "The transparent wedge beside the shoulder must click through"
        )
        precondition(
            geometry.contains(CGPoint(x: 100, y: 700), in: shellRect),
            "The full-width body must be hittable"
        )
        precondition(
            !geometry.contains(CGPoint(x: 2, y: 252), in: shellRect),
            "The rounded bottom corner must click through"
        )

        print("Full-width panel, compact delivery frame, and shell path passed.")
    }
}
