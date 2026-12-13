#!/usr/bin/env bash
# One-command installer for Nbot. Defaults to system installation when run as root.
set -euo pipefail
BRANCH="work/v6-clean-architecture"
REPO="samqju/Nbot"
ARCHIVE_URL="https://codeload.github.com/${REPO}/tar.gz/refs/heads/${BRANCH}"
MODE="${1:-auto}"
if [[ "$MODE" == "auto" ]]; then
  if [[ $EUID -eq 0 ]]; then MODE="system"; else MODE="user"; fi
fi
case "$MODE" in system|user) ;; *) echo "Usage: quick-install.sh [system|user]" >&2; exit 2 ;; esac
if [[ "$MODE" == "system" && $EUID -ne 0 ]]; then
  echo "System installation needs administrator permission. Run: curl -fsSL https://raw.githubusercontent.com/${REPO}/${BRANCH}/deploy/quick-install.sh | sudo bash -s -- system" >&2
  exit 2
fi
if [[ "$MODE" == "system" ]]; then
  command -v apt-get >/dev/null 2>&1 && apt-get update && apt-get install -y ca-certificates curl tar python3-venv python3-pip || true
  ROOT="/opt/nbot"
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  curl -fL "$ARCHIVE_URL" -o "$TMP/nbot.tar.gz"
  mkdir -p "$ROOT"
  find "$ROOT" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
  tar -xzf "$TMP/nbot.tar.gz" --strip-components=1 -C "$ROOT"
  exec "$ROOT/deploy/install.sh" "$ROOT"
else
  for cmd in curl tar; do command -v "$cmd" >/dev/null 2>&1 || { echo "Missing $cmd. Ask your VPS provider to install it, then retry." >&2; exit 2; }; done
  python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)' || { echo "Python 3.11 or newer is required in non-root mode." >&2; exit 2; }
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  curl -fL "$ARCHIVE_URL" -o "$TMP/nbot.tar.gz"
  mkdir -p "$TMP/source"
  tar -xzf "$TMP/nbot.tar.gz" --strip-components=1 -C "$TMP/source"
  bash "$TMP/source/deploy/install-user.sh" "$TMP/source"
fi
