import SwiftUI

/// Shows the exact authority already granted to Maki and lets the operator revoke it.
struct ResidentAccessView: View {
    let grants: [ResidentGrant]
    let revoke: (String) async throws -> Bool

    @State private var pending: Set<String> = []
    @State private var removed: Set<String> = []
    @State private var feedback: String?

    var body: some View {
        DisclosureGroup("Granted access") {
            VStack(alignment: .leading, spacing: 12) {
                let active = grants.filter { !removed.contains($0.id) }
                if active.isEmpty {
                    Text("No active grants")
                        .font(.subheadline)
                }
                ForEach(active) { grant in
                    VStack(alignment: .leading, spacing: 5) {
                        HStack(alignment: .top) {
                            Text(grant.reason.isEmpty ? "Resident grant" : grant.reason)
                                .font(.subheadline.weight(.medium))
                            Spacer()
                            Button("Revoke", role: .destructive) { remove(grant.id) }
                                .disabled(pending.contains(grant.id))
                        }
                        if let scope = grant.scope {
                            Text((scope.operations ?? []).joined(separator: ", "))
                                .font(.caption)
                                .textSelection(.enabled)
                            if scope.workers == true {
                                Text("Includes assigned workers").font(.caption)
                            }
                            if let targets = scope.targets, !targets.isEmpty {
                                Text(targets.joined(separator: "\n"))
                                    .font(.caption.monospaced())
                                    .textSelection(.enabled)
                            }
                        }
                        if let limit = grant.maxActions {
                            Text("\(max(0, limit - grant.actionsUsed)) actions remaining")
                                .font(.caption)
                        }
                        if let date = grant.expiresAt.flatMap(Self.expiration) {
                            Label {
                                Text(date.formatted(date: .abbreviated, time: .shortened))
                            } icon: {
                                Image(systemName: "clock")
                            }
                            .font(.caption)
                            .accessibilityLabel("Expires \(date.formatted())")
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                if let feedback {
                    Text(feedback).font(.caption)
                }
            }
            .padding(.top, 10)
        }
    }

    private func remove(_ id: String) {
        guard pending.insert(id).inserted else { return }
        feedback = nil
        Task { @MainActor in
            defer { pending.remove(id) }
            do {
                feedback = try await revoke(id) ? "Access revoked." : "This grant is already inactive."
                removed.insert(id)
            } catch {
                feedback = "Could not revoke this grant. Try again."
            }
        }
    }

    private static func expiration(_ value: String) -> Date? {
        let format = ISO8601DateFormatter()
        format.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = format.date(from: value) { return date }
        format.formatOptions = [.withInternetDateTime]
        return format.date(from: value)
    }
}
