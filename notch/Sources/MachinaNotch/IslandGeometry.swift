import AppKit
import SwiftUI

enum IslandMotion {
    static let morph = Animation.spring(response: 0.42, dampingFraction: 0.84)
    static let page = Animation.easeOut(duration: 0.18)
}

/// Hardware-notch measurements and the window/content rectangles used by the
/// panel. The shell sits below the camera housing, matching the final Maki
/// layout: a 320pt mini shell, a 520pt normal surface, and 650pt deep pages.
struct IslandMetrics: Equatable {
    var hasNotch = false
    var notchWidth: CGFloat = 0
    var notchHeight: CGFloat = 32
    /// The mini shell hangs below the notch so its face and state stay visible.
    var compactWidth: CGFloat = 320
    var compactHeight: CGFloat = 46
    var expandedWidth: CGFloat = 520
    var deepWidth: CGFloat = 650
    var expandedHeight: CGFloat = 760

    /// Transparent breathing room in the window for the shell's shadow.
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

    /// The mini shell sits flush with the top edge so the wings sit beside the
    /// camera housing. The expanded shell starts below the housing instead.
    var compactTop: CGFloat { 0 }
    var expandedTop: CGFloat { hasNotch ? max(0, notchHeight) : 0 }

    /// One fixed window canvas. Only the shell inside changes width or state.
    var panelSize: CGSize {
        CGSize(
            width: max(deepWidth, alertSize.width) + Self.panelPadding * 2,
            height: expandedTop + expandedHeight + Self.bottomPadding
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

    static func read(from screen: NSScreen) -> IslandMetrics {
        var metrics = IslandMetrics()
        let frame = screen.frame
        let safeTop = screen.safeAreaInsets.top

        if safeTop > 0 {
            metrics.hasNotch = true
            metrics.notchHeight = max(30, safeTop)
            if let left = screen.auxiliaryTopLeftArea,
               let right = screen.auxiliaryTopRightArea {
                metrics.notchWidth = max(120, frame.width - left.width - right.width)
            } else {
                metrics.notchWidth = min(220, max(150, frame.width * 0.13))
            }
        } else {
            metrics.hasNotch = false
            metrics.notchWidth = 0
            metrics.notchHeight = 32
        }
        // Keep the whole shell on shorter displays while preserving the
        // reference layout on a normal laptop screen.
        metrics.expandedHeight = min(760, max(560, frame.height - metrics.expandedTop - 70))
        return metrics
    }

    func islandRect(in screen: NSScreen, expanded: Bool, width: CGFloat? = nil) -> NSRect {
        let size = expanded
            ? CGSize(width: width ?? expandedWidth, height: expandedHeight)
            : compactSize
        return NSRect(
            x: screen.frame.midX - size.width / 2,
            y: screen.frame.maxY - (expanded ? expandedTop : compactTop) - size.height,
            width: size.width,
            height: size.height
        )
    }

    /// The alert banner is not part of the final surface. Kept as a null rect
    /// so controller hit-testing never reserves invisible clickable space.
    func bannerRect(in screen: NSScreen) -> NSRect {
        .null
    }
}
