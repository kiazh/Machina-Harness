"""Agent Plugins 1.0/1.1 package validation and fixture-client end-to-end tests.

Fixture clients emulate documented loader contracts for a generic Agent Plugins
client, a Codex-style 1.0-only client, a Claude Code-style native plugin loader,
and an OpenCode-style skill + MCP config normalizer. Each launches the plugin's
unmodified stdio server configuration and exercises the stateless MCP tools.
"""

from __future__ import annotations

import json
import os
import re
import select
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from machina.context_os.constants import PROTOCOL_VERSION, TOOL_NAMES
from machina.context_os.plugin_package import (
    _parse_frontmatter,
    bundled_plugin_path,
    install_plugin,
    validate_plugin,
)

ROOT = Path(__file__).resolve().parents[1]
BUNDLED_11 = bundled_plugin_path("1.1.0")
BUNDLED_10 = bundled_plugin_path("1.0.0")
META = {
    "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
    "io.modelcontextprotocol/clientCapabilities": {},
    "io.modelcontextprotocol/clientInfo": {"name": "fixture-client", "version": "1.0"},
}


class PluginLoadError(RuntimeError):
    pass


def _inside(root: Path, candidate: Path) -> Path | None:
    try:
        resolved = candidate.resolve(strict=False)
        resolved.relative_to(root.resolve(strict=True))
        return resolved
    except (OSError, ValueError):
        return None


def _expand(text: str, root: str, data: str) -> str:
    return text.replace("${PLUGIN_ROOT}", root).replace("${PLUGIN_DATA}", data)


# ── Fixture clients ──────────────────────────────────────────────────────────


class GenericAgentPluginsClient:
    """Conformant Agent Plugins client with component failure isolation."""

    SUPPORTED_SCHEMAS = {
        "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json": "1.1.0",
        "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json": "1.0.0",
    }
    HOOKS_SCHEMAS = {"https://agent-plugins.org/schemas/1.1.0/hooks.schema.json": "1.1.0"}

    def __init__(self, supported: tuple[str, ...] = ("1.1.0", "1.0.0")) -> None:
        self.supported = supported
        self.warnings: list[str] = []

    def load(self, root: str | Path) -> dict[str, Any]:
        self.root = Path(root).expanduser().resolve(strict=True)
        self.warnings = []
        manifest_path = self.root / "plugin.json"
        resolved_manifest = _inside(self.root, manifest_path)
        if resolved_manifest is None or not resolved_manifest.is_file():
            raise PluginLoadError("plugin.json missing or escapes plugin root")
        try:
            manifest = json.loads(resolved_manifest.read_text(encoding="utf-8"))
        except ValueError as error:
            raise PluginLoadError(f"plugin.json invalid JSON: {error}") from None
        if not isinstance(manifest, dict):
            raise PluginLoadError("plugin.json must be an object")
        schema = manifest.get("$schema")
        if not isinstance(schema, str) or schema not in self.SUPPORTED_SCHEMAS:
            raise PluginLoadError(f"unsupported plugin $schema: {schema!r}")
        version = self.SUPPORTED_SCHEMAS[schema]
        if version not in self.supported:
            raise PluginLoadError(
                f"Agent Plugins version {version} is not supported by this client"
            )
        allowed = {
            "$schema",
            "name",
            "version",
            "description",
            "author",
            "homepage",
            "repository",
            "license",
            "keywords",
            "extensions",
        }
        if version == "1.1.0":
            allowed |= {"displayName", "privacyPolicyUrl", "termsOfServiceUrl"}
        for key in sorted(set(manifest) - allowed):
            self.warnings.append(f"unknown manifest field ignored: {key}")
        name = manifest.get("name")
        if not isinstance(name, str) or not (1 <= len(name) <= 64):
            raise PluginLoadError("plugin name is invalid")
        if (
            not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", name)
            or "--" in name
            or ".." in name
        ):
            raise PluginLoadError("plugin name grammar violated")
        self.manifest = manifest
        self.version = version
        self.skills = self._load_skills()
        self.servers = self._load_mcp()
        self.hooks = self._load_hooks()
        return {
            "manifest": manifest,
            "version": version,
            "skills": self.skills,
            "servers": self.servers,
            "hooks": self.hooks,
            "warnings": self.warnings,
        }

    def _load_skills(self) -> list[dict[str, str]]:
        skills_dir = self.root / "skills"
        if not skills_dir.exists() and not skills_dir.is_symlink():
            return []
        if _inside(self.root, skills_dir) is None or not _inside(self.root, skills_dir).is_dir():  # type: ignore[union-attr]
            self.warnings.append("skills component invalid")
            return []
        out = []
        for child in sorted(skills_dir.iterdir(), key=lambda p: p.name):
            if not child.is_dir():
                continue
            skill_file = child / "SKILL.md"
            if not skill_file.exists() and not skill_file.is_symlink():
                continue
            resolved_child = _inside(self.root, child)
            resolved_skill = _inside(self.root, skill_file)
            if resolved_child is None or resolved_child != child.resolve(strict=False):
                self.warnings.append(f"skill {child.name} skipped: escapes root")
                continue
            if resolved_skill is None or not resolved_skill.is_file():
                self.warnings.append(f"skill {child.name} skipped: SKILL.md escapes root")
                continue
            front, body, error = _parse_frontmatter(resolved_skill.read_text(encoding="utf-8"))
            if (
                error
                or front.get("name") != child.name
                or not front.get("description")
                or len(front["description"]) > 1024
                or not body.strip()
            ):
                self.warnings.append(f"skill {child.name} skipped: invalid skill")
                continue
            out.append(
                {
                    "name": front["name"],
                    "description": front["description"],
                    "path": str(resolved_skill),
                    "body": body,
                }
            )
        return out

    def _load_mcp(self) -> dict[str, dict[str, Any]]:
        path = self.root / "mcp.json"
        if not path.exists() and not path.is_symlink():
            return {}
        resolved = _inside(self.root, path)
        if resolved is None or not resolved.is_file():
            self.warnings.append("mcp component invalid: mcp.json escapes root")
            return {}
        try:
            data = json.loads(resolved.read_text(encoding="utf-8"))
        except ValueError:
            self.warnings.append("mcp component invalid: mcp.json is not valid JSON")
            return {}
        if not isinstance(data, dict) or set(data) - {"$schema", "mcpServers"}:
            self.warnings.append("mcp component invalid: malformed top-level object")
            return {}
        expected = f"https://agent-plugins.org/schemas/{self.version}/mcp.schema.json"
        if data.get("$schema") != expected or not isinstance(data.get("mcpServers"), dict):
            self.warnings.append("mcp component invalid: schema mismatch or bad mcpServers")
            return {}
        servers: dict[str, dict[str, Any]] = {}
        for name, entry in data["mcpServers"].items():
            ok, reason = self._server_valid(entry)
            if not ok:
                self.warnings.append(f"mcp server {name} skipped: {reason}")
                continue
            servers[name] = entry
        return servers

    def _server_valid(self, entry: Any) -> tuple[bool, str]:
        if not isinstance(entry, dict):
            return False, "not an object"
        kind = entry.get("type")
        if kind == "stdio":
            if set(entry) - {"type", "command", "args", "env", "cwd", "extensions"}:
                return False, "unknown stdio field"
            command = entry.get("command")
            if not isinstance(command, str) or not command or any(ch.isspace() for ch in command):
                return False, "invalid command"
            if command.startswith("./"):
                resolved = _inside(self.root, self.root / command[2:])
                if resolved is None or not resolved.is_file() or not os.access(resolved, os.X_OK):
                    return False, "command not contained or not executable"
            elif "/" in command or "\\" in command:
                return False, "command must be bare or ./ path"
            if "args" in entry and (
                not isinstance(entry["args"], list)
                or any(not isinstance(a, str) for a in entry["args"])
            ):
                return False, "args must be strings"
            if "env" in entry:
                if not isinstance(entry["env"], dict):
                    return False, "env must be strings"
                for key, value in entry["env"].items():
                    if (
                        not isinstance(key, str)
                        or not isinstance(value, str)
                        or key in ("PLUGIN_ROOT", "PLUGIN_DATA")
                    ):
                        return False, "invalid env"
                    if re.search(r"(?i)(api[_-]?key|token|secret|password|passwd|credential)", key):
                        return False, "env must not embed secrets"
                    if re.search(r"sk-[A-Za-z0-9_-]{16,}", value):
                        return False, "env must not embed secrets"
            if "cwd" in entry:
                cwd = entry["cwd"]
                if not isinstance(cwd, str):
                    return False, "cwd"
                if cwd.startswith("./"):
                    if _inside(self.root, self.root / cwd[2:]) is None:
                        return False, "cwd escapes"
                elif cwd.startswith("${PLUGIN_ROOT}/"):
                    if _inside(self.root, self.root / cwd[len("${PLUGIN_ROOT}/") :]) is None:
                        return False, "cwd escapes"
                elif cwd.startswith("${PLUGIN_DATA}/"):
                    if ".." in Path(cwd[len("${PLUGIN_DATA}/") :]).parts:
                        return False, "cwd escapes data"
                elif cwd not in ("${PLUGIN_ROOT}", "${PLUGIN_DATA}"):
                    return False, "bad cwd form"
            return True, ""
        if kind in ("streamable-http", "sse"):
            if set(entry) - {"type", "url", "headers", "extensions"}:
                return False, "unknown remote field"
            url = entry.get("url")
            if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                return False, "bad url"
            if url.startswith("http://"):
                host = url[len("http://") :].split("/", 1)[0].split(":", 1)[0]
                if host not in ("localhost", "127.0.0.1", "::1"):
                    return False, "non-loopback http url"
            headers = entry.get("headers")
            if headers is not None:
                if not isinstance(headers, dict):
                    return False, "bad headers"
                for name, value in headers.items():
                    if not isinstance(name, str) or not isinstance(value, str):
                        return False, "bad headers"
                    if name.lower() in ("authorization", "proxy-authorization", "cookie"):
                        return False, "headers must not embed credentials"
                    if re.search(r"sk-[A-Za-z0-9_-]{16,}", value):
                        return False, "headers must not embed secrets"
            return True, ""
        return False, "unsupported transport"

    def _load_hooks(self) -> dict[str, list[dict[str, Any]]]:
        path = self.root / "hooks.json"
        if not path.exists() and not path.is_symlink():
            return {}
        if self.version != "1.1.0":
            self.warnings.append("hooks ignored: not supported by this version")
            return {}
        resolved = _inside(self.root, path)
        if resolved is None or not resolved.is_file():
            self.warnings.append("hooks component invalid")
            return {}
        try:
            data = json.loads(resolved.read_text(encoding="utf-8"))
        except ValueError:
            self.warnings.append("hooks component invalid: JSON")
            return {}
        if not isinstance(data, dict) or set(data) - {"$schema", "hooks"}:
            self.warnings.append("hooks component invalid: top-level")
            return {}
        if (
            data.get("$schema") not in self.HOOKS_SCHEMAS
            or self.HOOKS_SCHEMAS.get(data.get("$schema")) != self.version
            or not isinstance(data.get("hooks"), dict)
        ):
            self.warnings.append("hooks component invalid: schema")
            return {}
        events: dict[str, list[dict[str, Any]]] = {}
        for event, handlers in data["hooks"].items():
            if (
                event
                not in ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop")
                or not isinstance(handlers, list)
                or not handlers
            ):
                self.warnings.append(f"hook event {event} skipped")
                continue
            valid_handlers = []
            for handler in handlers:
                if not isinstance(handler, dict) or set(handler) - {
                    "command",
                    "args",
                    "extensions",
                }:
                    self.warnings.append(f"hook handler in {event} skipped")
                    continue
                command = handler.get("command")
                if not isinstance(command, str) or not command:
                    self.warnings.append(f"hook handler in {event} skipped: command")
                    continue
                if command.startswith("./"):
                    resolved_cmd = _inside(self.root, self.root / command[2:])
                    if (
                        resolved_cmd is None
                        or not resolved_cmd.is_file()
                        or not os.access(resolved_cmd, os.X_OK)
                    ):
                        self.warnings.append(
                            f"hook handler in {event} skipped: command containment"
                        )
                        continue
                elif "/" in command or "\\" in command:
                    self.warnings.append(f"hook handler in {event} skipped: command form")
                    continue
                valid_handlers.append(handler)
            if valid_handlers:
                events[event] = valid_handlers
        return events


class CodexStyleClient(GenericAgentPluginsClient):
    """Codex 0.173-0.179 loads only Agent Plugins 1.0.0 root manifests."""

    def __init__(self) -> None:
        super().__init__(supported=("1.0.0",))


def _prepare_stdio_launch(
    plugin_root: Path,
    server: dict[str, Any],
    *,
    data_dir: Path,
    home: Path,
    extra_base_env: dict[str, str] | None = None,
) -> tuple[list[str], Path, dict[str, str]]:
    root_s = str(plugin_root.resolve())
    data_s = str(data_dir.resolve())
    data_dir.mkdir(parents=True, exist_ok=True)
    command = _expand(server["command"], root_s, data_s)
    if command.startswith("./"):
        command_path = (plugin_root.resolve() / command[2:]).resolve()
    else:
        command_path = Path(command)
    argv = [str(command_path), *_expand_args(server.get("args", []), root_s, data_s)]
    cwd_raw = server.get("cwd")
    cwd = plugin_root.resolve() if cwd_raw is None else Path(_expand(cwd_raw, root_s, data_s))
    if cwd_raw and not cwd_raw.startswith("${"):
        cwd = (plugin_root.resolve() / cwd_raw[2:]).resolve()
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": str(home),
        "PLUGIN_ROOT": root_s,
        "PLUGIN_DATA": data_s,
        # The fixture's clean PATH intentionally lacks the host interpreter;
        # point the launcher at the Python running this suite.
        "MACHINA_CONTEXT_OS_PYTHON": sys.executable,
    }
    if extra_base_env:
        env.update(extra_base_env)
    for key, value in (server.get("env") or {}).items():
        env[key] = _expand(value, root_s, data_s)
    return argv, cwd, env


def _expand_args(args: list[str], root: str, data: str) -> list[str]:
    return [_expand(item, root, data) for item in args]


class StdioMCPClient:
    """Minimal newline-delimited JSON-RPC client for fixture clients."""

    def __init__(self, argv: list[str], cwd: Path, env: dict[str, str]) -> None:
        self.proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self._id = 0

    def _read_line(self, timeout: float = 20.0) -> bytes:
        assert self.proc.stdout is not None
        ready, _, _ = select.select([self.proc.stdout], [], [], timeout)
        if not ready:
            raise TimeoutError("timed out waiting for MCP response")
        return self.proc.stdout.readline()

    def request_modern(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._id += 1
        merged = dict(params or {})
        merged["_meta"] = dict(META)
        message = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": merged}
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        self.proc.stdin.flush()
        while True:
            line = self._read_line()
            if not line:
                stderr = (
                    self.proc.stderr.read().decode("utf-8", "replace") if self.proc.stderr else ""
                )
                raise RuntimeError(f"server closed stdout: {stderr}")
            response = json.loads(line)
            if response.get("id") == self._id:
                return response

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        response = self.request_modern("tools/call", {"name": name, "arguments": arguments})
        assert "result" in response, response
        result = response["result"]
        assert result.get("resultType") == "complete"
        return result

    def close(self) -> None:
        if self.proc.stdin and not self.proc.stdin.closed:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        assert self.proc.returncode == 0, (
            self.proc.stderr.read().decode("utf-8", "replace") if self.proc.stderr else ""
        )


# ── Tests ────────────────────────────────────────────────────────────────────


def test_bundled_plugin_packages_validate_and_contain_no_secrets() -> None:
    results = {}
    for version, path in (("1.1.0", BUNDLED_11), ("1.0.0", BUNDLED_10)):
        result = validate_plugin(path)
        results[version] = result
        assert result["ok"] is True, result["errors"]
        assert result["spec_version"] == version
        assert result["name"] == "machina-context-os"
        assert result["skills"]["valid"] is True
        skill = result["skills"]["skills"][0]
        assert skill["name"] == "context-os" and skill["valid"] is True
        assert any(
            server["name"] == "context-os" and server["valid"]
            for server in result["mcp"]["servers"]
        )
        assert not result["errors"]
        assert os.access(path / "scripts" / "context-os-mcp", os.X_OK)
        manifest = json.loads((path / "plugin.json").read_text(encoding="utf-8"))
        assert (
            manifest["$schema"] == f"https://agent-plugins.org/schemas/{version}/plugin.schema.json"
        )
        mcp = json.loads((path / "mcp.json").read_text(encoding="utf-8"))
        assert mcp["$schema"] == f"https://agent-plugins.org/schemas/{version}/mcp.schema.json"
        assert mcp["mcpServers"]["context-os"]["command"] == "./scripts/context-os-mcp"
        assert "MACHINA_CONTEXT_OS_STORE" in mcp["mcpServers"]["context-os"]["env"]
        # No credential-like material anywhere in the package (config stays secret-free).
        for file in path.rglob("*"):
            if file.is_file():
                text = file.read_text(encoding="utf-8", errors="replace")
                assert not re.search(
                    r"mcos_[A-Za-z0-9_-]{10,}|sk-ant-|ghp_[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----",
                    text,
                ), file
    assert (
        results["1.1.0"]["hooks"]["present"] is True and results["1.1.0"]["hooks"]["valid"] is True
    )
    assert any(
        h["event"] == "SessionStart" and h["valid"] for h in results["1.1.0"]["hooks"]["handlers"]
    )
    assert results["1.0.0"]["hooks"]["present"] is False
    assert (BUNDLED_11 / ".claude-plugin" / "plugin.json").is_file()
    assert (BUNDLED_11 / ".mcp.json").is_file()
    # Both skill copies and launchers stay identical across the 1.0/1.1 variants.
    assert (BUNDLED_11 / "skills" / "context-os" / "SKILL.md").read_text() == (
        BUNDLED_10 / "skills" / "context-os" / "SKILL.md"
    ).read_text()
    assert (BUNDLED_11 / "scripts" / "context-os-mcp").read_text() == (
        BUNDLED_10 / "scripts" / "context-os-mcp"
    ).read_text()


def test_generic_agent_plugins_client_loads_unmodified_v1_1_and_runs_stdio(tmp_path: Path) -> None:
    client = GenericAgentPluginsClient()
    loaded = client.load(BUNDLED_11)
    assert loaded["version"] == "1.1.0"
    assert [skill["name"] for skill in loaded["skills"]] == ["context-os"]
    assert "context_compress" in loaded["skills"][0]["body"]
    assert set(loaded["servers"]) == {"context-os"}
    assert "SessionStart" in loaded["hooks"]
    data_dir = tmp_path / "plugin-data"
    argv, cwd, env = _prepare_stdio_launch(
        BUNDLED_11, loaded["servers"]["context-os"], data_dir=data_dir, home=tmp_path / "home"
    )
    rpc = StdioMCPClient(argv, cwd, env)
    try:
        discover = rpc.request_modern("server/discover")["result"]
        assert discover["supportedVersions"] == [PROTOCOL_VERSION]
        assert discover["capabilities"] == {"tools": {}}
        names = []
        cursor = None
        while True:
            params = {"cursor": cursor} if cursor else None
            page = rpc.request_modern("tools/list", params)["result"]
            names.extend(tool["name"] for tool in page["tools"])
            cursor = page.get("nextCursor")
            if not cursor:
                break
        assert tuple(names) == TOOL_NAMES
        # Core workflow through the unmodified plugin: checkpoint -> compress -> exact recovery -> search/artifact/memory.
        cp = rpc.call_tool(
            "context_checkpoint",
            {
                "objective": "Verify plugin package",
                "expected_artifact": "report.md",
                "next_action": "Recover bytes",
                "source": "fixture",
            },
        )
        assert not cp.get("isError")
        entries = [
            {"kind": "user", "content": "Plugin fixture task 東京"},
            {
                "kind": "tool",
                "tool": "terminal",
                "args": {"command": "run"},
                "call_id": "c1",
                "content": "needle " * 400,
            },
            {
                "kind": "result",
                "tool": "terminal",
                "call_id": "c1",
                "content": "plugin result complete",
            },
            {"kind": "assistant", "content": "Decision: keep exact pointers; next: verify plugin"},
        ]
        comp = rpc.call_tool(
            "context_compress", {"entries": entries, "budget_chars": 900, "source": "fixture"}
        )
        assert not comp.get("isError")
        stc = comp["structuredContent"]
        assert len(comp["content"][0]["text"]) <= 900
        cid = stc["compression_id"]
        exact = rpc.call_tool(
            "context_decompress", {"compression_id": cid, "tier": "exact", "limit": 20000}
        )
        parsed = json.loads(exact["structuredContent"]["text"])
        assert parsed[0]["content"] == "Plugin fixture task 東京"
        search = rpc.call_tool("context_search", {"query": "plugin fixture"})
        assert search["structuredContent"]["matched"] >= 1
        read = rpc.call_tool(
            "context_read", {"chunk_id": search["structuredContent"]["results"][0]["chunk_id"]}
        )
        assert not read.get("isError")
        asearch = rpc.call_tool(
            "artifact_search", {"query": "needle", "artifact_id": stc["artifact_id"]}
        )
        assert asearch["structuredContent"]["matches"]
        match = asearch["structuredContent"]["matches"][0]
        aread = rpc.call_tool(
            "artifact_read",
            {"artifact_id": stc["artifact_id"], "offset": match["position"], "limit": 20},
        )
        assert "needle" in aread["structuredContent"]["text"].lower()
        remembered = rpc.call_tool(
            "memory_remember", {"content": "Fixture remembers SQLite WAL", "source": "fixture"}
        )
        assert not remembered.get("isError")
        digest = rpc.call_tool("memory_digest", {"query": "SQLite WAL"})
        assert "SQLite" in digest["content"][0]["text"]
        assert digest["structuredContent"]["project"] == "local"
        assert digest["structuredContent"]["session"] == "default"
    finally:
        rpc.close()
    # Store persisted under PLUGIN_DATA at mode 0600.
    store_file = data_dir / "store" / "context_os.sqlite3"
    assert store_file.is_file()
    assert stat.S_IMODE(store_file.stat().st_mode) & 0o077 == 0
    # Run the portable SessionStart hook exactly per spec: fresh process, cwd plugin root,
    # JSON event on stdin, stdout one JSON object (or whitespace), exit 0.
    hook = loaded["hooks"]["SessionStart"][0]
    hook_cmd = str((BUNDLED_11 / hook["command"][2:]).resolve())
    hook_env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path),
        "PLUGIN_ROOT": str(BUNDLED_11.resolve()),
        "PLUGIN_DATA": str(data_dir.resolve()),
    }
    event = {
        "hook_event_name": "SessionStart",
        "session_id": "session-123",
        "cwd": str(tmp_path),
        "future_unknown_field": {"x": 1},
    }
    hook_run = subprocess.run(
        [hook_cmd],
        cwd=str(BUNDLED_11.resolve()),
        env=hook_env,
        input=json.dumps(event).encode("utf-8"),
        capture_output=True,
        timeout=10,
    )
    assert hook_run.returncode == 0
    output = json.loads(hook_run.stdout.decode("utf-8"))
    assert set(output) == {"additional_context"}
    assert (
        isinstance(output["additional_context"], str)
        and 20 < len(output["additional_context"]) < 2000
    )
    assert "context_compress" in output["additional_context"]


def test_codex_style_client_rejects_1_1_and_loads_1_0_unmodified(tmp_path: Path) -> None:
    client = CodexStyleClient()
    with pytest.raises(PluginLoadError, match="not supported|unsupported"):
        client.load(BUNDLED_11)
    loaded = client.load(BUNDLED_10)
    assert loaded["version"] == "1.0.0"
    assert "hooks" not in loaded or loaded["hooks"] == {}
    assert [skill["name"] for skill in loaded["skills"]] == ["context-os"]
    argv, cwd, env = _prepare_stdio_launch(
        BUNDLED_10,
        loaded["servers"]["context-os"],
        data_dir=tmp_path / "data10",
        home=tmp_path / "home",
    )
    rpc = StdioMCPClient(argv, cwd, env)
    try:
        page = rpc.request_modern("tools/list")["result"]
        assert len(page["tools"]) == 5
        remembered = rpc.call_tool(
            "memory_remember", {"content": "Codex fixture memory", "source": "codex"}
        )
        assert not remembered.get("isError")
        recalled = rpc.call_tool("memory_recall", {"query": "Codex fixture"})
        assert "Codex fixture memory" in recalled["content"][0]["text"]
    finally:
        rpc.close()


def test_claude_code_style_client_loads_native_shim_and_installed_copy(tmp_path: Path) -> None:
    # Install bundled package to a fresh directory (pure copy; no execution).
    installed = install_plugin(tmp_path / "claude-plugin", version="1.1.0")
    assert installed["ok"] is True
    root = Path(installed["target"])
    # Claude Code native loader contract: .claude-plugin/plugin.json, skills/*/SKILL.md, .mcp.json.
    native_manifest = json.loads(
        (root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")
    )
    assert native_manifest["name"] == "machina-context-os" and native_manifest["version"]
    assert isinstance(native_manifest["author"], dict) and native_manifest["author"]["name"]
    skills = sorted(
        child.name
        for child in (root / "skills").iterdir()
        if child.is_dir() and (child / "SKILL.md").is_file()
    )
    assert skills == ["context-os"]
    mcp_config = json.loads((root / ".mcp.json").read_text(encoding="utf-8"))
    server = mcp_config["mcpServers"]["context-os"]
    assert "${CLAUDE_PLUGIN_ROOT}/scripts/context-os-mcp" == server["command"]
    assert (
        "${CLAUDE_PLUGIN_DATA}/store/context_os.sqlite3"
        == server["env"]["MACHINA_CONTEXT_OS_STORE"]
    )
    # Claude Code expands ${CLAUDE_PLUGIN_ROOT} and ${CLAUDE_PLUGIN_DATA} in command/args/env.
    root_s = str(root.resolve())
    data_dir = tmp_path / "claude-data"
    data_dir.mkdir()
    data_s = str(data_dir.resolve())
    command = (
        server["command"]
        .replace("${CLAUDE_PLUGIN_ROOT}", root_s)
        .replace("${CLAUDE_PLUGIN_DATA}", data_s)
    )
    args = [
        arg.replace("${CLAUDE_PLUGIN_ROOT}", root_s).replace("${CLAUDE_PLUGIN_DATA}", data_s)
        for arg in server.get("args", [])
    ]
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
        "CLAUDE_PLUGIN_ROOT": root_s,
        "CLAUDE_PLUGIN_DATA": data_s,
        # Installed copies outside a checkout need a host interpreter that can import machina.
        "MACHINA_CONTEXT_OS_PYTHON": sys.executable,
    }
    for key, value in server.get("env", {}).items():
        env[key] = value.replace("${CLAUDE_PLUGIN_ROOT}", root_s).replace(
            "${CLAUDE_PLUGIN_DATA}", data_s
        )
    rpc = StdioMCPClient([command, *args], root, env)
    try:
        comp = rpc.call_tool(
            "context_compress", {"content": "Claude Code fixture content", "budget_chars": 640}
        )
        assert not comp.get("isError")
        cid = comp["structuredContent"]["compression_id"]
        exact = rpc.call_tool("context_decompress", {"compression_id": cid, "tier": "exact"})
        assert exact["structuredContent"]["text"] == "Claude Code fixture content"
    finally:
        rpc.close()
    assert (data_dir / "store" / "context_os.sqlite3").is_file()
    # Validation through our CLI validator also succeeds for the installed copy.
    assert validate_plugin(root)["ok"] is True


def test_opencode_style_client_maps_skill_and_mcp_config_and_runs(tmp_path: Path) -> None:
    # OpenCode-style: skills discovered from skills/<name>/SKILL.md; MCP servers configured as
    # local command arrays with environment maps in opencode config.
    skills = []
    for child in (BUNDLED_11 / "skills").iterdir():
        skill_file = child / "SKILL.md"
        if skill_file.is_file():
            front, body, error = _parse_frontmatter(skill_file.read_text(encoding="utf-8"))
            assert error is None and front["name"] == child.name
            skills.append((front["name"], front["description"]))
    assert skills and skills[0][0] == "context-os"
    portable = json.loads((BUNDLED_11 / "mcp.json").read_text(encoding="utf-8"))
    portable_server = portable["mcpServers"]["context-os"]
    root_s = str(BUNDLED_11.resolve())
    data_dir = tmp_path / "opencode-data"
    data_s = str(data_dir.resolve())
    # Native OpenCode config normalization from the portable entry (no edits to package).
    opencode_config = {
        "mcp": {
            "context-os": {
                "type": "local",
                "command": [
                    str(BUNDLED_11.resolve() / portable_server["command"][2:]),
                    *portable_server.get("args", []),
                ],
                "environment": {
                    key: value.replace("${PLUGIN_ROOT}", root_s).replace("${PLUGIN_DATA}", data_s)
                    for key, value in portable_server.get("env", {}).items()
                },
            }
        }
    }
    local = opencode_config["mcp"]["context-os"]
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": str(tmp_path / "home"),
        "PLUGIN_ROOT": root_s,
        "PLUGIN_DATA": data_s,
        "MACHINA_CONTEXT_OS_PYTHON": sys.executable,
        **local["environment"],
    }
    rpc = StdioMCPClient(local["command"], BUNDLED_11.resolve(), env)
    try:
        discovered = rpc.request_modern("server/discover")["result"]
        assert discovered["supportedVersions"] == [PROTOCOL_VERSION]
        remembered = rpc.call_tool(
            "memory_remember",
            {"content": "OpenCode fixture memory", "category": "fact", "source": "opencode"},
        )
        assert remembered["structuredContent"]["project"] == "local"
        digest = rpc.call_tool("memory_digest", {"query": "OpenCode fixture memory"})
        assert "OpenCode fixture memory" in digest["content"][0]["text"]
    finally:
        rpc.close()


def _copy_plugin(tmp_path: Path, name: str) -> Path:
    target = tmp_path / name
    shutil.copytree(BUNDLED_11, target)
    return target


def test_plugin_validator_and_fixture_client_edge_cases(tmp_path: Path) -> None:
    # 1) Unknown top-level manifest field is reported and ignored (non-fatal).
    root = _copy_plugin(tmp_path, "unknown-field")
    manifest = json.loads((root / "plugin.json").read_text())
    manifest["futureMetadata"] = {"x": 1}
    (root / "plugin.json").write_text(json.dumps(manifest))
    result = validate_plugin(root)
    assert result["ok"] is True and any("futureMetadata" in w for w in result["warnings"])
    client = GenericAgentPluginsClient()
    assert any("futureMetadata" in w for w in client.load(root)["warnings"])

    # 2) Invalid JSON manifest is fatal to the plugin.
    root = _copy_plugin(tmp_path, "bad-manifest-json")
    (root / "plugin.json").write_text("{broken")
    assert validate_plugin(root)["ok"] is False
    with pytest.raises(PluginLoadError):
        GenericAgentPluginsClient().load(root)

    # 3) Unsupported schema identifier rejects instead of falling back.
    root = _copy_plugin(tmp_path, "bad-schema")
    manifest = json.loads((root / "plugin.json").read_text())
    manifest["$schema"] = "https://agent-plugins.org/schemas/9.9.9/plugin.schema.json"
    (root / "plugin.json").write_text(json.dumps(manifest))
    assert validate_plugin(root)["ok"] is False
    with pytest.raises(PluginLoadError, match="unsupported plugin"):
        GenericAgentPluginsClient().load(root)

    # 4) Invalid plugin name (uppercase / consecutive hyphens) is fatal.
    for bad_name in ("Upper-Case", "double--hyphen", "-lead", "a" * 65):
        root = _copy_plugin(tmp_path, f"bad-name-{abs(hash(bad_name))}")
        manifest = json.loads((root / "plugin.json").read_text())
        manifest["name"] = bad_name
        (root / "plugin.json").write_text(json.dumps(manifest))
        assert validate_plugin(root)["ok"] is False
        with pytest.raises(PluginLoadError):
            GenericAgentPluginsClient().load(root)

    # 5) MCP traversal / cwd escape / secret env / auth header / HTTP remote are invalid servers skipped
    # with isolation: other valid server and components still load.
    root = _copy_plugin(tmp_path, "bad-servers")
    mcp = json.loads((root / "mcp.json").read_text())
    mcp["mcpServers"].update(
        {
            "traversal": {"type": "stdio", "command": "../outside"},
            "cwd_escape": {
                "type": "stdio",
                "command": "./scripts/context-os-mcp",
                "cwd": "./../../etc",
            },
            "secret_env": {
                "type": "stdio",
                "command": "./scripts/context-os-mcp",
                "env": {"OPENAI_API_KEY": "sk-" + "a" * 24},
            },
            "auth_header": {
                "type": "streamable-http",
                "url": "https://example.com/mcp",
                "headers": {"Authorization": "Bearer abc"},
            },
            "insecure_http": {"type": "streamable-http", "url": "http://example.com/mcp"},
            "unknown_field": {
                "type": "stdio",
                "command": "./scripts/context-os-mcp",
                "shell": True,
            },
            "bad_type": {"type": "websocket", "url": "ws://x"},
        }
    )
    (root / "mcp.json").write_text(json.dumps(mcp))
    result = validate_plugin(root)
    assert result["mcp"]["valid"] is True  # top-level config valid; invalid entries are isolated
    statuses = {server["name"]: server["valid"] for server in result["mcp"]["servers"]}
    assert statuses["context-os"] is True
    for bad in (
        "traversal",
        "cwd_escape",
        "secret_env",
        "auth_header",
        "insecure_http",
        "unknown_field",
        "bad_type",
    ):
        assert statuses[bad] is False, bad
    assert result["ok"] is True  # per-spec invalid servers are skipped rather than fatal
    loaded = GenericAgentPluginsClient().load(root)
    assert set(loaded["servers"]) == {"context-os"}

    # 6) Mismatched mcp.json $schema disables MCP for the plugin but leaves skills intact.
    root = _copy_plugin(tmp_path, "schema-mismatch")
    mcp = json.loads((root / "mcp.json").read_text())
    mcp["$schema"] = "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json"
    (root / "mcp.json").write_text(json.dumps(mcp))
    result = validate_plugin(root)
    assert result["mcp"]["valid"] is False and result["ok"] is False
    loaded = GenericAgentPluginsClient().load(root)
    assert loaded["servers"] == {} and [s["name"] for s in loaded["skills"]] == ["context-os"]

    # 7) Invalid skill frontmatter skipped; sibling valid skill still loads.
    root = _copy_plugin(tmp_path, "bad-skill")
    bad_skill = root / "skills" / "broken-skill"
    bad_skill.mkdir()
    (bad_skill / "SKILL.md").write_text("---\nname: WrongName\ndescription: x\n---\nBody\n")
    result = validate_plugin(root)
    assert result["ok"] is True  # invalid skill is skipped, not fatal
    entries = {s["dir"]: s["valid"] for s in result["skills"]["skills"]}
    assert entries == {"context-os": True, "broken-skill": False}
    loaded = GenericAgentPluginsClient().load(root)
    assert [s["name"] for s in loaded["skills"]] == ["context-os"]
    assert any("broken-skill" in w for w in loaded["warnings"])

    # 8) Symlink escapes: SKILL.md escaping root is skipped by the client; validator reports the escape.
    outside = tmp_path / "outside-skill.md"
    outside.write_text("---\nname: escape\ndescription: escaped\n---\nBody\n")
    root = _copy_plugin(tmp_path, "symlink-skill")
    escape_dir = root / "skills" / "escape"
    escape_dir.mkdir()
    (escape_dir / "SKILL.md").symlink_to(outside)
    result = validate_plugin(root)
    assert result["ok"] is False and any("symlink" in e for e in result["errors"])
    loaded = GenericAgentPluginsClient().load(root)
    assert [s["name"] for s in loaded["skills"]] == ["context-os"]
    assert any("escape" in w for w in loaded["warnings"])
    # plugin.json escaping root via symlink makes the whole plugin invalid.
    root = _copy_plugin(tmp_path, "symlink-manifest")
    (root / "plugin.json").unlink()
    (root / "plugin.json").symlink_to(BUNDLED_10 / "plugin.json")
    assert validate_plugin(root)["ok"] is False
    with pytest.raises(PluginLoadError):
        GenericAgentPluginsClient().load(root)

    # 9) Broken hooks: unknown event and non-executable handler skipped with warnings; schema mismatch disables hooks.
    root = _copy_plugin(tmp_path, "bad-hooks")
    hooks = json.loads((root / "hooks.json").read_text())
    hooks["hooks"]["NotAnEvent"] = [{"command": "./hooks/session-start"}]
    hooks["hooks"]["Stop"] = [{"command": "./hooks/missing-script"}]
    (root / "hooks.json").write_text(json.dumps(hooks))
    result = validate_plugin(root)
    assert result["ok"] is True
    assert any("NotAnEvent" in w for w in result["warnings"])
    loaded = GenericAgentPluginsClient().load(root)
    assert set(loaded["hooks"]) == {"SessionStart"}
    hooks["$schema"] = "https://agent-plugins.org/schemas/1.0.0/hooks.schema.json"
    (root / "hooks.json").write_text(json.dumps(hooks))
    assert validate_plugin(root)["hooks"]["valid"] is False
    assert GenericAgentPluginsClient().load(root)["hooks"] == {}
    # 1.0 package ignores hooks.json as unsupported with a warning.
    root10 = tmp_path / "v10-with-hooks"
    shutil.copytree(BUNDLED_10, root10)
    (root10 / "hooks.json").write_text((BUNDLED_11 / "hooks.json").read_text())
    result10 = validate_plugin(root10)
    assert result10["ok"] is True and result10["hooks"]["supported"] is False
    assert GenericAgentPluginsClient(supported=("1.0.0",)).load(root10)["hooks"] == {}

    # 10) Non-empty install target, invalid source, and source containment.
    target = tmp_path / "install-target"
    target.mkdir()
    (target / "keep.txt").write_text("x")
    refused = install_plugin(target, version="1.1.0")
    assert refused["ok"] is False and refused["stage"] == "target"
    bad_source = tmp_path / "bad-source"
    bad_source.mkdir()
    (bad_source / "plugin.json").write_text("{}")
    assert install_plugin(tmp_path / "never", source=bad_source)["ok"] is False
    nested = install_plugin(BUNDLED_11 / "nested-target", version="1.1.0")
    assert nested["ok"] is False
    assert not (BUNDLED_11 / "nested-target").exists()
