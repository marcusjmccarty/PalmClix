# Recovery Lab: searching for the eighth photograph

## What we can establish

After battery reset, PalmClix indicated `18/26`. The saved allocation catalog contains eight occupied 16-byte records, with the first marker `0x01` and the next seven `0x56`. Its first address-like range is `0x0A8000`–`0x13AFFF`. The following record is `0x56`, and record nine begins with `0x00` (end marker).

The Windows XP USB recording of that session (private, not published) contains only seven 307,200-byte image streams. **No eighth image is available to reconstruct offline from this recording.** We cannot establish whether the anomalous record is deleted, invalid, hidden, or otherwise inaccessible. The original Windows software skips marker `0x01` without reading anything for it, and PalmClix 2.0 does the same during a normal download.

Offline report (zero camera interaction), run from the source folder with the Python environment described under *Command-line backend* in the [README](README.md):

```bash
python palmclix.py --forensics tests/fixtures/after_power_loss_catalog.bin
```

## Advanced extra-stream probe (physically untested)

**Warning:** This deliberately goes beyond the proven seven-image transfer sequence. The camera may stall, time out, require reconnecting or lose access to the current session. Do not run with irreplaceable photographs. Back up first: download and save the photos normally, or with the original Windows XP software. Do not repeat the probe after timeout. It does not erase memory or attempt writes, but a read command beyond a proprietary device's normal stream still has unknown effects.

The probe only runs on the exact verified catalog above (slot 1 = `0x01` with the recorded allocation bounds, slots 2–8 = uncompressed `0x56`, end marker at slot 9). On any other catalog PalmClix refuses before the image stream is opened.

**App:** Camera → Recovery Lab: Experimental Extra Frame… (in the menu bar on macOS, in the right-click menu on Windows) → **Enable for Next Live Download** → Download (⌘D / Ctrl+D). The opt-in applies only to the next live download and is never the default. The result stays in PalmClix's library, in the session's `recovery` folder: `~/Library/Application Support/PalmClix/Sessions/<session>/recovery/` on macOS, `%LOCALAPPDATA%\PalmClix\Sessions\<session>\recovery\` on Windows. PalmClix asks before a later download replaces a session that holds a candidate.

**Terminal alternative** (the output folder must be new or empty; in Windows PowerShell, type the command on one line):

```bash
python palmclix.py --download auto \
  --output "$HOME/Pictures/PalmClix_SingleRecoveryTest" \
  --i-accept-experimental-usb \
  --probe-extra-frame --i-accept-experimental-probe --verbose
```

The seven recognized photographs are received first. PalmClix then attempts to read at most one additional 307,200-byte stream via the already observed bulk-read command type, with a 2.5-second timeout per USB chunk. It cannot seek directly to catalog slot 1. All results are reported in `recovery/probe_report.json`; a full, nontrivial stream that is not identical to a known photo (if returned) is saved as `recovery/EXPERIMENTAL_extra_stream.pgm`, with a decoded preview `recovery/EXPERIMENTAL_extra_stream.png`. **This is an unverified candidate, not proof of recovery.** It is never shown as a trusted eighth photo.

To re-decode the candidate yourself without reconnecting the camera, run this Python code from the source folder (for a candidate stored by the app, use its `recovery` folder in the library instead):

```python
from pathlib import Path
from PIL import Image
from decode_palmclix import convert_raw

p = Path.home() / "Pictures/PalmClix_SingleRecoveryTest/recovery/EXPERIMENTAL_extra_stream.pgm"
Image.fromarray(convert_raw(p), "RGB").save(p.with_name("EXPERIMENTAL_extra_stream_manual.png"))
```

We explicitly do **not** change catalog marker `0x01` to `0x56`, modify the camera's memory map, attempt destructive camera commands, or claim that a hypothetical extra stream necessarily belongs to the unknown slot.
