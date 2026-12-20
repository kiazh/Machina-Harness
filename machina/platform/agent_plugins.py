"""Agent Plugins 1.0/1.1 validation, managed import/export, and capability review.

Implements the portable package format published at agent-plugins.org:

* a directory with a closed ``plugin.json`` manifest (1.0.0 or 1.1.0 schema),
* optional ``skills/`` (Agent Skills), ``mcp.json`` (stdio / Streamable HTTP /
  legacy SSE entries), and 1.1-only ``hooks.json`` lifecycle handlers,
* plugin-root path containment for every package path, ``PLUGIN_ROOT`` /
  ``PLUGIN_DATA`` environment and single-pass placeholder expansion.

Nothing in this module executes plugin code, hooks, or MCP servers. Import
copies regular files only (bounded by count/size) into a managed directory and
records an explicit capability allowlist; MCP server launch and hooks remain
disabled until the reviewer allows them. Validation reports redact credential-
shaped values and never echo header/env values.
"""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

import yaml

from machina.memory.redaction import redact_secrets

AGENT_PLUGIN_SCHEMA_VERSIONS = {
    "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json": "1.0.0",
    "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json": "1.1.0",
}
SUPPORTED_AGENT_PLUGIN_VERSIONS = tuple(sorted(set(AGENT_PLUGIN_SCHEMA_VERSIONS.values())))
TASKS_EXTENSION_ID = "io.modelcontextprotocol/tasks"

MAX_MANIFEST_BYTES = 1_000_000
MAX_COMPONENT_JSON_BYTES = 1_000_000
MAX_SKILL_BYTES = 512_000
MAX_SKILLS_PER_PLUGIN = 64
MAX_MCP_SERVERS_PER_PLUGIN = 64
MAX_HOOK_HANDLERS_PER_EVENT = 32
MAX_ARGS_PER_HANDLER = 64
MAX_ENV_ENTRIES = 64
MAX_HEADER_ENTRIES = 64
MAX_URL_CHARS = 2048
MAX_FIELD_CHARS = 4096
MAX_COPY_FILES = 512
MAX_COPY_FILE_BYTES = 8 * 1024 * 1024
MAX_COPY_TOTAL_BYTES = 32 * 1024 * 1024
MAX_EXPORT_PLUGIN_NAME = 64

_PLUGIN_NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,62}[a-z0-9])?$")
_SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_BARE_COMMAND_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]{1,128}$")
_SENSITIVE_HEADERS = frozenset(
    {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key"}
)
_PATH_KEYS_1_0 = frozenset(
    {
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
)
_PATH_KEYS_1_1 = _PATH_KEYS_1_0 | {"displayName", "privacyPolicyUrl", "termsOfServiceUrl"}
_AUTHOR_KEYS = frozenset({"name", "email", "url"})
_MCP_ALLOWED_KEYS = ("skills", "mcp", "hooks")


class AgentPluginError(ValueError):
    """A managed Agent Plugin operation was refused."""


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _redact_text(value: Any, limit: int = 300) -> str:
    text = str(value or "")
    try:
        text = redact_secrets(text).text
    except Exception:
        text = "[redaction unavailable]"
    text = " ".join(text.split())
    return text[:limit]


def _error(
    code: str, message: str, *, component: str = "plugin", entry: str = ""
) -> dict[str, str]:
    item = {"code": code, "component": component, "message": _redact_text(message)}
    if entry:
        item["entry"] = _redact_text(entry, 100)
    return item


def _warning(
    code: str, message: str, *, component: str = "plugin", entry: str = ""
) -> dict[str, str]:
    item = {"code": code, "component": component, "message": _redact_text(message)}
    if entry:
        item["entry"] = _redact_text(entry, 100)
    return item


def _plugin_schema_uri(version: str) -> str:
    for uri, value in AGENT_PLUGIN_SCHEMA_VERSIONS.items():
        if value == version:
            return uri
    raise KeyError(version)


def _safe_relative_path(value: str) -> bool:
    if not isinstance(value, str) or not value or len(value) > MAX_FIELD_CHARS:
        return False
    if "\x00" in value or "\\" in value:
        return False
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("..", "") for part in path.parts):
        return False
    return True


def _resolve_within(root: Path, relative: str, *, must_exist: bool = True) -> Path | None:
    """Resolve a package-relative path, refusing escapes outside *root*."""
    if not isinstance(relative, str) or "\x00" in relative or "\n" in relative or "\r" in relative:
        return None
    candidate = Path(relative)
    if candidate.is_absolute():
        return None
    try:
        resolved = (root / candidate).resolve(strict=must_exist)
    except (OSError, RuntimeError, ValueError):
        return None
    try:
        if not resolved.is_relative_to(root):
            return None
    except ValueError:
        return None
    return resolved


def _resolve_root(relative: str, root: Path, data_root: Path) -> Path | None:
    """Resolve a cwd rooted in PLUGIN_ROOT or PLUGIN_DATA after expansion."""
    raw = relative
    if raw == "${PLUGIN_ROOT}" or raw.startswith("${PLUGIN_ROOT}/"):
        suffix = raw[len("${PLUGIN_ROOT}") :].lstrip("/")
        return _resolve_within(root, suffix, must_exist=False) if suffix else root
    if raw == "${PLUGIN_DATA}" or raw.startswith("${PLUGIN_DATA}/"):
        suffix = raw[len("${PLUGIN_DATA}") :].lstrip("/")
        base = data_root.resolve(strict=False)
        target = (base / suffix).resolve(strict=False) if suffix else base
        try:
            return target if target.is_relative_to(base) else None
        except ValueError:
            return None
    if raw.startswith("./"):
        return _resolve_within(root, raw[2:], must_exist=False)
    return None


def _expand_placeholders(text: str, root: Path, data_dir: Path) -> str:
    values = {"PLUGIN_ROOT": str(root), "PLUGIN_DATA": str(data_dir)}
    return re.sub(
        r"\$\{(PLUGIN_ROOT|PLUGIN_DATA)\}",
        lambda match: values[match.group(1)],
        text,
    )


def _load_json_file(
    path: Path,
    *,
    max_bytes: int,
    code_prefix: str,
    component: str,
    errors: list[dict[str, str]],
) -> Any | None:
    try:
        with path.open("rb") as handle:
            raw = handle.read(max_bytes + 1)
    except OSError as exc:
        errors.append(
            _error(
                f"{code_prefix}_unreadable",
                f"cannot read file: {type(exc).__name__}",
                component=component,
            )
        )
        return None
    if len(raw) > max_bytes:
        errors.append(
            _error(
                f"{code_prefix}_too_large", f"JSON exceeds {max_bytes} bytes", component=component
            )
        )
        return None
    if not raw.strip():
        errors.append(
            _error(f"{code_prefix}_invalid_json", "JSON file is empty", component=component)
        )
        return None

    def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate key {key!r}")
            result[key] = value
        return result

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (UnicodeDecodeError, ValueError) as exc:
        errors.append(
            _error(f"{code_prefix}_invalid_json", f"invalid JSON: {exc}", component=component)
        )
        return None


def validate_plugin_name(name: Any) -> bool:
    if not isinstance(name, str) or not 1 <= len(name) <= MAX_EXPORT_PLUGIN_NAME:
        return False
    if not _PLUGIN_NAME_RE.fullmatch(name):
        return False
    return "--" not in name and ".." not in name


def _validate_manifest(
    payload: Any, errors: list[dict[str, str]], warnings: list[dict[str, str]]
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate ``plugin.json`` per versions 1.0.0/1.1.0.

    Returns ``(normalized_manifest, schema_version)``. Unknown top-level fields
    are reported and ignored; every other violation is fatal.
    """
    if not isinstance(payload, dict):
        errors.append(_error("manifest_not_object", "plugin.json must be a JSON object"))
        return None, None
    schema = payload.get("$schema")
    version = AGENT_PLUGIN_SCHEMA_VERSIONS.get(schema) if isinstance(schema, str) else None
    if version is None:
        errors.append(
            _error(
                "unsupported_schema_version",
                f"unsupported or missing $schema {schema!r}; supported: "
                + ", ".join(AGENT_PLUGIN_SCHEMA_VERSIONS),
            )
        )
        return None, None
    allowed_keys = _PATH_KEYS_1_1 if version == "1.1.0" else _PATH_KEYS_1_0
    normalized: dict[str, Any] = {"$schema": schema}
    fatal = False
    for key in payload:
        if key not in allowed_keys:
            warnings.append(_warning("unknown_field", f"ignoring unknown top-level field {key!r}"))
    name = payload.get("name")
    if not isinstance(name, str) or not validate_plugin_name(name):
        errors.append(
            _error(
                "invalid_name",
                "name must be 1-64 lowercase alphanumerics, '.', or '-' and start/end alphanumeric without '--' or '..'",
            )
        )
        fatal = True
    else:
        normalized["name"] = name
    for key in (
        "version",
        "description",
        "displayName",
        "homepage",
        "repository",
        "license",
        "privacyPolicyUrl",
        "termsOfServiceUrl",
    ):
        if key not in payload or key not in allowed_keys:
            continue
        value = payload[key]
        if not isinstance(value, str):
            errors.append(_error(f"invalid_{key}", f"{key} must be a string"))
            fatal = True
        elif len(value) > MAX_FIELD_CHARS:
            errors.append(_error(f"invalid_{key}", f"{key} exceeds {MAX_FIELD_CHARS} characters"))
            fatal = True
        else:
            normalized[key] = value
    if "author" in payload and "author" in allowed_keys:
        author = payload["author"]
        if not isinstance(author, dict):
            errors.append(_error("invalid_author", "author must be an object"))
            fatal = True
        else:
            for key, value in author.items():
                if key not in _AUTHOR_KEYS or not isinstance(value, str):
                    errors.append(
                        _error(
                            "invalid_author", "author may contain only string name/email/url fields"
                        )
                    )
                    fatal = True
                    break
                if len(value) > MAX_FIELD_CHARS:
                    errors.append(_error("invalid_author", "author field is too long"))
                    fatal = True
                    break
            else:
                normalized["author"] = dict(author)
    if "keywords" in payload and "keywords" in allowed_keys:
        keywords = payload["keywords"]
        if not isinstance(keywords, list) or any(not isinstance(item, str) for item in keywords):
            errors.append(_error("invalid_keywords", "keywords must be a list of strings"))
            fatal = True
        elif len(keywords) > 128 or any(len(item) > 200 for item in keywords):
            errors.append(_error("invalid_keywords", "keywords exceed bounds"))
            fatal = True
        else:
            normalized["keywords"] = list(keywords)
    if "extensions" in payload:
        extensions = payload["extensions"]
        if not isinstance(extensions, dict):
            if version == "1.1.0":
                errors.append(_error("invalid_extensions", "extensions must be an object"))
                fatal = True
            else:
                warnings.append(
                    _warning("invalid_extensions", "ignoring non-object extensions field")
                )
                normalized["extensions"] = {}
        else:
            clean: dict[str, Any] = {}
            for namespace, value in extensions.items():
                if not isinstance(namespace, str) or not namespace:
                    errors.append(
                        _error(
                            "invalid_extensions", "extension namespaces must be non-empty strings"
                        )
                    )
                    fatal = True
                    break
                if not isinstance(value, dict):
                    if version == "1.1.0":
                        errors.append(
                            _error(
                                "invalid_extensions",
                                f"extension {namespace!r} value must be an object",
                            )
                        )
                        fatal = True
                        break
                    warnings.append(
                        _warning(
                            "invalid_extensions",
                            f"ignoring non-object extension value for {namespace!r}",
                        )
                    )
                    continue
                clean[namespace] = value
            normalized["extensions"] = clean
    if fatal:
        return None, version
    return normalized, version


def _validate_skill(
    root: Path, skill_dir: Path, errors: list[dict[str, str]]
) -> dict[str, Any] | None:
    relative_dir = skill_dir.relative_to(root).as_posix()
    skill_file = _resolve_within(root, f"{relative_dir}/SKILL.md", must_exist=True)
    if skill_file is None or not skill_file.is_file():
        errors.append(
            _error(
                "skill_skipped",
                "SKILL.md escapes the plugin root or is not a regular file",
                component="skills",
                entry=relative_dir,
            )
        )
        return None
    try:
        with skill_file.open("rb") as handle:
            raw = handle.read(MAX_SKILL_BYTES + 1)
    except OSError:
        errors.append(
            _error(
                "skill_skipped", "SKILL.md is unreadable", component="skills", entry=relative_dir
            )
        )
        return None
    if len(raw) > MAX_SKILL_BYTES:
        errors.append(
            _error(
                "skill_skipped",
                "SKILL.md exceeds size bound",
                component="skills",
                entry=relative_dir,
            )
        )
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        errors.append(
            _error(
                "skill_skipped",
                "SKILL.md is not valid UTF-8",
                component="skills",
                entry=relative_dir,
            )
        )
        return None
    frontmatter = ""
    if text.startswith("---"):
        lines = text.splitlines()
        if lines and lines[0].strip() == "---":
            for index in range(1, len(lines)):
                if lines[index].strip() == "---":
                    frontmatter = "\n".join(lines[1:index])
                    break
    if not frontmatter.strip():
        errors.append(
            _error(
                "skill_skipped",
                "SKILL.md must include YAML frontmatter with name and description",
                component="skills",
                entry=relative_dir,
            )
        )
        return None
    try:
        metadata = yaml.safe_load(frontmatter)
    except Exception:
        metadata = None
    if not isinstance(metadata, dict):
        errors.append(
            _error(
                "skill_skipped",
                "SKILL.md frontmatter is not an object",
                component="skills",
                entry=relative_dir,
            )
        )
        return None
    name = metadata.get("name")
    description = metadata.get("description")
    if (
        not isinstance(name, str)
        or not _SKILL_NAME_RE.fullmatch(name)
        or len(name) > 64
        or not isinstance(description, str)
        or not description.strip()
        or len(description) > 1024
    ):
        errors.append(
            _error(
                "skill_skipped",
                "SKILL.md requires lowercase hyphenated name (<=64) and non-empty description (<=1024)",
                component="skills",
                entry=relative_dir,
            )
        )
        return None
    return {
        "name": name,
        "description": _redact_text(description, 300),
        "directory": relative_dir,
    }


def _validate_command_token(
    command: Any,
    root: Path,
    *,
    component: str,
    errors: list[dict[str, str]],
    entry: str,
) -> str | None:
    if not isinstance(command, str) or not command or len(command) > MAX_FIELD_CHARS:
        errors.append(
            _error(
                f"{component}_invalid_command",
                "command must be a non-empty string",
                component=component,
                entry=entry,
            )
        )
        return None
    if any(ch.isspace() or ord(ch) < 0x20 for ch in command):
        errors.append(
            _error(
                f"{component}_invalid_command",
                "command must be a single executable token",
                component=component,
                entry=entry,
            )
        )
        return None
    if (
        command.startswith("./")
        or command.startswith("../")
        or command.startswith(".\\")
        or command.startswith("..\\")
    ):
        if not command.startswith("./"):
            errors.append(
                _error(
                    f"{component}_path_escape",
                    "command path escapes the plugin root",
                    component=component,
                    entry=entry,
                )
            )
            return None
        resolved = _resolve_within(root, command[2:], must_exist=True)
        if resolved is None or not resolved.is_relative_to(root):
            errors.append(
                _error(
                    f"{component}_path_escape",
                    "command resolves outside the plugin root",
                    component=component,
                    entry=entry,
                )
            )
            return None
        if not resolved.is_file():
            errors.append(
                _error(
                    f"{component}_command_missing",
                    "command is not a regular file",
                    component=component,
                    entry=entry,
                )
            )
            return None
        return str(resolved)
    if command.startswith("/") or "/" in command or "\\" in command or command.startswith("~"):
        code = (
            f"{component}_path_escape"
            if "/" in command or "\\" in command
            else f"{component}_invalid_command"
        )
        message = "command must be a bare executable or ./ relative path inside the plugin root"
        errors.append(_error(code, message, component=component, entry=entry))
        return None
    if not _BARE_COMMAND_RE.fullmatch(command):
        errors.append(
            _error(
                f"{component}_invalid_command",
                "command contains unsupported characters",
                component=component,
                entry=entry,
            )
        )
        return None
    return command


def _validate_headers(
    headers: Any, errors: list[dict[str, str]], entry: str
) -> dict[str, str] | None:
    if not isinstance(headers, dict):
        errors.append(
            _error(
                "mcp_invalid_headers",
                "headers must be an object of strings",
                component="mcp",
                entry=entry,
            )
        )
        return None
    if len(headers) > MAX_HEADER_ENTRIES:
        errors.append(
            _error("mcp_invalid_headers", "too many headers", component="mcp", entry=entry)
        )
        return None
    seen: set[str] = set()
    clean: dict[str, str] = {}
    for name, value in headers.items():
        if not isinstance(name, str) or not _HEADER_NAME_RE.fullmatch(name):
            errors.append(
                _error(
                    "mcp_invalid_headers", "invalid HTTP header name", component="mcp", entry=entry
                )
            )
            return None
        lowered = name.lower()
        if lowered in seen:
            errors.append(
                _error(
                    "mcp_duplicate_header",
                    "duplicate header name (case-insensitive)",
                    component="mcp",
                    entry=entry,
                )
            )
            return None
        if lowered in _SENSITIVE_HEADERS:
            errors.append(
                _error(
                    "mcp_credential_header",
                    f"credential header {lowered!r} is not portable package data",
                    component="mcp",
                    entry=entry,
                )
            )
            return None
        if (
            not isinstance(value, str)
            or len(value) > MAX_FIELD_CHARS
            or any(ord(ch) < 0x20 and ch != "\t" for ch in value)
        ):
            errors.append(
                _error(
                    "mcp_invalid_headers", "invalid HTTP header value", component="mcp", entry=entry
                )
            )
            return None
        try:
            if redact_secrets(value).text != value:
                errors.append(
                    _error(
                        "mcp_credential_header",
                        "header value looks like credential material",
                        component="mcp",
                        entry=entry,
                    )
                )
                return None
        except Exception:
            pass
        seen.add(lowered)
        clean[name] = value
    return clean


def _validate_url(value: Any, errors: list[dict[str, str]], entry: str) -> str | None:
    if not isinstance(value, str) or not value or len(value) > MAX_URL_CHARS:
        errors.append(
            _error(
                "mcp_invalid_url",
                "url must be a non-empty string within bounds",
                component="mcp",
                entry=entry,
            )
        )
        return None
    if any(ord(ch) < 0x20 for ch in value):
        errors.append(
            _error(
                "mcp_invalid_url", "url contains control characters", component="mcp", entry=entry
            )
        )
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        errors.append(
            _error("mcp_invalid_url", "url is not parseable", component="mcp", entry=entry)
        )
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc or not parts.hostname:
        errors.append(
            _error(
                "mcp_invalid_url",
                "url must be an absolute http(s) URL",
                component="mcp",
                entry=entry,
            )
        )
        return None
    if parts.username is not None or parts.password is not None:
        errors.append(
            _error(
                "mcp_invalid_url",
                "url must not contain user information",
                component="mcp",
                entry=entry,
            )
        )
        return None
    if parts.fragment:
        errors.append(
            _error(
                "mcp_invalid_url", "url must not contain a fragment", component="mcp", entry=entry
            )
        )
        return None
    host = parts.hostname.lower()
    loopback = host == "localhost"
    if not loopback:
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
    if parts.scheme == "http" and not loopback:
        errors.append(
            _error(
                "mcp_insecure_url",
                "non-loopback MCP endpoints require https",
                component="mcp",
                entry=entry,
            )
        )
        return None
    return value


def validate_agent_plugin(
    path: str | os.PathLike[str],
    *,
    data_dir: Path | None = None,
) -> AgentPluginValidation:
    """Validate one Agent Plugins package directory without executing it."""
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    source = Path(path).expanduser()
    try:
        if not source.exists():
            errors.append(_error("plugin_missing", "plugin directory does not exist"))
            return AgentPluginValidation(root=source, errors=errors, warnings=warnings)
        root = source.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        errors.append(_error("plugin_unreadable", "plugin directory cannot be resolved"))
        return AgentPluginValidation(root=source, errors=errors, warnings=warnings)
    if not root.is_dir():
        errors.append(_error("plugin_not_directory", "plugin path must be a directory"))
        return AgentPluginValidation(root=root, errors=errors, warnings=warnings)
    manifest_path = root / "plugin.json"
    try:
        manifest_resolved = manifest_path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        errors.append(_error("manifest_missing", "plugin.json is missing"))
        return AgentPluginValidation(root=root, errors=errors, warnings=warnings)
    if not manifest_resolved.is_relative_to(root) or not manifest_resolved.is_file():
        errors.append(
            _error("manifest_uncontained", "plugin.json resolves outside the plugin root")
        )
        return AgentPluginValidation(root=root, errors=errors, warnings=warnings)
    manifest_payload = _load_json_file(
        manifest_resolved,
        max_bytes=MAX_MANIFEST_BYTES,
        code_prefix="manifest",
        component="plugin",
        errors=errors,
    )
    if manifest_payload is None:
        return AgentPluginValidation(root=root, errors=errors, warnings=warnings)
    manifest, schema_version = _validate_manifest(manifest_payload, errors, warnings)
    if manifest is None or schema_version is None:
        return AgentPluginValidation(
            root=root,
            errors=errors,
            warnings=warnings,
            schema_version=schema_version,
        )
    effective_data_dir = (
        data_dir.resolve(strict=False)
        if data_dir is not None
        else Path(tempfile.gettempdir()) / "machina-agent-plugin-data" / manifest["name"]
    )
    skills: list[dict[str, Any]] = []
    mcp_servers: list[dict[str, Any]] = []
    hooks: list[dict[str, Any]] = []

    # ── skills/ ─────────────────────────────────────────────────────────
    skills_path = root / "skills"
    if skills_path.exists() or skills_path.is_symlink():
        resolved_skills = _resolve_within(root, "skills", must_exist=True)
        if resolved_skills is None or not resolved_skills.is_dir():
            errors.append(
                _error(
                    "skills_invalid_location",
                    "skills must resolve to a directory inside the plugin root",
                    component="skills",
                )
            )
        else:
            entries = sorted(resolved_skills.iterdir(), key=lambda item: item.name)
            for entry in entries:
                if len(skills) >= MAX_SKILLS_PER_PLUGIN:
                    warnings.append(
                        _warning(
                            "skills_truncated",
                            f"skills capped at {MAX_SKILLS_PER_PLUGIN}",
                            component="skills",
                        )
                    )
                    break
                if not entry.is_dir():
                    continue
                relative_entry = entry.relative_to(root).as_posix()
                try:
                    resolved_entry = entry.resolve(strict=True)
                except (OSError, RuntimeError, ValueError):
                    errors.append(
                        _error(
                            "skill_skipped",
                            "skill directory cannot be resolved",
                            component="skills",
                            entry=relative_entry,
                        )
                    )
                    continue
                if not resolved_entry.is_relative_to(root):
                    errors.append(
                        _error(
                            "skill_skipped",
                            "skill directory escapes the plugin root",
                            component="skills",
                            entry=relative_entry,
                        )
                    )
                    continue
                skill = _validate_skill(root, resolved_entry, errors)
                if skill is not None:
                    skills.append(skill)

    # ── mcp.json ────────────────────────────────────────────────────────
    mcp_path = root / "mcp.json"
    if mcp_path.exists() or mcp_path.is_symlink():
        resolved_mcp = _resolve_within(root, "mcp.json", must_exist=True)
        if resolved_mcp is None or not resolved_mcp.is_file():
            errors.append(
                _error(
                    "mcp_invalid_location",
                    "mcp.json must resolve to a regular file inside the plugin root",
                    component="mcp",
                )
            )
        else:
            component_errors: list[dict[str, str]] = []
            mcp_payload = _load_json_file(
                resolved_mcp,
                max_bytes=MAX_COMPONENT_JSON_BYTES,
                code_prefix="mcp",
                component="mcp",
                errors=component_errors,
            )
            if mcp_payload is not None:
                if not isinstance(mcp_payload, dict):
                    component_errors.append(
                        _error("mcp_not_object", "mcp.json must be a JSON object", component="mcp")
                    )
                else:
                    top_keys = set(mcp_payload)
                    if top_keys - {"$schema", "mcpServers"}:
                        component_errors.append(
                            _error(
                                "mcp_invalid_schema",
                                "mcp.json may contain only $schema and mcpServers",
                                component="mcp",
                            )
                        )
                    expected = _plugin_schema_uri(schema_version).replace(
                        "/plugin.schema.json", "/mcp.schema.json"
                    )
                    if mcp_payload.get("$schema") != expected:
                        component_errors.append(
                            _error(
                                "mcp_schema_mismatch",
                                "mcp.json $schema must match plugin.json schema version",
                                component="mcp",
                            )
                        )
                    servers = mcp_payload.get("mcpServers")
                    if not isinstance(servers, dict):
                        component_errors.append(
                            _error(
                                "mcp_invalid_schema",
                                "mcpServers must be an object",
                                component="mcp",
                            )
                        )
                    elif component_errors:
                        # Top-level configuration failure disables MCP for this plugin.
                        pass
                    else:
                        for server_name in sorted(servers, key=str):
                            if len(mcp_servers) >= MAX_MCP_SERVERS_PER_PLUGIN:
                                warnings.append(
                                    _warning(
                                        "mcp_truncated",
                                        f"MCP servers capped at {MAX_MCP_SERVERS_PER_PLUGIN}",
                                        component="mcp",
                                    )
                                )
                                break
                            server_errors: list[dict[str, str]] = []
                            if not isinstance(server_name, str) or not 1 <= len(server_name) <= 100:
                                errors.append(
                                    _error(
                                        "mcp_server_skipped",
                                        "server name must be 1-100 characters",
                                        component="mcp",
                                    )
                                )
                                continue
                            server = _validate_mcp_server(
                                root,
                                effective_data_dir,
                                server_name,
                                servers[server_name],
                                server_errors,
                            )
                            if server_errors:
                                errors.extend(server_errors)
                            elif server is not None:
                                mcp_servers.append(server)
            errors.extend(component_errors)

    # ── hooks.json (1.1 only) ───────────────────────────────────────────
    hooks_path = root / "hooks.json"
    if hooks_path.exists() or hooks_path.is_symlink():
        if schema_version == "1.0.0":
            warnings.append(
                _warning(
                    "unsupported_component",
                    "hooks.json is outside Agent Plugins 1.0 and is ignored",
                    component="hooks",
                )
            )
        else:
            resolved_hooks = _resolve_within(root, "hooks.json", must_exist=True)
            if resolved_hooks is None or not resolved_hooks.is_file():
                errors.append(
                    _error(
                        "hooks_invalid_location",
                        "hooks.json must resolve to a regular file inside the plugin root",
                        component="hooks",
                    )
                )
            else:
                component_errors = []
                hooks_payload = _load_json_file(
                    resolved_hooks,
                    max_bytes=MAX_COMPONENT_JSON_BYTES,
                    code_prefix="hooks",
                    component="hooks",
                    errors=component_errors,
                )
                if hooks_payload is not None:
                    expected_hooks_schema = _plugin_schema_uri(schema_version).replace(
                        "/plugin.schema.json", "/hooks.schema.json"
                    )
                    if not isinstance(hooks_payload, dict) or set(hooks_payload) != {
                        "$schema",
                        "hooks",
                    }:
                        component_errors.append(
                            _error(
                                "hooks_invalid_schema",
                                "hooks.json requires exactly $schema and hooks",
                                component="hooks",
                            )
                        )
                    elif hooks_payload.get("$schema") != expected_hooks_schema:
                        component_errors.append(
                            _error(
                                "hooks_schema_mismatch",
                                "hooks.json $schema must match plugin.json schema version",
                                component="hooks",
                            )
                        )
                    elif not isinstance(hooks_payload.get("hooks"), dict):
                        component_errors.append(
                            _error(
                                "hooks_invalid_schema", "hooks must be an object", component="hooks"
                            )
                        )
                    else:
                        for event, handlers in sorted(
                            hooks_payload["hooks"].items(), key=lambda item: str(item[0])
                        ):
                            if event not in {
                                "SessionStart",
                                "UserPromptSubmit",
                                "PreToolUse",
                                "PostToolUse",
                                "Stop",
                            }:
                                errors.append(
                                    _error(
                                        "hook_event_skipped",
                                        "unknown hook event skipped",
                                        component="hooks",
                                        entry=str(event),
                                    )
                                )
                                continue
                            if not isinstance(handlers, list) or not handlers:
                                errors.append(
                                    _error(
                                        "hook_event_skipped",
                                        "hook event handlers must be a non-empty list",
                                        component="hooks",
                                        entry=str(event),
                                    )
                                )
                                continue
                            for index, handler in enumerate(handlers):
                                if index >= MAX_HOOK_HANDLERS_PER_EVENT:
                                    warnings.append(
                                        _warning(
                                            "hooks_truncated",
                                            f"hook handlers capped at {MAX_HOOK_HANDLERS_PER_EVENT}",
                                            component="hooks",
                                            entry=str(event),
                                        )
                                    )
                                    break
                                entry_id = f"{event}[{index}]"
                                handler_errors: list[dict[str, str]] = []
                                normalized = _validate_hook_handler(
                                    root, effective_data_dir, handler, handler_errors, entry_id
                                )
                                if handler_errors:
                                    errors.extend(handler_errors)
                                elif normalized is not None:
                                    normalized["event"] = event
                                    hooks.append(normalized)
                errors.extend(component_errors)

    package = AgentPluginPackage(
        root=root,
        manifest=manifest,
        schema_version=schema_version,
        skills=tuple(skills),
        mcp_servers=tuple(mcp_servers),
        hooks=tuple(hooks),
        data_dir=effective_data_dir,
    )
    return AgentPluginValidation(
        root=root,
        valid=True,
        manifest=manifest,
        schema_version=schema_version,
        skills=package.skills,
        mcp_servers=package.mcp_servers,
        hooks=package.hooks,
        errors=errors,
        warnings=warnings,
        data_dir=effective_data_dir,
    )


def _validate_mcp_server(
    root: Path,
    data_dir: Path,
    name: str,
    value: Any,
    errors: list[dict[str, str]],
) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        errors.append(
            _error(
                "mcp_server_invalid",
                "server configuration must be an object",
                component="mcp",
                entry=name,
            )
        )
        return None
    server_type = value.get("type")
    if server_type not in ("stdio", "streamable-http", "sse"):
        errors.append(
            _error(
                "mcp_unknown_transport",
                f"unknown transport type {server_type!r}",
                component="mcp",
                entry=name,
            )
        )
        return None
    allowed = {"type", "extensions"}
    if server_type == "stdio":
        allowed |= {"command", "args", "env", "cwd"}
    else:
        allowed |= {"url", "headers"}
    if set(value) - allowed:
        errors.append(
            _error(
                "mcp_server_invalid",
                "server entry contains unknown or wrong-variant fields",
                component="mcp",
                entry=name,
            )
        )
        return None
    if "extensions" in value and (
        not isinstance(value["extensions"], dict)
        or any(not isinstance(v, dict) for v in value["extensions"].values())
    ):
        errors.append(
            _error(
                "mcp_server_invalid",
                "extensions must map namespaces to objects",
                component="mcp",
                entry=name,
            )
        )
        return None
    if server_type == "sse":
        errors.append(
            _error(
                "mcp_unsupported_transport",
                "legacy HTTP+SSE transport is not supported; server skipped",
                component="mcp",
                entry=name,
            )
        )
        return None
    if server_type == "streamable-http":
        url = value.get("url")
        if not isinstance(url, str):
            errors.append(_error("mcp_invalid_url", "url is required", component="mcp", entry=name))
            return None
        validated_url = _validate_url(url, errors, name)
        if validated_url is None:
            return None
        headers: dict[str, str] = {}
        if "headers" in value:
            parsed_headers = _validate_headers(value["headers"], errors, name)
            if parsed_headers is None:
                return None
            headers = parsed_headers
        return {
            "name": name,
            "type": "streamable-http",
            "url": validated_url,
            "headers": headers,
            "launch": {
                "url": validated_url,
                "header_names": sorted(headers),
            },
            "public": {
                "name": name,
                "type": "streamable-http",
                "url": validated_url,
                "header_names": sorted(headers),
            },
        }
    # stdio
    if "command" not in value:
        errors.append(
            _error("mcp_invalid_command", "command is required", component="mcp", entry=name)
        )
        return None
    command = _validate_command_token(
        value["command"], root, component="mcp", errors=errors, entry=name
    )
    if command is None:
        return None
    args: list[str] = []
    if "args" in value:
        raw_args = value["args"]
        if not isinstance(raw_args, list) or len(raw_args) > MAX_ARGS_PER_HANDLER:
            errors.append(
                _error(
                    "mcp_invalid_args",
                    "args must be a bounded list of strings",
                    component="mcp",
                    entry=name,
                )
            )
            return None
        if any(
            not isinstance(item, str) or len(item) > MAX_FIELD_CHARS or "\x00" in item
            for item in raw_args
        ):
            errors.append(
                _error(
                    "mcp_invalid_args",
                    "args entries must be bounded strings",
                    component="mcp",
                    entry=name,
                )
            )
            return None
        args = list(raw_args)
    env: dict[str, str] = {}
    if "env" in value:
        raw_env = value["env"]
        if not isinstance(raw_env, dict) or len(raw_env) > MAX_ENV_ENTRIES:
            errors.append(
                _error(
                    "mcp_invalid_env",
                    "env must be a bounded object of strings",
                    component="mcp",
                    entry=name,
                )
            )
            return None
        for key, env_value in raw_env.items():
            if not isinstance(key, str) or not key or len(key) > 128 or "\x00" in key:
                errors.append(
                    _error("mcp_invalid_env", "invalid env key", component="mcp", entry=name)
                )
                return None
            if key in ("PLUGIN_ROOT", "PLUGIN_DATA"):
                errors.append(
                    _error(
                        "mcp_reserved_env",
                        "env may not define PLUGIN_ROOT or PLUGIN_DATA",
                        component="mcp",
                        entry=name,
                    )
                )
                return None
            if (
                not isinstance(env_value, str)
                or len(env_value) > MAX_FIELD_CHARS
                or "\x00" in env_value
            ):
                errors.append(
                    _error("mcp_invalid_env", "invalid env value", component="mcp", entry=name)
                )
                return None
            try:
                if redact_secrets(env_value).text != env_value:
                    errors.append(
                        _error(
                            "mcp_credential_env",
                            "env value looks like credential material",
                            component="mcp",
                            entry=name,
                        )
                    )
                    return None
            except Exception:
                pass
            env[key] = env_value
    cwd_raw = value.get("cwd")
    cwd_resolved: Path = root
    if cwd_raw is not None:
        if not isinstance(cwd_raw, str) or not cwd_raw or len(cwd_raw) > MAX_FIELD_CHARS:
            errors.append(
                _error(
                    "mcp_invalid_cwd",
                    "cwd must be a plugin-relative or placeholder-rooted path",
                    component="mcp",
                    entry=name,
                )
            )
            return None
        valid_form = (
            cwd_raw.startswith("./")
            or cwd_raw == "${PLUGIN_ROOT}"
            or cwd_raw.startswith("${PLUGIN_ROOT}/")
            or cwd_raw == "${PLUGIN_DATA}"
            or cwd_raw.startswith("${PLUGIN_DATA}/")
        )
        if not valid_form:
            errors.append(
                _error(
                    "mcp_invalid_cwd",
                    "cwd must start with ./, ${PLUGIN_ROOT}, or ${PLUGIN_DATA}",
                    component="mcp",
                    entry=name,
                )
            )
            return None
        resolved_cwd = _resolve_root(cwd_raw, root, data_dir)
        if resolved_cwd is None:
            errors.append(
                _error(
                    "mcp_cwd_escape",
                    "cwd resolves outside its permitted root",
                    component="mcp",
                    entry=name,
                )
            )
            return None
        cwd_resolved = resolved_cwd
        if cwd_raw.startswith("./") or cwd_raw.startswith("${PLUGIN_ROOT}"):
            if not cwd_resolved.is_relative_to(root):
                errors.append(
                    _error(
                        "mcp_cwd_escape",
                        "cwd resolves outside the plugin root",
                        component="mcp",
                        entry=name,
                    )
                )
                return None
        elif not cwd_resolved.is_relative_to(data_dir.resolve(strict=False)):
            errors.append(
                _error(
                    "mcp_cwd_escape",
                    "cwd resolves outside the plugin data directory",
                    component="mcp",
                    entry=name,
                )
            )
            return None
    expanded_args = [_expand_placeholders(item, root, data_dir) for item in args]
    expanded_env = {key: _expand_placeholders(item, root, data_dir) for key, item in env.items()}
    return {
        "name": name,
        "type": "stdio",
        "command": command,
        "args": args,
        "env": env,
        "cwd": cwd_raw,
        "launch": {
            "command": command,
            "args": expanded_args,
            "env": expanded_env,
            "cwd": str(cwd_resolved),
            "env_keys": sorted(expanded_env),
        },
        "public": {
            "name": name,
            "type": "stdio",
            "command": command,
            "args": args,
            "cwd": cwd_raw,
            "env_keys": sorted(env),
        },
    }


def _validate_hook_handler(
    root: Path,
    data_dir: Path,
    value: Any,
    errors: list[dict[str, str]],
    entry_id: str,
) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        errors.append(
            _error(
                "hook_handler_skipped",
                "handler must be an object",
                component="hooks",
                entry=entry_id,
            )
        )
        return None
    if set(value) - {"command", "args", "extensions"}:
        errors.append(
            _error(
                "hook_handler_skipped",
                "handler contains unknown fields",
                component="hooks",
                entry=entry_id,
            )
        )
        return None
    if "extensions" in value and (
        not isinstance(value["extensions"], dict)
        or any(not isinstance(v, dict) for v in value["extensions"].values())
    ):
        errors.append(
            _error(
                "hook_handler_skipped",
                "handler extensions must map namespaces to objects",
                component="hooks",
                entry=entry_id,
            )
        )
        return None
    command = _validate_command_token(
        value.get("command"), root, component="hooks", errors=errors, entry=entry_id
    )
    if command is None:
        return None
    args: list[str] = []
    if "args" in value:
        raw_args = value["args"]
        if not isinstance(raw_args, list) or len(raw_args) > MAX_ARGS_PER_HANDLER:
            errors.append(
                _error(
                    "hook_handler_skipped",
                    "args must be a bounded list of strings",
                    component="hooks",
                    entry=entry_id,
                )
            )
            return None
        if any(
            not isinstance(item, str) or len(item) > MAX_FIELD_CHARS or "\x00" in item
            for item in raw_args
        ):
            errors.append(
                _error(
                    "hook_handler_skipped",
                    "args entries must be bounded strings",
                    component="hooks",
                    entry=entry_id,
                )
            )
            return None
        args = list(raw_args)
    return {
        "command": command,
        "args": args,
        "launch_args": [_expand_placeholders(item, root, data_dir) for item in args],
    }


@dataclass(frozen=True)
class AgentPluginPackage:
    root: Path
    manifest: dict[str, Any]
    schema_version: str
    skills: tuple[dict[str, Any], ...] = ()
    mcp_servers: tuple[dict[str, Any], ...] = ()
    hooks: tuple[dict[str, Any], ...] = ()
    data_dir: Path = Path(".")


@dataclass(frozen=True)
class AgentPluginValidation:
    root: Path
    valid: bool = False
    manifest: dict[str, Any] | None = None
    schema_version: str | None = None
    skills: tuple[dict[str, Any], ...] = ()
    mcp_servers: tuple[dict[str, Any], ...] = ()
    hooks: tuple[dict[str, Any], ...] = ()
    errors: list[dict[str, str]] = field(default_factory=list)
    warnings: list[dict[str, str]] = field(default_factory=list)
    data_dir: Path | None = None

    @property
    def ok(self) -> bool:
        """True when the manifest is valid (component errors are non-fatal)."""
        return self.valid and self.manifest is not None

    @property
    def name(self) -> str:
        return str((self.manifest or {}).get("name") or "")

    @property
    def package(self) -> AgentPluginPackage | None:
        if not self.ok or self.manifest is None or self.schema_version is None:
            return None
        return AgentPluginPackage(
            root=self.root,
            manifest=self.manifest,
            schema_version=self.schema_version,
            skills=self.skills,
            mcp_servers=self.mcp_servers,
            hooks=self.hooks,
            data_dir=self.data_dir or self.root,
        )

    def to_dict(self) -> dict[str, Any]:
        manifest = self.manifest or {}
        mcp_public = [
            {
                "name": server["name"],
                "type": server["type"],
                "public": server.get("public", {}),
            }
            for server in self.mcp_servers
        ]
        hook_events: dict[str, int] = {}
        for hook in self.hooks:
            event = str(hook.get("event") or "")
            hook_events[event] = hook_events.get(event, 0) + 1
        review_targets: list[str] = []
        if self.mcp_servers:
            review_targets.extend(f"mcp:{server['name']}" for server in self.mcp_servers)
        if self.hooks:
            review_targets.append("hooks")
        return {
            "format": "agent-plugins",
            "valid": self.ok,
            "schema_version": self.schema_version,
            "path": str(self.root),
            "plugin": {
                key: manifest.get(key)
                for key in (
                    "name",
                    "displayName",
                    "version",
                    "description",
                    "license",
                    "homepage",
                    "repository",
                )
                if manifest.get(key) is not None
            },
            "skills": [
                {
                    "name": skill["name"],
                    "description": skill["description"],
                    "directory": skill["directory"],
                }
                for skill in self.skills
            ],
            "mcp_servers": mcp_public,
            "hooks": {"events": hook_events, "handlers": len(self.hooks)},
            "review": {
                "requires_approval": review_targets,
                "mcp_servers": [server["name"] for server in self.mcp_servers],
                "hooks": bool(self.hooks),
                "skills": bool(self.skills),
            },
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }


# ---------------------------------------------------------------------------
# Managed installation, capability allowlist, export
# ---------------------------------------------------------------------------


def _config_bool(key: str, default: bool) -> bool:
    if os.environ.get(f"MACHINA_{key.upper()}", "").strip():
        raw = os.environ[f"MACHINA_{key.upper()}"].strip().lower()
        if raw in {"0", "false", "no", "off"}:
            return False
        if raw in {"1", "true", "yes", "on"}:
            return True
    try:
        from machina.core.config import config

        value = config.get(key)
        return default if value is None else bool(value)
    except Exception:
        return default


def _machina_home() -> Path:
    try:
        from machina.core.config import config

        home = str(config.get("machina_home") or "").strip()
    except Exception:
        home = ""
    if home:
        return Path(home).expanduser()
    override = os.environ.get("MACHINA_HOME", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".machina"


def agent_plugins_home() -> Path:
    override = os.environ.get("MACHINA_AGENT_PLUGINS_DIR", "").strip()
    return Path(override).expanduser() if override else _machina_home() / "agent-plugins"


def agent_plugin_data_dir(name: str) -> Path:
    base = agent_plugins_home().parent / "agent-plugin-data"
    if os.environ.get("MACHINA_AGENT_PLUGINS_DIR", "").strip():
        base = agent_plugins_home() / ".data"
    return base / name


def _index_path() -> Path:
    return agent_plugins_home() / "index.json"


@contextlib.contextmanager
def _index_lock() -> Iterator[None]:
    path = _index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name != "nt":
            import fcntl

            fcntl.flock(lock_fd, fcntl.LOCK_EX)
        yield
    finally:
        if os.name != "nt":
            try:
                import fcntl

                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except Exception:
                pass
        os.close(lock_fd)


def load_agent_plugin_index() -> dict[str, Any]:
    path = _index_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": 1, "plugins": {}}
    if not isinstance(payload, dict) or not isinstance(payload.get("plugins"), dict):
        return {"version": 1, "plugins": {}}
    return payload


def _save_agent_plugin_index(payload: dict[str, Any]) -> None:
    path = _index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".index-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    entries: list[Path] = []
    for base, dirs, files in os.walk(root):
        dirs.sort()
        files.sort()
        for filename in files:
            entries.append(Path(base) / filename)
    for path in sorted(entries, key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\x00")
        try:
            data = path.read_bytes()
        except OSError:
            continue
        digest.update(hashlib.sha256(data).digest())
    return "sha256:" + digest.hexdigest()


def _copy_tree_safe(
    source_root: Path,
    destination_root: Path,
    *,
    max_files: int = MAX_COPY_FILES,
    max_file_bytes: int = MAX_COPY_FILE_BYTES,
    max_total_bytes: int = MAX_COPY_TOTAL_BYTES,
) -> tuple[list[str], int]:
    """Copy regular files/safe in-root file symlinks without executing anything."""
    destination_root.mkdir(parents=True, exist_ok=False)
    copied: list[str] = []
    total = 0
    root = source_root.resolve(strict=True)

    def _visit(directory: Path, relative_dir: PurePosixPath) -> None:
        nonlocal total
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError as exc:
            raise AgentPluginError(f"cannot read plugin directory: {type(exc).__name__}") from exc
        for entry in entries:
            if len(copied) >= max_files:
                raise AgentPluginError(f"plugin contains more than {max_files} files")
            rel = (
                relative_dir / entry.name if str(relative_dir) != "." else PurePosixPath(entry.name)
            )
            rel_text = rel.as_posix()
            source_path = Path(entry.path)
            if entry.is_symlink():
                try:
                    resolved = source_path.resolve(strict=True)
                except (OSError, RuntimeError, ValueError) as exc:
                    raise AgentPluginError(
                        "plugin contains a broken or unreadable symlink"
                    ) from exc
                if not resolved.is_relative_to(root):
                    raise AgentPluginError(f"symlink escapes plugin root: {rel_text}")
                if resolved.is_dir():
                    raise AgentPluginError(f"symlinked directories are not supported: {rel_text}")
                if not resolved.is_file():
                    raise AgentPluginError(f"symlink target is not a regular file: {rel_text}")
                source_file = resolved
                mode = stat.S_IMODE(resolved.stat().st_mode)
            elif entry.is_dir(follow_symlinks=False):
                target_dir = destination_root / rel
                target_dir.mkdir(parents=True, exist_ok=True)
                _visit(source_path, rel)
                continue
            elif entry.is_file(follow_symlinks=False):
                source_file = source_path
                mode = stat.S_IMODE(entry.stat(follow_symlinks=False).st_mode)
            else:
                raise AgentPluginError(f"plugin contains a non-regular file: {rel_text}")
            target = destination_root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            size = 0
            try:
                with source_file.open("rb") as reader, target.open("wb") as writer:
                    while True:
                        chunk = reader.read(1 << 16)
                        if not chunk:
                            break
                        size += len(chunk)
                        total += len(chunk)
                        if size > max_file_bytes:
                            raise AgentPluginError(
                                f"plugin file exceeds {max_file_bytes} bytes: {rel_text}"
                            )
                        if total > max_total_bytes:
                            raise AgentPluginError(f"plugin exceeds {max_total_bytes} total bytes")
                        writer.write(chunk)
            except AgentPluginError:
                raise
            except OSError as exc:
                raise AgentPluginError(f"cannot copy plugin file: {type(exc).__name__}") from exc
            try:
                os.chmod(target, mode & 0o777)
            except OSError:
                pass
            copied.append(rel_text)

    _visit(root, PurePosixPath("."))
    return copied, total


def list_installed_agent_plugins() -> list[dict[str, Any]]:
    index = load_agent_plugin_index()
    base = agent_plugins_home() / "plugins"
    rows: list[dict[str, Any]] = []
    for name, entry in sorted(index.get("plugins", {}).items()):
        if not isinstance(entry, dict):
            continue
        directory = base / name
        rows.append(
            {
                "name": name,
                "schema_version": entry.get("schema_version"),
                "version": entry.get("version"),
                "description": entry.get("description", ""),
                "path": str(directory),
                "installed_at": entry.get("installed_at"),
                "content_hash": entry.get("content_hash"),
                "allowlist": entry.get("allowlist", {"skills": True, "mcp": [], "hooks": False}),
                "skills": list(entry.get("skills", [])),
                "mcp_servers": list(entry.get("mcp_servers", [])),
                "hooks": bool(entry.get("hooks", False)),
                "present": directory.is_dir(),
            }
        )
    return rows


def install_agent_plugin(
    path: str | os.PathLike[str],
    *,
    allow_mcp: tuple[str, ...] | list[str] = (),
    allow_hooks: bool = False,
    replace: bool = False,
    allowlist_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and copy an Agent Plugin into Machina-managed storage.

    No package code, hook, or MCP server runs. ``allow_mcp`` names validated
    servers the reviewer permits; ``allow_hooks`` enables the reviewed hooks
    component. Policy from an APM policy document, when supplied, may only
    narrow the allowlist (deny wins).
    """
    data_home = agent_plugins_home()
    validation = validate_agent_plugin(path)
    if not validation.ok or validation.manifest is None:
        return {
            "ok": False,
            "action": "rejected",
            "validation": validation.to_dict(),
            "errors": validation.errors,
        }
    name = validation.name
    if not validate_plugin_name(name):
        return {"ok": False, "action": "rejected", "validation": validation.to_dict()}
    data_dir = agent_plugin_data_dir(name)
    validation = validate_agent_plugin(path, data_dir=data_dir)
    if not validation.ok or validation.manifest is None:
        return {
            "ok": False,
            "action": "rejected",
            "validation": validation.to_dict(),
            "errors": validation.errors,
        }
    known_mcp = {server["name"] for server in validation.mcp_servers}
    requested_mcp = [str(item) for item in allow_mcp]
    allowed_mcp = sorted(
        known_mcp if "*" in requested_mcp else {item for item in requested_mcp if item in known_mcp}
    )
    unknown_mcp = sorted({item for item in requested_mcp if item not in known_mcp and item != "*"})
    if unknown_mcp:
        return {
            "ok": False,
            "action": "rejected",
            "validation": validation.to_dict(),
            "errors": [
                {
                    "code": "unknown_mcp_server",
                    "component": "mcp",
                    "message": "requested MCP server is not a valid entry: "
                    + ", ".join(unknown_mcp),
                }
            ],
        }
    hooks_allowed = bool(allow_hooks and validation.hooks)
    allowlist = {"skills": True, "mcp": allowed_mcp, "hooks": hooks_allowed}
    if allowlist_policy is not None:
        from machina.platform.apm import apply_allowlist_policy

        narrowed = apply_allowlist_policy(
            allowlist_policy,
            allowlist,
            package_identity=f"_local/{name}",
            mcp_transports={server["name"]: server["type"] for server in validation.mcp_servers},
        )
        if not narrowed.get("ok"):
            return {
                "ok": False,
                "action": "rejected",
                "validation": validation.to_dict(),
                "policy": narrowed,
                "errors": [
                    {
                        "code": "policy_denied",
                        "component": "policy",
                        "message": "APM policy denies this package or capability",
                    }
                ],
            }
        allowlist = narrowed["allowlist"]

    managed_root = data_home / "plugins"
    managed_root.mkdir(parents=True, exist_ok=True)
    target = managed_root / name
    with _index_lock():
        index = load_agent_plugin_index()
        plugins = index.setdefault("plugins", {})
        existing = plugins.get(name)
        temp_dir = managed_root / f".install-{name}-{uuid.uuid4().hex[:10]}"
        try:
            copied, total = _copy_tree_safe(validation.root, temp_dir)
            copied_validation = validate_agent_plugin(temp_dir, data_dir=data_dir)
            if not copied_validation.ok or copied_validation.name != name:
                raise AgentPluginError("copied package failed re-validation")
            content_hash = _tree_hash(temp_dir)
            if isinstance(existing, dict):
                same_hash = existing.get("content_hash") == content_hash
                if not same_hash and not replace:
                    raise AgentPluginError(
                        f"plugin {name!r} is already installed with different content; "
                        "pass replace=true to update it"
                    )
                if not same_hash:
                    backup = managed_root / f".old-{name}-{uuid.uuid4().hex[:10]}"
                    if target.exists():
                        os.replace(target, backup)
                    try:
                        os.replace(temp_dir, target)
                        temp_dir = Path()
                    except BaseException:
                        if backup.exists() and not target.exists():
                            os.replace(backup, target)
                        raise
                    shutil.rmtree(backup, ignore_errors=True)
                else:
                    # Same bytes: refresh capability allowlist without copying.
                    temp_dir.rmdir() if temp_dir.exists() and not any(
                        temp_dir.iterdir()
                    ) else shutil.rmtree(temp_dir, ignore_errors=True)
                    temp_dir = Path()
            else:
                if target.exists():
                    shutil.rmtree(target, ignore_errors=True)
                os.replace(temp_dir, target)
                temp_dir = Path()
            entry = {
                "name": name,
                "schema_version": validation.schema_version,
                "version": validation.manifest.get("version", ""),
                "description": _redact_text(validation.manifest.get("description", ""), 300),
                "installed_at": existing.get("installed_at")
                if isinstance(existing, dict) and existing.get("content_hash") == content_hash
                else _now_iso(),
                "updated_at": _now_iso(),
                "content_hash": content_hash,
                "source": str(validation.root),
                "allowlist": allowlist,
                "skills": [skill["name"] for skill in validation.skills],
                "mcp_servers": sorted(known_mcp),
                "hooks": bool(validation.hooks),
                "hook_events": sorted({str(hook.get("event")) for hook in validation.hooks}),
                "file_count": len(copied),
                "total_bytes": total,
                "validation_warnings": len(validation.warnings),
            }
            plugins[name] = entry
            _save_agent_plugin_index(index)
        except AgentPluginError as exc:
            if temp_dir and temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            return {
                "ok": False,
                "action": "rejected",
                "validation": validation.to_dict(),
                "errors": [
                    {
                        "code": "install_failed",
                        "component": "plugin",
                        "message": _redact_text(str(exc)),
                    }
                ],
            }
        except Exception as exc:
            if temp_dir and temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            return {
                "ok": False,
                "action": "rejected",
                "validation": validation.to_dict(),
                "errors": [
                    {
                        "code": "install_failed",
                        "component": "plugin",
                        "message": _redact_text(f"{type(exc).__name__}: {exc}"),
                    }
                ],
            }
    return {
        "ok": True,
        "action": "installed",
        "plugin": entry,
        "validation": validation.to_dict(),
        "allowlist": allowlist,
    }


def remove_agent_plugin(name: str, *, purge_data: bool = False) -> dict[str, Any]:
    if not validate_plugin_name(name):
        return {"ok": False, "error": "invalid plugin name"}
    home = agent_plugins_home()
    managed_root = home / "plugins"
    target = managed_root / name
    with _index_lock():
        index = load_agent_plugin_index()
        plugins = index.setdefault("plugins", {})
        if name not in plugins and not target.exists():
            return {"ok": False, "error": "plugin is not installed"}
        plugins.pop(name, None)
        if target.exists():
            try:
                resolved = target.resolve(strict=True)
            except (OSError, RuntimeError, ValueError):
                resolved = target
            if resolved != managed_root.resolve() and not resolved.is_relative_to(
                managed_root.resolve()
            ):
                return {"ok": False, "error": "managed plugin path escaped storage"}
            shutil.rmtree(target, ignore_errors=True)
        _save_agent_plugin_index(index)
    if purge_data:
        data_dir = agent_plugin_data_dir(name)
        if data_dir.exists() and data_dir.resolve().is_relative_to(home.resolve()):
            shutil.rmtree(data_dir, ignore_errors=True)
    return {"ok": True, "removed": name, "purged_data": bool(purge_data)}


def export_agent_plugin(
    source: str | os.PathLike[str],
    destination: str | os.PathLike[str],
    *,
    replace: bool = False,
) -> dict[str, Any]:
    """Export a managed plugin (by name) or validated package directory.

    The destination is a standalone Agent Plugin directory whose manifest,
    components, and relative layout are byte-compatible on re-import.
    """
    source_text = str(source)
    source_path = Path(source_text).expanduser()
    installed = {row["name"]: row for row in list_installed_agent_plugins()}
    if source_text in installed and not source_path.exists():
        entry = installed[source_text]
        if not entry.get("present"):
            return {"ok": False, "error": "installed plugin directory is missing"}
        source_path = Path(entry["path"])
        current_hash = _tree_hash(source_path)
        if current_hash != entry.get("content_hash"):
            return {"ok": False, "error": "installed plugin content drifted from its locked hash"}
    validation = validate_agent_plugin(source_path)
    if not validation.ok:
        return {
            "ok": False,
            "error": "source package is invalid",
            "validation": validation.to_dict(),
        }
    dest = Path(destination).expanduser()
    if dest.exists():
        if not replace:
            return {"ok": False, "error": "destination already exists"}
        if not dest.is_dir():
            return {"ok": False, "error": "destination must be a directory"}
        if any(dest.iterdir()):
            return {"ok": False, "error": "destination directory is not empty"}
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp_dir = dest.parent / f".export-{dest.name}-{uuid.uuid4().hex[:10]}"
    try:
        copied, total = _copy_tree_safe(validation.root, temp_dir)
        revalidated = validate_agent_plugin(temp_dir)
        if not revalidated.ok or revalidated.name != validation.name:
            raise AgentPluginError("exported package failed re-validation")
        os.replace(temp_dir, dest)
        temp_dir = Path()
    except AgentPluginError as exc:
        if temp_dir and temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)
        return {"ok": False, "error": _redact_text(str(exc))}
    return {
        "ok": True,
        "action": "exported",
        "name": validation.name,
        "destination": str(dest),
        "content_hash": _tree_hash(dest),
        "files": copied,
        "file_count": len(copied),
        "total_bytes": total,
        "validation": revalidated.to_dict(),
    }


def installed_agent_plugin_packages(*, hooks_only: bool = False) -> list[AgentPluginValidation]:
    """Validate installed managed packages with an allowlisted hook component.

    Used by the hook dispatcher. Reads manifests/JSON only and never launches a
    handler. A missing or drifted package is skipped.
    """
    packages: list[AgentPluginValidation] = []
    rows = list_installed_agent_plugins()
    for row in rows:
        if hooks_only and not bool(row.get("allowlist", {}).get("hooks")):
            continue
        directory = Path(row["path"])
        if not directory.is_dir():
            continue
        validation = validate_agent_plugin(directory, data_dir=agent_plugin_data_dir(row["name"]))
        if not validation.ok:
            continue
        packages.append(validation)
    return packages
