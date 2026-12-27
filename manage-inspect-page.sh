#!/usr/bin/env bash
set -euo pipefail

ROOT="${HOME}/.local/share/inspect-page"
UPDATE=0
FORCE=0
SET_EMAIL=""
LIST_PROFILES=0
USE_PROFILE=""
RESET_PROFILE=0
VERIFY=0
OPEN_GUIDE=0
JSON_OUT=0
PRIMARY_INSTALL_URL="https://raw.githubusercontent.com/karim-california/inspect-page-deploy/main/install.sh"
FALLBACK_INSTALL_URL="https://gitlab.com/rup-gitlab/r-files/-/raw/main/inspect-page/install.sh"

while [ $# -gt 0 ]; do
  case "$1" in
    --update) UPDATE=1; shift ;;
    --force) FORCE=1; shift ;;
    --set-email) SET_EMAIL="${2:-}"; shift 2 ;;
    --list-profiles) LIST_PROFILES=1; shift ;;
    --use-profile) USE_PROFILE="${2:-}"; shift 2 ;;
    --reset-profile) RESET_PROFILE=1; shift ;;
    --status) shift ;;
    --json) JSON_OUT=1; shift ;;
    --verify) VERIFY=1; shift ;;
    --open-guide) OPEN_GUIDE=1; shift ;;
    --install-dir) ROOT="${2:-}"; shift 2 ;;
    *) echo "Unknown flag: $1" >&2; exit 2 ;;
  esac
done

BIN_DIR="${ROOT}/bin"
PY_TOOL="${BIN_DIR}/chrome-installer.py"
GUIDE="${BIN_DIR}/AI-INSTALL-GUIDE.md"

if [ "$OPEN_GUIDE" -eq 1 ]; then
  cat "$GUIDE"
  exit 0
fi

if [ "$UPDATE" -eq 1 ]; then
  ARGS=("--install-dir" "$ROOT")
  [ "$FORCE" -eq 1 ] && ARGS+=("--force")
  if curl -fsSL "$PRIMARY_INSTALL_URL" | bash -s -- "${ARGS[@]}"; then
    exit 0
  fi
  curl -fsSL "$FALLBACK_INSTALL_URL" | bash -s -- "${ARGS[@]}"
  exit 0
fi

PY="python3"
command -v "$PY" >/dev/null 2>&1 || PY="python"
CMD=("$PY" "$PY_TOOL" "--install-dir" "$ROOT")
if [ -n "$SET_EMAIL" ]; then CMD+=("--set-email" "$SET_EMAIL")
elif [ "$LIST_PROFILES" -eq 1 ]; then CMD+=("--list-profiles")
elif [ -n "$USE_PROFILE" ]; then CMD+=("--use-profile" "$USE_PROFILE")
elif [ "$RESET_PROFILE" -eq 1 ]; then CMD+=("--reset-profile")
elif [ "$VERIFY" -eq 1 ]; then CMD+=("--verify")
else CMD+=("--status")
fi
[ "$JSON_OUT" -eq 1 ] && CMD+=("--json")
exec "${CMD[@]}"
