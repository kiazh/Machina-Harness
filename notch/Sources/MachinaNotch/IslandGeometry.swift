import AppKit
import SwiftUI

/// One frame invariant for the shell. A delivery may request the small physical
/// window, but an expanded intent always wins. Extracted so the native check
/// can pin the rule without standing up an AppKit panel.
enum ShellFramePolicy {
    static func useCompactFrame(requestedCompact: Bool, expanded: Bool) -> Bool {
        requestedCompact && !expanded
    }
}

enum IslandMotion {    static let fast: Animation = .timingCurve(0.2, 0.78, 0.25, 1, duration: 0.14)
    static let medium: Animation = .timingCurve(0.2, 0.78, 0.25, 1, duration: 0.25)
    static let slow: Animation = .timingCurve(0.2, 0.78, 0.25, 1, duration: 0.42)
    static let spring: Animation = .timingCurve(0.18, 1.15, 0.38, 1, duration: 0.22)
    static let morph: Animation = .timingCurve(0.2, 0.78, 0.25, 1, duration: 0.42)
    static let page: Animation = .timingCurve(0.2, 0.78, 0.25, 1, duration: 0.24)
    static let nav: Animation = .timingCurve(0.2, 0.78, 0.25, 1, duration: 0.28)
}

/// The notch is one anchored surface with three levels. The camera region is
/// measured from the real auxiliary top areas; the two eye wings flank it and
/// never move when the shell widens into a glance or expanded page.
struct IslandMetrics: Equatable {
    var hasNotch = false
    var notchWidth: CGFloat = 184
    var notchHeight: CGFloat = 32
    var cameraWidth: CGFloat = 184
    var cameraHeight: CGFloat = 16
    var wingWidth: CGFloat = 40
    var compactWidth: CGFloat = 264
    var compactHeight: CGFloat = 32
    var glanceWidth: CGFloat = 354
    var glanceHeight: CGFloat = 200
    /// Shallow tabs animate from this narrow rectangle; deep tabs widen to
    /// `deepWidth`. The window itself is sized for the wide state.
    var expandedWidth: CGFloat = 520
    var deepWidth: CGFloat = 680
    var expandedHeight: CGFloat = 760

    static let panelPadding: CGFloat = 40
    static let bottomPadding: CGFloat = 40
    static let alertHeight: CGFloat = 58
    static let minAlertWidth: CGFloat = 460
    static let bannerGap: CGFloat = 8
    static let menuBarHeight: CGFloat = 24
    static let expandedCornerRadius: CGFloat = 30
    static let dropdownBottomRadius: CGFloat = 30

    var compactSize: CGSize { CGSize(width: compactWidth, height: compactHeight) }
    var expandedCardHeight: CGFloat { max(200, expandedHeight - expandedTop) }
    var expandedSize: CGSize { CGSize(width: expandedWidth, height: expandedCardHeight) }
    var deepSize: CGSize { CGSize(width: deepWidth, height: expandedCardHeight) }
    var alertSize: CGSize {
        CGSize(width: max(Self.minAlertWidth, notchWidth + 260), height: notchHeight + Self.alertHeight)
    }

    var compactTop: CGFloat { 0 }
    /// The expanded rectangle is anchored at the physical screen edge. It
    /// covers the menu-bar strip around the camera, so there is no floating
    /// card top or desktop gap above the shell.
    /// The expanded shell is attached to the screen top; its rounded top
    /// corners curve inward from the physical edge.
    var expandedTop: CGFloat { 0 }
    /// Compact and glance states still sit at the notch, above the expanded
    /// rectangle's top edge.
    var glanceTop: CGFloat { hasNotch ? max(Self.menuBarHeight, notchHeight) : Self.menuBarHeight }
    /// The accepted final shell is a plain rectangle. There are no shoulders,
    /// cap curves or side flares left to hit-test.
    var expandedShoulder: CGFloat { 0 }

    var panelSize: CGSize {
        CGSize(
            width: max(expandedWidth, deepWidth, glanceWidth, alertSize.width),
            height: expandedHeight + Self.bottomPadding
        )
    }

    /// The visible expanded rectangle, in AppKit coordinates. The narrow state
    /// is the default; callers pass `model.shellWidth` for deep pages.
    func expandedRect(in screen: NSScreen, width: CGFloat? = nil) -> NSRect {
        let shellWidth = width ?? expandedWidth
        return NSRect(
            x: screen.frame.midX - shellWidth / 2,
            y: screen.frame.maxY - expandedHeight,
            width: shellWidth,
            height: expandedCardHeight
        )
    }

    func windowFrame(in screen: NSScreen) -> NSRect {
        let area = screen.frame
        let size = panelSize
        return NSRect(
            x: area.midX - size.width / 2,
            y: area.maxY - size.height,
            width: size.width,
            height: size.height
        )
    }

    /// A small physical window while a desktop sequence runs. The normal panel
    /// is a fixed large canvas (transparent when compact); `DesktopInput` sees
    /// its whole bounds even when only the camera strip is visible.
    func deliveryFrame(in screen: NSScreen) -> NSRect {
        let area = screen.frame
        let size = CGSize(
            width: compactWidth + Self.panelPadding * 2,
            height: compactHeight + Self.bottomPadding
        )
        return NSRect(
            x: area.midX - size.width / 2,
            y: area.maxY - size.height,
            width: size.width,
            height: size.height
        )
    }

    static func read(from screen: NSScreen) -> IslandMetrics {
        var metrics = IslandMetrics()
        let frame = screen.frame
        let safeTop = screen.safeAreaInsets.top

        if safeTop > 0 {
            metrics.hasNotch = true
            metrics.notchHeight = max(30, safeTop)
            if let left = screen.auxiliaryTopLeftArea,
               let right = screen.auxiliaryTopRightArea {
                metrics.notchWidth = max(140, min(frame.width * 0.42, frame.width - left.width - right.width))
            } else {
                metrics.notchWidth = min(220, max(150, frame.width * 0.13))
            }
            metrics.cameraWidth = metrics.notchWidth
            metrics.cameraHeight = metrics.notchHeight
            metrics.wingWidth = 40
            metrics.compactWidth = metrics.cameraWidth + metrics.wingWidth * 2
            metrics.compactHeight = metrics.notchHeight
        } else {
            metrics.hasNotch = false
            metrics.notchWidth = 184
            metrics.cameraWidth = 184
            metrics.cameraHeight = 16
            metrics.wingWidth = 40
            metrics.compactWidth = 264
            metrics.compactHeight = 32
        }

        metrics.glanceWidth = min(354, frame.width - 24)
        metrics.glanceHeight = 200
        metrics.expandedHeight = min(760, max(560, frame.height - metrics.expandedTop - 70))
        return metrics
    }

    /// The click/hover rect for the level that is actually visible. The glance
    /// rect includes the eye bar above it because the whole shape is one panel.
    func islandRect(
        in screen: NSScreen,
        expanded: Bool,
        glance: Bool = false,
        width: CGFloat? = nil
    ) -> NSRect {
        if expanded {
            // The drawn rectangle starts at the physical screen edge and covers
            // the menu-bar strip around the camera. The hit rect matches it.
            return expandedRect(in: screen, width: width)
        }
        if glance {
            // Compact and glance stay anchored at the notch, not at y=0.
            let size = CGSize(
                width: min(glanceWidth, screen.frame.width - 24),
                height: glanceTop + glanceHeight
            )
            return NSRect(
                x: screen.frame.midX - size.width / 2,
                y: screen.frame.maxY - size.height,
                width: size.width,
                height: size.height
            )
        }
        return NSRect(
            x: screen.frame.midX - compactWidth / 2,
            y: screen.frame.maxY - compactHeight,
            width: compactWidth,
            height: compactHeight
        )
    }

    /// The expanded shell is one partial-width rectangle from y=0. Its top strip
    /// sits over the menu bar and stays clickable inside the shell width.
    func expandedHitRects(in screen: NSScreen, width: CGFloat? = nil) -> [NSRect] {
        DesktopYieldCoverage.expandedRects(metrics: self, in: screen.frame, width: width)
    }

    /// The physical camera/notch center. This never follows the expression,
    /// the glance width, or the expanded page width.
    func cameraRect(in screen: NSScreen) -> NSRect {
        NSRect(
            x: screen.frame.midX - cameraWidth / 2,
            y: screen.frame.maxY - cameraHeight,
            width: cameraWidth,
            height: cameraHeight
        )
    }

    /// The legacy banner overlay is not part of this surface.
    func bannerRect(in screen: NSScreen) -> NSRect { .null }
}

/// Hit test for the final dropdown: square top corners, straight vertical
/// sides, and only the two bottom corners rounded. Shared by AppKit hit tests
/// and the native geometry check so they cannot drift apart.
enum DropdownGeometry {
    static func contains(
        _ point: CGPoint, in rect: CGRect,
        topRadius: CGFloat = 0, bottomRadius: CGFloat
    ) -> Bool {
        guard rect.contains(point) else { return false }
        let bottom = min(max(0, bottomRadius), rect.width / 2, rect.height / 2)
        if bottom > 0, point.y < rect.minY + bottom {
            if point.x < rect.minX + bottom {
                let centre = CGPoint(x: rect.minX + bottom, y: rect.minY + bottom)
                return hypot(point.x - centre.x, point.y - centre.y) <= bottom
            }
            if point.x > rect.maxX - bottom {
                let centre = CGPoint(x: rect.maxX - bottom, y: rect.minY + bottom)
                return hypot(point.x - centre.x, point.y - centre.y) <= bottom
            }
        }
        let top = min(max(0, topRadius), rect.width / 2, rect.height / 2)
        if top > 0, point.y > rect.maxY - top {
            if point.x < rect.minX + top {
                let centre = CGPoint(x: rect.minX + top, y: rect.maxY - top)
                return hypot(point.x - centre.x, point.y - centre.y) <= top
            }
            if point.x > rect.maxX - top {
                let centre = CGPoint(x: rect.maxX - top, y: rect.maxY - top)
                return hypot(point.x - centre.x, point.y - centre.y) <= top
            }
        }
        return true
    }
}

/// Frame-only version of the expanded hit test. It has no `NSScreen` dependency
/// so desktop delivery can decide whether restoring the shell would re-cover a
/// click target, and a plain Swift check can lock the rule down.
enum DesktopYieldCoverage {
    /// `DesktopStep` coordinates and `CGWindowList` bounds use Quartz's
    /// top-left origin; `NSScreen.frame` uses AppKit's bottom-left origin.
    static func appKitPoint(_ point: CGPoint, mainDisplayHeight: CGFloat) -> CGPoint {
        CGPoint(x: point.x, y: mainDisplayHeight - point.y)
    }

    /// Convert an AppKit screen frame into the space used by desktop steps and
    /// the window-owner check in `DesktopInput`.
    static func desktopFrame(fromAppKit frame: CGRect, mainDisplayHeight: CGFloat) -> CGRect {
        CGRect(
            x: frame.minX,
            y: mainDisplayHeight - frame.maxY,
            width: frame.width,
            height: frame.height
        )
    }

    /// The full panel bounds in Quartz coordinates. `DesktopInput.owner(at:)`
    /// tests window bounds, not the clipped shell shape, so this is the rect
    /// that can intercept a click even when the compact notch looks tiny.
    static func panelDesktopRect(
        metrics: IslandMetrics,
        in frame: CGRect
    ) -> CGRect {
        let size = metrics.panelSize
        return CGRect(
            x: frame.midX - size.width / 2,
            y: frame.minY,
            width: size.width,
            height: size.height
        )
    }

    /// Expanded shell rects in Quartz top-left coordinates. The final shell is
    /// one partial-width rectangle from the screen edge; no cap or shoulders.
    static func expandedDesktopRects(
        metrics: IslandMetrics,
        in frame: CGRect,
        width: CGFloat? = nil
    ) -> [CGRect] {
        let shellWidth = width ?? metrics.expandedWidth
        return [
            CGRect(
                x: frame.midX - shellWidth / 2,
                y: frame.minY + metrics.expandedTop,
                width: shellWidth,
                height: metrics.expandedCardHeight
            )
        ]
    }

    static func coversDesktop(
        _ point: CGPoint,
        metrics: IslandMetrics,
        in frame: CGRect
    ) -> Bool {
        panelDesktopRect(metrics: metrics, in: frame).contains(point)
    }

    static func coversDeliveryFrame(
        _ point: CGPoint,
        metrics: IslandMetrics,
        in frame: CGRect
    ) -> Bool {
        let size = CGSize(
            width: metrics.compactWidth + IslandMetrics.panelPadding * 2,
            height: metrics.compactHeight + IslandMetrics.bottomPadding
        )
        return CGRect(
            x: frame.midX - size.width / 2,
            y: frame.minY,
            width: size.width,
            height: size.height
        ).contains(point)
    }

    static func expandedRects(
        metrics: IslandMetrics,
        in frame: CGRect,
        width: CGFloat? = nil
    ) -> [CGRect] {
        let shellWidth = width ?? metrics.expandedWidth
        return [
            CGRect(
                x: frame.midX - shellWidth / 2,
                y: frame.maxY - metrics.expandedHeight,
                width: shellWidth,
                height: metrics.expandedCardHeight
            )
        ]
    }

    static func covers(
        _ point: CGPoint,
        metrics: IslandMetrics,
        in frame: CGRect,
        width: CGFloat? = nil
    ) -> Bool {
        expandedRects(metrics: metrics, in: frame, width: width).contains { rect in
            DropdownGeometry.contains(
                point, in: rect,
                topRadius: IslandMetrics.expandedCornerRadius,
                bottomRadius: IslandMetrics.expandedCornerRadius
            )
        }
    }

    static func wouldRecover(
        _ targets: [CGPoint],
        metrics: IslandMetrics,
        in frame: CGRect,
        width: CGFloat? = nil
    ) -> Bool {
        targets.contains { covers($0, metrics: metrics, in: frame, width: width) }
    }
}
