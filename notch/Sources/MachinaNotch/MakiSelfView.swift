import SwiftUI

struct MakiSelfView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    @State private var name = ""
    @State private var role = ""
    @State private var values = ""
    @State private var traits: [String: Double] = [:]
    @State private var loaded = false
    @State private var savingIdentity = false
    @State private var savingTraits = false
    @State private var error: String?

    private var selfModel: ResidentSelf? { model.residentSelf }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Maki’s self",
                detail: "A durable, operator-correctable model of identity, traits and interests."
            )
            if let selfModel {
                identityCard
                if let voice = selfModel.voice, !voice.isEmpty {
                    voiceCard(voice)
                }
                traitsCard(selfModel)
                reflectionCard(selfModel)
                MakiEntry(
                    title: "Interests",
                    description: "Inspect strength, evidence and correction for each interest.",
                    action: { actions.go(.interests) }
                )
                if let error {
                    Text(error)
                        .font(.system(size: 12))
                        .foregroundStyle(Color(hex: 0xD39A84))
                        .padding(.top, 10)
                }
                Text("Identity and traits are operator-owned. Maki writes his own voice, interests and opinions from real personal work; none of it changes authority or identity.")
                    .font(.system(size: 12))
                    .foregroundStyle(MakiPalette.muted)
                    .padding(.top, 14)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                MakiEmpty.line("The resident has not returned a self-model yet.")
            }
        }
        .onAppear(perform: load)
    }

    private var identityCard: some View {
        MakiCard {
            VStack(alignment: .leading, spacing: 9) {
                Text("Identity")
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(MakiPalette.text)
                labeledField("Name", text: $name)
                labeledField("Role", text: $role)
                labeledField("Values (comma separated)", text: $values)
                HStack {
                    Spacer()
                    Button(savingIdentity ? "Saving…" : "Save identity") { saveIdentity() }
                        .buttonStyle(MakiButtonStyle(kind: .primary))
                        .disabled(savingIdentity || name.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
        }
    }

    private func voiceCard(_ voice: String) -> some View {
        MakiCard {
            VStack(alignment: .leading, spacing: 6) {
                Text("Voice")
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(MakiPalette.text)
                Text(voice)
                    .font(.system(size: 13))
                    .foregroundStyle(Color(hex: 0xD7D7D7))
                    .lineSpacing(3)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                Text("Written by Maki from personal work. It can change as he does.")
                    .font(MakiType.caption)
                    .foregroundStyle(MakiPalette.muted)
            }
        }
        .padding(.top, 10)
    }

    private func traitsCard(_ selfModel: ResidentSelf) -> some View {
        MakiCard {
            VStack(alignment: .leading, spacing: 9) {
                HStack {
                    Text("Traits")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(MakiPalette.text)
                    Spacer()
                    Button(savingTraits ? "Saving…" : "Save traits") { saveTraits() }
                        .buttonStyle(MakiButtonStyle())
                        .disabled(savingTraits || traits.isEmpty)
                }
                ForEach(traitKeys(selfModel), id: \.self) { key in
                    VStack(spacing: 4) {
                        HStack {
                            Text(key.capitalized)
                                .font(.system(size: 13))
                                .foregroundStyle(Color(hex: 0xD7D7D7))
                            Spacer()
                            Text(String(format: "%.2f", traits[key] ?? 0))
                                .font(MakiType.caption)
                                .monospacedDigit()
                                .foregroundStyle(MakiPalette.muted)
                        }
                        Slider(
                            value: Binding(
                                get: { traits[key] ?? 0 },
                                set: { traits[key] = $0 }
                            ),
                            in: 0...1
                        )
                        .tint(MakiPalette.accent)
                    }
                    .padding(.vertical, 2)
                }
                if traits.isEmpty {
                    Text("No traits recorded.")
                        .font(.system(size: 12))
                        .foregroundStyle(MakiPalette.muted)
                }
            }
        }
        .padding(.top, 10)
    }

    private func reflectionCard(_ selfModel: ResidentSelf) -> some View {
        MakiCard {
            VStack(alignment: .leading, spacing: 5) {
                HStack {
                    Text("Reflection")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(MakiPalette.text)
                    Spacer()
                    if selfModel.reflectionDue == true {
                        Text("due")
                            .font(MakiType.caption)
                            .foregroundStyle(MakiPalette.text)
                    }
                }
                if let reflection = selfModel.reflection {
                    Text(reflectionLine(reflection))
                        .font(.system(size: 12))
                        .foregroundStyle(Color(hex: 0xBDBDBD))
                        .fixedSize(horizontal: false, vertical: true)
                    if let last = MakiDate.relative(reflection.lastReflectedAt) {
                        Text("Last reflection \(last)")
                            .font(MakiType.caption)
                            .monospacedDigit()
                            .foregroundStyle(MakiPalette.muted)
                    }
                } else {
                    Text("No reflection cadence recorded yet.")
                        .font(.system(size: 12))
                        .foregroundStyle(MakiPalette.muted)
                }
            }
        }
        .padding(.top, 10)
    }

    private func labeledField(_ title: String, text: Binding<String>) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title)
                .font(.system(size: 11))
                .foregroundStyle(MakiPalette.muted)
            TextField("", text: text)
                .textFieldStyle(.plain)
                .font(.system(size: 13))
                .foregroundStyle(MakiPalette.text)
                .padding(9)
                .background(RoundedRectangle(cornerRadius: 7).fill(MakiPalette.field))
                .overlay(RoundedRectangle(cornerRadius: 7).stroke(Color(hex: 0x444444), lineWidth: 1))
        }
    }

    private func load() {
        guard !loaded, let selfModel else { return }
        name = selfModel.identity?.name ?? "Maki"
        role = selfModel.identity?.role ?? ""
        values = (selfModel.identity?.values ?? []).joined(separator: ", ")
        traits = selfModel.traits ?? [:]
        loaded = true
    }

    private func traitKeys(_ selfModel: ResidentSelf) -> [String] {
        let known = (selfModel.traits ?? [:]).keys.sorted()
        return known.isEmpty ? traits.keys.sorted() : known
    }

    private func reflectionLine(_ reflection: ResidentSelf.Reflection) -> String {
        let completed = reflection.completedCycles ?? 0
        let started = reflection.startedProjects ?? 0
        let finished = reflection.finishedProjects ?? 0
        let abandoned = reflection.abandonedProjects ?? 0
        return "\(completed) completed cycles · \(started) projects started · \(finished) finished · \(abandoned) set aside"
    }

    private func saveIdentity() {
        guard !savingIdentity else { return }
        savingIdentity = true
        error = nil
        let parsed = values
            .split(separator: ",")
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
        let trimmedRole = role.trimmingCharacters(in: .whitespaces)
        Task { @MainActor in
            defer { savingIdentity = false }
            do {
                try await model.updateSelf(
                    name: name.trimmingCharacters(in: .whitespaces),
                    role: trimmedRole.isEmpty ? nil : trimmedRole,
                    values: parsed
                )
            } catch {
                self.error = "That identity correction wasn’t saved."
            }
        }
    }

    private func saveTraits() {
        guard !savingTraits else { return }
        savingTraits = true
        error = nil
        Task { @MainActor in
            defer { savingTraits = false }
            do {
                try await model.updateSelf(traits: traits)
            } catch {
                self.error = "Those trait corrections weren’t saved."
            }
        }
    }
}
