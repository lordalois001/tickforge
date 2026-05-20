#!/usr/bin/env bash
# Pull Inter and JetBrains Mono into assets/fonts/.
#
# Both fonts are SIL Open Font Licensed but we don't commit the .ttf
# files (see assets/fonts/README.md). Re-run this script after a fresh
# clone, or after font releases you want to track.
#
# Usage:
#   ./scripts/download_fonts.sh

set -euo pipefail

# Resolve repo root so we work whether invoked from anywhere.
REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." &>/dev/null && pwd)"
FONT_DIR="$REPO_ROOT/assets/fonts"
mkdir -p "$FONT_DIR"

# Pinned versions so re-running is reproducible.
INTER_VERSION="4.0"
JBM_VERSION="2.304"

INTER_URL="https://github.com/rsms/inter/releases/download/v${INTER_VERSION}/Inter-${INTER_VERSION}.zip"
JBM_URL="https://github.com/JetBrains/JetBrainsMono/releases/download/v${JBM_VERSION}/JetBrainsMono-${JBM_VERSION}.zip"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "→ Downloading Inter ${INTER_VERSION}..."
curl --fail --location --silent --show-error "$INTER_URL" -o "$TMP/inter.zip"

echo "→ Downloading JetBrains Mono ${JBM_VERSION}..."
curl --fail --location --silent --show-error "$JBM_URL" -o "$TMP/jbm.zip"

echo "→ Extracting..."
unzip -qq -o "$TMP/inter.zip" -d "$TMP/inter"
unzip -qq -o "$TMP/jbm.zip" -d "$TMP/jbm"

# Inter 4.0 ships static and variable TTFs under several paths; we want
# the static weights we actually reference in `theme.typography`.
echo "→ Installing Inter (Regular / Medium / SemiBold)..."
INTER_STATIC=""
for candidate in \
    "$TMP/inter/InterDesktop/Inter Desktop" \
    "$TMP/inter/Inter Desktop" \
    "$TMP/inter/extras/ttf" \
    "$TMP/inter"; do
    if [ -d "$candidate" ]; then
        INTER_STATIC="$candidate"
        break
    fi
done
if [ -z "$INTER_STATIC" ]; then
    echo "ERROR: could not find Inter TTFs in the unzipped tree" >&2
    find "$TMP/inter" -name "Inter-*.ttf" -maxdepth 3 | head -5 >&2
    exit 1
fi
find "$INTER_STATIC" -maxdepth 3 -type f -name "Inter-Regular.ttf" -exec cp {} "$FONT_DIR/" \;
find "$INTER_STATIC" -maxdepth 3 -type f -name "Inter-Medium.ttf" -exec cp {} "$FONT_DIR/" \;
find "$INTER_STATIC" -maxdepth 3 -type f -name "Inter-SemiBold.ttf" -exec cp {} "$FONT_DIR/" \;

# JetBrains Mono ships static TTFs under fonts/ttf/.
echo "→ Installing JetBrains Mono (Regular / Medium)..."
find "$TMP/jbm/fonts/ttf" -maxdepth 1 -type f -name "JetBrainsMono-Regular.ttf" -exec cp {} "$FONT_DIR/" \;
find "$TMP/jbm/fonts/ttf" -maxdepth 1 -type f -name "JetBrainsMono-Medium.ttf" -exec cp {} "$FONT_DIR/" \;

echo "→ Done. Installed files:"
ls -1 "$FONT_DIR"/*.ttf 2>/dev/null || echo "  (none — something went wrong)"
