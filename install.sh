#!/usr/bin/env bash
# yani-engine Multi-Host Installer (agy, Gemini CLI, Claude Code, Docker Test)

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

DO_AGY=false
DO_GEMINI_EXT=false
DO_GEMINI_SKILLS=false
DO_CLAUDE_PLUGIN=false
DO_DOCKER_TEST=false
DRY_RUN=false

usage() {
    cat <<'EOF'
Usage: ./install.sh [OPTIONS]

Install yani-engine for one or more hosts. With no flags, defaults to --agy.

Options:
  --agy                 Install globally as Antigravity (agy) plugin + build yani-base:latest
  --gemini-extension    Validate and link repository as a Gemini CLI extension
  --gemini-skill-only   Install portable skills into ~/.gemini/skills/ without global hooks/MCPs
  --claude-plugin       Build & validate Ruta B Claude Code bundle (claude-plugin/) and install
  --docker-test         Build yani-engine:test (Dockerfile.test) and run full validation suite
  --dry-run             Print actions without modifying filesystem or building images
  -h, --help            Show this help message
EOF
}

if [ $# -eq 0 ]; then
    DO_AGY=true
else
    while [ $# -gt 0 ]; do
        case "$1" in
            --agy) DO_AGY=true ;;
            --gemini-extension) DO_GEMINI_EXT=true ;;
            --gemini-skill-only) DO_GEMINI_SKILLS=true ;;
            --claude-plugin) DO_CLAUDE_PLUGIN=true ;;
            --docker-test) DO_DOCKER_TEST=true ;;
            --dry-run) DRY_RUN=true ;;
            -h|--help) usage; exit 0 ;;
            *) echo "Unknown option: $1" >&2; usage >&2; exit 1 ;;
        esac
        shift
    done
fi

install_agy() {
    echo "🐩 Installing yani-engine globally for Antigravity (agy)..."
    local PLUGIN_DIR="$HOME/.gemini/config/plugins/yani-engine"
    if [ "$DRY_RUN" = true ]; then
        echo "[dry-run] Would install yani-engine into $PLUGIN_DIR and build yani-base:latest"
        return 0
    fi

    if [ -d "$PLUGIN_DIR" ]; then
        echo "🧹 Removing previous global installation..."
        rm -rf "$PLUGIN_DIR"
    fi

    mkdir -p "$PLUGIN_DIR"
    rsync -av \
        --exclude='.git' \
        --exclude='.venv' \
        --exclude='.venv*' \
        --exclude='.yani' \
        --exclude='__pycache__' \
        --exclude='claude-plugin' \
        "$REPO_DIR/" "$PLUGIN_DIR/"

    if ! command -v uv >/dev/null 2>&1; then
        echo "❌ Error: uv is not installed. Install uv (https://astral.sh/uv/install.sh) and retry." >&2
        exit 1
    fi

    (
        cd "$PLUGIN_DIR"
        uv venv .venv
        # shellcheck disable=SC1091
        source .venv/bin/activate
        uv pip install -r requirements.txt
        [ -f "bin/rtk" ] && chmod +x bin/rtk
        chmod +x run_yani.sh
    )

    if [ ! -d "$REPO_DIR/.yani" ]; then
        mkdir -p "$REPO_DIR/.yani/tmp" "$REPO_DIR/.yani/checkpoints" "$REPO_DIR/.yani/rollbacks"
    fi

    echo "🐳 Building Docker Base Image (yani-base:latest)..."
    docker build -t yani-base:latest "$REPO_DIR"
    echo "✨ Antigravity (agy) installation complete."
}

install_gemini_extension() {
    echo "💎 Linking yani-engine as Gemini CLI extension..."
    if [ "$DRY_RUN" = true ]; then
        echo "[dry-run] Would validate and link Gemini CLI extension at $REPO_DIR"
        return 0
    fi
    if ! command -v gemini >/dev/null 2>&1; then
        echo "❌ Error: gemini CLI not found in PATH." >&2
        exit 1
    fi
    gemini extensions validate "$REPO_DIR"
    gemini extensions link "$REPO_DIR" --consent
    echo "✨ Gemini CLI extension linked."
}

install_gemini_skills_only() {
    echo "🧩 Installing portable yani-engine skills into ~/.gemini/skills/..."
    local TARGET_DIR="$HOME/.gemini/skills"
    if [ "$DRY_RUN" = true ]; then
        echo "[dry-run] Would install skills from $REPO_DIR/skills/ into $TARGET_DIR"
        return 0
    fi
    mkdir -p "$TARGET_DIR"
    for skill_dir in "$REPO_DIR"/skills/*/; do
        local name
        name="$(basename "$skill_dir")"
        rm -rf "${TARGET_DIR:?}/$name"
        cp -R "$skill_dir" "$TARGET_DIR/$name"
    done
    echo "✨ Installed skills into $TARGET_DIR."
}

install_claude_plugin() {
    echo "🤖 Building & validating Ruta B Claude Code plugin bundle..."
    if [ "$DRY_RUN" = true ]; then
        echo "[dry-run] Would build and validate claude-plugin bundle at $REPO_DIR/claude-plugin"
        return 0
    fi
    python3 "$REPO_DIR/scripts/build_claude_bundle.py"
    python3 "$REPO_DIR/scripts/build_claude_bundle.py" --check

    if command -v claude >/dev/null 2>&1; then
        claude plugin validate "$REPO_DIR" --strict
        claude plugin validate "$REPO_DIR/claude-plugin" --strict
        echo "Run inside Claude Code to enable:"
        echo "  /plugin marketplace add $REPO_DIR"
        echo "  /plugin install yani-engine@yani-engine-marketplace"
    else
        echo "ℹ️  claude CLI not found on host; bundle built & checked. Validate with --docker-test."
    fi
}

run_docker_test() {
    echo "🧪 Building yani-engine:test (Dockerfile.test) and running full validation suite..."
    if [ "$DRY_RUN" = true ]; then
        echo "[dry-run] Would build yani-engine:test and run validation suite"
        return 0
    fi
    docker build -f "$REPO_DIR/Dockerfile.test" -t yani-engine:test "$REPO_DIR"
    docker run --rm -v "$REPO_DIR:/workspace" yani-engine:test python3 /workspace/scripts/check_deps_parity.py
    docker run --rm -v "$REPO_DIR:/workspace" yani-engine:test python3 /workspace/scripts/build_claude_bundle.py --check
    docker run --rm -v "$REPO_DIR:/workspace" yani-engine:test claude plugin validate /workspace --strict
    docker run --rm -v "$REPO_DIR:/workspace" yani-engine:test claude plugin validate /workspace/claude-plugin --strict
    docker run --rm -v "$REPO_DIR:/workspace" yani-engine:test pytest -q
    echo "✨ Docker test & multi-host validation passed."
}

if [ "$DO_AGY" = true ]; then install_agy; fi
if [ "$DO_GEMINI_EXT" = true ]; then install_gemini_extension; fi
if [ "$DO_GEMINI_SKILLS" = true ]; then install_gemini_skills_only; fi
if [ "$DO_CLAUDE_PLUGIN" = true ]; then install_claude_plugin; fi
if [ "$DO_DOCKER_TEST" = true ]; then run_docker_test; fi
exit 0
