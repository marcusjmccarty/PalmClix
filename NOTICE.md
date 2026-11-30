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

## Bayer demosaicing (BSD-3-Clause and Apache-2.0)

- **File:** `bayer_demosaic.py`, which is built into the USB/photo helper of
  both apps. It turns the camera's raw mosaic into color (VNG for High
  Quality, bilinear for High Speed) and gives exactly the images that OpenCV's
  `cvtColor` gave in PalmClix 2.0.0. Since 2.0.1 the apps include neither
  OpenCV nor the FFmpeg libraries its packages bundled (a GPL build on macOS,
  an LGPL build on Windows).
- **Derived from:** OpenCV's `modules/imgproc/src/demosaicing.cpp`
  (https://github.com/opencv/opencv), functions `Bayer2RGB_` and
  `Bayer2RGB_VNG_8u`, translated from C++ to Python and NumPy by the
  PalmClix contributors in 2026.
- **Copyright:** © 2000-2008 Intel Corporation; © 2009-2010 Willow Garage
  Inc.; © 2014 Itseez Inc.; © 2002 MD-Mathematische Dienste GmbH (the
  original Bayer conversion code, by Dirk Schaefer); and the other OpenCV
  contributors.
- **License:** the two BSD-style licenses in the header of OpenCV's
  `demosaicing.cpp` (OpenCV's own, and MD-Mathematische Dienste's for the
  original Bayer code), reproduced in `LICENSES/OpenCV-demosaicing.txt`.
  OpenCV's later changes are under the Apache License, version 2.0:
  `LICENSES/Apache-2.0.txt`.

## Runtime components bundled by PyInstaller

The USB/photo helper inside both apps (`palmclix_backend`) and the Windows
interface (`PalmClix.exe`) are packaged with PyInstaller. Together they
include:

- **Python**: Python Software Foundation License. Python also contains or
  links code from other projects, each under its own license, among them
  OpenSSL (`ssl`, `hashlib`), Expat (XML), libmpdec (`decimal`), libffi
  (`ctypes`), zlib, bzip2, XZ Utils and Zstandard (compression), HACL* (hash
  functions), mimalloc, the Mersenne Twister (`random`), SipHash and David
  Gay's `dtoa.c`. `LICENSES/Python-incorporated-software.txt` holds their
  notices, mostly from Python's license page
  (https://docs.python.org/3/license.html), for the Pythons of the published
  builds: 3.15 on macOS, 3.12 on Windows. The exceptions are bzip2 and XZ
  Utils. On Windows, bzip2's license is in Python's own LICENSE.txt; on
  macOS, Python uses the system's bzip2, which the app does not include. XZ
  Utils' liblzma needs no notice: it is in the public domain in the xz 5.2
  of Python's Windows build and under 0BSD in the newer xz on macOS.
- **NumPy**: BSD-3-Clause. NumPy's binary packages also bundle libraries such
  as OpenBLAS, each under its own license (https://numpy.org).
- **Pillow**: MIT-CMU. Its binary packages also bundle image libraries such as
  libjpeg-turbo, libpng, zlib and FreeType, each under its own license, which
  Pillow's `LICENSE` lists (https://python-pillow.org).
- **PyUSB**: BSD-3-Clause (https://github.com/pyusb/pyusb).
- **Tcl/Tk**, through Python's `tkinter` (Windows app only): the Tcl/Tk
  license, a BSD-style license (https://www.tcl-lang.org).
- **PyInstaller**: the bootloader and its loader modules are under
  GPL-2.0-or-later with the PyInstaller bootloader exception, which places no
  restrictions on distributing the programs bundled with it. The run-time
  hooks embedded in these programs, from PyInstaller and from
  pyinstaller-hooks-contrib (for PyUSB), are under Apache-2.0
  (`LICENSES/Apache-2.0.txt`; https://pyinstaller.org).

Each build contains the versions installed on the machine that made it;
`requirements.txt` gives the minimum versions of the Python packages. Each
build also copies these projects' own license files into the app's
`LICENSES/third-party` folder. Python's cover only Python itself (on Windows,
also bzip2, libffi, OpenSSL and Tcl/Tk); the notices of the other code it
incorporates are in `LICENSES/Python-incorporated-software.txt`, except for
XZ Utils, which needs none.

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
