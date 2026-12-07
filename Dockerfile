# yani-base:latest — Zero Trust Sandbox for yani-engine
# Base image for all agent sub-workers. Includes:
#   - Python 3.12 runtime for yani-engine orchestrator
#   - git for worktree operations
#   - VHS + ffmpeg + ttyd for deterministic demo GIF rendering
#
# Build: docker build -t yani-base:latest .
# Used by: yani_engine/core/sandbox.py, install.sh

FROM golang:1.24-bookworm AS lsp-builder
RUN CGO_ENABLED=0 go install github.com/isaacphi/mcp-language-server@v0.1.1

FROM python:3.12-slim AS base

# Prevent interactive prompts during package installation
ENV DEBIAN_FRONTEND=noninteractive

# --- System dependencies ---
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    curl \
    ca-certificates \
    gnupg \
    ffmpeg \
    chromium \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*

# --- Plane-C Offline Toolchain & Structural Diff ---
ARG GITLEAKS_VERSION=8.21.2
ARG TRIVY_VERSION=0.77.0
ARG DIFFT_VERSION=0.62.0
ARG SEMGREP_VERSION=1.188.0
ENV TRIVY_CACHE_DIR=/opt/trivy-cache

RUN curl -fsSL "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz" \
    | tar -xz -C /usr/local/bin gitleaks \
    && curl -fsSL "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_Linux-64bit.tar.gz" \
    | tar -xz -C /usr/local/bin trivy \
    && curl -fsSL "https://github.com/Wilfred/difftastic/releases/download/${DIFFT_VERSION}/difft-x86_64-unknown-linux-gnu.tar.gz" \
    | tar -xz -C /usr/local/bin difft \
    && chmod +x /usr/local/bin/gitleaks /usr/local/bin/trivy /usr/local/bin/difft \
    && pip install --no-cache-dir "semgrep==${SEMGREP_VERSION}" \
    && mkdir -p "${TRIVY_CACHE_DIR}" \
    && trivy image --download-db-only \
    && trivy image --download-java-db-only

# --- Pinned Offline MCP Servers & Plane-B LSP ---
COPY --from=lsp-builder /go/bin/mcp-language-server /usr/local/bin/mcp-language-server
ARG BASEDPYRIGHT_VERSION=1.40.2
RUN pip install --no-cache-dir "basedpyright==${BASEDPYRIGHT_VERSION}" \
    && npm install -g \
    @upstash/context7-mcp@4.9.7 \
    @colbymchenry/codegraph@1.6.7 \
    && npm cache clean --force

# --- ttyd (not in Debian repos — install from GitHub release) ---
ARG TTYD_VERSION=1.7.7
RUN curl -fsSL "https://github.com/tsl0922/ttyd/releases/download/${TTYD_VERSION}/ttyd.x86_64" \
    -o /usr/local/bin/ttyd \
    && chmod +x /usr/local/bin/ttyd

# --- VHS (Charmbracelet) ---
# Install from official .deb release — no Go toolchain needed
ARG VHS_VERSION=0.8.0
RUN curl -fsSL "https://github.com/charmbracelet/vhs/releases/download/v${VHS_VERSION}/vhs_${VHS_VERSION}_amd64.deb" \
    -o /tmp/vhs.deb \
    && dpkg -i /tmp/vhs.deb \
    && rm -f /tmp/vhs.deb

# --- Chromium sandbox fix for containerized rendering ---
# VHS uses go-rod which discovers Chrome at well-known paths (/usr/bin/chromium).
# In a container, Chromium must run with --no-sandbox. We replace the binary
# in-place with a wrapper that injects the required flags.
RUN mv /usr/bin/chromium /usr/bin/chromium-real \
    && printf '#!/bin/bash\nexec /usr/bin/chromium-real --no-sandbox --disable-gpu --disable-dev-shm-usage "$@"\n' \
    > /usr/bin/chromium \
    && chmod +x /usr/bin/chromium

# --- Workspace ---
WORKDIR /workspace

# Default entrypoint for sandbox exec
CMD ["/bin/bash"]
