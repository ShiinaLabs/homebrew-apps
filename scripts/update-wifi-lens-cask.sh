#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
CASK="$SCRIPT_DIR/../Casks/wifi-lens.rb"
# CI calls the two phases separately; the original local command remains available.
if [[ "${1:-}" == "--plan" || "${1:-}" == "--apply" || "${1:-}" == "--verify-current" ]]; then
  exec python3 "$SCRIPT_DIR/wifi-lens-candidate.py" "$@"
fi
candidate="$(python3 "$SCRIPT_DIR/wifi-lens-candidate.py" --plan "$@")"
[[ -n "$candidate" ]] || exit 0
read -r version sha256 <<<"$candidate"
python3 "$SCRIPT_DIR/wifi-lens-candidate.py" --apply "$version" "$sha256"
if command -v brew >/dev/null; then
  brew style "$CASK"
else
  echo "Homebrew not installed; local style check not run." >&2
fi
printf 'WiFi Lens Cask updated to %s (%s).\n' "$version" "$sha256"
