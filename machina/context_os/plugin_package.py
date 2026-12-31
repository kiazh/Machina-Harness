"""Agent Plugins 1.0.0/1.1.0 package validator and installer for Context OS.

Implements the portable package contract from the Agent Plugins specification:
closed ``plugin.json`` manifest (unknown top-level fields reported and ignored),
fixed component discovery (``skills/``, ``mcp.json``, ``hooks.json``), package
path containment (symlinks included), placeholder-expansion rules, and
per-component failure isolation. Installation only copies files after
validation; it never executes repository or plugin code.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from machina.context_os.constants import AGENT_PLUGIN_VERSIONS, HOOK_EVENTS

__all__ = [
    "bundled_plugin_path",
    "install_plugin",
    "validate_plugin",
]

_PACKAGE_ROOT = Path(__file__).resolve().parent
_PLUGIN_DIRS = {"1.1.0": "agent_plugins/v1_1_0", "1.0.0": "agent_plugins/v1_0_0"}
_SUPPORTED_VERSIONS = ("1.1.0", "1.0.0")
_PLUGIN_NAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")
_SKILL_NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_HEADER_NAME_RE = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_SECRET_NAME_RE = re.compile(
    r"(?i)(api[_-]?key|token|secret|password|passwd|credential|authorization|cookie)"
)
_SECRET_VALUE_RE = re.compile(
    r"sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_MAX_SKILL_BYTES = 256 * 1024
_MAX_FRONTMATTER_BYTES = 64 * 1024


def bundled_plugin_path(version: str = "1.1.0") -> Path:
    if version not in _PLUGIN_DIRS:
        raise ValueError(f"unsupported Agent Plugins version {version!r}; choose 1.1.0 or 1.0.0")
    return _PACKAGE_ROOT / _PLUGIN_DIRS[version]


def _resolve_inside(root: Path, candidate: Path) -> Path | None:
    """Return the resolved path when it stays inside *root*, else None."""
    try:
        resolved_root = root.resolve(strict=True)
    except OSError:
        return None
    try:
        resolved = candidate.resolve(strict=False)
    except OSError:
        return None
    try:
        resolved.relative_to(resolved_root)
    except ValueError:
        return None
    return resolved


def _is_regular_file_inside(root: Path, candidate: Path) -> bool:
    resolved = _resolve_inside(root, candidate)
    if resolved is None or not resolved.is_file():
        return False
    return True


def _is_dir_inside(root: Path, candidate: Path) -> bool:
    resolved = _resolve_inside(root, candidate)
    if resolved is None or not resolved.is_dir():
        return False
    return True


def _scan_package_symlinks(root: Path) -> list[str]:
    errors: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in list(dirnames) + list(filenames):
            path = Path(dirpath) / name
            if path.is_symlink() and _resolve_inside(root, path) is None:
                errors.append(
                    f"package path escapes plugin root via symlink: {path.relative_to(root)}"
                )
    return errors


# ── Manifest ─────────────────────────────────────────────────────────────────


def _validate_manifest(root: Path) -> tuple[dict[str, Any] | None, list[str], list[str], str]:
    errors: list[str] = []
    warnings: list[str] = []
    manifest_path = root / "plugin.json"
    resolved = _resolve_inside(root, manifest_path)
    if resolved is None:
        return None, ["plugin.json resolves outside the plugin root"], warnings, ""
    if not resolved.is_file():
        return None, ["plugin.json is missing or not a regular file"], warnings, ""
    try:
        data = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return None, [f"plugin.json is not valid JSON: {type(error).__name__}"], warnings, ""
    if not isinstance(data, dict):
        return None, ["plugin.json must contain a JSON object"], warnings, ""
    schema = data.get("$schema")
    if not isinstance(schema, str) or not schema:
        return None, ["plugin.json requires a canonical $schema string"], warnings, ""
    version = ""
    for candidate, info in AGENT_PLUGIN_VERSIONS.items():
        if schema == info["plugin_schema"]:
            version = candidate
            break
    if not version:
        return None, [f"unsupported or unrecognized Agent Plugins $schema: {schema}"], warnings, ""
    permitted = {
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
        permitted |= {"displayName", "privacyPolicyUrl", "termsOfServiceUrl"}
    for key in sorted(set(data) - permitted):
        warnings.append(f"plugin.json unknown top-level field reported and ignored: {key}")
    name = data.get("name")
    if (
        not isinstance(name, str)
        or not (1 <= len(name) <= 64)
        or not _PLUGIN_NAME_RE.fullmatch(name)
        or "--" in name
        or ".." in name
    ):
        errors.append(
            "plugin.json name must be 1-64 lowercase alphanumerics/hyphens/periods, start and end alphanumeric, without -- or .."
        )
    for field in ("version", "description", "homepage", "repository", "license"):
        if field in data and not isinstance(data[field], str):
            errors.append(f"plugin.json {field} must be a string")
    if version == "1.1.0":
        for field in ("displayName", "privacyPolicyUrl", "termsOfServiceUrl"):
            if field in data and not isinstance(data[field], str):
                errors.append(f"plugin.json {field} must be a string")
    if "author" in data:
        author = data["author"]
        if not isinstance(author, dict):
            errors.append("plugin.json author must be an object")
        else:
            extra = set(author) - {"name", "email", "url"}
            if extra:
                errors.append(
                    f"plugin.json author has unknown field(s): {', '.join(sorted(extra))}"
                )
            for key, value in author.items():
                if not isinstance(value, str):
                    errors.append(f"plugin.json author.{key} must be a string")
    if "keywords" in data:
        keywords = data["keywords"]
        if not isinstance(keywords, list) or any(not isinstance(item, str) for item in keywords):
            errors.append("plugin.json keywords must be an array of strings")
    if "extensions" in data:
        extensions = data["extensions"]
        if not isinstance(extensions, dict) or any(
            not isinstance(v, dict) for v in extensions.values()
        ):
            errors.append("plugin.json extensions must be an object of namespace objects")
    if errors:
        return None, errors, warnings, version
    return data, [], warnings, version


# ── Skills ───────────────────────────────────────────────────────────────────


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str, str | None]:
    """Minimal Agent Skills frontmatter parser for simple YAML scalars/blocks."""
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return {}, text, "SKILL.md must start with YAML frontmatter delimited by ---"
    end_index = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end_index = index
            break
    if end_index is None:
        return {}, text, "SKILL.md frontmatter is missing its closing ---"
    front_text = "".join(lines[1:end_index])
    if len(front_text.encode("utf-8", "replace")) > _MAX_FRONTMATTER_BYTES:
        return {}, text, "SKILL.md frontmatter exceeds 64 KB"
    body = "".join(lines[end_index + 1 :])
    data: dict[str, Any] = {}
    current_key: str | None = None
    block_lines: list[str] = []
    block_style = ""
    for raw_line in front_text.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            if current_key and block_style:
                block_lines.append("")
            continue
        if raw_line[0] in (" ", "\t"):
            if current_key and block_style:
                block_lines.append(raw_line.strip())
                continue
            if current_key and current_key == "metadata":
                continue
            return {}, text, f"invalid frontmatter indentation for {current_key or 'value'}"
        if ":" not in raw_line:
            return {}, text, "frontmatter line must be key: value"
        key, value = raw_line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if current_key and block_style:
            data[current_key] = (" " if block_style == ">" else "\n").join(block_lines).strip()
            block_lines = []
            block_style = ""
        current_key = key
        if value in (">", "|", ">-", "|-"):
            block_style = ">" if value.startswith(">") else "|"
            block_lines = []
            continue
        if key == "metadata":
            data[key] = {}
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        data[key] = value
    if current_key and block_style:
        data[current_key] = (" " if block_style == ">" else "\n").join(block_lines).strip()
    return data, body, None


def _validate_skill(root: Path, skill_dir: Path) -> dict[str, Any]:
    name = skill_dir.name
    entry: dict[str, Any] = {
        "dir": name,
        "path": str(skill_dir.relative_to(root)),
        "name": "",
        "valid": False,
    }
    skill_file = skill_dir / "SKILL.md"
    if not _is_regular_file_inside(root, skill_file):
        entry["error"] = "SKILL.md resolves outside the plugin root or is not a regular file"
        return entry
    resolved = _resolve_inside(root, skill_file) or skill_file
    try:
        size = resolved.stat().st_size
        if size > _MAX_SKILL_BYTES:
            entry["error"] = "SKILL.md exceeds the 256 KB skill bound"
            return entry
        text = resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        entry["error"] = f"SKILL.md cannot be read as UTF-8: {type(error).__name__}"
        return entry
    front, body, error = _parse_frontmatter(text)
    if error:
        entry["error"] = error
        return entry
    skill_name = front.get("name")
    description = front.get("description")
    if (
        not isinstance(skill_name, str)
        or not (1 <= len(skill_name) <= 64)
        or not _SKILL_NAME_RE.fullmatch(skill_name)
    ):
        entry["error"] = (
            "skill name must be 1-64 lowercase letters/digits/hyphens without leading/trailing/double hyphens"
        )
        return entry
    if skill_name != name:
        entry["error"] = f"skill name {skill_name!r} must match parent directory name {name!r}"
        return entry
    if not isinstance(description, str) or not description.strip() or len(description) > 1024:
        entry["error"] = "skill description must be a non-empty string of at most 1024 characters"
        return entry
    if "compatibility" in front and (
        not isinstance(front["compatibility"], str) or len(front["compatibility"]) > 500
    ):
        entry["error"] = "skill compatibility must be a string of at most 500 characters"
        return entry
    if not body.strip():
        entry["error"] = "SKILL.md body must contain instructions"
        return entry
    entry.update({"name": skill_name, "description": description, "valid": True})
    return entry


def _validate_skills(root: Path) -> dict[str, Any]:
    component: dict[str, Any] = {
        "present": False,
        "valid": True,
        "skills": [],
        "errors": [],
        "warnings": [],
    }
    skills_dir = root / "skills"
    if not skills_dir.exists() and not skills_dir.is_symlink():
        return component
    component["present"] = True
    if not _is_dir_inside(root, skills_dir):
        component["valid"] = False
        component["errors"].append("skills/ does not resolve to a directory inside the plugin root")
        return component
    resolved_root = root.resolve(strict=True)
    for child in sorted(skills_dir.iterdir(), key=lambda p: p.name):
        if not child.is_dir():
            continue
        skill_md = child / "SKILL.md"
        if not skill_md.exists() and not skill_md.is_symlink():
            continue
        resolved_child = _resolve_inside(resolved_root, child)
        if resolved_child is None or resolved_child != child.resolve(strict=False):
            component["warnings"].append(
                f"skill {child.name!r} skipped: resolves outside the plugin root"
            )
            continue
        if not _is_regular_file_inside(root, skill_md):
            component["warnings"].append(
                f"skill {child.name!r} skipped: SKILL.md resolves outside the plugin root"
            )
            continue
        entry = _validate_skill(root, child)
        component["skills"].append(entry)
        if not entry["valid"]:
            component["warnings"].append(
                f"skill {child.name!r} skipped: {entry.get('error', 'invalid')}"
            )
    return component


# ── MCP configuration ────────────────────────────────────────────────────────


def _expand_arg_strings(args: list[str], replacements: dict[str, str]) -> list[str]:
    out = []
    for item in args:
        for key, value in replacements.items():
            item = item.replace(key, value)
        out.append(item)
    return out


def _placeholder_cwd_ok(cwd: str, root: Path) -> tuple[bool, str]:
    if cwd.startswith("./"):
        resolved = _resolve_inside(root, root / cwd[2:])
        if resolved is None:
            return False, "cwd escapes the plugin root"
        return True, ""
    if cwd == "${PLUGIN_ROOT}":
        return True, ""
    if cwd.startswith("${PLUGIN_ROOT}/"):
        resolved = _resolve_inside(root, root / cwd[len("${PLUGIN_ROOT}/") :])
        if resolved is None:
            return False, "cwd escapes the plugin root"
        return True, ""
    if cwd == "${PLUGIN_DATA}":
        return True, ""
    if cwd.startswith("${PLUGIN_DATA}/"):
        remainder = cwd[len("${PLUGIN_DATA}/") :]
        parts = Path(remainder).parts
        if ".." in parts or Path(remainder).is_absolute():
            return False, "cwd escapes PLUGIN_DATA"
        return True, ""
    return False, "cwd must be ./-relative, ${PLUGIN_ROOT}-rooted, or ${PLUGIN_DATA}-rooted"


def _validate_command_token(root: Path, command: str, *, require_executable: bool = True) -> str:
    if not isinstance(command, str) or not command:
        return "command must be a non-empty string"
    if any(ch.isspace() for ch in command) or "\x00" in command:
        return "command must be a single executable token, not a shell command string"
    if "${" in command:
        return "placeholder expansion is not allowed in command"
    if command.startswith("./"):
        resolved = _resolve_inside(root, root / command[2:])
        if resolved is None:
            return "command escapes the plugin root"
        if not resolved.is_file():
            return "plugin-relative command does not resolve to a regular file"
        mode = resolved.stat().st_mode
        if require_executable and not (mode & stat.S_IXUSR):
            return "plugin-relative command is not executable"
        return ""
    if "/" in command or "\\" in command:
        if command.startswith("/") or command.startswith("../") or "/../" in command:
            return "absolute or escaping command paths are not allowed"
        return "command must be a bare executable name or a ./-relative path inside the plugin root"
    return ""


def _secret_scan(name: str, value: str, *, kind: str) -> str:
    if _SECRET_NAME_RE.search(name):
        # Environment/header names that look like credentials are never package data.
        return f"{kind} entry {name!r} must not embed credentials or secrets"
    if _SECRET_VALUE_RE.search(value):
        return f"{kind} entry {name!r} contains a credential-like value; secrets belong in 0600 local files"
    return ""


def _validate_mcp_server(root: Path, name: str, entry: Any, version: str) -> dict[str, Any]:
    result: dict[str, Any] = {"name": name, "type": "", "valid": False, "error": ""}
    if not isinstance(entry, dict):
        result["error"] = "server entry must be an object"
        return result
    server_type = entry.get("type")
    result["type"] = server_type if isinstance(server_type, str) else ""
    if server_type not in ("stdio", "streamable-http", "sse"):
        result["error"] = "server type must be stdio, streamable-http, or sse"
        return result
    if server_type == "stdio":
        allowed = {"type", "command", "args", "env", "cwd", "extensions"}
        unknown = set(entry) - allowed
        if unknown:
            result["error"] = f"stdio server has unknown field(s): {', '.join(sorted(unknown))}"
            return result
        if "command" not in entry:
            result["error"] = "stdio server requires command"
            return result
        err = _validate_command_token(root, entry["command"])
        if err:
            result["error"] = err
            return result
        if "args" in entry:
            args = entry["args"]
            if not isinstance(args, list) or any(not isinstance(item, str) for item in args):
                result["error"] = "stdio server args must be an array of strings"
                return result
        if "env" in entry:
            env = entry["env"]
            if not isinstance(env, dict):
                result["error"] = "stdio server env must be an object of strings"
                return result
            for key, value in env.items():
                if not isinstance(key, str) or not isinstance(value, str):
                    result["error"] = "stdio server env must be an object of strings"
                    return result
                if key in ("PLUGIN_ROOT", "PLUGIN_DATA"):
                    result["error"] = f"stdio server env must not define reserved variable {key}"
                    return result
                secret_error = _secret_scan(key, value, kind="env")
                if secret_error:
                    result["error"] = secret_error
                    return result
        if "cwd" in entry:
            if not isinstance(entry["cwd"], str):
                result["error"] = "stdio server cwd must be a string"
                return result
            ok, why = _placeholder_cwd_ok(entry["cwd"], root)
            if not ok:
                result["error"] = why
                return result
    else:
        allowed = {"type", "url", "headers", "extensions"}
        unknown = set(entry) - allowed
        if unknown:
            result["error"] = (
                f"{server_type} server has unknown field(s): {', '.join(sorted(unknown))}"
            )
            return result
        if "url" not in entry or not isinstance(entry["url"], str) or not entry["url"]:
            result["error"] = f"{server_type} server requires a url string"
            return result
        url = entry["url"]
        if "${" in url:
            result["error"] = "placeholder expansion is not allowed in url"
            return result
        try:
            parts = urlsplit(url)
        except ValueError:
            result["error"] = "server url is malformed"
            return result
        if parts.scheme not in ("http", "https") or not parts.hostname:
            result["error"] = "server url must be an absolute http or https URL"
            return result
        if parts.username or parts.password:
            result["error"] = "server url must not contain user information"
            return result
        if parts.fragment:
            result["error"] = "server url must not contain a fragment"
            return result
        host = parts.hostname.lower()
        if parts.scheme == "http" and host not in _LOOPBACK_HOSTS:
            if not re.match(r"^127\.\d+\.\d+\.\d+$", host):
                result["error"] = "non-loopback server url must use https"
                return result
        if "headers" in entry:
            headers = entry["headers"]
            if not isinstance(headers, dict):
                result["error"] = "server headers must be an object of strings"
                return result
            seen_names: set[str] = set()
            for header_name, header_value in headers.items():
                if not isinstance(header_name, str) or not isinstance(header_value, str):
                    result["error"] = "server headers must be an object of strings"
                    return result
                if not _HEADER_NAME_RE.fullmatch(header_name):
                    result["error"] = f"invalid header name {header_name!r}"
                    return result
                lowered = header_name.lower()
                if lowered in seen_names:
                    result["error"] = f"duplicate header name {header_name!r} (case-insensitive)"
                    return result
                seen_names.add(lowered)
                if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in header_value):
                    result["error"] = f"header {header_name!r} contains control characters"
                    return result
                if lowered in ("authorization", "proxy-authorization", "cookie"):
                    result["error"] = (
                        f"header {header_name!r} must not embed credentials; authorization is client-managed"
                    )
                    return result
                secret_error = _secret_scan(header_name, header_value, kind="header")
                if secret_error:
                    result["error"] = secret_error
                    return result
    if "extensions" in entry and (
        not isinstance(entry["extensions"], dict)
        or any(not isinstance(value, dict) for value in entry["extensions"].values())
    ):
        result["error"] = "server extensions must be an object of namespace objects"
        return result
    result["valid"] = True
    return result


def _validate_mcp(root: Path, version: str) -> dict[str, Any]:
    component: dict[str, Any] = {
        "present": False,
        "valid": True,
        "servers": [],
        "errors": [],
        "warnings": [],
    }
    path = root / "mcp.json"
    if not path.exists() and not path.is_symlink():
        return component
    component["present"] = True
    if not _is_regular_file_inside(root, path):
        component["valid"] = False
        component["errors"].append(
            "mcp.json resolves outside the plugin root or is not a regular file"
        )
        return component
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        component["valid"] = False
        component["errors"].append(f"mcp.json is not valid JSON: {type(error).__name__}")
        return component
    if not isinstance(data, dict):
        component["valid"] = False
        component["errors"].append("mcp.json must contain a JSON object")
        return component
    unknown = set(data) - {"$schema", "mcpServers"}
    if unknown:
        component["valid"] = False
        component["errors"].append(
            f"mcp.json has unknown top-level field(s): {', '.join(sorted(unknown))}"
        )
        return component
    expected_schema = AGENT_PLUGIN_VERSIONS[version]["mcp_schema"]
    if data.get("$schema") != expected_schema:
        component["valid"] = False
        component["errors"].append(
            f"mcp.json $schema must be {expected_schema!r} to match plugin.json"
        )
        return component
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        component["valid"] = False
        component["errors"].append("mcp.json mcpServers must be an object")
        return component
    for server_name in sorted(servers):
        server = _validate_mcp_server(root, server_name, servers[server_name], version)
        component["servers"].append(server)
        if not server["valid"]:
            component["warnings"].append(f"MCP server {server_name!r} skipped: {server['error']}")
    return component


# ── Hooks ────────────────────────────────────────────────────────────────────


def _validate_hooks(root: Path, version: str) -> dict[str, Any]:
    component: dict[str, Any] = {
        "present": False,
        "valid": True,
        "supported": AGENT_PLUGIN_VERSIONS[version]["hooks"],
        "handlers": [],
        "errors": [],
        "warnings": [],
    }
    path = root / "hooks.json"
    if not path.exists() and not path.is_symlink():
        return component
    component["present"] = True
    if not component["supported"]:
        component["warnings"].append(
            "hooks.json is ignored because Agent Plugins 1.0.0 has no portable hooks component"
        )
        return component
    if not _is_regular_file_inside(root, path):
        component["valid"] = False
        component["errors"].append(
            "hooks.json resolves outside the plugin root or is not a regular file"
        )
        return component
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        component["valid"] = False
        component["errors"].append(f"hooks.json is not valid JSON: {type(error).__name__}")
        return component
    if not isinstance(data, dict):
        component["valid"] = False
        component["errors"].append("hooks.json must contain a JSON object")
        return component
    unknown = set(data) - {"$schema", "hooks"}
    if unknown:
        component["valid"] = False
        component["errors"].append(
            f"hooks.json has unknown top-level field(s): {', '.join(sorted(unknown))}"
        )
        return component
    expected_schema = AGENT_PLUGIN_VERSIONS[version]["hooks_schema"]
    if data.get("$schema") != expected_schema:
        component["valid"] = False
        component["errors"].append(
            f"hooks.json $schema must be {expected_schema!r} to match plugin.json"
        )
        return component
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        component["valid"] = False
        component["errors"].append("hooks.json hooks must be an object")
        return component
    for event_name in sorted(hooks):
        handlers = hooks[event_name]
        if event_name not in HOOK_EVENTS:
            component["warnings"].append(f"hooks event {event_name!r} skipped: unknown event name")
            continue
        if not isinstance(handlers, list) or not handlers:
            component["warnings"].append(
                f"hooks event {event_name!r} skipped: value must be a non-empty array"
            )
            continue
        for index, handler in enumerate(handlers):
            entry: dict[str, Any] = {
                "event": event_name,
                "index": index,
                "valid": False,
                "error": "",
            }
            if not isinstance(handler, dict):
                entry["error"] = "handler must be an object"
            else:
                allowed = {"command", "args", "extensions"}
                extra = set(handler) - allowed
                if extra:
                    entry["error"] = f"handler has unknown field(s): {', '.join(sorted(extra))}"
                elif "command" not in handler:
                    entry["error"] = "handler requires command"
                elif "args" in handler and (
                    not isinstance(handler["args"], list)
                    or any(not isinstance(item, str) for item in handler["args"])
                ):
                    entry["error"] = "handler args must be an array of strings"
                elif "extensions" in handler and (
                    not isinstance(handler["extensions"], dict)
                    or any(not isinstance(value, dict) for value in handler["extensions"].values())
                ):
                    entry["error"] = "handler extensions must be an object of namespace objects"
                else:
                    command_error = _validate_command_token(root, handler["command"])
                    if command_error:
                        entry["error"] = command_error
                    else:
                        entry["valid"] = True
            component["handlers"].append(entry)
            if not entry["valid"]:
                component["warnings"].append(
                    f"hook handler {event_name}[{index}] skipped: {entry['error']}"
                )
    return component


# ── Public API ───────────────────────────────────────────────────────────────


def validate_plugin(root: str | Path) -> dict[str, Any]:
    """Validate an Agent Plugins package against 1.0.0 or 1.1.0 (selected by $schema)."""
    path = Path(root).expanduser()
    errors: list[str] = []
    warnings: list[str] = []
    result: dict[str, Any] = {
        "ok": False,
        "root": str(path),
        "spec_version": "",
        "name": "",
        "manifest": {"valid": False, "errors": [], "warnings": []},
        "skills": {"present": False, "valid": True, "skills": [], "errors": [], "warnings": []},
        "mcp": {"present": False, "valid": True, "servers": [], "errors": [], "warnings": []},
        "hooks": {
            "present": False,
            "valid": True,
            "supported": False,
            "handlers": [],
            "errors": [],
            "warnings": [],
        },
        "errors": errors,
        "warnings": warnings,
    }
    try:
        resolved_root = path.resolve(strict=True)
    except OSError:
        errors.append("plugin root does not exist")
        return result
    if not resolved_root.is_dir():
        errors.append("plugin root must be a directory")
        return result
    result["root"] = str(resolved_root)
    symlink_errors = _scan_package_symlinks(resolved_root)
    manifest, manifest_errors, manifest_warnings, version = _validate_manifest(resolved_root)
    result["manifest"] = {
        "valid": manifest is not None and not manifest_errors,
        "errors": manifest_errors,
        "warnings": manifest_warnings,
    }
    result["spec_version"] = version
    warnings.extend(manifest_warnings)
    if symlink_errors:
        errors.extend(symlink_errors)
    if manifest is None or manifest_errors:
        errors.extend(manifest_errors)
        return result
    result["name"] = str(manifest.get("name", ""))
    result["skills"] = _validate_skills(resolved_root)
    result["mcp"] = _validate_mcp(resolved_root, version)
    result["hooks"] = _validate_hooks(resolved_root, version)
    for component_name in ("skills", "mcp", "hooks"):
        component = result[component_name]
        warnings.extend(component.get("warnings", []))
        for message in component.get("errors", []):
            errors.append(f"{component_name}: {message}")
    result["ok"] = not errors
    return result


def install_plugin(
    target: str | Path,
    *,
    version: str = "1.1.0",
    source: str | Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Copy a validated plugin package to *target* without executing any code."""
    src = Path(source).expanduser() if source is not None else bundled_plugin_path(version)
    validation = validate_plugin(src)
    if not validation["ok"]:
        return {
            "ok": False,
            "stage": "source_validation",
            "validation": validation,
            "target": str(target),
        }
    src_resolved = src.resolve(strict=True)
    dest = Path(target).expanduser()
    try:
        dest_resolved = dest.resolve(strict=False)
    except OSError:
        return {"ok": False, "stage": "target", "error": "invalid target path", "target": str(dest)}
    try:
        dest_resolved.relative_to(src_resolved)
        return {
            "ok": False,
            "stage": "target",
            "error": "target must not be inside the plugin source",
            "target": str(dest),
        }
    except ValueError:
        pass
    try:
        src_resolved.relative_to(dest_resolved)
        return {
            "ok": False,
            "stage": "target",
            "error": "target must not contain the plugin source",
            "target": str(dest),
        }
    except ValueError:
        pass
    if dest.exists():
        if not dest_resolved.is_dir():
            return {
                "ok": False,
                "stage": "target",
                "error": "target exists and is not a directory",
                "target": str(dest),
            }
        try:
            existing = list(dest_resolved.iterdir())
        except OSError as error:
            return {
                "ok": False,
                "stage": "target",
                "error": f"cannot inspect target: {error}",
                "target": str(dest),
            }
        if existing and not force:
            return {
                "ok": False,
                "stage": "target",
                "error": "target directory is not empty; pass --force to overwrite",
                "target": str(dest),
            }
        if existing and force:
            for child in existing:
                if child.is_symlink() or child.is_file():
                    child.unlink()
                elif child.is_dir():
                    shutil.rmtree(child)
    dest_resolved.mkdir(parents=True, exist_ok=True)
    for dirpath, dirnames, filenames in os.walk(src_resolved):
        rel = Path(dirpath).relative_to(src_resolved)
        (dest_resolved / rel).mkdir(parents=True, exist_ok=True)
        for filename in filenames:
            source_file = Path(dirpath) / filename
            if source_file.is_symlink():
                return {
                    "ok": False,
                    "stage": "copy",
                    "error": "source package contains a symlink",
                    "target": str(dest),
                }
            destination = dest_resolved / rel / filename
            shutil.copy2(source_file, destination)
    post = validate_plugin(dest_resolved)
    return {
        "ok": post["ok"],
        "stage": "installed" if post["ok"] else "target_validation",
        "target": str(dest_resolved),
        "version": post.get("spec_version", ""),
        "name": post.get("name", ""),
        "validation": post,
    }
