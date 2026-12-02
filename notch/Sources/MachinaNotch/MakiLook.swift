import AppKit
import SwiftUI

// MARK: - Final Maki surface tokens (from maki_complete.html)

/// macOS has no public "Low Power Mode" flag; thermal pressure is the signal
/// the system exposes. Serious/critical pressure drops continuous decoration
/// without changing the approved motion under normal power.
private enum MakiMotionBudget {
    static var thermallyLimited: Bool {
        let state = ProcessInfo.processInfo.thermalState
        return state == .serious || state == .critical
    }
}

enum MakiPalette {
    static let black = Color(hex: 0x080808)
    static let surface = Color(hex: 0x151515)
    static let line = Color(hex: 0x303030)
    static let text = Color(hex: 0xF1F1EF)
    static let muted = Color(hex: 0xB4B4B4)
    static let dim = Color(hex: 0x9A9A9A)
    static let tertiary = Color(hex: 0x858585)
    static let accent = Color(hex: 0xE6E6E4)
    static let raised = Color(hex: 0x101010)
    static let field = Color(hex: 0x181818)

    // Warm amber is reserved for permission and real listening states.
    static let amber = Color(hex: 0xE0A46A)
    static let amberSoft = Color(hex: 0xF0C9A4)

    // Calm code palette: one soft blue-grey accent, quiet strings/comments,
    // low-contrast line numbers. No success/warning rainbow.
    static let codeAccent = Color(hex: 0x9DB4C8)
    static let codeQuiet = Color(hex: 0x8F8F8F)
    static let codeNumber = Color(hex: 0xB8B8B8)
    static let codeLine = Color(hex: 0x5E5E5E)
}

/// One type scale for every notch page. Display is reserved for the home
/// headline; page titles, body, labels and code stay on the same ramp.
enum MakiType {
    static let display = Font.system(size: 29, weight: .semibold)
    static let title = Font.system(size: 22, weight: .semibold)
    static let heading = Font.system(size: 15, weight: .semibold)
    static let body = Font.system(size: 14)
    static let bodySecondary = Font.system(size: 13)
    static let label = Font.system(size: 12, weight: .medium)
    static let caption = Font.system(size: 11)
    static let code = Font.system(size: 11, design: .monospaced)
}

/// Nested surfaces use the same radius language: an inner surface is the outer
/// radius minus the padding that separates it from the parent edge.
/// Read-only code rendering for artifacts. Monospace stays reserved for code;
/// identifiers and punctuation are near-white, keywords/types share one muted
/// blue-grey, strings/comments stay quiet grey, and line numbers recede.
struct MakiCodeText: View {
    let code: String
    @State private var rendered: AttributedString?

    var body: some View {
        Text(rendered ?? AttributedString(code))
            .font(.system(size: 12, design: .monospaced))
            .lineSpacing(2)
            .textSelection(.enabled)
            .frame(maxWidth: .infinity, alignment: .leading)
            .onAppear {
                if rendered == nil { rendered = buildAttributed() }
            }
            .onChange(of: code) { _, _ in
                rendered = buildAttributed()
            }
    }

    private func buildAttributed() -> AttributedString {
        var out = AttributedString()
        let lines = code.split(separator: "\n", omittingEmptySubsequences: false)
        let width = String(max(1, lines.count)).count
        var inBlockComment = false
        for (index, line) in lines.enumerated() {
            var gutter = AttributedString(
                String(format: "%*d  ", width, index + 1)
            )
            gutter.foregroundColor = MakiPalette.codeLine
            out += gutter
            out += highlight(String(line), inBlockComment: &inBlockComment)
            if index < lines.count - 1 {
                out += AttributedString("\n")
            }
        }
        return out
    }

    private func highlight(_ line: String, inBlockComment: inout Bool) -> AttributedString {
        let chars = Array(line)
        var out = AttributedString()
        var index = 0
        let trimmed = line.drop { $0 == " " || $0 == "\t" }

        func append(_ text: String, _ color: Color) {
            guard !text.isEmpty else { return }
            var run = AttributedString(text)
            run.foregroundColor = color
            out += run
        }

        while index < chars.count {
            if inBlockComment {
                let rest = String(chars[index...])
                if let end = rest.range(of: "*/") {
                    let stop = rest.distance(from: rest.startIndex, to: end.upperBound)
                    append(String(rest.prefix(stop)), MakiPalette.codeQuiet)
                    index += stop
                    inBlockComment = false
                } else {
                    append(rest, MakiPalette.codeQuiet)
                    index = chars.count
                }
                continue
            }
            let character = chars[index]
            let next = index + 1 < chars.count ? chars[index + 1] : nil
            if character == "/", next == "/" {
                append(String(chars[index...]), MakiPalette.codeQuiet)
                break
            }
            if character == "/", next == "*" {
                inBlockComment = true
                continue
            }
            if character == "#", trimmed.first == "#", index == line.distance(from: line.startIndex, to: trimmed.startIndex) {
                append(String(chars[index...]), MakiPalette.codeQuiet)
                break
            }
            if character == "\"" || character == "'" || character == "`" {
                var end = index + 1
                var escaped = false
                while end < chars.count {
                    let value = chars[end]
                    if escaped {
                        escaped = false
                    } else if value == "\\" {
                        escaped = true
                    } else if value == character {
                        end += 1
                        break
                    }
                    end += 1
                }
                append(String(chars[index..<end]), MakiPalette.codeQuiet)
                index = end
                continue
            }
            if character.isNumber {
                var end = index + 1
                while end < chars.count, chars[end].isNumber || chars[end] == "." || chars[end] == "_" {
                    end += 1
                }
                append(String(chars[index..<end]), MakiPalette.codeNumber)
                index = end
                continue
            }
            if character.isLetter || character == "_" {
                var end = index + 1
                while end < chars.count, chars[end].isLetter || chars[end].isNumber || chars[end] == "_" {
                    end += 1
                }
                let word = String(chars[index..<end])
                append(word, Self.keywords.contains(word) || Self.types.contains(word)
                    ? MakiPalette.codeAccent : MakiPalette.text)
                index = end
                continue
            }
            append(String(character), MakiPalette.text)
            index += 1
        }
        return out
    }

    private static let keywords: Set<String> = [
        "const", "let", "var", "function", "return", "if", "else", "for", "while",
        "class", "new", "import", "from", "export", "default", "async", "await",
        "try", "catch", "finally", "throw", "typeof", "instanceof", "in", "of",
        "this", "null", "undefined", "true", "false", "def", "lambda", "yield",
        "with", "as", "pass", "break", "continue", "and", "or", "not", "is",
        "None", "True", "False", "self", "interface", "type", "enum", "struct",
        "protocol", "extension", "public", "private", "static", "final", "override",
        "guard", "switch", "case", "do", "defer", "where", "throws", "throw",
    ]

    private static let types: Set<String> = [
        "String", "Int", "Double", "Float", "Bool", "Array", "Object", "Promise",
        "Map", "Set", "Number", "void", "any", "unknown", "never", "Date", "Error",
        "Result", "URL", "Data", "UUID", "View", "Text", "Color", "CGFloat",
    ]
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

/// A tiny, consistent motion language: springs for things that move and quick
/// springs for direct manipulation.
enum MakiMotion {
    static let spring = Animation.spring(response: 0.38, dampingFraction: 0.74)
    static let quick = Animation.spring(response: 0.22, dampingFraction: 0.66)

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
    case plans
    case plan
    case task
    case live
    case project
    case interests
    case journal
    case memories
    case settings
    case connections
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

    var eyeHeight: CGFloat {
        switch self {
        case .offline: return 0.06
        case .resting: return 0.18
        case .working: return 0.15
        case .sharing: return 0.19
        case .listening: return 0.20
        case .waiting: return 0.21
        case .idle: return 0.19
        }
    }

    var compactEyeHeight: CGFloat {
        switch self {
        case .offline: return 2
        case .resting: return 11
        case .working: return 8
        case .listening, .sharing: return 15
        case .waiting: return 13
        case .idle: return 11
        }
    }

    var compactEyeWidth: CGFloat {
        self == .waiting || self == .sharing ? 7 : 6
    }
}

extension NotchModel {
    var makiMood: MakiMood {
        if connection != "live" { return .offline }
        if listening { return .listening }
        if !approvals.isEmpty || status?.questions?.isEmpty == false { return .waiting }
        if busy || commitmentRunning
            || (status?.workers ?? []).contains(where: \.isActive) { return .working }
        if hasInitiativeToShare { return .sharing }
        if status?.life?.state == "working" { return .working }
        if status?.profile.paused == true { return .resting }
        if status?.life?.state == "resting" { return .resting }
        return .idle
    }

    var activeWorkCount: Int {
        let active = goals.filter { $0.status == "active" || $0.status == "paused" }.count
        return active + ((busy || commitmentRunning) && currentGoal == nil ? 1 : 0)
    }

    var currentWorkTitle: String? {
        if let goal = currentGoal?.title, !goal.isEmpty { return goal }
        if let batch = activeBatch?.goal, !batch.isEmpty { return batch }
        if let worker = (status?.workers ?? []).first(where: \.isActive) {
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

/// Strokes shell edges but omits the top edge when the shell is physically
/// anchored to the notch/camera housing (topRadius == 0).
struct MakiShellBorder: Shape {
    var topRadius: CGFloat = 0
    var bottomRadius: CGFloat = 26

    func path(in rect: CGRect) -> Path {
        let tl = min(topRadius, rect.width / 2, rect.height / 2)
        let tr = min(topRadius, rect.width / 2, rect.height / 2)
        let bl = min(bottomRadius, rect.width / 2, rect.height / 2)
        let br = min(bottomRadius, rect.width / 2, rect.height / 2)
        var p = Path()
        if tl == 0 && tr == 0 {
            p.move(to: CGPoint(x: rect.maxX, y: rect.minY))
            p.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY - br))
            p.addArc(center: CGPoint(x: rect.maxX - br, y: rect.maxY - br), radius: br,
                     startAngle: .degrees(0), endAngle: .degrees(90), clockwise: false)
            p.addLine(to: CGPoint(x: rect.minX + bl, y: rect.maxY))
            p.addArc(center: CGPoint(x: rect.minX + bl, y: rect.maxY - bl), radius: bl,
                     startAngle: .degrees(90), endAngle: .degrees(180), clockwise: false)
            p.addLine(to: CGPoint(x: rect.minX, y: rect.minY))
        } else {
            p.addPath(MakiShellShape(topRadius: topRadius, bottomRadius: bottomRadius).path(in: rect))
        }
        return p
    }
}

/// The accepted expanded surface is a plain partial-width dropdown: flat top,
/// straight vertical sides, and only the two bottom corners rounded.
struct MakiExpandedShellShape: Shape {
    var topRadius: CGFloat = IslandMetrics.expandedCornerRadius
    var bottomRadius: CGFloat = IslandMetrics.expandedCornerRadius

    func path(in rect: CGRect) -> Path {
        let radius = min(max(0, bottomRadius), rect.width / 2, rect.height / 2)
        let top = min(max(0, topRadius), rect.width / 2, rect.height / 2)
        return UnevenRoundedRectangle(
            topLeadingRadius: top,
            bottomLeadingRadius: radius,
            bottomTrailingRadius: radius,
            topTrailingRadius: top,
            style: .continuous
        ).path(in: rect)
    }
}

/// Stroke that follows the expanded shell's rounded rectangle.
struct MakiExpandedShellEdge: Shape {
    var topRadius: CGFloat = IslandMetrics.expandedCornerRadius
    var bottomRadius: CGFloat = IslandMetrics.expandedCornerRadius

    func path(in rect: CGRect) -> Path {
        MakiExpandedShellShape(
            topRadius: topRadius,
            bottomRadius: bottomRadius
        ).path(in: rect)
    }
}

// MARK: - Face canvas

/// One matte porcelain sphere: analytic radial lighting, a soft contact
/// shadow, a reflected rim and exactly two capsule eyes. No ears, horns, mouth
/// or body. Gaze and blink are damped from one clock.
final class MakiAvatarDynamics {
    var x: CGFloat = 0
    var y: CGFloat = 0
    var height: CGFloat = 0.19
    var width: CGFloat = 0.078
    var tilt: CGFloat = 0
    var blink: CGFloat = 0
    var happy: CGFloat = 0
    var surprised: CGFloat = 0
    var thinking: CGFloat = 0
    var processing: CGFloat = 0

    private var lastTime: Double = 0
    private var blinkAt: Double = 2.4
    private var blinkStart: Double = -10

    func snap(to mood: MakiMood, processing isProcessing: Bool) {
        x = 0
        y = 0
        height = mood.eyeHeight
        width = mood == .sharing ? 0.082 : 0.078
        tilt = 0
        blink = 0
        happy = mood == .sharing ? 1 : 0
        surprised = mood == .waiting ? 1 : 0
        thinking = mood == .working ? 1 : 0
        processing = isProcessing ? 1 : 0
    }

    func update(
        time: Double, mood: MakiMood, reduced: Bool, suspended: Bool,
        processing isProcessing: Bool
    ) {
        if lastTime == 0 {
            lastTime = time
            blinkAt = time + Double.random(in: 2.7...7.5)
        }
        let dt = min(0.1, max(0.001, time - lastTime))
        lastTime = time

        let still = reduced || suspended || mood == .offline
        let target = still ? (x: CGFloat(0), y: CGFloat(0)) : gazeTarget()
        let k = 1 - exp(-dt * (still ? 30 : 11))
        x += (target.x - x) * k
        y += (target.y - y) * k
        height += (mood.eyeHeight - height) * k
        width += ((mood == .sharing ? 0.082 : 0.078) - width) * k
        let targetTilt: CGFloat = mood == .working ? -0.09 : 0
        tilt += (targetTilt - tilt) * k

        let happyTarget: CGFloat = mood == .sharing ? 1 : 0
        let surprisedTarget: CGFloat = mood == .waiting ? 1 : 0
        let thinkingTarget: CGFloat = mood == .working ? 1 : 0
        let processingTarget: CGFloat = isProcessing ? 1 : 0
        happy += (happyTarget - happy) * k
        surprised += (surprisedTarget - surprised) * k
        thinking += (thinkingTarget - thinking) * k
        processing += (processingTarget - processing) * k

        if !still && time >= blinkAt {
            blinkStart = time
            blinkAt = time + Double.random(in: 2.7...7.5)
        }
        if still || happy > 0.5 || surprised > 0.5 {
            blink = 0
        } else {
            blink = max(0, min(1, 1 - abs((time - blinkStart - 0.085) / 0.085)))
        }
    }

    private func gazeTarget() -> (x: CGFloat, y: CGFloat) {
        guard let screen = NSScreen.main else { return (0, 0) }
        let mouse = NSEvent.mouseLocation
        let anchor = CGPoint(x: screen.frame.midX, y: screen.frame.maxY - 100)
        return (
            max(-0.065, min(0.065, (mouse.x - anchor.x) / 2300)),
            max(-0.04, min(0.04, (anchor.y - mouse.y) / 2500))
        )
    }
}

struct MakiAvatar: View {
    var mood: MakiMood
    var size: CGFloat = 86
    var calm = false
    var suspended = false
    var processing = false

    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @Environment(\.controlActiveState) private var controlActiveState
    @AppStorage("maki.reduceMotion") private var reducePreference = false
    @State private var dynamics = MakiAvatarDynamics()

    private var reduced: Bool {
        calm || suspended || systemReduce || reducePreference
            || MakiMotionBudget.thermallyLimited || mood == .offline
            || controlActiveState == .inactive
    }
    private var unit: CGFloat { size }

    var body: some View {
        Group {
            if reduced {
                Canvas { context, canvas in
                    dynamics.snap(to: mood, processing: processing)
                    draw(context: context, size: canvas, time: 0)
                }
            } else {
                TimelineView(.animation(minimumInterval: 1 / 60)) { timeline in
                    let time = timeline.date.timeIntervalSinceReferenceDate
                    let _ = dynamics.update(
                        time: time, mood: mood, reduced: false, suspended: false,
                        processing: processing
                    )
                    return Canvas { context, canvas in
                        draw(context: context, size: canvas, time: time)
                    }
                }
            }
        }
        .frame(width: size, height: size)
        .accessibilityLabel(accessibilityLabel)
    }

    private func draw(context: GraphicsContext, size: CGSize, time: Double) {
        let radius = unit * 0.452
        let motion = !reduced
        let breath = motion ? sin(time * 1.45) * unit * 0.014 : 0
        let happy = dynamics.happy
        let surprised = dynamics.surprised
        let thinking = dynamics.thinking
        let processing = dynamics.processing
        let happyBounce = motion ? sin(time * 3.1) * unit * 0.012 * happy : 0
        let centre = CGPoint(
            x: size.width / 2,
            y: size.height / 2 + breath + happyBounce
        )
        // Flat 2D face: a solid disc with no sphere shading. It stays legible
        // at 24 pt in the transcript and animates cheaply at 60 fps.
        let body = Path(ellipseIn: CGRect(
            x: centre.x - radius,
            y: centre.y - radius,
            width: radius * 2,
            height: radius * 2
        ))
        context.fill(body, with: .color(Color(hex: 0xF3F3F1)))
        if processing > 0.001 {
            // Processing flips the disc to the dark "working" face from the
            // expression sheet: a thin white edge and a heavy broken halo.
            context.fill(body, with: .color(.black.opacity(processing)))
            context.stroke(
                body,
                with: .color(.white.opacity(processing)),
                style: StrokeStyle(lineWidth: max(1.2, unit * 0.022), lineCap: .round)
            )
        }

        if processing > 0.01 {
            var ring = context
            ring.opacity = processing
            let ringRadius = radius * 1.10
            ring.translateBy(x: centre.x, y: centre.y)
            ring.rotate(by: .radians(motion ? time * 1.3 : 0))
            ring.stroke(
                Path(ellipseIn: CGRect(
                    x: -ringRadius,
                    y: -ringRadius,
                    width: ringRadius * 2,
                    height: ringRadius * 2
                )),
                with: .color(.white.opacity(0.95)),
                style: StrokeStyle(
                    lineWidth: max(2.4, unit * 0.045),
                    lineCap: .round,
                    dash: [max(5, unit * 0.095), max(4, unit * 0.070)]
                )
            )
        }

        let eyeUnit = unit
        let thinkX = motion ? thinking * sin(time * 1.7) * unit * 0.018 : 0
        let thinkY = motion ? thinking * sin(time * 1.1 + 1.2) * unit * 0.010 : 0
        let eyeHeight = max(
            eyeUnit * 0.025,
            eyeUnit * dynamics.height * (1 - dynamics.blink * 0.94)
        ) * (1 + surprised * 0.38)
        let eyeWidth = eyeUnit * dynamics.width * (1 + surprised * 0.10)
        let eyeY = centre.y + eyeUnit * 0.008 + dynamics.y * eyeUnit + thinkY
        for side in [-1.0, 1.0] {
            let x = centre.x + CGFloat(side) * eyeUnit * 0.10
                + dynamics.x * eyeUnit + thinkX
            let eyePath = Path(
                roundedRect: CGRect(
                    x: -eyeWidth / 2,
                    y: -eyeHeight / 2,
                    width: eyeWidth,
                    height: eyeHeight
                ),
                cornerRadius: min(eyeWidth, eyeHeight) / 2,
                style: .continuous
            )
            func drawEye(_ color: Color, opacity: CGFloat) {
                guard opacity > 0.001 else { return }
                var eye = context
                eye.opacity = opacity
                eye.translateBy(x: x, y: eyeY)
                eye.rotate(by: .radians(Double(CGFloat(side) * dynamics.tilt)))
                eye.fill(eyePath, with: .color(color))
            }
            drawEye(Color(hex: 0x111111), opacity: (1 - happy) * (1 - processing))
            drawEye(.white, opacity: (1 - happy) * processing)

            if happy > 0.001 {
                let width = eyeWidth * 1.32
                let height = max(eyeHeight * 0.52, eyeUnit * 0.028)
                let base = eyeY + height * 0.24
                var path = Path()
                path.move(to: CGPoint(x: x - width / 2, y: base))
                path.addQuadCurve(
                    to: CGPoint(x: x + width / 2, y: base),
                    control: CGPoint(x: x, y: base - height)
                )
                func drawArc(_ color: Color, opacity: CGFloat) {
                    guard opacity > 0.001 else { return }
                    var arc = context
                    arc.opacity = opacity
                    arc.stroke(
                        path,
                        with: .color(color),
                        style: StrokeStyle(
                            lineWidth: max(1.2, eyeWidth * 0.52),
                            lineCap: .round
                        )
                    )
                }
                drawArc(Color(hex: 0x111111), opacity: happy * (1 - processing))
                drawArc(.white, opacity: happy * processing)
            }
        }

        if surprised > 0.01 {
            var lines = context
            lines.opacity = surprised
            let top = centre.y - radius * 0.94
            for offset in [-0.17, 0.0, 0.17] {
                let start = CGPoint(x: centre.x + radius * CGFloat(offset), y: top)
                let end = CGPoint(
                    x: start.x + radius * CGFloat(offset) * 0.45,
                    y: top - radius * 0.16
                )
                var path = Path()
                path.move(to: start)
                path.addLine(to: end)
                lines.stroke(
                    path,
                    with: .color(.white.opacity(0.72)),
                    style: StrokeStyle(
                        lineWidth: max(1, unit * 0.014),
                        lineCap: .round
                    )
                )
            }
        }
    }

    private var accessibilityLabel: String {
        switch mood {
        case .offline: return "Maki is offline"
        case .resting: return "Maki is ready"
        case .idle: return "Maki"
        case .listening: return "Maki is listening"
        case .working: return "Maki is working"
        case .waiting: return "Maki is waiting for you"
        case .sharing: return "Maki has something to share"
        }
    }
}

/// A mascot-only wake reaction. It is deliberately not a `Button`: a tap lifts
/// and opens the eyes, plays a soft wake cue, keeps the happy reaction inside
/// that same motion, then settles. It never opens a page, takes focus, fires a
/// nearby control, or turns amber unless the microphone is actually listening.
struct MakiMascotButton: View {
    var mood: MakiMood
    var size: CGFloat = 86
    var calm = false
    var suspended = false
    var processing = false
    var action: (() -> Void)? = nil

    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @AppStorage("maki.reduceMotion") private var reducePreference = false
    @State private var waking = false
    @State private var awake = false
    @State private var settleWork: DispatchWorkItem?
    @State private var restWork: DispatchWorkItem?

    private var reduced: Bool { systemReduce || reducePreference }

    /// The wake is a visual state only. It never substitutes `.listening`, so
    /// amber stays reserved for an open microphone.
    private var shownMood: MakiMood {
        if waking { return .sharing }
        if awake { return .idle }
        return mood
    }

    var body: some View {
        MakiAvatar(
            mood: shownMood,
            size: size,
            calm: calm,
            suspended: suspended,
            processing: processing
        )
        .scaleEffect(
            x: waking && !reduced ? 1.05 : 1,
            y: waking && !reduced ? 1.11 : 1
        )
        .offset(y: waking && !reduced ? -6 : (awake && !reduced ? -2 : 0))
        .contentShape(Circle())
        .onTapGesture(perform: react)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Maki")
        .accessibilityAddTraits(.isButton)
        .accessibilityAction { react() }
    }

    private func react() {
        action?()
        settleWork?.cancel()
        restWork?.cancel()
        SoundPlayer.shared.play(.wake)
        withAnimation(reduced ? nil : IslandMotion.spring) {
            waking = true
            awake = true
        }
        let settle = DispatchWorkItem {
            // The happy beat is the landing half of the wake, not a second cue.
            SoundPlayer.shared.play(.happy)
            withAnimation(reduced ? nil : IslandMotion.medium) { waking = false }
        }
        let rest = DispatchWorkItem {
            withAnimation(reduced ? nil : IslandMotion.medium) { awake = false }
        }
        settleWork = settle
        restWork = rest
        DispatchQueue.main.asyncAfter(deadline: .now() + (reduced ? 0.12 : 0.42), execute: settle)
        DispatchQueue.main.asyncAfter(deadline: .now() + 4.2, execute: rest)
    }
}

/// The collapsed face: two eyes in the wings around the real camera cutout.
/// Event-driven: no continuous TimelineView. Gaze updates only when the pointer
/// actually moves; blink is a short animation every few seconds.
struct MakiSplitEyes: View {
    var mood: MakiMood
    var compactWidth: CGFloat
    var wingWidth: CGFloat
    var height: CGFloat
    var suspended = false

    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @AppStorage("maki.reduceMotion") private var reducePreference = false
    @State private var blinking = false
    @State private var gaze: CGSize = .zero

    private var reduced: Bool { suspended || systemReduce || reducePreference || MakiMotionBudget.thermallyLimited }
    private var still: Bool { reduced || mood == .offline }

    var body: some View {
        ZStack {
            eye
                .offset(x: -(compactWidth / 2 - wingWidth / 2) + gaze.width, y: gaze.height)
            eye
                .offset(x: compactWidth / 2 - wingWidth / 2 + gaze.width, y: gaze.height)
        }
        .frame(width: compactWidth, height: height)
        .animation(reduced ? nil : IslandMotion.medium, value: mood)
        .animation(reduced ? nil : IslandMotion.fast, value: blinking)
        .accessibilityHidden(true)
        .task(id: "\(mood.rawValue)-\(reduced)") {
            guard !still else {
                blinking = false
                return
            }
            while !Task.isCancelled {
                let delay = Double.random(in: 2.7...7.5)
                try? await Task.sleep(for: .seconds(delay))
                guard !Task.isCancelled, !reduced, !still else { continue }
                withAnimation(.easeIn(duration: 0.085)) { blinking = true }
                try? await Task.sleep(for: .milliseconds(85))
                withAnimation(.easeOut(duration: 0.085)) { blinking = false }
            }
        }
        // The notch controller already coalesces global/local pointer events.
        // Reading that stream avoids waking a task every 70 ms just to copy a
        // cursor position that usually has not moved.
        .onReceive(NotificationCenter.default.publisher(for: .makiPointerDidMove)) { note in
            guard !reduced, !still,
                  let value = note.userInfo?["point"] as? NSValue else { return }
            let target = gazeTarget(for: value.pointValue)
            guard abs(target.width - gaze.width) > 0.2 ||
                  abs(target.height - gaze.height) > 0.2 else { return }
            withAnimation(reduced ? nil : IslandMotion.fast) { gaze = target }
        }
    }

    private var eye: some View {
        let eyeHeight = blinking ? 2 : mood.compactEyeHeight
        let eyeWidth = mood.compactEyeWidth + (blinking ? 2 : 0)
        return RoundedRectangle(cornerRadius: eyeWidth / 2, style: .continuous)
            .fill(Color(hex: 0xF4F4F4))
            .frame(width: eyeWidth, height: eyeHeight)
    }

    private func gazeTarget(for point: NSPoint) -> CGSize {
        let screen = NSScreen.screens.first { $0.frame.contains(point) } ?? NSScreen.main
        guard let screen else { return .zero }
        let anchor = CGPoint(x: screen.frame.midX, y: screen.frame.maxY - 19)
        return CGSize(
            width: max(-3, min(3, (point.x - anchor.x) / 2300 * 45)),
            height: max(-1.5, min(1.5, (anchor.y - point.y) / 2500 * 27))
        )
    }
}

// MARK: - Dither waveform

struct MakiWaveform: View {
    var mood: MakiMood
    var height: CGFloat = 48
    var level: Double = 0
    var calm = false
    var suspended = false
    var lowPower = false

    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @Environment(\.controlActiveState) private var controlActiveState
    @AppStorage("maki.reduceMotion") private var reducePreference = false

    private var reduced: Bool {
        calm || systemReduce || reducePreference || MakiMotionBudget.thermallyLimited
            || controlActiveState == .inactive
    }

    private var animateInLowPower: Bool {
        mood == .listening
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
        if suspended {
            amp = 0
        } else {
            switch mood {
            case .offline: amp = 0
            case .resting: amp = 0.13
            case .idle: amp = 0.16
            case .working: amp = 0.21
            case .sharing: amp = 0.25
            case .listening: amp = 0.16 + CGFloat(min(1, max(0, level))) * 0.30
            case .waiting: amp = 0.10
            }
        }
        let speed: Double
        switch mood {
        case .resting: speed = 0.8
        case .working: speed = 1.5
        default: speed = 0.8
        }
        let phase = suspended ? 0 : time * speed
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
        context.fill(path, with: .color(MakiPalette.text.opacity(opacity)))
    }
}

/// The wide monochrome dither wave under the hero. It is drawn from real time:
/// a slow travelling phase plus subtle amplitude breathing, never a static
/// image. Characters stay inside their own band so surrounding text remains
/// legible, and Reduce Motion freezes one honest frame.
struct MakiAsciiWave: View {
    var mood: MakiMood
    var height: CGFloat = 48
    var level: Double = 0
    var suspended = false

    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @Environment(\.controlActiveState) private var controlActiveState
    @AppStorage("maki.reduceMotion") private var reducePreference = false

    private var reduced: Bool {
        suspended || systemReduce || reducePreference
            || MakiMotionBudget.thermallyLimited || controlActiveState == .inactive
    }

    var body: some View {
        TimelineView(.animation(minimumInterval: 1 / 12, paused: reduced)) { timeline in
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
        guard size.width > 0, size.height > 0 else { return }
        let base: CGFloat
        if suspended {
            base = 0
        } else {
            switch mood {
            case .offline: base = 0
            case .resting: base = 0.18
            case .idle: base = 0.20
            case .working: base = 0.24
            case .sharing: base = 0.27
            case .listening: base = 0.18 + CGFloat(min(1, max(0, level))) * 0.22
            case .waiting: base = 0.15
            }
        }

        let fontSize = min(8.5, max(6, height / 6))
        let columnStep = fontSize * 0.62
        let rows = max(3, Int(height / fontSize))
        let columns = max(1, Int((size.width - 4) / columnStep))
        var grid = Array(
            repeating: Array(repeating: Character(" "), count: columns),
            count: rows
        )
        for row in 0..<rows {
            for column in 0..<columns {
                let u = (Double(column) * Double(columnStep) + 2) / Double(size.width)
                let value = MakiWaveField.density(
                    u: u, row: row, rows: rows, time: time, base: Double(base)
                )
                let index = MakiWaveField.symbolIndex(density: value)
                if index > 0, index < MakiWaveField.ramp.count {
                    grid[row][column] = MakiWaveField.ramp[index]
                }
            }
        }
        let picture = grid.map { String($0) }.joined(separator: "\n")
        context.draw(
            Text(picture)
                .font(.system(size: fontSize, weight: .regular, design: .monospaced))
                .foregroundColor(MakiPalette.text.opacity(0.72)),
            at: .zero,
            anchor: .topLeading
        )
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

    private static let glyphs: [Character: [String]] = [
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

    private static func glyph(_ character: Character) -> [[Bool]] {
        let rows = glyphs[character] ?? glyphs["0"]!
        return rows.map { $0.map { $0 == "1" } }
    }
}

// MARK: - Procedural project art (decorative, never presented as data)

struct MakiLandscapeArt: View {
    var height: CGFloat = 123
    var animated = false
    /// Stable project identity. The same seed reproduces the same terrain.
    var seed: UInt64 = 0

    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @Environment(\.controlActiveState) private var controlActiveState
    @AppStorage("maki.reduceMotion") private var reducePreference = false

    private var reduced: Bool {
        systemReduce || reducePreference || MakiMotionBudget.thermallyLimited
            || controlActiveState == .inactive
    }

    static func seed(for text: String) -> UInt64 {
        var hash: UInt64 = 14_695_981_039_346_656_037
        for byte in text.utf8 {
            hash ^= UInt64(byte)
            hash &*= 1_099_511_628_211
        }
        return hash
    }

    private static let ramp = Array(" .,:;+=*#%@")

    var body: some View {
        TimelineView(.animation(minimumInterval: 1 / 6, paused: reduced || !animated)) { timeline in
            Canvas { context, size in
                draw(
                    context: context,
                    size: size,
                    time: reduced || !animated ? 0 : timeline.date.timeIntervalSinceReferenceDate
                )
            }
        }
        .frame(height: height)
        .clipped()
        .makiReveal(delay: 0.04)
    }

    private func unit(_ index: Int) -> Double {
        var x = seed &+ UInt64(index) &* 0x9E37_79B9_7F4A_7C15
        x ^= x >> 30
        x &*= 0xBF58_476D_1CE4_E5B9
        x ^= x >> 27
        x &*= 0x94D0_49BB_1331_11EB
        x ^= x >> 31
        return Double(x % 1_000_000) / 1_000_000
    }

    private func draw(context: GraphicsContext, size: CGSize, time: Double) {
        context.fill(Path(CGRect(origin: .zero, size: size)), with: .color(MakiPalette.raised))
        let characterSize: CGFloat = 8.7
        let columnWidth = characterSize * 0.61
        let rowHeight = characterSize * 1.23
        let columns = max(1, Int(size.width / columnWidth))
        let rows = max(1, Int(size.height / rowHeight))
        let chars = Self.ramp
        let driftSpeed = 0.006 + unit(4) * 0.008
        let drift = time * driftSpeed
        let horizon = 0.34 + unit(0) * 0.14
        let peakFrequency = 3.0 + unit(1) * 4.5
        let peakAmplitude = 0.09 + unit(2) * 0.12
        let phase = unit(3) * 6.283
        let starCount = 8 + Int(unit(5) * 18)
        let snowCount = animated ? (reduced ? 10 + Int(unit(6) * 8) : 12 + Int(unit(6) * 16)) : 0
        var grid = Array(
            repeating: Array(repeating: Character(" "), count: columns),
            count: rows
        )

        for row in 0..<rows {
            let v = Double(row) / Double(rows)
            for column in 0..<columns {
                let u = Double(column) / Double(columns)
                let noise = abs(sin(Double(column) * 17.87 + Double(row) * 3.17)
                    * cos(Double(row) * 7.19 + Double(column) * 1.47))

                // Seeded ridges: peak count, height and phase differ per project.
                let far = horizon + peakAmplitude * (0.55 + 0.35 * sin(
                    (u + drift * 0.35) * peakFrequency + phase
                )) + 0.03 * cos((u - drift * 0.2) * (peakFrequency * 2.1))
                let mid = far + 0.09 + peakAmplitude * 0.5 * (0.5 + 0.5 * sin(
                    (u - drift * 0.6) * (peakFrequency * 0.8) + phase + 1.1
                )) + 0.025 * cos((u + drift * 0.4) * (peakFrequency * 1.7))
                let near = min(0.93, mid + 0.09 + peakAmplitude * 0.45 * (0.5 + 0.5 * sin(
                    (u + drift) * (peakFrequency * 0.62) + phase - 1.2
                )) + 0.03 * cos((u - drift * 0.8) * (peakFrequency * 1.3)))

                let value: Double
                if v > near {
                    value = 0.34 + 0.22 * noise + 0.05 * sin(u * 44 + v * 24)
                } else if v > mid {
                    value = 0.22 + 0.18 * noise + 0.04 * sin(u * 37 - v * 19)
                } else if v > far {
                    value = 0.13 + 0.14 * noise
                } else {
                    value = 0
                }
                if value > 0 {
                    let index = max(0, min(chars.count - 1, Int(value * Double(chars.count))))
                    grid[row][column] = chars[index]
                }
            }
        }

        // Seeded stars sit in the sky and never flicker.
        for star in 0..<starCount {
            let x = Int(unit(40 + star * 3) * Double(columns))
            let y = Int(unit(41 + star * 3) * Double(rows))
            guard y < rows, x < columns, grid[y][x] == " " else { continue }
            let sky = Double(y) / Double(rows)
            if sky < horizon + 0.08 {
                grid[y][x] = star % 4 == 0 ? "*" : "·"
            }
        }

        // Sparse deterministic snow, slower than the ridges.
        for flake in 0..<snowCount {
            let xSeed = unit(100 + flake * 5)
            let ySeed = unit(101 + flake * 5)
            let speed = 0.012 + 0.018 * unit(102 + flake * 5)
            let rawX = xSeed * Double(size.width) + time * 2.2 * (0.4 + xSeed)
            let x = rawX.truncatingRemainder(dividingBy: max(1, Double(size.width)))
            let y = (ySeed + time * speed).truncatingRemainder(dividingBy: 1) * Double(size.height)
            let column = min(columns - 1, max(0, Int(x / Double(columnWidth))))
            let row = min(rows - 1, max(0, Int(y / Double(rowHeight))))
            if grid[row][column] == " " {
                grid[row][column] = flake % 3 == 0 ? "*" : "."
            }
        }

        let picture = grid.map { String($0) }.joined(separator: "\n")
        let text = Text(picture)
            .font(.system(size: characterSize, design: .monospaced))
            .foregroundColor(MakiPalette.text.opacity(0.62))
        context.draw(text, at: .zero, anchor: .topLeading)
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
    var breathing = false

    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @AppStorage("maki.reduceMotion") private var reducePreference = false
    @State private var dimmed = false

    private var reduced: Bool { systemReduce || reducePreference }

    var body: some View {
        Circle()
            .fill(live ? MakiPalette.accent : Color(hex: 0x777777))
            .frame(width: size, height: size)
            .opacity(dimmed ? 0.64 : 1)
            .shadow(
                color: live ? MakiPalette.accent.opacity(dimmed ? 0.18 : 0.35) : .clear,
                radius: 4
            )
            .onAppear { startBreathing() }
            .onChange(of: live) { _, _ in startBreathing() }
            .onChange(of: breathing) { _, _ in startBreathing() }
            .onChange(of: reduced) { _, _ in startBreathing() }
    }

    private func startBreathing() {
        dimmed = false
        guard breathing, live, !reduced else { return }
        withAnimation(.easeInOut(duration: 4.2).repeatForever(autoreverses: true)) {
            dimmed = true
        }
    }
}

struct MakiBadge: View {
    let text: String
    var warn = false

    var body: some View {
        HStack(spacing: 5) {
            Circle()
                .fill(warn ? MakiPalette.amber : MakiPalette.dim)
                .frame(width: 4, height: 4)
            Text(text)
                .font(MakiType.caption)
                .foregroundStyle(warn ? MakiPalette.amberSoft : MakiPalette.muted)
                .lineLimit(1)
        }
        .fixedSize()
        .accessibilityElement(children: .combine)
        .transition(.opacity)
        .animation(MakiMotion.reduced ? nil : MakiMotion.quick, value: text)
    }
}

struct MakiSectionLabel: View {
    let text: String
    var trailing: String? = nil

    var body: some View {
        HStack(spacing: 8) {
            Text(text.uppercased())
                .font(.system(size: 10, weight: .semibold))
                .tracking(0.9)
                .foregroundStyle(MakiPalette.tertiary)
            Spacer(minLength: 4)
            if let trailing {
                Text(trailing)
                    .font(.system(size: 10, weight: .medium, design: .monospaced))
                    .foregroundStyle(MakiPalette.dim)
            }
        }
        .makiReveal(delay: 0.01)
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
                .font(MakiType.title)
                .tracking(-0.4)
                .foregroundStyle(MakiPalette.text)
                .fixedSize(horizontal: false, vertical: true)
            if let detail, !detail.isEmpty {
                Text(detail)
                    .font(MakiType.bodySecondary)
                    .foregroundStyle(MakiPalette.muted)
                    .lineSpacing(2)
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
    @Environment(\.controlActiveState) private var controlActiveState
    @AppStorage("maki.reduceMotion") private var reducePreference = false

    private var reduced: Bool { reduceMotion || reducePreference || controlActiveState == .inactive }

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

extension Notification.Name {
    /// Scroll and page changes must drop every row highlight at once.
    static let makiHoverReset = Notification.Name("com.machina.notch.hoverReset")
}

/// Exactly one row can be lit. Every `MakiHover` registers with this shared
/// coordinator, so a new row takes over atomically and an exiting row cannot
/// leave a stale highlight behind. The exit is deferred by one turn to avoid a
/// one-frame flicker when the pointer crosses directly between adjacent rows.
@MainActor
final class MakiHoverCoordinator: ObservableObject {
    static let shared = MakiHoverCoordinator()

    @Published private(set) var activeID: UUID?
    private var exitWork: DispatchWorkItem?
    private let debugEnabled = ProcessInfo.processInfo.environment["MACHINA_NOTCH_DEBUG"] == "1"

    private init() {
        NotificationCenter.default.addObserver(
            forName: .makiHoverReset, object: nil, queue: .main
        ) { [weak self] _ in
            Task { @MainActor in self?.reset() }
        }
    }

    func enter(_ id: UUID) {
        exitWork?.cancel()
        exitWork = nil
        guard activeID != id else { return }
        debugLog("enter \(id.uuidString.prefix(8))")
        activeID = id
    }

    func exit(_ id: UUID) {
        guard activeID == id else { return }
        exitWork?.cancel()
        debugLog("exit scheduled \(id.uuidString.prefix(8))")
        let work = DispatchWorkItem { [weak self] in
            guard let self, self.activeID == id else { return }
            self.activeID = nil
            self.exitWork = nil
            self.debugLog("cleared \(id.uuidString.prefix(8))")
        }
        exitWork = work
        DispatchQueue.main.async(execute: work)
    }

    func reset() {
        exitWork?.cancel()
        exitWork = nil
        debugLog("reset")
        activeID = nil
    }

    private func debugLog(_ message: @autoclosure () -> String) {
        guard debugEnabled else { return }
        FileHandle.standardError.write(Data("[hover] \(message())\n".utf8))
    }
}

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

/// Gives a child a boolean hover state without SwiftUI's `.onHover`. All rows
/// share one active identity, so moving down a list lights only the row under
/// the pointer; exit, scroll and page changes clear it through the coordinator.
struct MakiHover<Content: View>: View {
    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @AppStorage("maki.reduceMotion") private var reducePreference = false
    @ObservedObject private var coordinator = MakiHoverCoordinator.shared
    @State private var identity = UUID()

    private let content: (Bool) -> Content

    init(@ViewBuilder content: @escaping (Bool) -> Content) {
        self.content = content
    }

    private var reduced: Bool { systemReduce || reducePreference }
    private var hovering: Bool { coordinator.activeID == identity && !reduced }

    var body: some View {
        content(hovering)
            .overlay(
                MakiHoverTracker { value in
                    if value { coordinator.enter(identity) }
                    else { coordinator.exit(identity) }
                }
                .allowsHitTesting(false)
            )
            .onDisappear { coordinator.exit(identity) }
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
    var rotateOnHover = false

    func makeBody(configuration: Configuration) -> some View {
        MakiHover { hovering in
            configuration.label
                .font(.system(size: 16, weight: .regular))
                .rotationEffect(.degrees(rotateOnHover && hovering ? 24 : 0))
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
    var index: Int = 0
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
            .makiReveal(delay: 0.01 + Double(index) * 0.022)
        }
        .overlay(alignment: .bottom) {
            Rectangle().fill(Color(hex: 0x292929)).frame(height: 1)
        }
    }
}

struct MakiDisclosure<Content: View>: View {
    let title: String
    @ViewBuilder var content: Content

    @State private var expanded = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiHover { hovering in
                Button {
                    withAnimation(MakiMotion.reduced ? nil : MakiMotion.spring) {
                        expanded.toggle()
                    }
                } label: {
                    HStack(spacing: 8) {
                        Text(title)
                            .font(.system(size: 13))
                            .foregroundStyle(hovering ? .white : Color(hex: 0xDDDDDD))
                        Spacer(minLength: 6)
                        MakiIcon(name: "chevron.right", size: 13)
                            .foregroundStyle(hovering ? MakiPalette.text : MakiPalette.muted)
                            .rotationEffect(.degrees(expanded ? 90 : 0))
                            .offset(x: hovering ? 2 : 0)
                    }
                    .padding(.horizontal, 4)
                    .padding(.vertical, 9)
                    .background(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(hovering ? Color.white.opacity(0.035) : .clear)
                    )
                    .contentShape(Rectangle())
                }
                .buttonStyle(MakiPressButtonStyle(scale: 0.99))
                .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: hovering)
            }
            if expanded {
                content
                    .padding(.top, 6)
                    .transition(
                        .asymmetric(
                            insertion: .move(edge: .top).combined(with: .opacity),
                            removal: .opacity
                        )
                    )
            }
        }
        .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: expanded)
    }
}

struct MakiTile: View {
    let title: String
    let detail: String
    let icon: String
    var index: Int = 0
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
            .makiReveal(delay: 0.015 + Double(index) * 0.022)
        }
    }
}

// MARK: - Dates

enum MakiDate {
    private static let fractionalStyle = Date.ISO8601FormatStyle(includingFractionalSeconds: true)
    private static let ordinaryStyle = Date.ISO8601FormatStyle()

    static func parse(_ value: String?) -> Date? {
        guard let value, !value.isEmpty else { return nil }
        if let date = try? fractionalStyle.parse(value) { return date }
        return try? ordinaryStyle.parse(value)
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
