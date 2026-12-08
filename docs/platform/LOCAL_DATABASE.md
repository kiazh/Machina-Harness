# Local PostgreSQL without Docker

Machina has one store: PostgreSQL with the `vector` (pgvector) and `pg_trgm`
extensions. There is no SQLite fallback and no second data model. This page
describes how **Setup** provisions PostgreSQL on hosts where Docker is not
available, what is automated, and which cases still need a human decision.

## Install order

`install.sh` runs `machina init` first, then falls back in this order:

1. **Reuse** the PostgreSQL referenced by `DATABASE_URL` when it is already
   reachable. Setup only ensures the `machina` database and the two required
   extensions; it never reinstalls or stops that server.
2. **Docker** (`pgvector/pgvector:pg16`, loopback only). This remains the
   preferred fresh-install path when Docker is usable.
3. **Native PostgreSQL** through the shared planner in
   `machina/db/native_provision.py`:
   - macOS + Homebrew,
   - Debian/Ubuntu + `apt-get`,
   - Fedora/RHEL + `dnf`,
   - Arch + `pacman`.
4. If none of the above can finish, the installer stops with **one actionable
   Setup action** and exits non-zero. Files can be installed, but the install
   is not reported as successful until the schema health check passes.

After the schema is ready, the installer applies
`machina setup --non-interactive --skip-init`, runs `machina doctor`, and
launches the terminal UI when a terminal is available. With no terminal it
prints exactly one start command: `machina`.

`--with-docker-db` pins the DB step to Docker and disables the native fallback.
`--no-docker-db` skips Docker but still allows native provisioning.
`--no-auto-db` disables both and expects an operator-managed server.

## What is automated

| Host | Package source | Installed/started | Cluster init | Admin path |
|---|---|---|---|---|
| macOS (Homebrew present) | Homebrew | `postgresql@16`, `pgvector`; `brew services start postgresql@16` | Homebrew post-install | Current OS user over `127.0.0.1` |
| Debian / Ubuntu | `apt-get` | `postgresql`, `postgresql-contrib`, `postgresql-<major>-pgvector`; `systemctl start postgresql` (or `service`) | Debian package post-install | `postgres` OS user via local peer auth (`sudo`/`runuser`) |
| Fedora / RHEL | `dnf` | `postgresql-server`, `postgresql-contrib`, `pgvector`; `systemctl start postgresql` | `postgresql-setup --initdb` when needed | `postgres` OS user via local peer auth |
| Arch | `pacman` | `postgresql`, `pgvector`; `systemctl start postgresql` | `initdb` as the `postgres` user when the data directory is missing | `postgres` OS user via local peer auth |

After the server is ready, the helper:

1. Creates the `machina` database if it is missing.
2. Creates a dedicated login role with a generated password. If a role named
   `machina` already exists, its password is **never reset**; Setup uses a
   fresh `machina_<8 hex>` role instead and leaves the old role untouched.
3. Runs the existing `machina.db.provision.ensure_database` helper to create
   the database and enable `vector` and `pg_trgm`.
4. Verifies that both extensions are present in the target database.
5. Writes `DATABASE_URL` to `.env` atomically at mode `0600` (comments and
   unrelated keys are preserved). A native-path install also records
   `MACHINA_DB_MANAGE=0`, so later launches do not let the Docker lifecycle
   try to take over the native server.
6. Runs `machina init` as the real schema health check. Setup reports success
   only after that check passes.

Native provisioning uses the host's existing defaults. Setup does not change
`listen_addresses`; a fresh package install normally listens on loopback only.

## Existing and custom databases

`DATABASE_URL` is classified before any package command runs:

- **Installer default** (unset, the placeholder, or loopback `machina` with
  default `postgres` credentials): Setup may install, start, and bootstrap.
- **Loopback `machina` with other credentials**: Setup may start the existing
  service and reuse it, but never installs packages, resets the role, or
  rewrites `DATABASE_URL`. If it still cannot connect, Setup stops.
- **Anything else** (remote host, another database, another port, SQLite):
  Setup never installs packages, starts/stops a service, or rewrites the URL.
  If that server is reachable, Setup only ensures the `machina` database and
  extensions for the configured URL. If it is unreachable, Setup stops.

This preserves the existing audit rule that an automatic repair must not
reset credentials or overwrite an operator's database URL.

## Supported and unsupported cases

Automated when the host provides the expected package manager and privileges:

- macOS with Homebrew.
- Debian/Ubuntu with `apt-get` (and a `postgresql-<major>-pgvector` package in
  the configured repositories).
- Fedora (and RHEL-family hosts whose repositories include `pgvector`) with
  `dnf`.
- Arch with `pacman`.

Remaining manual cases (Setup fails closed with one action):

- **Windows / Git Bash / MSYS**: `install.ps1` provisions Docker Desktop; the
  native Windows PostgreSQL path is not automated. Use Docker Desktop or set
  `DATABASE_URL` to an existing PostgreSQL.
- **macOS without Homebrew**: install Homebrew or Docker, then re-run Setup.
- **Linux without `apt-get`, `dnf`, or `pacman`** (for example Alpine or
  NixOS): install Docker or provide an existing PostgreSQL.
- **No `sudo` and not running as root** on Linux: Setup cannot create the
  role/database through the `postgres` OS user.
- **No systemd/service manager** (including some WSL setups): the service
  start can fail; Docker is the supported path there.
- **Distributions without a pgvector package**: Setup does not compile
  pgvector on Linux. Install Docker or add a repository providing the
  matching `postgresql-<major>-pgvector` package.
- **Another PostgreSQL already listening on 127.0.0.1:5432** while
  `DATABASE_URL` cannot connect: Setup refuses to install a second cluster and
  asks for that server's credentials instead.
- **Unreachable custom/remote `DATABASE_URL`**: start that server or switch to
  Docker. Setup never replaces a custom URL.

## Health check and recovery

`machina init` creates the schema and verifies connectivity. `install.sh`
also runs `machina doctor` and exits `1` when the schema is not ready. A failed
install is safe to re-run: provisioning is idempotent, existing data is kept,
and Docker state is not deleted.

Useful checks:

```sh
machina doctor
python -m machina.db.native_provision plan --json   # read-only detection/plan
```

`plan` never installs anything. It reports the detected host, package manager,
whether PostgreSQL/pgvector are present, the exact commands `ensure` would run,
and whether the configured target is reusable or must not be touched.

The live macOS acceptance run, its output, and the remaining fresh-Linux gaps
are recorded in [NATIVE_PG_ACCEPTANCE.md](NATIVE_PG_ACCEPTANCE.md).
