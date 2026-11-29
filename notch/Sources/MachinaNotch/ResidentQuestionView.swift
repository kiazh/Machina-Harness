import SwiftUI

struct ResidentQuestionView: View {
    let question: ResidentQuestion
    let answer: (ResidentQuestion, String?) async throws -> Void

    @State private var customAnswer = ""
    @State private var submitting = false
    @State private var failed = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(question.question)
                .font(.callout.weight(.semibold))
                .fixedSize(horizontal: false, vertical: true)
            ForEach(question.options) { option in
                Button { submit(option.label) } label: {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(option.label)
                        if !option.description.isEmpty {
                            Text(option.description)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .fixedSize(horizontal: false, vertical: true)
                }
                .buttonStyle(.bordered)
            }
            if question.allowOther {
                let text = customAnswer.trimmingCharacters(in: .whitespacesAndNewlines)
                HStack(spacing: 6) {
                    TextField("Your answer", text: $customAnswer)
                        .textFieldStyle(.roundedBorder)
                        .onSubmit {
                            if !text.isEmpty && text.unicodeScalars.count <= 4_000 { submit(text) }
                        }
                    Button("Send") { submit(text) }
                        .disabled(text.isEmpty || text.unicodeScalars.count > 4_000)
                }
            }
            if failed {
                Text("Couldn’t send your answer. Try again if the question is still open.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Button("Skip question") { submit(nil) }
                .buttonStyle(.borderless)
                .foregroundStyle(.secondary)
        }
        .disabled(submitting)
        .padding(12)
        .background(.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 12))
    }

    private func submit(_ response: String?) {
        guard !submitting else { return }
        submitting = true
        failed = false
        Task { @MainActor in
            do { try await answer(question, response) }
            catch {
                submitting = false
                failed = true
            }
        }
    }
}
