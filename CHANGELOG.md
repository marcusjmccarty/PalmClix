# Changelog

## 2.0.2 — Python's license notices
- `LICENSES/Python-incorporated-software.txt` is new and ships with both apps. Python contains or links code from other projects, among them OpenSSL, Expat, libmpdec, libffi, zlib, mimalloc, HACL* and Zstandard. The file reproduces their notices, mostly from Python's license page, for the Pythons of the published builds: 3.15 in the macOS app and 3.12 in the Windows app. `NOTICE.md` points to it.
- `tools/collect_licenses.py --python-notices` checks that the file covers the Python a build bundles, and both builds run it. In CI a build stops when the file has no part for its Python's minor version. A different bugfix release of a covered version, or any build outside CI, only warns.
- The photo and USB code is unchanged from 2.0.1.

## 2.0.1 — Without OpenCV
- Photos are demosaiced by `bayer_demosaic.py`, a NumPy translation of the OpenCV code that 2.0.0 used (VNG for High Quality, bilinear for High Speed). Its output is byte-identical to OpenCV's: `tests/test_bayer_demosaic.py` compares it with recorded OpenCV 5.0 results, and replays of the private XP recordings give the same photos as 2.0.0.
- Both apps no longer bundle OpenCV, so neither carries FFmpeg any more (a GPL build on macOS, an LGPL build on Windows), and both downloads are smaller. `build_app.sh` stops if the helper ever bundles OpenCV or FFmpeg files again.
- `NOTICE.md` and `LICENSES` describe the demosaicing code's origin (OpenCV's BSD-style license and the Apache License 2.0). The GPL-3.0 and LGPL-3.0 texts, which only FFmpeg needed, are gone.

## 2.0.0 — Back to the original
- Both apps read the camera catalog the way the original software does. Compressed (`0x76`/`0x63`), 320×240 (`0x43`), other SQ905 sizes (`0x41`/`0x61`/`0x42`/`0x62`) and video clips (`0x53`/`0x52`/`0x72`) are downloaded and decoded. Markers the original ignores (such as `0x01`) are skipped wherever they appear, and the download stops before formats whose data layout is unconfirmed. 1.x aborted the whole import on any of these. Only `0x56` has been verified with a real camera so far.
- The Edit image button opens the original ImageProcess editor (Brightness, Contrast, High Quality / High Speed, Default, OK) with the original DLL's pixel arithmetic and a live thumbnail preview. Its settings apply to every photo.
- Downloads stay inside the app (macOS: `~/Library/Application Support/PalmClix`, Windows: `%LOCALAPPDATA%\PalmClix`) until a new download replaces them. Save writes copies into one folder of photos named like the original (`Holiday001.png` …) as PNG, JPEG or BMP. The automatic `PalmClix_<date>_<id>/{Raw,Photos,Protocol}` folders are gone; 1.x folders are left untouched.
- Original details restored: tooltips, the `<SELECT>`/`<PAGE>` read-outs, Select All for the current page, Photo Close-Up on double-click, and a Transfer button that hands the selected photos to Preview (macOS) or to the image viewer or File Explorer (Windows).
- A new download asks before replacing photos that have not been saved. A failed download keeps the previous photos, an interrupted one keeps whatever arrived, and nothing is ever retried automatically.
- Download Offline Demo (formerly Import Offline Demo) replays a synthetic test-picture recording that is generated at build time and ships with both apps.
- macOS: portable bundle. SwiftPM `Bundle.module` is gone (its hard-coded build path tied the app to its build folder); artwork, helper and demo all load from inside the app.
- Windows: ported to the 2.0 engine and interface: app library, ImageProcess and Save dialogs, Transfer, Photo Close-Up and the new right-click menus.
- Backend and command line: each download is a session folder (`manifest.json`, `catalog.bin`, `entries/`, `photos/P001_hq.png` and `P001_hs.png` …) instead of `Raw`/`Photos`/`Protocol`. `--format` and `--profile` are removed, `--decode-session` (with `--rebuild`) is new, and the JSON progress events are redesigned. 1.1.0's Windows fixes are kept.
- The Recovery Lab probe only runs on the exact verified catalog.
- Tests run without private data, using synthetic recordings. CI checks that no recordings or photos are tracked, replays synthetic recordings through both packaged apps and publishes releases with these release notes.
- The compressed-photo decoder is ported from libgphoto2 (LGPL-2.1-or-later). `NOTICE.md` (third-party notices) and the `LICENSES` folder (the GNU license texts) are new and ship with both apps.

## 1.1.0 — Windows version and frameless interface
- **New: PalmClix for Windows** (Python/Tk). Frameless camera-shaped window, right-click menus, Ctrl shortcuts, same USB backend.
- macOS: Import Studio window removed. All its options are now in the menu bar (File, Edit, View, Go, Camera, Window).
- macOS: the window frame is gone. The camera artwork is the window, and you drag its body to move it.
- Download imports directly. Save copies selected photos. The progress bar on the camera fills during transfers.
- Fixed: the Preview button now opens every selected photo explicitly in Preview and reports moved or missing files instead of failing silently.
- Backend: Windows file locking, a bundled libusb-1.0.dll and a fallback for volumes without hard-link support.
- The offline demo asks for a .pcap recording when none is bundled.

## 1.0.0 — Final local-build release
- DSC-matched nonlinear 10-photo color profile; retain v0.4 legacy profile.
- Recovery Lab: catalog diagnostics and opt-in extra-stream forensic probe.
- Connection readiness check and inter-process camera lock.
- Updated GUI controls, logs and manifests, preserving original artwork and working protocol.
- Expanded replay and regression suite for seven- and ten-photo sessions.

## 0.4 RC1
- Import Studio, progress and export options, last-good gallery and safe imports.

## 0.3
- Locally buildable portable macOS .app.

## 0.2.2
- Seven-photo catalog variant after battery power loss.
