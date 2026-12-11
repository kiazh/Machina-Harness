#!/usr/bin/env bash
# Machina zero-friction installer.
#
# Just works:
#   curl -fsSL https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.sh | bash
#
# With options (note the `--` after `-s` when piping via curl):
#   curl -fsSL https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.sh | bash -s -- --dir ~/machina --dev
#   curl -fsSL https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.sh | bash -s -- --interactive
#
# Local:
#   ./install.sh [--dir DIR] [--dev] [--no-ui] [--interactive] [--yes] [--with-docker-db|--no-docker-db] [--skip-init] [--interop MODE]
#
# What it does, in order:
#   1. Uses --dir / MACHINA_INSTALL_DIR when given; otherwise the current
#      checkout, or clones REPO_URL into ./machina
#   2. Checks python>=3.11, node>=22.19 (UI only), npm, git
#   3. Creates .venv, pip install -e . (or .[dev])
#   4. npm ci --prefix ui (unless --no-ui, Node <22.19, or npm absent)
#   5. Seeds .env from .env.example (any missing target, not only the default)
#      and generates random API/provenance/OAuth-master keys (never prompts
#      when piped unless --interactive and a terminal is available)
#   6. Collects guided setup choices in a terminal, then tries `machina init`; on failure auto-provisions Postgres (docker, then
#      native PostgreSQL via Homebrew/apt/dnf/pacman unless --with-docker-db
#      pinned it to Docker) and retries. OS-aware: macos | windows | linux.
#   7. Applies `machina setup --non-interactive --skip-init` (preserving
#      existing .env values) and runs `machina doctor`.
#   8. Installs an `machina` shim in ~/.local/bin, persists it to the shell rc
#      (~/.zshrc / ~/.bash_profile / ~/.bashrc), and on Windows registers the
#      venv in the user Path for PowerShell — so `machina` works in new shells.
#   9. Detects external agent harnesses (OpenCode, Codex, Hermes) and registers
#      Machina's MCP server with the chosen ones (--interop auto|all|none).
#  10. Launches the terminal UI when an interactive terminal is available,
#      otherwise prints exactly one command: `machina`.
#
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/kiazh/Machina-Harness.git}"
REPO_REF="${MACHINA_INSTALL_REF:-main}"
INSTALL_DIR="${MACHINA_INSTALL_DIR:-}"
DO_DEV=0
DO_UI=1
INTERACTIVE=0
ASSUME_YES=0
SKIP_INIT=0
DOCKER_DB="auto" # auto | yes | no
DB_AUTO="yes" # provision a local Postgres (docker, then native) when machina init fails
SHELL_RC="yes" # append ~/.local/bin to PATH in the shell rc file (opt out with --no-shell-rc)
INTEROP_MODE="${MACHINA_INTEROP:-auto}" # auto | all | none (external harness MCP registration)
PYTHON_BIN=""

case "${MACHINA_UI_REDUCED_MOTION:-${AH_UI_REDUCED_MOTION:-}}" in
  1|[tT][rR][uU][eE]) INSTALLER_ANIMATE=0 ;;
  *) INSTALLER_ANIMATE=1 ;;
esac

log() {
  if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-dumb}" != "dumb" ]; then
    printf '  \033[38;2;205;184;203m·\033[0m  %s\n' "$*"
  else
    printf '[install] %s\n' "$*"
  fi
}
warn() {
  if [ -t 2 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-dumb}" != "dumb" ]; then
    printf '\033[1;33m[warn]\033[0m %s\n' "$*" >&2
  else
    printf '[warn] %s\n' "$*" >&2
  fi
}
die() { warn "$*"; exit 1; }

usage() {
  cat <<'EOF'
Usage: install.sh [options]

Options:
  --dir DIR        Install directory (default: ./machina when cloning,
                   otherwise current directory if already a checkout)
  --dev            Install Python dev extras (pip install -e ".[dev]")
  --no-ui          Skip the terminal UI (the private browser is still provisioned)
  --interactive    Open guided setup in /dev/tty, including when piped from curl
  -y, --yes, --non-interactive
                   Never prompt; generate defaults and finish (default when piped)
  --with-docker-db Force auto-start of local Postgres via docker on init failure
                   (never falls back to a native/package-manager install)
  --no-docker-db   Never use docker for the DB; native PostgreSQL provisioning
                   (Homebrew/apt/dnf/pacman) is still attempted
  --no-auto-db     Never auto-provision Postgres (docker or native); just warn
  --no-shell-rc    Don't touch shell rc files (~/.zshrc etc.); print PATH hint only
  --skip-init      Skip automatic `machina init` (DB schema creation)
  --interop MODE   External harness MCP registration: auto (default — prompt
                   on a TTY, otherwise print the detection summary), all
                   (register every detected OpenCode/Codex/Hermes), none (skip)
  -h, --help       Show this help

Env: REPO_URL, MACHINA_INSTALL_DIR, MACHINA_INSTALL_REF (default: main),
     MACHINA_INTEROP (=--interop MODE)
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dir) [ $# -ge 2 ] || die "--dir requires a value"; INSTALL_DIR="${2:-}"; shift 2 ;;
    --dev) DO_DEV=1; shift ;;
    --no-ui) DO_UI=0; shift ;;
    --interactive) INTERACTIVE=1; shift ;;
    -y|--yes|--non-interactive) ASSUME_YES=1; shift ;;
    --with-docker-db) DOCKER_DB="yes"; shift ;;
    --no-docker-db) DOCKER_DB="no"; shift ;;
    --no-auto-db) DB_AUTO="no"; shift ;;
    --no-shell-rc) SHELL_RC="no"; shift ;;
    --skip-init) SKIP_INIT=1; shift ;;
    --interop)
      [ $# -ge 2 ] || die "--interop requires a value (auto|all|none)"
      case "${2:-}" in
        auto | all | none) INTEROP_MODE="${2:-}" ;;
        *) die "--interop must be auto, all, or none (got '${2:-}')" ;;
      esac
      shift 2
      ;;
    -h|--help) usage; exit 0 ;;
    *) die "Unknown option: $1 (see --help)" ;;
  esac
done

# Piped via `curl | bash` => stdin is not a TTY => default to non-interactive.
if [ ! -t 0 ] && [ "$INTERACTIVE" = "0" ]; then
  ASSUME_YES=1
fi

# A bad MACHINA_INTEROP in the environment is a warning, not a fatal error:
# install continues and simply skips harness registration.
case "$INTEROP_MODE" in
  auto | all | none) ;;
  *)
    warn "MACHINA_INTEROP='$INTEROP_MODE' is not auto|all|none; skipping interop setup"
    INTEROP_MODE="none"
    ;;
esac

is_repo_dir() { [ -f "$1/pyproject.toml" ] && [ -d "$1/machina" ] && [ -d "$1/ui" ]; }

# clone_into_app_dir — clone REPO_URL into APP_DIR.
# F-33: operators may pre-create the target (e.g. to hold a pre-seeded .env
# before install.sh runs). `git clone` refuses a non-empty destination, so for
# that case clone into a temporary directory and merge it in without ever
# overwriting the operator's files. A normal empty/missing target keeps the
# plain one-step clone.
show_banner() {
  [ "${MACHINA_PACKAGE_INSTALL:-0}" = "1" ] && return 0
  printf '\n'
  if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-dumb}" != "dumb" ]; then
    printf '  \033[1;38;2;22;17;28;48;2;170;178;255m MACHINA \033[0m  Setup\n'
  else
    printf '  MACHINA  Setup\n'
  fi
}

stage() {
  if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-dumb}" != "dumb" ]; then
    printf '\n  \033[38;2;170;178;255m│\033[0m  %s\n' "$*"
  else
    printf '\n  %s\n' "$*"
  fi
}

# Clone with bounded retries and a download animation. The first clone can
# fail on a transient network/DNS error; retrying is safer than asking the
# user to start over.
clone_repo() {
  local dest="$1" attempt=1 status
  local log_file
  log_file="$(mktemp "${TMPDIR:-/tmp}/machina-clone.XXXXXX")" || return 1
  while [ "$attempt" -le 3 ]; do
    if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-dumb}" != "dumb" ] && [ "$INSTALLER_ANIMATE" = "1" ]; then
      git clone --depth 1 --branch "$REPO_REF" "$REPO_URL" "$dest" >"$log_file" 2>&1 &
      local pid=$! tick=0
      while kill -0 "$pid" 2>/dev/null; do
        case $((tick % 4)) in
          0) printf '\r\033[2K  \033[38;2;170;178;255m⣀\033[0m downloading Machina…' ;;
          1) printf '\r\033[2K  \033[38;2;170;178;255m⣤\033[0m downloading Machina…' ;;
          2) printf '\r\033[2K  \033[38;2;170;178;255m⣶\033[0m downloading Machina…' ;;
          *) printf '\r\033[2K  \033[38;2;170;178;255m⣿\033[0m downloading Machina…' ;;
        esac
        tick=$((tick + 1))
        sleep 0.2
      done
      if wait "$pid"; then status=0; else status=$?; fi
      printf '\r\033[2K'
    else
      git clone --depth 1 --branch "$REPO_REF" "$REPO_URL" "$dest" >"$log_file" 2>&1
      status=$?
    fi
    if [ "$status" = "0" ]; then
      rm -f "$log_file"
      log "Repository downloaded"
      return 0
    fi
    warn "git clone failed (attempt $attempt/3); retrying in ${attempt}s…"
    rm -rf "$dest"
    attempt=$((attempt + 1))
    sleep "$attempt"
  done
  cat "$log_file" >&2
  rm -f "$log_file"
  return 1
}

clone_into_app_dir() {
  if [ ! -d "$APP_DIR" ] || [ -z "$(ls -A "$APP_DIR" 2>/dev/null)" ]; then
    clone_repo "$APP_DIR"
    return
  fi
  local tmp entry base
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/machina-clone.XXXXXX")" || return 1
  if ! clone_repo "$tmp/repo"; then
    rm -rf "$tmp"
    return 1
  fi
  log "Target $APP_DIR is pre-populated; merging the clone without overwriting existing files"
  for entry in "$tmp/repo"/* "$tmp/repo"/.[!.]* "$tmp/repo"/..?*; do
    [ -e "$entry" ] || continue
    base="$(basename "$entry")"
    if [ -d "$entry" ] && [ -d "$APP_DIR/$base" ]; then
      cp -R -n "$entry"/. "$APP_DIR/$base"/ || { rm -rf "$tmp"; return 1; }
    elif [ -e "$APP_DIR/$base" ]; then
      warn "Keeping pre-existing $APP_DIR/$base (clone did not overwrite it)"
    else
      mv "$entry" "$APP_DIR/" || { rm -rf "$tmp"; return 1; }
    fi
  done
  rm -rf "$tmp"
}


# sync_checkout_to_ref <app_dir> — move a detached installer checkout (or an
# explicitly requested ref) to REPO_REF without discarding local work. A
# tag-pinned shallow clone has no origin/main and `git pull` is a no-op, so a
# reinstall must fetch and check out the requested tag explicitly.
sync_checkout_to_ref() {
  local app="$1" ref="${REPO_REF:-}" head target target_sha
  [ -n "$ref" ] || return 0
  git -C "$app" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 1
  if [ -n "$(git -C "$app" status --porcelain 2>/dev/null)" ]; then
    warn "Checkout has local changes; not switching to $ref."
    return 1
  fi
  head="$(git -C "$app" rev-parse HEAD 2>/dev/null || true)"
  detached=1
  if git -C "$app" rev-parse --verify --quiet "refs/tags/$ref" >/dev/null 2>&1; then
    target="refs/tags/$ref"
  elif git -C "$app" fetch --depth 1 --quiet origin "+refs/tags/$ref:refs/tags/$ref" 2>/dev/null; then
    target="refs/tags/$ref"
  elif git -C "$app" fetch --depth 1 --quiet origin "+refs/heads/$ref:refs/remotes/origin/$ref" 2>/dev/null; then
    target="refs/remotes/origin/$ref"
    detached=0
  else
    warn "Could not fetch ref $ref from origin."
    return 1
  fi
  target_sha="$(git -C "$app" rev-parse "$target" 2>/dev/null || true)"
  [ -n "$target_sha" ] || return 1
  if [ "$head" != "$target_sha" ]; then
    if [ "$detached" = "1" ]; then
      git -C "$app" checkout --detach --quiet "$target" || return 1
    else
      # Keep branch installs on a real local branch so launch-time
      # auto-update can fast-forward instead of pulling a detached HEAD.
      git -C "$app" checkout -B "$ref" --quiet "$target" || return 1
    fi
    log "Checkout moved to $ref (${target_sha:0:12})"
  elif [ "$detached" = "0" ] && [ "$(git -C "$app" symbolic-ref --quiet --short HEAD 2>/dev/null || true)" != "$ref" ]; then
    git -C "$app" checkout -B "$ref" --quiet "$target" || return 1
    log "Checkout attached to $ref (${target_sha:0:12})"
  fi
  return 0
}

# update_checkout <app_dir> — refresh an existing checkout. Branch checkouts
# keep the historical pull behavior; detached tag installs and an explicit
# MACHINA_INSTALL_REF move to the requested release.
update_checkout() {
  local app="$1" branch
  PREVIOUS_HEAD="$(git -C "$app" rev-parse HEAD 2>/dev/null || true)"
  branch="$(git -C "$app" symbolic-ref --quiet --short HEAD 2>/dev/null || true)"
  if [ -n "$branch" ] && [ -z "${MACHINA_INSTALL_REF:-}" ]; then
    if git -C "$app" pull --ff-only --quiet 2>/dev/null; then
      log "Checkout updated to latest"
    else
      warn "Could not git pull (offline or diverged); using local checkout as-is"
    fi
    return 0
  fi
  if sync_checkout_to_ref "$app"; then
    return 0
  fi
  warn "Could not switch the checkout to $REPO_REF; using local checkout as-is"
}

pick_python() {
  local c fallback=""
  # Prefer a version whose venv/ensurepip support is actually installed.
  for c in python3.13 python3.12 python3.11 python3.14 python3 python; do
    command -v "$c" >/dev/null 2>&1 || continue
    if [ "$("$c" -c 'import sys; print(1 if sys.version_info >= (3, 11) else 0)' 2>/dev/null || echo 0)" != "1" ]; then
      continue
    fi
    if [ -z "$fallback" ]; then fallback="$c"; fi
    if "$c" -c 'import ensurepip' >/dev/null 2>&1; then
      PYTHON_BIN="$c"
      return 0
    fi
  done
  if [ -n "$fallback" ]; then
    PYTHON_BIN="$fallback"
    return 0
  fi
  return 1
}

rand_hex() { "$PYTHON_BIN" -c 'import secrets; print(secrets.token_hex(32))'; }
# Base64 of exactly 32 random bytes — the MCP OAuth master-key format.
rand_b64() { "$PYTHON_BIN" -c 'import base64, secrets; print(base64.b64encode(secrets.token_bytes(32)).decode("ascii"))'; }

# --- OS detection ------------------------------------------------------------
# OS_FAMILY: macos | windows | linux | other. Drives shell-rc selection
# (~/.zshrc vs ~/.bash_profile vs ~/.bashrc), the Windows PowerShell Path
# registration, and how Postgres gets auto-provisioned.
detect_os() {
  local kernel
  kernel="$(uname -s 2>/dev/null || echo unknown)"
  case "$kernel" in
    Darwin*) printf '%s' "macos" ;;
    MINGW* | MSYS* | CYGWIN*) printf '%s' "windows" ;;
    Linux*) printf '%s' "linux" ;;
    *) printf '%s' "other" ;;
  esac
}
OS_FAMILY="$(detect_os)"
if [ "$OS_FAMILY" = "linux" ] && { [ -n "${WSL_DISTRO_NAME:-}" ] || grep -qiE 'microsoft|wsl' /proc/version 2>/dev/null; }; then
  OS_FAMILY="wsl"
fi
show_banner
stage "Prepare the runtime"
log "Detected OS: $OS_FAMILY"
if [ "$OS_FAMILY" = "windows" ]; then
  log "Windows detected (Git Bash/MSYS). PowerShell users: run this installer from Git Bash or WSL."
fi

# --- Locate or clone the checkout -------------------------------------------
# F-04: an explicit --dir / MACHINA_INSTALL_DIR always wins. The current
# checkout is only the DEFAULT when no directory was requested.
if [ -z "$INSTALL_DIR" ] && is_repo_dir "$(pwd)"; then
  APP_DIR="$(pwd)"
  log "Using current checkout: $APP_DIR"
  # A re-run must pick up the requested release, including the detached
  # tag clone the installer creates.
  update_checkout "$APP_DIR"
else
  if [ -z "$INSTALL_DIR" ]; then INSTALL_DIR="./machina"; fi
  APP_DIR="$INSTALL_DIR"
  if [ -d "$APP_DIR" ] && is_repo_dir "$APP_DIR"; then
    log "Using existing checkout: $APP_DIR"
    # Re-runs must pick up the requested release. Best-effort — offline or
    # dirty checkouts keep working with what's on disk.
    update_checkout "$APP_DIR"
  else
    command -v git >/dev/null 2>&1 || die "git is required: https://git-scm.com/downloads"
    log "Cloning $REPO_URL -> $APP_DIR"
    clone_into_app_dir || die "git clone failed: $REPO_URL -> $APP_DIR (see error above)"
  fi
fi
START_DIR="$PWD"
# Make APP_DIR absolute BEFORE cd-ing into it: INSTALL_LIB below is built from
# $APP_DIR and is checked after the cd, so a relative APP_DIR (e.g. ./machina)
# would resolve to <checkout>/<checkout>/tools/... and falsely report "Missing".
case "$APP_DIR" in
  /*) : ;;
  *) APP_DIR="$PWD/${APP_DIR#./}" ;;
esac
cd "$APP_DIR" || die "Cannot cd to $APP_DIR"

# Testable installer primitives (function definitions only; sourcing has no
# side effects, so tests load this file directly). Needs APP_DIR first.
INSTALL_LIB="$APP_DIR/tools/install-helpers.sh"
[ -f "$INSTALL_LIB" ] || die "Missing $INSTALL_LIB (update the checkout)"
# shellcheck disable=SC1091
. "$INSTALL_LIB"

# The env-file target is resolved ONCE here: an absolute MACHINA_ENV_FILE wins
# as-is, a relative one anchors to the startup directory (a later directory
# can no longer redirect it), and unset means the checkout .env.
ENV_FILE="$(resolve_env_file "$START_DIR")"
# --- env-file parent guard ---------------------------------------------------
# MACHINA_ENV_FILE pointing into a missing or read-only directory used to abort
# below with a bare bash redirection error (`: > $ENV_FILE` / `cp .env.example`)
# and no explanation. Fail with installer guidance instead; the code between the
# markers is exercised verbatim by the guarded probe in the R4-095 proof doc.
ENV_PARENT="$(dirname "$ENV_FILE")"
if [ ! -d "$ENV_PARENT" ]; then
  die "MACHINA_ENV_FILE=$ENV_FILE cannot be used: directory $ENV_PARENT does not exist (create it, or point MACHINA_ENV_FILE at an existing directory)"
fi
if [ ! -w "$ENV_PARENT" ]; then
  die "MACHINA_ENV_FILE=$ENV_FILE cannot be written: directory $ENV_PARENT is not writable"
fi
# --- end env-file parent guard -----------------------------------------------
# Export the resolved absolute target: `machina init`/`doctor` below run as
# child processes from APP_DIR, where a relative MACHINA_ENV_FILE would
# otherwise resolve against the wrong directory (the startup dir differs).
export MACHINA_ENV_FILE="$ENV_FILE"
log "Using env file: $ENV_FILE"

# --- Prereqs -----------------------------------------------------------------
pick_python || die "Python 3.11+ is required: https://www.python.org/downloads/ (found: $(python3 --version 2>&1 || python --version 2>&1 || echo none))"
log "Python: $("$PYTHON_BIN" --version 2>&1)"

if [ "$DO_UI" = "1" ]; then
  if ! command -v node >/dev/null 2>&1; then
    warn "Node.js not found; UI will not work. Install 22.19+ from https://nodejs.org/ or re-run with --no-ui."
    DO_UI=0
  elif [ "$(node -e 'const p=process.versions.node.split(".").map(Number); console.log((p[0]>22||(p[0]===22&&p[1]>=19))?1:0)' 2>/dev/null || echo 0)" != "1" ]; then
    # F-08: ui/package.json engines and the launcher enforce 22.19+, so an
    # `npm ci` on an older Node can abort the whole install before .env, init,
    # or the PATH shim exist. Degrade the UI instead of hard-failing the backend.
    warn "Node $(node --version) found; 22.19+ is required for the TUI. Skipping UI dependencies (backend install continues; re-run with Node 22.19+ to build the UI)."
    DO_UI=0
  fi
  if [ "$DO_UI" = "1" ] && ! command -v npm >/dev/null 2>&1; then
    warn "npm not found; skipping UI dependencies (re-run without --no-ui once npm exists)."
    DO_UI=0
  fi
fi

# OpenCLI is optional (the private browser handles the public web), but the
# installer should not leave a known dependency as a manual follow-up. Install
# the CLI when npm is available; the Browser Bridge extension remains an
# explicit operator choice because it attaches their signed-in Chrome.
if [ "${MACHINA_NO_OPENCLI:-0}" != "1" ] \
  && command -v npm >/dev/null 2>&1 \
  && ! command -v opencli >/dev/null 2>&1; then
  if run_animated "Installing optional OpenCLI" npm install -g @jackwener/opencli; then
    log "OpenCLI installed (signed-in Chrome remains opt-in)"
  else
    warn "OpenCLI install failed; Machina's private browser still works without it."
  fi
fi

# --- Python venv ---------------------------------------------------------------
# Never trust an existing .venv blindly: a stale/broken one (no interpreter
# inside) is the most common install failure. Verify, rebuild if needed, and
# always invoke the venv binaries by explicit path so a broken `activate`
# script (common on Git Bash/Windows) cannot break the install.
venv_python() {
  # Print the venv interpreter path, if present and executable.
  if [ -x ".venv/bin/python" ]; then
    printf '%s' ".venv/bin/python"
  elif [ -x ".venv/Scripts/python.exe" ]; then
    printf '%s' ".venv/Scripts/python.exe"
  else
    return 1
  fi
}

venv_healthy() {
  local py
  py="$(venv_python 2>/dev/null)" || return 1
  [ "$("$py" -c 'import sys; print(1 if sys.version_info >= (3, 11) else 0)' 2>/dev/null || echo 0)" = "1" ]
}

if venv_healthy; then
  log "Reusing healthy virtualenv (.venv)"
else
  if [ -d ".venv" ]; then
    warn "Existing .venv has no working python; rebuilding it"
    deactivate 2>/dev/null || true
  else
    log "Creating virtualenv (.venv) with $PYTHON_BIN"
  fi
  rm -rf .venv
  # F-32: guard the venv command itself; under `set -e` an unguarded failure
  # exits before the diagnostic below (Debian/Ubuntu without python3-venv).
  if ! "$PYTHON_BIN" -m venv .venv || ! venv_healthy; then
    rm -rf .venv
    # Debian/Ubuntu often ships Python without ensurepip even though the
    # ``venv`` module exists. A --without-pip venv is still usable; bootstrap
    # pip from the official signed/bootstrap endpoint instead of failing.
    if "$PYTHON_BIN" -m venv --without-pip .venv && venv_healthy; then
      log "Bootstrapping pip (python3-venv/ensurepip is missing)"
      bootstrap_pip="$(mktemp "${TMPDIR:-/tmp}/get-pip.XXXXXX.py")"
      if command -v curl >/dev/null 2>&1 && curl -fsSL https://bootstrap.pypa.io/get-pip.py -o "$bootstrap_pip"; then
        if ! "$(venv_python)" "$bootstrap_pip"; then
          rm -f "$bootstrap_pip"
          die "pip bootstrap failed. Install python3-venv with: sudo apt-get install python3-venv"
        fi
        rm -f "$bootstrap_pip"
      elif command -v wget >/dev/null 2>&1 && wget -qO "$bootstrap_pip" https://bootstrap.pypa.io/get-pip.py; then
        if ! "$(venv_python)" "$bootstrap_pip"; then
          rm -f "$bootstrap_pip"
          die "pip bootstrap failed. Install python3-venv with: sudo apt-get install python3-venv"
        fi
        rm -f "$bootstrap_pip"
      else
        rm -f "$bootstrap_pip"
        die "Could not download pip bootstrap. Install python3-venv (or python3.XX-venv for this Python) and re-run."
      fi
    else
      if [ "$OS_FAMILY" = "wsl" ] || [ "$OS_FAMILY" = "linux" ]; then
        die "Could not build a working .venv. Install the venv package for $PYTHON_BIN (for example: sudo apt-get update && sudo apt-get install -y python3-venv), then re-run. On WSL, also install the matching python3.XX-venv package."
      else
        die "Could not build a working .venv with $PYTHON_BIN. Install Python 3.11+ with venv/ensurepip support and re-run."
      fi
    fi
  fi
  log "Virtualenv ready"
fi
VENV_PY="$(venv_python)"
VENV_BIN="$(dirname "$VENV_PY")"
MACHINA_BIN="$VENV_BIN/machina"

# Best-effort activation (convenience only; everything below uses $VENV_PY/$MACHINA_BIN).
if [ -f ".venv/bin/activate" ]; then
  # shellcheck disable=SC1091
  . ".venv/bin/activate" 2>/dev/null || true
elif [ -f ".venv/Scripts/activate" ]; then
  # shellcheck disable=SC1091
  . ".venv/Scripts/activate" 2>/dev/null || true
fi

run_animated "Upgrading pip" "$VENV_PY" -m pip install --quiet --upgrade pip

PYTHON_EXTRAS="browser"
if [ "$DO_DEV" = "1" ]; then PYTHON_EXTRAS="dev,browser"; fi
PYTHON_PACKAGE="."
if [ -n "$PYTHON_EXTRAS" ]; then PYTHON_PACKAGE=".[$PYTHON_EXTRAS]"; fi
# Prefer the authoritative lock when the checkout has one. Editable source
# installs still see local edits, but dependencies come from the tested
# resolution instead of re-resolving `>=` ranges from PyPI.
INSTALL_LOCKED=0
if [ -f "$APP_DIR/uv.lock" ]; then
  if command -v uv >/dev/null 2>&1; then
    UV_CMD=(uv)
  else
    "$VENV_PY" -m pip install --quiet "uv==0.11.7" >/dev/null 2>&1 || true
    UV_CMD=("$VENV_PY" -m uv)
  fi
  if "${UV_CMD[@]}" --version >/dev/null 2>&1; then
    REQ_FILE="$(mktemp "${TMPDIR:-/tmp}/machina-requirements.XXXXXX")" || REQ_FILE=""
    if [ -n "$REQ_FILE" ]; then
      UV_ARGS=(export --locked --no-emit-project --extra browser)
      if [ "$DO_DEV" = "1" ]; then UV_ARGS+=(--extra dev); fi
      if ! "${UV_CMD[@]}" "${UV_ARGS[@]}" -o "$REQ_FILE" >/dev/null 2>&1; then
        rm -f "$REQ_FILE"
        die "uv.lock is stale or could not be exported; run 'uv lock' in $APP_DIR before installing."
      fi
      if ! run_animated "Installing Machina dependencies" "$VENV_PY" -m pip install --quiet --require-hashes -r "$REQ_FILE"; then
        rm -f "$REQ_FILE"
        die "Locked dependency verification failed; refusing to fall back to an unverified install."
      fi
      INSTALL_LOCKED=1
      rm -f "$REQ_FILE"
    fi
  else
    warn "uv is unavailable; installing from resolved ranges instead of uv.lock"
  fi
fi
if [ "$INSTALL_LOCKED" = "1" ]; then
  run_animated "Installing Machina" "$VENV_PY" -m pip install --quiet --no-deps -e "$PYTHON_PACKAGE"
else
  run_animated "Installing Machina" "$VENV_PY" -m pip install -e "$PYTHON_PACKAGE"
fi
# Deliberate F-15 exception: an editable checkout install follows the local
# pyproject so source edits take effect. CI and container builds use the
# authoritative `uv.lock` (uv export --locked) instead; do not copy this
# resolver behavior into release automation.
# Re-resolve: the install creates the `machina` entry point (machina / machina.exe).
MACHINA_BIN="$VENV_BIN/machina"
[ -f "$MACHINA_BIN" ] || MACHINA_BIN="$VENV_BIN/machina.exe"
[ -f "$MACHINA_BIN" ] || die "Install succeeded but no 'machina' binary appeared in $VENV_BIN"

# --- Browser + UI deps ---------------------------------------------------------
stage "Build the workbench"
# The private browser is a core web backend, not a UI extra. Provision it even
# with --no-ui so `computer` can browse without an extension.
run_animated "Provisioning and checking the private browser" "$VENV_PY" -m machina.browser_setup
if [ "$DO_UI" = "1" ]; then
  run_animated "Installing UI dependencies" npm ci --ignore-scripts --prefix ui
else
  log "Skipping UI dependencies"
fi

# --- .env: defaults + generated secrets, prompt only when safe -----------------
# AH-007: generated API/provenance keys must not be world-readable. Use a
# restrictive umask for creation and enforce mode 0600 on the file itself.
# Every read/write below targets $ENV_FILE (MACHINA_ENV_FILE-aware); see
# resolve_env_file in tools/install-helpers.sh.
umask 077
# F-07: ANY missing env target (default or MACHINA_ENV_FILE override) is seeded
# from .env.example before gap-filling. A custom path is a location choice,
# not a statement that the file already exists.
if [ ! -f "$ENV_FILE" ]; then
  log "Creating $ENV_FILE from .env.example"
  cp .env.example "$ENV_FILE"
  chmod 600 "$ENV_FILE" 2>/dev/null || warn "could not restrict $ENV_FILE to mode 600; verify its permissions"
else
  log "$ENV_FILE already exists, keeping it (filling gaps only)"
  chmod 600 "$ENV_FILE" 2>/dev/null || warn "could not restrict $ENV_FILE to mode 600; verify its permissions"
fi

# Pin a tag/release install so auto-update compares against a known revision.
# A main install tracks main instead: clear any old pin and allow the launch
# checker to fast-forward. An operator's explicit pin still wins on a tag.
INSTALL_COMMIT="$(git -C "$APP_DIR" rev-parse HEAD 2>/dev/null || true)"
PIN_VALUE="$(env_get MACHINA_UPDATE_PIN "$ENV_FILE" 2>/dev/null || true)"
PIN_MANAGED="$(env_get MACHINA_INSTALL_PIN_MANAGED "$ENV_FILE" 2>/dev/null || true)"
if [ "$REPO_REF" = "main" ]; then
  if env_set MACHINA_UPDATE_PIN "" "$ENV_FILE" 2>/dev/null     && env_set MACHINA_INSTALL_PIN_MANAGED "0" "$ENV_FILE" 2>/dev/null     && env_set MACHINA_UPDATE_ALLOW_UNPINNED "1" "$ENV_FILE" 2>/dev/null; then
    log "Tracking main for auto-update"
  else
    warn "Could not enable main auto-update; run: MACHINA_UPDATE_ALLOW_UNPINNED=1 machina update"
  fi
elif [ -n "$INSTALL_COMMIT" ] && { [ -z "$PIN_VALUE" ] || [ "$PIN_MANAGED" = "1" ] || { [ -n "${PREVIOUS_HEAD:-}" ] && [ "$PIN_VALUE" = "$PREVIOUS_HEAD" ]; }; }; then
  if env_set MACHINA_INSTALL_PIN_MANAGED "1" "$ENV_FILE" 2>/dev/null && env_set MACHINA_UPDATE_PIN "$INSTALL_COMMIT" "$ENV_FILE" 2>/dev/null; then
    log "Pinned auto-update to installed commit ${INSTALL_COMMIT:0:12}"
  else
    warn "Could not write MACHINA_UPDATE_PIN; auto-update will stay disabled until a pin is set."
  fi
fi

# Ensure DATABASE_URL exists.
DB_ENV_VALUE="$(env_get DATABASE_URL "$ENV_FILE")" || die "Cannot read $ENV_FILE"
if [ -z "$DB_ENV_VALUE" ]; then
  env_set DATABASE_URL "$INSTALLER_DEFAULT_DB_URL" "$ENV_FILE" \
    || die "Cannot write $ENV_FILE"
fi

# Replace placeholder secrets with real random values (mirrors `machina setup` autogenerate).
for KEY in MACHINA_API_KEY MACHINA_PROVENANCE_KEY; do
  VAL="$(env_get "$KEY" "$ENV_FILE")" || die "Cannot read $ENV_FILE"
  case "$VAL" in
    ""|"replace-with-a-long-random-key"|"replace-with-a-separate-long-random-key"|"sk-or-..."|"sk-...")
      NEW_VAL="$(rand_hex)"
      env_set "$KEY" "$NEW_VAL" "$ENV_FILE" || die "Cannot write $ENV_FILE"
      log "Generated random $KEY"
      ;;
  esac
done

# F-21: MCP OAuth needs a master key on headless/Docker hosts (no desktop
# keyring), so generate one when absent. Existing operator keys are preserved.
OAUTH_KEY="$(env_get MACHINA_OAUTH_MASTER_KEY "$ENV_FILE")" || die "Cannot read $ENV_FILE"
case "$OAUTH_KEY" in
  ""|"replace-with-a-base64-32-byte-key")
    OAUTH_KEY_NEW="$(rand_b64)"
    env_set MACHINA_OAUTH_MASTER_KEY "$OAUTH_KEY_NEW" "$ENV_FILE" || die "Cannot write $ENV_FILE"
    log "Generated MACHINA_OAUTH_MASTER_KEY (base64, 32 bytes)"
    ;;
esac

# Collect storage, provider and connector choices before provisioning the schema.
WIZARD_SETUP=0
if [ "$ASSUME_YES" = "0" ] && [ "$SKIP_INIT" = "0" ] \
  && ( : < /dev/tty ) 2>/dev/null; then
  WIZARD_SETUP=1
  case "$DOCKER_DB" in
    yes) export MACHINA_DB_BACKEND="docker" ;;
    no) export MACHINA_DB_BACKEND="native" ;;
  esac
  if [ "$DB_AUTO" = "no" ]; then
    export MACHINA_DB_BACKEND="existing"
  fi
  installer_autoconfigure || die "Setup stopped. Re-run the installer to continue."
  DB_CHOICE="$(env_get MACHINA_DB_BACKEND "$ENV_FILE")" || die "Cannot read $ENV_FILE"
  export MACHINA_DB_BACKEND="$DB_CHOICE"
  case "$DB_CHOICE" in
    docker) DOCKER_DB="yes" ;;
    native) DOCKER_DB="no" ;;
    existing) DB_AUTO="no" ;;
  esac
fi

# Prompt for the LLM key only when the wizard will not ask for a provider.
# Reads from /dev/tty so the pipe isn't consumed.
# AH-AUDIT-040b: typed secrets must not echo. prompt_secret_hidden fails
# unless hidden input is fully established — there is no visible-typing
# fallback; a failure skips with secure instructions instead.
if [ "$WIZARD_SETUP" = "0" ] && [ "$ASSUME_YES" = "0" ] && { [ -t 0 ] || [ "$INTERACTIVE" = "1" ]; } && [ -e /dev/tty ]; then
  CUR="$(env_get OPENROUTER_API_KEY "$ENV_FILE")" || die "Cannot read $ENV_FILE"
  case "$CUR" in
    ""|"sk-or-...")
      if ANSWER="$(prompt_secret_hidden 'OPENROUTER_API_KEY (Enter to skip, set later via machina setup): ')"; then
        if [ -n "$ANSWER" ]; then
          env_set OPENROUTER_API_KEY "$ANSWER" "$ENV_FILE" || die "Cannot write $ENV_FILE"
          log "Saved OPENROUTER_API_KEY"
        else
          warn "Skipped OPENROUTER_API_KEY; set it later with: machina setup"
        fi
      else
        warn "Could not establish hidden terminal input; skipping secure prompt."
        warn "Set the key later with: machina setup"
      fi
      ;;
  esac
elif [ "$WIZARD_SETUP" = "0" ] && [ "${MACHINA_PACKAGE_INSTALL:-0}" != "1" ]; then
  CUR="$(env_get OPENROUTER_API_KEY "$ENV_FILE")" || die "Cannot read $ENV_FILE"
  case "$CUR" in
    ""|"sk-or-...")
      warn "No OPENROUTER_API_KEY yet; install continues. Add one later with: machina setup"
      ;;
  esac
fi

# --- DB: try init, auto-start local pgvector via docker on failure -------------
# Provisioning primitives live in tools/install-helpers.sh (sourced above)
# so tests can drive them with mocked commands.

# Both init and doctor can acquire a managed Docker database lease. Apply
# the installer options to those child processes as well as the Bash fallback.
if [ "$SKIP_INIT" = "1" ] || [ "$DB_AUTO" = "no" ] || [ "$DOCKER_DB" = "no" ]; then
  export MACHINA_DB_MANAGE=0
fi

INIT_STATE="failed"
if [ "$SKIP_INIT" = "1" ]; then
  INIT_STATE="skipped"
  log "Skipping machina init (--skip-init)"
else
  stage "Prepare storage"
  # DOCKER_DB_RC contract (INFRA-I1): start_docker_db returns 0 when a
  # container was started/reused safely, 1 when docker is unusable (native
  # provisioning may still help), and 2 when the existing machina-db
  # container conflicts with DATABASE_URL — auto-provisioning must stop
  # there: retrying init for 60 s and then installing a native PostgreSQL
  # cannot repair a custom URL.
  DOCKER_DB_RC=1
  if INIT_OUTPUT="$(try_init 2>&1)"; then
    INIT_STATE="ready"
    log "Schema ready (machina init completed)"
  elif [ "$DB_AUTO" = "no" ]; then
    printf '%s\n' "$INIT_OUTPUT" >&2
    warn "\`machina init\` failed and auto-provisioning is off (--no-auto-db)."
    warn "Start Postgres (pgvector/pgvector:pg16), check DATABASE_URL in .env, then run: machina init"
  else
    if [ "$DOCKER_DB" != "no" ]; then
      DOCKER_DB_RC=0
      start_docker_db || DOCKER_DB_RC=$?
    fi
    if [ "$DOCKER_DB_RC" = "2" ]; then
      printf '%s\n' "$INIT_OUTPUT" >&2
      warn "\`machina init\` failed and the existing machina-db container conflicts with DATABASE_URL."
      warn "Stopping auto-provisioning: a native install cannot repair a custom DATABASE_URL, so no package install is attempted."
    elif [ "$DOCKER_DB_RC" = "0" ]; then
      # A container was started/reused. If init still fails, do not fall back
      # to a host package install: it would fight the running container for
      # port 5432 and could replace the container's credentials.
      if INIT_OUTPUT="$(wait_for_init 2>&1)"; then
        INIT_STATE="ready"
        log "Schema ready (via auto-started docker Postgres)"
      else
        printf '%s\n' "$INIT_OUTPUT" >&2
        warn "\`machina init\` failed after Docker Postgres started."
        warn "One action: inspect machina-db/DATABASE_URL (\"docker inspect machina-db\"), fix them, then run: machina init"
      fi
    elif [ "$DOCKER_DB" = "yes" ]; then
      # F-06: --with-docker-db is a hard constraint. Never install/start a
      # host PostgreSQL when the operator explicitly pinned Docker.
      printf '%s\n' "$INIT_OUTPUT" >&2
      warn "\`machina init\` failed and Docker Postgres was requested (--with-docker-db)."
      warn "One action: start Docker (or fix machina-db/DATABASE_URL), then re-run: machina init"
    elif start_native_db && INIT_OUTPUT="$(wait_for_init 2>&1)"; then
      INIT_STATE="ready"
      log "Schema ready (via native PostgreSQL provisioned by Setup)"
    else
      # start_native_db prints its own one-action failure reason. Do not add
      # a second prescription here; keep the remaining decision singular.
      printf '%s\n' "$INIT_OUTPUT" >&2
      warn "\`machina init\` failed and native PostgreSQL provisioning did not complete."
      warn "See the native-db error above for the single next action."
    fi
  fi
fi

# --- Auto-setup: apply non-interactive defaults -------------------------------
# Setup runs only after the schema is ready. It must preserve every existing
# .env value (verified by tests) and never re-run init; the real schema health
# check below stays `machina init` + `machina doctor`.
SETUP_STATE="not-run"
if [ "$INIT_STATE" = "ready" ]; then
  if [ "$WIZARD_SETUP" = "1" ] || installer_autoconfigure; then
    SETUP_STATE="ready"
  else
    SETUP_STATE="failed"
  fi
elif [ "$INIT_STATE" = "skipped" ]; then
  SETUP_STATE="skipped"
else
  SETUP_STATE="failed"
fi

if [ "$SKIP_INIT" = "1" ]; then
  log "Skipping doctor until guided Setup provisions the database"
else
  log "Checking setup (machina doctor; DB/key warnings are OK, see hints above)"
  "$MACHINA_BIN" doctor || true
fi

# The install is not complete until the database schema exists and setup has
# finished. A reported success must have passed both health checks.
if [ "$INIT_STATE" = "failed" ] || [ "$SETUP_STATE" = "failed" ]; then
  printf '\n' >&2
  if [ "$INIT_STATE" = "failed" ]; then
    warn "Machina files are installed, but the database schema was NOT created."
  else
    warn "Machina files are installed, but non-interactive setup did not finish."
  fi
  installer_next_steps failed "$(pwd)/README.md"
  exit 1
fi

# --- PATH persistence ----------------------------------------------------------
# A piped `curl | bash` runs in a subshell, so `export PATH=...` would die with
# it. Instead we persist ~/.local/bin into the shell rc file (idempotent) and,
# on Windows, register the venv Scripts dir in the user Path via PowerShell so
# `machina` also works in PowerShell/cmd — all without prompting.
# --- Path quoting for generated code -------------------------------------------
# R5-9: the shim, the shell-rc line, and the Windows Path command interpolate
# absolute paths into executable code. A valid install path containing `$`,
# backticks, quotes, or backslashes was reinterpreted (or executed) when that
# code ran. Escape paths for the exact quoting layer they land in:
#   sh_dquote_escape: `\, ", $, ` escaped for a double-quoted POSIX shell word.
#   fish_quote: single-quote a word for fish (escape `\` and `'`).
#   ps_squote_escape: `'` doubled for a single-quoted PowerShell string
#     (where `$`, `"`, and `` ` `` are already literal).
# Plain paths pass through every helper unchanged, so normal installs are
# byte-identical to before.
sh_dquote_escape() {
  printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/\$/\\$/g' -e 's/`/\\`/g'
}
fish_quote() {
  # Safe paths stay bare (byte-identical to before, so the rc idempotency
  # check keeps matching across upgrades); anything else is single-quoted.
  # Escape first, wrap second (the wrapping quotes stay bare).
  case "$1" in
    *[[:space:]]*|*\'*|*\"*|*\`*|*\$*|*\\*|*\**|*\?*|*\#*|*\(*|*\)*|*\{*|*\}*|*\[*|*\]*|*\;*|*\|*|*\&*|*\<*|*\>*) ;;
    *) printf '%s' "$1"; return 0 ;;
  esac
  local escaped
  escaped="$(printf '%s' "$1" | sed -e 's/\\/\\\\/g')"
  escaped="$(printf '%s' "$escaped" | sed "s/'/\\\\'/g")"
  printf "'%s'" "$escaped"
}
ps_squote_escape() {
  printf '%s' "$1" | sed "s/'/''/g"
}

shell_rc_file() {
  case "${SHELL:-}" in
    *fish*) printf '%s' "$HOME/.config/fish/config.fish" ;;
    *zsh*) printf '%s' "$HOME/.zshrc" ;;
    *bash*)
      if [ "$OS_FAMILY" = "macos" ]; then printf '%s' "$HOME/.bash_profile"
      else printf '%s' "$HOME/.bashrc"; fi
      ;;
    *)
      if [ "$OS_FAMILY" = "macos" ]; then printf '%s' "$HOME/.zshrc"
      else printf '%s' "$HOME/.profile"; fi
      ;;
  esac
}

PATH_STATE="unknown" # on-path | added:<rc> | already:<rc> | hint-only | shim-failed
PATH_RC=""
ensure_path_in_rc() {
  local dir="$1" rc line
  if [ "$SHELL_RC" = "no" ]; then
    warn "Add to PATH once (then restart your shell):"
    warn "  zsh (macOS default): echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.zshrc && source ~/.zshrc"
    warn "  bash:                echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.bashrc && source ~/.bashrc"
    warn "  current shell only:  export PATH=\"\$HOME/.local/bin:\$PATH\""
    PATH_STATE="hint-only"
    return 0
  fi
  case "${SHELL:-}" in
    *fish*) line="set -gx PATH $(fish_quote "$dir") \$PATH" ;;
    *) line="export PATH=\"$(sh_dquote_escape "$dir"):\$PATH\"" ;;
  esac
  rc="$(shell_rc_file)"
  PATH_RC="$rc"
  mkdir -p "$(dirname "$rc")" 2>/dev/null || true
  touch "$rc" 2>/dev/null || {
    warn "Cannot write $rc; add this line yourself: $line"
    PATH_STATE="hint-only"
    return 0
  }
  if grep -Fqx "$line" "$rc" 2>/dev/null; then
    log "$dir already on PATH in $rc"
    PATH_STATE="already:$rc"
  else
    printf '\n# Machina installer: `machina` on PATH\n%s\n' "$line" >> "$rc"
    log "Added $dir to PATH in $rc — restart your shell (or: source $rc)"
    PATH_STATE="added:$rc"
  fi
}

register_windows_path() {
  # On Windows, also register the venv Scripts dir in the *user* Path so `machina`
  # resolves in PowerShell/cmd, not just Git Bash. Idempotent, best-effort.
  [ "$OS_FAMILY" = "windows" ] || return 0
  command -v powershell.exe >/dev/null 2>&1 || return 0
  command -v cygpath >/dev/null 2>&1 || return 0
  local windir windir_ps
  windir="$(cygpath -w "$(pwd)/$VENV_BIN" 2>/dev/null || true)"
  [ -n "$windir" ] || return 0
  # R5-9: the path lands inside single-quoted PowerShell strings, where a
  # raw `'` (e.g. an O'Connor profile dir) would terminate the string. Double
  # it; every other character is already literal in PS single quotes, and the
  # bash "$..." expansion inserts the value literally, so plain paths are
  # unchanged.
  windir_ps="$(ps_squote_escape "$windir")"
  if powershell.exe -NoProfile -NonInteractive -Command \
    "[Environment]::SetEnvironmentVariable('Path', (([Environment]::GetEnvironmentVariable('Path','User') -split ';' | Where-Object { \$_ -ne '$windir_ps' }) + '$windir_ps') -join ';', 'User')" \
    >/dev/null 2>&1; then
    log "Registered $windir in Windows user Path (new PowerShell windows will see \`machina\`)"
  else
    warn "Could not update Windows user Path; in PowerShell run:"
    warn "  [Environment]::SetEnvironmentVariable('Path', [Environment]::GetEnvironmentVariable('Path','User') + ';$windir_ps', 'User')"
  fi
}

# --- PATH shim so `machina` just works ------------------------------------------------
# Absolute path: APP_DIR may be relative (e.g. ./machina), which would
# bake a broken relative exec into the shim.
VENV_MACHINA="$(pwd)/$MACHINA_BIN"
SHIM_DIR="$HOME/.local/bin"

# F-05: `command -v machina` on Git Bash/MSYS may print the Scripts path
# without the `.exe` suffix that VENV_MACHINA carries, and a previous install
# can leave our own shim pointing at a moved/deleted checkout. Normalize both
# sides (`.exe`, Windows drive form, case) and treat "$SHIM_DIR/machina" as
# ours to replace — it is never a foreign launcher worth preserving.
normalize_bin_path() {
  local p="$1"
  p="${p%.exe}"
  case "$OS_FAMILY" in
    windows)
      if command -v cygpath >/dev/null 2>&1; then
        p="$(cygpath -u "$p" 2>/dev/null || printf '%s' "$p")"
      fi
      p="$(printf '%s' "$p" | tr '[:upper:]' '[:lower:]')"
      ;;
  esac
  printf '%s' "$p"
}

if [ -f "$VENV_MACHINA" ]; then
  # NOTE: don't trust `command -v machina` alone here — during install the venv is
  # activated, so `machina` resolves even when no other shell can see it. Only skip
  # the shim when `machina` resolves to a different, foreign launcher.
  existing_machina="$(command -v machina 2>/dev/null || true)"
  if [ -n "$existing_machina" ] \
    && [ "$(normalize_bin_path "$existing_machina")" != "$(normalize_bin_path "$VENV_MACHINA")" ] \
    && [ "$existing_machina" != "$SHIM_DIR/machina" ]; then
    log "\`machina\` already on PATH: $existing_machina (leaving it)"
  elif mkdir -p "$SHIM_DIR" 2>/dev/null; then
    if [ "$existing_machina" = "$SHIM_DIR/machina" ]; then
      log "Replacing stale \`machina\` shim at $SHIM_DIR/machina"
    fi
    # R5-9: escape the baked-in path for the double-quoted sh word it lands
    # in — a raw `$`, backtick, `"`, or `\` would be reinterpreted (or
    # executed) every time the shim runs. Plain paths are unchanged.
    SHIM_TARGET="$(sh_dquote_escape "$VENV_MACHINA")"
    cat > "$SHIM_DIR/machina" <<EOF2
#!/usr/bin/env sh
exec "$SHIM_TARGET" "\$@"
EOF2
    chmod +x "$SHIM_DIR/machina"
    log "Installed \`machina\` shim to $SHIM_DIR/machina"
    case ":$PATH:" in
      *":$SHIM_DIR:"*)
        log "$SHIM_DIR already on PATH in this shell"
        PATH_STATE="on-path"
        ;;
      *) ensure_path_in_rc "$SHIM_DIR" ;;
    esac
  else
    warn "Could not write $SHIM_DIR/machina; activate the venv instead: source .venv/bin/activate"
    PATH_STATE="shim-failed"
  fi
else
  PATH_STATE="shim-failed"
fi
register_windows_path

# The final success block prints the PATH fix only when this shell truly
# cannot resolve `machina`; TTY launches use the absolute venv binary.
case ":$PATH:" in
  *":$SHIM_DIR:"*) PATH_NOW=1 ;;
  *) PATH_NOW=0 ;;
esac

# --- Interop: register Machina's MCP server with detected harnesses -----------
# Runs after the shim step (so the `machina` CLI exists) and is failure-tolerant
# like the init step: an interop problem must never fail the install. `none`
# skips entirely; `all` registers every detected harness; `auto` prompts only
# on an interactive TTY and otherwise just prints the detection summary plus
# the exact enable-later commands (`--yes`/piped runs never prompt).
INTEROP_PROMPT="prompt"
# F-03: a piped `curl | bash --interactive` has no TTY on stdin but can still
# prompt through /dev/tty. Only suppress prompting when the user asked for
# non-interactive mode or no terminal exists at all.
if [ "$ASSUME_YES" = "1" ] || { [ ! -t 0 ] && [ "$INTERACTIVE" != "1" ]; }; then
  INTEROP_PROMPT="no-prompt"
elif [ ! -e /dev/tty ]; then
  INTEROP_PROMPT="no-prompt"
fi
installer_interop_setup "$INTEROP_MODE" "$INTEROP_PROMPT"

# --- Finish: launch once, or print one command --------------------------------
# Skipped init stays incomplete: one actionable line, no automatic launch.
[ "${MACHINA_PACKAGE_INSTALL:-0}" != "1" ] || exit 0
if [ "$INIT_STATE" != "ready" ] || [ "$SETUP_STATE" != "ready" ]; then
  installer_path_note "$PATH_NOW" "$SHIM_DIR"
  installer_next_steps "$INIT_STATE" "$(pwd)/README.md"
  exit 0
fi

STDIN_TTY=0
[ -t 0 ] && STDIN_TTY=1
STDOUT_TTY=0
[ -t 1 ] && STDOUT_TTY=1
DEV_TTY=0
if [ -r /dev/tty ] && [ -w /dev/tty ]; then
  DEV_TTY=1
fi
installer_finish_ready \
  "$ASSUME_YES" "$SKIP_INIT" "$STDIN_TTY" "$STDOUT_TTY" "$DEV_TTY" \
  "$PATH_NOW" "$SHIM_DIR" "$VENV_MACHINA"
