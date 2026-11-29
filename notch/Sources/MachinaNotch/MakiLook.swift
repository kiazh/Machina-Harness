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

    var mascot: MascotState {
        switch self {
        case .offline, .resting: return .sleeping
        case .idle: return .idle
        case .listening: return .listening
        case .working: return .thinking
        case .waiting: return .waiting
        case .sharing: return .happy
        }
    }

    var eyeHeight: CGFloat {
        switch self {
        case .offline, .resting: return 0.035
        case .working: return 0.14
        case .sharing, .listening: return 0.23
        case .waiting, .idle: return 0.19
        }
    }
}

extension NotchModel {
    var makiMood: MakiMood {
        if connection != "live" { return .offline }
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
/// capsule eyes, with real state mapping, blinking, and a restrained gaze.
struct MakiFace: View {
    var mood: MakiMood
    var size: CGFloat = 80
    var calm = false

    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @AppStorage("maki.reduceMotion") private var reducePreference = false

    private var reduced: Bool { calm || systemReduce || reducePreference }

    var body: some View {
        TimelineView(.animation(minimumInterval: 1 / 30, paused: reduced)) { timeline in
            Canvas { context, canvas in
                draw(
                    context: context,
                    size: canvas,
                    time: reduced ? 0 : timeline.date.timeIntervalSinceReferenceDate
                )
            }
        }
        .frame(width: size, height: size)
        .accessibilityLabel(accessibilityLabel)
    }

    private func draw(context: GraphicsContext, size: CGSize, time: Double) {
        let radius = min(size.width, size.height) * 0.48
        let centre = CGPoint(x: size.width / 2, y: size.height / 2)
        context.fill(
            Path(ellipseIn: CGRect(
                x: centre.x - radius, y: centre.y - radius,
                width: radius * 2, height: radius * 2
            )),
            with: .color(MakiPalette.text)
        )

        let blink = !reduced && (time.truncatingRemainder(dividingBy: 6.71) > 6.54
            || time.truncatingRemainder(dividingBy: 11.37) > 11.26)
        let eyeHeight = (blink ? 0.025 : mood.eyeHeight) * size.height
        let eyeWidth = size.width * 0.078
        let gap = size.width * 0.133

        // Horizontal gaze only; the notch face sits at the top of the screen,
        // so a vertical chase would look worried rather than attentive.
        let gaze: CGFloat
        if reduced || calm {
            gaze = 0
        } else {
            let screen = NSScreen.main?.frame ?? .zero
            let mouse = NSEvent.mouseLocation
            gaze = max(-0.065, min(0.065, (mouse.x - screen.midX) / 1500)) * size.width
        }

        let eyeY = size.height * 0.51
        for side in [-1.0, 1.0] {
            let x = size.width / 2 + CGFloat(side) * gap + gaze
            let rect = CGRect(
                x: x - eyeWidth / 2,
                y: eyeY - eyeHeight / 2,
                width: eyeWidth,
                height: max(1, eyeHeight)
            )
            context.fill(
                Path(roundedRect: rect, cornerRadius: eyeWidth / 2, style: .continuous),
                with: .color(Color(hex: 0x101010))
            )
        }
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
        }
    }
}

// MARK: - Dither waveform

struct MakiWaveform: View {
    var mood: MakiMood
    var height: CGFloat = 48
    var level: Double = 0
    var calm = false

    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @AppStorage("maki.reduceMotion") private var reducePreference = false

    private var reduced: Bool { calm || systemReduce || reducePreference }

    var body: some View {
        TimelineView(.animation(minimumInterval: 1 / 24, paused: reduced)) { timeline in
            Canvas { context, size in
                draw(
                    context: context,
                    size: size,
                    time: reduced ? 0 : timeline.date.timeIntervalSinceReferenceDate
                )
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
        case .listening: amp = 0.28 + CGFloat(min(1, max(0, level))) * 0.08
        case .waiting: amp = 0.10
        }
        let speed: Double
        switch mood {
        case .resting: speed = 0.19
        case .working: speed = 1.5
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
                let glyph = DotFont.glyph(character)
                for row in 0..<7 {
                    for column in 0..<glyph.width {
                        let dotX = (x + CGFloat(column)) * pitch + pitch * 0.8
                        let dotY = CGFloat(row) * pitch + pitch * 0.7
                        let centre = CGPoint(x: dotX, y: dotY)
                        let lit = glyph.rows[row][column]
                        context.fill(
                            Path(ellipseIn: CGRect(
                                x: centre.x - radius,
                                y: centre.y - radius,
                                width: radius * 2,
                                height: radius * 2
                            )),
                            with: .color(lit ? MakiPalette.text : MakiPalette.line)
                        )
                    }
                }
                x += CGFloat(glyph.width + 1)
            }
        }
        .frame(width: 55, height: 32)
        .accessibilityLabel(days.map { "\($0) days old" } ?? "Age unavailable")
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

    var body: some View {
        Circle()
            .fill(live ? MakiPalette.accent : Color(hex: 0x777777))
            .frame(width: size, height: size)
            .shadow(color: live ? MakiPalette.accent.opacity(0.35) : .clear, radius: 4)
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

    var body: some View {
        GeometryReader { geometry in
            if let value {
                ZStack(alignment: .leading) {
                    Capsule().fill(Color(hex: 0x333333))
                    Capsule()
                        .fill(MakiPalette.accent)
                        .frame(width: max(2, geometry.size.width * min(1, max(0, value))))
                }
            } else {
                ZStack(alignment: .leading) {
                    Capsule().fill(Color(hex: 0x333333))
                    TimelineView(.animation(minimumInterval: 1 / 20, paused: reduceMotion)) { timeline in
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

// MARK: - Buttons

struct MakiButtonStyle: ButtonStyle {
    enum Kind { case secondary, primary, danger, flat }
    var kind: Kind = .secondary

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 13, weight: kind == .primary ? .semibold : .regular))
            .foregroundStyle(foreground)
            .padding(.horizontal, kind == .flat ? 0 : 12)
            .padding(.vertical, kind == .flat ? 0 : 8)
            .background(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(background(configuration.isPressed))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .stroke(border, lineWidth: kind == .flat ? 0 : 1)
            )
            .opacity(configuration.isPressed ? 0.72 : 1)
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

    private func background(_ pressed: Bool) -> Color {
        switch kind {
        case .primary: return pressed ? .white : MakiPalette.accent
        case .danger, .secondary: return pressed ? Color(hex: 0x292929) : Color(hex: 0x191919)
        case .flat: return .clear
        }
    }
}

struct MakiIconButtonStyle: ButtonStyle {
    var active = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 16, weight: .regular))
            .foregroundStyle(active ? MakiPalette.text : Color(hex: 0xBBBBBB))
            .frame(width: 32, height: 32)
            .background(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(
                        active
                            ? Color(hex: 0x1D1D1D)
                            : configuration.isPressed ? Color(hex: 0x222222) : .clear
                    )
            )
    }
}

struct MakiChoiceButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 12, weight: .medium))
            .foregroundStyle(MakiPalette.text)
            .padding(.horizontal, 11)
            .padding(.vertical, 8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(Color.white.opacity(configuration.isPressed ? 0.10 : 0.045))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .stroke(Color.white.opacity(0.07), lineWidth: 1)
            )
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
        Button(action: action) {
            HStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(title)
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(Color(hex: 0xECECEC))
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
                    .foregroundStyle(MakiPalette.muted)
            }
            .padding(.vertical, 13)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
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
        Button(action: action) {
            VStack(alignment: .leading, spacing: 7) {
                MakiIcon(name: icon, size: 20)
                    .foregroundStyle(Color(hex: 0xBCBCBC))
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
                    .fill(MakiPalette.raised)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 11, style: .continuous)
                    .stroke(Color(hex: 0x333333), lineWidth: 1)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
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
