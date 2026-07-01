#!/usr/bin/env bash
#
# run.sh - convenience wrapper around generator.py for local / on-prem use.
#
# Usage:
#   ./run.sh [inputVersion.txt] [AllowedPlugin.xml] [nexus_url] [output.xml]
#
# All arguments are optional and fall back to sensible defaults / env vars.
# Requires: python3, pip (dependencies from requirements.txt)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

INPUT_VERSION="${1:-sample-input/inputVersion.txt}"
ALLOWED_PLUGINS="${2:-sample-input/AllowedPlugin.xml}"
NEXUS_URL="${3:-${NEXUS_URL:-}}"
OUTPUT="${4:-updatePlugins.xml}"

if [ -z "$NEXUS_URL" ]; then
  echo "ERROR: NEXUS_URL not provided. Pass it as the 3rd argument or set the NEXUS_URL env var." >&2
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "Creating virtual environment (.venv)..."
  python3 -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate

echo "Installing dependencies..."
pip install --quiet -r requirements.txt

echo "Running generator..."
python3 generator.py \
  --input-version "$INPUT_VERSION" \
  --allowed-plugins "$ALLOWED_PLUGINS" \
  --nexus-url "$NEXUS_URL" \
  --output "$OUTPUT"

echo "Done. Output written to: $OUTPUT"
