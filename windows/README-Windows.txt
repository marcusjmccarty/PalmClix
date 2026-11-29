PalmClix for Windows 2.0.1
==========================

The original PalmClix keychain camera software (MyDSC, 2002), rebuilt for
modern Windows (Windows 10 and 11, 64-bit).

START
  Unzip PalmClix-Windows.zip, then double-click PalmClix.exe in the PalmClix
  folder. Keep palmclix_backend.exe and the _internal and Demo folders next
  to it.
  Windows SmartScreen may warn that the app is unrecognized because it is not
  code-signed. Choose "More info" > "Run anyway".

ONE-TIME USB DRIVER SETUP
  Windows needs a generic USB driver before PalmClix can talk to the camera.
  1. Plug in the camera.
  2. Download Zadig from https://zadig.akeo.ie and run it.
  3. Options > List All Devices, then pick the device with USB ID 2770 9120.
  4. Choose "WinUSB" and click Install / Replace Driver.
  This replaces the original XP driver for that camera only. To undo it,
  uninstall the device in Device Manager.

USING IT
  Camera button (Ctrl+D)     Download every photo on the camera into
                             PalmClix: 640x480 and smaller photos, compressed
                             ones and video-clip frames (marked AVI). Slots
                             the original software ignores are skipped.
                             Nothing is ever erased from the camera.
  Screen button (Ctrl+T)     Transfer: open the selected photos, one in your
                             image viewer, several as a folder in File
                             Explorer. These are temporary copies; use Save
                             to keep photos. (Ctrl+O works too.)
  Disk button (Ctrl+S)       Save: type a name, choose the folder, "Save
                             selected photos" or "Save all photos", and PNG,
                             JPEG or BMP. "Holiday" creates the folder Holiday
                             with Holiday001.png, Holiday002.png ...; after a
                             digit a space is added ("PalmClix 2026-11-28
                             001.png").
  Grid button (Ctrl+Alt+A)   Select / deselect the photos on THIS page.
                             Ctrl+A selects every photo, Ctrl+Shift+A none.
                             Click a photo to select or deselect it.
  Edit button (Ctrl+E)       The original ImageProcess dialog (the small
                             button right of the grid): Brightness and
                             Contrast -100..+100, High Quality / High Speed,
                             Default, OK. Applies to every photo, previewed
                             live; the close box or Esc cancels.
  Arrows (Ctrl+[ / Ctrl+])   Previous / next page (also Page Up / Page Down)
  - / X / ? buttons          Minimize / quit / About
  Double-click a photo       Photo close-up (also Ctrl+Y): zoom with Ctrl+=,
                             Ctrl+- and Ctrl+0, Left / Right for the previous
                             or next photo, Esc to close it.
  Drag the camera body to move it.

  RIGHT-CLICK anywhere on the camera for every other option:
    File    Download Photos, Download Offline Demo (Ctrl+Shift+D), Save
            Photos, Transfer Photos, Show Last Saved Folder (Ctrl+Shift+R)
    Edit    Select All Photos, Select Page, Deselect All, Edit Image,
            Photo Close-Up, Copy Diagnostics
    View    Zoom In / Zoom Out / Actual Size (Photo close-up),
            Show Diagnostics Log
    Go      Previous / Next / First / Last Page
    Camera  Check Camera Connection, Verify USB Access, Recovery Lab,
            USB Driver Help (Zadig)
    Window  Minimize, Center on Screen

WHERE YOUR PHOTOS ARE
  Nothing is written to your Pictures folder until you click Save, and Save
  writes copies. PalmClix keeps the latest download, including the camera's
  raw data, in %LOCALAPPDATA%\PalmClix\Sessions until a new download
  replaces it, and it asks first if any photos have not been saved yet.

OFFLINE DEMO
  Right-click > File > Download Offline Demo replays a USB recording that
  comes with the app (Demo\demo_capture.pcap) without a camera. It is
  synthetic: colour test cards in every supported still picture mode plus a
  short two-frame video clip. It contains no real photographs.

UPGRADING FROM 1.1
  Photos imported by PalmClix 1.1 stay where they are, in
  Pictures\PalmClix_<date>_<id>; PalmClix 2.0 neither shows nor changes them.
  The 1.1 settings for output format, colour processing, the import folder
  and the demo recording are no longer used; a JPEG output format becomes
  the default Save format.

CREDITS AND LICENCES
  The compressed-photo decoder in palmclix_backend.exe is a Python port of
  libgphoto2's SQ905 driver code, (c) 2003 Theodore Kilgore, licensed under
  the GNU LGPL 2.1 or later. libusb-1.0.dll (libusb 1.0.27, (c) 2001 Johannes
  Erdfelt and other libusb authors) is included unmodified under the GNU LGPL
  2.1 or later. The colour conversion is a NumPy translation of OpenCV's
  demosaicing code (OpenCV's BSD-style licence and the Apache License 2.0).
  The LICENSES folder next to PalmClix.exe holds these licence texts and, in
  LICENSES\third-party, the licence files of Python and the Python packages
  in the _internal folder (Pillow, NumPy, PyUSB) and of PyInstaller, whose
  bootloader starts both programs.
  NOTICE.md, also next to PalmClix.exe, describes these third-party
  components. The source code, with everything needed to rebuild these
  programs, is at
  https://github.com/marcusjmccarty/PalmClix
  The camera-interface artwork is from the original PalmClix software and
  remains the property of its respective owners. PalmClix is a trademark of
  its respective owner; this project is not affiliated with or endorsed by
  the original manufacturer.

Back up irreplaceable photos first. The camera protocol was reverse
engineered from Windows XP USB recordings; no erase command is ever sent.
