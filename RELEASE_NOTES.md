# PalmClix 2.0.0

PalmClix 2.0 brings both apps, macOS and Windows, closer to the original software: it now also downloads compressed photos, smaller photos and video clips, adds the original ImageProcess editor, and no longer creates folders on its own.

## What changed

- **Downloads work with every picture mode whose data layout is known.** Compressed photos, 320×240, 352×288 and 176×144 photos and video clips are downloaded and decoded, and catalog entries the original ignores (such as `0x01`) are skipped. 1.x refused the whole download as soon as the camera held a compressed photo, a smaller photo or a clip, so only the original Windows software could read such a camera. The original also reads 1024×768, 1156×868 and 160×120 photos and 160×120 clips, whose data layout is unconfirmed: PalmClix stops at the first of those, keeps the photos before it and leaves the rest on the camera ([Supported camera](https://github.com/marcusjmccarty/PalmClix#supported-camera)).
- **Edit image** (the small button right of the grid) opens the original ImageProcess editor instead of Preview or your image viewer: Brightness, Contrast, High Quality / High Speed, Default and OK, with a live preview.
- **No automatic folders.** Downloads stay in PalmClix until a new download replaces them, and nothing is written to your Pictures folder or Desktop until you click Save. Save makes one folder that contains only the photos (`Holiday001.png`, `Holiday002.png`, …), as PNG, JPEG or BMP.
- **Transfer** hands the selected photos to Preview on macOS. On Windows it opens a single photo in your image viewer, or a folder holding several in File Explorer.
- **Closer to the original:** the original tooltips, the `<SELECT>` and `<PAGE>` read-outs, Select All for the current page, and Photo Close-Up on double-click.
- **Safer replacing:** a new download asks first if the photos in PalmClix have not all been saved. A failed download keeps the previous photos, an interrupted one keeps whatever arrived, and nothing is retried automatically.
- **Offline demo:** Download Offline Demo plays synthetic test pictures in every supported still format plus a video clip. No camera is needed.
- **macOS:** PalmClix.app carries everything it needs. Move it anywhere, even while it is open.
- **Windows:** rebuilt on the same 2.0 engine, with the same features and dialogs.

## Downloads

- `PalmClix-macOS.zip`: Apple Silicon, macOS 15 or later. Ad-hoc signed, not notarized: the first time you open it, macOS says it could not verify PalmClix. Open **System Settings → Privacy & Security** and click **Open Anyway** ([README](https://github.com/marcusjmccarty/PalmClix#download)).
- `PalmClix-Windows.zip`: 64-bit Windows 10/11. Unsigned: when SmartScreen warns, choose **More info → Run anyway**. The camera needs a one-time WinUSB driver install with Zadig ([README](https://github.com/marcusjmccarty/PalmClix#windows-one-time-usb-driver)).

## Upgrading from 1.x

- Your 1.x import folders (`Pictures/PalmClix_<date>_<id>`) are left untouched. 2.0 neither shows nor deletes them.
- Opening photos in Preview or your image viewer moved from the small button right of the grid (⌘O / Ctrl+O) to the **Transfer** button between Download and Save (⌘T / Ctrl+T). The small button now opens **Edit image** (⌘E / Ctrl+E).
- **Import Offline Demo** is now **Download Offline Demo**, and the grid button selects the photos on the current page.
- The Output Format, Color Processing and Import Folder options and the Legacy look are gone. You choose the format when you save.
- Command-line backend: `--format` and `--profile` were removed. `--output` must be a new or empty folder and receives a session folder, and `--decode-session` decodes a session again.

## Verified

- The compressed-photo decoder matches libgphoto2's C implementation bit for bit on synthetic data, for all four picture sizes.
- The ImageProcess tables match the original SQDLL.dll routines (brightness, then contrast). The Mac app, the Windows app and the Python reference produce identical tables, and CI compares them on every build.
- For uncompressed 640×480 photos, the USB command sequence is unchanged from 1.x. Replays of two Windows XP USB recordings of a real PalmClix (10 and 7 photos; private, not published) pass, and their photos decode identically to 1.x's color processing.
- Every CI build replays synthetic recordings (every supported still format plus a video clip) through the packaged USB/photo helper and runs the app's self-test. The Mac build is also checked from a moved copy.

## Not yet verified on the camera itself

- Downloads of compressed photos, of 320×240, 352×288 and 176×144 photos and of video clips follow the original software and libgphoto2 but have not been tried with a real camera.
- For clips, libgphoto2 re-opens the camera's data register before each clip, while PalmClix (like the recorded XP sessions) opens it once per download. If a clip download ever fails, a USBPcap recording of the XP software downloading the same clip would settle it.
- The Windows app's live USB downloads have not been tried with a real camera yet.
- Color processing is an empirical approximation of the original, as in 1.x.

## Credits

The compressed-photo decoder is a port of libgphoto2's SQ905 code (© 2003 Theodore Kilgore, LGPL-2.1-or-later), and both apps bundle libusb (LGPL-2.1), unmodified. Both zips include `NOTICE.md` and the `LICENSES` folder.
