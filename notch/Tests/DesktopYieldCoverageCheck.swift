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
        metrics.deepWidth = 680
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

        // Final shape: a partial rectangle that starts at the physical screen
        // edge, animates 520 -> 680 per tab, and lives in a 680 pt window.
        precondition(metrics.expandedTop == 0, "The expanded shell must attach to the screen top")
        precondition(metrics.glanceTop == 38, "Compact and glance states must stay at the notch")
        precondition(metrics.expandedShoulder == 0, "No shoulders may remain")
        precondition(metrics.expandedWidth == 520, "Shallow tabs must use the narrow rectangle")
        precondition(metrics.deepWidth == 680, "Deep tabs must animate to the large rectangle")
        precondition(metrics.panelSize.width == 680, "Panel window must fit the large rectangle")
        precondition(metrics.panelSize.height == 800, "Panel canvas must end at the screen edge plus bottom padding")
        let shallow = DesktopYieldCoverage.expandedDesktopRects(metrics: metrics, in: frame)
        let deep = DesktopYieldCoverage.expandedDesktopRects(metrics: metrics, in: frame, width: metrics.deepWidth)
        precondition(shallow.count == 1 && deep.count == 1, "Expanded hit test must be one rectangle")
        precondition(shallow[0].width == 520 && deep[0].width == 680, "Per-tab width animation drifted")
        precondition(shallow[0].height == metrics.expandedHeight && deep[0].height == metrics.expandedHeight, "Card height drifted")
        precondition(shallow[0].minY == 0 && deep[0].minY == 0, "Card must attach to the screen top")

        // Shape hit testing runs in AppKit coordinates: square top at maxY and
        // rounded bottom corners at minY. The top strip is inside both widths.
        precondition(
            DesktopYieldCoverage.covers(CGPoint(x: 855, y: 1111), metrics: metrics, in: frame),
            "Shallow top strip must be clickable"
        )
        precondition(
            DesktopYieldCoverage.covers(
                CGPoint(x: 855, y: 1111), metrics: metrics, in: frame, width: metrics.deepWidth
            ),
            "Deep top strip must be clickable"
        )
        let rect = DesktopYieldCoverage.expandedRects(
            metrics: metrics, in: frame, width: metrics.deepWidth
        )[0]
        precondition(
            DropdownGeometry.contains(CGPoint(x: rect.minX, y: rect.maxY - 100), in: rect, topRadius: 30, bottomRadius: 30),
            "Top corners must be square and left side straight"
        )
        precondition(
            DropdownGeometry.contains(CGPoint(x: rect.maxX - 0.5, y: rect.maxY - 100), in: rect, topRadius: 30, bottomRadius: 30),
            "Right side must be straight"
        )
        precondition(
            DropdownGeometry.contains(CGPoint(x: rect.midX, y: rect.minY + 2), in: rect, topRadius: 30, bottomRadius: 30),
            "Bottom edge between the corners must be clickable"
        )
        precondition(
            !DropdownGeometry.contains(CGPoint(x: rect.minX + 1, y: rect.minY + 1), in: rect, topRadius: 30, bottomRadius: 30),
            "Bottom-left rounded corner must be excluded from hit testing"
        )
        precondition(
            !DropdownGeometry.contains(CGPoint(x: rect.maxX - 1, y: rect.minY + 1), in: rect, topRadius: 30, bottomRadius: 30),
            "Bottom-right rounded corner must be excluded from hit testing"
        )
        precondition(
            !DropdownGeometry.contains(CGPoint(x: rect.minX + 1, y: rect.maxY - 1), in: rect, topRadius: 30, bottomRadius: 30),
            "Top-left rounded corner must be excluded from hit testing"
        )
        precondition(
            !DropdownGeometry.contains(CGPoint(x: rect.maxX - 1, y: rect.maxY - 1), in: rect, topRadius: 30, bottomRadius: 30),
            "Top-right rounded corner must be excluded from hit testing"
        )
        precondition(
            DesktopYieldCoverage.covers(CGPoint(x: 855, y: 1111), metrics: metrics, in: frame),
            "The flat top segment must stay attached to the edge"
        )

        // The fixed panel canvas still owns a transparent band below the shell.
        // A worker target there must be treated as intercepted unless the panel
        // is ordered out or physically shrunk.
        let workerTarget = CGPoint(x: 855, y: 780)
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

        // A delivery may ask for the compact frame, but a live expand always
        // wins. This is the regression guard for the half-height clipped shell.
        precondition(
            ShellFramePolicy.useCompactFrame(requestedCompact: true, expanded: false),
            "A compact delivery must use the small frame"
        )
        precondition(
            !ShellFramePolicy.useCompactFrame(requestedCompact: true, expanded: true),
            "An expanded shell must never keep the compact delivery frame"
        )
        precondition(
            !ShellFramePolicy.useCompactFrame(requestedCompact: false, expanded: true),
            "An expanded shell must use the full canvas"
        )

        print("Final rectangle geometry, shell frame invariant and desktop yield coverage passed.")
    }
}
