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
    var wingWidth: CGFloat = 40
    var compactWidth: CGFloat = 264
    var compactHeight: CGFloat = 32
    var glanceWidth: CGFloat = 354
    var glanceHeight: CGFloat = 200
    var expandedWidth: CGFloat = 520
    var deepWidth: CGFloat = 650
    var expandedHeight: CGFloat = 760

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

    var panelSize: CGSize {
        CGSize(
            width: max(deepWidth, max(glanceWidth, alertSize.width)) + Self.panelPadding * 2,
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
                metrics.notchWidth = max(140, min(frame.width * 0.42, frame.width - left.width - right.width))
            } else {
                metrics.notchWidth = min(220, max(150, frame.width * 0.13))
            }
            metrics.cameraWidth = metrics.notchWidth
            metrics.wingWidth = 40
            metrics.compactWidth = metrics.cameraWidth + metrics.wingWidth * 2
            metrics.compactHeight = metrics.notchHeight
        } else {
            metrics.hasNotch = false
            metrics.notchWidth = 184
            metrics.cameraWidth = 184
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
            let size = CGSize(width: width ?? expandedWidth, height: expandedHeight)
            return NSRect(
                x: screen.frame.midX - size.width / 2,
                y: screen.frame.maxY - expandedTop - size.height,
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

    /// The legacy banner overlay is not part of this surface.
    func bannerRect(in screen: NSScreen) -> NSRect { .null }
}
