import SwiftUI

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
                                    ? MakiPalette.sageBright
                                    : line.hasPrefix("-") ? Color(hex: 0xD39A84) : MakiPalette.muted
                            )
                            .lineLimit(1)
                    }
                }
                .padding(9)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 8).fill(Color(hex: 0x181818)))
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
                .background(RoundedRectangle(cornerRadius: 8).fill(Color(hex: 0x181818)))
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
