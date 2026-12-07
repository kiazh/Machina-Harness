# syntax=docker/dockerfile:1

# Base image pinned by tag@digest (R4-095); Dependabot's docker ecosystem
# (.github/dependabot.yml) opens the digest-bump PRs. Do not replace with a
# moving tag.

# Python version is also the site-packages path component below. Keep the
# digest paired with the version; Dependabot bumps both together.
ARG PYTHON_VERSION=3.13

# ─── Build stage ────────────────────────────────────────────────────────────
FROM python:${PYTHON_VERSION}-slim@sha256:70729b46c69b4f1e97c4822c1af3df53a1476cf5ddc6c087c0c10bc3a5678c2f AS builder

WORKDIR /app

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies from the authoritative lockfile (F-15). `uv
# export --frozen` turns uv.lock into a pinned requirements file; pip then
# installs those exact versions. `--no-deps .` installs this checkout's code
# and console script without letting pip re-resolve (and drift from) the lock.
# Bump the uv pin together with uv.lock (revision 3 checked with 0.11.7).
COPY pyproject.toml uv.lock README.md ./
COPY machina ./machina
COPY skills ./skills

RUN pip install --no-cache-dir --upgrade pip "uv==0.11.7" \
    && uv export --frozen --no-dev --no-hashes --no-emit-project -o /tmp/requirements.txt \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && pip install --no-cache-dir --no-deps .

# ─── Runtime stage ───────────────────────────────────────────────────────────
FROM python:${PYTHON_VERSION}-slim@sha256:70729b46c69b4f1e97c4822c1af3df53a1476cf5ddc6c087c0c10bc3a5678c2f AS runtime
ARG PYTHON_VERSION

WORKDIR /app

# Create non-root user + seed the writable application home so a named
# volume mounted there (AH-AUDIT-039a) inherits correct ownership. The
# /opt/host-machina mountpoint exists so Compose can bind the host checkout
# there for read-only inspection without creating a path in a read-only rootfs
# (F-12: deliberately outside /app, i.e. off sys.path).
RUN groupadd -r appuser && useradd -r -g appuser appuser \
    && mkdir -p /home/appuser/.machina /opt/host-machina \
    && chown -R appuser:appuser /home/appuser

# Copy installed packages from builder. The path follows PYTHON_VERSION so a
# base-image bump does not silently copy the wrong interpreter's packages.
COPY --from=builder /usr/local/lib/python${PYTHON_VERSION}/site-packages /usr/local/lib/python${PYTHON_VERSION}/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Copy application code
COPY --chown=appuser:appuser machina ./machina
COPY --chown=appuser:appuser skills ./skills
COPY --chown=appuser:appuser pyproject.toml README.md ./

# Switch to non-root user
ENV HOME=/home/appuser
USER appuser

# Catch missing runtime dependencies during the image build.
RUN machina --help > /dev/null && python -c "from machina.api.app import create_app; create_app()"

# Default command
ENTRYPOINT ["machina"]
CMD ["--help"]
