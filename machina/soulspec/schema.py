"""Machina persona schema with import/export for Soul Spec packages."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import stat
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from machina.core.agent_def import AgentDef

# Reserved tool name: the registry rejects registration, and JSON preserves it.
_NO_TOOLS_SENTINEL = "__no_tools__"

_LICENSES = {
    "Apache-2.0",
    "MIT",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "CC-BY-4.0",
    "CC0-1.0",
    "ISC",
    "Unlicense",
}
_PACKAGE_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
_SEMVER = re.compile(
    r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?\Z"
)


# RF6-F6: every imported package file is bounded and must be UTF-8 text.
_PACKAGE_FILE_MAX_BYTES = 256 * 1024
_PACKAGE_OWNER_FILE = ".machina-package-owner.json"
# R4-091: bound how many files one manifest may reference, so a manifest
# cannot turn a package import into an unbounded number of reads.
_PACKAGE_REFERENCE_MAX = 64


def _package_file(root: Path, relative: str) -> Path:
    """Resolve a declared package file without allowing traversal or symlinks out."""
    if (
        not relative
        or "\\" in relative
        or relative.startswith("/")
        or any(part in ("", ".", "..") for part in relative.split("/"))
    ):
        raise ValueError(f"invalid package path: {relative!r}")
    result = (root / relative).resolve()
    if not result.is_relative_to(root):
        raise ValueError(f"package path escapes root: {relative!r}")
    return result


def _previous_package_files(root: Path) -> set[str]:
    """Files proven owned by Machina's previous export, not merely declared.

    A destination ``soul.json`` is attacker-controlled content. Deleting every
    path it names would let a crafted manifest remove arbitrary files. Require
    the private ownership marker written by the previous export, bind it to the
    exact manifest bytes, and verify each file's hash before claiming it.
    """
    try:
        marker = json.loads(
            _read_package_file(root / _PACKAGE_OWNER_FILE, label=_PACKAGE_OWNER_FILE).decode(
                "utf-8"
            )
        )
        manifest = _read_package_file(root / "soul.json", label="soul.json")
    except (OSError, ValueError):
        return set()
    if not isinstance(marker, dict):
        return set()
    if marker.get("manifest_sha256") != hashlib.sha256(manifest).hexdigest():
        return set()
    files = marker.get("files")
    if not isinstance(files, dict):
        return set()
    owned: set[str] = set()
    for relative, expected in files.items():
        if not isinstance(relative, str) or not isinstance(expected, str):
            continue
        try:
            path = _package_file(root, relative)
            actual = hashlib.sha256(_read_package_file(path, label=relative)).hexdigest()
        except (OSError, ValueError):
            continue
        if actual == expected:
            owned.add(relative)
    return owned


def _read_package_file(path: Path, *, label: str) -> bytes:
    """Read one regular package file under the size cap with UTF-8 validation.

    O_NOFOLLOW/O_NONBLOCK plus an fstat check prevent FIFOs and device files
    from blocking an import/export indefinitely.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as error:
        raise ValueError(f"package file unreadable: {label}") from error
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"package file is not a regular file: {label}")
        if info.st_size > _PACKAGE_FILE_MAX_BYTES:
            raise ValueError(
                f"package file exceeds size limit ({_PACKAGE_FILE_MAX_BYTES} bytes): {label}"
            )
        chunks: list[bytes] = []
        remaining = _PACKAGE_FILE_MAX_BYTES + 1
        while remaining > 0:
            chunk = os.read(fd, min(65_536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
    except OSError as error:
        raise ValueError(f"package file unreadable: {label}") from error
    finally:
        os.close(fd)
    if len(data) > _PACKAGE_FILE_MAX_BYTES:
        raise ValueError(
            f"package file exceeds size limit ({_PACKAGE_FILE_MAX_BYTES} bytes): {label}"
        )
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"package file must be UTF-8 text: {label}") from error
    return data


def _validate_manifest(manifest: dict[str, Any]) -> dict[str, str]:
    required = (
        "specVersion",
        "name",
        "displayName",
        "version",
        "description",
        "author",
        "license",
        "tags",
        "category",
        "files",
    )
    missing = [key for key in required if key not in manifest]
    if missing:
        raise ValueError(f"soul.json missing required fields: {', '.join(missing)}")
    if manifest["specVersion"] not in {"0.3", "0.4", "0.5"}:
        raise ValueError("unsupported Soul Spec version")
    for key in ("name", "displayName", "version", "description", "license", "category"):
        if not isinstance(manifest[key], str) or not manifest[key].strip():
            raise ValueError(f"{key} must be a non-empty string")
    if not _PACKAGE_NAME.fullmatch(manifest["name"]):
        raise ValueError("name must be kebab-case")
    # Semver core is mandatory; prerelease/build suffixes are accepted.
    if not _SEMVER.fullmatch(manifest["version"]):
        raise ValueError("version must be semver")
    if len(manifest["description"]) > 160:
        raise ValueError("description must be at most 160 characters")
    if manifest["license"] not in _LICENSES:
        raise ValueError("license is not in the Soul Spec allowlist")
    if any(not _PACKAGE_NAME.fullmatch(part) for part in manifest["category"].split("/")):
        raise ValueError("category must be a path of kebab-case names")
    if (
        not isinstance(manifest["author"], dict)
        or not isinstance(manifest["author"].get("name"), str)
        or not manifest["author"]["name"].strip()
    ):
        raise ValueError("author.name is required")
    tags = manifest["tags"]
    if (
        not isinstance(tags, list)
        or len(tags) > 10
        or any(not isinstance(tag, str) or not tag.strip() for tag in tags)
    ):
        raise ValueError("tags must be a list of at most ten non-empty strings")
    files = manifest["files"]
    if not isinstance(files, dict) or not isinstance(files.get("soul"), str):
        raise ValueError("files.soul must name SOUL.md")
    if files["soul"].split("/")[-1] != "SOUL.md":
        raise ValueError("files.soul must name SOUL.md")
    references = {}
    for group in (files, manifest.get("examples", {})):
        if not isinstance(group, dict):
            raise ValueError("files and examples must be objects")
        for key, relative in group.items():
            if not isinstance(relative, str):
                raise ValueError(f"{key} must be a file path")
            references[key] = relative
    if len(references) > _PACKAGE_REFERENCE_MAX:
        raise ValueError(
            f"package declares too many files ({len(references)} > {_PACKAGE_REFERENCE_MAX})"
        )
    if len(references.values()) != len(set(references.values())):
        raise ValueError("package files must not alias the same path")
    for key in ("allowedTools",):
        if key in manifest and (
            not isinstance(manifest[key], list)
            or any(not isinstance(value, str) or not value for value in manifest[key])
        ):
            raise ValueError(f"{key} must be a list of strings")
    skills = manifest.get("recommendedSkills", [])
    if not isinstance(skills, list) or any(
        not isinstance(skill, dict)
        or not isinstance(skill.get("name"), str)
        or not skill["name"]
        or ("required" in skill and type(skill["required"]) is not bool)
        or ("version" in skill and not isinstance(skill["version"], str))
        for skill in skills
    ):
        raise ValueError("recommendedSkills must contain named skill objects")
    legacy_skills = manifest.get("skills", [])
    if not isinstance(legacy_skills, list) or any(
        not isinstance(skill, str) or not skill for skill in legacy_skills
    ):
        raise ValueError("legacy skills must be a list of names")
    disclosure = manifest.get("disclosure", {})
    if not isinstance(disclosure, dict) or (
        "summary" in disclosure
        and (not isinstance(disclosure["summary"], str) or len(disclosure["summary"]) > 200)
    ):
        raise ValueError("disclosure.summary must be at most 200 characters")
    if "deprecated" in manifest and type(manifest["deprecated"]) is not bool:
        raise ValueError("deprecated must be a boolean")
    if "supersededBy" in manifest and not isinstance(manifest["supersededBy"], str):
        raise ValueError("supersededBy must be a string")
    compatibility = manifest.get("compatibility", {})
    if not isinstance(compatibility, dict):
        raise ValueError("compatibility must be an object")
    for key in ("models", "frameworks"):
        if key in compatibility and (
            not isinstance(compatibility[key], list)
            or any(not isinstance(value, str) for value in compatibility[key])
        ):
            raise ValueError(f"compatibility.{key} must be a list of strings")
    if "openclaw" in compatibility and not isinstance(compatibility["openclaw"], str):
        raise ValueError("compatibility.openclaw must be a string")
    if "minTokenContext" in compatibility and (
        type(compatibility["minTokenContext"]) is not int or compatibility["minTokenContext"] < 1
    ):
        raise ValueError("compatibility.minTokenContext must be positive")
    if manifest.get("environment", "virtual") not in {"virtual", "embodied", "hybrid"}:
        raise ValueError("invalid environment")
    if manifest.get("interactionMode", "text") not in {"text", "voice", "multimodal", "gesture"}:
        raise ValueError("invalid interactionMode")
    hardware = manifest.get("hardwareConstraints", {})
    if not isinstance(hardware, dict):
        raise ValueError("hardwareConstraints must be an object")
    for key in ("hasDisplay", "hasSpeaker", "hasMicrophone", "hasCamera", "manipulator"):
        if key in hardware and type(hardware[key]) is not bool:
            raise ValueError(f"hardwareConstraints.{key} must be boolean")
    if "mobility" in hardware and hardware["mobility"] not in {"stationary", "mobile", "limited"}:
        raise ValueError("invalid hardwareConstraints.mobility")
    safety = manifest.get("safety", {})
    if not isinstance(safety, dict):
        raise ValueError("safety must be an object")
    physical = safety.get("physical", {})
    if not isinstance(physical, dict):
        raise ValueError("safety.physical must be an object")
    for key, allowed in (
        ("contactPolicy", {"no-contact", "gentle-contact", "full-contact"}),
        ("emergencyProtocol", {"stop", "alert_operator", "return_home"}),
        ("operatingZone", {"indoor", "outdoor", "both"}),
    ):
        if key in physical and physical[key] not in allowed:
            raise ValueError(f"invalid safety.physical.{key}")
    for key in ("sensors", "actuators"):
        if key in manifest and not isinstance(manifest[key], dict):
            raise ValueError(f"{key} must be an object")
    return references


@dataclass
class SoulSpec:
    """Open standard for agent configuration."""

    name: str
    version: str | None = None
    persona: SoulSpec.Persona | None = None
    workflow: list[SoulSpec.Workflow] = field(default_factory=list)
    skills: list[SoulSpec.Skill] = field(default_factory=list)
    config: SoulSpec.Config | None = None
    package_manifest: dict[str, Any] = field(default_factory=dict, repr=False)
    package_files: dict[str, bytes] = field(default_factory=dict, repr=False)
    learning_enabled: bool = field(default=False, repr=False)

    # ─── Nested dataclasses ──────────────────────────────────────────────

    @dataclass
    class Voice:
        # None means "unspecified" (inherit on merge). Display/serialization
        # defaults to "neutral"/"concise" only when the value is None, so an
        # explicit "neutral"/"concise" override is distinguishable.
        tone: str | None = None
        style: str | None = None

    @dataclass
    class PersonaValue:
        name: str
        weight: float = 0.5

    @dataclass
    class PersonaTrait:
        name: str
        strength: float = 0.5

    @dataclass
    class Persona:
        name: str = ""
        description: str = ""
        values: list[SoulSpec.PersonaValue] = field(default_factory=list)
        traits: list[SoulSpec.PersonaTrait] = field(default_factory=list)
        voice: SoulSpec.Voice | None = None
        system_prompt: str = ""
        requested_style: str = ""
        learned_notes: dict[str, str] = field(default_factory=dict)

    @dataclass
    class Workflow:
        name: str
        description: str = ""
        steps: list[str] = field(default_factory=list)
        tools: list[str] = field(default_factory=list)

    @dataclass
    class Skill:
        name: str
        triggers: list[str] = field(default_factory=list)
        path: str = ""
        progressive_disclosure_level: int = 2  # 1=always, 2=on-demand, 3=deep

    @dataclass
    class Permissions:
        allowed_tools: list[str] = field(default_factory=list)
        denied_tools: list[str] = field(default_factory=list)
        deny_all: bool = False

    @dataclass
    class Config:
        model: str | None = None
        context_budget: int | None = None
        permissions: SoulSpec.Permissions | None = None
        provider: str | None = None

    # ─── Constructors ────────────────────────────────────────────────────

    @classmethod
    def from_package(cls, directory: str | Path) -> SoulSpec:
        """Read a Soul Spec package (soul.json plus SOUL.md).

        The older YAML format remains available through ``from_yaml``.
        """
        root = Path(directory).resolve()
        manifest_bytes = _read_package_file(_package_file(root, "soul.json"), label="soul.json")
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError("soul.json must contain a JSON object")
        references = _validate_manifest(manifest)
        package_files = {}
        for relative in references.values():
            package_files[relative] = _read_package_file(
                _package_file(root, relative), label=relative
            )
        soul_text = package_files[manifest["files"]["soul"]].decode("utf-8")
        if not soul_text.strip():
            raise ValueError("SOUL.md is empty")
        extension = manifest.get("x-machina")
        if extension is not None:
            if not isinstance(extension, dict) or extension.get("version") != 1:
                raise ValueError("unsupported Machina persona extension")
            if not isinstance(extension.get("soulSpec"), dict):
                raise ValueError("Machina extension requires a SoulSpec object")
            try:
                spec = cls.from_dict(extension["soulSpec"])
            except (KeyError, TypeError, AttributeError) as exc:
                raise ValueError("invalid Machina persona extension") from exc
            if spec.name != manifest["name"]:
                raise ValueError("persona extension must match package ownership name")
        else:
            spec = cls(
                name=manifest["name"],
                version=manifest["version"],
                persona=cls.Persona(
                    name=manifest["displayName"],
                    description=manifest["description"],
                    system_prompt=soul_text,
                ),
            )
            if "allowedTools" in manifest:
                allowed = manifest["allowedTools"]
                spec.config = cls.Config(
                    permissions=cls.Permissions(allowed_tools=allowed, deny_all=not allowed)
                )
            spec.skills = [
                cls.Skill(name=item["name"]) for item in manifest.get("recommendedSkills", [])
            ]
        spec.package_manifest = manifest
        spec.package_files = package_files
        if extension is not None and soul_text.strip() != spec.render_prompt().strip():
            raise ValueError(
                "SOUL.md disagrees with the structured Machina persona; re-export the package"
            )
        if extension is not None and "allowedTools" in manifest:
            effective_tools = spec.to_agent_def().tools
            declared = manifest["allowedTools"]
            already_restricted = (
                set(effective_tools) == set(declared)
                if declared
                else _NO_TOOLS_SENTINEL in effective_tools
            )
            if not already_restricted:
                from machina.soulspec.merge import SoulSpecMerger

                spec.config = spec.config or cls.Config()
                spec.config.permissions = SoulSpecMerger._merge_permissions(
                    spec.config.permissions,
                    cls.Permissions(allowed_tools=declared, deny_all=not declared),
                )
        return spec

    def write_package(
        self,
        directory: str | Path,
        *,
        author: str | None = None,
        license: str | None = None,
        category: str | None = None,
        tags: list[str] | None = None,
    ) -> None:
        """Export the runtime persona as a minimal Soul Spec v0.5 package."""
        if not self.persona or not self.persona.system_prompt.strip():
            raise ValueError("a non-empty persona system prompt is required")
        root = Path(directory).resolve()
        source = deepcopy(self.package_manifest)
        author_info = deepcopy(source.get("author", {}))
        if author is not None:
            author_info["name"] = author
        manifest = {
            **source,
            "specVersion": "0.5",
            "name": self.name,
            "displayName": self.persona.name or self.name,
            "version": self.version or "1.0.0",
            "description": self.persona.description[:160],
            "author": author_info,
            "license": license if license is not None else source.get("license", "MIT"),
            "tags": tags if tags is not None else source.get("tags", []),
            "category": category if category is not None else source.get("category", "general"),
            "files": (source.get("files") or {"soul": "SOUL.md"}),
            "x-machina": {"version": 1, "soulSpec": self.to_dict()},
        }
        effective_tools = self.to_agent_def().tools
        if effective_tools:
            manifest["allowedTools"] = [
                tool for tool in effective_tools if tool != _NO_TOOLS_SENTINEL
            ]
        else:
            manifest.pop("allowedTools", None)
        references = _validate_manifest(manifest)
        output_files = dict(self.package_files)
        portable = deepcopy(self)
        portable.learning_enabled = False
        output_files[manifest["files"]["soul"]] = portable.render_prompt().encode("utf-8")
        for relative in references.values():
            if relative not in output_files:
                raise ValueError(f"missing package file: {relative}")
        root.mkdir(parents=True, exist_ok=True)
        # Remove stale files owned by the PREVIOUS export manifest (soul.json)
        # and only those. Unrelated files in the destination directory are
        # never touched, and without a readable previous manifest no ownership
        # exists, so nothing is removed.
        new_files = {_package_file(root, relative) for relative in references.values()}
        new_files.add(_package_file(root, "soul.json"))
        for owned in _previous_package_files(root):
            try:
                owned_path = _package_file(root, owned)
            except ValueError:
                # Invalid traversal/symlink entry: not proof of ownership.
                continue
            if owned_path not in new_files and owned_path.is_file():
                owned_path.unlink()
        for relative in references.values():
            destination = _package_file(root, relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(output_files[relative])
        manifest_path = _package_file(root, "soul.json")
        manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        manifest_path.write_bytes(manifest_bytes)
        owner_files = {
            relative: hashlib.sha256(
                _read_package_file(_package_file(root, relative), label=relative)
            ).hexdigest()
            for relative in references.values()
        }
        owner_files["soul.json"] = hashlib.sha256(manifest_bytes).hexdigest()
        _package_file(root, _PACKAGE_OWNER_FILE).write_text(
            json.dumps(
                {
                    "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
                    "files": owner_files,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

    @classmethod
    def from_yaml(cls, yaml_str: str) -> SoulSpec:
        """Create SoulSpec from a YAML string."""
        from machina.core.yaml_load import safe_load as load_yaml

        data = load_yaml(yaml_str)
        if not isinstance(data, dict):
            raise ValueError("SoulSpec YAML must be a mapping")
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SoulSpec:
        """Create SoulSpec from a plain dict."""
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("name"), str)
            or not data["name"].strip()
        ):
            raise ValueError("SoulSpec requires a non-empty name")
        persona = None
        if data.get("persona"):
            p = data["persona"]
            if not isinstance(p, dict) or any(
                not isinstance(p.get(key, ""), str)
                for key in ("name", "description", "system_prompt", "requested_style")
            ):
                raise ValueError("persona fields must be strings")
            raw_values = p.get("values", [])
            raw_traits = p.get("traits", [])
            if (
                not isinstance(raw_values, list)
                or any(
                    not isinstance(v, dict) or not isinstance(v.get("name"), str)
                    for v in raw_values
                )
                or not isinstance(raw_traits, list)
                or any(
                    not isinstance(t, dict) or not isinstance(t.get("name"), str)
                    for t in raw_traits
                )
            ):
                raise ValueError("persona values/traits must be objects with a name")
            voice_data = p.get("voice")
            if voice_data is not None and not isinstance(voice_data, dict):
                raise ValueError("persona voice must be an object")
            voice = None
            if voice_data:
                voice = cls.Voice(
                    tone=voice_data.get("tone"),
                    style=voice_data.get("style"),
                )
            persona = cls.Persona(
                name=p.get("name", ""),
                description=p.get("description", ""),
                values=[
                    cls.PersonaValue(name=v["name"], weight=v.get("weight", 0.5))
                    for v in raw_values
                ],
                traits=[
                    cls.PersonaTrait(name=t["name"], strength=t.get("strength", 0.5))
                    for t in raw_traits
                ],
                voice=voice,
                system_prompt=p.get("system_prompt", ""),
                requested_style=p.get("requested_style", ""),
                learned_notes=p.get("learned_notes", {}),
            )

        if persona:
            from machina.core.config import validate_value
            from machina.soulspec.runtime import validate_notes

            persona.requested_style = validate_value("persona_description", persona.requested_style)
            persona.learned_notes = validate_notes(persona.learned_notes)

        raw_workflow = data.get("workflow", [])
        if not isinstance(raw_workflow, list) or any(
            not isinstance(w, dict) or not isinstance(w.get("name"), str) for w in raw_workflow
        ):
            raise ValueError("workflow entries must be objects with a name")
        workflow = [
            cls.Workflow(
                name=w["name"],
                description=w.get("description", ""),
                steps=w.get("steps", []),
                tools=w.get("tools", []),
            )
            for w in raw_workflow
        ]

        raw_skills = data.get("skills", [])
        if not isinstance(raw_skills, list) or any(
            not isinstance(s, dict) or not isinstance(s.get("name"), str) for s in raw_skills
        ):
            raise ValueError("skills entries must be objects with a name")
        skills = [
            cls.Skill(
                name=s["name"],
                triggers=s.get("triggers", []),
                path=s.get("path", ""),
                progressive_disclosure_level=s.get("progressive_disclosure", {}).get("level", 2)
                if isinstance(s.get("progressive_disclosure"), dict)
                else s.get("progressive_disclosure_level", 2),
            )
            for s in raw_skills
        ]

        config = None
        if data.get("config"):
            c = data["config"]
            if not isinstance(c, dict):
                raise ValueError("config must be an object")
            permissions = None
            if c.get("permissions"):
                policy = c["permissions"]
                if (
                    not isinstance(policy, dict)
                    or type(policy.get("deny_all", False)) is not bool
                    or any(
                        not isinstance(policy.get(key, []), list)
                        or any(not isinstance(tool, str) for tool in policy.get(key, []))
                        for key in ("allowed_tools", "denied_tools")
                    )
                ):
                    raise ValueError("invalid persona tool permissions")
                allowed = policy.get("allowed_tools", [])
                denied = policy.get("denied_tools", [])
                deny_all = policy.get("deny_all", False)
                if not allowed and denied and not deny_all:
                    # RF6-F5: a denied-only list previously compiled to the
                    # internal __no_tools__ sentinel (deny-everything), which
                    # is almost never the author's intent. Fail loudly instead
                    # of silently voiding every tool.
                    raise ValueError(
                        "permissions with denied_tools but no allowed_tools would deny "
                        "every tool; list allowed_tools explicitly or set deny_all=true"
                    )
                permissions = cls.Permissions(
                    allowed_tools=allowed,
                    denied_tools=denied,
                    deny_all=deny_all,
                )
            config = cls.Config(
                model=c.get("model"),
                provider=c.get("provider"),
                context_budget=c.get("context_budget", 8000),
                permissions=permissions,
            )

        return cls(
            name=data["name"],
            version=data.get("version", "1.0.0"),
            persona=persona,
            workflow=workflow,
            skills=skills,
            config=config,
        )

    # ─── Serialization ───────────────────────────────────────────────────

    def to_dict(self) -> dict[str, Any]:
        """Convert to plain dict."""
        result: dict[str, Any] = {"name": self.name, "version": self.version}
        if self.persona:
            p: dict[str, Any] = {
                "name": self.persona.name,
                "description": self.persona.description,
            }
            if self.persona.values:
                p["values"] = [{"name": v.name, "weight": v.weight} for v in self.persona.values]
            if self.persona.traits:
                p["traits"] = [
                    {"name": t.name, "strength": t.strength} for t in self.persona.traits
                ]
            if self.persona.voice:
                p["voice"] = {
                    "tone": self.persona.voice.tone
                    if self.persona.voice.tone is not None
                    else "neutral",
                    "style": self.persona.voice.style
                    if self.persona.voice.style is not None
                    else "concise",
                }
            if self.persona.requested_style:
                p["requested_style"] = self.persona.requested_style
            if self.persona.learned_notes:
                p["learned_notes"] = dict(self.persona.learned_notes)
            if self.persona.system_prompt:
                p["system_prompt"] = self.persona.system_prompt
            result["persona"] = p
        if self.workflow:
            result["workflow"] = [
                {
                    "name": w.name,
                    "description": w.description,
                    "steps": w.steps,
                    "tools": w.tools,
                }
                for w in self.workflow
            ]
        if self.skills:
            result["skills"] = [
                {
                    "name": s.name,
                    "triggers": s.triggers,
                    "path": s.path,
                    "progressive_disclosure": {"level": s.progressive_disclosure_level},
                }
                for s in self.skills
            ]
        if self.config:
            c: dict[str, Any] = {
                "model": self.config.model,
                "provider": self.config.provider,
                "context_budget": self.config.context_budget,
            }
            if self.config.permissions:
                c["permissions"] = {
                    "allowed_tools": self.config.permissions.allowed_tools,
                    "denied_tools": self.config.permissions.denied_tools,
                    "deny_all": self.config.permissions.deny_all,
                }
            result["config"] = c
        return result

    def to_yaml(self) -> str:
        """Serialize to YAML string."""
        return yaml.dump(self.to_dict(), default_flow_style=False, sort_keys=False)

    def to_agent_def(self) -> AgentDef:
        """Convert SoulSpec to AgentDef."""
        system_prompt = ""
        tools: list[str] = []
        if self.persona:
            system_prompt = self.persona.system_prompt.strip()
        if self.workflow:
            for wf in self.workflow:
                for t in wf.tools:
                    if t not in tools:
                        tools.append(t)
        if self.config and self.config.permissions:
            permissions = self.config.permissions
            if permissions.allowed_tools:
                tools = (
                    [t for t in tools if t in permissions.allowed_tools]
                    if tools
                    else list(permissions.allowed_tools)
                )
            tools = [t for t in tools if t not in permissions.denied_tools]
            if permissions.deny_all or (
                not tools and (permissions.allowed_tools or permissions.denied_tools)
            ):
                # AgentDef uses [] to mean every tool; a private sentinel keeps
                # an explicitly empty effective allowlist empty at runtime.
                tools = [_NO_TOOLS_SENTINEL]
        return AgentDef(
            name=self.name,
            soul_spec=self.to_storage_dict(),
            description=self.persona.description if self.persona else "",
            system_prompt=system_prompt,
            tools=tools,
            model=self.config.model if self.config else None,
            provider=self.config.provider if self.config else None,
        )

    def render_prompt(self, *, can_learn: bool = False, rsi_choice: dict | None = None) -> str:
        from machina.soulspec.runtime import render_persona

        return render_persona(self, can_learn=can_learn, rsi_choice=rsi_choice)

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "spec": self.to_dict(),
            "manifest": deepcopy(self.package_manifest),
            "files": {
                name: base64.b64encode(content).decode("ascii")
                for name, content in self.package_files.items()
            },
        }

    @classmethod
    def from_storage_dict(cls, data: dict[str, Any]) -> SoulSpec:
        spec = cls.from_dict(data["spec"])
        spec.package_manifest = deepcopy(data.get("manifest", {}))
        spec.package_files = {
            name: base64.b64decode(content, validate=True)
            for name, content in data.get("files", {}).items()
        }
        return spec
