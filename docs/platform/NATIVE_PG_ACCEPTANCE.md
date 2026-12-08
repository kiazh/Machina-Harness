# Native PostgreSQL acceptance (macOS, live)

This page records the live acceptance run for the native PostgreSQL fallback on
macOS. The check uses a disposable Homebrew PostgreSQL 16 cluster on
`127.0.0.1:55433`, exercises `machina.db.native_provision`, and removes the
cluster even when a check fails. It never connects to port 5432, an existing
`machina` database, or runs a package install/service command. Read-only
detection (`brew --prefix`, `postgres --version`) is allowed.

The Linux install paths (apt/dnf/pacman/systemd) still need a fresh-host run;
see [What still needs a Linux host](#what-still-needs-a-linux-host).

## Prerequisites

- macOS with Homebrew.
- `brew install postgresql@16 pgvector` already done.
- A working project virtualenv with `asyncpg`, `pytest`, and the repo helpers.
- `127.0.0.1:55433` free.

## Commands

```sh
cd /Users/shadow/machina/.worktrees/native-pg-live
P=/Users/shadow/machina/.worktrees/split-maki/.venv/bin/python

# Full live acceptance (scratch cluster, provisioning, plan, teardown)
PYTHONPATH=. "$P" tools/verify_native_pg.py

# Opt-in pytest wrapper
MACHINA_LIVE_PG_ACCEPTANCE=1 PYTHONPATH=. "$P" -m pytest tests/test_native_pg_acceptance.py -q

# Read-only detection/plan on the host (safe; never installs or starts)
PYTHONPATH=. "$P" -m machina.db.native_provision plan --json
```

Without `MACHINA_LIVE_PG_ACCEPTANCE=1`, the pytest file skips the live test and
only runs the parsing/plan checks (no server is started).

## Actual output

Run on macOS 26.5.1 (arm64), Python 3.12.13, Homebrew PostgreSQL 16.15,
pgvector 0.8.7. The temporary directory name changes on every run.

```text
$ PYTHONPATH=. "$P" tools/verify_native_pg.py
[native-pg-acceptance] host=macOS-26.5.1-arm64-arm-64bit python=3.12.13
[ok] PostgreSQL binaries: /opt/homebrew/opt/postgresql@16/bin
[ok] pgvector control file: /opt/homebrew/opt/postgresql@16/share/postgresql@16/extension/vector.control
[ok] scratch server build: initdb (PostgreSQL) 16.15 (Homebrew)
[ok] scratch cluster initialized: /var/folders/.../machina-pg-m_xrxev9/data (trust auth, 127.0.0.1:55433)
[ok] scratch server ready: PostgreSQL 16.15 (Homebrew) on 127.0.0.1:55433
[ok] scratch DSN classified custom (Setup may reuse it, never reinstall)
[native-db] Reusing reachable PostgreSQL at 127.0.0.1:55433/postgres
[native-db] PostgreSQL ready at 127.0.0.1:55433/postgres
[ok] no-path DSN provisioned its effective database (postgres), not an unused machina
[native-db] Reusing reachable PostgreSQL at 127.0.0.1:55433/machina
[native-db] PostgreSQL ready at 127.0.0.1:55433/machina
[ok] ensure() reused the custom scratch server and kept the DSN
[ok] operator env unchanged byte-for-byte
[native-db] Reusing reachable PostgreSQL at 127.0.0.1:55433/machina
[native-db] PostgreSQL ready at 127.0.0.1:55433/machina
[ok] ensure(env_file=...) reused DATABASE_URL without rewriting it
[ok] machina extensions: pg_trgm, vector (vector 0.8.7)
[ok] test database machina_acceptance created with vector + pg_trgm
[ok] detect_plan: macOS/brew, PostgreSQL 16 + pgvector present, no install needed
[plan] target=default reason=Starting the existing native PostgreSQL installation.
[plan] install=[]
[plan] start=['brew services start postgresql@16']
[plan] admin=current-user
[ok] simulated fresh macOS plan (not executed):
[plan] install=['brew install postgresql@16 pgvector']
[plan] start=['brew services start postgresql@16']
[ok] no install, start, service, sudo, or Docker command was executed (read-only plan detection is allowed)
[ok] scratch cluster stopped; scratch temp removed
RESULT: PASS
```

```text
$ MACHINA_LIVE_PG_ACCEPTANCE=1 PYTHONPATH=. "$P" -m pytest tests/test_native_pg_acceptance.py -q
.........                                                                [100%]
9 passed in 2.04s
```

The read-only host plan reported `supported: true`, `target: default`,
`package_manager: brew`, `server_present: true`, `pgvector_present: true`,
`pg_major: 16`, no install steps, and this single start step:

```json
"start": [
  {
    "argv": ["brew", "services", "start", "postgresql@16"],
    "sudo": false,
    "as_postgres": false,
    "label": "Starting PostgreSQL (Homebrew)"
  }
]
```

## What was validated live

- `initdb` created a PostgreSQL 16 cluster with `-A trust`; `pg_hba.conf`
  contains an explicit `host all all 127.0.0.1/32 trust` rule.
- The cluster listened only on `127.0.0.1:55433`; port 5432 was never used.
- `machina.db.native_provision.ensure(dsn=<scratch>, allow_install=False)`
  took the reuse path:
  - it returned the operator DSN unchanged,
  - it did not execute `brew`, `sudo`, `systemctl`, or Docker,
  - it did not rewrite the operator `.env` (byte-for-byte comparison),
  - it did not set `MACHINA_DB_MANAGE` for the custom server.
- `ensure(env_file=...)` reused `DATABASE_URL` from an env file without
  rewriting it.
- The target `machina` database and a separate `machina_acceptance` test
  database both received `vector` (0.8.7) and `pg_trgm`.
- A no-path DSN (`postgresql://postgres@127.0.0.1:55433`) provisioned the
  database PostgreSQL actually selects (the role database, `postgres`), and
  did **not** create an unused `machina` database.
- `detect_plan` found the installed Homebrew PostgreSQL 16 + pgvector and
  planned no package installs. A simulated fresh macOS host planned
  `brew install postgresql@16 pgvector` and
  `brew services start postgresql@16`; neither command was executed.
- Teardown stopped the scratch cluster and removed its temporary directory on
  both success and failure paths.

## Bug found and fixed

`machina.db.provision.ensure_database` used `database_name()` (which defaulted
an empty path to `machina`) to create the database, then connected to the
**raw DSN**. For a DSN without a path, asyncpg/PostgreSQL select the role's
database (`postgres` for the `postgres` role), so the extensions were installed
in `postgres` while an unused `machina` database was created and the
verification checked the wrong database. Encoded database names had the same
class/name mismatch because the path was not URL-decoded.

The fix makes `database_name` return the effective PostgreSQL database
(path, `database` query parameter, or role/OS user), makes `database_url`
explicit, and has `ensure_database` return the explicit target URL.
`native_provision._prepare` now verifies that exact URL, and `classify_target`
no longer mistakes a no-path loopback DSN for the installer's `machina`
target. Regression coverage lives in `tests/test_db_provision.py`.

## What still needs a Linux host

The live check above only exercises the macOS/Homebrew detection and the
custom-DSN reuse path. A fresh Linux host is still required to validate:

- `apt-get`/`dnf`/`pacman` package installation and the exact package names,
  including `postgresql-<major>-pgvector` availability per distribution.
- `systemctl start postgresql` (and the `service` fallback when systemd is
  absent), plus `postgresql-setup --initdb` on dnf and `initdb`/directory
  creation on pacman.
- The `postgres` OS-user admin path over the local socket, including `sudo`
  and `runuser` variants and the no-sudo fail-closed message.
- Deferred apt pgvector installation after the PostgreSQL major is known.
- Cluster initialization detection (`/var/lib/pgsql/data`, `/var/lib/postgres/data`,
  `/etc/postgresql/*/main`) on a host where no cluster exists yet.
- A real fresh macOS install (`brew install postgresql@16 pgvector` and
  `brew services start postgresql@16`) and the Homebrew pgvector source-build
  fallback. The installed packages were present, so those commands were
  planned but not executed.
- The installer-default bootstrap path on port 5432 (creating the `machina`
  role/database and writing `.env`). This check deliberately reserves 5432 and
  uses a custom scratch DSN instead.
- Windows and WSL, which remain Docker-only / operator-managed on the native
  path.

Do not point this script at port 5432 or at an existing cluster: it refuses
5432, uses a fresh `tempfile.mkdtemp` directory, and only stops the cluster
whose `postmaster.pid` it created.
