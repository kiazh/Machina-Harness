import SwiftUI

struct MakiQuestionCard: View {
    @ObservedObject var model: NotchModel
    let question: ResidentQuestion

    @State private var custom = ""
    @State private var submitting = false
    @State private var failed = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            MakiSectionLabel(text: "A question from Maki")
            Text(question.question)
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(MakiPalette.text)
                .fixedSize(horizontal: false, vertical: true)

            ForEach(question.options) { option in
                Button {
                    submit(option.label)
                } label: {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(option.label)
                        if !option.description.isEmpty {
                            Text(option.description)
                                .font(.system(size: 11))
                                .foregroundStyle(MakiPalette.muted)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .buttonStyle(MakiChoiceButtonStyle())
            }

            if question.allowOther {
                let text = custom.trimmingCharacters(in: .whitespacesAndNewlines)
                HStack(spacing: 6) {
                    TextField("Your answer", text: $custom)
                        .textFieldStyle(.plain)
                        .font(.system(size: 12))
                        .foregroundStyle(MakiPalette.text)
                        .padding(8)
                        .background(RoundedRectangle(cornerRadius: 7).fill(MakiPalette.field))
                        .overlay(RoundedRectangle(cornerRadius: 7).stroke(Color(hex: 0x444444), lineWidth: 1))
                        .onSubmit {
                            if !text.isEmpty && text.unicodeScalars.count <= 4_000 { submit(text) }
                        }
                    Button("Send") { submit(text) }
                        .buttonStyle(MakiButtonStyle(kind: .primary))
                        .disabled(text.isEmpty || text.unicodeScalars.count > 4_000)
                }
            }

            HStack(spacing: 10) {
                Button("Skip") { submit(nil) }
                    .buttonStyle(MakiButtonStyle(kind: .flat))
                if failed {
                    Text("Couldn’t send that answer. Try again if the question is still open.")
                        .font(.system(size: 11))
                        .foregroundStyle(MakiPalette.muted)
                }
            }
        }
        .padding(12)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(MakiPalette.raised)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .stroke(MakiPalette.sageDim.opacity(0.5), lineWidth: 1)
        )
        .disabled(submitting)
    }

    private func submit(_ response: String?) {
        guard !submitting else { return }
        submitting = true
        failed = false
        Task { @MainActor in
            do {
                try await model.answerQuestion(question, answer: response)
            } catch {
                submitting = false
                failed = true
            }
        }
    }
}
