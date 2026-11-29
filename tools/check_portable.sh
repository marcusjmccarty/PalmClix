#!/bin/bash
# Proves a built PalmClix.app works on its own: it copies the app into a
# temporary folder whose path contains spaces, verifies the signature, then
# runs the bundled USB/photo helper (offline replay of the bundled demo
# recording) and the app's hidden self-test and snapshot renderer from the copy.
#
#   tools/check_portable.sh [path/to/PalmClix.app]
#
# For the strongest check, build the app from a throwaway copy of the source
# folder, delete that copy, then run this script on the app it produced.
set -euo pipefail
APP="${1:-$(cd "$(dirname "$0")/.." && pwd)/PalmClix.app}"
[[ -d "$APP" ]] || { echo "No app at $APP (run ./build_app.sh first)" >&2; exit 1; }
WORK="$(mktemp -d "${TMPDIR:-/tmp}/palmclix portable check.XXXXXX")"
# The self-test and the renderer use a scratch library and a throwaway defaults suite.
export PALMCLIX_LIBRARY_ROOT="$WORK/library"
export PALMCLIX_DEFAULTS_SUITE="palmclix.portable-check.$$"
cleanup() {
  defaults delete "$PALMCLIX_DEFAULTS_SUITE" >/dev/null 2>&1 || true
  rm -f "$HOME/Library/Preferences/$PALMCLIX_DEFAULTS_SUITE.plist"
  rm -rf "$WORK"
}
trap cleanup EXIT
MOVED="$WORK/Moved Somewhere/PalmClix copy.app"
mkdir -p "$(dirname "$MOVED")"
ditto "$APP" "$MOVED"

echo '1/4 Signature of the moved copy'
codesign --verify --deep --strict "$MOVED"

echo '2/4 Bundled helper replays the bundled demo from the moved copy'
DEMO="$MOVED/Contents/Resources/Demo/demo_capture.pcap"
[[ -f "$DEMO" ]] || { echo "The app has no offline demo recording: $DEMO" >&2; exit 1; }
"$MOVED/Contents/Resources/BackendRuntime/palmclix_backend" \
  --simulate "$DEMO" --json-progress --output "$WORK/session" > "$WORK/replay.log" 2>&1 || { cat "$WORK/replay.log"; exit 1; }
# The demo's own catalog says how many photos the replay must produce.
planned=$(sed -n 's/^PALMCLIX_EVENT {"event": "catalog".*"photos": \([0-9][0-9]*\),.*/\1/p' "$WORK/replay.log" | head -n 1)
count() {   # count PATTERN: photos named PATTERN in the replayed session (0 when it has no photos folder)
  if [[ -d "$WORK/session/photos" ]]; then find "$WORK/session/photos" -name "$1" | wc -l | tr -d ' '; else echo 0; fi
}
hq=$(count 'P*_hq.png')
hs=$(count 'P*_hs.png')
if [[ -z "$planned" || "$planned" == 0 || "$hq" != "$planned" || "$hs" != "$planned" ]]; then
  cat "$WORK/replay.log"
  echo "The bundled demo plans ${planned:-no} photos; the replay produced $hq High Quality and $hs High Speed photos." >&2
  exit 1
fi
[[ "$(plutil -extract complete raw -o - "$WORK/session/manifest.json" 2>/dev/null || true)" == true ]] || {
  cat "$WORK/replay.log"; echo 'The demo replay did not complete.' >&2; exit 1; }
echo "  the demo replayed completely: $planned photos"

echo '3/4 App self-test from the moved copy'
"$MOVED/Contents/MacOS/PalmClixMac" --self-test

echo '4/4 Rendering the interface from the moved copy'
"$MOVED/Contents/MacOS/PalmClixMac" --render-snapshots "$WORK/snapshots" --session "$WORK/session"
ls "$WORK/snapshots"
echo 'PASS: the app runs from a different folder with nothing outside its bundle.'
