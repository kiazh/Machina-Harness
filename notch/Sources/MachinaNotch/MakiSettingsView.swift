import AppKit
import SwiftUI

struct MakiSettingsView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    @AppStorage(ActivityNotices.quietKey) private var quietHours = true
    @AppStorage("maki.screenPreview") private var screenPreview = false
    @AppStorage("maki.reduceMotion") private var reduceMotion = false
    @AppStorage("maki.widget.nowPlaying") private var showNowPlaying = true
    @AppStorage("maki.widget.suggestions") private var showSuggestedTasks = true
    @AppStorage("maki.widget.calendar") private var showCalendar = false
    @AppStorage("maki.voiceShortcut.keyCode") private var shortcutKeyCode = 10
    @AppStorage("maki.voiceShortcut.modifiers") private var shortcutModifiers = 256
    @AppStorage("maki.voice.outputEnabled") private var voiceOutputEnabled = false
    @AppStorage("maki.voice.privacyIndicator") private var voicePrivacyIndicator = true

    @StateObject private var access = MakiSystemAccess()
    @StateObject private var shortcut = GlobalVoiceShortcut.shared

    @State private var budget: Double = 0
    @State private var tokenBudget: Double = 0
    @State private var intervalMinutes: Int = 15
    @State private var loaded = false

    private var life: ResidentLife? { model.status?.life }
    private var paused: Bool { model.status?.profile.paused == true }
    private var canEdit: Bool { model.connection == "live" && life != nil }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Settings",
                detail: "You control how Maki operates."
            )

            heading("Connections")

            fieldRow(
                title: "MCP servers",
                detail: "Add GitHub, Notion, Linear, Sentry, Stripe, Supabase, Context7, Neon, and any configured server."
            ) {
                Button("Manage") { actions.go(.connections) }
                    .buttonStyle(MakiButtonStyle())
            }

            heading("Autonomy")

            fieldRow(
                title: "Reported authority",
                detail: "Machina owns the resident’s autonomy mode. This notch can change budgets and cadence, not widen authority."
            ) {
                Text((model.status?.profile.autonomyMode ?? "unknown").capitalized)
                    .font(MakiType.caption)
                    .foregroundStyle(MakiPalette.muted)
            }

            fieldRow(
                title: "Independent activity",
                detail: life?.enabled == true
                    ? "Allow personal exploration and scheduled activity."
                    : "Personal exploration is off."
            ) {
                Toggle("", isOn: Binding(
                    get: { life?.enabled == true },
                    set: { _ in
                        guard model.canToggleIndependentActivity else { return }
                        model.toggleIndependentActivity()
                    }
                ))
                .labelsHidden()
                .toggleStyle(.switch)
                .tint(MakiPalette.accent)
                .controlSize(.small)
                .disabled(!model.canToggleIndependentActivity)
            }

            fieldRow(
                title: "Daily spending limit",
                detail: "Maximum daily autonomous spend · currently \(dollars(life?.dailyCostMicros))."
            ) {
                HStack(spacing: 5) {
                    Text("$")
                        .font(MakiType.label)
                        .monospacedDigit()
                        .foregroundStyle(MakiPalette.muted)
                    TextField("", value: $budget, format: .number.precision(.fractionLength(2)))
                        .textFieldStyle(.plain)
                        .font(MakiType.label)
                        .monospacedDigit()
                        .frame(width: 58)
                        .onSubmit(saveBudget)
                    Button("Set", action: saveBudget)
                        .buttonStyle(MakiButtonStyle())
                        .disabled(!canEdit || model.savingLife)
                }
            }

            fieldRow(
                title: "Daily token budget",
                detail: "Maximum daily autonomous tokens · currently \(formattedTokens(life?.dailyTokens))."
            ) {
                TextField("", value: $tokenBudget, format: .number)
                    .textFieldStyle(.plain)
                    .font(MakiType.label)
                    .monospacedDigit()
                    .frame(width: 70)
                    .onSubmit(saveTokenBudget)
                Button("Set", action: saveTokenBudget)
                    .buttonStyle(MakiButtonStyle())
                    .disabled(!canEdit || model.savingLife)
            }

            fieldRow(
                title: "Activity interval",
                detail: "Minimum time between autonomous cycles."
            ) {
                Picker("", selection: $intervalMinutes) {
                    ForEach(intervalOptions, id: \.self) { minutes in
                        Text("\(minutes) min").tag(minutes)
                    }
                }
                .labelsHidden()
                .pickerStyle(.menu)
                .frame(width: 105)
                .disabled(!canEdit || model.savingLife)
                .onChange(of: intervalMinutes) { _, value in
                    guard loaded, canEdit,
                          value * 60 != (life?.intervalSeconds ?? 0) else { return }
                    model.updateLifeConfig(intervalSeconds: value * 60)
                }
            }

            MakiDivider()
            heading("Access")
            MakiEntry(
                title: "Permissions & approvals",
                description: "\(model.approvals.count) awaiting · \(model.status?.grants.count ?? 0) standing grant\(model.status?.grants.count == 1 ? "" : "s") · macOS access.",
                badge: model.approvals.isEmpty ? nil : "\(model.approvals.count) waiting",
                badgeWarn: !model.approvals.isEmpty,
                index: 0,
                action: { actions.go(.permissions) }
            )
            MakiEntry(
                title: "Research inspector",
                description: "Inspect the recorded self-model and recent transitions.",
                index: 1,
                action: { actions.go(.inspector) }
            )

            fieldRow(
                title: "Allowed network",
                detail: "Managed by Machina’s permission broker. This notch cannot grant or widen network access."
            ) {
                Text("Managed")
                    .font(MakiType.caption)
                    .foregroundStyle(MakiPalette.muted)
            }

            MakiDivider()
            heading("macOS access")
            HStack(spacing: 8) {
                Text("Live permission state reported by macOS.")
                    .font(.system(size: 12))
                    .foregroundStyle(MakiPalette.muted)
                Spacer(minLength: 6)
                Button("Refresh") { access.refresh() }
                    .buttonStyle(MakiButtonStyle(kind: .flat))
                    .font(.system(size: 11))
            }
            ForEach(MakiSystemAccess.Kind.allCases) { kind in
                let status = access.status(kind)
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(kind.title)
                        .font(.system(size: 13))
                        .foregroundStyle(MakiPalette.text)
                    Spacer(minLength: 6)
                    Text(status.label)
                        .font(MakiType.caption)
                        .foregroundStyle(
                            status == .granted ? MakiPalette.text : MakiPalette.muted
                        )
                    Button(status == .notRequested ? "Request" : "Settings") {
                        if status == .notRequested {
                            access.request(kind)
                        } else {
                            access.openSettings(kind)
                        }
                    }
                    .buttonStyle(MakiButtonStyle(kind: .flat))
                    .font(.system(size: 11))
                }
                .padding(.vertical, 8)
                .overlay(alignment: .bottom) {
                    Rectangle().fill(Color(hex: 0x2D2D2D)).frame(height: 1)
                }
            }
            Text("A rebuilt bundle is a new app identity to macOS. If a permission reads off, open Privacy & Security and add this copy.")
                .font(.system(size: 11))
                .foregroundStyle(MakiPalette.tertiary)
                .padding(.top, 8)
                .fixedSize(horizontal: false, vertical: true)

            MakiDivider()
            heading("Hold to talk")
            fieldRow(
                title: "Listening shortcut",
                detail: "Press and hold to dictate; release to send. The frontmost app stays active."
            ) {
                Picker("", selection: Binding(
                    get: {
                        VoiceShortcutBinding.presets.firstIndex {
                            Int($0.keyCode) == shortcutKeyCode && Int($0.modifiers) == shortcutModifiers
                        } ?? 0
                    },
                    set: { index in
                        let binding = VoiceShortcutBinding.presets[index]
                        binding.persist()
                        shortcut.restart()
                    }
                )) {
                    ForEach(Array(VoiceShortcutBinding.presets.indices), id: \.self) { index in
                        Text(VoiceShortcutBinding.presets[index].label)
                            .tag(index)
                    }
                }
                .labelsHidden()
                .pickerStyle(.menu)
                .frame(width: 140)
            }
            Text(shortcut.status.summary)
                .font(MakiType.caption)
                .foregroundStyle(
                    shortcut.status.active == nil ? MakiPalette.amberSoft : MakiPalette.muted
                )
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 4)
            toggleRow(
                "Speak replies locally",
                detail: voiceOutputEnabled
                    ? "Maki reads replies aloud on this Mac with the local system voice. Text stays visible; audio is never recorded or uploaded."
                    : "Off. Maki replies in text. Turn on to read replies with the local system voice.",
                isOn: $voiceOutputEnabled
            )
            toggleRow(
                "Privacy indicator while listening",
                detail: voicePrivacyIndicator
                    ? "Shows a microphone-open indicator and on-device recognition note whenever dictation is active."
                    : "The microphone still only opens while you hold or tap dictation.",
                isOn: $voicePrivacyIndicator
            )

            MakiDivider()
            heading("Now page")
            toggleRow(
                "Now Playing",
                detail: "Show what is actually playing, with real transport controls.",
                isOn: $showNowPlaying
            )
            toggleRow(
                "Suggested tasks",
                detail: "Show a few next steps drawn from current goals, projects and work.",
                isOn: $showSuggestedTasks
            )
            toggleRow(
                "Calendar",
                detail: "Show the next events from your macOS calendars. Off by default.",
                isOn: $showCalendar
            )
            fieldRow(
                title: "Google Calendar",
                detail: "Add Google → enable Calendars in Internet Accounts. Google events appear with your Mac calendars."
            ) {
                Button("Open Internet Accounts") { MakiLinks.openInternetAccounts() }
                    .buttonStyle(MakiButtonStyle())
            }

            MakiDivider()
            heading("Attention & privacy")
            toggleRow(
                "Quiet mode",
                detail: "Suppress local activity notifications during the quiet window. Initiative readiness stays server-owned.",
                isOn: $quietHours
            )
            fieldRow(
                title: "Proactive notifications",
                detail: model.activityNoticesDenied
                    ? "macOS notification permission is denied. Toggle to open Settings."
                    : "Let Maki announce meaningful discoveries."
            ) {
                Toggle("", isOn: Binding(
                    get: { model.activityNoticesEnabled },
                    set: { _ in model.toggleActivityNotices() }
                ))
                .labelsHidden()
                .toggleStyle(.switch)
                .tint(MakiPalette.accent)
                .controlSize(.small)
            }
            toggleRow(
                "Screen preview",
                detail: "Show the last captured screen in Live activity. Capture still only happens when you ask.",
                isOn: $screenPreview
            )
            toggleRow("Reduce motion", detail: "Limit ambient face, waveform and page motion.", isOn: $reduceMotion)
            toggleRow("Sound effects", detail: "Quiet chimes for replies, approvals and sharing.", isOn: Binding(
                get: { !model.muted },
                set: { _ in model.toggleMute() }
            ))

            MakiDivider()
            heading("Control")
            HStack(spacing: 8) {
                Button(paused ? "Resume Maki" : "Suspend Maki") {
                    model.toggleHeartbeat()
                }
                .buttonStyle(MakiButtonStyle(kind: .primary))
                .disabled(!model.canToggleHeartbeat || model.killing)

                Button("Suspend & revoke grants") { confirmKill() }
                    .buttonStyle(MakiButtonStyle(kind: .danger))
                    .disabled(model.killing || model.connection != "live")
                Spacer(minLength: 0)
            }
            .padding(.vertical, 12)

            if model.killing {
                Text("Suspending Maki…")
                    .font(.system(size: 12))
                    .foregroundStyle(MakiPalette.muted)
            }
            if model.connection != "live" {
                Text("Some controls are unavailable while Maki is reconnecting. macOS permissions and local display preferences remain available.")
                    .font(.system(size: 12))
                    .foregroundStyle(MakiPalette.muted)
                    .padding(.top, 4)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Text("Authority changes go through Machina. Display preferences, quiet mode and screen preview are local to this notch.")
                .font(.system(size: 12))
                .foregroundStyle(MakiPalette.muted)
                .padding(.top, 4)
                .fixedSize(horizontal: false, vertical: true)

            MakiDisclosure(title: "What stays local?") {
                VStack(alignment: .leading, spacing: 7) {
                    Text("Quiet mode, screen preview, reduce motion and sound effects are stored by this notch.")
                    Text("Autonomy, grants, approvals and memory stay with the resident gateway.")
                }
                .font(.system(size: 12))
                .foregroundStyle(MakiPalette.muted)
                .fixedSize(horizontal: false, vertical: true)
            }
            .padding(.top, 6)
        }
        .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: model.approvals.count)
        .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: life?.enabled)
        .onAppear {
            loadValues()
            access.refresh()
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            access.refresh()
        }
        .onChange(of: life?.dailyCostMicros) { _, _ in loadValues() }
        .onChange(of: life?.intervalSeconds) { _, _ in loadValues() }
    }

    private func confirmKill() {
        model.askConfirmation(
            title: "Suspend Maki and revoke grants?",
            message: "This pauses autonomous activity, fences running workers and revokes active grants. You can resume Maki afterwards.",
            confirmLabel: "Suspend & revoke"
        ) {
            model.killResident()
        }
    }

    private var intervalOptions: [Int] {
        var options = [5, 15, 30, 60]
        if !options.contains(intervalMinutes) { options.append(intervalMinutes) }
        return options.sorted()
    }

    private func loadValues() {
        guard let life else { return }
        budget = Double(life.dailyCostMicros ?? 0) / 1_000_000
        tokenBudget = Double(life.dailyTokens ?? 0)
        intervalMinutes = max(5, (life.intervalSeconds ?? 900) / 60)
        loaded = true
    }

    private func saveBudget() {
        guard canEdit else { return }
        let clamped = max(0, min(10, budget))
        budget = clamped
        model.updateLifeConfig(dailyCostMicros: Int(clamped * 1_000_000))
    }

    private func saveTokenBudget() {
        guard canEdit else { return }
        let clamped = max(0, min(2_000_000, tokenBudget))
        tokenBudget = clamped
        model.updateLifeConfig(dailyTokens: Int(clamped))
    }

    private func dollars(_ micros: Int?) -> String {
        String(format: "$%.2f", Double(micros ?? 0) / 1_000_000)
    }

    private func formattedTokens(_ tokens: Int?) -> String {
        guard let tokens else { return "unknown" }
        return NumberFormatter.localizedString(from: NSNumber(value: tokens), number: .decimal)
    }

    private func heading(_ text: String) -> some View {
        Text(text)
            .font(.system(size: 15, weight: .semibold))
            .foregroundStyle(MakiPalette.text)
            .padding(.bottom, 4)
            .makiReveal(delay: 0.015)
    }

    private func fieldRow<Content: View>(
        title: String, detail: String, @ViewBuilder content: () -> Content
    ) -> some View {
        HStack(alignment: .center, spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Text(title)
                    .font(.system(size: 14))
                    .foregroundStyle(MakiPalette.text)
                Text(detail)
                    .font(.system(size: 12))
                    .foregroundStyle(MakiPalette.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            content()
        }
        .padding(.vertical, 12)
        .overlay(alignment: .bottom) {
            Rectangle().fill(Color(hex: 0x2D2D2D)).frame(height: 1)
        }
    }

    private func toggleRow(_ title: String, detail: String, isOn: Binding<Bool>) -> some View {
        fieldRow(title: title, detail: detail) {
            Toggle("", isOn: isOn)
                .labelsHidden()
                .toggleStyle(.switch)
                .tint(MakiPalette.accent)
                .controlSize(.small)
                .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: isOn.wrappedValue)
        }
    }
}
