#!/bin/bash
# Public-repository guards, run by CI on every push and pull request.
#
#   tools/check_public_repo.sh
#
# They check what git is about to publish, the index, so run this script
# yourself after `git add` and before `git push`: CI can only report a problem
# once the commit is already public. It fails when the index holds private USB
# recordings, photos, decoded camera sessions, local helper files, symbolic
# links, unexpected binary files or home-folder paths, when a part removed in
# 2.0 is back, or when the version numbers disagree (and, on a tag build, when
# the tag is not v<version>).
set -euo pipefail
cd "$(dirname "$0")/.."

# File names are read NUL-separated, so git never quotes or escapes them: a
# name with accents, curly quotes, tabs or backslashes is checked as written.
tracked() { git ls-files -z | tr '\0' '\n'; }

if [ -e Sources/PalmClix/Backend ] || [ -n "$(git ls-files -- Sources/PalmClix/Backend)" ]; then
  echo "::error::Sources/PalmClix/Backend is back; the app embeds the packaged helper instead"; exit 1
fi
if git grep --cached -n 'Bundle.module' -- Sources/PalmClix; then
  echo "::error::Bundle.module is back; AppPaths finds the app's files inside PalmClix.app"; exit 1
fi
if tracked | grep -Ei '\.(pcap|pcapng|bmp|pgm)$|(^|/)(reference_bmps|reference_raw|palmclix_output)(/|$)|(^|/)P[0-9]{3}_h[qs]\.png$|(^|/)E[0-9]{3}\.bin$|SOURCE_SHA256|(^|/)(Debug|Rebuild) PalmClix\.command$'; then
  echo "::error::Private recordings, photos, decoded camera sessions or local helper files are tracked"; exit 1
fi
if git ls-files -s -z | tr '\0' '\n' | grep -E '^120000 '; then
  echo "::error::Symbolic links are tracked (a link stores its target, a path on the computer that made it)"; exit 1
fi
# Binary files (as git classifies them): only the artwork and the two public catalogs.
if git ls-files --eol -z | tr '\0' '\n' | awk -F '\t' '$1 ~ /^i\/-text/' | cut -f 2- \
     | grep -vE '^(Artwork/PalmClix_icon_1024\.png|Sources/PalmClix/Assets/[A-Za-z0-9_]+\.png|sample_allocation_catalog\.bin|tests/fixtures/after_power_loss_catalog\.bin)$'; then
  echo "::error::Unexpected binary files are tracked; only the artwork and the two public catalogs may be"; exit 1
fi
# Home-folder paths in tracked text (a user name after macOS's /Users, Linux's
# /home or Windows's C:\Users), apart from placeholders and the CI runner's account.
if git grep --cached -nIoiE '/(Users|home)/[A-Za-z0-9._-]+/|[A-Za-z]:[\\/]+Users[\\/]+[A-Za-z0-9._-]+' \
     | grep -viE ':(/(Users|home)/(x|someone|runner|Shared|you|username)/|[A-Za-z]:[\\/]+Users[\\/]+(x|someone|runner|Public|you|username))$'; then
  echo "::error::A tracked file contains a home-folder path"; exit 1
fi

v=$(sed -n "s/^APP_VERSION = '\([0-9.]*\)'$/\1/p" palmclix.py)
if [ -z "$v" ]; then echo "::error::APP_VERSION not found in palmclix.py"; exit 1; fi
echo "PalmClix version $v"
if ! grep -q "^VERSION=\"$v\"$" build_app.sh; then
  echo "::error::build_app.sh VERSION is not $v"; exit 1
fi
if ! grep -qF "static let version = \"$v\"" Sources/PalmClix/AppController.swift; then
  echo "::error::AppController.swift version is not $v"; exit 1
fi
wv=$(grep -hoE "^APP_VERSION = [\"'][0-9.]+[\"']" windows/*.py | sed -E "s/^APP_VERSION = [\"']([0-9.]+)[\"']$/\1/" | sort -u)
if [ "$wv" != "$v" ]; then
  echo "::error::Windows APP_VERSION is '$wv', expected $v"; exit 1
fi
IFS=. read -r major minor patch <<< "$v"
for field in filevers prodvers; do
  if ! grep -Eq "$field=\($major, *$minor, *$patch, *0\)" windows/version_info.txt; then
    echo "::error::windows/version_info.txt $field is not ($major, $minor, $patch, 0)"; exit 1
  fi
done
for field in FileVersion ProductVersion; do
  if ! grep -qF "'$field', '$v'" windows/version_info.txt; then
    echo "::error::windows/version_info.txt $field is not $v"; exit 1
  fi
done
if ! grep -qF "$v" windows/README-Windows.txt; then
  echo "::error::windows/README-Windows.txt does not mention version $v"; exit 1
fi
ref="${GITHUB_REF:-}"
if [[ "$ref" == refs/tags/v* && "${ref#refs/tags/v}" != "$v" ]]; then
  echo "::error::Tag ${ref#refs/tags/} does not match APP_VERSION $v"; exit 1
fi
echo 'Public repository guards passed.'
