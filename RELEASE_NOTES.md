# PalmClix 2.0.1

PalmClix 2.0.1 removes OpenCV from both apps. Photos come out exactly as in 2.0.0, byte for byte, and everything else is unchanged. For everything 2.0 brings, see the [2.0.0 release notes](https://github.com/marcusjmccarty/PalmClix/releases/tag/v2.0.0).

## What changed

- **Color conversion without OpenCV.** Turning the camera's raw data into color (VNG for High Quality, bilinear for High Speed) is now done by PalmClix's own `bayer_demosaic.py`, a NumPy translation of the OpenCV code that 2.0.0 used. It produces the same bytes as OpenCV.
- **No more FFmpeg.** OpenCV's packages bundled FFmpeg, which PalmClix never used: a GPL-licensed build (with x264 and x265) on macOS and an LGPL build on Windows. With OpenCV gone neither app carries it, and both downloads are smaller. `NOTICE.md` and the `LICENSES` folder are updated to match.

## Downloads

- `PalmClix-macOS.zip`: Apple Silicon, macOS 15 or later. Ad-hoc signed, not notarized: the first time you open it, macOS says it could not verify PalmClix. Open **System Settings → Privacy & Security** and click **Open Anyway** ([README](https://github.com/marcusjmccarty/PalmClix#download)).
- `PalmClix-Windows.zip`: 64-bit Windows 10/11. Unsigned: when SmartScreen warns, choose **More info → Run anyway**. The camera needs a one-time WinUSB driver install with Zadig ([README](https://github.com/marcusjmccarty/PalmClix#windows-one-time-usb-driver)).

Upgrading from 2.0.0: replace the app. The photos kept in PalmClix stay where they are.

## Verified

- `bayer_demosaic.py` matches OpenCV 5.0's `cvtColor` byte for byte on nearly 900,000 test images: every Bayer layout, sizes from 3×3 to 640×480, and random, extreme and smooth content. CI checks recorded OpenCV results on every build.
- Replays of two Windows XP USB recordings of a real PalmClix (10 and 7 photos; private, not published) give byte-identical photos in 2.0.0 and 2.0.1.
- Every CI build replays synthetic recordings through the packaged USB/photo helper and runs both apps' self-tests. The Mac build stops if the helper bundles any OpenCV or FFmpeg file.

## Not yet verified on the camera itself

- Downloads of compressed photos, of 320×240, 352×288 and 176×144 photos and of video clips follow the original software and libgphoto2 but have not been tried with a real camera.
- For clips, libgphoto2 re-opens the camera's data register before each clip, while PalmClix (like the recorded XP sessions) opens it once per download. If a clip download ever fails, a USBPcap recording of the XP software downloading the same clip would settle it.
- The Windows app's live USB downloads have not been tried with a real camera yet.
- Color processing is an empirical approximation of the original, as in 1.x.

## Credits

The compressed-photo decoder is a port of libgphoto2's SQ905 code (© 2003 Theodore Kilgore, LGPL-2.1-or-later), and both apps bundle libusb (LGPL-2.1), unmodified. The color conversion is a translation of OpenCV's demosaicing code (OpenCV's BSD-style license and the Apache License 2.0). Both zips include `NOTICE.md` and the `LICENSES` folder.
