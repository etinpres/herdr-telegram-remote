#!/usr/bin/env bash
# install.sh — cross-platform installer for the Telegram remote poller.
#
# Supported platforms:
#   - macOS (launchd user agent)
#   - Linux (systemd user service)
#
# Usage:
#   ./install.sh                         # install both agent integrations/rules
#   ./install.sh --agents codex          # Codex only
#   ./install.sh --agents claude         # Claude Code only
#   ./install.sh --rules-only            # refresh managed agent rules only
#   ./install.sh --uninstall             # remove service and managed rules

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_DIR="${SCRIPT_DIR}/deploy"
RULE_INSTALLER="${SCRIPT_DIR}/install_agent_rules.py"
RULE_TEMPLATE="${SCRIPT_DIR}/integrations/agent-rules.md.in"

ACTION="install"
AGENT_SET="both"
INSTALL_SERVICE=1
INSTALL_RULES=1
INSTALL_INTEGRATIONS=1

red()   { printf '\033[31m%s\033[0m\n' "$*"; }
green() { printf '\033[32m%s\033[0m\n' "$*"; }
info()  { printf '\033[36m→\033[0m %s\n' "$*"; }

detect_platform() {
  case "$(uname -s)" in
    Darwin) echo "macos" ;;
    Linux)  echo "linux" ;;
    *)      echo "unsupported" ;;
  esac
}

require_file() {
  if [ ! -f "$1" ]; then
    red "Missing required file: $1"
    exit 1
  fi
}

render_template() {
  local template="$1"
  local target="$2"
  local python_bin="$3"
  local label="${4:-}"
  python3 - "$template" "$target" "$HOME" "$SCRIPT_DIR" "$python_bin" "$label" <<'PY'
import os
import sys

template, target, home, install_dir, python_bin, label = sys.argv[1:]
with open(template, encoding="utf-8") as handle:
    text = handle.read()
text = (
    text.replace("__HOME__", home)
    .replace("__INSTALL_DIR__", install_dir)
    .replace("__PYTHON__", python_bin)
)
if label:
    text = text.replace("com.example.tg-poll", label)
temp = target + ".tmp"
with open(temp, "w", encoding="utf-8") as handle:
    handle.write(text)
os.replace(temp, target)
PY
}

bootstrap_env() {
  local env_file="${SCRIPT_DIR}/.env"
  local env_example="${SCRIPT_DIR}/.env.example"

  if [ -f "$env_file" ]; then
    info ".env exists — leaving as-is"
    return
  fi

  require_file "$env_example"
  cp "$env_example" "$env_file"
  chmod 600 "$env_file"
  red "Created $env_file from template."
  red "Edit it now with your TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID / HERDR_SESSION / ALLOWED_USER_IDS, then re-run this script."
  exit 2
}

check_deps() {
  local missing=()
  command -v python3 >/dev/null 2>&1 || missing+=("python3")
  command -v curl    >/dev/null 2>&1 || missing+=("curl")
  command -v herdr   >/dev/null 2>&1 || missing+=("herdr")
  if [ ${#missing[@]} -gt 0 ]; then
    red "Missing dependencies: ${missing[*]}"
    red "Install them first, then re-run."
    exit 1
  fi
  if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
    red "Python 3.10 or newer is required (found: $(python3 --version 2>&1))."
    exit 1
  fi
  local herdr_version
  herdr_version="$(herdr --version 2>&1 || true)"
  if ! python3 - "$herdr_version" <<'PY'
import re
import sys

match = re.search(r"(\d+)\.(\d+)\.(\d+)", sys.argv[1])
raise SystemExit(0 if match and tuple(map(int, match.groups())) >= (0, 7, 4) else 1)
PY
  then
    red "Herdr 0.7.4 or newer is required (found: ${herdr_version:-unknown})."
    exit 1
  fi
}

install_agent_support() {
  require_file "$RULE_INSTALLER"
  require_file "$RULE_TEMPLATE"

  if [ "$INSTALL_INTEGRATIONS" -eq 1 ]; then
    case "$AGENT_SET" in
      both|codex)
        info "Installing Herdr Codex integration"
        herdr integration install codex
        ;;
    esac
    case "$AGENT_SET" in
      both|claude)
        info "Installing Herdr Claude Code integration"
        herdr integration install claude
        ;;
    esac
  fi

  if [ "$INSTALL_RULES" -eq 1 ]; then
    python3 "$RULE_INSTALLER" install \
      --agents "$AGENT_SET" \
      --notify-path "${SCRIPT_DIR}/tg_notify.sh" \
      --template "$RULE_TEMPLATE"
  fi
}

uninstall_agent_rules() {
  require_file "$RULE_INSTALLER"
  require_file "$RULE_TEMPLATE"
  python3 "$RULE_INSTALLER" uninstall \
    --agents "$AGENT_SET" \
    --template "$RULE_TEMPLATE"
}

install_macos() {
  local label="com.$(whoami).tg-poll"
  local plist_target="${HOME}/Library/LaunchAgents/${label}.plist"
  local template="${DEPLOY_DIR}/com.example.tg-poll.plist"
  require_file "$template"

  # Pin the absolute python3 path so launchd doesn't fall back to Apple's
  # /usr/bin/python3 which lacks Quartz (PyObjC) for window-scoped screenshots.
  local python_bin
  python_bin="$(command -v python3 || echo /usr/bin/python3)"

  mkdir -p "${HOME}/Library/LaunchAgents"
  render_template "$template" "$plist_target" "$python_bin" "$label"

  # Unload any previous version so the new plist is re-read.
  launchctl bootout "gui/$(id -u)/${label}" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$plist_target"
  launchctl kickstart -k "gui/$(id -u)/${label}"

  green "Installed ${label} (launchd)."
  info  "Logs: ${SCRIPT_DIR}/launchd.out.log"
  info  "Restart: launchctl kickstart -k gui/\$(id -u)/${label}"
}

uninstall_macos() {
  local label="com.$(whoami).tg-poll"
  local plist_target="${HOME}/Library/LaunchAgents/${label}.plist"
  launchctl bootout "gui/$(id -u)/${label}" 2>/dev/null || true
  rm -f "$plist_target"
  green "Removed ${label} (launchd)."
}

install_linux() {
  local unit_target="${HOME}/.config/systemd/user/tg-poll.service"
  local template="${DEPLOY_DIR}/tg-poll.service"
  require_file "$template"

  if ! command -v systemctl >/dev/null 2>&1; then
    red "systemctl not found. This installer supports systemd-based Linux only."
    red "For other init systems, run tg_poll.py manually or write a wrapper."
    exit 1
  fi

  local python_bin
  python_bin="$(command -v python3 || echo /usr/bin/python3)"

  mkdir -p "$(dirname "$unit_target")"
  render_template "$template" "$unit_target" "$python_bin"

  systemctl --user daemon-reload
  systemctl --user enable --now tg-poll.service

  # Ensure the service keeps running after logout (requires linger).
  if command -v loginctl >/dev/null 2>&1; then
    if ! loginctl show-user "$(whoami)" 2>/dev/null | grep -q 'Linger=yes'; then
      info "Enabling user lingering so the service survives logout (sudo required)."
      sudo loginctl enable-linger "$(whoami)" || info "Skipped lingering — service will stop on logout."
    fi
  fi

  green "Installed tg-poll.service (systemd --user)."
  info  "Logs: ${SCRIPT_DIR}/systemd.out.log  (or: journalctl --user -u tg-poll -f)"
  info  "Restart: systemctl --user restart tg-poll"
}

uninstall_linux() {
  systemctl --user stop tg-poll.service 2>/dev/null || true
  systemctl --user disable tg-poll.service 2>/dev/null || true
  rm -f "${HOME}/.config/systemd/user/tg-poll.service"
  systemctl --user daemon-reload 2>/dev/null || true
  green "Removed tg-poll.service (systemd --user)."
}

main() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --uninstall) ACTION="uninstall"; shift ;;
      --agents)
        [ $# -ge 2 ] || { red "--agents requires both, codex, or claude"; exit 1; }
        AGENT_SET="$2"; shift 2 ;;
      --rules-only)
        INSTALL_SERVICE=0; INSTALL_INTEGRATIONS=0; shift ;;
      --no-agent-rules) INSTALL_RULES=0; shift ;;
      --skip-herdr-integrations) INSTALL_INTEGRATIONS=0; shift ;;
      --help|-h)
        sed -n '1,14p' "$0"
        return
        ;;
      *) red "Unknown option: $1"; exit 1 ;;
    esac
  done

  case "$AGENT_SET" in
    both|codex|claude) ;;
    *) red "--agents must be both, codex, or claude"; exit 1 ;;
  esac

  local platform
  platform="$(detect_platform)"

  if [ "$platform" = "unsupported" ]; then
    red "Unsupported platform: $(uname -s)"
    red "Only macOS and Linux are supported. For Windows, use WSL2."
    exit 1
  fi

  if [ "$ACTION" = "uninstall" ]; then
    if [ "$INSTALL_SERVICE" -eq 1 ]; then
      case "$platform" in
        macos) uninstall_macos ;;
        linux) uninstall_linux ;;
      esac
    fi
    if [ "$INSTALL_RULES" -eq 1 ]; then
      uninstall_agent_rules
    fi
    info "Herdr integrations were kept because other Herdr workflows may use them."
    return
  fi

  # A rules-only refresh edits local Markdown files and does not need Herdr or
  # curl.  Keeping this path dependency-light also makes recovery possible
  # before the Herdr CLI is installed.
  if [ "$INSTALL_SERVICE" -eq 1 ] || [ "$INSTALL_INTEGRATIONS" -eq 1 ]; then
    check_deps
  elif ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
    red "Python 3.10 or newer is required (found: $(python3 --version 2>&1))."
    exit 1
  fi
  if [ "$INSTALL_SERVICE" -eq 1 ]; then
    bootstrap_env
  fi

  install_agent_support

  if [ "$INSTALL_SERVICE" -eq 1 ]; then
    case "$platform" in
      macos) install_macos ;;
      linux) install_linux ;;
    esac
  fi

  green "Done. Run ./doctor.py, then send /help to your bot in Telegram."
}

main "$@"
