import SwiftUI

@MainActor
struct PersonalProjectControls: View {
    @ObservedObject var model: NotchModel
    let project: ResidentLife.Project

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                if project.status == "active" {
                    Button("Mark finished") { model.updatePersonalProject(project, status: "finished") }
                    Button("Set aside") { model.updatePersonalProject(project, status: "abandoned") }
                } else {
                    Button("Reopen project") { model.updatePersonalProject(project, status: "active") }
                }
                if model.changingPersonalProjectID == project.id {
                    ProgressView().controlSize(.small).accessibilityLabel("Updating project")
                }
            }
            .disabled(!model.canUpdatePersonalProject)

            if let message = model.personalProjectError(project.id) {
                Text(message)
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}
