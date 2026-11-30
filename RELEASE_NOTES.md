# PalmClix 2.0.2

PalmClix 2.0.2 adds the license notices of the code that Python brings into both apps. The apps themselves work exactly as in 2.0.1. For everything 2.0 brings, see the [2.0.0 release notes](https://github.com/marcusjmccarty/PalmClix/releases/tag/v2.0.0).

## What changed

- **Notices for the code inside Python.** Both apps carry a Python runtime: in the USB/photo helper, and on Windows also in `PalmClix.exe`. Python contains or links code from other projects, such as OpenSSL, Expat, libmpdec, libffi, zlib, mimalloc, HACL* and Zstandard, each under its own license. The new `LICENSES/Python-incorporated-software.txt` reproduces their notices, mostly from Python's own [license page](https://docs.python.org/3/license.html), for the Pythons in these downloads: Python 3.15 in the macOS app and Python 3.12 in the Windows app. `NOTICE.md` points to it.
- **Builds check those notices.** A CI build now stops if that file has no notices for the Python version it bundles, for example once GitHub's Mac build machines move to Python 3.16. A newer bugfix release of a covered version (3.15.3, say) only gives a warning, since those rarely change the notices.

## Downloads

- `PalmClix-macOS.zip`: Apple Silicon, macOS 15 or later. Ad-hoc signed, not notarized: the first time you open it, macOS says it could not verify PalmClix. Open **System Settings → Privacy & Security** and click **Open Anyway** ([README](https://github.com/marcusjmccarty/PalmClix#download)).
- `PalmClix-Windows.zip`: 64-bit Windows 10/11. Unsigned: when SmartScreen warns, choose **More info → Run anyway**. The camera needs a one-time WinUSB driver install with Zadig ([README](https://github.com/marcusjmccarty/PalmClix#windows-one-time-usb-driver)).

Upgrading from 2.0.0 or 2.0.1: replace the app. The photos kept in PalmClix stay where they are.

## Verified

- Since 2.0.1, only license files, build checks, tests, documentation and version numbers have changed. The photo and USB code is the same.
- Every CI build replays synthetic recordings through the packaged USB/photo helper and runs both apps' self-tests. The Mac build stops if the helper bundles any OpenCV or FFmpeg file, and both builds stop if `LICENSES/Python-incorporated-software.txt` has no notices for their Python.

## Not yet verified on the camera itself

- Downloads of compressed photos, of 320×240, 352×288 and 176×144 photos and of video clips follow the original software and libgphoto2 but have not been tried with a real camera.
- For clips, libgphoto2 re-opens the camera's data register before each clip, while PalmClix (like the recorded XP sessions) opens it once per download. If a clip download ever fails, a USBPcap recording of the XP software downloading the same clip would settle it.
- The Windows app's live USB downloads have not been tried with a real camera yet.
- Color processing is an empirical approximation of the original, as in 1.x.

## Credits

The compressed-photo decoder is a port of libgphoto2's SQ905 code (© 2003 Theodore Kilgore, LGPL-2.1-or-later), and both apps bundle libusb (LGPL-2.1), unmodified. The color conversion is a translation of OpenCV's demosaicing code (OpenCV's BSD-style license and the Apache License 2.0). Both zips include `NOTICE.md` and the `LICENSES` folder, which now also holds the notices of the code inside Python.
