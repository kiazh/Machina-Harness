import AppKit
import SwiftUI

enum IslandMotion {
    static let fast: Animation = .timingCurve(0.2, 0.78, 0.25, 1, duration: 0.14)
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
    var expandedWidth: CGFloat = 520
    var deepWidth: CGFloat = 650
    var expandedHeight: CGFloat = 760
    var screenWidth: CGFloat = 1710
    var screenHeight: CGFloat = 1112

    static let panelPadding: CGFloat = 40
    static let bottomPadding: CGFloat = 40
    static let alertHeight: CGFloat = 58
    static let minAlertWidth: CGFloat = 460
    static let bannerGap: CGFloat = 8

    var compactSize: CGSize { CGSize(width: compactWidth, height: compactHeight) }
    var expandedSize: CGSize { CGSize(width: expandedWidth, height: expandedHeight) }
    var deepSize: CGSize { CGSize(width: deepWidth, height: expandedHeight) }
    var alertSize: CGSize {
        CGSize(width: max(Self.minAlertWidth, notchWidth + 260), height: notchHeight + Self.alertHeight)
    }

    var compactTop: CGFloat { 0 }
    var expandedTop: CGFloat { hasNotch ? max(0, notchHeight) : 0 }
    /// The notch cap and the shoulder below it are one continuous shell. The
    /// hit region must include both or the top strip keeps a stale hover state.
    /// A broad, visible shoulder is what makes the sheet belong to the screen.
    /// A 24 pt flare over a 1710 pt span reads as a square step at the edges.
    var expandedShoulder: CGFloat { hasNotch ? 64 : 12 }

    var panelHeight: CGFloat {
        expandedTop + expandedShoulder + expandedHeight + Self.bottomPadding
    }

    var panelSize: CGSize { CGSize(width: screenWidth, height: panelHeight) }

    func windowFrame(in screen: NSScreen) -> NSRect {
        let area = screen.frame
        let size = panelSize
        return NSRect(
            x: area.minX,
            y: area.maxY - size.height,
            width: area.width,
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
        metrics.screenWidth = frame.width
        metrics.screenHeight = frame.height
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
            // Include the camera-cap strip and shoulder. Before this fix the
            // hit rect started below `expandedTop`, so the visible seam and
            // camera cap were outside the island's hover/collapse region.
            let height = expandedTop + expandedShoulder + expandedHeight
            let size = CGSize(width: width ?? screen.frame.width, height: height)
            return NSRect(
                x: screen.frame.minX,
                y: screen.frame.maxY - size.height,
                width: size.width,
                height: size.height
            )
        }
        if glance {
            let size = CGSize(
                width: min(glanceWidth, screen.frame.width - 24),
                height: expandedTop + glanceHeight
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

/// Shared analytic geometry for the expanded top sheet. SwiftUI draws it and
/// AppKit hit-tests the same path, so the transparent flare outside the curve
/// stays click-through instead of being swallowed by a bounding rectangle.
struct ExpandedShellGeometry {
    var topWidth: CGFloat
    var topHeight: CGFloat
    var shoulderHeight: CGFloat
    var bottomRadius: CGFloat = 24
    var hasNotch: Bool = true

    struct Measures {
        let leftTop: CGFloat
        let rightTop: CGFloat
        let straightY: CGFloat
        let fullY: CGFloat
        let radius: CGFloat
    }

    func measures(in rect: CGRect) -> Measures {
        let narrow = min(max(1, topWidth), rect.width)
        let inset = (rect.width - narrow) / 2
        let straight = hasNotch ? min(max(0, topHeight), rect.height * 0.4) : 0
        let radius = min(bottomRadius, rect.width / 2, rect.height / 2)
        let availableShoulder = max(6, rect.height - straight - radius - 1)
        let shoulder = min(max(6, shoulderHeight), availableShoulder)
        return Measures(
            leftTop: rect.minX + inset,
            rightTop: rect.maxX - inset,
            straightY: rect.minY + straight,
            fullY: rect.minY + straight + shoulder,
            radius: radius
        )
    }

    /// The rect is in AppKit coordinates; `point` must use the same space.
    func contains(_ point: CGPoint, in rect: CGRect) -> Bool {
        guard rect.contains(point) else { return false }
        // Work in the shape's own top-left space, matching SwiftUI's path.
        let y = rect.maxY - point.y
        let narrow = min(max(1, topWidth), rect.width)
        let inset = (rect.width - narrow) / 2
        let leftTop = rect.minX + inset
        let rightTop = rect.maxX - inset
        let straight = hasNotch ? min(max(0, topHeight), rect.height * 0.4) : 0
        let radius = min(bottomRadius, rect.width / 2, rect.height / 2)
        let availableShoulder = max(6, rect.height - straight - radius - 1)
        let flare = min(max(6, shoulderHeight), availableShoulder)
        let full = straight + flare
        let rightRun = rect.maxX - rightTop
        let leftRun = leftTop - rect.minX

        var left = rect.minX
        var right = rect.maxX
        if y <= straight {
            left = leftTop
            right = rightTop
        } else if y < full {
            left = Self.cubicX(
                y: y, fromX: leftTop, fromY: straight,
                c1x: leftTop - leftRun * 0.55, c1y: straight,
                c2x: rect.minX, c2y: straight + flare * 0.55,
                toX: rect.minX, toY: full
            )
            right = Self.cubicX(
                y: y, fromX: rightTop, fromY: straight,
                c1x: rightTop + rightRun * 0.55, c1y: straight,
                c2x: rect.maxX, c2y: straight + flare * 0.55,
                toX: rect.maxX, toY: full
            )
        }

        // The bottom corners are rounded, not square; keep their wedges open.
        let cornerStart = rect.height - radius
        if y > cornerStart {
            let reach = sqrt(max(0, radius * radius - (y - cornerStart) * (y - cornerStart)))
            left = max(left, rect.minX + radius - reach)
            right = min(right, rect.maxX - radius + reach)
        }
        return point.x >= left && point.x <= right
    }

    private static func cubic(
        _ a: CGFloat, _ b: CGFloat, _ c: CGFloat, _ d: CGFloat, _ t: CGFloat
    ) -> CGFloat {
        let u = 1 - t
        return u * u * u * a + 3 * u * u * t * b + 3 * u * t * t * c + t * t * t * d
    }

    private static func cubicX(
        y: CGFloat,
        fromX: CGFloat, fromY: CGFloat,
        c1x: CGFloat, c1y: CGFloat,
        c2x: CGFloat, c2y: CGFloat,
        toX: CGFloat, toY: CGFloat
    ) -> CGFloat {
        var low: CGFloat = 0
        var high: CGFloat = 1
        for _ in 0..<28 {
            let mid = (low + high) / 2
            if cubic(fromY, c1y, c2y, toY, mid) < y { low = mid } else { high = mid }
        }
        return cubic(fromX, c1x, c2x, toX, (low + high) / 2)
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
        return CGRect(
            x: frame.minX,
            y: frame.minY,
            width: frame.width,
            height: metrics.panelSize.height
        )
    }

    /// Expanded shell rects in Quartz top-left coordinates. The cap sits at the
    /// top of the display, followed by the shoulder and the full-width body.
    static func expandedDesktopRects(
        metrics: IslandMetrics,
        in frame: CGRect,
        width: CGFloat? = nil
    ) -> [CGRect] {
        let shellWidth = width ?? frame.width
        var rects: [CGRect] = []
        if metrics.expandedTop > 0 {
            rects.append(
                CGRect(
                    x: frame.midX - metrics.cameraWidth / 2,
                    y: frame.minY,
                    width: metrics.cameraWidth,
                    height: metrics.expandedTop
                )
            )
        }
        rects.append(
            CGRect(
                x: frame.minX,
                y: frame.minY + metrics.expandedTop,
                width: shellWidth,
                height: metrics.expandedShoulder + metrics.expandedHeight
            )
        )
        return rects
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
        let shellWidth = width ?? frame.width
        var rects: [CGRect] = []
        if metrics.expandedTop > 0 {
            rects.append(
                CGRect(
                    x: frame.midX - metrics.cameraWidth / 2,
                    y: frame.maxY - metrics.expandedTop,
                    width: metrics.cameraWidth,
                    height: metrics.expandedTop
                )
            )
        }
        let bodyHeight = metrics.expandedShoulder + metrics.expandedHeight
        rects.append(
            CGRect(
                x: frame.minX,
                y: frame.maxY - metrics.expandedTop - bodyHeight,
                width: shellWidth,
                height: bodyHeight
            )
        )
        return rects
    }

    static func covers(
        _ point: CGPoint,
        metrics: IslandMetrics,
        in frame: CGRect,
        width: CGFloat? = nil
    ) -> Bool {
        expandedRects(metrics: metrics, in: frame, width: width).contains { $0.contains(point) }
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
