"""Classify routine project commands; unknown execution still needs review.

Build/test/lint workflows execute trusted project code. This is an operator
trust decision, not a claim that host execution is isolated or read-only.
"""

from __future__ import annotations

import re
from pathlib import Path

_PROJECT_COMMANDS = frozenset(
    {
        "ls",
        "cat",
        "grep",
        "rg",
        "find",
        "echo",
        "pwd",
        "head",
        "tail",
        "wc",
        "diff",
        "mkdir",
        "touch",
        "cp",
        "pytest",
        "ruff",
        "mypy",
        "tsc",
        "vitest",
        "whoami",
        "uname",
        "date",
        "uptime",
    }
)
_GIT_COMMANDS = frozenset(
    {
        "status",
        "diff",
        "log",
        "show",
        "ls-files",
        "ls-tree",
        "rev-parse",
        "rev-list",
        "describe",
        "blame",
        "shortlog",
        "grep",
        "add",
        "commit",
    }
)


# Exact local inspection forms. Additional flags and operands can select
# mutating behavior even when the command name looks read-only.
_GIT_INSPECTIONS = frozenset(
    {
        ("branch",),
        ("branch", "--list"),
        ("remote",),
        ("remote", "-v"),
        ("remote", "--verbose"),
        ("tag",),
        ("tag", "-l"),
        ("tag", "--list"),
        ("stash", "list"),
        ("worktree", "list"),
        ("submodule", "status"),
        ("symbolic-ref", "--short", "HEAD"),
        ("version",),
    }
)
_VERSION_COMMANDS = frozenset({"python", "python3", "node", "npm", "pnpm", "yarn", "uv", "git"})
_FILE_INSPECTIONS = frozenset(
    {"sort", "uniq", "stat", "cksum", "md5sum", "sha1sum", "sha256sum", "shasum"}
)
_SED_PRINT_LINES = re.compile(r"(?:[1-9][0-9]*(?:,[1-9][0-9]*)?)?p")


def _strip_git_pager_flags(args: list[str]) -> list[str]:
    """Drop git's global ``--no-pager``/``-P`` before subcommand checks.

    The capability classifiers must agree on the real subcommand: stripping
    here without stripping in ``_recursive_traversal`` would turn
    ``git --no-pager grep`` into a routine command that skips review.
    """
    while args and args[0] in {"--no-pager", "-P"}:
        args = args[1:]
    return args


_WORKFLOWS = frozenset({"test", "build", "lint", "typecheck", "check", "format"})
_ESCAPE_ARGS = frozenset(
    {
        "-exec",
        "-execdir",
        "-ok",
        "-okdir",
        "-delete",
        # GNU find output-writing primaries consume a file operand and write
        # attacker-directed content; they require file-write review.
        "-fprint",
        "-fprint0",
        "-fprintf",
        "-fls",
        "-c",
        "-C",
        "--config",
        "-o",
        "--output",
        "--output-file",
        "--pre",
        "--ext-diff",
        "--textconv",
        "--no-index",
        "--upload-pack",
        "--exec-path",
        "--git-dir",
        "--work-tree",
    }
)
# R4-061: bare `-c`/`-C`/`-o` are format/output selectors for the read-only
# commands below — `wc -c`, `ls -C`, `ls -o`, `grep -C 2`, `head -c N`,
# `diff -c` — and must stay routine. For every other command, and for every
# ATTACHED spelling (`-cVALUE`, `-CVALUE`, `-oVALUE`; guarded below), the
# same letters redirect behavior (git's global -c/-C config/chdir, python -c
# code evaluation, find's boolean -o) and stay review.
_CALIBRATED_BARE_FLAGS = {
    "ls": frozenset({"-C", "-o"}),
    "wc": frozenset({"-c"}),
    "grep": frozenset({"-C"}),
    "head": frozenset({"-c"}),
    "diff": frozenset({"-c"}),
}


_GIT_PATCH_FLAGS = frozenset(
    {
        "-p",
        "--patch",
        "--raw",
        "--word-diff",
        "--word-diff-regex",
        "--binary",
        "-c",
        "--cc",
        "--combined",
        "-U",
        "--unified",
    }
)
_GIT_METADATA_FLAGS = frozenset(
    {
        "--stat",
        "--shortstat",
        "--stat-width",
        "--stat-name-width",
        "--stat-count",
        "--compact-summary",
        "--name-only",
        "--name-status",
        "--no-patch",
        "--quiet",
        "--check",
        "--summary",
        "-s",
    }
)
_SENSITIVE_HISTORY_PATH = re.compile(
    r"(^|/)(?:\.env(?:[./]|$)|\.envrc(?:[./]|$)|\.netrc(?:[./]|$)|"
    r"\.pgpass(?:[./]|$)|\.ssh(?:/|$)|\.aws(?:/|$)|\.gnupg(?:/|$)|"
    r"id_(?:rsa|dsa|ecdsa|ed25519)(?:[./]|$)|credentials(?:[./]|$)|"
    r"secrets?(?:[./]|$))",
    re.IGNORECASE,
)
_PUBLIC_ENV_EXAMPLES = frozenset({".env.example", ".env.sample", ".env.template"})
_SENSITIVE_SUFFIXES = (".env", ".pem", ".key", ".p12", ".pfx", ".keystore", ".jks")
_SENSITIVE_DIRECTORIES = frozenset({".ssh", ".aws", ".gnupg", ".machina", ".kube", ".docker"})


def _is_git_patch_flag(arg: str) -> bool:
    """Any form that can make git print historical file content."""
    if arg in _GIT_PATCH_FLAGS:
        return True
    if arg.startswith(("--patch", "--word-diff", "--unified")):
        return True
    if arg.startswith("-U") and arg != "-U":
        return True
    # Combined short flags such as -up / -pU5.
    return (
        arg.startswith("-")
        and not arg.startswith("--")
        and any(char in {"p", "u"} for char in arg[1:])
    )


def _git_show_paths_are_non_sensitive(args: list[str]) -> bool:
    """Allow ``git show <rev>:<path>`` only for non-secret paths.

    Reading one ordinary tracked file from a revision is the same authority as
    ``cat`` on it. A bare ``git show`` prints the whole commit patch, and a
    sensitive path (``.env``, a key, credentials) still needs review.
    """
    operands = [arg for arg in args if not arg.startswith("-")]
    if not operands:
        return False
    for operand in operands:
        _rev, separator, path = operand.partition(":")
        if not separator:
            return False
        # Index forms are ``:0:path`` / ``:path``; drop a numeric stage prefix.
        stage, stage_separator, remainder = path.partition(":")
        if stage_separator and stage.isdigit():
            path = remainder
        if not path:
            return False
        lowered = path.lower()
        parts = set(lowered.split("/"))
        base = lowered.rsplit("/", 1)[-1]
        if base in _PUBLIC_ENV_EXAMPLES:
            continue
        if parts & _SENSITIVE_DIRECTORIES:
            return False
        if base.endswith(_SENSITIVE_SUFFIXES):
            return False
        if _SENSITIVE_HISTORY_PATH.search(path):
            return False
    return True


def _git_content_read_allowed(args: list[str]) -> bool:
    """Reject git forms that print historical file contents without review.

    ``git log -p``, ``git show`` (default patch), and ``git diff`` (default
    patch) can print a committed ``.env`` or credential from history even when
    the current tree has no sensitive path. Metadata-only forms remain routine.
    """
    if not args:
        return False
    subcommand, tail = args[0], args[1:]
    if any(_is_git_patch_flag(arg) for arg in tail):
        return False
    if subcommand == "log":
        return True
    if subcommand == "show":
        if any(arg in _GIT_METADATA_FLAGS for arg in tail):
            return True
        return _git_show_paths_are_non_sensitive(tail)
    if subcommand == "diff":
        return any(arg in _GIT_METADATA_FLAGS for arg in tail)
    return True


def executable_name(value: str) -> str:
    return value.replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")


def command_path_values(argv: list[str]) -> list[str]:
    """Include common attached file-option operands in path inspection."""
    if not argv:
        return []
    file_options = {
        "cp": ("-t",),
        "touch": ("-r",),
        "grep": ("-f",),
        "rg": ("-f",),
        "git": ("-F",),
    }.get(executable_name(argv[0]), ())
    values = []
    for arg in argv[1:]:
        if arg.startswith("--") and "=" in arg:
            values.append(arg.split("=", 1)[1])
        elif arg.startswith("-") and not arg.startswith("--"):
            for option in file_options:
                match = re.fullmatch(r"-[A-Za-z]*?" + re.escape(option[1:]) + r"(.+)", arg)
                if match:
                    values.append(match[1])
                    break
        elif not arg.startswith("-"):
            values.append(arg)
    return values


def routine_project_command(argv: list[str], cwd: str, root: Path) -> bool:
    if not argv or not Path(cwd).resolve().is_relative_to(root):
        return False
    # Absolute/relative executable paths could be a substituted project script.
    # Common virtualenv bin paths are still opaque until explicitly approved.
    if "/" in argv[0] or "\\" in argv[0]:
        return False
    calibrated = _CALIBRATED_BARE_FLAGS.get(executable_name(argv[0]), frozenset())
    if any(arg.split("=", 1)[0] in _ESCAPE_ARGS and arg not in calibrated for arg in argv[1:]):
        return False
    if any(
        arg.startswith(("-o", "-c", "-C")) and not arg.startswith("--") and len(arg) > 2
        for arg in argv[1:]
    ):
        return False
    # Unrecognized compact options containing paths/configuration are not
    # ordinary boolean flags; require review rather than ignoring operands.
    if any(
        arg.startswith("-") and not arg.startswith("--") and not re.fullmatch(r"-[A-Za-z0-9]+", arg)
        for arg in argv[1:]
    ):
        return False
    # Arguments that clearly name outside paths must not inherit project
    # authority. Unknown grammars never reach this path.
    for value in command_path_values(argv):
        if value.startswith("~") or "://" in value:
            return False
        if not value.startswith("-"):
            path = Path(value.replace("\\", "/"))
            path = path if path.is_absolute() else Path(cwd) / path
            try:
                if not path.resolve().is_relative_to(root):
                    return False
            except (OSError, RuntimeError, ValueError):
                return False
    command, args = executable_name(argv[0]), argv[1:]
    if command in _VERSION_COMMANDS and args == ["--version"]:
        return True
    if command in _FILE_INSPECTIONS:
        return len(args) == 1 and not args[0].startswith("-")
    if command == "sed":
        return (
            len(args) == 3
            and args[0] == "-n"
            and _SED_PRINT_LINES.fullmatch(args[1]) is not None
            and not args[2].startswith("-")
        )
    if command == "mv":
        if len(args) != 3 or args[0] != "-n" or any(arg.startswith("-") for arg in args[1:]):
            return False
        source, target = (Path(cwd) / arg for arg in args[1:])
        return source.is_file() and not source.is_symlink() and not target.is_dir()
    if command == "git":
        args = _strip_git_pager_flags(args)
        if not args:
            return False
        if tuple(args) in _GIT_INSPECTIONS:
            return True
        if args[0] == "grep" and any(
            arg.startswith(("-O", "--open-files-in-pager")) for arg in args[1:]
        ):
            return False
        if args[0] in {"log", "show", "diff"} and not _git_content_read_allowed(args):
            return False
        return args[0] in _GIT_COMMANDS and not any(
            arg in {"--amend", "--force", "-f"} for arg in args[1:]
        )
    if command in {"npm", "pnpm", "yarn"}:
        if args and args[0] == "run":
            args = args[1:]
        return bool(args and args[0] in _WORKFLOWS)
    if command in {"python", "python3"}:
        return len(args) >= 2 and args[0] == "-m" and args[1] in {"pytest", "ruff", "mypy"}
    if command == "uv":
        return bool(args and args[0] == "run" and routine_project_command(args[1:], cwd, root))
    return command in _PROJECT_COMMANDS


def shell_stages_with_cwd(payload: str, cwd: str, root: Path) -> list[tuple[list[str], str]] | None:
    """Classify one leading literal ``cd <dir> && <command>`` inside the workspace."""
    from machina.permissions.shell import simple_shell_commands

    stages = simple_shell_commands(payload)
    if not stages:
        return None
    if not any(stage[0] == "cd" for stage in stages):
        return [(stage, cwd) for stage in stages]
    if len(stages) != 2 or simple_shell_commands(payload, and_only=True) is None:
        return None
    navigation, command = stages
    if navigation[0] != "cd" or len(navigation) != 2 or command[0] == "cd":
        return None
    operand = navigation[1]
    # Explicit paths avoid CDPATH search. Keep logical and physical cwd the
    # same by leaving parent navigation and symlink traversal to review.
    if not operand.startswith(("./", "/")) or any("\\" in part for part in command):
        return None
    try:
        target = Path(cwd).resolve() / operand
        resolved = target.resolve(strict=True)
        if target != resolved or not resolved.is_relative_to(root) or not resolved.is_dir():
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return [(command, str(resolved))]


def routine_shell_command(payload: str, cwd: str, root: Path) -> bool:
    stages = shell_stages_with_cwd(payload, cwd, root)
    return bool(
        stages
        and all(routine_project_command(stage, stage_cwd, root) for stage, stage_cwd in stages)
    )
