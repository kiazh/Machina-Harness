import SwiftUI

enum MascotState: String, CaseIterable {
    case idle
    case blink
    case thinking
    case processing
    case surprised
    case happy
    case waiting
    case sleeping
    case listening
}

/// The one Maki face used by the notch and the floating companion.
struct MascotView: View {
    let state: MascotState
    var size: CGFloat = 26
    var calm: Bool = false
    var lowPower: Bool = false

    var body: some View {
        MakiFace(mood: mood, size: size, calm: calm, lowPower: lowPower)
    }

    private var mood: MakiMood {
        switch state {
        case .idle, .blink: return .idle
        case .thinking, .processing: return .working
        case .surprised, .waiting: return .waiting
        case .happy: return .sharing
        case .sleeping: return .resting
        case .listening: return .listening
        }
    }
}
