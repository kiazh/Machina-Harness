import SwiftUI

struct ReplyText: View {
    let text: String
    var compact = false

    var body: some View {
        Group {
            if compact {
                Text(Self.inline(Self.preview(text)))
                    .lineLimit(5)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                VStack(alignment: .leading, spacing: 10) {
                    ForEach(Array(Self.blocks(text).enumerated()), id: \.offset) { _, block in
                        switch block {
                        case .prose(let value):
                            Text(Self.inline(value))
                                .fixedSize(horizontal: false, vertical: true)
                        case .heading(let value):
                            Text(Self.inline(value))
                                .fontWeight(.semibold)
                                .fixedSize(horizontal: false, vertical: true)
                        case .code(let value):
                            ScrollView(.horizontal) {
                                Text(verbatim: value)
                                    .font(.system(size: 12, design: .monospaced))
                                    .padding(9)
                                    .fixedSize(horizontal: true, vertical: false)
                            }
                            .background(.white.opacity(0.07), in: RoundedRectangle(cornerRadius: 7))
                        }
                    }
                }
                .textSelection(.enabled)
            }
        }
    }

    enum Block {
        case prose(String)
        case heading(String)
        case code(String)
    }

    static func blocks(_ text: String) -> [Block] {
        var result: [Block] = []
        var lines: [String] = []
        var fence: String?
        func flush() {
            guard !lines.isEmpty else { return }
            let value = lines.joined(separator: "\n")
            result.append(fence == nil ? .prose(value) : .code(value))
            lines.removeAll(keepingCapacity: true)
        }

        for line in text.split(separator: "\n", omittingEmptySubsequences: false) {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if let open = fence {
                if trimmed.hasPrefix(open), trimmed.dropFirst(open.count).allSatisfy({ $0 == open.first }) {
                    flush()
                    fence = nil
                } else {
                    lines.append(String(line))
                }
                continue
            }
            if let marker = trimmed.first, marker == "`" || marker == "~" {
                let run = trimmed.prefix { $0 == marker }
                if run.count >= 3 {
                    flush()
                    fence = String(run)
                    continue
                }
            }
            if trimmed.isEmpty {
                flush()
                continue
            }
            let heading = trimmed.prefix { $0 == "#" }
            if (1...6).contains(heading.count), trimmed.dropFirst(heading.count).first == " " {
                flush()
                result.append(.heading(String(trimmed.dropFirst(heading.count + 1))))
                continue
            }
            if trimmed.hasPrefix("- ") || trimmed.hasPrefix("* ") || trimmed.hasPrefix("+ ") {
                let indent = String(line.prefix { $0 == " " || $0 == "\t" })
                lines.append(indent + "• " + trimmed.dropFirst(2))
            } else {
                lines.append(String(line))
            }
        }
        flush()
        return result
    }

    static func inline(_ value: String) -> AttributedString {
        var result = (try? AttributedString(
            markdown: value,
            options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        )) ?? AttributedString(value)
        // Show the link label as part of the reply. A model-generated link
        // must never launch an application or a website in the desktop bubble.
        result.link = nil
        return result
    }

    static func preview(_ value: String) -> String {
        let paragraphs = blocks(String(value.prefix(3_200)))
        for case .prose(let text) in paragraphs {
            return text.count > 600 ? String(text.prefix(599)) + "…" : text
        }
        if let first = paragraphs.first, case .heading(let title) = first { return title }
        return paragraphs.isEmpty ? "" : "Code in the full reply"
    }
}
