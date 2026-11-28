import Foundation

enum ScreenRequest: Equatable {
    case describe
    case readText

    static func classify(_ message: String) -> ScreenRequest? {
        let words = message.lowercased()
            .replacingOccurrences(of: "’", with: "'")
            .split(whereSeparator: \.isWhitespace)
            .joined(separator: " ")
            .trimmingCharacters(in: CharacterSet(charactersIn: ".!? "))
        // Require an explicit capture request even when it includes a
        // follow-up question. Discussion, quotes and negation are inert.
        let command = words.replacingOccurrences(
            of: #"^(?:(?:hey )?maki[:,]? )?(?:please )?(?:(?:can|could|would) you )?(?:please )?"#,
            with: "", options: .regularExpression
        ).replacingOccurrences(
            of: #"(?: right now| now| for me| please)+$"#,
            with: "", options: .regularExpression
        )
        let request = command.range(of: " and tell me ").map { String(command[..<$0.lowerBound]) }
            ?? command
        switch request {
        case "read my screen", "read the screen", "read screen text", "read text on my screen",
             "read the text on my screen", "read the text from my screen":
            return .readText
        case "look at my screen", "look at the screen", "take a look at my screen", "see my screen",
             "describe my screen",
             "what's on my screen", "what is on my screen", "what do you see on my screen",
             "what can you see on my screen":
            return .describe
        default:
            return nil
        }
    }
}
