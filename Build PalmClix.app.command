#!/bin/bash
set -e
cd "$(dirname "$0")"
printf '\nPALMCLIX FOR MAC 2.0 — LOCAL APP BUILDER\n\n'
printf 'This compiles Swift and bundles the USB/photo helper on this Mac.\n'
printf 'It does NOT connect to the physical camera.\n\n'
./setup_mac.sh
./build_app.sh
printf '\nDone. PalmClix.app is self-contained: drag it to Applications (or anywhere else).\n'
open -R "$PWD/PalmClix.app"
