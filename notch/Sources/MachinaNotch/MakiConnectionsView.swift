import SwiftUI

enum McpPresetAuth {
    /// OAuth with browser approval and dynamic client registration.
    case oauth
    /// A personal access token or API key the user supplies.
    case token
    /// No account or token is required.
    case none
}

struct McpPreset: Identifiable {
    let id: String
    let name: String
    let endpoint: String
    let detail: String
    let logoURL: String?
    let symbol: String
    var auth: McpPresetAuth = .oauth
    var tokenHint: String?
}

enum McpPresets {
    static let all: [McpPreset] = [
        McpPreset(
            id: "github",
            name: "GitHub",
            endpoint: "https://api.githubcopilot.com/mcp/",
            detail: "Repos, issues, pull requests, code search.",
            logoURL: "https://www.google.com/s2/favicons?domain=github.com&sz=64",
            symbol: "chevron.left.forwardslash.chevron.right",
            auth: .token,
            tokenHint: "github_pat_… or ghp_…"
        ),
        McpPreset(
            id: "notion",
            name: "Notion",
            endpoint: "https://mcp.notion.com/mcp",
            detail: "Search, read, and edit pages and databases.",
            logoURL: "https://www.google.com/s2/favicons?domain=notion.so&sz=64",
            symbol: "doc.text"
        ),
        McpPreset(
            id: "linear",
            name: "Linear",
            endpoint: "https://mcp.linear.app/mcp",
            detail: "Issues, projects, cycles, and planning.",
            logoURL: "https://www.google.com/s2/favicons?domain=linear.app&sz=64",
            symbol: "square.stack.3d.up"
        ),
        McpPreset(
            id: "sentry",
            name: "Sentry",
            endpoint: "https://mcp.sentry.dev/mcp",
            detail: "Errors, issues, and release context.",
            logoURL: "https://www.google.com/s2/favicons?domain=sentry.io&sz=64",
            symbol: "exclamationmark.triangle"
        ),
        McpPreset(
            id: "stripe",
            name: "Stripe",
            endpoint: "https://mcp.stripe.com",
            detail: "Customers, payments, invoices, billing.",
            logoURL: "https://www.google.com/s2/favicons?domain=stripe.com&sz=64",
            symbol: "creditcard"
        ),
        McpPreset(
            id: "supabase",
            name: "Supabase",
            endpoint: "https://mcp.supabase.com/mcp",
            detail: "Projects, tables, SQL, auth, storage.",
            logoURL: "https://www.google.com/s2/favicons?domain=supabase.com&sz=64",
            symbol: "cylinder.split.1x2"
        ),
        McpPreset(
            id: "context7",
            name: "Context7",
            endpoint: "https://mcp.context7.com/mcp",
            detail: "Current library documentation for code.",
            logoURL: "https://www.google.com/s2/favicons?domain=context7.com&sz=64",
            symbol: "book.closed",
            auth: .none
        ),
        McpPreset(
            id: "neon",
            name: "Neon",
            endpoint: "https://mcp.neon.tech/mcp",
            detail: "Neon Postgres projects and databases.",
            logoURL: "https://www.google.com/s2/favicons?domain=neon.tech&sz=64",
            symbol: "cylinder"
        ),
        McpPreset(
            id: "atlassian",
            name: "Atlassian",
            endpoint: "https://mcp.atlassian.com/v2/mcp",
            detail: "Jira, Confluence, Bitbucket, Loom.",
            logoURL: "https://www.google.com/s2/favicons?domain=atlassian.com&sz=64",
            symbol: "list.bullet.rectangle"
        ),
        McpPreset(
            id: "airtable",
            name: "Airtable",
            endpoint: "https://mcp.airtable.com/mcp",
            detail: "Bases, records, views, and schemas.",
            logoURL: "https://www.google.com/s2/favicons?domain=airtable.com&sz=64",
            symbol: "tablecells"
        ),
        McpPreset(
            id: "canva",
            name: "Canva",
            endpoint: "https://mcp.canva.com/mcp",
            detail: "Designs, assets, exports, and comments.",
            logoURL: "https://www.google.com/s2/favicons?domain=canva.com&sz=64",
            symbol: "paintpalette"
        ),
        McpPreset(
            id: "railway",
            name: "Railway",
            endpoint: "https://mcp.railway.com",
            detail: "Projects, deploys, environments, variables.",
            logoURL: "https://www.google.com/s2/favicons?domain=railway.com&sz=64",
            symbol: "train.side.front.car"
        ),
    ]
}

struct MakiConnectionsView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    private let columns = [
        GridItem(.flexible(), spacing: 10),
        GridItem(.flexible(), spacing: 10),
    ]

    private var configuredIDs: Set<String> { Set(model.mcpServers.map(\.id)) }
    private var available: [McpPreset] {
        McpPresets.all.filter { !configuredIDs.contains($0.id) && $0.auth != .token }
    }
    private var terminalOnly: [McpPreset] {
        McpPresets.all.filter { !configuredIDs.contains($0.id) && $0.auth == .token }
    }
    private var connected: [McpServer] { model.mcpServers.filter(\.isConnected) }
    private var needsAttention: [McpServer] {
        model.mcpServers.filter {
            !$0.isConnected && ($0.state == "error" || $0.state == "auth_required")
        }
    }
    private var notConnected: [McpServer] {
        let attention = Set(needsAttention.map(\.id))
        return model.mcpServers.filter { !$0.isConnected && !attention.contains($0.id) }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Connections",
                detail: "Apps and MCP servers available to Maki."
            )

            if !connected.isEmpty {
                MakiSectionLabel(text: "Connected", trailing: "\(connected.count)")
                LazyVGrid(columns: columns, spacing: 10) {
                    ForEach(Array(connected.enumerated()), id: \.element.id) { index, server in
                        serverCard(server, index: index)
                    }
                }
            }

            if !needsAttention.isEmpty {
                MakiSectionLabel(text: "Needs attention", trailing: "\(needsAttention.count)")
                LazyVGrid(columns: columns, spacing: 10) {
                    ForEach(Array(needsAttention.enumerated()), id: \.element.id) { index, server in
                        serverCard(server, index: index)
                    }
                }
            }

            if !notConnected.isEmpty {
                MakiSectionLabel(text: "Not connected", trailing: "\(notConnected.count)")
                LazyVGrid(columns: columns, spacing: 10) {
                    ForEach(Array(notConnected.enumerated()), id: \.element.id) { index, server in
                        serverCard(server, index: index)
                    }
                }
            }

            MakiDivider()
            MakiSectionLabel(text: "Add", trailing: "\(available.count)")
            if available.isEmpty {
                MakiEmpty.line("Every built-in connection is already configured.")
            } else {
                LazyVGrid(columns: columns, spacing: 10) {
                    ForEach(Array(available.enumerated()), id: \.element.id) { index, preset in
                        presetCard(preset, index: index)
                    }
                }
            }
            if !terminalOnly.isEmpty {
                Text(
                    terminalOnly
                        .map { "\($0.name) needs a personal access token. Add it with /mcp in the terminal." }
                        .joined(separator: "\n")
                )
                .font(.system(size: 10))
                .foregroundStyle(MakiPalette.tertiary)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 6)
            }

            if let status = model.mcpStatus {
                HStack(alignment: .top, spacing: 8) {
                    ProgressView()
                        .controlSize(.small)
                        .tint(MakiPalette.text)
                    Text(status)
                        .font(.system(size: 11))
                        .foregroundStyle(MakiPalette.text)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    if model.mcpCanCancel {
                        Button("Cancel") { model.cancelMcpOAuth() }
                            .buttonStyle(MakiButtonStyle(kind: .flat))
                    }
                }
                .padding(.top, 8)
            }

            if let error = model.mcpError {
                Text(error)
                    .font(.system(size: 11))
                    .foregroundStyle(MakiPalette.muted)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.top, 8)
            }
            Text("Connect opens the server's own OAuth or credential flow. Machina never stores a token in this menu.")
                .font(.system(size: 11))
                .foregroundStyle(MakiPalette.tertiary)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 10)
        }
        .onAppear { model.loadMcpServers() }
    }

    private func cardHeader(
        name: String,
        logoURL: String?,
        symbol: String,
        badge: String? = nil,
        warn: Bool = false
    ) -> some View {
        HStack(alignment: .top, spacing: 9) {
            MakiMcpLogo(url: logoURL.flatMap(URL.init(string:)), symbol: symbol)
            VStack(alignment: .leading, spacing: 2) {
                Text(name)
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(MakiPalette.text)
                    .lineLimit(1)
                if let badge {
                    MakiBadge(text: badge, warn: warn)
                }
            }
            Spacer(minLength: 0)
        }
    }

    private func serverCard(_ server: McpServer, index: Int) -> some View {
        VStack(alignment: .leading, spacing: 8) {
                cardHeader(
                    name: server.label,
                    logoURL: logoURL(for: server),
                    symbol: "plug",
                    badge: server.badge
                )
                if let error = server.error, !error.isEmpty {
                    Text(error.replacingOccurrences(of: "; authorize via /mcp", with: ""))
                        .font(.system(size: 10))
                        .foregroundStyle(MakiPalette.muted)
                        .lineLimit(2)
                }
                HStack(spacing: 6) {
                    if server.isConnected {
                        Button("Disconnect") {
                            model.askConfirmation(
                                title: "Disconnect \(server.label)?",
                                message: "The server stays configured; its tools become unavailable until you reconnect.",
                                confirmLabel: "Disconnect"
                            ) { model.disconnectMcp(server) }
                        }
                        .buttonStyle(MakiButtonStyle(kind: .flat))
                    } else {
                        Button("Connect") {
                            model.askConfirmation(
                                title: "Connect \(server.label)?",
                                message: "This opens the server's exact connection flow, including OAuth if it asks for an account.",
                                confirmLabel: "Connect"
                            ) { model.connectMcp(server) }
                        }
                        .buttonStyle(MakiButtonStyle(kind: .primary))
                    }
                    Spacer(minLength: 0)
                    Menu {
                        Button("Remove", role: .destructive) {
                            model.askConfirmation(
                                title: "Remove \(server.label)?",
                                message: "This removes the server from this installation. It does not change the remote account.",
                                confirmLabel: "Remove"
                            ) { model.removeMcp(server) }
                        }
                    } label: {
                        Image(systemName: "ellipsis")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(MakiPalette.muted)
                    }
                    .menuStyle(.borderlessButton)
                    .fixedSize()
                }
        }
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .disabled(model.mcpBusy)
        .makiReveal(delay: 0.01 + Double(index) * 0.02)
    }

    private func presetCard(_ preset: McpPreset, index: Int) -> some View {
        HStack(alignment: .top, spacing: 9) {
            MakiMcpLogo(url: preset.logoURL.flatMap(URL.init(string:)), symbol: preset.symbol)
            VStack(alignment: .leading, spacing: 3) {
                Text(preset.name)
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(MakiPalette.text)
                    .lineLimit(1)
                Text(preset.detail)
                    .font(.system(size: 11))
                    .foregroundStyle(MakiPalette.muted)
                    .lineLimit(3)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 0)
            Button("Add") { model.addMcpPreset(preset) }
                .buttonStyle(MakiButtonStyle(kind: .flat))
                .disabled(model.mcpBusy)
        }
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .makiReveal(delay: 0.01 + Double(index) * 0.02)
    }

    private func logoURL(for server: McpServer) -> String? {
        if let preset = McpPresets.all.first(where: { $0.id == server.id }) {
            return preset.logoURL
        }
        if server.id == "firecrawl" {
            return "https://www.google.com/s2/favicons?domain=firecrawl.dev&sz=64"
        }
        if let host = URL(string: server.endpoint)?.host {
            return "https://www.google.com/s2/favicons?domain=\(host)&sz=64"
        }
        return nil
    }
}

private struct MakiMcpLogo: View {
    let url: URL?
    let symbol: String

    var body: some View {
        Group {
            if let url {
                AsyncImage(url: url) { phase in
                    if let image = phase.image {
                        image.resizable().scaledToFit()
                    } else {
                        fallback
                    }
                }
            } else {
                fallback
            }
        }
        .frame(width: 32, height: 32)
    }

    private var fallback: some View {
        Image(systemName: symbol)
            .font(.system(size: 16, weight: .medium))
            .foregroundStyle(MakiPalette.muted)
    }
}
