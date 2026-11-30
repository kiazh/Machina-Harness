import Foundation

/// Pure, deterministic frame generator for the wide monochrome dither wave.
/// It is shared by the SwiftUI canvas and the native check so an animated
/// frame can be verified without a loginwindow screenshot.
enum MakiWaveField {
    static let ramp: [Character] = [" ", ".", ":", "-", "=", "+", "*", "#", "%", "@"]

    static func density(
        u: Double, row: Int, rows: Int, time: Double, base: Double
    ) -> Double {
        let envelope = pow(sin(.pi * min(1, max(0, u))), 0.7)
        let phase = time * 0.34
        let breathe = 1 + 0.07 * sin(time * 0.62)
        let carrier = sin(u * 16 - phase) * 0.72 + sin(u * 27 + phase * 0.55) * 0.28
        let centre = carrier * base * envelope * breathe
        let rowY = (Double(row) + 0.5) / Double(rows) * 2 - 1
        let spread = 0.30 + base * envelope * 0.25
        let distance = (rowY - centre) / spread
        let dither = 0.10 * sin(u * 61 + phase * 1.3 + Double(row) * 1.7)
        return max(0, min(1, exp(-distance * distance) * envelope + dither))
    }

    static func symbolIndex(density value: Double) -> Int {
        Int(round(min(1, max(0, value)) * Double(ramp.count - 1)))
    }

    static func frame(time: Double, base: Double, columns: Int = 72, rows: Int = 6) -> String {
        var lines: [String] = []
        for row in 0..<rows {
            var line = ""
            for column in 0..<columns {
                let u = Double(column) / Double(max(1, columns - 1))
                let value = density(u: u, row: row, rows: rows, time: time, base: base)
                let index = symbolIndex(density: value)
                line.append(index > 0 && index < ramp.count ? ramp[index] : " ")
            }
            lines.append(line)
        }
        return lines.joined(separator: "\n")
    }
}
