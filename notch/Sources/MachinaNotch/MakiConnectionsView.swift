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
            id: "composio",
            name: "Composio",
            endpoint: "https://connect.composio.dev/mcp",
            detail: "Google Drive, Gmail, Calendar, GitHub, and more through one managed gateway.",
            logoURL: "https://www.google.com/s2/favicons?domain=composio.dev&sz=64",
            symbol: "square.stack.3d.up"
        ),
        McpPreset(
            id: "vercel",
            name: "Vercel",
            endpoint: "https://mcp.vercel.com",
            detail: "Projects, deployments, logs, and analytics.",
            logoURL: "https://www.google.com/s2/favicons?domain=vercel.com&sz=64",
            symbol: "triangle"
        ),
        McpPreset(
            id: "huggingface",
            name: "Hugging Face",
            endpoint: "https://huggingface.co/mcp",
            detail: "Models, datasets, Spaces, and inference.",
            logoURL: "https://www.google.com/s2/favicons?domain=huggingface.co&sz=64",
            symbol: "face.smiling"
        ),
        McpPreset(
            id: "postman",
            name: "Postman",
            endpoint: "https://mcp.postman.com/mcp",
            detail: "Collections, workspaces, and API requests.",
            logoURL: "https://www.google.com/s2/favicons?domain=postman.com&sz=64",
            symbol: "arrow.triangle.2.circlepath"
        ),
        McpPreset(
            id: "netlify",
            name: "Netlify",
            endpoint: "https://mcp.netlify.com/mcp",
            detail: "Sites, deploys, and build logs.",
            logoURL: "https://www.google.com/s2/favicons?domain=netlify.com&sz=64",
            symbol: "diamond"
        ),
        McpPreset(
            id: "cloudflare",
            name: "Cloudflare",
            endpoint: "https://mcp.cloudflare.com/mcp",
            detail: "Workers, R2, DNS, and account resources.",
            logoURL: "https://www.google.com/s2/favicons?domain=cloudflare.com&sz=64",
            symbol: "cloud"
        ),
        McpPreset(
            id: "dropbox",
            name: "Dropbox",
            endpoint: "https://mcp.dropbox.com/mcp",
            detail: "Files, folders, and shared links.",
            logoURL: "https://www.google.com/s2/favicons?domain=dropbox.com&sz=64",
            symbol: "shippingbox"
        ),
        McpPreset(
            id: "intercom",
            name: "Intercom",
            endpoint: "https://mcp.intercom.com/mcp",
            detail: "Customer conversations, contacts, and help.",
            logoURL: "https://www.google.com/s2/favicons?domain=intercom.com&sz=64",
            symbol: "bubble.left.and.bubble.right"
        ),
        McpPreset(
            id: "paypal",
            name: "PayPal",
            endpoint: "https://mcp.paypal.com/mcp",
            detail: "Payments, invoices, and transactions.",
            logoURL: "https://www.google.com/s2/favicons?domain=paypal.com&sz=64",
            symbol: "creditcard"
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
        GridItem(.flexible(), spacing: 14),
        GridItem(.flexible(), spacing: 14),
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
                section("Connected", count: connected.count) {
                    grid(connected)
                }
            }

            if !needsAttention.isEmpty {
                section("Needs attention", count: needsAttention.count) {
                    grid(needsAttention)
                }
            }

            if !notConnected.isEmpty {
                section("Not connected", count: notConnected.count) {
                    grid(notConnected)
                }
            }

            MakiDivider()
            section("Add", count: available.count, top: 0) {
                if available.isEmpty {
                    MakiEmpty.line("Every built-in connection is already configured.")
                } else {
                    LazyVGrid(columns: columns, alignment: .leading, spacing: 8) {
                        ForEach(Array(available.enumerated()), id: \.element.id) { index, preset in
                            presetRow(preset, index: index)
                        }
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
                .padding(.top, 12)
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
                .padding(.top, 12)
        }
        .onAppear { model.loadMcpServers() }
    }

    private func section<Content: View>(
        _ title: String,
        count: Int,
        top: CGFloat = 16,
        @ViewBuilder content: () -> Content
    ) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            MakiSectionLabel(text: title, trailing: "\(count)")
            content()
        }
        .padding(.top, top)
    }

    private func grid(_ servers: [McpServer]) -> some View {
        LazyVGrid(columns: columns, alignment: .leading, spacing: 6) {
            ForEach(Array(servers.enumerated()), id: \.element.id) { index, server in
                serverRow(server, index: index)
            }
        }
    }

    private func serverRow(_ server: McpServer, index: Int) -> some View {
        HStack(alignment: .center, spacing: 10) {
            MakiMcpLogo(
                url: logoURL(for: server).flatMap(URL.init(string:)),
                symbol: "plug"
            )
            VStack(alignment: .leading, spacing: 4) {
                Text(server.label)
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(MakiPalette.text)
                    .lineLimit(1)
                HStack(spacing: 5) {
                    MakiBadge(
                        text: server.badge,
                        warn: server.state == "error" || server.state == "auth_required"
                    )
                }
                if let error = server.error, !error.isEmpty {
                    Text(error.replacingOccurrences(of: "; authorize via /mcp", with: ""))
                        .font(.system(size: 10))
                        .foregroundStyle(MakiPalette.muted)
                        .lineLimit(1)
                }
            }
            Spacer(minLength: 4)
            HStack(spacing: 4) {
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
        .frame(maxWidth: .infinity, minHeight: 52, alignment: .leading)
        .padding(.vertical, 6)
        .disabled(model.mcpBusy)
        .makiReveal(delay: 0.01 + Double(index) * 0.02)
    }

    private func presetRow(_ preset: McpPreset, index: Int) -> some View {
        HStack(alignment: .center, spacing: 10) {
            MakiMcpLogo(url: preset.logoURL.flatMap(URL.init(string:)), symbol: preset.symbol)
            VStack(alignment: .leading, spacing: 4) {
                Text(preset.name)
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(MakiPalette.text)
                    .lineLimit(1)
                Text(preset.detail)
                    .font(.system(size: 11))
                    .foregroundStyle(MakiPalette.muted)
                    .lineSpacing(1.5)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 4)
            Button("Add") { model.addMcpPreset(preset) }
                .buttonStyle(MakiButtonStyle(kind: .flat))
                .disabled(model.mcpBusy)
        }
        .frame(maxWidth: .infinity, minHeight: 60, alignment: .leading)
        .padding(.vertical, 7)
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
