#!/usr/bin/env bash
# Safe one-command bootstrap. Default: system install as root, user install otherwise.
set -euo pipefail

# Immutable source pin: update only after the audited branch head is approved.
COMMIT_SHA="1c3b5960a195d0ede7a89e482fccba617b03d052"
REPO="samqju/Nbot"
ARCHIVE_URL="https://codeload.github.com/${REPO}/tar.gz/${COMMIT_SHA}"
MODE="${1:-auto}"

if [[ "$MODE" == "auto" ]]; then
  if [[ $EUID -eq 0 ]]; then MODE="system"; else MODE="user"; fi
fi
case "$MODE" in
  system|user) ;;
  *) echo "Usage: quick-install.sh [system|user]" >&2; exit 2 ;;
esac

if [[ "$MODE" == "system" && $EUID -ne 0 ]]; then
  echo "System installation needs administrator permission." >&2
  echo "Run the documented command with: sudo bash -s -- system" >&2
  exit 2
fi

for cmd in curl tar; do
  command -v "$cmd" >/dev/null 2>&1 || {
    echo "Required command '$cmd' is missing. Install it, then run this command again." >&2
    exit 2
  }
done

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
curl --fail --location --silent --show-error "$ARCHIVE_URL" -o "$TMP/nbot.tar.gz"
mkdir -p "$TMP/source"
tar -xzf "$TMP/nbot.tar.gz" --strip-components=1 -C "$TMP/source"

if [[ "$MODE" == "system" ]]; then
  if ! command -v systemctl >/dev/null 2>&1; then
    echo "This installation requires systemd. Use a systemd-based Linux VPS." >&2
    exit 2
  fi
  if command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y ca-certificates curl tar python3-venv python3-pip
  else
    echo "Automatic dependency installation is supported on apt-based Linux." >&2
    echo "Install Python 3.11+, its venv and pip packages, curl, and tar, then retry." >&2
    exit 2
  fi
  ROOT="/opt/nbot"
  if [[ -L "$ROOT" ]]; then
    echo "$ROOT is a symbolic link; refusing to install into it." >&2
    exit 2
  fi
  # Overlay application files; never wipe the install directory or user data.
  mkdir -p "$ROOT"
  tar -C "$TMP/source" --exclude=.git --exclude=.venv -cf - . | tar -C "$ROOT" -xf -
  bash "$ROOT/deploy/install.sh" "$ROOT"
else
  bash "$TMP/source/deploy/install-user.sh" "$TMP/source"
fi
