"""Non-secret setup starters, independent of installed or connected inventory.

Listing these entries never contacts a provider, installs a package, starts a
process, or saves configuration. The regular configure/preview/authorization
flows still apply after a human reviews and edits a starter.
"""

from __future__ import annotations

from typing import Any

from machina.connectors.store import ConnectorStore

_GOOGLE_WORKSPACE_REDIRECT = "http://127.0.0.1:53682/oauth/callback"


def _google_workspace_entry(
    *,
    connector_id: str,
    display_name: str,
    endpoint: str,
    docs_url: str,
    description: str,
) -> dict[str, Any]:
    """One official Google Workspace remote MCP server.

    Google does not support dynamic client registration for these servers, so
    the starter asks for a pre-registered OAuth client and uses a fixed
    loopback callback that the user registers in Google Cloud Console.
    """
    return {
        "id": connector_id,
        "displayName": display_name,
        "kind": "connector",
        "category": "Productivity",
        "provider": "Google Workspace",
        "description": description,
        "docsUrl": docs_url,
        "setup": {
            "type": "oauth_client",
            "instructions": [
                "Google Workspace MCP servers use OAuth 2.0 but do not support "
                "dynamic client registration, so Machina needs your own Google "
                "Cloud OAuth client.",
                "In Google Cloud Console, create an OAuth client for an "
                "AI-powered agent and add "
                f"{_GOOGLE_WORKSPACE_REDIRECT} as an authorized redirect URI. "
                "Enable the matching Workspace API and MCP service.",
                "Paste the client ID and client secret below. The secret is "
                "stored in .env; the client ID stays in the local MCP "
                "configuration.",
                "After saving, open `/mcp` and authorize this service. Google "
                "shows the scopes it will grant.",
                "Google is the provider and receives the data the agent "
                "accesses. Use least-privilege scopes and review Google's "
                "retention policy before using sensitive data.",
            ],
            "clientIdKey": "GOOGLE_WORKSPACE_OAUTH_CLIENT_ID",
            "clientIdPrompt": "Google OAuth client ID",
            "clientSecretKey": "GOOGLE_WORKSPACE_OAUTH_CLIENT_SECRET",
            "clientSecretPrompt": "Google OAuth client secret",
        },
        "config": {
            "id": connector_id,
            "display_name": display_name,
            "transport": "streamable_http",
            "endpoint": endpoint,
            "oauth": {
                "client_mode": "preregistered",
                "client_id": "",
                "client_secret_ref": "GOOGLE_WORKSPACE_OAUTH_CLIENT_SECRET",
                "token_endpoint_auth_method": "client_secret_basic",
                "callback_port": 53682,
                "callback_path": "/oauth/callback",
            },
        },
    }


def connector_catalog() -> list[dict[str, Any]]:
    """Return fresh editable starters; availability is not connection health."""
    entries = [
        {
            "id": "composio",
            "displayName": "Composio",
            "kind": "connector",
            "category": "Managed connectors",
            "provider": "Composio",
            "description": "Google Drive, Gmail, Calendar, GitHub and many other apps through Composio's managed OAuth MCP gateway.",
            "docsUrl": "https://docs.composio.dev/docs/composio-connect",
            "setup": {
                "type": "oauth",
                "instructions": [
                    "Composio handles provider OAuth and token refresh, so no Google Cloud "
                    "project or provider OAuth client is required for Drive, Gmail or Calendar.",
                    "Connect and authorize Composio in the browser. Then ask Machina to connect "
                    "the app you need; Composio returns its own one-time authorization link.",
                    "Composio is a third-party gateway and receives brokered access to connected "
                    "apps. Review its trust, scopes and retention policy before using sensitive data.",
                ],
            },
            "config": {
                "id": "composio",
                "display_name": "Composio",
                "transport": "streamable_http",
                "endpoint": "https://connect.composio.dev/mcp",
                "oauth": {"client_mode": "auto"},
            },
        },
        {
            "id": "airtable",
            "displayName": "Airtable",
            "kind": "connector",
            "category": "Productivity",
            "provider": "Airtable",
            "description": "Read and update Airtable bases through Airtable's official MCP server.",
            "docsUrl": "https://support.airtable.com/docs/airtable-mcp-server",
            "setup": {
                "type": "oauth",
                "instructions": [
                    "Authorize Airtable's MCP server in the browser. Airtable handles "
                    "OAuth and token refresh for the account you choose.",
                    "Grant only the bases and scopes the agent needs; Airtable shows "
                    "the requested access during authorization.",
                    "Airtable is a third-party service and receives the access you "
                    "grant. Review its scopes and retention policy before using "
                    "sensitive records.",
                ],
            },
            "config": {
                "id": "airtable",
                "display_name": "Airtable",
                "transport": "streamable_http",
                "endpoint": "https://mcp.airtable.com/mcp",
                "oauth": {"client_mode": "auto"},
            },
        },
        {
            # The gateway slug is account-specific. The UI asks for it at add
            # time; it must never be committed as a shared starter endpoint.
            "id": "arcade",
            "displayName": "Arcade",
            "kind": "connector",
            "category": "Managed connectors",
            "provider": "Arcade",
            "description": "Google Drive, Gmail and Calendar through your own Arcade MCP Gateway.",
            "docsUrl": "https://docs.arcade.dev/en/operate/governance/mcp-gateways",
            "setup": {
                "type": "gateway_url",
                "instructions": [
                    "Create a free Arcade account and an MCP Gateway. Add the Google "
                    "Drive, Gmail or Calendar tools you want the agent to use.",
                    "Copy the gateway URL from Arcade. It looks like "
                    "https://api.arcade.dev/mcp/gw_...",
                    "Paste it below; Machina saves it and starts the normal browser "
                    "OAuth flow. Arcade's free tier includes 2,000 tool calls per month.",
                    "Arcade is a third-party gateway. Review its trust, scopes and "
                    "retention policy before using sensitive data.",
                ],
                "prompt": "Paste your Arcade MCP gateway URL",
                "description": "Copy this from the Arcade MCP Gateway dashboard. Do not use the project API key here.",
                "example": "https://api.arcade.dev/mcp/gw_...",
            },
            "config": {
                "id": "arcade",
                "display_name": "Arcade",
                "transport": "streamable_http",
                "oauth": {"client_mode": "auto"},
            },
        },
        {
            "id": "github",
            "displayName": "GitHub",
            "kind": "connector",
            "category": "Development",
            "provider": "GitHub",
            "description": "Access repositories, issues, pull requests, Actions and code security through GitHub's official MCP server.",
            "docsUrl": "https://github.com/github/github-mcp-server",
            "setup": {
                "type": "secret",
                "instructions": [
                    "Create a GitHub personal access token with the repository access you "
                    "want the agent to have. Fine-grained tokens are recommended.",
                    "Paste it below; Machina stores it in .env as GITHUB_MCP_PAT and sends "
                    "it only to GitHub's remote MCP endpoint.",
                ],
                "prompt": "Paste a GitHub personal access token",
                "description": "The token is masked and stored in .env, never in the MCP configuration.",
                "example": "github_pat_... or ghp_...",
                "secretKey": "GITHUB_MCP_PAT",
            },
            "config": {
                "id": "github",
                "display_name": "GitHub",
                "transport": "streamable_http",
                "endpoint": "https://api.githubcopilot.com/mcp/",
                "header_refs": {"Authorization": "GITHUB_MCP_PAT"},
            },
        },
        {
            "id": "firecrawl",
            "displayName": "Firecrawl",
            "kind": "connector",
            "category": "Web research",
            "provider": "Firecrawl",
            "description": "Search, scrape, crawl, parse and research the web through Firecrawl's hosted MCP server.",
            "docsUrl": "https://docs.firecrawl.dev/mcp-server",
            "setup": {
                "type": "oauth",
                "instructions": [
                    "Connect Firecrawl in the browser. Firecrawl supports MCP OAuth with "
                    "dynamic client registration, so no API key or local bridge is required.",
                    "The hosted account endpoint exposes the full tool surface allowed by "
                    "your Firecrawl plan. Keyless access is available separately but is "
                    "limited to Search, Scrape, and Parse.",
                ],
            },
            "config": {
                "id": "firecrawl",
                "display_name": "Firecrawl",
                "transport": "streamable_http",
                "endpoint": "https://mcp.firecrawl.dev/v2/mcp-oauth",
                "oauth": {"client_mode": "auto"},
            },
        },
        {
            "id": "vercel",
            "displayName": "Vercel",
            "kind": "connector",
            "category": "Development",
            "provider": "Vercel",
            "description": "Search Vercel docs, manage projects, inspect deployments and query Web Analytics.",
            "docsUrl": "https://vercel.com/docs/agent-resources/vercel-mcp",
            "setup": {
                "type": "oauth",
                "instructions": [
                    "Connect Vercel in the browser and approve access to the projects and "
                    "analytics the agent may use.",
                    "Vercel supports standard MCP OAuth; no OAuth client setup is required.",
                ],
            },
            "config": {
                "id": "vercel",
                "display_name": "Vercel",
                "transport": "streamable_http",
                "endpoint": "https://mcp.vercel.com",
                "oauth": {"client_mode": "auto"},
            },
        },
        _google_workspace_entry(
            connector_id="google-gmail",
            display_name="Google Gmail",
            endpoint="https://gmailmcp.googleapis.com/mcp/v1",
            docs_url="https://developers.google.com/workspace/gmail/api/guides/configure-mcp-server",
            description="Search, read, draft and label Gmail messages through Google's official hosted MCP server.",
        ),
        _google_workspace_entry(
            connector_id="google-drive",
            display_name="Google Drive",
            endpoint="https://drivemcp.googleapis.com/mcp/v1",
            docs_url="https://developers.google.com/workspace/drive/api/guides/configure-mcp-server",
            description="Find, read, create, copy and inspect Google Drive files through Google's official hosted MCP server.",
        ),
        _google_workspace_entry(
            connector_id="google-calendar",
            display_name="Google Calendar",
            endpoint="https://calendarmcp.googleapis.com/mcp/v1",
            docs_url="https://developers.google.com/workspace/calendar/api/guides/configure-mcp-server",
            description="List calendars and events, find meeting times and manage events through Google's official hosted MCP server.",
        ),
        _google_workspace_entry(
            connector_id="google-docs",
            display_name="Google Docs",
            endpoint="https://docsmcp.googleapis.com/mcp/v1",
            docs_url="https://developers.google.com/workspace/docs/api/guides/configure-mcp-server",
            description="Read, create and edit Google Docs through Google's official hosted MCP server.",
        ),
        _google_workspace_entry(
            connector_id="google-sheets",
            display_name="Google Sheets",
            endpoint="https://sheetsmcp.googleapis.com/mcp/v1",
            docs_url="https://developers.google.com/workspace/sheets/api/guides/configure-mcp-server",
            description="Read and update spreadsheet values, formulas and sheets through Google's official hosted MCP server.",
        ),
        {
            "id": "notion",
            "displayName": "Notion",
            "kind": "connector",
            "category": "Productivity",
            "provider": "Notion",
            "description": "Search, read and update Notion pages and databases through Notion's hosted MCP server.",
            "docsUrl": "https://developers.notion.com/guides/mcp/get-started-with-mcp",
            "setup": {
                "type": "oauth",
                "instructions": [
                    "Connect Notion in the browser and choose the workspace and pages "
                    "Machina may access.",
                    "Notion supports MCP OAuth with dynamic client registration, so no "
                    "API key or OAuth app is required.",
                    "Notion is a third-party service and receives the access you grant. "
                    "Review its scopes and retention policy before using sensitive content.",
                ],
            },
            "config": {
                "id": "notion",
                "display_name": "Notion",
                "transport": "streamable_http",
                "endpoint": "https://mcp.notion.com/mcp",
                "oauth": {"client_mode": "auto"},
            },
        },
        {
            "id": "linear",
            "displayName": "Linear",
            "kind": "connector",
            "category": "Productivity",
            "provider": "Linear",
            "description": "Read and update Linear issues, projects and comments through Linear's hosted MCP server.",
            "docsUrl": "https://linear.app/docs/mcp",
            "setup": {
                "type": "oauth",
                "instructions": [
                    "Connect Linear in the browser and choose the workspace and teams "
                    "the agent may use.",
                    "Linear supports MCP OAuth with dynamic client registration; no API "
                    "key or OAuth app is required.",
                    "Linear is a third-party service and receives the access you grant. "
                    "Review its scopes and retention policy before using sensitive data.",
                ],
            },
            "config": {
                "id": "linear",
                "display_name": "Linear",
                "transport": "streamable_http",
                "endpoint": "https://mcp.linear.app/mcp",
                "oauth": {"client_mode": "auto"},
            },
        },
        {
            "id": "atlassian",
            "displayName": "Atlassian",
            "kind": "connector",
            "category": "Productivity",
            "provider": "Atlassian",
            "description": "Search and update Jira, Confluence, Bitbucket and Trello through Atlassian's official hosted MCP server.",
            "docsUrl": "https://support.atlassian.com/atlassian-ai-gateway/docs/get-started-with-the-atlassian-remote-mcp-server/",
            "setup": {
                "type": "oauth",
                "instructions": [
                    "Connect Atlassian in the browser. Choose the sites and workspaces "
                    "the agent may use; existing Atlassian permissions still apply.",
                    "Atlassian's hosted server supports OAuth 2.1. No OAuth app or API "
                    "token is required for the browser flow.",
                    "Atlassian is a third-party service and receives the access you "
                    "grant. Review its scopes and Rovo credit usage before using it.",
                ],
            },
            "config": {
                "id": "atlassian",
                "display_name": "Atlassian",
                "transport": "streamable_http",
                "endpoint": "https://mcp.atlassian.com/v2/mcp",
                "oauth": {"client_mode": "auto"},
            },
        },
        {
            "id": "canva",
            "displayName": "Canva",
            "kind": "connector",
            "category": "Design",
            "provider": "Canva",
            "description": "Create, edit, search, export and comment on Canva designs through Canva's official hosted MCP server.",
            "docsUrl": "https://www.canva.com/help/mcp-agent-setup/",
            "setup": {
                "type": "oauth",
                "instructions": [
                    "Connect Canva in the browser and approve access to the designs, "
                    "assets and folders the agent may use.",
                    "Canva's hosted server supports OAuth with dynamic client "
                    "registration; no API key or OAuth app is required.",
                    "Canva is a third-party service and receives the access you grant. "
                    "Review its scopes and retention policy before using sensitive content.",
                ],
            },
            "config": {
                "id": "canva",
                "display_name": "Canva",
                "transport": "streamable_http",
                "endpoint": "https://mcp.canva.com/mcp",
                "oauth": {"client_mode": "auto"},
            },
        },
        {
            "id": "figma",
            "displayName": "Figma",
            "kind": "connector",
            "category": "Design",
            "provider": "Figma",
            "description": "Read design context, generate code from frames and write to Figma through Figma's official hosted MCP server.",
            "docsUrl": "https://help.figma.com/hc/en-us/articles/32132100833559-Guide-to-the-Figma-MCP-server",
            "setup": {
                "type": "oauth",
                "instructions": [
                    "Connect Figma in the browser and choose the files and projects the "
                    "agent may use.",
                    "Figma's remote server uses OAuth; no desktop app, API key or OAuth "
                    "client setup is required.",
                    "Figma is a third-party service and receives the access you grant. "
                    "Review its scopes and rate limits before using sensitive designs.",
                ],
            },
            "config": {
                "id": "figma",
                "display_name": "Figma",
                "transport": "streamable_http",
                "endpoint": "https://mcp.figma.com/mcp",
                "oauth": {"client_mode": "auto"},
            },
        },
        {
            "id": "supabase",
            "displayName": "Supabase",
            "kind": "connector",
            "category": "Data & databases",
            "provider": "Supabase",
            "description": "Inspect projects, run SQL and manage Supabase resources through Supabase's hosted MCP server.",
            "docsUrl": "https://supabase.com/docs/guides/getting-started/mcp",
            "setup": {
                "type": "oauth",
                "instructions": [
                    "Connect Supabase in the browser and choose the organization and "
                    "projects the agent may use.",
                    "Supabase supports MCP OAuth with dynamic client registration; no "
                    "personal access token or OAuth app is required.",
                    "Production data is sensitive. Scope the server with project_ref or "
                    "read_only URL parameters when adding it, and keep approvals on.",
                    "Supabase is a third-party service and receives the access you grant.",
                ],
            },
            "config": {
                "id": "supabase",
                "display_name": "Supabase",
                "transport": "streamable_http",
                "endpoint": "https://mcp.supabase.com/mcp",
                "oauth": {"client_mode": "auto"},
            },
        },
        {
            "id": "neon",
            "displayName": "Neon",
            "kind": "connector",
            "category": "Data & databases",
            "provider": "Neon",
            "description": "Manage Neon projects, branches and SQL through Neon's hosted MCP server.",
            "docsUrl": "https://neon.com/docs/ai/neon-mcp-server",
            "setup": {
                "type": "oauth",
                "instructions": [
                    "Connect Neon in the browser and choose the organization and "
                    "projects the agent may use.",
                    "Neon supports MCP OAuth with dynamic client registration; no API "
                    "key or OAuth app is required.",
                    "Use read-only or project-scoped connections for production data. "
                    "Neon is a third-party service and receives the access you grant.",
                ],
            },
            "config": {
                "id": "neon",
                "display_name": "Neon",
                "transport": "streamable_http",
                "endpoint": "https://mcp.neon.tech/mcp",
                "oauth": {"client_mode": "auto"},
            },
        },
        {
            "id": "sentry",
            "displayName": "Sentry",
            "kind": "connector",
            "category": "Observability",
            "provider": "Sentry",
            "description": "Search issues, inspect traces and query Sentry projects through Sentry's hosted MCP server.",
            "docsUrl": "https://docs.sentry.io/product/sentry-mcp/",
            "setup": {
                "type": "oauth",
                "instructions": [
                    "Connect Sentry in the browser and choose the organizations and "
                    "projects the agent may use.",
                    "Sentry's hosted server uses OAuth; no API token or OAuth app is "
                    "required for the browser flow.",
                    "Sentry is a third-party service and receives the access you grant. "
                    "Review its scopes and retention policy before using sensitive data.",
                ],
            },
            "config": {
                "id": "sentry",
                "display_name": "Sentry",
                "transport": "streamable_http",
                "endpoint": "https://mcp.sentry.dev/mcp",
                "oauth": {"client_mode": "auto"},
            },
        },
        {
            "id": "cloudflare",
            "displayName": "Cloudflare",
            "kind": "connector",
            "category": "Development",
            "provider": "Cloudflare",
            "description": "Inspect and manage Cloudflare Workers, storage, DNS and account resources through Cloudflare's hosted MCP server.",
            "docsUrl": "https://github.com/cloudflare/mcp-server-cloudflare",
            "setup": {
                "type": "oauth",
                "instructions": [
                    "Connect Cloudflare in the browser and choose the accounts and "
                    "zones the agent may use.",
                    "Cloudflare's hosted API server uses OAuth; no API token or OAuth "
                    "app is required for the browser flow.",
                    "Cloudflare is a third-party service and receives the access you "
                    "grant. Review its scopes before exposing production infrastructure.",
                ],
            },
            "config": {
                "id": "cloudflare",
                "display_name": "Cloudflare",
                "transport": "streamable_http",
                "endpoint": "https://mcp.cloudflare.com/mcp",
                "oauth": {"client_mode": "auto"},
            },
        },
        {
            "id": "stripe",
            "displayName": "Stripe",
            "kind": "connector",
            "category": "Payments",
            "provider": "Stripe",
            "description": "Search Stripe docs, read account data and manage payments, customers and billing through Stripe's hosted MCP server.",
            "docsUrl": "https://docs.stripe.com/mcp",
            "setup": {
                "type": "oauth",
                "instructions": [
                    "Connect Stripe in the browser and choose the live or test account "
                    "the agent may use.",
                    "Stripe supports MCP OAuth; no API key or OAuth app is required for "
                    "the browser flow. Some write actions still require approval in the "
                    "Stripe Dashboard.",
                    "Stripe is a third-party service and receives the access you grant. "
                    "Use a sandbox and least-privilege access while testing.",
                ],
            },
            "config": {
                "id": "stripe",
                "display_name": "Stripe",
                "transport": "streamable_http",
                "endpoint": "https://mcp.stripe.com",
                "oauth": {"client_mode": "auto"},
            },
        },
        {
            "id": "context7",
            "displayName": "Context7",
            "kind": "connector",
            "category": "Development",
            "provider": "Upstash",
            "description": "Fetch current, version-specific library documentation and code examples through Context7's hosted MCP server.",
            "docsUrl": "https://context7.com/docs/resources/all-clients",
            "setup": {
                "type": "secret",
                "instructions": [
                    "Create a free API key at https://context7.com/dashboard. The key "
                    "raises rate limits; Context7 can be used without one but the "
                    "starter asks for it so the connection is durable.",
                    "Paste the key below. Machina stores it in .env as "
                    "CONTEXT7_API_KEY and sends it only to Context7.",
                    "Context7 is a third-party documentation service. Review its "
                    "retention policy before sending sensitive code or prompts.",
                ],
                "prompt": "Paste a Context7 API key",
                "description": "The key is masked and stored in .env, never in the MCP configuration.",
                "example": "ctx7_...",
                "secretKey": "CONTEXT7_API_KEY",
            },
            "config": {
                "id": "context7",
                "display_name": "Context7",
                "transport": "streamable_http",
                "endpoint": "https://mcp.context7.com/mcp",
                "header_refs": {"Authorization": "CONTEXT7_API_KEY"},
            },
        },
        {
            "id": "deepwiki",
            "displayName": "DeepWiki",
            "kind": "connector",
            "category": "Development",
            "provider": "Devin",
            "description": "Read wiki structure and ask questions about public GitHub repositories through DeepWiki's free hosted MCP server.",
            "docsUrl": "https://docs.devin.ai/work-with-devin/deepwiki-mcp",
            "setup": {
                "type": "none",
                "instructions": [
                    "DeepWiki is a free public server with no sign-in and no API key.",
                    "It can read public GitHub repositories only; private code is not "
                    "available through this server.",
                    "Add it and connect. No credential is stored.",
                ],
            },
            "config": {
                "id": "deepwiki",
                "display_name": "DeepWiki",
                "transport": "streamable_http",
                "endpoint": "https://mcp.deepwiki.com/mcp",
            },
        },
    ]
    for entry in entries:
        if entry["kind"] != "connector" or entry["setup"]["type"] == "gateway_url":
            continue
        if entry["setup"]["type"] == "oauth_client":
            # The client ID is collected by setup; validate the rest with a
            # placeholder so a malformed OAuth starter still fails closed.
            probe = dict(entry["config"])
            probe["oauth"] = {**entry["config"]["oauth"], "client_id": "setup-required"}
            ConnectorStore.validate_input(probe)
            continue
        ConnectorStore.validate_input(entry["config"])
    return entries
