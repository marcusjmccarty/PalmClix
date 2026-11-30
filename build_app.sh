#!/bin/bash
# Build a self-contained, portable PalmClix.app on this Mac.
#
# Everything the app needs lives inside the bundle: the compiled Swift
# interface, the original artwork (Contents/Resources/Assets), the PyInstaller
# USB/photo helper with its own Python and libusb (Contents/Resources/BackendRuntime),
# the offline demo recording (Contents/Resources/Demo/demo_capture.pcap) and the
# third-party notices and licence texts (Contents/Resources/NOTICE.md and LICENSES,
# with the bundled Python runtime's and packages' own licence files in
# LICENSES/third-party). Nothing refers back to this source folder, Homebrew or the
# Python virtual environment, so the finished app can be moved or copied anywhere.
#
# The offline demo is a synthetic test-card recording that
# tools/make_synthetic_captures.py generates during the build. To bundle another
# recording instead, set PALMCLIX_DEMO_CAPTURE=/path/to/recording.pcap; it is
# replayed with the packaged helper before it is bundled. Such an app contains
# that recording's photos: its zip is named …-PRIVATE-DEMO.zip, the build ends
# with a warning, and CI builds refuse the variable.
set -euo pipefail
DEMO_CHOICE="${PALMCLIX_DEMO_CAPTURE:-}"
if [[ -n "$DEMO_CHOICE" ]]; then
  if [[ -n "${CI:-}" ]]; then
    echo 'PALMCLIX_DEMO_CAPTURE is set in a CI build; published builds bundle only the synthetic demo.' >&2
    exit 1
  fi
  [[ -f "$DEMO_CHOICE" ]] || { echo "PALMCLIX_DEMO_CAPTURE is set but is not a file: $DEMO_CHOICE" >&2; exit 1; }
  DEMO_CHOICE="$(cd "$(dirname "$DEMO_CHOICE")" && pwd -P)/$(basename "$DEMO_CHOICE")"
fi
cd "$(dirname "$0")"
ROOT="$PWD"
VERSION="2.0.1"
BUILD_NUMBER="2001"
# The oldest macOS the app declares (LSMinimumSystemVersion): the system the
# release is built and tested on, raised below to whatever the bundled binaries need.
RELEASE_MIN_MACOS="15.0"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo 'PalmClix.app must be compiled on macOS (AppKit is unavailable elsewhere).' >&2
  exit 1
fi
command -v swift >/dev/null || { echo 'Swift missing: install Xcode Command Line Tools (xcode-select --install)' >&2; exit 1; }
for notice in NOTICE.md LICENSES/LGPL-2.1.txt LICENSES/OpenCV-demosaicing.txt LICENSES/Apache-2.0.txt \
              LICENSES/Python-incorporated-software.txt; do
  [[ -f "$ROOT/$notice" ]] || { echo "$notice is missing: the app must ship with its third-party notices." >&2; exit 1; }
done
command -v brew >/dev/null || { echo 'Homebrew missing: install from https://brew.sh' >&2; exit 1; }
if ! brew list --versions libusb >/dev/null 2>&1; then
  echo 'Installing USB library with Homebrew…'
  brew install libusb
fi
if [[ ! -x .venv/bin/python ]]; then
  ./setup_mac.sh
fi
.venv/bin/python -m pip install -q 'pyinstaller>=6,<7'

# SwiftPM caches absolute paths in .build; if this folder was moved since the
# last build, start clean instead of failing with "PCH was compiled with module
# cache path …".
if [[ -d .build && "$(cat .build/.palmclix_root 2>/dev/null || true)" != "$ROOT" ]]; then
  echo 'Source folder moved since the last build; clearing the old Swift build cache…'
  rm -rf .build
fi

LIBUSB="$(brew --prefix libusb)/lib/libusb-1.0.0.dylib"
[[ -f "$LIBUSB" ]] || { echo "Missing $LIBUSB" >&2; exit 1; }
LIBUSB="$(cd "$(dirname "$LIBUSB")" && pwd -P)/$(basename "$LIBUSB")"
# Which libusb release is bundled, so its LGPL source can be matched (NOTICE.md).
# Homebrew keeps each version in …/Cellar/libusb/<version>[_<revision>]/lib.
CELLAR_VERSION='/Cellar/libusb/([^/]+)/lib/[^/]+$'
RELEASE_NUMBER='^[0-9]+(\.[0-9]+)+$'
if [[ "$LIBUSB" =~ $CELLAR_VERSION ]]; then
  LIBUSB_VERSION="${BASH_REMATCH[1]}"
else
  LIBUSB_VERSION="$(brew list --versions libusb | awk '{ print $NF }')"
fi
LIBUSB_VERSION="${LIBUSB_VERSION%%_*}"
[[ "$LIBUSB_VERSION" =~ $RELEASE_NUMBER ]] || { echo "Cannot tell which libusb version $LIBUSB is." >&2; exit 1; }
echo "Bundling libusb $LIBUSB_VERSION ($LIBUSB)"

echo '1/5 Building the embedded USB/photo helper…'
# readline is left out: the helper never reads interactive input, and the build
# Python's readline module can link GNU Readline (GPL-3.0) into the app.
.venv/bin/python -m PyInstaller --noconfirm --clean --onedir --log-level WARN \
  --name palmclix_backend --contents-directory _internal \
  --paths "$ROOT" \
  --hidden-import decode_palmclix \
  --hidden-import sq905_decompress \
  --hidden-import bayer_demosaic \
  --exclude-module readline \
  --add-binary "$LIBUSB:." \
  --distpath "$ROOT/.build-app-dist" \
  --workpath "$ROOT/.build-app-work" \
  --specpath "$ROOT/.build-app-work" \
  "$ROOT/palmclix.py"
HELPER="$ROOT/.build-app-dist/palmclix_backend/palmclix_backend"
[[ -x "$HELPER" ]] || { echo 'PyInstaller helper missing.' >&2; exit 1; }
# Since 2.0.1 the helper needs no OpenCV, and with it no FFmpeg (GPL in OpenCV's macOS wheel).
# FFmpeg's own library names only: Pillow legitimately bundles libavif (AVIF images).
UNWANTED="$(find "$ROOT/.build-app-dist/palmclix_backend" \( -iname 'cv2*' -o -iname '*opencv*' \
  -o -iname 'libavcodec*' -o -iname 'libavformat*' -o -iname 'libavutil*' -o -iname 'libavdevice*' \
  -o -iname 'libavfilter*' -o -iname 'libswscale*' -o -iname 'libswresample*' -o -iname 'libpostproc*' \
  -o -iname 'libx264*' -o -iname 'libx265*' \) -print | sed -n '1,5p')"   # sed reads to the end: no SIGPIPE under pipefail
if [[ -n "$UNWANTED" ]]; then
  echo 'The helper bundles OpenCV or FFmpeg files, which PalmClix no longer uses:' >&2
  echo "$UNWANTED" >&2
  exit 1
fi

echo '2/5 Testing the bundled helper against recorded camera sessions…'
SMOKE="$(mktemp -d "${TMPDIR:-/tmp}/palmclix-offline.XXXXXX")"
trap 'rm -rf "$SMOKE"' EXIT
planned() {   # planned LOG KEY: a count from the catalog event of a replay log
  sed -n "s/^PALMCLIX_EVENT {\"event\": \"catalog\".*\"$2\": \([0-9][0-9]*\),.*/\1/p" "$1" | head -n 1
}
count() {     # count DIR PATTERN: files named PATTERN directly in DIR (0 when the replay made no DIR)
  if [[ -d "$1" ]]; then find "$1" -maxdepth 1 -type f -name "$2" | wc -l | tr -d ' '; else echo 0; fi
}
manifest() {  # manifest SESSION KEY: a manifest.json value (a list gives its length), or "missing"
  local value   # plutil reports a missing file or key on standard output
  if [[ -f "$1/manifest.json" ]] && value="$(plutil -extract "$2" raw -o - "$1/manifest.json" 2>/dev/null)"; then
    echo "$value"
  else
    echo missing
  fi
}
replay() {    # replay NAME CAPTURE ENTRIES PHOTOS SKIPPED (empty counts: as the replayed catalog plans)
  local name="$1" capture="$2" want_entries="$3" want_photos="$4" want_skipped="$5" session="$SMOKE/$1"
  local hq hs entries skipped failures
  "$HELPER" --simulate "$capture" --json-progress --output "$session" > "$session.log" 2>&1 || {
    cat "$session.log"; echo "Replay of $capture failed; app not assembled." >&2; exit 1; }
  [[ -n "$want_entries" ]] || want_entries="$(planned "$session.log" entries)"
  [[ -n "$want_photos" ]] || want_photos="$(planned "$session.log" photos)"
  [[ -n "$want_skipped" ]] || want_skipped="$(planned "$session.log" skipped_slots)"
  hq=$(count "$session/photos" 'P*_hq.png')
  hs=$(count "$session/photos" 'P*_hs.png')
  entries=$(count "$session/entries" 'E*.bin')
  skipped=$(manifest "$session" skipped_slots)
  failures=$(manifest "$session" decode_failures)
  if [[ -z "$want_photos" || "$want_photos" == 0 || "$hq" != "$want_photos" || "$hs" != "$want_photos" \
        || "$entries" != "$want_entries" || "$skipped" != "$want_skipped" || "$failures" != 0 ]]; then
    echo "Incomplete $name replay: entries=$entries hq=$hq hs=$hs skipped=$skipped decode failures=$failures" \
         "(expected ${want_entries:-?} entries, ${want_photos:-no} photos, ${want_skipped:-?} skipped); app not assembled." >&2
    exit 1
  fi
  [[ "$(manifest "$session" complete)" == true ]] || {
    echo "Replay $name: manifest not complete; app not assembled." >&2; exit 1; }
  echo "  $name: $want_entries entries, $want_photos photos, $want_skipped skipped slot(s)"
}
# Synthetic, non-personal recordings (always available). They stay in
# .build-app-work/synthetic, where the bare development binary finds the demo.
SYNTH="$ROOT/.build-app-work/synthetic"
rm -rf "$SYNTH"
.venv/bin/python -B "$ROOT/tools/make_synthetic_captures.py" "$SYNTH" > "$SMOKE/synthetic.log" 2>&1 || {
  cat "$SMOKE/synthetic.log"; echo 'Could not generate the synthetic recordings; app not assembled.' >&2; exit 1; }
for name in ten seven demo; do
  want_entries="$(plutil -extract "$name.entries" raw -o - "$SYNTH/expected.json")"
  want_photos="$(plutil -extract "$name.photos" raw -o - "$SYNTH/expected.json")"
  want_skipped="$(plutil -extract "$name.skipped" raw -o - "$SYNTH/expected.json")"
  replay "synthetic-$name" "$SYNTH/$name.pcap" "$want_entries" "$want_photos" "$want_skipped"
done
# The author's own XP recordings are not in the public repository. A checkout
# that has them replays them as well; they are never bundled.
if [[ -f "$ROOT/reference_capture.pcap" ]]; then
  replay private-ten "$ROOT/reference_capture.pcap" 10 10 0
fi
if [[ -f "$ROOT/tests/fixtures/seven_photo_capture.pcap" ]]; then
  replay private-seven "$ROOT/tests/fixtures/seven_photo_capture.pcap" 7 7 1
fi
DEMO="$SYNTH/demo.pcap"
if [[ -n "$DEMO_CHOICE" ]]; then
  replay chosen-demo "$DEMO_CHOICE" "" "" ""
  DEMO="$DEMO_CHOICE"
  echo "PALMCLIX_DEMO_CAPTURE is set: bundling $DEMO_CHOICE as the offline demo."
fi
"$HELPER" --forensics "$ROOT/tests/fixtures/after_power_loss_catalog.bin" > "$SMOKE/recovery_report.json" \
  || { echo 'Catalog analyser failed' >&2; exit 1; }
echo 'Recordings decoded correctly with the packaged helper.'

echo '3/5 Compiling the native Swift/AppKit interface…'
swift build -c release --product PalmClixMac
echo "$ROOT" > .build/.palmclix_root
BIN_DIR="$(swift build -c release --show-bin-path)"
EXE="$BIN_DIR/PalmClixMac"
[[ -x "$EXE" ]] || { echo 'Compiled Swift executable missing.' >&2; exit 1; }

echo '4/5 Assembling the self-contained application…'
APP="$ROOT/PalmClix.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/BackendRuntime" "$APP/Contents/Resources/Demo"
cp "$EXE" "$APP/Contents/MacOS/PalmClixMac"
# No debugging symbols: their debug map records where this Mac keeps the source folder.
strip -S "$APP/Contents/MacOS/PalmClixMac"
cp -R "$ROOT/Sources/PalmClix/Assets" "$APP/Contents/Resources/Assets"
rm -f "$APP/Contents/Resources/Assets/.DS_Store"
cp -R "$ROOT/.build-app-dist/palmclix_backend/." "$APP/Contents/Resources/BackendRuntime/"
cp "$DEMO" "$APP/Contents/Resources/Demo/demo_capture.pcap"
cp "$ROOT/NOTICE.md" "$APP/Contents/Resources/NOTICE.md"
cp -R "$ROOT/LICENSES" "$APP/Contents/Resources/LICENSES"
# The bundled Python runtime's and packages' own licence files (their licences ask
# binary copies to carry them; PyInstaller does not copy them), and libusb's version.
# LICENSES/Python-incorporated-software.txt must have a part for the bundled Python's
# minor version: without one a CI build stops here (other builds only warn).
echo '  licence files of the bundled Python runtime and packages (LICENSES/third-party):'
.venv/bin/python -B "$ROOT/tools/collect_licenses.py" "$APP/Contents/Resources/LICENSES/third-party" \
  -r "$ROOT/requirements.txt" --python-notices "$ROOT/LICENSES/Python-incorporated-software.txt" pyinstaller
cat > "$APP/Contents/Resources/LICENSES/libusb-version.txt" <<LIBUSB_NOTE
libusb $LIBUSB_VERSION

PalmClix's USB/photo helper loads libusb-1.0.0.dylib, unmodified, from Homebrew's
libusb $LIBUSB_VERSION package (Contents/Resources/BackendRuntime/_internal/).
License: GNU LGPL 2.1 or later (LGPL-2.1.txt in this folder).
Source code: https://github.com/libusb/libusb/releases/tag/v$LIBUSB_VERSION
LIBUSB_NOTE
find "$APP/Contents/Resources" -name .DS_Store -delete
if command -v iconutil >/dev/null && [[ -f "$ROOT/Artwork/PalmClix_icon_1024.png" ]]; then
  ICON_SET="$SMOKE/PalmClix.iconset"
  mkdir -p "$ICON_SET"
  for size in 16 32 128 256 512; do
    sips -s format png -z "$size" "$size" "$ROOT/Artwork/PalmClix_icon_1024.png" --out "$ICON_SET/icon_${size}x${size}.png" >/dev/null
    retina=$((size * 2))
    sips -s format png -z "$retina" "$retina" "$ROOT/Artwork/PalmClix_icon_1024.png" --out "$ICON_SET/icon_${size}x${size}@2x.png" >/dev/null
  done
  iconutil -c icns "$ICON_SET" -o "$APP/Contents/Resources/PalmClix.icns"
fi

# Minimum macOS: never lower than what a bundled binary needs (Homebrew's libusb and
# Python's libraries are built for the Mac that made them), so an older system
# refuses the app cleanly instead of failing inside the USB/photo helper.
version_key() { echo "$1" | awk -F. '{ printf "%05d%05d%05d\n", $1, $2, $3 }'; }
NEEDED_MACOS="$(find "$APP" -type f \( -perm -u+x -o -name '*.dylib' -o -name '*.so' \) -print0 \
  | { xargs -0 otool -l 2>/dev/null || true; } \
  | awk '$1 == "cmd" { cmd = $2 } (cmd == "LC_BUILD_VERSION" && $1 == "minos") || (cmd == "LC_VERSION_MIN_MACOSX" && $1 == "version") { print $2 }' \
  | sort -t. -k1,1n -k2,2n -k3,3n | tail -n 1)"
[[ -n "$NEEDED_MACOS" ]] || { echo 'Could not read the minimum macOS of the bundled binaries.' >&2; exit 1; }
THIS_MACOS="$(sw_vers -productVersion)"
MIN_MACOS="$RELEASE_MIN_MACOS"
if [[ "$(version_key "$THIS_MACOS")" < "$(version_key "$MIN_MACOS")" ]]; then
  MIN_MACOS="${THIS_MACOS%%.*}.0"   # built on an older Mac: it must still open there
fi
if [[ "$(version_key "$NEEDED_MACOS")" > "$(version_key "$MIN_MACOS")" ]]; then
  MIN_MACOS="$NEEDED_MACOS"
fi
echo "  minimum macOS $MIN_MACOS (the bundled binaries need $NEEDED_MACOS; this Mac runs $THIS_MACOS)"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>com.palmclix.revival</string>
  <key>CFBundleName</key><string>PalmClix</string>
  <key>CFBundleDisplayName</key><string>PalmClix</string>
  <key>CFBundleExecutable</key><string>PalmClixMac</string>
  <key>CFBundleIconFile</key><string>PalmClix.icns</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$BUILD_NUMBER</string>
  <key>LSMinimumSystemVersion</key><string>$MIN_MACOS</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>LSApplicationCategoryType</key><string>public.app-category.photography</string>
</dict></plist>
PLIST
chmod +x "$APP/Contents/MacOS/PalmClixMac" "$APP/Contents/Resources/BackendRuntime/palmclix_backend"

# Portability guard: no Mach-O file in the bundle may load a library from this
# Mac's Homebrew, Python or source folders.
if find "$APP" -type f \( -perm -u+x -o -name '*.dylib' -o -name '*.so' \) -print0 \
     | xargs -0 otool -L 2>/dev/null | grep -E '^[[:space:]]+(/opt/homebrew|/usr/local|/Users/)' ; then
  echo 'A bundled binary links to a library outside the app; refusing to ship a non-portable build.' >&2
  exit 1
fi
# Privacy guard: nothing in the bundle may record where this source folder is.
SOURCE_PATHS=("$ROOT")
[[ "$(pwd -P)" == "$ROOT" ]] || SOURCE_PATHS+=("$(pwd -P)")
for folder in "${SOURCE_PATHS[@]}"; do
  if LC_ALL=C grep -r -l -a -F "$folder/" "$APP"; then
    echo "The files above contain the path of this source folder ($folder); refusing to ship them." >&2
    exit 1
  fi
done
# Libraries of a Python installed in the home folder carry its path, and with it
# the user name; such a build is for this Mac only (CI's builds are the ones to share).
HOME_PATHS=""
if [[ -z "${CI:-}" && -n "${HOME:-}" && "$HOME" != / ]]; then
  HOME_PATHS="$(LC_ALL=C grep -r -l -a -F "$HOME/" "$APP" | sed "s#^$APP/##" || true)"
fi

# Local ad-hoc signing keeps the bundle intact when it is moved or copied.
# This is not Developer ID signing or Apple notarization.
echo '5/5 Applying local ad-hoc signature…'
codesign --force --deep --sign - --timestamp=none "$APP"
codesign --verify --deep --strict --verbose=1 "$APP"

mkdir -p "$ROOT/dist"
ZIP_SUFFIX=""
[[ -z "$DEMO_CHOICE" ]] || ZIP_SUFFIX="-PRIVATE-DEMO"   # a zip that must not be shared says so
ZIP="$ROOT/dist/PalmClix-$VERSION-macOS-$(uname -m)$ZIP_SUFFIX.zip"
rm -f "$ZIP"
ditto -c -k --sequesterRsrc --keepParent "$APP" "$ZIP"

cat <<EOF

PALMCLIX $VERSION CREATED SUCCESSFULLY:
  $APP
  $ZIP

Double-click PalmClix.app, or run: open "$APP"
The app is fully self-contained: drag it anywhere (Applications, Desktop, a USB
stick) and it keeps working without this folder.
This is a local, ad-hoc-signed build, not an Apple-notarized distribution.
EOF
if [[ -n "$HOME_PATHS" ]]; then
  cat <<EOF

NOTE: these bundled files contain the path of your home folder ($HOME),
usually from where Python is installed, so this build reveals your user name:
$(printf '%s\n' "$HOME_PATHS" | sed 's/^/  /')
Keep it for yourself; publish the builds that CI makes.
EOF
fi
if [[ -n "$DEMO_CHOICE" ]]; then
  cat >&2 <<EOF

WARNING: this build bundles your own recording as the offline demo:
  $DEMO_CHOICE
PalmClix.app and $(basename "$ZIP") contain that recording's photos.
Do not share them or attach them to a release. For a copy you can share,
build again without PALMCLIX_DEMO_CAPTURE (unset PALMCLIX_DEMO_CAPTURE).
EOF
fi
