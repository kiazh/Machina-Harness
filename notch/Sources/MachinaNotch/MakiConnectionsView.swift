import SwiftUI

struct McpPreset: Identifiable {
    let id: String
    let name: String
    let endpoint: String
    let detail: String
}

enum McpPresets {
    static let all: [McpPreset] = [
        McpPreset(
            id: "github",
            name: "GitHub",
            endpoint: "https://api.githubcopilot.com/mcp/",
            detail: "Repos, issues, pull requests, code search, and Actions."
        ),
        McpPreset(
            id: "notion",
            name: "Notion",
            endpoint: "https://mcp.notion.com/mcp",
            detail: "Search, read, and edit pages and databases."
        ),
        McpPreset(
            id: "linear",
            name: "Linear",
            endpoint: "https://mcp.linear.app/mcp",
            detail: "Issues, projects, cycles, and team planning."
        ),
        McpPreset(
            id: "sentry",
            name: "Sentry",
            endpoint: "https://mcp.sentry.dev/mcp",
            detail: "Errors, issues, and release context."
        ),
        McpPreset(
            id: "stripe",
            name: "Stripe",
            endpoint: "https://mcp.stripe.com",
            detail: "Customers, payments, invoices, and subscriptions."
        ),
        McpPreset(
            id: "supabase",
            name: "Supabase",
            endpoint: "https://mcp.supabase.com/mcp",
            detail: "Projects, tables, SQL, auth, and storage."
        ),
        McpPreset(
            id: "context7",
            name: "Context7",
            endpoint: "https://mcp.context7.com/mcp",
            detail: "Current library documentation for coding work."
        ),
        McpPreset(
            id: "neon",
            name: "Neon",
            endpoint: "https://mcp.neon.tech/mcp",
            detail: "Neon Postgres projects and databases."
        ),
    ]
}

struct MakiConnectionsView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    private var configuredIDs: Set<String> { Set(model.mcpServers.map(\.id)) }
    private var available: [McpPreset] { McpPresets.all.filter { !configuredIDs.contains($0.id) } }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Connections",
                detail: "MCP servers available to Maki and the harness."
            )

            if model.mcpServers.isEmpty {
                MakiEmpty.line("No MCP server is configured yet.")
            } else {
                MakiSectionLabel(text: "Configured", trailing: "\(model.mcpServers.count)")
                ForEach(Array(model.mcpServers.enumerated()), id: \.element.id) { index, server in
                    serverRow(server, index: index)
                }
            }

            MakiDivider()
            MakiSectionLabel(text: "Add a server", trailing: "\(available.count)")
            if available.isEmpty {
                MakiEmpty.line("Every built-in connection is already configured.")
            } else {
                ForEach(Array(available.enumerated()), id: \.element.id) { index, preset in
                    presetRow(preset, index: index)
                }
            }

            if let error = model.mcpError {
                Text(error)
                    .font(.system(size: 11))
                    .foregroundStyle(MakiPalette.muted)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.top, 8)
            }
            Text("Connections use OAuth or the server's own credentials. Machina never stores a token in this menu; a server that needs authorization opens its sign-in flow.")
                .font(.system(size: 11))
                .foregroundStyle(MakiPalette.tertiary)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 10)
        }
        .onAppear { model.loadMcpServers() }
    }

    private func serverRow(_ server: McpServer, index: Int) -> some View {
        HStack(alignment: .top, spacing: 10) {
            VStack(alignment: .leading, spacing: 3) {
                Text(server.label)
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(MakiPalette.text)
                Text(server.endpoint.isEmpty ? server.command : server.endpoint)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(MakiPalette.dim)
                    .lineLimit(1)
                    .truncationMode(.middle)
                if let error = server.error, !error.isEmpty {
                    Text(error)
                        .font(.system(size: 11))
                        .foregroundStyle(MakiPalette.muted)
                        .lineLimit(2)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            MakiBadge(text: server.state.replacingOccurrences(of: "_", with: " "))
            if server.isConnected {
                Button("Disconnect") {
                    model.askConfirmation(
                        title: "Disconnect \(server.label)?",
                        message: "The server stays configured; its tools become unavailable until you reconnect.",
                        confirmLabel: "Disconnect"
                    ) {
                        model.disconnectMcp(server)
                    }
                }
                .buttonStyle(MakiButtonStyle(kind: .flat))
            } else {
                Button("Connect") {
                    model.askConfirmation(
                        title: "Connect \(server.label)?",
                        message: "This opens the server's exact connection flow, including OAuth if it asks for an account.",
                        confirmLabel: "Connect"
                    ) {
                        model.connectMcp(server)
                    }
                }
                .buttonStyle(MakiButtonStyle(kind: .primary))
            }
            Button("Remove") {
                model.askConfirmation(
                    title: "Remove \(server.label)?",
                    message: "This removes the server from this installation. It does not change the remote account.",
                    confirmLabel: "Remove"
                ) {
                    model.removeMcp(server)
                }
            }
            .buttonStyle(MakiButtonStyle(kind: .danger))
        }
        .padding(.vertical, 9)
        .disabled(model.mcpBusy)
        .makiReveal(delay: 0.01 + Double(index) * 0.02)
    }

    private func presetRow(_ preset: McpPreset, index: Int) -> some View {
        HStack(alignment: .top, spacing: 10) {
            VStack(alignment: .leading, spacing: 3) {
                Text(preset.name)
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(MakiPalette.text)
                Text(preset.detail)
                    .font(.system(size: 11))
                    .foregroundStyle(MakiPalette.muted)
                    .lineLimit(2)
                Text(preset.endpoint)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(MakiPalette.dim)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Button("Add") { model.addMcpPreset(preset) }
                .buttonStyle(MakiButtonStyle(kind: .flat))
                .disabled(model.mcpBusy)
        }
        .padding(.vertical, 9)
        .makiReveal(delay: 0.01 + Double(index) * 0.02)
    }
}
