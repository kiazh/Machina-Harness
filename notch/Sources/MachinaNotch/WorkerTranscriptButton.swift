import SwiftUI

struct WorkerTranscriptButton: View {
    let sessionID: String
    @State private var replies: [ResidentHistoryEntry]?
    @State private var failed = false
    @State private var loading = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Button(replies == nil ? "Show work" : "Hide work") {
                if replies != nil {
                    replies = nil
                    return
                }
                loading = true
                failed = false
                Task { @MainActor in
                    defer { loading = false }
                    do {
                        let history = try await GatewayClient().history(sessionId: sessionID, limit: 12)
                        replies = Array(history.filter { $0.role == "assistant" }.reversed())
                    } catch {
                        failed = true
                    }
                }
            }
            .buttonStyle(MakiButtonStyle(kind: .secondary, compact: true))
            .disabled(loading)
            if loading {
                Text("Loading work…").font(.system(size: 12))
            } else if failed {
                Text("Worker history is unavailable.").font(.system(size: 12))
            } else if let replies {
                if replies.isEmpty {
                    Text("The worker hasn’t saved a response yet.").font(.system(size: 12))
                }
                ForEach(replies, id: \.id) { reply in
                    Text(verbatim: reply.content)
                        .font(.system(size: 13))
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
    }
}
