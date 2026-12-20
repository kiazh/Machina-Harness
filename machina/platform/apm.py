"""APM (Agent Package Manager) manifest/lockfile/policy compatibility.

Implements the stable public formats documented at microsoft.github.io/apm:

* ``apm.yml`` manifest validation (name/version, targets, includes, scripts,
  dependencies.apm/mcp/lsp, policy, extension keys),
* ``apm.lock.yaml`` validation (lockfile versions 1-4, pinned commits/hashes,
  deployed-file containment and content hashes, canonical deployments),
* ``apm-policy.yml`` validation and allow/deny evaluation (deny wins, list
  intersection/union semantics, executable trust),
* APM bundle import/export: an Agent Plugins package plus ``apm.yml`` and a
  lockfile v4 recording deployed files and SHA-256 hashes, and validation of
  plain APM projects without fetching or executing anything.

Secrets are never resolved, printed, or fetched. Variable references such as
``${VAR}`` stay textual; literal credential-shaped values are rejected in
reports and redacted in diagnostics.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import yaml

from machina.memory.redaction import redact_secrets

MAX_APM_FILE_BYTES = 1_000_000
MAX_APM_DEPENDENCIES = 512
MAX_APM_TARGETS = 64
MAX_APM_TARGET_CHARS = 64
MAX_APM_PATTERN_CHARS = 256

APM_TARGETS = frozenset(
    {
        "copilot",
        "claude",
        "grok-build",
        "cursor",
        "opencode",
        "codex",
        "gemini",
        "antigravity",
        "windsurf",
        "kiro",
        "pi",
        "hermes",
        "grok-bot",
        "agent-skills",
    }
)
_APM_TARGET_ALIASES = {"vscode": "copilot", "agents": "copilot", "agy": "antigravity"}
_MCP_TRANSPORTS = frozenset({"stdio", "sse", "http", "streamable-http"})
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_HEX40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
_MCP_NAME_RE = re.compile(r"^[a-zA-Z0-9@_][a-zA-Z0-9._@/:=-]{0,127}$")
_FORBIDDEN_NAMES = frozenset({"__proto__", "constructor", "prototype"})
_LOCAL_REF_RE = re.compile(
    r"\$\{(?:[A-Za-z_][A-Za-z0-9_]*|env:[A-Za-z_][A-Za-z0-9_]*|input:[A-Za-z0-9_.-]+)\}"
)
_LEGACY_VAR_RE = re.compile(r"^<[A-Z_][A-Z0-9_]*>$")
_RESERVED_MCP_EXTRA = frozenset(
    {
        "name",
        "transport",
        "type",
        "command",
        "url",
        "headers",
        "env",
        "args",
        "tools",
        "version",
        "registry",
        "package",
        "enabled",
        "targets",
        "http_headers",
        "env_http_headers",
        "bearer_token_env_var",
        "environment",
        "id",
        "httpUrl",
        "serverUrl",
    }
)


class ApmYamlError(ValueError):
    """APM YAML could not be parsed safely (duplicate keys, aliases, ...)."""


def _now_iso() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat(timespec="seconds")


def _redact(value: Any, limit: int = 300) -> str:
    text = str(value or "")
    try:
        text = redact_secrets(text).text
    except Exception:
        text = "[redaction unavailable]"
    return " ".join(text.split())[:limit]


def _error(
    code: str, message: str, *, component: str = "manifest", field: str = ""
) -> dict[str, str]:
    item = {"code": code, "component": component, "message": _redact(message)}
    if field:
        item["field"] = field
    return item


def _warning(
    code: str, message: str, *, component: str = "manifest", field: str = ""
) -> dict[str, str]:
    item = {"code": code, "component": component, "message": _redact(message)}
    if field:
        item["field"] = field
    return item


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader rejecting aliases/anchors and duplicate mapping keys."""

    def compose_node(self, parent, index):  # type: ignore[override]
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent):
            raise ApmYamlError("YAML aliases are not allowed")
        if getattr(event, "anchor", None) is not None:
            raise ApmYamlError("YAML anchors are not allowed")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):  # type: ignore[override]
        if not isinstance(node, yaml.MappingNode):
            raise yaml.constructor.ConstructorError(
                None, None, f"expected a mapping node, got {node.id}", node.start_mark
            )
        self.flatten_mapping(node)
        mapping: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"found non-string key {key!r}",
                    key_node.start_mark,
                )
            if key in mapping:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"found duplicate key {key!r}",
                    key_node.start_mark,
                )
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def _load_yaml_source(
    source: Path | str | Mapping[str, Any] | None,
    *,
    filename: str,
) -> tuple[dict[str, Any] | None, str | None]:
    if isinstance(source, Mapping):
        return dict(source), None
    if isinstance(source, Path):
        try:
            raw = source.read_bytes()
        except OSError as exc:
            return None, f"cannot read {filename}: {type(exc).__name__}"
    elif isinstance(source, str):
        candidate = Path(source)
        if "\n" not in source and ":" not in source and candidate.exists():
            try:
                raw = candidate.read_bytes()
            except OSError as exc:
                return None, f"cannot read {filename}: {type(exc).__name__}"
        else:
            raw = source.encode("utf-8")
    else:
        return None, f"{filename} is missing"
    if len(raw) > MAX_APM_FILE_BYTES:
        return None, f"{filename} exceeds {MAX_APM_FILE_BYTES} bytes"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, f"{filename} is not valid UTF-8"
    if not text.strip():
        return None, f"{filename} is empty"
    try:
        loaded = yaml.load(text, Loader=_UniqueKeyLoader)  # noqa: S506  # nosec B506 - safe loader subclass
    except ApmYamlError as exc:
        return None, str(exc)
    except yaml.YAMLError as exc:
        return None, f"invalid YAML: {type(exc).__name__}"
    if not isinstance(loaded, dict):
        return None, f"{filename} must be a YAML mapping"
    return loaded, None


def _safe_rel_path(value: Any, *, allow_dot: bool = False) -> bool:
    if not isinstance(value, str) or not value or len(value) > 500:
        return False
    if "\x00" in value or "\\" in value or value.startswith("/"):
        return False
    if re.match(r"^[A-Za-z]:", value):
        return False
    parts = value.split("/")
    if any(part == ".." for part in parts):
        return False
    if not allow_dot and any(part in ("", ".") for part in parts):
        return False
    return True


def _string_list(value: Any, *, max_items: int = 256, max_chars: int = 256) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= max_items
        and all(isinstance(item, str) and 0 < len(item) <= max_chars for item in value)
    )


def _normalize_targets(
    value: Any, errors: list[dict[str, str]], warnings: list[dict[str, str]], field: str
) -> list[str]:
    targets: list[str] = []
    raw_items: list[Any]
    if isinstance(value, str):
        raw_items = [value]
    elif isinstance(value, list):
        raw_items = value
    else:
        errors.append(
            _error("invalid_targets", "targets must be a list of target names", field=field)
        )
        return []
    if len(raw_items) > MAX_APM_TARGETS:
        errors.append(
            _error("invalid_targets", f"at most {MAX_APM_TARGETS} targets are allowed", field=field)
        )
        return []
    for item in raw_items:
        if not isinstance(item, str) or not item.strip():
            errors.append(
                _error("invalid_targets", "targets entries must be non-empty strings", field=field)
            )
            continue
        name = item.strip()
        if len(name) > MAX_APM_TARGET_CHARS:
            errors.append(_error("invalid_targets", "target name is too long", field=field))
            continue
        if name == "all":
            warnings.append(
                _warning(
                    "deprecated_target_all",
                    "'all' is deprecated; list targets explicitly",
                    field=field,
                )
            )
            continue
        if name in _APM_TARGET_ALIASES:
            warnings.append(
                _warning(
                    "deprecated_target_alias",
                    f"target {name!r} is an alias of {_APM_TARGET_ALIASES[name]!r}",
                    field=field,
                )
            )
            name = _APM_TARGET_ALIASES[name]
        if name.startswith("x-") and re.fullmatch(r"x-[a-z0-9][a-z0-9-]*", name):
            warnings.append(
                _warning(
                    "vendor_target", f"vendor target {name!r} has no built-in handler", field=field
                )
            )
            targets.append(name)
            continue
        if name not in APM_TARGETS:
            errors.append(_error("unknown_target", f"unknown target {name!r}", field=field))
            continue
        if name not in targets:
            targets.append(name)
    return targets


def _check_mcp_variable_value(value: Any, *, errors: list[dict[str, str]], field: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) > 4096
        or any(ord(ch) < 0x20 and ch != "\t" for ch in value)
    ):
        errors.append(
            _error(
                "invalid_mcp_value",
                "MCP variable value must be a bounded string",
                component="manifest",
                field=field,
            )
        )
        return
    if _LEGACY_VAR_RE.fullmatch(value.strip()):
        errors.append(
            _error(
                "legacy_variable",
                "legacy <VAR> references were removed; use ${VAR}",
                component="manifest",
                field=field,
            )
        )
        return
    if "${{" in value:
        return
    residue = _LOCAL_REF_RE.sub("", value)
    if "${" in residue or "${env:" in residue:
        errors.append(
            _error(
                "invalid_variable_reference",
                "malformed variable reference",
                component="manifest",
                field=field,
            )
        )
        return
    if "${" not in value:
        try:
            if redact_secrets(value).text != value:
                errors.append(
                    _error(
                        "credential_literal",
                        "literal credential-shaped value is not allowed in manifest",
                        component="manifest",
                        field=field,
                    )
                )
        except Exception:
            pass


def _validate_manifest_docs(
    data: dict[str, Any], errors: list[dict[str, str]], warnings: list[dict[str, str]]
) -> dict[str, Any]:
    known_keys = {
        "$schema",
        "name",
        "version",
        "description",
        "author",
        "license",
        "target",
        "targets",
        "type",
        "scripts",
        "includes",
        "registries",
        "default_host",
        "dependencies",
        "devDependencies",
        "compilation",
        "policy",
        "marketplace",
        "marketplaces",
        "executables",
        "lifecycle",
        "replace",
    }
    for key in data:
        if key not in known_keys and not re.fullmatch(r"x-[a-z][a-z0-9-]*", key):
            warnings.append(_warning("unknown_field", f"unknown manifest field {key!r} is ignored"))
    name = data.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        errors.append(
            _error("invalid_name", "name is required and must be a non-empty string", field="name")
        )
    version = data.get("version")
    if not isinstance(version, str) or not version.strip():
        errors.append(_error("invalid_version", "version is required", field="version"))
    elif not _SEMVER_RE.fullmatch(version):
        warnings.append(
            _warning("non_semver_version", "version is not semantic versioning", field="version")
        )
    for key in ("description", "author", "license"):
        if key in data and (not isinstance(data[key], str) or len(data[key]) > 4000):
            errors.append(_error(f"invalid_{key}", f"{key} must be a string", field=key))
    targets: list[str] = []
    if "target" in data and "targets" in data:
        errors.append(
            _error("target_conflict", "declare only one of target or targets", field="target")
        )
    elif "targets" in data:
        targets = _normalize_targets(data["targets"], errors, warnings, "targets")
    elif "target" in data:
        warnings.append(
            _warning("deprecated_target", "target is deprecated; use targets", field="target")
        )
        targets = _normalize_targets(data["target"], errors, warnings, "target")
    includes = data.get("includes")
    if includes is not None:
        if includes == "auto":
            pass
        elif isinstance(includes, list):
            if len(includes) > 128 or any(
                not _safe_rel_path(item, allow_dot=True) for item in includes
            ):
                errors.append(
                    _error(
                        "invalid_includes",
                        "includes must be relative paths inside the project",
                        field="includes",
                    )
                )
        else:
            errors.append(
                _error(
                    "invalid_includes",
                    "includes must be 'auto' or a list of paths",
                    field="includes",
                )
            )
    scripts = data.get("scripts")
    if scripts is not None:
        if not isinstance(scripts, dict):
            errors.append(
                _error(
                    "invalid_scripts",
                    "scripts must be a mapping of names to commands",
                    field="scripts",
                )
            )
        else:
            for script_name, command in scripts.items():
                if (
                    not isinstance(script_name, str)
                    or not script_name
                    or len(script_name) > 100
                    or not isinstance(command, str)
                    or len(command) > 8192
                ):
                    errors.append(
                        _error(
                            "invalid_scripts",
                            "invalid script entry",
                            field=f"scripts.{_redact(script_name, 60)}",
                        )
                    )
            warnings.append(
                _warning(
                    "scripts_declared",
                    "scripts are declarations only and are never executed on import",
                )
            )
    policy = data.get("policy")
    if policy is not None:
        if not isinstance(policy, dict):
            errors.append(
                _error("invalid_policy_block", "policy must be a mapping", field="policy")
            )
        else:
            fetch_default = policy.get("fetch_failure_default", "warn")
            if fetch_default not in ("warn", "block"):
                errors.append(
                    _error(
                        "invalid_policy_block",
                        "fetch_failure_default must be warn or block",
                        field="policy.fetch_failure_default",
                    )
                )
            if "hash" in policy:
                digest = policy["hash"]
                if not isinstance(digest, str) or not re.fullmatch(
                    r"(?:sha256|sha384|sha512):[0-9a-f]+", digest
                ):
                    errors.append(
                        _error(
                            "invalid_policy_block",
                            "policy.hash must be <algo>:<hex>",
                            field="policy.hash",
                        )
                    )
            algo = policy.get("hash_algorithm", "sha256")
            if algo not in ("sha256", "sha384", "sha512"):
                errors.append(
                    _error(
                        "invalid_policy_block",
                        "hash_algorithm must be sha256, sha384, or sha512",
                        field="policy.hash_algorithm",
                    )
                )
    for block_name in ("dependencies", "devDependencies"):
        block = data.get(block_name)
        if block is None:
            continue
        if not isinstance(block, dict):
            errors.append(
                _error("invalid_dependencies", f"{block_name} must be a mapping", field=block_name)
            )
            continue
        for key in block:
            if key not in ("apm", "mcp", "lsp"):
                warnings.append(
                    _warning(
                        "unknown_dependency_kind",
                        f"unknown dependency kind {key!r} ignored",
                        field=block_name,
                    )
                )
        apm_list = block.get("apm", [])
        if not isinstance(apm_list, list) or len(apm_list) > MAX_APM_DEPENDENCIES:
            errors.append(
                _error(
                    "invalid_dependencies",
                    "dependencies.apm must be a bounded list",
                    field=f"{block_name}.apm",
                )
            )
        else:
            for index, entry in enumerate(apm_list):
                _validate_apm_dependency(entry, errors, warnings, f"{block_name}.apm[{index}]")
        mcp_list = block.get("mcp", [])
        if not isinstance(mcp_list, list) or len(mcp_list) > MAX_APM_DEPENDENCIES:
            errors.append(
                _error(
                    "invalid_dependencies",
                    "dependencies.mcp must be a bounded list",
                    field=f"{block_name}.mcp",
                )
            )
        else:
            for index, entry in enumerate(mcp_list):
                _validate_mcp_dependency(entry, errors, warnings, f"{block_name}.mcp[{index}]")
        lsp_list = block.get("lsp", [])
        if not isinstance(lsp_list, list) or len(lsp_list) > MAX_APM_DEPENDENCIES:
            errors.append(
                _error(
                    "invalid_dependencies",
                    "dependencies.lsp must be a bounded list",
                    field=f"{block_name}.lsp",
                )
            )
        else:
            for index, entry in enumerate(lsp_list):
                _validate_lsp_dependency(entry, errors, warnings, f"{block_name}.lsp[{index}]")
    return {
        "name": data.get("name", ""),
        "version": data.get("version", ""),
        "targets": targets,
        "includes": includes,
        "has_scripts": isinstance(scripts, dict) and bool(scripts),
        "declared_scripts": sorted(scripts) if isinstance(scripts, dict) else [],
    }


def _validate_apm_dependency(
    entry: Any, errors: list[dict[str, str]], warnings: list[dict[str, str]], field: str
) -> None:
    if isinstance(entry, str):
        if not 0 < len(entry) <= 2048 or any(ch.isspace() or ord(ch) < 0x20 for ch in entry):
            errors.append(
                _error(
                    "invalid_apm_dependency",
                    "dependency string is invalid",
                    component="manifest",
                    field=field,
                )
            )
        elif re.match(r"^[a-z]+://[^/@]+@", entry, re.IGNORECASE):
            errors.append(
                _error(
                    "credential_url",
                    "dependency URL must not embed credentials",
                    component="manifest",
                    field=field,
                )
            )
        return
    if not isinstance(entry, dict):
        errors.append(
            _error(
                "invalid_apm_dependency",
                "dependency must be a string or object",
                component="manifest",
                field=field,
            )
        )
        return
    allowed = {
        "git",
        "path",
        "ref",
        "alias",
        "type",
        "allow_insecure",
        "skills",
        "targets",
        "version",
        "registry",
        "id",
        "marketplace",
        "name",
    }
    if (
        "version" in entry
        and "git" in entry
        and not ({"id", "registry", "marketplace"} & set(entry))
    ):
        errors.append(
            _error(
                "git_version_field",
                "use ref for git dependencies; version belongs to registry/marketplace objects",
                component="manifest",
                field=field,
            )
        )
    for key in entry:
        if key not in allowed and not re.fullmatch(r"x-[a-z][a-z0-9-]*", key):
            errors.append(
                _error(
                    "unknown_dependency_field",
                    f"unknown dependency field {key!r}",
                    component="manifest",
                    field=field,
                )
            )
    selectors = [key for key in ("git", "path", "registry", "id", "marketplace") if key in entry]
    if not selectors:
        errors.append(
            _error(
                "invalid_apm_dependency",
                "dependency needs git, path, registry/id, or marketplace",
                component="manifest",
                field=field,
            )
        )
        return
    if "marketplace" in entry and {"git", "path", "registry", "id"} & set(entry):
        errors.append(
            _error(
                "dependency_conflict",
                "marketplace is mutually exclusive with git/path/registry/id",
                component="manifest",
                field=field,
            )
        )
    if ("git" in entry or "path" in entry) and "name" in entry:
        errors.append(
            _error(
                "dependency_conflict",
                "name is only valid for marketplace dependencies",
                component="manifest",
                field=field,
            )
        )
    if "git" in entry and not isinstance(entry["git"], str):
        errors.append(
            _error(
                "invalid_apm_dependency", "git must be a string", component="manifest", field=field
            )
        )
    elif isinstance(entry.get("git"), str):
        git = entry["git"]
        if len(git) > 2048 or any(ch.isspace() for ch in git):
            errors.append(
                _error(
                    "invalid_apm_dependency",
                    "git locator is invalid",
                    component="manifest",
                    field=field,
                )
            )
        elif re.match(r"^https?://[^/@]+@", git, re.IGNORECASE):
            errors.append(
                _error(
                    "credential_url",
                    "git URL must not embed credentials",
                    component="manifest",
                    field=field,
                )
            )
        if git == "parent" and "path" not in entry:
            errors.append(
                _error(
                    "invalid_apm_dependency",
                    "git: parent requires path",
                    component="manifest",
                    field=field,
                )
            )
    if "path" in entry:
        path_value = entry["path"]
        if (
            not isinstance(path_value, str)
            or not path_value
            or len(path_value) > 500
            or "\x00" in path_value
        ):
            errors.append(
                _error(
                    "invalid_apm_dependency",
                    "path must be a non-empty string",
                    component="manifest",
                    field=field,
                )
            )
        elif "git" in entry and not _safe_rel_path(path_value, allow_dot=True):
            errors.append(
                _error(
                    "path_escape",
                    "git subpath must be relative inside the repository",
                    component="manifest",
                    field=field,
                )
            )
    if "alias" in entry:
        alias = entry["alias"]
        if (
            not isinstance(alias, str)
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", alias)
            or alias in (".", "..")
        ):
            errors.append(
                _error(
                    "invalid_alias", "alias must be a safe name", component="manifest", field=field
                )
            )
    if "skills" in entry:
        skills = entry["skills"]
        if (
            not isinstance(skills, list)
            or not skills
            or any(not isinstance(item, str) or not item for item in skills)
        ):
            errors.append(
                _error(
                    "invalid_skills",
                    "skills must be a non-empty list",
                    component="manifest",
                    field=field,
                )
            )
        elif "*" in skills and len(skills) != 1:
            errors.append(
                _error(
                    "invalid_skills",
                    "['*'] cannot be mixed with named skills",
                    component="manifest",
                    field=field,
                )
            )
    if "targets" in entry:
        if isinstance(entry["targets"], list) and len(entry["targets"]) == 0:
            errors.append(
                _error("invalid_targets", "dependency targets must not be empty", field=field)
            )
        else:
            _normalize_targets(entry["targets"], errors, warnings, f"{field}.targets")
    if "marketplace" in entry:
        if not isinstance(entry.get("name"), str) or not re.fullmatch(
            r"[A-Za-z0-9._-]{1,100}", entry["name"]
        ):
            errors.append(
                _error(
                    "invalid_marketplace_plugin",
                    "marketplace plugin needs a valid name",
                    component="manifest",
                    field=field,
                )
            )
        if not isinstance(entry.get("marketplace"), str) or not re.fullmatch(
            r"[A-Za-z0-9._-]{1,100}", entry["marketplace"]
        ):
            errors.append(
                _error(
                    "invalid_marketplace",
                    "marketplace must be a valid catalog name",
                    component="manifest",
                    field=field,
                )
            )
    if "ref" in entry and (
        not isinstance(entry["ref"], str) or not entry["ref"] or len(entry["ref"]) > 200
    ):
        errors.append(
            _error("invalid_ref", "ref must be a bounded string", component="manifest", field=field)
        )


def _validate_mcp_dependency(
    entry: Any, errors: list[dict[str, str]], warnings: list[dict[str, str]], field: str
) -> None:
    if isinstance(entry, str):
        if not entry or len(entry) > 200 or any(ch.isspace() for ch in entry):
            errors.append(
                _error(
                    "invalid_mcp_dependency",
                    "MCP registry reference is invalid",
                    component="manifest",
                    field=field,
                )
            )
        return
    if not isinstance(entry, dict):
        errors.append(
            _error(
                "invalid_mcp_dependency",
                "MCP dependency must be a string or object",
                component="manifest",
                field=field,
            )
        )
        return
    name = entry.get("name")
    if not isinstance(name, str) or not _MCP_NAME_RE.fullmatch(name) or ".." in name.split("/"):
        errors.append(
            _error(
                "invalid_mcp_name",
                "MCP dependency name is missing or invalid",
                component="manifest",
                field=field,
            )
        )
    elif name.lower() in _FORBIDDEN_NAMES or name.split("/")[-1].lower() in _FORBIDDEN_NAMES:
        errors.append(
            _error(
                "reserved_mcp_name",
                "MCP dependency name is reserved",
                component="manifest",
                field=field,
            )
        )
    for key in entry:
        if key in _RESERVED_MCP_EXTRA:
            continue
        if key == "oauth":
            continue
        warnings.append(
            _warning(
                "mcp_passthrough_field",
                f"extra MCP field {key!r} is preserved for target adapters",
                component="manifest",
                field=field,
            )
        )
    registry = entry.get("registry", True)
    if not isinstance(registry, (bool, str)):
        errors.append(
            _error(
                "invalid_mcp_registry",
                "registry must be a boolean or URL string",
                component="manifest",
                field=field,
            )
        )
    if isinstance(registry, str) and len(registry) > 2048:
        errors.append(
            _error(
                "invalid_mcp_registry",
                "registry URL is too long",
                component="manifest",
                field=field,
            )
        )
    self_defined = registry is False
    transport = entry.get("transport")
    if transport is not None and transport not in _MCP_TRANSPORTS:
        errors.append(
            _error(
                "invalid_mcp_transport",
                "transport must be stdio, sse, http, or streamable-http",
                component="manifest",
                field=field,
            )
        )
    if self_defined:
        if transport not in _MCP_TRANSPORTS:
            errors.append(
                _error(
                    "missing_mcp_transport",
                    "self-defined MCP servers require transport",
                    component="manifest",
                    field=field,
                )
            )
            transport = None
        if transport == "stdio":
            command = entry.get("command")
            if (
                not isinstance(command, str)
                or not command
                or len(command) > 1000
                or "\x00" in command
            ):
                errors.append(
                    _error(
                        "missing_mcp_command",
                        "stdio MCP server requires command",
                        component="manifest",
                        field=field,
                    )
                )
            elif any(ch.isspace() for ch in command) and "args" not in entry:
                errors.append(
                    _error(
                        "invalid_mcp_command",
                        "command with whitespace requires an explicit args list",
                        component="manifest",
                        field=field,
                    )
                )
            args = entry.get("args")
            if args is not None and not isinstance(args, list):
                errors.append(
                    _error(
                        "invalid_mcp_args",
                        "self-defined args must be a positional list",
                        component="manifest",
                        field=field,
                    )
                )
        elif transport in ("http", "sse", "streamable-http"):
            url = entry.get("url")
            if (
                not isinstance(url, str)
                or not url
                or len(url) > 2048
                or any(ord(ch) < 0x20 for ch in url)
            ):
                errors.append(
                    _error(
                        "missing_mcp_url",
                        "remote MCP server requires url",
                        component="manifest",
                        field=field,
                    )
                )
            else:
                from machina.platform.agent_plugins import _validate_url

                url_errors: list[dict[str, str]] = []
                if _validate_url(url, url_errors, field) is None:
                    errors.extend(
                        _error(
                            "invalid_mcp_url", item["message"], component="manifest", field=field
                        )
                        for item in url_errors
                    )
    else:
        if "args" in entry and not isinstance(entry["args"], (dict, list)):
            errors.append(
                _error(
                    "invalid_mcp_args",
                    "args must be a mapping or list",
                    component="manifest",
                    field=field,
                )
            )
    for key in ("env", "headers"):
        if key not in entry:
            continue
        mapping = entry[key]
        if not isinstance(mapping, dict) or len(mapping) > 128:
            errors.append(
                _error(
                    f"invalid_mcp_{key}",
                    f"{key} must be a bounded mapping",
                    component="manifest",
                    field=field,
                )
            )
            continue
        for map_key, map_value in mapping.items():
            if (
                not isinstance(map_key, str)
                or not map_key
                or len(map_key) > 200
                or any(ord(ch) < 0x20 for ch in map_key)
            ):
                errors.append(
                    _error(
                        f"invalid_mcp_{key}",
                        f"invalid {key} key",
                        component="manifest",
                        field=field,
                    )
                )
                continue
            _check_mcp_variable_value(map_value, errors=errors, field=f"{field}.{key}.{map_key}")
    if "tools" in entry and (
        not isinstance(entry["tools"], list)
        or any(not isinstance(item, str) for item in entry["tools"])
    ):
        errors.append(
            _error(
                "invalid_mcp_tools",
                "tools must be a list of strings",
                component="manifest",
                field=field,
            )
        )
    if "version" in entry and (
        not isinstance(entry["version"], str) or len(entry["version"]) > 100
    ):
        errors.append(
            _error(
                "invalid_mcp_version", "version must be a string", component="manifest", field=field
            )
        )
    if "package" in entry and entry["package"] not in ("npm", "pypi", "oci"):
        errors.append(
            _error(
                "invalid_mcp_package",
                "package must be npm, pypi, or oci",
                component="manifest",
                field=field,
            )
        )
    if "targets" in entry:
        _normalize_targets(entry["targets"], errors, warnings, f"{field}.targets")


def _validate_lsp_dependency(
    entry: Any, errors: list[dict[str, str]], warnings: list[dict[str, str]], field: str
) -> None:
    if isinstance(entry, str):
        if not entry or len(entry) > 200:
            errors.append(
                _error(
                    "invalid_lsp_dependency",
                    "LSP name is invalid",
                    component="manifest",
                    field=field,
                )
            )
        return
    if not isinstance(entry, dict):
        errors.append(
            _error(
                "invalid_lsp_dependency",
                "LSP dependency must be a string or object",
                component="manifest",
                field=field,
            )
        )
        return
    name = entry.get("name")
    if not isinstance(name, str) or not _MCP_NAME_RE.fullmatch(name):
        errors.append(
            _error("invalid_lsp_name", "LSP name is invalid", component="manifest", field=field)
        )
    command = entry.get("command")
    if not isinstance(command, str) or not command or ".." in command.split("/"):
        errors.append(
            _error(
                "invalid_lsp_command",
                "LSP command is required and may not contain .. segments",
                component="manifest",
                field=field,
            )
        )
    ext_map = entry.get("extensionToLanguage")
    if (
        not isinstance(ext_map, dict)
        or not ext_map
        or any(
            not isinstance(key, str) or not isinstance(value, str) for key, value in ext_map.items()
        )
    ):
        errors.append(
            _error(
                "invalid_lsp_languages",
                "extensionToLanguage must be a non-empty map",
                component="manifest",
                field=field,
            )
        )
    if entry.get("transport", "stdio") not in ("stdio", "socket"):
        errors.append(
            _error(
                "invalid_lsp_transport",
                "LSP transport must be stdio or socket",
                component="manifest",
                field=field,
            )
        )
    if "args" in entry and not isinstance(entry["args"], list):
        errors.append(
            _error("invalid_lsp_args", "LSP args must be a list", component="manifest", field=field)
        )


def validate_apm_manifest(source: Path | str | Mapping[str, Any] | None) -> dict[str, Any]:
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    data, load_error = _load_yaml_source(source, filename="apm.yml")
    if load_error or data is None:
        errors.append(_error("yaml_load_error", load_error or "manifest is missing"))
        return {
            "format": "apm",
            "kind": "manifest",
            "valid": False,
            "errors": errors,
            "warnings": warnings,
            "manifest": None,
        }
    summary = _validate_manifest_docs(data, errors, warnings)
    return {
        "format": "apm",
        "kind": "manifest",
        "valid": not errors,
        "manifest": summary,
        "dependencies": _dependency_inventory(data),
        "mcp_servers": _mcp_inventory(data),
        "errors": errors,
        "warnings": warnings,
    }


def _dependency_inventory(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for block_name in ("dependencies", "devDependencies"):
        block = data.get(block_name)
        if not isinstance(block, dict):
            continue
        for entry in block.get("apm") or []:
            if isinstance(entry, str):
                rows.append(
                    {
                        "identity": _normalize_repo_identity(entry),
                        "source": _source_kind(entry),
                        "dev": block_name == "devDependencies",
                    }
                )
            elif isinstance(entry, dict):
                identity = _dependency_identity_from_entry(entry)
                rows.append(
                    {
                        "identity": identity,
                        "source": "local"
                        if "path" in entry
                        else ("marketplace" if "marketplace" in entry else "git"),
                        "version": entry.get("version"),
                        "ref": entry.get("ref"),
                        "dev": block_name == "devDependencies",
                    }
                )
    return rows


def _mcp_inventory(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for block_name in ("dependencies", "devDependencies"):
        block = data.get(block_name)
        if not isinstance(block, dict):
            continue
        for entry in block.get("mcp") or []:
            if isinstance(entry, str):
                rows.append(
                    {
                        "name": entry,
                        "self_defined": False,
                        "transport": None,
                        "dev": block_name == "devDependencies",
                    }
                )
            elif isinstance(entry, dict):
                rows.append(
                    {
                        "name": entry.get("name", ""),
                        "self_defined": entry.get("registry", True) is False,
                        "transport": entry.get("transport"),
                        "tools": entry.get("tools", ["*"]),
                        "dev": block_name == "devDependencies",
                    }
                )
    return rows


def _source_kind(entry: str) -> str:
    if entry.startswith(("./", "../", "/", "~/", ".\\", "..\\", "~\\")):
        return "local"
    return "git"


def _normalize_repo_identity(entry: str) -> str:
    text = entry.strip()
    if text.startswith(("./", "../", "/", "~/", ".\\", "..\\", "~\\")):
        return "local:" + text
    ref = ""
    if "#" in text:
        text, ref = text.split("#", 1)
    text = text.rstrip("/")
    if text.endswith(".git"):
        text = text[:-4]
    if text.startswith("https://") or text.startswith("http://"):
        text = text.split("://", 1)[1]
        if "@" in text.split("/", 1)[0]:
            text = text.split("@", 1)[1]
    elif text.startswith("ssh://git@"):
        text = text[len("ssh://git@") :]
    elif text.startswith("git@"):
        host, _, path = text[len("git@") :].partition(":")
        text = f"{host}/{path}"
    parts = text.split("/")
    if len(parts) > 1 and parts[0].lower() in ("github.com", "www.github.com"):
        text = "/".join(parts[1:])
    owner_repo = text.split("/")[:2]
    if len(owner_repo) == 2 and (
        parts[0].lower() in ("github.com", "www.github.com") or "." not in parts[0]
    ):
        text = (
            "/".join(owner_repo).lower() + "/" + "/".join(parts[2:])
            if len(parts) > 2
            else "/".join(owner_repo).lower()
        )
    return text + (f"#{ref}" if ref else "")


def _dependency_identity_from_entry(entry: Mapping[str, Any]) -> str:
    if "path" in entry and "git" not in entry:
        return "local:" + str(entry["path"])
    if "git" in entry:
        base = _normalize_repo_identity(str(entry["git"]))
        if entry.get("path"):
            base += "/" + str(entry["path"]).strip("./")
        return base
    if "id" in entry:
        return str(entry["id"])
    if "marketplace" in entry:
        return f"{entry.get('marketplace')}/{entry.get('name')}"
    return str(entry.get("name") or "")


# ---------------------------------------------------------------------------
# Lockfile
# ---------------------------------------------------------------------------


def _validate_hash_map(
    value: Any,
    errors: list[dict[str, str]],
    warnings: list[dict[str, str]],
    field: str,
    *,
    component: str,
) -> None:
    if value is None:
        return
    if not isinstance(value, dict):
        errors.append(
            _error("invalid_hashes", f"{field} must be a mapping", component=component, field=field)
        )
        return
    for path, digest in value.items():
        if not _safe_rel_path(path):
            errors.append(
                _error(
                    "unsafe_path",
                    f"unsafe path in {field}: {_redact(path, 80)}",
                    component=component,
                    field=field,
                )
            )
            continue
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            errors.append(
                _error(
                    "invalid_hash",
                    f"{field} hash must be sha256:<64 hex>",
                    component=component,
                    field=f"{field}.{path}",
                )
            )


def validate_apm_lockfile(
    source: Path | str | Mapping[str, Any] | None, *, verify_files: Path | None = None
) -> dict[str, Any]:
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    component = "lockfile"
    data, load_error = _load_yaml_source(source, filename="apm.lock.yaml")
    if load_error or data is None:
        errors.append(
            _error("yaml_load_error", load_error or "lockfile is missing", component=component)
        )
        return {
            "format": "apm",
            "kind": "lockfile",
            "valid": False,
            "errors": errors,
            "warnings": warnings,
            "lockfile": None,
        }
    version = data.get("lockfile_version")
    if not isinstance(version, str) or version not in ("1", "2", "3", "4"):
        errors.append(
            _error(
                "invalid_lockfile_version",
                "lockfile_version must be a string 1, 2, 3, or 4",
                component=component,
                field="lockfile_version",
            )
        )
    if "apm_version" in data and (
        not isinstance(data["apm_version"], str) or len(data["apm_version"]) > 100
    ):
        errors.append(
            _error(
                "invalid_apm_version",
                "apm_version must be a string",
                component=component,
                field="apm_version",
            )
        )
    dependencies = data.get("dependencies")
    if not isinstance(dependencies, list):
        errors.append(
            _error(
                "invalid_dependencies",
                "dependencies must be a list",
                component=component,
                field="dependencies",
            )
        )
        dependencies = []
    elif len(dependencies) > MAX_APM_DEPENDENCIES:
        errors.append(
            _error(
                "invalid_dependencies",
                "dependency list exceeds bounds",
                component=component,
                field="dependencies",
            )
        )
    if "manifest_targets" in data:
        if not isinstance(data["manifest_targets"], list) or any(
            not isinstance(item, str) for item in data["manifest_targets"]
        ):
            errors.append(
                _error(
                    "invalid_manifest_targets",
                    "manifest_targets must be a list of strings",
                    component=component,
                    field="manifest_targets",
                )
            )
    resolved_deps: list[dict[str, Any]] = []
    for index, entry in enumerate(dependencies):
        field = f"dependencies[{index}]"
        if not isinstance(entry, dict):
            errors.append(
                _error(
                    "invalid_dependency",
                    "lock entry must be a mapping",
                    component=component,
                    field=field,
                )
            )
            continue
        repo_url = entry.get("repo_url")
        if not isinstance(repo_url, str) or not repo_url.strip() or len(repo_url) > 2048:
            errors.append(
                _error(
                    "invalid_lock_dependency",
                    "repo_url is required",
                    component=component,
                    field=field,
                )
            )
        source_kind = entry.get("source")
        if source_kind not in (None, "local", "registry"):
            errors.append(
                _error(
                    "invalid_source",
                    "source must be local or registry",
                    component=component,
                    field=field,
                )
            )
        commit = entry.get("resolved_commit")
        has_registry = source_kind == "registry" or "resolved_hash" in entry
        if not has_registry and source_kind != "local":
            if not isinstance(commit, str) or not _HEX40_RE.fullmatch(commit):
                errors.append(
                    _error(
                        "invalid_commit",
                        "git lock entry requires a 40-character resolved_commit",
                        component=component,
                        field=field,
                    )
                )
        elif commit is not None and (
            not isinstance(commit, str) or not _HEX40_RE.fullmatch(commit)
        ):
            errors.append(
                _error(
                    "invalid_commit",
                    "resolved_commit must be a 40-character hex SHA",
                    component=component,
                    field=field,
                )
            )
        if has_registry:
            resolved_hash = entry.get("resolved_hash")
            if source_kind == "registry" and (
                not isinstance(resolved_hash, str) or not _SHA256_RE.fullmatch(resolved_hash)
            ):
                errors.append(
                    _error(
                        "invalid_resolved_hash",
                        "registry entry requires resolved_hash sha256:<64 hex>",
                        component=component,
                        field=field,
                    )
                )
            if not isinstance(entry.get("version"), str) or not entry.get("version"):
                errors.append(
                    _error(
                        "invalid_registry_version",
                        "registry entry requires version",
                        component=component,
                        field=field,
                    )
                )
            if "resolved_url" in entry and not isinstance(entry["resolved_url"], str):
                errors.append(
                    _error(
                        "invalid_resolved_url",
                        "resolved_url must be a string",
                        component=component,
                        field=field,
                    )
                )
            if entry.get("resolved_url") and re.match(
                r"^[a-z]+://[^/@]+@", str(entry["resolved_url"]), re.IGNORECASE
            ):
                errors.append(
                    _error(
                        "credential_url",
                        "resolved_url must not embed credentials",
                        component=component,
                        field=field,
                    )
                )
        if source_kind == "local":
            if not isinstance(entry.get("local_path"), str) or not entry.get("local_path"):
                warnings.append(
                    _warning(
                        "local_without_path",
                        "local entry has no local_path",
                        component=component,
                        field=field,
                    )
                )
        if "content_hash" in entry and (
            not isinstance(entry["content_hash"], str)
            or not _SHA256_RE.fullmatch(entry["content_hash"])
        ):
            errors.append(
                _error(
                    "invalid_content_hash",
                    "content_hash must be sha256:<64 hex>",
                    component=component,
                    field=field,
                )
            )
        if "deployed_files" in entry:
            files = entry["deployed_files"]
            if not isinstance(files, list) or len(files) > 10_000:
                errors.append(
                    _error(
                        "invalid_deployed_files",
                        "deployed_files must be a bounded list",
                        component=component,
                        field=field,
                    )
                )
            else:
                for path in files:
                    check_path = path[:-1] if isinstance(path, str) and path.endswith("/") else path
                    if not isinstance(path, str) or not _safe_rel_path(check_path):
                        errors.append(
                            _error(
                                "unsafe_path",
                                "deployed_files entry must be a safe project-relative file path",
                                component=component,
                                field=field,
                            )
                        )
        if "deployed_file_hashes" in entry:
            _validate_hash_map(
                entry["deployed_file_hashes"],
                errors,
                warnings,
                f"{field}.deployed_file_hashes",
                component=component,
            )
        if "extensions" in entry and not isinstance(entry["extensions"], dict):
            errors.append(
                _error(
                    "invalid_extensions",
                    "extensions must be a mapping",
                    component=component,
                    field=field,
                )
            )
        resolved_deps.append(entry)
    _validate_hash_map(
        data.get("deployed_file_hashes"),
        errors,
        warnings,
        "deployed_file_hashes",
        component=component,
    )
    local_files = data.get("local_deployed_files")
    if local_files is not None:
        if not isinstance(local_files, list) or len(local_files) > 10_000:
            errors.append(
                _error(
                    "invalid_local_deployed_files",
                    "local_deployed_files must be a bounded list",
                    component=component,
                    field="local_deployed_files",
                )
            )
        else:
            for path in local_files:
                if not _safe_rel_path(path):
                    errors.append(
                        _error(
                            "unsafe_path",
                            "local_deployed_files entry must be a safe relative file path",
                            component=component,
                            field="local_deployed_files",
                        )
                    )
    _validate_hash_map(
        data.get("local_deployed_file_hashes"),
        errors,
        warnings,
        "local_deployed_file_hashes",
        component=component,
    )
    for hashes_key in (
        "deployed_file_hashes",
        "local_deployed_file_hashes",
        "local_staged_file_hashes",
    ):
        if hashes_key in data and not isinstance(data[hashes_key], (dict, type(None))):
            errors.append(
                _error(
                    "invalid_hashes",
                    f"{hashes_key} must be a mapping",
                    component=component,
                    field=hashes_key,
                )
            )
    if "local_staged_files" in data:
        staged = data["local_staged_files"]
        if not isinstance(staged, list) or any(not _safe_rel_path(item) for item in staged):
            errors.append(
                _error(
                    "unsafe_path",
                    "local_staged_files contains an unsafe path",
                    component=component,
                    field="local_staged_files",
                )
            )
    if "deployments" in data:
        deployments = data["deployments"]
        if not isinstance(deployments, list):
            errors.append(
                _error(
                    "invalid_deployments",
                    "deployments must be a list",
                    component=component,
                    field="deployments",
                )
            )
        else:
            valid_owners = {
                str(entry.get("repo_url")) for entry in resolved_deps if entry.get("repo_url")
            } | {".", "local-bundle"}
            for index, row in enumerate(deployments):
                field = f"deployments[{index}]"
                if not isinstance(row, dict):
                    errors.append(
                        _error(
                            "invalid_deployment",
                            "deployment row must be a mapping",
                            component=component,
                            field=field,
                        )
                    )
                    continue
                owners = row.get("owners")
                active = row.get("active_owner")
                if not isinstance(owners, list) or not all(
                    isinstance(item, str) for item in owners
                ):
                    errors.append(
                        _error(
                            "invalid_deployment",
                            "owners must be a list of strings",
                            component=component,
                            field=field,
                        )
                    )
                elif not isinstance(active, str) or active not in owners:
                    errors.append(
                        _error(
                            "invalid_deployment",
                            "active_owner must be one of owners",
                            component=component,
                            field=field,
                        )
                    )
                if row.get("kind") not in ("project-relative", "target-relative", "uri"):
                    errors.append(
                        _error(
                            "invalid_deployment",
                            "deployment kind is invalid",
                            component=component,
                            field=field,
                        )
                    )
                if row.get("scope") not in ("project", "user"):
                    errors.append(
                        _error(
                            "invalid_deployment",
                            "deployment scope must be project or user",
                            component=component,
                            field=field,
                        )
                    )
                content_hash = row.get("content_hash")
                if content_hash is not None and (
                    not isinstance(content_hash, str) or not _SHA256_RE.fullmatch(content_hash)
                ):
                    errors.append(
                        _error(
                            "invalid_hash",
                            "deployment content_hash must be sha256:<64 hex>",
                            component=component,
                            field=field,
                        )
                    )
                if row.get("active_owner") and isinstance(row.get("owners"), list) and valid_owners:
                    # Stale owners are an audit finding, not a parse error; surface as a warning.
                    if row["active_owner"] not in valid_owners and row["active_owner"] not in (
                        ".",
                        "local-bundle",
                    ):
                        warnings.append(
                            _warning(
                                "stale_owner",
                                "deployment owner is not in the lock dependency universe",
                                component=component,
                                field=field,
                            )
                        )
    if "pack" in data:
        pack = data["pack"]
        if not isinstance(pack, dict) or pack.get("format") not in (
            "apm",
            "claude-plugin",
            "agent-plugin",
        ):
            errors.append(
                _error(
                    "invalid_pack",
                    "pack.format must be apm, claude-plugin, or agent-plugin",
                    component=component,
                    field="pack",
                )
            )
        elif "bundle_files" in pack and not isinstance(pack["bundle_files"], dict):
            errors.append(
                _error(
                    "invalid_pack",
                    "pack.bundle_files must be a mapping",
                    component=component,
                    field="pack",
                )
            )
    mcp_servers = data.get("mcp_servers")
    if mcp_servers is not None and not _string_list(mcp_servers, max_items=256, max_chars=200):
        errors.append(
            _error(
                "invalid_mcp_servers",
                "mcp_servers must be a list of names",
                component=component,
                field="mcp_servers",
            )
        )
    if "mcp_configs" in data and not isinstance(data["mcp_configs"], dict):
        errors.append(
            _error(
                "invalid_mcp_configs",
                "mcp_configs must be a mapping",
                component=component,
                field="mcp_configs",
            )
        )
    # Content integrity for an APM bundle / project checkout.
    verified_files: list[str] = []
    if verify_files is not None and isinstance(data.get("local_deployed_file_hashes"), dict):
        root = verify_files
        for relative, expected in data["local_deployed_file_hashes"].items():
            if not _safe_rel_path(relative) or not isinstance(expected, str):
                continue
            try:
                target = (root / relative).resolve(strict=True)
            except (OSError, RuntimeError, ValueError):
                errors.append(
                    _error(
                        "deployed_file_missing",
                        f"deployed file is missing: {relative}",
                        component=component,
                    )
                )
                continue
            if not target.is_relative_to(root.resolve()):
                errors.append(
                    _error(
                        "unsafe_path",
                        f"deployed path escapes project: {relative}",
                        component=component,
                    )
                )
                continue
            actual = "sha256:" + _apm_file_hash(target.read_bytes())
            if actual != expected:
                errors.append(
                    _error(
                        "content_integrity",
                        f"deployed file hash mismatch: {relative}",
                        component=component,
                    )
                )
            else:
                verified_files.append(relative)
    return {
        "format": "apm",
        "kind": "lockfile",
        "valid": not errors,
        "lockfile": {
            "lockfile_version": version,
            "apm_version": data.get("apm_version"),
            "dependency_count": len(resolved_deps),
            "dependencies": [
                {
                    "repo_url": entry.get("repo_url"),
                    "resolved_commit": entry.get("resolved_commit"),
                    "resolved_ref": entry.get("resolved_ref"),
                    "version": entry.get("version"),
                    "package_type": entry.get("package_type"),
                    "source": entry.get("source"),
                }
                for entry in resolved_deps
            ],
            "mcp_servers": list(mcp_servers or []),
            "local_deployed_files": list(local_files or []),
            "verified_files": sorted(verified_files),
        },
        "errors": errors,
        "warnings": warnings,
    }


def _apm_file_hash(data: bytes) -> str:
    canonical = data
    try:
        text = data.decode("utf-8")
        canonical = text.replace("\r\n", "\n").encode("utf-8")
    except UnicodeDecodeError:
        canonical = data
    return hashlib.sha256(canonical).hexdigest()


# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------


def _validate_policy_docs(
    data: dict[str, Any], errors: list[dict[str, str]], warnings: list[dict[str, str]]
) -> dict[str, Any]:
    component = "policy"
    known_top = {
        "$schema",
        "schema_required",
        "name",
        "version",
        "extends",
        "enforcement",
        "fetch_failure",
        "cache",
        "dependencies",
        "mcp",
        "compilation",
        "manifest",
        "unmanaged_files",
        "security",
        "registry_source",
        "marketplace",
        "executables",
        "bin_deploy",
    }
    for key in data:
        if key not in known_top and not key.startswith("x-"):
            warnings.append(
                _warning(
                    "unknown_policy_key", f"unknown policy key {key!r} ignored", component=component
                )
            )
    if "enforcement" in data and data["enforcement"] not in ("off", "warn", "block"):
        errors.append(
            _error(
                "invalid_enforcement",
                "enforcement must be off, warn, or block",
                component=component,
                field="enforcement",
            )
        )
    if "fetch_failure" in data and data["fetch_failure"] not in ("warn", "block"):
        errors.append(
            _error(
                "invalid_fetch_failure", "fetch_failure must be warn or block", component=component
            )
        )
    if "schema_required" in data and not isinstance(data["schema_required"], bool):
        errors.append(
            _error(
                "invalid_schema_required", "schema_required must be a boolean", component=component
            )
        )
    if "extends" in data:
        if data["extends"] is None:
            pass
        elif isinstance(data["extends"], str):
            warnings.append(
                _warning(
                    "policy_extends_not_resolved",
                    "remote policy inheritance is not fetched during validation",
                    component=component,
                )
            )
        else:
            errors.append(
                _error("invalid_extends", "extends must be a string or null", component=component)
            )
    cache = data.get("cache")
    if cache is not None:
        if not isinstance(cache, dict):
            errors.append(
                _error("invalid_policy_cache", "cache must be a mapping", component=component)
            )
        else:
            ttl = cache.get("ttl", 3600)
            if not isinstance(ttl, int) or isinstance(ttl, bool) or ttl <= 0 or ttl > 86400:
                errors.append(
                    _error(
                        "invalid_policy_cache",
                        "cache.ttl must be an integer in 1..86400",
                        component=component,
                    )
                )
    deps = data.get("dependencies")
    if deps is not None:
        if not isinstance(deps, dict):
            errors.append(
                _error(
                    "invalid_policy_dependencies",
                    "dependencies must be a mapping",
                    component=component,
                )
            )
        else:
            for key in ("allow", "deny", "require"):
                value = deps.get(key)
                if value is not None and not _string_list(value, max_items=512, max_chars=256):
                    errors.append(
                        _error(
                            "invalid_policy_patterns",
                            f"dependencies.{key} must be a list of patterns or null",
                            component=component,
                            field=f"dependencies.{key}",
                        )
                    )
            if "max_depth" in deps and (
                not isinstance(deps["max_depth"], int)
                or isinstance(deps["max_depth"], bool)
                or deps["max_depth"] <= 0
            ):
                errors.append(
                    _error(
                        "invalid_max_depth",
                        "dependencies.max_depth must be a positive integer",
                        component=component,
                    )
                )
            if "require_resolution" in deps and deps["require_resolution"] not in (
                "project-wins",
                "policy-wins",
                "block",
            ):
                errors.append(
                    _error(
                        "invalid_require_resolution",
                        "require_resolution is invalid",
                        component=component,
                    )
                )
            if "require_pinned_constraint" in deps and not isinstance(
                deps["require_pinned_constraint"], bool
            ):
                errors.append(
                    _error(
                        "invalid_bool",
                        "require_pinned_constraint must be boolean",
                        component=component,
                    )
                )
    mcp = data.get("mcp")
    if mcp is not None:
        if not isinstance(mcp, dict):
            errors.append(
                _error("invalid_policy_mcp", "mcp must be a mapping", component=component)
            )
        else:
            for key in ("allow", "deny"):
                value = mcp.get(key)
                if value is not None and not _string_list(value, max_items=512, max_chars=256):
                    errors.append(
                        _error(
                            "invalid_policy_patterns",
                            f"mcp.{key} must be a list of patterns or null",
                            component=component,
                        )
                    )
            if "transport" in mcp:
                transport = mcp["transport"]
                if not isinstance(transport, dict) or (
                    "allow" in transport
                    and transport["allow"] is not None
                    and not _string_list(transport["allow"], max_items=8, max_chars=40)
                ):
                    errors.append(
                        _error(
                            "invalid_policy_mcp",
                            "mcp.transport.allow must be null or a list of transports",
                            component=component,
                        )
                    )
            if "self_defined" in mcp and mcp["self_defined"] not in ("allow", "warn", "deny"):
                errors.append(
                    _error(
                        "invalid_policy_mcp",
                        "mcp.self_defined must be allow, warn, or deny",
                        component=component,
                    )
                )
            for key in ("trust_transitive", "require_pinned_version"):
                if key in mcp and not isinstance(mcp[key], bool):
                    errors.append(
                        _error(
                            "invalid_policy_mcp", f"mcp.{key} must be boolean", component=component
                        )
                    )
    manifest = data.get("manifest")
    if manifest is not None:
        if not isinstance(manifest, dict):
            errors.append(
                _error("invalid_policy_manifest", "manifest must be a mapping", component=component)
            )
        else:
            if "scripts" in manifest and manifest["scripts"] not in ("allow", "deny"):
                errors.append(
                    _error(
                        "invalid_policy_manifest",
                        "manifest.scripts must be allow or deny",
                        component=component,
                    )
                )
            for key in ("require_explicit_includes", "require_explicit_targets"):
                if key in manifest and not isinstance(manifest[key], bool):
                    errors.append(
                        _error(
                            "invalid_policy_manifest",
                            f"manifest.{key} must be boolean",
                            component=component,
                        )
                    )
    security = data.get("security")
    if security is not None:
        if not isinstance(security, dict):
            errors.append(
                _error("invalid_policy_security", "security must be a mapping", component=component)
            )
        elif "integrity" in security:
            integrity = security["integrity"]
            if not isinstance(integrity, dict) or (
                "require_hashes" in integrity and not isinstance(integrity["require_hashes"], bool)
            ):
                errors.append(
                    _error(
                        "invalid_policy_security",
                        "security.integrity.require_hashes must be boolean",
                        component=component,
                    )
                )
    executables = data.get("executables")
    if executables is not None:
        if not isinstance(executables, dict):
            errors.append(
                _error(
                    "invalid_policy_executables",
                    "executables must be a mapping",
                    component=component,
                )
            )
        else:
            if "deny_all" in executables and not isinstance(executables["deny_all"], bool):
                errors.append(
                    _error(
                        "invalid_policy_executables",
                        "executables.deny_all must be boolean",
                        component=component,
                    )
                )
            for key in ("deny", "require", "recommend", "enforce"):
                value = executables.get(key)
                if value is not None and not _string_list(value, max_items=512, max_chars=256):
                    errors.append(
                        _error(
                            "invalid_policy_executables",
                            f"executables.{key} must be a list of package strings",
                            component=component,
                        )
                    )
    unmanaged = data.get("unmanaged_files")
    if unmanaged is not None:
        if not isinstance(unmanaged, dict):
            errors.append(
                _error(
                    "invalid_policy_unmanaged",
                    "unmanaged_files must be a mapping",
                    component=component,
                )
            )
        else:
            if "action" in unmanaged and unmanaged["action"] not in ("ignore", "warn", "deny"):
                errors.append(
                    _error(
                        "invalid_policy_unmanaged",
                        "unmanaged_files.action must be ignore, warn, or deny",
                        component=component,
                    )
                )
            if "directories" in unmanaged and not _string_list(
                unmanaged["directories"], max_items=128, max_chars=500
            ):
                errors.append(
                    _error(
                        "invalid_policy_unmanaged",
                        "unmanaged_files.directories must be a list of paths",
                        component=component,
                    )
                )
            if (
                "exclude" in unmanaged
                and unmanaged["exclude"] is not None
                and not _string_list(unmanaged["exclude"], max_items=256, max_chars=256)
            ):
                errors.append(
                    _error(
                        "invalid_policy_unmanaged",
                        "unmanaged_files.exclude must be a list of globs or null",
                        component=component,
                    )
                )
    return {
        "enforcement": data.get("enforcement", "warn"),
        "fetch_failure": data.get("fetch_failure", "warn"),
        "name": data.get("name", ""),
        "version": data.get("version", ""),
        "extends": data.get("extends"),
        "has_dependency_rules": isinstance(deps, dict),
        "has_mcp_rules": isinstance(mcp, dict),
        "has_executable_rules": isinstance(executables, dict),
        "deny_all_executables": bool(isinstance(executables, dict) and executables.get("deny_all")),
    }


def validate_apm_policy(source: Path | str | Mapping[str, Any] | None) -> dict[str, Any]:
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    data, load_error = _load_yaml_source(source, filename="apm-policy.yml")
    if load_error or data is None:
        errors.append(
            _error("yaml_load_error", load_error or "policy is missing", component="policy")
        )
        return {
            "format": "apm",
            "kind": "policy",
            "valid": False,
            "errors": errors,
            "warnings": warnings,
            "policy": None,
        }
    if "schema_required" in data and data["schema_required"] is True and "$schema" not in data:
        errors.append(
            _error("invalid_policy_schema", "schema_required requires $schema", component="policy")
        )
    summary = _validate_policy_docs(data, errors, warnings)
    return {
        "format": "apm",
        "kind": "policy",
        "valid": not errors,
        "policy": summary,
        "errors": errors,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Allow-list evaluation
# ---------------------------------------------------------------------------


def _pattern_match(identity: str, pattern: str) -> bool:
    ident = identity.strip()
    pat = pattern.strip().lower() if pattern.startswith("github.com/") else pattern.strip()
    # Hostless patterns match identities on any host: compare both full and tail.
    candidates = {
        ident.lower() if ident.lower().startswith(("github.com/", "www.github.com/")) else ident
    }
    if candidates and list(candidates)[0].lower().startswith("github.com/"):
        candidates.add(list(candidates)[0].split("/", 1)[1])
    for candidate in list(candidates):
        if fnmatch.fnmatchcase(candidate, pat):
            return True
        if "/" in candidate and fnmatch.fnmatchcase(candidate.split("/", 1)[1], pat):
            return True
        # Local bundle identities ``_local/name`` also match ``**/name`` / ``name``.
        if candidate.startswith("_local/") and fnmatch.fnmatchcase(
            candidate.split("/", 1)[1], pat.lstrip("*/")
        ):
            return True
    if pat.startswith("**/") or pat.startswith("*/"):
        stripped = pat.split("/", 1)[1]
        return any(fnmatch.fnmatchcase(candidate, stripped) for candidate in candidates)
    return False


def _evaluate_dependencies(
    policy: Mapping[str, Any], dependencies: Iterable[str]
) -> list[dict[str, str]]:
    rules = policy.get("dependencies") or {}
    if not isinstance(rules, dict):
        return []
    allow = rules.get("allow")
    deny = rules.get("deny") or []
    violations: list[dict[str, str]] = []
    for identity in sorted(set(dependencies)):
        for pattern in deny:
            if _pattern_match(identity, str(pattern)):
                violations.append(
                    {
                        "rule": "dependencies.deny",
                        "identity": identity,
                        "pattern": str(pattern),
                        "message": "dependency matches deny rule",
                    }
                )
                break
        if allow is not None:
            if not any(_pattern_match(identity, str(pattern)) for pattern in allow):
                violations.append(
                    {
                        "rule": "dependencies.allow",
                        "identity": identity,
                        "message": "dependency is not in allow list",
                    }
                )
    return violations


def _evaluate_mcp(
    policy: Mapping[str, Any], servers: Iterable[tuple[str, str, bool]]
) -> list[dict[str, str]]:
    """servers: iterable of (name, transport, self_defined)."""
    rules = policy.get("mcp") or {}
    if not isinstance(rules, dict):
        return []
    allow = rules.get("allow")
    deny = rules.get("deny") or []
    transport_allow = (
        ((rules.get("transport") or {}).get("allow"))
        if isinstance(rules.get("transport"), dict)
        else None
    )
    self_defined = rules.get("self_defined", "warn")
    violations: list[dict[str, str]] = []
    for name, transport, is_self_defined in sorted(set(servers)):
        for pattern in deny:
            if _pattern_match(name, str(pattern)):
                violations.append(
                    {
                        "rule": "mcp.deny",
                        "server": name,
                        "pattern": str(pattern),
                        "message": "MCP server matches deny rule",
                    }
                )
                break
        if allow is not None and not any(_pattern_match(name, str(pattern)) for pattern in allow):
            violations.append(
                {"rule": "mcp.allow", "server": name, "message": "MCP server is not in allow list"}
            )
        if transport_allow is not None:
            normalized = "http" if transport in ("http", "streamable-http") else transport
            allowed = {
                "http" if item in ("http", "streamable-http") else item for item in transport_allow
            }
            if normalized not in allowed:
                violations.append(
                    {
                        "rule": "mcp.transport.allow",
                        "server": name,
                        "message": "MCP transport is not allowed",
                    }
                )
        if self_defined and self_defined == "deny":
            violations.append(
                {
                    "rule": "mcp.self_defined",
                    "server": name,
                    "message": "self-defined MCP server denied",
                }
            )
    return violations


def evaluate_apm_policy(
    policy_source: Path | str | Mapping[str, Any] | None,
    *,
    dependencies: Iterable[str] = (),
    mcp_servers: Iterable[tuple[str, str, bool]] = (),
    package_types: Iterable[str] = (),
) -> dict[str, Any]:
    report = (
        validate_apm_policy(policy_source)
        if not isinstance(policy_source, Mapping)
        else validate_apm_policy(policy_source)
    )
    if not report.get("valid"):
        return {
            "ok": False,
            "policy_valid": False,
            "violations": report.get("errors", []),
            "errors": report.get("errors", []),
        }
    policy = report["policy"] if "policy" in report else policy_source
    # validate returns summary only; re-load raw fields for rule evaluation.
    raw = (
        policy_source
        if isinstance(policy_source, Mapping)
        else _load_yaml_source(policy_source, filename="apm-policy.yml")[0] or {}
    )
    violations = _evaluate_dependencies(raw, dependencies) + _evaluate_mcp(raw, mcp_servers)
    executables = raw.get("executables") or {}
    if executables.get("deny_all") and list(package_types):
        violations.append(
            {"rule": "executables.deny_all", "message": "all executable primitives are denied"}
        )
    enforcement = str(policy.get("enforcement", "warn"))
    blocking = [
        item
        for item in violations
        if not item["rule"].startswith("mcp.self_defined") or enforcement == "block"
    ]
    return {
        "ok": not (enforcement == "block" and blocking),
        "policy_valid": True,
        "enforcement": enforcement,
        "violations": violations,
        "blocking": blocking if enforcement == "block" else [],
    }


def apply_allowlist_policy(
    policy_source: Path | str | Mapping[str, Any],
    allowlist: Mapping[str, Any],
    *,
    package_identity: str,
    mcp_transports: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Narrow a requested capability allowlist by APM policy rules."""
    report = validate_apm_policy(policy_source)
    if not report.get("valid"):
        return {"ok": False, "violations": report.get("errors", []), "reason": "invalid_policy"}
    raw = (
        policy_source
        if isinstance(policy_source, Mapping)
        else _load_yaml_source(policy_source, filename="apm-policy.yml")[0] or {}
    )
    enforcement = str(raw.get("enforcement") or "warn").lower()
    if enforcement == "off":
        return {
            "ok": True,
            "allowlist": dict(allowlist),
            "violations": [],
            "enforcement": enforcement,
        }
    dep_violations = _evaluate_dependencies(raw, [package_identity])
    hard = (
        [item for item in dep_violations if item["rule"] == "dependencies.deny"]
        if enforcement == "block"
        else []
    )
    if enforcement == "block" and any(
        item["rule"] == "dependencies.allow" for item in dep_violations
    ):
        hard.extend(item for item in dep_violations if item["rule"] == "dependencies.allow")
    if hard:
        return {
            "ok": False,
            "violations": dep_violations,
            "enforcement": enforcement,
            "reason": "dependency_policy",
        }
    violations: list[dict[str, str]] = list(dep_violations)
    allowed = dict(allowlist)
    mcp_allowed = list(allowed.get("mcp") or [])
    transports = dict(mcp_transports or {})
    executables = raw.get("executables") or {}
    executable_blocked = bool(executables.get("deny_all"))
    for pattern in executables.get("deny") or []:
        if _pattern_match(package_identity, str(pattern)):
            executable_blocked = True
            violations.append(
                {
                    "rule": "executables.deny",
                    "identity": package_identity,
                    "pattern": str(pattern),
                    "message": "package executables denied; only passive skills remain allowed",
                }
            )
            break
    mcp_rules = raw.get("mcp") or {}
    if isinstance(mcp_rules, dict):
        if mcp_rules.get("self_defined") == "deny":
            if mcp_allowed:
                violations.append(
                    {
                        "rule": "mcp.self_defined",
                        "message": "self-defined MCP servers denied; MCP allowlist cleared",
                    }
                )
            mcp_allowed = []
        allow_patterns = mcp_rules.get("allow")
        deny_patterns = mcp_rules.get("deny") or []
        kept: list[str] = []
        for server in mcp_allowed:
            if any(_pattern_match(server, str(pattern)) for pattern in deny_patterns):
                violations.append(
                    {"rule": "mcp.deny", "server": server, "message": "MCP server denied by policy"}
                )
                continue
            if allow_patterns is not None and not any(
                _pattern_match(server, str(pattern)) for pattern in allow_patterns
            ):
                violations.append(
                    {
                        "rule": "mcp.allow",
                        "server": server,
                        "message": "MCP server not allowed by policy",
                    }
                )
                continue
            transport_rule = (
                (mcp_rules.get("transport") or {}).get("allow")
                if isinstance(mcp_rules.get("transport"), dict)
                else None
            )
            if transport_rule is not None:
                transport = transports.get(server, "")
                normalized = "http" if transport in ("http", "streamable-http") else transport
                allowed_transports = {
                    "http" if item in ("http", "streamable-http") else item
                    for item in transport_rule
                }
                if normalized not in allowed_transports:
                    violations.append(
                        {
                            "rule": "mcp.transport.allow",
                            "server": server,
                            "message": "MCP transport denied by policy",
                        }
                    )
                    continue
            if executable_blocked:
                violations.append(
                    {
                        "rule": "executables.deny",
                        "server": server,
                        "message": "MCP server cleared by executable deny policy",
                    }
                )
                continue
            kept.append(server)
        mcp_allowed = kept
    if executable_blocked:
        allowed["hooks"] = False
    allowed["mcp"] = sorted(mcp_allowed)
    allowed["hooks"] = bool(allowed.get("hooks")) and not executable_blocked
    if (
        enforcement == "block"
        and violations
        and any(
            item["rule"]
            not in (
                "mcp.self_defined",
                "mcp.allow",
                "mcp.deny",
                "mcp.transport.allow",
                "executables.deny",
            )
            or item in dep_violations
            for item in violations
        )
    ):
        return {
            "ok": False,
            "allowlist": allowed,
            "violations": violations,
            "enforcement": enforcement,
            "reason": "policy_blocked",
        }
    return {"ok": True, "allowlist": allowed, "violations": violations, "enforcement": enforcement}


# ---------------------------------------------------------------------------
# Bundle import/export and project validation
# ---------------------------------------------------------------------------


def validate_apm_project(path: str | os.PathLike[str]) -> dict[str, Any]:
    directory = Path(path).expanduser()
    if directory.is_file():
        directory = directory.parent
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    if not directory.is_dir():
        return {
            "format": "apm",
            "kind": "project",
            "valid": False,
            "errors": [_error("missing_project", "project path does not exist")],
            "warnings": [],
        }
    manifest_path = directory / "apm.yml"
    lock_path = directory / "apm.lock.yaml"
    policy_path = directory / "apm-policy.yml"
    if not any(path.is_file() for path in (manifest_path, lock_path, policy_path)):
        return {
            "format": "apm",
            "kind": "project",
            "valid": False,
            "errors": [
                _error("missing_apm_files", "no apm.yml, apm.lock.yaml, or apm-policy.yml found")
            ],
            "warnings": [],
        }
    manifest_report = validate_apm_manifest(manifest_path) if manifest_path.is_file() else None
    lock_report = (
        validate_apm_lockfile(lock_path, verify_files=directory) if lock_path.is_file() else None
    )
    policy_report = validate_apm_policy(policy_path) if policy_path.is_file() else None
    for report in (manifest_report, lock_report, policy_report):
        if report is None:
            continue
        errors.extend(report.get("errors", []))
        warnings.extend(report.get("warnings", []))
    if (
        manifest_report
        and lock_report
        and manifest_report.get("valid")
        and lock_report.get("valid")
    ):
        locked = {
            entry.get("repo_url")
            for entry in (lock_report.get("lockfile") or {}).get("dependencies", [])
        }
        for dep in manifest_report.get("dependencies", []):
            if (
                dep.get("source") == "git"
                and dep.get("identity")
                and dep["identity"] not in locked
                and not any(
                    str(item).endswith(str(dep["identity"]).split("#")[0])
                    for item in locked
                    if item
                )
            ):
                warnings.append(
                    _warning(
                        "lock_drift",
                        "manifest dependency is not pinned in apm.lock.yaml",
                        component="lockfile",
                    )
                )
    policy_eval = None
    if policy_report and policy_report.get("valid") and policy_path.is_file():
        deps = [
            str(dep.get("identity"))
            for dep in (manifest_report or {}).get("dependencies", [])
            if dep.get("identity")
        ]
        if lock_report:
            deps += [
                str(entry.get("repo_url"))
                for entry in (lock_report.get("lockfile") or {}).get("dependencies", [])
                if entry.get("repo_url")
            ]
        servers = [
            (
                str(item.get("name")),
                str(item.get("transport") or "http"),
                bool(item.get("self_defined")),
            )
            for item in (manifest_report or {}).get("mcp_servers", [])
        ]
        for name in (lock_report or {}).get("lockfile", {}).get("mcp_servers", []):
            if name not in {item[0] for item in servers}:
                servers.append((name, "http", False))
        policy_eval = evaluate_apm_policy(policy_path, dependencies=deps, mcp_servers=servers)
        if not policy_eval.get("ok"):
            errors.append(
                _error("policy_violation", "APM policy violations were found", component="policy")
            )
    return {
        "format": "apm",
        "kind": "project",
        "valid": not errors,
        "path": str(directory),
        "manifest": (manifest_report or {}).get("manifest"),
        "lockfile": (lock_report or {}).get("lockfile"),
        "policy": (policy_report or {}).get("policy"),
        "policy_evaluation": policy_eval,
        "dependencies": (manifest_report or {}).get("dependencies", []),
        "mcp_servers": (manifest_report or {}).get("mcp_servers", []),
        "errors": errors,
        "warnings": warnings,
    }


def export_apm_bundle(
    source: str | os.PathLike[str],
    destination: str | os.PathLike[str],
    *,
    replace: bool = False,
) -> dict[str, Any]:
    """Export an Agent Plugin (managed name or path) as an APM bundle.

    The destination contains the portable plugin files plus ``apm.yml`` and a
    lockfile v4 whose ``local_deployed_files``/hashes pin every deployed file.
    """
    from machina.platform.agent_plugins import (
        _copy_tree_safe,
        _tree_hash,
        list_installed_agent_plugins,
        validate_agent_plugin,
        validate_plugin_name,
    )

    source_text = str(source)
    source_path = Path(source_text).expanduser()
    installed = {row["name"]: row for row in list_installed_agent_plugins()}
    if source_text in installed and not source_path.exists():
        row = installed[source_text]
        if not row.get("present"):
            return {"ok": False, "error": "installed plugin directory is missing"}
        source_path = Path(row["path"])
        if _tree_hash(source_path) != row.get("content_hash"):
            return {"ok": False, "error": "installed plugin content drifted from its locked hash"}
    validation = validate_agent_plugin(source_path)
    if not validation.ok or validation.manifest is None:
        return {
            "ok": False,
            "error": "source plugin is invalid",
            "validation": validation.to_dict(),
        }
    if not validate_plugin_name(validation.name):
        return {"ok": False, "error": "plugin name is not valid for APM export"}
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
    temp_dir = dest.parent / f".apm-export-{dest.name}-{uuid.uuid4().hex[:10]}"
    try:
        copied, total = _copy_tree_safe(validation.root, temp_dir)
        plugin_after = validate_agent_plugin(temp_dir)
        if not plugin_after.ok or plugin_after.name != validation.name:
            raise ValueError("exported plugin failed re-validation")
        manifest_version = str(validation.manifest.get("version") or "0.1.0")
        if not _SEMVER_RE.fullmatch(manifest_version):
            manifest_version = "0.1.0"
        description = _redact(validation.manifest.get("description", ""), 800).replace("\n", " ")
        manifest_doc: dict[str, Any] = {
            "name": validation.name,
            "version": manifest_version,
            "description": description or f"Portable Agent Plugin {validation.name}",
            "includes": "auto",
            "x-machina-agent-plugin": {
                "schemaVersion": validation.schema_version,
                "sourceHash": _tree_hash(temp_dir),
            },
        }
        (temp_dir / "apm.yml").write_text(
            yaml.safe_dump(manifest_doc, sort_keys=False, allow_unicode=True), encoding="utf-8"
        )
        deployed_files = sorted(set(copied) | {"apm.yml"})
        hashes = {
            relative: "sha256:" + _apm_file_hash((temp_dir / relative).read_bytes())
            for relative in deployed_files
        }
        lock_doc = {
            "lockfile_version": "4",
            "apm_version": "1.0.0",
            "dependencies": [],
            "local_deployed_files": deployed_files,
            "local_deployed_file_hashes": hashes,
        }
        (temp_dir / "apm.lock.yaml").write_text(
            yaml.safe_dump(lock_doc, sort_keys=False, allow_unicode=True), encoding="utf-8"
        )
        manifest_report = validate_apm_manifest(temp_dir / "apm.yml")
        lock_report = validate_apm_lockfile(temp_dir / "apm.lock.yaml", verify_files=temp_dir)
        if not manifest_report["valid"] or not lock_report["valid"]:
            raise ValueError("exported APM bundle failed validation")
        os.replace(temp_dir, dest)
        temp_dir = Path()
    except Exception as exc:
        if temp_dir and temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)
        return {"ok": False, "error": _redact(f"{type(exc).__name__}: {exc}")}
    return {
        "ok": True,
        "action": "exported",
        "format": "apm",
        "kind": "bundle",
        "name": validation.name,
        "destination": str(dest),
        "files": deployed_files,
        "content_hash": _tree_hash(dest),
        "total_bytes": total,
    }


def import_apm(
    path: str | os.PathLike[str],
    *,
    allow_mcp: tuple[str, ...] | list[str] = (),
    allow_hooks: bool = False,
    replace: bool = False,
) -> dict[str, Any]:
    """Import an APM bundle or validate/record an APM project without fetching.

    A directory containing ``plugin.json`` plus APM files is imported as an
    Agent Plugin after manifest/lockfile/policy validation and hash
    verification. A manifest/lockfile project without ``plugin.json`` is
    validated and recorded as an inert import receipt (no dependencies fetched
    or executed).
    """
    from machina.platform.agent_plugins import (
        agent_plugins_home,
        install_agent_plugin,
        validate_agent_plugin,
    )

    directory = Path(path).expanduser()
    if directory.is_file():
        directory = directory.parent
    project = validate_apm_project(directory)
    if not project.get("valid"):
        return {
            "ok": False,
            "action": "rejected",
            "project": project,
            "errors": project.get("errors", []),
        }
    policy_path = directory / "apm-policy.yml"
    plugin_json = directory / "plugin.json"
    result: dict[str, Any] = {"ok": True, "project": project}
    if plugin_json.is_file():
        plugin_validation = validate_agent_plugin(directory)
        if not plugin_validation.ok:
            return {
                "ok": False,
                "action": "rejected",
                "project": project,
                "validation": plugin_validation.to_dict(),
                "errors": plugin_validation.errors,
            }
        # If an APM lockfile pins local files, verify the plugin tree is covered.
        lock_path = directory / "apm.lock.yaml"
        if lock_path.is_file():
            lock_report = validate_apm_project(directory)
            if not lock_report.get("valid"):
                return {"ok": False, "action": "rejected", "project": lock_report}
        installed = install_agent_plugin(
            directory,
            allow_mcp=allow_mcp,
            allow_hooks=allow_hooks,
            replace=replace,
            allowlist_policy=policy_path if policy_path.is_file() else None,
        )
        result.update(installed)
        result["project"] = project
        if not installed.get("ok"):
            return result
        return result
    # Manifest/lockfile project import: inert receipt, never fetch/execute.
    receipt_root = agent_plugins_home() / "apm-imports"
    receipt_root.mkdir(parents=True, exist_ok=True)
    name = str((project.get("manifest") or {}).get("name") or directory.name)
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-")[:80] or "apm-project"
    policy_review = project.get("policy_evaluation")
    receipt = {
        "version": 1,
        "recorded_at": _now_iso(),
        "name": safe_name,
        "source": str(directory.resolve()),
        "manifest": project.get("manifest"),
        "lockfile": project.get("lockfile"),
        "dependencies": project.get("dependencies", []),
        "mcp_servers": project.get("mcp_servers", []),
        "policy_review": policy_review,
        "allowlist_requested": {"mcp": list(allow_mcp), "hooks": bool(allow_hooks)},
        "executed": False,
        "fetched": False,
    }
    receipt_path = receipt_root / f"{safe_name}.json"
    fd, temp_name = tempfile.mkstemp(dir=str(receipt_root), prefix=".apm-import-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(receipt, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.chmod(temp_name, 0o600)
        os.replace(temp_name, receipt_path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return {
        "ok": True,
        "action": "validated",
        "imported": False,
        "project": project,
        "record_path": str(receipt_path),
        "policy_review": policy_review,
        "note": "APM manifest/lockfile validated and recorded; no dependency was fetched or executed.",
    }
