import SwiftUI

/// Authoritative status of a review request. Machina owns the lifecycle; the
/// notch only reports what the gateway returned and never advances it locally.
enum MakiApprovalState: String {
    case pending
    case expired
    case rejected
    case consumed
    case approved
    case denied
    case failed
    case unknown

    init(_ approval: ResidentApproval) {
        switch approval.status.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "", "pending", "awaiting", "awaiting_approval", "open": self = .pending
        case "expired": self = .expired
        case "rejected", "declined": self = .rejected
        case "consumed", "used": self = .consumed
        case "approved": self = .approved
        case "denied": self = .denied
        case "failed", "error": self = .failed
        default: self = .unknown
        }
    }

    var label: String {
        switch self {
        case .pending: return "Awaiting approval"
        case .expired: return "Expired"
        case .rejected: return "Rejected"
        case .consumed: return "Already consumed"
        case .approved: return "Approved"
        case .denied: return "Declined"
        case .failed: return "Delivery failed"
        case .unknown: return "Status unavailable"
        }
    }

    var isPending: Bool { self == .pending }

    var explanation: String? {
        switch self {
        case .pending: return nil
        case .expired:
            return "This request has expired. Machina will not run it. Ask for a fresh review before approving anything."
        case .rejected:
            return "This request was rejected. No further action is needed."
        case .consumed:
            return "This exact request was already consumed. It cannot be approved a second time."
        case .approved:
            return "This request was approved and handed to Machina. Its outcome is recorded in the resident’s activity."
        case .denied:
            return "This request was declined. No external action was taken."
        case .failed:
            return "The decision could not be delivered. The original request is still held by Machina; review it again."
        case .unknown:
            return "Machina returned a status this notch does not recognise. Do not approve from this view."
        }
    }
}

extension ResidentApproval {
    /// One-line, factual description of what an approval would authorise.
    /// Derived from the reviewed operation, never from a demo assumption.
    var effectDescription: String {
        if desktopTarget != nil {
            return "Effect · Runs this one app sequence on your Mac. Machina revalidates it before each step."
        }
        if operation == "process.exec" {
            return "Effect · Runs this exact command in Maki’s workspace once."
        }
        let op = operation.lowercased()
        if op.contains("message") || op.contains("mail") || op.contains("send") {
            return "Effect · Sends one external message to the reviewed recipient. This cannot be undone."
        }
        if op.contains("file") || op.contains("write") {
            return "Effect · Writes the reviewed content at the reviewed path."
        }
        return "Effect · Allows this exact operation once, inside the reviewed scope."
    }

    /// An old review may no longer match the prepared action. We say so and
    /// ask for a new review; we never re-submit or widen the approval.
    var isStaleReview: Bool {
        guard let created = MakiDate.parse(created_at) else { return false }
        return Date().timeIntervalSince(created) > 30 * 60
    }
}

/// The exact reviewed material attached to an approval. Shared by the single
/// approval page and the approvals list in Permissions & approvals so both
/// surfaces show the same operation, target and preview.
struct MakiApprovalReview: View {
    let approval: ResidentApproval

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            content

            if let diff = approval.diffText, !diff.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(
                        Array(diff.split(separator: "\n", omittingEmptySubsequences: false).prefix(10).enumerated()),
                        id: \.offset
                    ) { _, line in
                        Text(String(line))
                            .font(.system(size: 10, design: .monospaced))
                            .foregroundStyle(
                                line.hasPrefix("+")
                                    ? MakiPalette.text
                                    : line.hasPrefix("-") ? Color(hex: 0xD39A84) : MakiPalette.muted
                            )
                            .lineLimit(1)
                    }
                }
                .padding(9)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 8).fill(Color(hex: 0x141414)))
            }

            if approval.previewTruncated {
                Text("Preview truncated by Machina. Approving covers the exact stored request, not this shortened text.")
                    .font(.system(size: 11))
                    .foregroundStyle(MakiPalette.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Text(approval.effectDescription)
                .font(.system(size: 12))
                .foregroundStyle(Color(hex: 0xD0D0D0))
                .fixedSize(horizontal: false, vertical: true)

            if approval.isStaleReview {
                Text("This review is more than 30 minutes old. If the prepared action has changed, ask Machina for a fresh review instead of approving this one.")
                    .font(.system(size: 11))
                    .foregroundStyle(Color(hex: 0xF0C9A4))
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    @ViewBuilder
    private var content: some View {
        if let target = approval.desktopTarget {
            VStack(alignment: .leading, spacing: 4) {
                Text("App · \(target.app)")
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(MakiPalette.muted)
                if let press = target.press {
                    Text(press)
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(MakiPalette.text)
                }
                ForEach(Array((target.steps ?? []).enumerated()), id: \.offset) { _, step in
                    Text(step.summary)
                        .font(.system(size: 13))
                        .foregroundStyle(Color(hex: 0xD7D7D7))
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        } else if let command = approval.command, !command.isEmpty {
            Text(command)
                .font(.system(size: 12, design: .monospaced))
                .foregroundStyle(Color(hex: 0xD7D7D7))
                .textSelection(.enabled)
                .padding(9)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 8).fill(Color(hex: 0x141414)))
        } else if let fields = reviewedFields, !fields.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(fields, id: \.0) { key, value in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(key.uppercased())
                            .font(.system(size: 10, design: .monospaced))
                            .tracking(0.8)
                            .foregroundStyle(MakiPalette.muted)
                        Text(value)
                            .font(.system(size: 13))
                            .foregroundStyle(Color(hex: 0xE0E0E0))
                            .textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
        } else if let preview = approval.previewText, !preview.isEmpty {
            Text(preview)
                .font(.system(size: 12))
                .foregroundStyle(Color(hex: 0xD7D7D7))
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        } else {
            Text("No additional reviewed content was attached to this request.")
                .font(.system(size: 12))
                .foregroundStyle(MakiPalette.muted)
        }
    }

    private var reviewedFields: [(String, String)]? {
        guard let preview = approval.previewText,
              let data = preview.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return nil }
        let wanted = [
            ("recipient", ["recipient", "to", "email", "to_email"]),
            ("subject", ["subject"]),
            ("body", ["body", "message", "content", "text"]),
        ]
        var rows: [(String, String)] = []
        for (label, keys) in wanted {
            for key in keys {
                if let value = object[key] as? String, !value.isEmpty {
                    rows.append((label, value))
                    break
                }
            }
        }
        return rows
    }
}
