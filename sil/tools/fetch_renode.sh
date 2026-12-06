#!/usr/bin/env bash
#
# Fetch the pinned Renode portable build into tmp/renode (gitignored).
# The SIL pins 1.16.1 because the peripheral models and the hook's
# Emulation.RunFor() behavior are version-sensitive.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VERSION="${RENODE_VERSION:-1.16.1}"
DEST="${RENODE_DIR:-$ROOT/tmp/renode}"
ARCHIVE_DIR="$ROOT/tmp/renode-dl"
URL="https://builds.renode.io/renode-${VERSION}.linux-portable.tar.gz"

if [[ -x "$DEST/renode" && "${1:-}" != "--force" ]]; then
    echo "Renode already at $DEST/renode (use --force to replace)"
    exit 0
fi

mkdir -p "$ARCHIVE_DIR" "$DEST"
echo "downloading $URL"
curl -L --fail -o "$ARCHIVE_DIR/renode-${VERSION}.tar.gz" "$URL"
tar -xzf "$ARCHIVE_DIR/renode-${VERSION}.tar.gz" -C "$DEST" --strip-components=1

echo "Renode ready: $DEST/renode"
echo "export RENODE_BIN=$DEST/renode"
