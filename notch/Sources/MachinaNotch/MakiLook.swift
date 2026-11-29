import AppKit
import SwiftUI

// MARK: - Final Maki surface tokens (from maki_complete.html)

enum MakiPalette {
    static let black = Color(hex: 0x080808)
    static let surface = Color(hex: 0x151515)
    static let line = Color(hex: 0x303030)
    static let text = Color(hex: 0xF1F1EF)
    static let muted = Color(hex: 0xAAAAAA)
    static let dim = Color(hex: 0x929292)
    static let tertiary = Color(hex: 0x6F6F6F)
    static let accent = Color(hex: 0xE6E6E4)
    static let raised = Color(hex: 0x101010)
    static let field = Color(hex: 0x181818)

    // Maki's one living colour, used sparingly against the reference grays.
    static let sage = Color(hex: 0xAEB9AB)
    static let sageBright = Color(hex: 0xD4DDD0)
    static let sageDim = Color(hex: 0x6F7A6E)
}

extension Color {
    init(hex: UInt32) {
        self.init(
            red: Double((hex >> 16) & 0xFF) / 255,
            green: Double((hex >> 8) & 0xFF) / 255,
            blue: Double(hex & 0xFF) / 255
        )
    }
}

/// Warm annotation accent used only by the desktop companion's callout.
let amber = Color(hex: 0xF5B53F)

/// A tiny, consistent motion language. Springs for things that move, quick
/// springs for direct manipulation, and a softer curve for content changes.
enum MakiMotion {
    static let spring = Animation.spring(response: 0.38, dampingFraction: 0.74)
    static let quick = Animation.spring(response: 0.22, dampingFraction: 0.66)
    static let pop = Animation.spring(response: 0.30, dampingFraction: 0.52)
    static let page = Animation.spring(response: 0.44, dampingFraction: 0.86)
    static let soft = Animation.easeOut(duration: 0.18)

    /// Button styles cannot read the SwiftUI environment, so they use the same
    /// two settings the rest of the surface observes.
    static var reduced: Bool {
        NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
            || UserDefaults.standard.bool(forKey: "maki.reduceMotion")
    }
}

enum MakiPage: String, Hashable {
    case home
    case chat
    case world
    case work
    case task
    case live
    case project
    case interests
    case journal
    case memories
    case settings
    case approval
    case inspector
    case projects
    case collections
    case collectionDetail
    case workspace
    case artifact
    case permissions
    case memoryDetail
    case interestDetail
    case journalDetail
    case selfDetail

    var deep: Bool { self != .home && self != .chat }
}

// MARK: - Real state -> expression

enum MakiMood: String {
    case offline
    case resting
    case idle
    case listening
    case working
    case waiting
    case sharing
    case happy

    var mascot: MascotState {
        switch self {
        case .offline, .resting: return .sleeping
        case .idle: return .idle
        case .listening: return .listening
        case .working: return .thinking
        case .waiting: return .waiting
        case .sharing, .happy: return .happy
        }
    }

    var eyeHeight: CGFloat {
        switch self {
        case .offline, .resting: return 0.035
        case .working: return 0.14
        case .sharing, .listening, .happy: return 0.23
        case .waiting, .idle: return 0.19
        }
    }
}

extension NotchModel {
    var makiMood: MakiMood {
        if connection != "live" { return .offline }
        if petting { return .happy }
        if listening { return .listening }
        if !approvals.isEmpty || status?.questions?.isEmpty == false { return .waiting }
        if busy || commitmentRunning { return .working }
        if hasInitiativeToShare { return .sharing }
        if status?.life?.state == "working" { return .working }
        if status?.profile.paused == true { return .resting }
        if status?.life?.state == "resting" { return .resting }
        return .idle
    }

    var activeWorkCount: Int {
        goals.filter { $0.status == "active" || $0.status == "paused" }.count
    }

    var currentWorkTitle: String? {
        if let goal = currentGoal?.title, !goal.isEmpty { return goal }
        if let batch = activeBatch?.goal, !batch.isEmpty { return batch }
        if let worker = (status?.workers ?? []).first(where: {
            ["running", "queued", "pending", "waiting_approval"].contains($0.status)
        }) {
            return worker.task.split(separator: "\n").first.map(String.init)
        }
        return nil
    }

    nonisolated static func sentence(_ value: String) -> String {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let first = trimmed.first else { return value }
        let rest = trimmed.dropFirst()
        let capitalised = first.uppercased() + rest
        return capitalised.hasSuffix(".") || capitalised.hasSuffix("!")
            || capitalised.hasSuffix("?") ? capitalised : capitalised + "."
    }
}

// MARK: - Shell shapes

struct MakiShellShape: Shape {
    var topRadius: CGFloat = 0
    var bottomRadius: CGFloat = 26

    func path(in rect: CGRect) -> Path {
        UnevenRoundedRectangle(
            topLeadingRadius: topRadius,
            bottomLeadingRadius: bottomRadius,
            bottomTrailingRadius: bottomRadius,
            topTrailingRadius: topRadius,
            style: .continuous
        ).path(in: rect)
    }
}

struct MakiCompactShape: Shape {
    func path(in rect: CGRect) -> Path {
        UnevenRoundedRectangle(
            topLeadingRadius: 0,
            bottomLeadingRadius: min(19, rect.height / 2),
            bottomTrailingRadius: min(19, rect.height / 2),
            topTrailingRadius: 0,
            style: .continuous
        ).path(in: rect)
    }
}

// MARK: - Face canvas

/// The same face the final HTML draws: a plain white disc and two black
/// capsule eyes. The pointer, breath, blink, tilt and mood-specific squish are
/// all real drawing state; nothing is a looping video or a fake status light.
struct MakiFace: View {
    var mood: MakiMood
    var size: CGFloat = 80
    var calm = false
    var gazeAnchor: CGPoint? = nil
    /// The collapsed shell uses a static face with an occasional blink so the
    /// always-visible mini window does not redraw the whole panel every frame.
    var lowPower = false

    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @AppStorage("maki.reduceMotion") private var reducePreference = false
    @State private var blinked = false

    private var reduced: Bool { calm || systemReduce || reducePreference }

    /// Low-power faces animate only for short, expressive moods. A pending
    /// approval can sit for hours; its compact face should not redraw the panel
    /// at 16 fps the whole time.
    private var animateInLowPower: Bool {
        mood == .happy || mood == .listening
    }

    private var frameRate: Double {
        switch mood {
        case .idle, .resting, .offline: return 6
        default: return 16
        }
    }

    var body: some View {
        Group {
            if lowPower && !animateInLowPower {
                Canvas { context, canvas in
                    draw(context: context, size: canvas, time: 0, forcedBlink: blinked)
                }
                .task {
                    while !Task.isCancelled {
                        try? await Task.sleep(for: .seconds(5.4))
                        guard !reduced else { continue }
                        blinked = true
                        try? await Task.sleep(for: .milliseconds(160))
                        blinked = false
                    }
                }
            } else {
                TimelineView(.animation(minimumInterval: 1 / frameRate, paused: reduced)) { timeline in
                    Canvas { context, canvas in
                        draw(
                            context: context,
                            size: canvas,
                            time: reduced ? 0 : timeline.date.timeIntervalSinceReferenceDate
                        )
                    }
                }
            }
        }
        .frame(width: size, height: size)
        .accessibilityLabel(accessibilityLabel)
    }

    private func draw(context: GraphicsContext, size: CGSize, time: Double, forcedBlink: Bool = false) {
        var context = context
        let radius = min(size.width, size.height) * 0.48
        let centre = CGPoint(x: size.width / 2, y: size.height / 2)
        let asleep = mood == .offline || mood == .resting
        let breath = reduced ? 0 : sin(time * (asleep ? 0.9 : 1.7))
        let bounce: CGFloat
        switch mood {
        case .sharing:
            bounce = reduced ? 0 : abs(sin(time * 5.2)) * size.height * 0.055
        case .happy:
            bounce = reduced ? 0 : abs(sin(time * 4.4)) * size.height * 0.07
        case .listening:
            bounce = reduced ? 0 : max(0, sin(time * 3.2)) * size.height * 0.012
        case .waiting:
            bounce = reduced ? 0 : sin(time * 2.1) * size.height * 0.006
        default:
            bounce = 0
        }

        let pointer = pointerOffset(size: size)
        let wanderX = reduced ? 0 : sin(time * 0.53) * 0.018
        let wanderY = reduced ? 0 : cos(time * 0.41) * 0.012
        let gazeX = CGFloat(max(-1, min(1, pointer.x + wanderX))) * size.width * 0.055
        let gazeY = CGFloat(max(-1, min(1, pointer.y + wanderY))) * size.height * 0.030
        let tilt = reduced ? 0 : Double(gazeX / max(1, size.width)) * 16 + sin(time * 0.7) * 0.7
        let squish = mood == .happy ? bounce / max(1, size.height) * 0.8 : breath * 0.006

        context.translateBy(x: centre.x, y: centre.y + bounce)
        context.rotate(by: .degrees(tilt))
        context.scaleBy(x: 1 + squish, y: 1 - squish)

        // Small ear-like nubs behind the pebble. They perk for listening and
        // flop with the happy bounce rather than looking like a fixed icon.
        if mood == .listening || mood == .happy || mood == .idle || mood == .sharing {
            let perk: CGFloat = mood == .listening ? 1.12 : mood == .happy ? 1.18 : 1
            let earRadius = radius * 0.14
            for side in [-1.0, 1.0] {
                let ear = CGRect(
                    x: CGFloat(side) * radius * 0.58 - earRadius,
                    y: -radius * 0.83 - earRadius - (perk - 1) * radius,
                    width: earRadius * 2,
                    height: earRadius * 2
                )
                context.fill(
                    Path(ellipseIn: ear),
                    with: .color(MakiPalette.text.opacity(mood == .offline ? 0.5 : 1))
                )
            }
        }

        let body = CGRect(x: -radius, y: -radius, width: radius * 2, height: radius * 2)
        context.fill(
            Path(ellipseIn: body),
            with: .color(MakiPalette.text.opacity(mood == .offline ? 0.55 : 1))
        )

        let blink = forcedBlink || (!reduced && (time.truncatingRemainder(dividingBy: 6.71) > 6.42
            || time.truncatingRemainder(dividingBy: 11.37) > 11.08))
        var eyeHeight = (blink ? 0.025 : mood.eyeHeight) * size.height
        switch mood {
        case .waiting: eyeHeight *= 1.08
        case .working: eyeHeight *= 0.94
        case .listening: eyeHeight *= 1.05
        case .happy: eyeHeight *= 0.82
        default: break
        }
        let eyeWidth = size.width * 0.078
        let gap = size.width * 0.133
        let eyeY = size.height * 0.012 + gazeY

        for side in [-1.0, 1.0] {
            let x = CGFloat(side) * gap + gazeX
            let rect = CGRect(
                x: x - eyeWidth / 2,
                y: eyeY - eyeHeight / 2,
                width: eyeWidth,
                height: max(1, eyeHeight)
            )
            context.fill(
                Path(roundedRect: rect, cornerRadius: eyeWidth / 2, style: .continuous),
                with: .color(Color(hex: 0x101010).opacity(mood == .offline ? 0.45 : 1))
            )
        }
    }

    /// -1...1 in each axis. The anchor is configurable so the notch face looks
    /// down at the pointer instead of treating the screen centre as its face.
    private func pointerOffset(size: CGSize) -> (x: CGFloat, y: CGFloat) {
        guard !reduced, !calm else { return (0, 0) }
        let screen = NSScreen.main?.frame ?? .zero
        guard screen.width > 0, screen.height > 0 else { return (0, 0) }
        let mouse = NSEvent.mouseLocation
        let anchor = gazeAnchor ?? CGPoint(x: screen.midX, y: screen.midY)
        return (
            max(-1, min(1, (mouse.x - anchor.x) / (screen.width * 0.5))),
            max(-1, min(1, (mouse.y - anchor.y) / (screen.height * 0.5)))
        )
    }

    private var accessibilityLabel: String {
        switch mood {
        case .offline: return "Maki is offline"
        case .resting: return "Maki is resting"
        case .idle: return "Maki"
        case .listening: return "Maki is listening"
        case .working: return "Maki is working"
        case .waiting: return "Maki is waiting for you"
        case .sharing: return "Maki has something to share"
        case .happy: return "Maki is delighted"
        }
    }
}

// MARK: - Dither waveform

struct MakiWaveform: View {
    var mood: MakiMood
    var height: CGFloat = 48
    var level: Double = 0
    var calm = false
    var lowPower = false

    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @AppStorage("maki.reduceMotion") private var reducePreference = false

    private var reduced: Bool { calm || systemReduce || reducePreference }

    private var animateInLowPower: Bool {
        mood == .happy || mood == .listening
    }

    private var frameRate: Double {
        switch mood {
        case .offline, .resting, .idle: return 6
        default: return 16
        }
    }

    var body: some View {
        Group {
            if lowPower && !animateInLowPower {
                Canvas { context, size in draw(context: context, size: size, time: 0) }
            } else {
                TimelineView(.animation(minimumInterval: 1 / frameRate, paused: reduced)) { timeline in
                    Canvas { context, size in
                        draw(
                            context: context,
                            size: size,
                            time: reduced ? 0 : timeline.date.timeIntervalSinceReferenceDate
                        )
                    }
                }
            }
        }
        .frame(height: height)
        .accessibilityLabel("Maki signal")
    }

    private func draw(context: GraphicsContext, size: CGSize, time: Double) {
        let amp: CGFloat
        switch mood {
        case .offline: amp = 0
        case .resting: amp = 0.025
        case .idle: amp = 0.16
        case .working: amp = 0.21
        case .sharing: amp = 0.25
        case .happy: amp = 0.29
        case .listening: amp = 0.28 + CGFloat(min(1, max(0, level))) * 0.08
        case .waiting: amp = 0.10
        }
        let speed: Double
        switch mood {
        case .resting: speed = 0.19
        case .working: speed = 1.5
        case .happy: speed = 1.9
        default: speed = 0.8
        }
        let phase = time * speed
        let step: CGFloat = size.width < 100 ? 2.7 : 3.3

        var path = Path()
        var x: CGFloat = 2
        while x < size.width {
            let u = Double(x / size.width)
            let envelope = 0.13 + 0.87 * pow(sin(.pi * u), 0.7)
            let centre = size.height / 2 + size.height * amp * CGFloat(envelope)
                * CGFloat(sin(u * 13 - phase) + 0.4 * cos(u * 24 + phase * 0.7))

            var y: CGFloat = 2
            while y < size.height {
                let distance = (y - centre) / (size.height * 0.13)
                let a = envelope * exp(-(distance * distance))
                    * (0.68 + 0.25 * pow(sin(u * 19 - phase), 2))
                if a >= 0.035 {
                    let side = 0.65 + a * 1.25
                    path.addRect(CGRect(x: x, y: y, width: side, height: side))
                }
                y += step
            }
            x += step
        }
        let opacity = mood == .offline ? 0.24 : 0.82
        context.fill(path, with: .color(MakiPalette.sageBright.opacity(opacity)))
    }
}

// MARK: - Dot-matrix age

struct MakiDotAge: View {
    var days: Int?

    var body: some View {
        Canvas { context, size in
            let text = String(format: "%02d", max(0, days ?? 0))
            var x: CGFloat = 0
            let pitch = min(size.width / 12, size.height / 7)
            let radius = pitch * 0.31
            for character in text {
                let rows = Self.glyph(character)
                for row in 0..<7 {
                    for column in 0..<5 {
                        let dotX = (x + CGFloat(column)) * pitch + pitch * 0.8
                        let dotY = CGFloat(row) * pitch + pitch * 0.7
                        context.fill(
                            Path(ellipseIn: CGRect(
                                x: dotX - radius,
                                y: dotY - radius,
                                width: radius * 2,
                                height: radius * 2
                            )),
                            with: .color(rows[row][column] ? MakiPalette.text : MakiPalette.line)
                        )
                    }
                }
                x += 6
            }
        }
        .frame(width: 55, height: 32)
        .accessibilityLabel(days.map { "\($0) days old" } ?? "Age unavailable")
    }

    private static func glyph(_ character: Character) -> [[Bool]] {
        let patterns: [Character: [String]] = [
            "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
            "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
            "2": ["01110", "10001", "00001", "00010", "00100", "01000", "11111"],
            "3": ["11111", "00010", "00100", "00010", "00001", "10001", "01110"],
            "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
            "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
            "6": ["00110", "01000", "10000", "11110", "10001", "10001", "01110"],
            "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
            "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
            "9": ["01110", "10001", "10001", "01111", "00001", "00010", "01100"],
        ]
        let rows = patterns[character] ?? patterns["0"]!
        return rows.map { $0.map { $0 == "1" } }
    }
}

// MARK: - Procedural project art (decorative, never presented as data)

struct MakiLandscapeArt: View {
    var height: CGFloat = 123

    var body: some View {
        Canvas { context, size in
            context.fill(Path(CGRect(origin: .zero, size: size)), with: .color(MakiPalette.raised))
            let characterSize: CGFloat = 8.7
            let columnWidth = characterSize * 0.61
            let rowHeight = characterSize * 1.23
            let columns = max(1, Int(size.width / columnWidth))
            let rows = max(1, Int(size.height / rowHeight))
            let chars = Array(" .,:;+=*#%@")
            for row in 0..<rows {
                for column in 0..<columns {
                    let u = Double(column) / Double(columns)
                    let v = Double(row) / Double(rows)
                    let horizon = 0.45 + 0.12 * sin(u * 9) + 0.065 * cos(u * 20)
                    let ridge = 0.72 + 0.10 * sin(u * 12 - 1) + 0.04 * cos(u * 28)
                    let noise = abs(sin(Double(column) * 17.87 + Double(row) * 3.17)
                        * cos(Double(row) * 7.19 + Double(column) * 1.47))
                    let value = v > horizon
                        ? (v > ridge ? 0.45 : 0.21) + 0.33 * noise + 0.13 * sin(u * 40 + v * 22)
                        : (noise > 0.985 ? 0.33 : 0)
                    let index = max(0, min(chars.count - 1, Int(value * Double(chars.count))))
                    let character = chars[index]
                    guard character != " " else { continue }
                    let text = Text(String(character))
                        .font(.system(size: characterSize, design: .monospaced))
                        .foregroundColor(MakiPalette.text.opacity(0.28 + 0.58 * v))
                    context.draw(text, at: CGPoint(
                        x: Double(column) * Double(columnWidth) + Double(columnWidth) / 2,
                        y: Double(row) * Double(rowHeight) + Double(rowHeight) / 2
                    ))
                }
            }
        }
        .frame(height: height)
        .clipped()
        .makiReveal(delay: 0.04)
    }
}

// MARK: - Small building blocks

struct MakiIcon: View {
    let name: String
    var size: CGFloat = 17

    var body: some View {
        Image(systemName: name)
            .font(.system(size: size, weight: .regular))
            .frame(width: size + 5, height: size + 5)
    }
}

struct MakiDot: View {
    var live: Bool = true
    var size: CGFloat = 7
    /// Ambient dots stay still; only active states pay for the pulse.
    var pulse = false

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @AppStorage("maki.reduceMotion") private var reducePreference = false

    private var reduced: Bool { reduceMotion || reducePreference }

    var body: some View {
        ZStack {
            if live && pulse && !reduced {
                TimelineView(.animation(minimumInterval: 1 / 8)) { timeline in
                    let phase = timeline.date.timeIntervalSinceReferenceDate
                        .truncatingRemainder(dividingBy: 2.4) / 2.4
                    Circle()
                        .stroke(MakiPalette.accent.opacity(0.30 * (1 - phase)), lineWidth: 0.8)
                        .frame(width: size, height: size)
                        .scaleEffect(1 + phase * 1.35)
                }
            }
            Circle()
                .fill(live ? MakiPalette.accent : Color(hex: 0x777777))
                .frame(width: size, height: size)
                .shadow(color: live ? MakiPalette.accent.opacity(0.35) : .clear, radius: 4)
        }
        .frame(width: size, height: size)
    }
}

struct MakiBadge: View {
    let text: String
    var warn = false

    var body: some View {
        Text(text)
            .font(.system(size: 11))
            .foregroundStyle(warn ? Color(hex: 0xF0C9A4) : Color(hex: 0xCCCCCC))
            .padding(.horizontal, 8)
            .frame(height: 22)
            .background(
                Capsule().fill(Color.clear)
            )
            .overlay(
                Capsule().stroke(warn ? Color(hex: 0x775C46) : Color(hex: 0x444444), lineWidth: 1)
            )
            .fixedSize()
            .transition(.scale(scale: 0.88).combined(with: .opacity))
            .animation(MakiMotion.reduced ? nil : MakiMotion.quick, value: text)
    }
}

struct MakiSectionLabel: View {
    let text: String
    var trailing: String? = nil

    var body: some View {
        HStack(spacing: 8) {
            Text(text)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(Color(hex: 0xB0B0B0))
            Spacer(minLength: 4)
            if let trailing {
                Text(trailing)
                    .font(.system(size: 12))
                    .foregroundStyle(MakiPalette.muted)
            }
        }
    }
}

struct MakiDivider: View {
    var body: some View {
        Rectangle()
            .fill(MakiPalette.line)
            .frame(height: 1)
            .padding(.vertical, 15)
    }
}

struct MakiCard<Content: View>: View {
    @ViewBuilder var content: Content

    var body: some View {
        content
            .padding(13)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(MakiPalette.raised)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .stroke(MakiPalette.line, lineWidth: 1)
            )
            .makiReveal(delay: 0.02)
    }
}

struct MakiPageTitle: View {
    let title: String
    var detail: String? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(title)
                .font(.system(size: 22, weight: .semibold))
                .tracking(-0.6)
                .foregroundStyle(MakiPalette.text)
            if let detail, !detail.isEmpty {
                Text(detail)
                    .font(.system(size: 13))
                    .foregroundStyle(Color(hex: 0xBDBDBD))
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.top, 1)
        .padding(.bottom, 9)
        .makiReveal()
    }
}

struct MakiBackButton: View {
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 7) {
                MakiIcon(name: "chevron.left", size: 15)
                Text("Back")
            }
            .font(.system(size: 13))
            .foregroundStyle(Color(hex: 0xBDBDBD))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .padding(.bottom, 10)
    }
}

struct MakiProgress: View {
    var value: Double? // nil means "in progress, no percentage available"
    var height: CGFloat = 4

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @AppStorage("maki.reduceMotion") private var reducePreference = false

    private var reduced: Bool { reduceMotion || reducePreference }

    var body: some View {
        GeometryReader { geometry in
            if let value {
                ZStack(alignment: .leading) {
                    Capsule().fill(Color(hex: 0x333333))
                    Capsule()
                        .fill(MakiPalette.accent)
                        .frame(width: max(2, geometry.size.width * min(1, max(0, value))))
                        .animation(
                            reduced ? nil : .easeOut(duration: 0.5),
                            value: value
                        )
                }
            } else {
                ZStack(alignment: .leading) {
                    Capsule().fill(Color(hex: 0x333333))
                    TimelineView(.animation(minimumInterval: 1 / 20, paused: reduced)) { timeline in
                        let phase = timeline.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: 1.6) / 1.6
                        Capsule()
                            .fill(MakiPalette.accent.opacity(0.65))
                            .frame(width: geometry.size.width * 0.28)
                            .offset(x: geometry.size.width * CGFloat(phase) * 0.72)
                    }
                }
                .clipShape(Capsule())
            }
        }
        .frame(height: height)
    }
}

// MARK: - Motion primitives

/// AppKit tracking areas are stable inside the notch panel. SwiftUI `.onHover`
/// tears its tracking area down during the expand swap and has crashed this
/// process before, so every hover state goes through this small view instead.
struct MakiHoverTracker: NSViewRepresentable {
    let onChange: (Bool) -> Void

    func makeNSView(context: Context) -> TrackingView {
        TrackingView(onChange: onChange)
    }

    func updateNSView(_ view: TrackingView, context: Context) {
        view.onChange = onChange
    }

    final class TrackingView: NSView {
        var onChange: (Bool) -> Void
        private var tracking: NSTrackingArea?

        init(onChange: @escaping (Bool) -> Void) {
            self.onChange = onChange
            super.init(frame: .zero)
        }

        @available(*, unavailable)
        required init?(coder: NSCoder) { nil }

        override func updateTrackingAreas() {
            super.updateTrackingAreas()
            if let tracking { removeTrackingArea(tracking) }
            let area = NSTrackingArea(
                rect: .zero,
                options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                owner: self,
                userInfo: nil
            )
            addTrackingArea(area)
            tracking = area
        }

        override func mouseEntered(with event: NSEvent) { fire(true) }
        override func mouseExited(with event: NSEvent) { fire(false) }

        private func fire(_ value: Bool) {
            DispatchQueue.main.async { [weak self] in
                self?.onChange(value)
            }
        }

        override func hitTest(_ point: NSPoint) -> NSView? { nil }
        override var acceptsFirstResponder: Bool { false }
    }
}

/// Gives a child a boolean hover state without SwiftUI's `.onHover`.
struct MakiHover<Content: View>: View {
    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @AppStorage("maki.reduceMotion") private var reducePreference = false
    @State private var hovering = false

    private let content: (Bool) -> Content

    init(@ViewBuilder content: @escaping (Bool) -> Content) {
        self.content = content
    }

    private var reduced: Bool { systemReduce || reducePreference }

    var body: some View {
        content(hovering && !reduced)
            .overlay(
                MakiHoverTracker { value in
                    guard hovering != value else { return }
                    if reduced {
                        hovering = value
                    } else {
                        withAnimation(MakiMotion.quick) { hovering = value }
                    }
                }
                .allowsHitTesting(false)
            )
    }
}

/// Fade/slide content in with a spring. Used for cards, rows and page titles so
/// page changes do not end in a hard swap.
struct MakiReveal: ViewModifier {
    var delay: Double = 0

    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @AppStorage("maki.reduceMotion") private var reducePreference = false
    @State private var shown = false

    private var reduced: Bool { systemReduce || reducePreference }

    func body(content: Content) -> some View {
        content
            .opacity(shown ? 1 : 0)
            .offset(y: shown || reduced ? 0 : 7)
            .scaleEffect(shown || reduced ? 1 : 0.992)
            .onAppear {
                guard !shown else { return }
                if reduced {
                    shown = true
                } else {
                    withAnimation(MakiMotion.spring.delay(delay)) { shown = true }
                }
            }
    }
}

extension View {
    func makiReveal(delay: Double = 0) -> some View {
        modifier(MakiReveal(delay: delay))
    }
}

struct MakiPressButtonStyle: ButtonStyle {
    var scale: CGFloat = 0.94

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed && !MakiMotion.reduced ? scale : 1)
            .animation(MakiMotion.reduced ? nil : MakiMotion.quick, value: configuration.isPressed)
    }
}

// MARK: - Buttons

struct MakiButtonStyle: ButtonStyle {
    enum Kind { case secondary, primary, danger, flat }
    var kind: Kind = .secondary

    func makeBody(configuration: Configuration) -> some View {
        MakiHover { hovering in
            configuration.label
                .font(.system(size: 13, weight: kind == .primary ? .semibold : .regular))
                .foregroundStyle(foreground)
                .padding(.horizontal, kind == .flat ? 0 : 12)
                .padding(.vertical, kind == .flat ? 0 : 8)
                .background(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .fill(background(configuration.isPressed, hovering: hovering))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .stroke(hovering ? border.opacity(1) : border, lineWidth: kind == .flat ? 0 : 1)
                )
                .shadow(
                    color: hovering && kind == .primary ? MakiPalette.accent.opacity(0.18) : .clear,
                    radius: 7
                )
                .scaleEffect(
                    configuration.isPressed && !MakiMotion.reduced
                        ? 0.955
                        : hovering && !MakiMotion.reduced ? 1.018 : 1
                )
                .opacity(configuration.isPressed ? 0.78 : 1)
                .animation(MakiMotion.reduced ? nil : MakiMotion.quick, value: configuration.isPressed)
                .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: hovering)
        }
    }

    private func background(_ pressed: Bool, hovering: Bool) -> Color {
        switch kind {
        case .primary: return pressed ? .white : MakiPalette.accent
        case .danger, .secondary:
            return pressed ? Color(hex: 0x292929) : hovering ? Color(hex: 0x1E1E1E) : Color(hex: 0x191919)
        case .flat: return hovering ? Color.white.opacity(0.05) : .clear
        }
    }

    private var foreground: Color {
        switch kind {
        case .primary: return Color(hex: 0x151515)
        case .danger: return Color(hex: 0xF0BCB6)
        case .flat: return Color(hex: 0xBBBBBB)
        case .secondary: return MakiPalette.text
        }
    }

    private var border: Color {
        switch kind {
        case .primary: return MakiPalette.accent
        case .danger: return Color(hex: 0x795854)
        case .flat: return .clear
        case .secondary: return Color(hex: 0x4C4C4C)
        }
    }

}

struct MakiIconButtonStyle: ButtonStyle {
    var active = false

    func makeBody(configuration: Configuration) -> some View {
        MakiHover { hovering in
            configuration.label
                .font(.system(size: 16, weight: .regular))
                .foregroundStyle(
                    active ? MakiPalette.text : hovering ? .white : Color(hex: 0xBBBBBB)
                )
                .frame(width: 32, height: 32)
                .background(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .fill(
                            active
                                ? Color(hex: 0x1D1D1D)
                                : configuration.isPressed ? Color(hex: 0x222222)
                                    : hovering ? Color.white.opacity(0.05) : .clear
                        )
                )
                .scaleEffect(
                    configuration.isPressed && !MakiMotion.reduced
                        ? 0.88
                        : hovering && !MakiMotion.reduced ? 1.08 : 1
                )
                .shadow(
                    color: hovering ? Color.white.opacity(0.10) : .clear,
                    radius: 6
                )
                .animation(MakiMotion.reduced ? nil : MakiMotion.quick, value: configuration.isPressed)
                .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: hovering)
        }
    }
}

struct MakiChoiceButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        MakiHover { hovering in
            configuration.label
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(MakiPalette.text)
                .padding(.horizontal, 11)
                .padding(.vertical, 8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .fill(
                            Color.white.opacity(
                                configuration.isPressed ? 0.11 : hovering ? 0.075 : 0.045
                            )
                        )
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .stroke(
                            Color.white.opacity(hovering ? 0.14 : 0.07),
                            lineWidth: 1
                        )
                )
                .scaleEffect(configuration.isPressed && !MakiMotion.reduced ? 0.98 : 1)
                .animation(MakiMotion.reduced ? nil : MakiMotion.quick, value: configuration.isPressed)
                .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: hovering)
        }
    }
}

struct MakiEntry: View {
    let title: String
    let description: String
    var badge: String? = nil
    var badgeWarn = false
    var trailing: AnyView? = nil
    let action: () -> Void

    var body: some View {
        MakiHover { hovering in
            Button(action: action) {
                HStack(spacing: 12) {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(title)
                            .font(.system(size: 14, weight: .medium))
                            .foregroundStyle(hovering ? .white : Color(hex: 0xECECEC))
                            .multilineTextAlignment(.leading)
                        if !description.isEmpty {
                            Text(description)
                                .font(.system(size: 12))
                                .foregroundStyle(MakiPalette.muted)
                                .multilineTextAlignment(.leading)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    if let badge { MakiBadge(text: badge, warn: badgeWarn) }
                    if let trailing { trailing }
                    MakiIcon(name: "chevron.right", size: 15)
                        .foregroundStyle(hovering ? MakiPalette.text : MakiPalette.muted)
                        .offset(x: hovering ? 3 : 0)
                        .rotationEffect(.degrees(hovering ? -4 : 0))
                }
                .padding(.vertical, 13)
                .background(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .fill(hovering ? Color.white.opacity(0.035) : .clear)
                        .padding(.horizontal, -6)
                )
                .contentShape(Rectangle())
            }
            .buttonStyle(MakiPressButtonStyle(scale: 0.985))
            .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: hovering)
            .makiReveal(delay: 0.01)
        }
        .overlay(alignment: .bottom) {
            Rectangle().fill(Color(hex: 0x292929)).frame(height: 1)
        }
    }
}

struct MakiTile: View {
    let title: String
    let detail: String
    let icon: String
    let action: () -> Void

    var body: some View {
        MakiHover { hovering in
            Button(action: action) {
                VStack(alignment: .leading, spacing: 7) {
                    MakiIcon(name: icon, size: 20)
                        .foregroundStyle(hovering ? MakiPalette.text : Color(hex: 0xBCBCBC))
                        .rotationEffect(.degrees(hovering ? -6 : 0))
                        .offset(y: hovering ? -1 : 0)
                    Text(title)
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(MakiPalette.text)
                    Text(detail)
                        .font(.system(size: 12))
                        .foregroundStyle(MakiPalette.muted)
                        .lineLimit(2)
                    Spacer(minLength: 0)
                }
                .frame(maxWidth: .infinity, minHeight: 93, alignment: .topLeading)
                .padding(13)
                .background(
                    RoundedRectangle(cornerRadius: 11, style: .continuous)
                        .fill(hovering ? Color(hex: 0x161616) : MakiPalette.raised)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 11, style: .continuous)
                        .stroke(hovering ? Color(hex: 0x4A4A4A) : Color(hex: 0x333333), lineWidth: 1)
                )
                .scaleEffect(hovering && !MakiMotion.reduced ? 1.012 : 1)
                .offset(y: hovering && !MakiMotion.reduced ? -2 : 0)
                .contentShape(Rectangle())
            }
            .buttonStyle(MakiPressButtonStyle(scale: 0.975))
            .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: hovering)
            .makiReveal(delay: 0.015)
        }
    }
}

// MARK: - Dates

enum MakiDate {
    static func parse(_ value: String?) -> Date? {
        guard let value, !value.isEmpty else { return nil }
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = fractional.date(from: value) { return date }
        let ordinary = ISO8601DateFormatter()
        ordinary.formatOptions = [.withInternetDateTime]
        return ordinary.date(from: value)
    }

    static func relative(_ value: String?) -> String? {
        guard let date = parse(value) else { return nil }
        return relative(date)
    }

    static func relative(_ date: Date) -> String {
        let seconds = max(0, Date().timeIntervalSince(date))
        if seconds < 60 { return "just now" }
        if seconds < 3_600 { return "\(Int(seconds / 60))m ago" }
        if seconds < 86_400 { return "\(Int(seconds / 3_600))h ago" }
        return "\(Int(seconds / 86_400))d ago"
    }

    static func day(_ value: String?) -> String? {
        guard let date = parse(value) else { return nil }
        return "Day \(Calendar.current.dateComponents([.day], from: date, to: Date()).day ?? 0)"
    }
}
