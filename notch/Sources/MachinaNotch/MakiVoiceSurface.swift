import SwiftUI

/// The compact hold-to-talk surface. It stays small while the key is held and
/// shows real microphone level, live transcript, or an honest failure with a
/// Settings route. It never activates the panel or changes the frontmost app.
struct MakiListeningSurface: View {
    @ObservedObject var model: NotchModel
    @ObservedObject var voice: VoiceInput
    let suspended: Bool
    let close: () -> Void
    @AppStorage("maki.voice.privacyIndicator") private var privacyIndicator = true
    @AppStorage("maki.reduceMotion") private var reduceMotion = false
    @AppStorage("maki.voice.outputEnabled") private var voiceOutput = false

    private var failed: Bool { !voice.error.isEmpty }
    private var listening: Bool { voice.isRecording && !failed }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 7) {
                MakiDot(live: listening, size: 5, breathing: false)
                Text(statusLabel)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(listening ? MakiPalette.text : MakiPalette.muted)
                    .lineLimit(1)
                Spacer(minLength: 6)
                Button(action: close) {
                    MakiIcon(name: "xmark", size: 12)
                        .foregroundStyle(MakiPalette.muted)
                        .frame(width: 28, height: 28)
                }
                .buttonStyle(MakiPressButtonStyle(scale: 0.9))
                .accessibilityLabel("Dismiss listening")
            }

            HStack(alignment: .center, spacing: 11) {
                MakiMascotButton(
                    mood: listening ? .listening : (failed ? .waiting : .idle),
                    size: 52,
                    calm: failed,
                    suspended: suspended
                )
                VStack(alignment: .leading, spacing: 5) {
                    Text(voice.transcript.isEmpty ? "Say it now…" : voice.transcript)
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(MakiPalette.text)
                        .lineLimit(3)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                    MakiWaveform(
                        mood: listening ? .listening : (failed ? .waiting : .idle),
                        height: 24,
                        level: listening ? voice.level : 0,
                        calm: failed,
                        suspended: suspended
                    )
                }
            }
            .padding(.top, 5)

            if listening && privacyIndicator {
                HStack(spacing: 5) {
                    Circle().fill(MakiPalette.amber).frame(width: 6, height: 6)
                    Text("Microphone open · on-device recognition · release to send")
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(MakiPalette.muted)
                        .lineLimit(1)
                }
                .padding(.top, 4)
                .accessibilityLabel("Microphone is open for on-device dictation")
            }
            if !failed && !listening && !voice.isStarting && !voice.isFinalizing {
                Text(voiceOutput
                     ? "Replies are read locally on this Mac after you send."
                     : "Replies stay in text. Turn on local spoken replies in Settings.")
                    .font(.system(size: 10))
                    .foregroundStyle(MakiPalette.tertiary)
                    .lineLimit(2)
                    .padding(.top, 4)
            }
            if failed {
                HStack(spacing: 8) {
                    Text(voice.error)
                        .font(.system(size: 11))
                        .foregroundStyle(MakiPalette.amberSoft)
                        .lineLimit(2)
                    if voice.hasDeniedPermission {
                        Button("Settings") { voice.openPermissionSettings() }
                            .buttonStyle(MakiButtonStyle())
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.top, 6)
            }
        }
        .padding(.horizontal, 17)
        .padding(.top, 6)
        .padding(.bottom, 10)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .overlay(alignment: .top) {
            Rectangle().fill(Color(hex: 0x292929)).frame(height: 1)
        }
    }

    private var statusLabel: String {
        if failed { return "Couldn’t dictate" }
        if voice.isStarting { return "Opening microphone…" }
        if voice.isFinalizing { return "Finishing that thought…" }
        if voice.isRecording { return "Listening · release to send" }
        return reduceMotion ? "Ready to listen · reduced motion" : "Ready to listen"
    }
}
