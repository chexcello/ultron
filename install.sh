#!/usr/bin/env bash
set -euo pipefail

REPO_URL="https://github.com/chexcello/ultron.git"
INSTALL_DIR="${ULTRON_INSTALL_DIR:-$HOME/ultron}"

if ! command -v git >/dev/null 2>&1; then
  echo "[ERROR] git is required to install ultron." >&2
  exit 1
fi

if [ -e "$INSTALL_DIR" ]; then
  echo "[ERROR] Install directory already exists: $INSTALL_DIR" >&2
  echo "Move it out of the way or set ULTRON_INSTALL_DIR to another path, then rerun." >&2
  exit 1
fi

echo "[ultron] Cloning repository into $INSTALL_DIR..."
git clone "$REPO_URL" "$INSTALL_DIR"
chmod +x "$INSTALL_DIR/run.sh" "$INSTALL_DIR/run-agent.sh" "$INSTALL_DIR/scripts/install-engines.sh"

# Local engines for the Audio (whisper.cpp) and Image (stable-diffusion.cpp)
# tabs. They are optional: a failure here never stops the install. Set
# ULTRON_SKIP_ENGINES=1 to skip them and run scripts/install-engines.sh later.
if [ "${ULTRON_SKIP_ENGINES:-0}" != "1" ]; then
  echo "[ultron] Installing local audio and image engines (whisper.cpp, stable-diffusion.cpp)..."
  "$INSTALL_DIR/scripts/install-engines.sh" all \
    || echo "[ultron] Engines were not installed. The Audio and Image tabs need them; run $INSTALL_DIR/scripts/install-engines.sh later."
fi

SHELL_NAME="$(basename "${SHELL:-bash}")"
case "$SHELL_NAME" in
  fish)
    CONFIG_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/fish/config.fish"
    mkdir -p "$(dirname "$CONFIG_FILE")"
    if ! grep -Fq '# >>> ultron aliases >>>' "$CONFIG_FILE" 2>/dev/null; then
      {
        printf '\n# >>> ultron aliases >>>\n'
        printf 'alias ultron "%s/run.sh"\n' "$INSTALL_DIR"
        printf 'alias ultron-agent "%s/run-agent.sh"\n' "$INSTALL_DIR"
        printf '# <<< ultron aliases <<<\n'
      } >> "$CONFIG_FILE"
    fi
    ;;
  zsh)
    CONFIG_FILE="$HOME/.zshrc"
    if ! grep -Fq '# >>> ultron aliases >>>' "$CONFIG_FILE" 2>/dev/null; then
      {
        printf '\n# >>> ultron aliases >>>\n'
        printf 'alias ultron="%s/run.sh"\n' "$INSTALL_DIR"
        printf 'alias ultron-agent="%s/run-agent.sh"\n' "$INSTALL_DIR"
        printf '# <<< ultron aliases <<<\n'
      } >> "$CONFIG_FILE"
    fi
    ;;
  *)
    CONFIG_FILE="$HOME/.bashrc"
    if ! grep -Fq '# >>> ultron aliases >>>' "$CONFIG_FILE" 2>/dev/null; then
      {
        printf '\n# >>> ultron aliases >>>\n'
        printf 'alias ultron="%s/run.sh"\n' "$INSTALL_DIR"
        printf 'alias ultron-agent="%s/run-agent.sh"\n' "$INSTALL_DIR"
        printf '# <<< ultron aliases <<<\n'
      } >> "$CONFIG_FILE"
    fi
    ;;
esac

echo "[ultron] Installed. Open a new shell or run: source \"$CONFIG_FILE\""
echo "         Start the app with: ultron"
echo "         Start the terminal agent with: ultron-agent"
