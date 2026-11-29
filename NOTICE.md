# Third-party notices

PalmClix contains or bundles the third-party material listed below. Each part
is used under its own license. This file covers third-party material only.

Project home: https://github.com/marcusjmccarty/PalmClix

Both apps include a copy of this file and of the `LICENSES` folder: on macOS
in `PalmClix.app/Contents/Resources/`, on Windows next to `PalmClix.exe`.

## SQ905 compressed-photo decoder (LGPL-2.1-or-later)

- **Files:** `sq905_decompress.py`, which is built into the USB/photo helper
  of both apps, and `tests/sq905_encoder.py`, which only the tests use and
  which is not part of the apps.
- **Derived from:** libgphoto2's SQ905 camera driver
  (https://github.com/gphoto/libgphoto2/tree/master/camlibs/sq905):
  `decode_panel()` and `sq_decompress()` in `postprocess.c`, and
  `sq_preprocess()` in `sq905.c`.
- **Copyright:** © 2003 Theodore Kilgore (the C code);
  © 2026 the PalmClix contributors (the Python translation).
- **Changes:** translated from C to Python in 2026. The decoder follows the C
  code exactly. The test encoder runs `decode_panel()` in reverse to build
  test data.
- **License:** GNU Lesser General Public License, version 2.1 or (at your
  option) any later version. The full text is in `LICENSES/LGPL-2.1.txt`.
- **Source code:** both files are in the repository above. The *Source code*
  archives attached to each release contain the exact files that release was
  built from. To run a modified decoder, edit `sq905_decompress.py` and build
  the app again (see *Building from source* in the README on the project
  home page).

## libusb (LGPL-2.1-or-later)

- **Use:** the USB helper of both apps loads libusb as a separate, unmodified
  shared library.
  - macOS: `libusb-1.0.0.dylib`, copied from Homebrew's `libusb` package on
    the Mac that builds the app, in
    `PalmClix.app/Contents/Resources/BackendRuntime/_internal/`.
  - Windows: `libusb-1.0.dll` (64-bit) from the official libusb 1.0.27
    release, in the `_internal` folder next to `PalmClix.exe`.
- **Copyright:** © 2001 Johannes Erdfelt and the other libusb authors listed in
  libusb's `AUTHORS` file.
- **License:** GNU Lesser General Public License, version 2.1 or (at your
  option) any later version. The full text is in `LICENSES/LGPL-2.1.txt`.
- **Source code:** https://github.com/libusb/libusb (every version is tagged,
  for example `v1.0.27`, and its release page has the source archives).

## Runtime components bundled by PyInstaller

The USB/photo helper inside both apps (`palmclix_backend`) and the Windows
interface (`PalmClix.exe`) are packaged with PyInstaller. Together they
include:

- **Python**: Python Software Foundation License. Python's license page also
  lists the licenses of the libraries Python itself bundles
  (https://docs.python.org/3/license.html).
- **NumPy**: BSD-3-Clause. NumPy's binary packages also bundle libraries such
  as OpenBLAS, each under its own license (https://numpy.org).
- **OpenCV** (the `opencv-python` package): Apache-2.0 for OpenCV and MIT for
  the packaging. Its binary packages also bundle FFmpeg and other libraries,
  which the package's `LICENSE-3RD-PARTY.txt` lists
  (https://github.com/opencv/opencv-python). The FFmpeg build differs between
  the two apps. Windows: OpenCV's own FFmpeg build without GPL components
  (`opencv_videoio_ffmpeg…_64.dll`), under the LGPL-2.1-or-later. macOS: an
  FFmpeg built with GPL options, under the GPL-3.0-or-later; see the next
  section.
- **Pillow**: MIT-CMU. Its binary packages also bundle image libraries such as
  libjpeg-turbo, libpng, zlib and FreeType, each under its own license, which
  Pillow's `LICENSE` lists (https://python-pillow.org).
- **PyUSB**: BSD-3-Clause (https://github.com/pyusb/pyusb).
- **Tcl/Tk**, through Python's `tkinter` (Windows app only): the Tcl/Tk
  license, a BSD-style license (https://www.tcl-lang.org).
- **PyInstaller bootloader**: GPL-2.0-or-later with the PyInstaller bootloader
  exception, which places no restrictions on distributing the programs bundled
  with it (https://pyinstaller.org).

Each build contains the versions installed on the machine that made it;
`requirements.txt` gives the minimum versions of the Python packages. Each
project's own license files name its copyright holders and the libraries it
bundles.

## FFmpeg in the macOS app (GPL-3.0-or-later)

- **Use:** on macOS, OpenCV links FFmpeg's libraries (`libavcodec`,
  `libavformat`, `libavutil`, `libswscale` and the libraries they load), so
  the `opencv-python` package bundles them, and the macOS app carries them
  inside `PalmClix.app/Contents/Resources/BackendRuntime/_internal/`.
  PalmClix uses only OpenCV's image functions, not its video functions.
- **License:** this FFmpeg is configured with `--enable-gpl --enable-version3`,
  and its libraries report "GPL version 3 or later": GNU General Public
  License, version 3 or (at your option) any later version. The full text is
  in `LICENSES/GPL-3.0.txt`. The package's `LICENSE-3RD-PARTY.txt` gives
  FFmpeg's license as the LGPL 2.1, which is not true of these macOS
  libraries.
- **Included with it:** x264, x265, postproc, Rubber Band and vid.stab
  (GPL-2.0-or-later); libraries under the LGPL-3.0-or-later
  (`LICENSES/LGPL-3.0.txt`), for example GMP, Nettle, libidn2 and
  libunistring, which are also available under the GPL-2.0-or-later; GnuTLS
  and other libraries under the LGPL-2.1-or-later (`LICENSES/LGPL-2.1.txt`);
  SRT and ZeroMQ (MPL-2.0); and libraries under permissive licenses.
- **Source code:** FFmpeg: https://ffmpeg.org/releases/. The libraries'
  built-in configuration names the FFmpeg version and Homebrew build they
  come from (for example `--prefix=/opt/homebrew/Cellar/ffmpeg/7.1.1_3`).
  Homebrew's build recipe, with its options and dependencies, is
  https://github.com/Homebrew/homebrew-core/blob/master/Formula/f/ffmpeg.rb
  (its history holds the recipes of earlier versions). x264:
  https://code.videolan.org/videolan/x264. x265:
  https://bitbucket.org/multicoreware/x265_git. The other libraries' sources
  are linked from their Homebrew formulae (https://formulae.brew.sh).

## The original PalmClix software

- No code from the original Windows software (MyDSC, ToyCam.dll, SQDLL.dll) is
  included. The color processing is an empirical fit to that software's output
  (see `COLOR_VALIDATION.json` in the repository). The ImageProcess editor
  reproduces the brightness and contrast arithmetic of SQDLL.dll.
- **The camera-interface artwork is from the original PalmClix software and
  remains the property of its respective owners.** It is included only to
  preserve the look of this discontinued product. Rights holders who want it
  removed can open an issue.
- PalmClix is a trademark of its respective owner. This project is not
  affiliated with or endorsed by the original manufacturer.
