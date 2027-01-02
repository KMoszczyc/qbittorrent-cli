#!/usr/bin/env bash
set -euo pipefail

NO_PROMPTS=0
for arg in "$@"; do
    case "$arg" in
        --no-prompts)
            NO_PROMPTS=1
            ;;
        -h|--help)
            echo "Usage: bash setup.sh [--no-prompts]"
            exit 0
            ;;
        *)
            echo "Unknown option: $arg" >&2
            echo "Usage: bash setup.sh [--no-prompts]" >&2
            exit 2
            ;;
    esac
done

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"
MARKER_START="# >>> qbittorrent-cli PATH >>>"
MARKER_END="# <<< qbittorrent-cli PATH <<<"

chmod +x "$REPO_DIR/qbit.sh" "$REPO_DIR/qsubs.sh" "$REPO_DIR/qtv.sh" "$REPO_DIR/setup.sh"

mkdir -p "$BIN_DIR"
ln -sfn "$REPO_DIR/qbit.sh" "$BIN_DIR/qbit"
ln -sfn "$REPO_DIR/qsubs.sh" "$BIN_DIR/qsubs"
ln -sfn "$REPO_DIR/qtv.sh" "$BIN_DIR/qtv"
echo "Linked commands into $BIN_DIR:"
echo "  qbit  -> $REPO_DIR/qbit.sh"
echo "  qsubs -> $REPO_DIR/qsubs.sh"
echo "  qtv   -> $REPO_DIR/qtv.sh"

ensure_path_in_rc() {
    local rc_file="$1"
    if [ -f "$rc_file" ] && grep -Fq "$MARKER_START" "$rc_file"; then
        return 0
    fi
    {
        echo ""
        echo "$MARKER_START"
        echo 'export PATH="$HOME/.local/bin:$PATH"'
        echo "$MARKER_END"
    } >> "$rc_file"
    echo "Added \$HOME/.local/bin to PATH in $rc_file"
}

NEED_RELOAD=0
case ":$PATH:" in
    *":$BIN_DIR:"*)
        echo "Ready immediately — $BIN_DIR is already on PATH."
        ;;
    *)
        ensure_path_in_rc "$HOME/.bashrc"
        if [ -f "$HOME/.zshrc" ]; then
            ensure_path_in_rc "$HOME/.zshrc"
        fi
        NEED_RELOAD=1
        ;;
esac

if ! command -v ffprobe >/dev/null 2>&1; then
    echo "Tip: install ffmpeg for ffprobe smart subtitle codec checks: sudo apt install ffmpeg"
fi

if [ "$NO_PROMPTS" -eq 0 ] && [ -t 0 ]; then
    echo ""
    read -r -p "Run 'qsubs --setup' now to configure API keys and Plex token? [Y/n] " ans
    case "${ans:-y}" in
        [Yy]*)
            python3 "$REPO_DIR/qsubs.sh" --setup --no-test
            ;;
    esac

    echo ""
    read -r -p "Run 'qsubs --install-hook' now to auto-download subs when torrents finish? [Y/n] " ans
    case "${ans:-y}" in
        [Yy]*)
            python3 "$REPO_DIR/qsubs.sh" --install-hook || true
            ;;
    esac

    echo ""
    read -r -p "Run 'qtv --install-cron' now to auto-check tracked TV seasons every 15m? [Y/n] " ans
    case "${ans:-y}" in
        [Yy]*)
            python3 "$REPO_DIR/qtv.sh" --install-cron || true
            ;;
    esac
fi

echo ""
python3 "$REPO_DIR/qsubs.sh" test || true

if [ "$NEED_RELOAD" -eq 1 ]; then
    echo ""
    echo "Reload your shell once to pick up ~/.local/bin:"
    echo "  source ~/.bashrc"
fi
