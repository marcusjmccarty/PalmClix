# PalmClix

A revival of the original **PalmClix** keychain-camera software (MyDSC, 2002) for **macOS** and **Windows**. Originally the camera only worked with Windows XP. This brings back the original camera-shaped interface, frameless and squiggly as ever, and downloads photos over USB on modern computers.

| | macOS | Windows |
|---|---|---|
| App | Native Swift/AppKit | Python/Tk |
| Options live in | The menu bar (File · Edit · View · Go · Camera · Window) | A right-click menu on the camera (same menus) |
| Downloaded photos are kept in | `~/Library/Application Support/PalmClix` | `%LOCALAPPDATA%\PalmClix` |
| Requires | macOS 15 or later, Apple Silicon | Windows 10/11, 64-bit, plus a one-time WinUSB driver install |

Both apps share the same read-only USB and photo-decoding backend (`palmclix.py`, `decode_palmclix.py`, `bayer_demosaic.py` and `sq905_decompress.py`), which runs as a separate helper program inside each app.

## What's new in 2.0

- **Every picture mode whose data layout is known.** Compressed photos, 320×240, 352×288 and 176×144 photos and video clips are now downloaded and decoded, and catalog entries the original ignores (such as the mysterious `0x01` slot) are skipped. 1.x refused the whole download as soon as the camera held a compressed photo, a smaller photo or a clip. The original also reads 1024×768, 1156×868 and 160×120 photos and 160×120 clips, whose data layout is unconfirmed: the download stops at the first of those, keeps the photos before it and leaves the rest on the camera. So far only uncompressed 640×480 photos have been verified with a real camera; see [Supported camera](#supported-camera).
- **The Edit image button opens the original ImageProcess editor**: Brightness and Contrast (−100 to +100), High Quality or High Speed mode, Default and OK, with the original software's pixel arithmetic and a live preview on the thumbnails.
- **Nothing is written to your Pictures folder or Desktop until you click Save.** Downloaded photos stay inside PalmClix, and are still there the next time you open it. Save writes one folder that contains only the photos, named like the original (`Holiday001.png`, `Holiday002.png`, …), as PNG, JPEG or BMP.
- **Transfer** hands the selected photos to Preview on the Mac, or to your image viewer (File Explorer for several photos) on Windows.
- **Closer to the original:** the original tooltips, the red `<SELECT> 003` and `<PAGE> 01/03` read-outs, Select All for the current page, and a Photo Close-Up window on double-click.
- **Offline demo:** synthetic test pictures in every supported still format plus a video clip, no camera needed.
- **Safer downloads:** a new download asks before it replaces photos you have not saved. A failed download keeps the previous photos, an interrupted one keeps whatever arrived, and nothing is ever retried automatically.
- **macOS:** everything the app needs is inside `PalmClix.app`. It runs from any folder and keeps working if you move it while it is open.
- **Windows:** rebuilt on the 2.0 engine, with the same features as the Mac app.

## Download

Get the latest build from **[Releases](../../releases)**:

- **PalmClix-macOS.zip**: unzip, then move `PalmClix.app` to Applications (it also runs from any other folder). See *macOS security warning* below before the first launch.
- **PalmClix-Windows.zip**: unzip anywhere and run `PalmClix.exe` in the `PalmClix` folder (keep everything in that folder together). SmartScreen may warn about an unrecognized app; choose **More info → Run anyway**.

The **Source code (zip)** and **Source code (tar.gz)** files that GitHub adds to every release hold the same source code in two archive formats. You only need them if you want to build PalmClix yourself.

### macOS security warning ("could not verify … free from malware")

PalmClix isn't notarized by Apple: that requires a paid Apple Developer account. macOS therefore blocks the downloaded app, and the **Build PalmClix.app.command** script from the source download, the first time you open them. You only have to allow each one once:

1. Double-click the app (or the `.command` file) and click **Done** (or **OK**) on the warning.
2. Open **System Settings → Privacy & Security** and scroll down to the Security section.
3. Next to *"PalmClix" was blocked…*, click **Open Anyway** and confirm with your password or Touch ID.

Or remove the download quarantine flag in Terminal:

```bash
xattr -dr com.apple.quarantine /Applications/PalmClix.app
xattr -dr com.apple.quarantine ~/Downloads/PalmClix-2.0.1   # the unzipped source folder
```

On macOS 14 and earlier you can instead right-click the item and choose **Open**. macOS 15 removed that shortcut.

### Windows: one-time USB driver

libusb needs the generic WinUSB driver bound to the camera:

1. Plug in the camera and run [Zadig](https://zadig.akeo.ie).
2. **Options → List All Devices**, then select the device with USB ID **2770 9120**.
3. Choose **WinUSB** and click **Install / Replace Driver**.

This affects only that camera. To undo it, uninstall the device in Device Manager.

## Using it

| Camera button | Action | Mac | Windows |
|---|---|---|---|
| Download (camera) | Download the camera's photos into PalmClix | ⌘D | Ctrl+D |
| Transfer (picture on a screen) | Open the selected photos in Preview (Mac) or your image viewer (Windows) | ⌘T | Ctrl+T |
| Save (floppy disk) | Save photos into a new folder | ⌘S | Ctrl+S |
| Select All (small grid) | Select or deselect the photos on this page | ⌥⌘A | Ctrl+Alt+A |
| Edit image (small button right of the grid) | Brightness, contrast and quality | ⌘E | Ctrl+E |
| ◀ ▶ | Previous / next page (12 photos per page) | ⌘[ ⌘] | Ctrl+[ Ctrl+] |
| – / ✕ / ? | Minimize / quit / about | ⌘M ⌘Q | Ctrl+M Alt+F4 |

Click a thumbnail to select it. Double-click one to open it in **Photo Close-Up** (⌘Y / Ctrl+Y opens the first selected photo), where ← and → show the previous and next photo and ⌘= ⌘- ⌘0 (Ctrl+= Ctrl+- Ctrl+0) zoom in, zoom out and show the actual size. **Select All Photos** (⌘A / Ctrl+A) and **Deselect All** (⇧⌘A / Ctrl+Shift+A) are in the Edit menu. Drag the camera body to move the window.

**Transfer** writes the selected photos, with the current Edit image settings, to a temporary folder and opens them: in Preview on the Mac; on Windows, a single photo opens in your image viewer and several open as a folder in File Explorer. These are temporary copies, so use **Save** to keep photos.

Everything else is in the **menu bar** on the Mac and in the **right-click menu** on Windows, including **Download Offline Demo** (⇧⌘D / Ctrl+Shift+D), **Show Last Saved Folder** (⇧⌘R / Ctrl+Shift+R), **Copy Diagnostics**, **Show Diagnostics Log**, **Check Camera Connection** (⌘K / Ctrl+K), **Verify USB Access…**, the **Recovery Lab** and, on Windows, **USB Driver Help (Zadig)…**.

### Edit image

**Edit image** opens the original ImageProcess editor: Brightness and Contrast sliders from −100 to +100, **High Quality Mode** or **High Speed Mode**, **Default** and **OK**. As in the original, the settings apply to every photo, and you don't need to select anything first. The thumbnails (and an open Photo Close-Up) follow the sliders as you move them. **OK** keeps the settings, **Default** resets the controls to 0 / 0 / High Quality, and closing the window (or Esc) cancels. Saved and transferred photos use the current settings; the downloaded data itself never changes.

### Saving photos

Click **Save** and type a name, for example `Holiday`. Choose where to save, **Save selected photos** or **Save all photos**, and **PNG (lossless)**, **JPEG** or **BMP (original format)**. PalmClix creates a folder named `Holiday` there containing `Holiday001.png`, `Holiday002.png`, …

As in the original, the photo number is appended automatically. When the name ends in something other than a letter, a space separates the number: the suggested name, `PalmClix` and the download date (for example `PalmClix 2026-11-28`), gives `PalmClix 2026-11-28 001.png`. If files with those names already exist, PalmClix asks once before overwriting them. **Show Last Saved Folder** shows the folder you saved to last.

### Where your photos are

Downloaded photos are kept inside PalmClix, in `~/Library/Application Support/PalmClix` on macOS and `%LOCALAPPDATA%\PalmClix` on Windows. Save writes copies, so the photos stay in PalmClix until a new download replaces them. If some photos have not been saved yet, or the library holds data that the gallery cannot show (such as a photo that could not be decoded, or a Recovery Lab candidate), PalmClix asks before replacing them. Downloading never deletes anything from the camera.

### Offline demo

**Download Offline Demo** (⇧⌘D / Ctrl+Shift+D) replays a synthetic USB recording that comes with the app: color test cards (color bars, a gray ramp, a hue sweep and simple shapes) in every supported still format, plus a short two-frame video clip, ten pictures in all. It needs no camera and sends nothing over USB, so you can try every feature without one. The demo photos replace the photos in PalmClix like a real download does, and PalmClix asks first if some have not been saved.

## Upgrading from 1.x

- Folders created by 1.x imports (`Pictures/PalmClix_<date>_<id>` with `Raw`, `Photos` and `Protocol` inside, or wherever you sent your imports) are left untouched. 2.0 neither shows nor deletes them.
- The Output Format, Color Processing and Import Folder options are gone. You choose the format when you save, and Edit image chooses the quality, brightness and contrast. The v0.4 Legacy look is no longer offered.
- Opening photos in Preview or your image viewer moved from the small button right of the grid (⌘O / Ctrl+O) to the **Transfer** button between Download and Save (⌘T / Ctrl+T; on Windows, Ctrl+O still works too). The small button now opens **Edit image** (⌘E / Ctrl+E), and the About TWAIN item is gone.
- **Import Offline Demo** is now **Download Offline Demo**. The grid button now selects the current page; ⌘A / Ctrl+A still selects every photo.
- Scripts that call the command-line backend must drop `--format` and `--profile`, which were removed. `--output` now receives a session folder and must be new or empty.

## Supported camera

USB ID `2770:9120` (SQ905 chipset), model response `09 05 01 19`. PalmClix reads the camera's catalog the way the original software does:

| Catalog marker | Pictures | Status |
|---|---|---|
| `0x56` | 640×480 | Verified with a real camera: PalmClix 1.x downloaded these, and 2.0 sends the same USB commands for them |
| `0x76` | 640×480, compressed | Decoder ported from libgphoto2, bit-identical to its C code on test data; not yet tried with a real camera |
| `0x43` / `0x63` | 320×240 / compressed | libgphoto2's layout; not yet tried with a real camera |
| `0x41` / `0x61`, `0x42` / `0x62` | 352×288, 176×144 (raw / compressed, used by other SQ905 cameras) | libgphoto2's layout; not yet tried with a real camera |
| `0x53`, `0x52`, `0x72` | Video clips (320×240, 352×288, 176×144 frames) | Each frame becomes a photo marked with the original AVI badge; not yet tried with a real camera |
| `0x01` and other markers the original ignores | — | Skipped, as the original software does |
| `0x4a`, `0x6a`, `0x5a`, `0x7a`, `0x51`, `0x71`, `0x73` | Modes of other SQ905 cameras whose data layout is unconfirmed | Photos before such an entry are downloaded; the rest stay on the camera, and PalmClix says how many |

If a download ever looks wrong for one of the untried modes, the camera's raw data is kept in the download's session folder (`entries/`) and can be decoded again later with `--decode-session`.

The camera stores photos like a tape, so PalmClix reads them in order. It never sends erase, firmware or webcam commands. It does use a register-release command found in both successful XP recordings. Back up irreplaceable photos before experimenting.

### Color processing

Both quality modes demosaic the camera's raw data with OpenCV's algorithms (High Quality with VNG, High Speed with bilinear interpolation), which `bayer_demosaic.py` reimplements in NumPy with byte-identical results, and then apply the **DSC-matched** color model, a quadratic fit to ten original Windows DSC BMP/raw pairs. In leave-one-photo-out tests it cut mean per-channel error from 16.84 to 8.20 (0–255 scale); see `COLOR_VALIDATION.json`. This is an empirical approximation of the proprietary pipeline. Brightness and contrast from Edit image use the original software's exact arithmetic on top of it.

### The mysterious eighth photograph

After a power loss, the camera catalog showed eight occupied slots: an unexplained `0x01` record plus seven stills. Windows XP also transferred only seven. The original software skips `0x01` entries, and so does PalmClix. The opt-in **Recovery Lab** (Camera menu) performs one bounded extra-stream read after the seven photos have been received, and only on that exact catalog. It is experimental and not a recovery guarantee; see [RECOVERY_LAB.md](RECOVERY_LAB.md).

## Troubleshooting

- **Camera not found:** make sure no other program has the camera, such as a virtual machine with USB passthrough (for example Windows XP in UTM) or Wine. On Windows, install the WinUSB driver with Zadig (see above). **Check Camera Connection** and **Verify USB Access…** in the Camera menu test the connection without asking the camera for photos.
- **USB interface busy:** close other programs that use the camera. A lock also prevents two PalmClix transfers at once.
- **A transfer failed:** PalmClix never retries on its own. Photos received before the error are kept and shown, and the camera still holds everything. Unplug and reconnect the camera before trying again.
- **Logs:** **Copy Diagnostics** (Edit menu) and **Show Diagnostics Log** (View menu) give PalmClix's recent log, and each download also writes `app_session.log` into its session folder. A download that failed before any photo arrived leaves no session folder; it writes `last_failed_download.log` into the PalmClix library folder instead (see [Where your photos are](#where-your-photos-are)). If the Windows app cannot start, it writes `%TEMP%\PalmClix-crash.log`. These logs contain folder paths from your computer, which can include your user name, so review them before posting them in an issue.

## Building from source

**macOS** (Homebrew, Python 3, Xcode Command Line Tools):

```bash
./setup_mac.sh
./build_app.sh        # or double-click "Build PalmClix.app.command"
open PalmClix.app
```

`build_app.sh` packages the USB/photo helper with its own Python and libusb, generates synthetic camera recordings with `tools/make_synthetic_captures.py` and replays them through the packaged helper, bundles the synthetic offline demo, refuses to finish if any bundled binary links to a library outside the app, and applies an ad-hoc signature (not Apple notarization). It also writes `dist/PalmClix-2.0.1-macOS-arm64.zip`. Afterwards, run `tools/check_portable.sh` to test a moved copy of the finished app: signature, demo replay, self-test and interface rendering. The app runs on the macOS version it was built on and later.

To bundle a USB recording of your own as the offline demo instead, run `PALMCLIX_DEMO_CAPTURE=/path/to/recording.pcap ./build_app.sh`. The app then contains that recording's photos, so think twice before sharing it.

Running the scripts from Terminal as shown avoids the Gatekeeper warning entirely. Double-clicking **Build PalmClix.app.command** works too, but needs the one-time **Open Anyway** step described above.

**Windows** (Python 3.12 x64 and 7-Zip on PATH):

```powershell
powershell -ExecutionPolicy Bypass -File windows\build_windows.ps1
windows\dist\PalmClix\PalmClix.exe
```

The script downloads libusb 1.0.27, runs the unit tests and builds `PalmClix.exe` and `palmclix_backend.exe` with PyInstaller. It then replays the synthetic recordings through the packaged helper, runs the app's self-test, compares its ImageProcess tables with the Python reference and renders the camera window. Finally it adds the synthetic offline demo, `NOTICE.md`, `LICENSES` and `README.txt` and writes `PalmClix-Windows.zip`. As on the Mac, setting `PALMCLIX_DEMO_CAPTURE` bundles a recording of your own as the demo instead.

**Run the Windows UI from source**: `pip install -r requirements.txt`, then `python windows/palmclix_win.py`. For development it also starts on macOS and Linux, without the cut-out camera shape, and there it keeps its photos and settings in `~/.palmclix-windows-dev`, apart from the Mac app's library.

GitHub Actions (`.github/workflows/build.yml`) runs on every push to `main` and on pull requests. It checks that no recordings, photos or local helper files are tracked and that all version numbers agree, runs the unit tests, and replays the synthetic recordings through the command line. It then builds both apps. Each build stops if `LICENSES/Python-incorporated-software.txt` has no notices for the minor version of the Python it bundles; builds made outside CI only warn. The Mac build gets a launch check, the moved-copy check above and a comparison of the Swift and Python ImageProcess tables. The Windows build runs the checks of `windows\build_windows.ps1` and is then launched for a screenshot and shape test. Pushing a `v*` tag publishes a release named after the version, with both zips and `RELEASE_NOTES.md` as its description.

### Command-line backend

From the source folder, with the Python environment that `setup_mac.sh` creates (`source .venv/bin/activate`) or any Python with `requirements.txt` installed:

```bash
python palmclix.py --inspect                 # USB descriptors only
python palmclix.py --usb-status              # read configuration, change nothing
python palmclix.py --ready-check             # claim and release the interface, no photo commands
python palmclix.py --download auto --i-accept-experimental-usb --output ~/Pictures/PalmClix-session
python palmclix.py --decode-session ~/Pictures/PalmClix-session --rebuild    # decode the photos again
python palmclix.py --catalog sample_allocation_catalog.bin                   # download plan for a catalog
python palmclix.py --forensics tests/fixtures/after_power_loss_catalog.bin
```

Offline replay of a USB recording, here the synthetic ones:

```bash
python tools/make_synthetic_captures.py /tmp/palmclix-captures
python palmclix.py --simulate /tmp/palmclix-captures/demo.pcap --json-progress --output /tmp/palmclix-demo
```

`--output` must be a new or empty folder. It receives a session folder:

```
manifest.json          what was downloaded: entries, photos, skipped slots, errors
catalog.bin            the camera's 16 KB catalog, exactly as read
entries/E001.bin …     each catalog entry's bytes, exactly as the camera sent them
photos/P001_hq.png …   decoded photos, High Quality (VNG)
photos/P001_hs.png …   decoded photos, High Speed (bilinear)
recovery/              only after a Recovery Lab probe
```

`--download auto` takes every photo the catalog lists; `--download N` also works but N must match that count. With `--json-progress`, progress is printed as `PALMCLIX_EVENT {json}` lines. The 1.x options `--format` and `--profile` were removed: a session always holds both quality versions as PNG, and the apps choose the format when you save.

### Tests

```bash
python -m unittest discover -s tests
```

The tests need no camera and no private data. `tests/synthetic_camera.py` and `tests/sq905_encoder.py` build synthetic USB recordings in every supported catalog format, and `tests/recordings.py` supplies synthetic ten- and seven-photo sessions. A maintainer's private recordings of real photos are used automatically when they are present in a local checkout, and they are never in the repository (`.gitignore` excludes `*.pcap`). `tests/test_windows_app.py` checks the Windows app's logic without opening a window.

## Credits and notices

- The compressed-photo decoder (`sq905_decompress.py`) is a Python port of libgphoto2's [SQ905 driver](https://github.com/gphoto/libgphoto2/tree/master/camlibs/sq905) code, © 2003 Theodore Kilgore, and is licensed under the GNU LGPL 2.1 or later ([LICENSES/LGPL-2.1.txt](LICENSES/LGPL-2.1.txt)). The test-only encoder `tests/sq905_encoder.py` is derived from the same code under the same license. The SQ905 protocol and catalog formats were cross-checked against libgphoto2's driver and the original software.
- Both apps bundle [libusb](https://libusb.info) (LGPL-2.1), unmodified.
- `bayer_demosaic.py` is a NumPy translation of OpenCV's Bayer demosaicing (`modules/imgproc/src/demosaicing.cpp`) under OpenCV's BSD-style license and the Apache License 2.0 ([LICENSES/OpenCV-demosaicing.txt](LICENSES/OpenCV-demosaicing.txt), [LICENSES/Apache-2.0.txt](LICENSES/Apache-2.0.txt)). Since 2.0.1 the apps do not include OpenCV itself.
- The color model is an empirical fit to the original software's output, not a copy of its proprietary `SQDLL.dll`. The ImageProcess editor reproduces that DLL's brightness and contrast arithmetic; no SQDLL code is included.
- [NOTICE.md](NOTICE.md) lists these and the other bundled components (the Python runtime, NumPy, Pillow, PyUSB, PyInstaller) and their licenses. Both apps include `NOTICE.md` and the `LICENSES` folder.
- **The camera-interface artwork is from the original PalmClix software and remains the property of its respective owners.** It is included only to preserve the look of this discontinued product. Rights holders who want it removed can open an issue.
- PalmClix is a trademark of its respective owner. This project is not affiliated with or endorsed by the original manufacturer.
