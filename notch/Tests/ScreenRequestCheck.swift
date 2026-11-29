import Foundation

enum ScreenRequestCheck {
    static func run() {
        let captures: [(String, ScreenRequest)] = [
            ("Can you see what’s on my screen right now?", .describe),
            ("Maki, take a look at the screen, then click the green button.", .describe),
            ("Look at my screen and check the selected tab.", .describe),
            ("Could you read what’s on my screen for me?", .readText),
            ("Read the text on my screen and tell me which window is active.", .readText),
        ]
        for (phrase, expected) in captures {
            precondition(ScreenRequest.classify(phrase) == expected, "Missed an explicit request: \(phrase)")
        }
        let discussions = [
            "Don’t look at my screen.",
            "How do I make Maki look at my screen?",
            "Can you see my screen if I enable the permission?",
            "\"Look at my screen\" is an example.",
            "Read the text on my screen only when I say go.",
        ]
        for phrase in discussions {
            precondition(ScreenRequest.classify(phrase) == nil, "Unexpected capture: \(phrase)")
        }
        print("Explicit screen requests, follow-up actions, and non-capture phrases passed.")
    }
}
