"""PalmClix for Windows 2.0: everything that needs neither Tk nor Win32.

palmclix_win.py is the Tk front end; this module holds the logic it shares
with the tests and the hidden verification flags, so all of it runs headless
on Windows, macOS and Linux:

* paths, settings.json (with the 1.1 migration) and the photo library
  (%LOCALAPPDATA%\\PalmClix\\Sessions\\<id>.partial -> <id>);
* manifest.json loading (schema palmclix-session/2, written by palmclix.py),
  app_state.json (which photos were saved) and what a new download replaces;
* the gallery, LCD and status-line wording of the Mac app;
* the backend's PALMCLIX_EVENT lines, the progress bar and failure texts;
* the original Image Process tone tables (SQDLL.dll), written without numpy
  and tested bit-identical to decode_palmclix;
* Save naming, Windows file-name rules and the PNG / JPEG / MyDSC-BMP writers;
* the PIL compositor that draws the camera-shaped window.

Standard library and Pillow only. Never import tkinter, numpy, cv2, usb,
palmclix or decode_palmclix here: the packaged PalmClix.exe excludes them.
"""
from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import math
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

APP_VERSION = "2.0.0"
IS_WINDOWS = os.name == "nt"

# ---------------------------------------------------------------------------
# Where things are

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    # PyInstaller onedir build: dist\PalmClix\PalmClix.exe + _internal\ (= sys._MEIPASS).
    BUNDLE = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    APP_DIR = Path(sys.executable).parent
    REPO = None
    ASSETS = BUNDLE / "Assets"
    ICON_PNG = BUNDLE / "Artwork" / "PalmClix_icon_1024.png"
else:
    REPO = Path(__file__).resolve().parent.parent
    APP_DIR = REPO
    ASSETS = REPO / "Sources" / "PalmClix" / "Assets"
    ICON_PNG = REPO / "Artwork" / "PalmClix_icon_1024.png"

# Development runs on macOS / Linux keep their own library and settings here,
# never in ~/Library/Application Support/PalmClix (the Mac app's library).
DEV_HOME = Path.home() / ".palmclix-windows-dev"


def _environment(environ):
    return os.environ if environ is None else environ


def library_root(environ=None) -> Path:
    """%LOCALAPPDATA%\\PalmClix, or $PALMCLIX_LIBRARY_ROOT (tests, CI)."""
    env = _environment(environ)
    custom = env.get("PALMCLIX_LIBRARY_ROOT")
    if custom:
        return Path(os.path.expanduser(custom))
    if IS_WINDOWS:
        local = env.get("LOCALAPPDATA")
        return (Path(local) if local else Path.home() / "AppData" / "Local") / "PalmClix"
    return DEV_HOME


def settings_path(environ=None) -> Path:
    """%APPDATA%\\PalmClix\\settings.json (as in 1.1), or $PALMCLIX_SETTINGS."""
    env = _environment(environ)
    custom = env.get("PALMCLIX_SETTINGS")
    if custom:
        return Path(os.path.expanduser(custom))
    if IS_WINDOWS:
        roaming = env.get("APPDATA")
        return (Path(roaming) if roaming else Path.home() / "AppData" / "Roaming") / "PalmClix" / "settings.json"
    return DEV_HOME / "settings.json"


def temp_folder() -> Path:
    return Path(os.environ.get("TEMP") or tempfile.gettempdir())


def crash_log_path() -> Path:
    return temp_folder() / "PalmClix-crash.log"


def diagnostics_log_path() -> Path:
    return temp_folder() / "PalmClix Diagnostics.log"


def transfer_root() -> Path:
    return temp_folder() / "PalmClix Transfer"


def backend_command(args, python=None) -> list:
    """The USB/photo helper: palmclix_backend.exe next to PalmClix.exe, or palmclix.py from source."""
    if FROZEN:
        helper = APP_DIR / ("palmclix_backend.exe" if IS_WINDOWS else "palmclix_backend")
        return [str(helper), *map(str, args)]
    return [python or sys.executable, str(REPO / "palmclix.py"), *map(str, args)]


def backend_environment() -> dict:
    env = dict(os.environ)
    env.update(PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    return env


def popen_flags() -> dict:
    """No console window for the console-subsystem helper on Windows."""
    if IS_WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def start_backend(command, cwd):
    """Starts a long backend run; stdout and stderr arrive merged, line by line, as UTF-8."""
    return subprocess.Popen(command, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                            bufsize=1, env=backend_environment(), **popen_flags())


def run_backend_quick(args, timeout=60) -> tuple:
    """(exit code, output) of a short helper call such as --inspect; the code is None
    when the helper could not be started or did not finish in time."""
    try:
        result = subprocess.run(backend_command(args), stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=timeout,
                                cwd=str(temp_folder()), env=backend_environment(), **popen_flags())
    except subprocess.TimeoutExpired:
        return None, f"The USB helper did not answer within {timeout} seconds."
    except OSError as exc:
        return None, f"The USB helper could not be started: {exc}"
    return result.returncode, (result.stdout + result.stderr).strip()


def backend_problem():
    """(title, detail) when the helper cannot be started at all, else None."""
    if FROZEN:
        helper = Path(backend_command([])[0])
        if not helper.is_file():
            return ("USB helper missing",
                    f"{helper.name} was not found next to PalmClix.exe. Extract the whole "
                    "PalmClix-Windows.zip (PalmClix.exe, palmclix_backend.exe and the _internal "
                    "folder) and check that your antivirus has not quarantined palmclix_backend.exe.")
        return None
    if not (REPO / "palmclix.py").is_file():
        return ("Backend missing", "The USB helper palmclix.py could not be found next to the PalmClix sources.")
    return None


def demo_capture(environ=None):
    """The offline demo recording: Demo\\demo_capture.pcap next to PalmClix.exe.

    From source: $PALMCLIX_DEMO_CAPTURE, else the synthetic demo a build wrote
    (windows/build/synthetic/demo.pcap, or the Mac build's .build-app-work copy).
    """
    if FROZEN:
        bundled = APP_DIR / "Demo" / "demo_capture.pcap"
        return bundled if bundled.is_file() else None
    custom = _environment(environ).get("PALMCLIX_DEMO_CAPTURE")
    if custom and Path(custom).is_file():
        return Path(custom)
    for candidate in (REPO / "windows" / "build" / "synthetic" / "demo.pcap",
                      REPO / ".build-app-work" / "synthetic" / "demo.pcap"):
        if candidate.is_file():
            return candidate
    return None


# ---------------------------------------------------------------------------
# Small file helpers


TEMPORARY_PREFIX, TEMPORARY_SUFFIX = ".palmclix-", ".tmp"
# tempfile puts 8 random characters between them: '.palmclix-k3x9_q2a.tmp'.
TEMPORARY_NAME_LENGTH = len(TEMPORARY_PREFIX) + 8 + len(TEMPORARY_SUFFIX)


def atomic_write_bytes(path, data: bytes):
    """Write via a temporary file in the same folder, then rename over path."""
    path = Path(path)
    fd, temporary = tempfile.mkstemp(prefix=TEMPORARY_PREFIX, suffix=TEMPORARY_SUFFIX, dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        with contextlib.suppress(OSError):
            os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(path, (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8"))


def rename_with_retry(source, target, attempts=10, delay=0.2):
    """Rename a folder, retrying briefly while Windows still holds a file in it open
    (Explorer thumbnails, antivirus). A filesystem retry only: no USB is involved."""
    for attempt in range(attempts):
        try:
            os.rename(source, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)


def integer(value):
    """An int from a JSON number or numeric string, else None (booleans are not numbers)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------------------
# Image Process tone tables (spec 1.3), exactly as SQDLL.dll computes them:
# brightness first, then contrast, folded into one 256-entry table applied to
# every R, G and B byte. Double arithmetic on float32-rounded gain and offset.

SETTING_MIN, SETTING_MAX = -100, 100
LUT_CHECK_VALUES = (-100, -50, -1, 0, 1, 37, 50, 100)
IDENTITY = list(range(256))


def _float32(value: float) -> float:
    return struct.unpack("<f", struct.pack("<f", value))[0]


_CONTRAST_STEP = _float32(0.01)


def clamp_setting(value) -> int:
    return max(SETTING_MIN, min(SETTING_MAX, int(value)))


def round_setting(value) -> int:
    """A slider position rounded half away from zero, clamped to -100...100."""
    value = float(value)
    return clamp_setting(math.copysign(math.floor(abs(value) + 0.5), value))


def brightness_lut(b: int) -> list:
    """LUT_b[i] = clamp(i + b, 0, 255)."""
    b = clamp_setting(b)
    return [min(255, max(0, i + b)) for i in range(256)]


def contrast_gain(c: int) -> float:
    """g = float32(1.0 + c * float32(0.01)), computed in double, then rounded."""
    return _float32(1.0 + clamp_setting(c) * _CONTRAST_STEP)


def contrast_lut_for_gain(g: float) -> list:
    if g == 1.0:
        return list(IDENTITY)
    if g == 0.0:
        return [127] * 256
    if g > 1.0:
        k = math.trunc((256.0 - 256.0 / g) / 2.0)
        return [0 if i < k else 255 if i >= 256 - k else min(255, math.trunc((i - k) * g))
                for i in range(256)]
    f = _float32((256.0 - 256.0 * g) / 2.0)
    return [min(255, math.trunc(i * g + f)) for i in range(256)]


def contrast_lut(c: int) -> list:
    return contrast_lut_for_gain(contrast_gain(c))


def tone_table(brightness: int, contrast: int) -> list:
    """T[i] = LUT_c[LUT_b[i]] (settings clamped to -100...100)."""
    lc = contrast_lut(contrast)
    return [lc[v] for v in brightness_lut(brightness)]


def lut_dump(values=LUT_CHECK_VALUES) -> dict:
    """{"b:c": [256 ints]}: the shape of decode_palmclix.lut_dump() and the Mac's --dump-luts."""
    return {f"{b}:{c}": tone_table(b, c) for b in values for c in values}


def apply_tone(image, table):
    """The tone table applied to R, G and B of a PIL image (a new RGB image;
    the identity table returns the image itself, which must not be modified)."""
    if image.mode != "RGB":
        image = image.convert("RGB")
    if list(table) == IDENTITY:
        return image
    return image.point(list(table) * 3)


@dataclasses.dataclass(frozen=True)
class ToneSettings:
    """The global Image Process settings (the original's sqinfo.ini [DISPLAY])."""
    brightness: int = 0
    contrast: int = 0
    high_quality: bool = True        # High Quality = VNG base, High Speed = bilinear base

    @classmethod
    def from_settings(cls, data: dict) -> "ToneSettings":
        def number(key, default):
            value = integer(data.get(key))
            return default if value is None else value
        return cls(clamp_setting(number("brightness", 0)), clamp_setting(number("contrast", 0)),
                   number("quality", 1) != 0)

    def store(self, data: dict):
        data["brightness"] = self.brightness
        data["contrast"] = self.contrast
        data["quality"] = 1 if self.high_quality else 0

    @property
    def table(self) -> list:
        return tone_table(self.brightness, self.contrast)

    @property
    def quality_name(self) -> str:
        return "High Quality" if self.high_quality else "High Speed"

    @property
    def summary(self) -> str:
        return f"Brightness {self.brightness} • Contrast {self.contrast} • {self.quality_name}"


NEUTRAL = ToneSettings()


# ---------------------------------------------------------------------------
# settings.json

SAVE_FORMATS = (("png", "PNG (lossless)", "png"), ("jpeg", "JPEG", "jpg"), ("bmp", "BMP (original format)", "bmp"))
SAVE_FORMAT_KEYS = tuple(key for key, _, _ in SAVE_FORMATS)
# 1.1 keys: the format/profile chosen before an import, the auto-save folder,
# the last auto-saved import and the remembered demo recording.
LEGACY_KEYS = ("profile", "import_parent", "last_import", "demo_capture")


def load_settings(path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_settings(path, data: dict):
    write_json(path, data)


def migrate_settings(data: dict) -> bool:
    """Removes the 1.1 keys; a 1.1 output format ('jpeg', else 'png'; 'both' -> 'png')
    becomes the Save format unless one is set. Returns True when anything changed."""
    changed = False
    for key in LEGACY_KEYS:
        if key in data:
            del data[key]
            changed = True
    if "format" in data:
        if "save_format" not in data:
            legacy = str(data.get("format") or "png").lower()
            data["save_format"] = "jpeg" if legacy == "jpeg" else "png"
        del data["format"]
        changed = True
    return changed


def save_format_of(data: dict) -> str:
    value = data.get("save_format")
    return value if value in SAVE_FORMAT_KEYS else "png"


def format_extension(key: str) -> str:
    return {k: ext for k, _, ext in SAVE_FORMATS}[key]


def format_title(key: str) -> str:
    return {k: title for k, title, _ in SAVE_FORMATS}[key]


# ---------------------------------------------------------------------------
# Sessions: ids, manifest.json, app_state.json

SESSION_SCHEMA = "palmclix-session/2"
MANIFEST = "manifest.json"
APP_STATE = "app_state.json"
SESSION_ID = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}-[0-9]{2}_[0-9a-f]{6}")


def make_session_id(now=None) -> str:
    """yyyy-MM-dd_HH-mm-ss_<6 hex> in local time."""
    return (now or datetime.now()).strftime("%Y-%m-%d_%H-%M-%S") + "_" + secrets.token_hex(3)


def is_valid_session_id(text) -> bool:
    return isinstance(text, str) and SESSION_ID.fullmatch(text) is not None


def resolve_relative(directory, value):
    """A manifest path such as 'photos/P001_hq.png' inside directory, or None for
    anything that could leave it (also Windows drive letters, '\\' and streams)."""
    if not isinstance(value, str) or not value or value[0] in "/\\~" or "\\" in value or ":" in value:
        return None
    parts = [part for part in value.split("/") if part]
    if not parts or any(part in (".", "..") for part in parts):
        return None
    return Path(directory).joinpath(*parts)


class SessionError(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class PhotoRecord:
    id: str
    number: int
    entry: int
    frame: int
    kind: str              # "still" or "clip-frame"
    width: int
    height: int
    compressed: bool
    hq: Path               # High Quality base (VNG)
    hs: Path               # High Speed base (bilinear)

    @property
    def is_clip_frame(self) -> bool:
        return self.kind == "clip-frame"

    def base(self, high_quality: bool) -> Path:
        return self.hq if high_quality else self.hs


@dataclasses.dataclass
class SessionManifest:
    directory: Path
    created_utc: str | None
    source: str
    model_id: str | None
    complete: bool
    error: str | None
    catalog_records: int
    skipped_slots: list            # [(slot, marker)]
    unsupported_stop: dict | None  # {"slot", "marker", "remaining_records"}
    entry_count: int
    photos: list                   # [PhotoRecord] in gallery order
    decode_failures: list          # [{"entry", "frame", "error"}]
    dropped_photos: list           # ids (or "#n") of records with missing or unsafe files
    recovery_candidate: Path | None

    @property
    def created_date(self):
        """created_utc as an aware datetime, or None."""
        if not isinstance(self.created_utc, str):
            return None
        try:
            value = datetime.fromisoformat(self.created_utc.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)

    @classmethod
    def load(cls, directory) -> "SessionManifest":
        directory = Path(directory)
        name = directory.name
        try:
            data = (directory / MANIFEST).read_bytes()
        except OSError as exc:
            raise SessionError(f"{MANIFEST} could not be read in {name}: {exc.strerror or exc}") from exc
        try:
            root = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            root = None
        if not isinstance(root, dict):
            raise SessionError(f"{MANIFEST} in {name} is not valid JSON.")
        if root.get("schema") != SESSION_SCHEMA:
            raise SessionError(f"{MANIFEST} in {name} is not a {SESSION_SCHEMA} manifest.")
        raw_photos = root.get("photos")
        if not isinstance(raw_photos, list):
            raise SessionError(f"{MANIFEST} in {name} has no photo list.")

        photos, dropped, seen = [], [], set()
        for position, record in enumerate(raw_photos):
            pid = record.get("id") if isinstance(record, dict) else None
            if not isinstance(pid, str) or not pid or pid in seen:
                dropped.append(f"#{position + 1}")
                continue
            hq = resolve_relative(directory, record.get("hq"))
            hs = resolve_relative(directory, record.get("hs"))
            hq_ok = hq is not None and hq.is_file()
            hs_ok = hs is not None and hs.is_file()
            if not (hq_ok or hs_ok):
                dropped.append(pid)
                continue
            seen.add(pid)
            either = hq if hq_ok else hs

            def number(key, default):
                value = integer(record.get(key))
                return default if value is None else value
            photos.append(PhotoRecord(
                id=pid, number=number("number", position + 1), entry=number("entry", 0),
                frame=number("frame", 1),
                kind=record.get("kind") if isinstance(record.get("kind"), str) else "still",
                width=number("width", 0), height=number("height", 0),
                compressed=record.get("compressed") is True,
                hq=hq if hq_ok else either, hs=hs if hs_ok else either))

        skipped = [(integer(item.get("slot")) or 0,
                    item.get("marker") if isinstance(item.get("marker"), str) else "?")
                   for item in (root.get("skipped_slots") or []) if isinstance(item, dict)]
        stop = root.get("unsupported_stop")
        if isinstance(stop, dict):
            stop = {"slot": integer(stop.get("slot")) or 0,
                    "marker": stop.get("marker") if isinstance(stop.get("marker"), str) else "?",
                    "remaining_records": integer(stop.get("remaining_records")) or 0}
        else:
            stop = None
        failures = [{"entry": integer(item.get("entry")) or 0, "frame": integer(item.get("frame")) or 0,
                     "error": item.get("error") if isinstance(item.get("error"), str) else "unknown error"}
                    for item in (root.get("decode_failures") or []) if isinstance(item, dict)]
        candidate = None
        probe = root.get("recovery_probe")
        if isinstance(probe, dict):
            path = resolve_relative(directory, probe.get("candidate_path"))
            if path is not None and path.exists():
                candidate = path
        entries = root.get("entries")
        return cls(directory=directory,
                   created_utc=root.get("created_utc") if isinstance(root.get("created_utc"), str) else None,
                   source=root.get("source") if isinstance(root.get("source"), str) else "camera",
                   model_id=root.get("model_id") if isinstance(root.get("model_id"), str) else None,
                   complete=root.get("complete") is True,
                   error=root.get("error") if isinstance(root.get("error"), str) else None,
                   catalog_records=integer(root.get("catalog_records")) or 0,
                   skipped_slots=skipped, unsupported_stop=stop,
                   entry_count=len(entries) if isinstance(entries, list) else 0,
                   photos=photos, decode_failures=failures, dropped_photos=dropped,
                   recovery_candidate=candidate)


@dataclasses.dataclass
class AppState:
    """Sessions\\<id>\\app_state.json: the ids of photos already written by Save."""
    saved: set = dataclasses.field(default_factory=set)

    @classmethod
    def load(cls, directory) -> "AppState":
        try:
            root = json.loads((Path(directory) / APP_STATE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        items = root.get("saved") if isinstance(root, dict) else None
        if not isinstance(items, list):
            return cls()
        return cls({item for item in items if isinstance(item, str)})

    def write(self, directory):
        write_json(Path(directory) / APP_STATE, {"saved": sorted(self.saved)})

    def unsaved_count(self, photos) -> int:
        return sum(1 for photo in photos if photo.id not in self.saved)


# ---------------------------------------------------------------------------
# The library: Sessions\<id> (one per download) and Sessions\<id>.partial (staging)


@dataclasses.dataclass(frozen=True)
class LibraryFolder:
    path: Path
    id: str
    is_staging: bool


@dataclasses.dataclass
class ReplacementPlan:
    """What a new download deletes once it has its own session: the current session
    and every other folder left in the library (spec 3.6, Mac SessionLibrary)."""
    folders: list = dataclasses.field(default_factory=list)
    unsaved_photos: int = 0          # gallery photos never saved
    hidden_unsaved_photos: int = 0   # unsaved photos of earlier downloads the gallery does not show
    hidden_unsaved_folders: int = 0
    undecoded_photos: int = 0        # raw camera data of photos that could not be decoded
    recovery_streams: int = 0        # unverified Recovery Lab streams
    unreadable_folders: int = 0      # earlier download folders whose manifest cannot be read
    revealable: list = dataclasses.field(default_factory=list)

    @property
    def has_hidden_data(self) -> bool:
        return self.hidden_unsaved_photos + self.undecoded_photos + self.recovery_streams + self.unreadable_folders > 0

    @property
    def needs_consent(self) -> bool:
        return self.unsaved_photos > 0 or self.has_hidden_data


class SessionLibrary:
    STAGING_SUFFIX = ".partial"
    # A staging folder changed this recently may belong to a download that is still
    # running in another copy of PalmClix, so it is left alone.
    STAGING_IN_USE_SECONDS = 3600

    def __init__(self, root):
        self.root = Path(root)

    @property
    def sessions_folder(self) -> Path:
        return self.root / "Sessions"

    @property
    def failed_download_log(self) -> Path:
        return self.root / "last_failed_download.log"

    def folder(self, session_id: str) -> Path:
        return self.sessions_folder / session_id

    def staging_folder(self, session_id: str) -> Path:
        return self.sessions_folder / (session_id + self.STAGING_SUFFIX)

    def new_session_id(self, now=None) -> str:
        while True:
            candidate = make_session_id(now)
            if not self.folder(candidate).exists() and not self.staging_folder(candidate).exists():
                return candidate

    def managed_folders(self) -> list:
        """PalmClix's own <id> and <id>.partial folders, oldest first; nothing else is touched."""
        try:
            names = sorted(os.listdir(self.sessions_folder))
        except OSError:
            return []
        folders = []
        for name in names:
            staging = name.endswith(self.STAGING_SUFFIX)
            sid = name[:-len(self.STAGING_SUFFIX)] if staging else name
            path = self.sessions_folder / name
            if is_valid_session_id(sid) and path.is_dir() and not path.is_symlink():
                folders.append(LibraryFolder(path, sid, staging))
        return folders

    def newest_session(self, excluding=None):
        """(id, manifest) of the newest session (never a staging folder) that loads."""
        for folder in reversed(self.managed_folders()):
            if folder.is_staging or folder.id == excluding:
                continue
            try:
                return folder.id, SessionManifest.load(folder.path)
            except SessionError:
                continue
        return None

    @staticmethod
    def last_modified(folder) -> float:
        """The newest modification time of a folder or anything inside it."""
        try:
            newest = os.stat(folder).st_mtime
        except OSError:
            return 0.0
        for base, dirs, files in os.walk(folder):
            for name in dirs + files:
                with contextlib.suppress(OSError):
                    newest = max(newest, os.stat(os.path.join(base, name)).st_mtime)
        return newest

    def replacement_plan(self, current_id, current, current_state, now=None) -> ReplacementPlan:
        plan = ReplacementPlan()
        now = time.time() if now is None else now
        for folder in self.managed_folders():
            if folder.is_staging and now - self.last_modified(folder.path) < self.STAGING_IN_USE_SECONDS:
                continue
            plan.folders.append(folder.path)
            is_current = not folder.is_staging and folder.id == current_id and current is not None
            manifest = current if is_current else None
            if manifest is None:
                try:
                    manifest = SessionManifest.load(folder.path)
                except SessionError:
                    # A staging folder without a manifest never finished: it is deleted anyway.
                    if not folder.is_staging:
                        plan.unreadable_folders += 1
                        plan.revealable.append(folder.path)
                    continue
            state = current_state if is_current else AppState.load(folder.path)
            unsaved = state.unsaved_count(manifest.photos)
            undecoded = len(manifest.decode_failures)
            recovery = 0 if manifest.recovery_candidate is None else 1
            if is_current:
                plan.unsaved_photos += unsaved
            elif unsaved:
                plan.hidden_unsaved_photos += unsaved
                plan.hidden_unsaved_folders += 1
            plan.undecoded_photos += undecoded
            plan.recovery_streams += recovery
            if (not is_current and unsaved) or undecoded or recovery:
                plan.revealable.append(folder.path)
        return plan

    def remove(self, folders, keeping) -> list:
        """Deletes the folders a new download replaced (never `keeping`); one log line each."""
        log = []
        kept = os.path.normcase(os.path.abspath(keeping))
        for folder in folders:
            folder = Path(folder)
            if os.path.normcase(os.path.abspath(folder)) == kept or not folder.exists():
                continue
            try:
                shutil.rmtree(folder)
                log.append(f"Removed the earlier session folder {folder.name}")
            except OSError as exc:
                log.append(f"Could not remove {folder.name}: {exc.strerror or exc}")
        return log


REPLACE_TITLE = "Replace the photos in PalmClix?"
SHOW_IN_EXPLORER = "Show in Explorer"


def listing(items) -> str:
    """'a', 'a and b', 'a, b and c'."""
    items = list(items)
    if len(items) <= 1:
        return items[0] if items else ""
    return ", ".join(items[:-1]) + " and " + items[-1]


def replace_prompt_message(plan: ReplacementPlan, demo: bool) -> str:
    text = ""
    if plan.unsaved_photos:
        text = (f"{plan.unsaved_photos} photo(s) downloaded earlier haven't been saved yet. "
                "Downloading again replaces them with "
                + ("the offline demo photos." if demo else "the photos now on the camera."))
    hidden = []
    if plan.hidden_unsaved_photos:
        hidden.append(count(plan.hidden_unsaved_photos, "unsaved photo")
                      + (" from earlier downloads" if plan.hidden_unsaved_folders > 1 else " from an earlier download"))
    if plan.undecoded_photos:
        hidden.append("the raw camera data of " + count(plan.undecoded_photos, "photo") + " that could not be decoded")
    if plan.recovery_streams:
        hidden.append("an unverified Recovery Lab stream" if plan.recovery_streams == 1
                      else f"{plan.recovery_streams} unverified Recovery Lab streams")
    if plan.unreadable_folders:
        hidden.append(count(plan.unreadable_folders, "earlier download folder") + " that PalmClix cannot open")
    if hidden:
        lead = "\n\nIt also deletes " if text else "Downloading again deletes "
        text += (lead + listing(hidden) + ", which PalmClix does not show. "
                 f"Click {SHOW_IN_EXPLORER} to keep a copy first.")
    return text


def adopt_staged_session(library: SessionLibrary, session_id: str):
    """Renames Sessions\\<id>.partial to Sessions\\<id> (short filesystem retry); returns the folder."""
    final = library.folder(session_id)
    rename_with_retry(library.staging_folder(session_id), final)
    return final


# ---------------------------------------------------------------------------
# Gallery pages, selection, LCD and status-line wording

PHOTOS_PER_PAGE = 12


def page_count(photo_count: int) -> int:
    return 0 if photo_count <= 0 else (photo_count + PHOTOS_PER_PAGE - 1) // PHOTOS_PER_PAGE


def page_indices(page: int, photo_count: int) -> range:
    start = max(0, page) * PHOTOS_PER_PAGE
    if start >= photo_count:
        return range(start, start)
    return range(start, min(photo_count, start + PHOTOS_PER_PAGE))


def is_page_fully_selected(selection, page: int, photo_count: int) -> bool:
    indices = page_indices(page, photo_count)
    return len(indices) > 0 and all(i in selection for i in indices)


def toggle_page(selection, page: int, photo_count: int) -> set:
    """The SelectAll button: toggles the photos of the CURRENT page only."""
    indices = set(page_indices(page, photo_count))
    if not indices:
        return set(selection)
    if is_page_fully_selected(selection, page, photo_count):
        return set(selection) - indices
    return set(selection) | indices


def lcd_texts(selected_count: int, page: int, photo_count: int) -> tuple:
    """('<SELECT>', '%03d', '<PAGE>', '%02d/%02d') as the original LCD showed them."""
    pages = page_count(photo_count)
    current = 0 if pages == 0 else min(page, pages - 1) + 1
    return "<SELECT>", f"{selected_count:03d}", "<PAGE>", f"{current:02d}/{pages:02d}"


READY = "Ready — connect PalmClix"
EMPTY_GALLERY = "Download →"


def count(n: int, singular: str, plural=None) -> str:
    return f"1 {singular}" if n == 1 else f"{n} {plural or singular + 's'}"


def gallery_line(photo_count: int, unsaved: int) -> str:
    """The progress line while idle."""
    if photo_count <= 0:
        return EMPTY_GALLERY
    photos = count(photo_count, "photo")
    return f"{photos} • all saved" if unsaved == 0 else f"{photos} • {unsaved} not saved yet"


def download_result(photos: int, skipped: int, left_on_camera, undecoded: int) -> str:
    """The visor line after a download: 'Downloaded 7 photos, 1 skipped • 19 left on camera'."""
    if photos > 0:
        status = "Downloaded " + count(photos, "photo")
    else:
        status = ("No photos could be downloaded" if left_on_camera is not None or undecoded > 0
                  else "No photos on the camera")
    if skipped > 0:
        status += f", {skipped} skipped"
    if left_on_camera is not None:
        status += f" • {left_on_camera} left on camera"
    return status


def download_problems(manifest: SessionManifest, warnings):
    """(title, text) of the one alert after a download that left photos behind, or None."""
    problems = []
    stop = manifest.unsupported_stop
    if stop:
        problems.append(f"{count(stop['remaining_records'], 'catalog entry', 'catalog entries')} from slot "
                        f"{stop['slot']} on use a picture mode (marker {stop['marker']}) that PalmClix cannot "
                        "read yet, so they were left on the camera. Use the original Windows software for those.")
    if manifest.decode_failures:
        problems.append(f"{count(len(manifest.decode_failures), 'photo')} could not be decoded and are not shown.")
    if not problems:
        return None
    if warnings:
        problems.append("\n".join("• " + text for text in list(warnings)[:6]))
    title = "No photos were downloaded" if not manifest.photos else "Some photos were not downloaded"
    return title, "\n\n".join(problems)


# ---------------------------------------------------------------------------
# Backend events (spec 2.4): stdout lines 'PALMCLIX_EVENT {json}'

EVENT_PREFIX = "PALMCLIX_EVENT "


def parse_event(line: str):
    if not isinstance(line, str) or not line.startswith(EVENT_PREFIX):
        return None
    try:
        payload = json.loads(line[len(EVENT_PREFIX):])
    except ValueError:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("event"), str):
        return None
    return payload


def progress_fraction(event: dict):
    """Progress-bar fraction for an event (spec 3.5), or None to leave the bar alone."""
    name = event.get("event")
    if name == "metadata":
        return 0.03
    if name == "catalog":
        return 0.07
    if name == "chunk":
        done, total = integer(event.get("completed_bytes")), integer(event.get("total_bytes"))
        if done is None or total is None or total <= 0:
            return 0.07
        return 0.07 + 0.73 * min(1.0, max(0.0, done / total))
    if name == "photo":
        k, m = integer(event.get("index")), integer(event.get("total"))
        if k is None or m is None or m <= 0:
            return 0.80
        return 0.80 + 0.20 * min(1.0, max(0.0, k / m))
    if name == "done":
        return 1.0
    return None


def exit_description(code) -> str:
    """'exited with code 1', 'crashed (signal 9)', 'crashed (exception 0xC0000005)'."""
    if code is None:
        return "could not be started"
    if code < 0:
        return f"crashed (signal {-code})"
    if code >= 0xC0000000:
        return f"crashed (exception 0x{code:08X})"
    return f"exited with code {code}"


def failure_reason(code, error_event=None, manifest_error=None, last_diagnostic=None) -> str:
    """The helper's error event, else the manifest's error, else how it ended plus its last line."""
    if error_event:
        return error_event
    if manifest_error:
        return manifest_error
    ending = f"The USB helper {exit_description(code)}."
    return ending + "\n" + last_diagnostic if last_diagnostic else ending


class DownloadRun:
    """One backend run (download or demo replay) as the window follows it."""

    def __init__(self, session_id: str, staging: Path, demo: bool, replaces=()):
        self.session_id = session_id
        self.staging = Path(staging)
        self.demo = demo
        self.replaces = list(replaces)
        self.warnings = []
        self.last_error = None
        self.last_diagnostic = None      # the helper's last plain output line (e.g. a traceback's end)
        self.recovery_candidate = False

    def handle_line(self, line: str) -> dict:
        """Updates for one output line: optional 'status', 'progress', 'fraction' and a 'log' list."""
        event = parse_event(line)
        if event is None:
            text = (line or "").strip()
            if not text:
                return {"log": []}
            if not text.startswith("[PYI-"):     # PyInstaller's own 'Failed to execute script' trailer
                self.last_diagnostic = text
            return {"log": [text]}
        update = {"log": []}
        fraction = progress_fraction(event)
        if fraction is not None:
            update["fraction"] = fraction
        name = event["event"]

        def number(key):
            value = integer(event.get(key))
            return 0 if value is None else value
        if name == "metadata":
            model = event.get("model_id") if isinstance(event.get("model_id"), str) else "unknown"
            update.update(status="Camera model identified", progress=f"Model ID: {model}")
            update["log"].append(f"Model ID: {model}")
        elif name == "catalog":
            entries, photos, skipped = number("entries"), number("photos"), number("skipped_slots")
            stopped = event.get("unsupported_stop") is True
            status = "Camera: " + count(photos, "photo")
            if skipped:
                status += f" • {skipped} skipped"
            if stopped:
                status += " • some left on camera"
            update["status"] = status
            update["progress"] = "No supported photos on the camera" if entries == 0 else f"Reading {count(entries, 'item')}…"
            markers = " ".join(m for m in (event.get("markers") or []) if isinstance(m, str))
            update["log"].append(f"Catalog: {entries} entries, {photos} photos, {skipped} skipped slot(s)"
                                 + (", stopped at an unsupported entry" if stopped else "")
                                 + f", {number('total_bytes')} bytes" + (f", markers {markers}" if markers else ""))
        elif name == "stage":
            if event.get("stage") == "decode":
                update["progress"] = "Decoding photos…"
                update["log"].append("USB transfer complete; decoding photos…")
            else:
                update["log"].append("Starting USB transfer…")
        elif name == "chunk":
            update["progress"] = f"Receiving photo {number('entry')}/{number('total_entries')}"
        elif name == "transfer":
            update["log"].append(f"Received item {number('index')} of {number('total')}")
        elif name == "photo":
            update["progress"] = f"Decoding photo {number('index')}/{number('total')}"
        elif name == "warning":
            message = event.get("message") if isinstance(event.get("message"), str) else "(no details)"
            self.warnings.append(message)
            update["log"].append("Warning: " + message)
        elif name == "recovery":
            state = event.get("status") if isinstance(event.get("status"), str) else "unknown"
            if state == "unverified-candidate-saved":
                self.recovery_candidate = True
            update["log"].append(f"RECOVERY LAB: {state} · unverified, not part of the normal gallery")
        elif name == "done":
            update["progress"] = "Download complete"
            update["log"].append(f"Done: {number('photos')} photo(s) from {number('entries')} entr(ies)")
        elif name == "error":
            message = event.get("message") if isinstance(event.get("message"), str) else "Unknown error"
            self.last_error = message
            update.update(status="Replay error" if self.demo else "USB error", progress=message)
            update["log"].append("Error: " + message)
        else:
            update["log"].append(f"Event {name}")
        return update


# ---------------------------------------------------------------------------
# Photos: decoding bases, thumbnails, Save / Transfer encoders

THUMB_SIZE = (69, 50)             # inside the 77x58 frame, 4-pixel border
FULL_CACHE_BUDGET = 100 * 1024 * 1024


def open_rgb(path):
    """An 8-bit RGB copy of an image file; the file is closed again at once
    (an open handle would make Windows refuse to rename or delete the session)."""
    with Image.open(path) as image:
        image.load()
        return image.convert("RGB") if image.mode != "RGB" else image.copy()


def thumbnail_base(image):
    return image.resize(THUMB_SIZE, Image.Resampling.LANCZOS)


def encode_png(image) -> bytes:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    return buffer.getvalue()


def encode_jpeg(image) -> bytes:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=95, subsampling=0)
    return buffer.getvalue()


def encode_bmp(image) -> bytes:
    """The original's format: 24-bit bottom-up BGR, BITMAPFILEHEADER + BITMAPINFOHEADER
    (54 bytes, the fields as MyDSC wrote them: no resolution), rows padded to 4 bytes."""
    image = image.convert("RGB")
    width, height = image.size
    row = (width * 3 + 3) & ~3
    size = row * height
    header = (b"BM" + struct.pack("<IHHI", 54 + size, 0, 0, 54)
              + struct.pack("<IiiHHIIiiII", 40, width, height, 1, 24, 0, size, 0, 0, 0, 0))
    bgr = image.tobytes("raw", "BGR")
    stride = width * 3
    padding = b"\0" * (row - stride)
    rows = [bgr[y * stride:(y + 1) * stride] + padding for y in range(height - 1, -1, -1)]
    return header + b"".join(rows)


def encode(image, fmt: str) -> bytes:
    if fmt == "png":
        return encode_png(image)
    if fmt == "jpeg":
        return encode_jpeg(image)
    if fmt == "bmp":
        return encode_bmp(image)
    raise ValueError(f"Unknown save format {fmt!r}")


def processed_photo(record: PhotoRecord, high_quality: bool, table):
    """The full-resolution photo with the tone table applied; the other quality's
    base stands in when one of the two files cannot be read."""
    try:
        base = open_rgb(record.base(high_quality))
    except (OSError, ValueError, Image.DecompressionBombError):
        base = open_rgb(record.base(not high_quality))
    return apply_tone(base, table)


def export_photo(record: PhotoRecord, target, fmt: str, tone: ToneSettings):
    """Decode, process, encode and write one photo atomically (any thread)."""
    atomic_write_bytes(target, encode(processed_photo(record, tone.high_quality, tone.table), fmt))


class PhotoStore:
    """The open session's photos as the window shows them (Tk thread only, except
    load_bases(), which a worker thread runs).

    Every photo keeps a 69x50 thumbnail base of BOTH qualities, so a slider drag or
    the quality radio only re-runs the 256-entry table over 12 tiny images.
    Full-resolution bases (Close-Up) are cached up to FULL_CACHE_BUDGET bytes.
    """

    def __init__(self):
        self.session = None
        self.app_state = AppState()
        self.generation = 0
        self.preview = NEUTRAL
        self._table = IDENTITY
        self._bases = {}        # index -> (hq thumb, hs thumb)
        self._processed = {}    # index -> processed thumb for the preview settings
        self._full = {}         # (index, high_quality) -> image, in use order
        self._full_bytes = 0
        self.load_errors = []

    @property
    def photos(self) -> list:
        return self.session.photos if self.session else []

    @property
    def unsaved_count(self) -> int:
        return self.app_state.unsaved_count(self.photos)

    def open(self, manifest, app_state=None) -> int:
        """Shows a session (or none); returns the new generation for its background load."""
        self.generation += 1
        self.session = manifest
        self.app_state = app_state if app_state is not None else (
            AppState.load(manifest.directory) if manifest else AppState())
        self._bases, self._processed, self._full, self._full_bytes = {}, {}, {}, 0
        self.load_errors = []
        return self.generation

    @staticmethod
    def load_bases(record: PhotoRecord):
        """(hq thumb, hs thumb, errors) for one photo; hq and hs share one decode when
        the manifest lists only one file. Safe on any thread."""
        thumbs, errors, decoded = {}, [], {}
        for quality, path in (("hq", record.hq), ("hs", record.hs)):
            if path not in decoded:
                try:
                    decoded[path] = thumbnail_base(open_rgb(path))
                except (OSError, ValueError, Image.DecompressionBombError) as exc:
                    decoded[path] = None
                    errors.append(f"{path.name}: {exc}")
            thumbs[quality] = decoded[path]
        return thumbs["hq"], thumbs["hs"], errors

    def install(self, generation: int, index: int, hq, hs, errors) -> bool:
        if generation != self.generation or not 0 <= index < len(self.photos):
            return False
        self._bases[index] = (hq, hs)
        self._processed.pop(index, None)
        if errors:
            self.load_errors.append(f"{self.photos[index].id}: " + "; ".join(errors))
        return True

    def load_all(self):
        """Synchronous load of every thumbnail base (hidden modes and tests)."""
        generation = self.generation
        for index, record in enumerate(self.photos):
            self.install(generation, index, *self.load_bases(record))

    @property
    def thumbnails_loaded(self) -> int:
        return len(self._bases)

    def set_preview(self, tone: ToneSettings):
        if tone == self.preview:
            return
        if (tone.brightness, tone.contrast) != (self.preview.brightness, self.preview.contrast):
            self._table = tone.table
        self.preview = tone
        self._processed = {}

    def thumbnail(self, index: int):
        """The processed 69x50 thumbnail for the preview settings, or None while loading."""
        cached = self._processed.get(index)
        if cached is not None:
            return cached
        hq, hs = self._bases.get(index, (None, None))
        base = hq if self.preview.high_quality else hs
        if base is None:
            base = hs if hq is None else hq
        if base is None:
            return None
        image = apply_tone(base, self._table)
        self._processed[index] = image
        return image

    def full_base(self, index: int, high_quality: bool):
        if not 0 <= index < len(self.photos):
            return None
        key = (index, high_quality)
        if key in self._full:
            image = self._full.pop(key)
            self._full[key] = image          # most recently used last
            return image
        record = self.photos[index]
        image = None
        for path in (record.base(high_quality), record.base(not high_quality)):
            try:
                image = open_rgb(path)
                break
            except (OSError, ValueError, Image.DecompressionBombError):
                continue
        if image is None:
            return None
        size = image.width * image.height * 3
        while self._full and self._full_bytes + size > FULL_CACHE_BUDGET:
            old = self._full.pop(next(iter(self._full)))      # least recently used
            self._full_bytes -= old.width * old.height * 3
        self._full[key] = image
        self._full_bytes += size
        return image

    def processed_full(self, index: int):
        """Full-resolution photo with the preview settings (Close-Up, snapshots)."""
        base = self.full_base(index, self.preview.high_quality)
        return None if base is None else apply_tone(base, self._table)

    def commit_quality(self, high_quality: bool):
        """After Image Process: keep full-resolution bases of the chosen quality only."""
        for key in [key for key in self._full if key[1] != high_quality]:
            old = self._full.pop(key)
            self._full_bytes -= old.width * old.height * 3

    def mark_saved(self, ids):
        if not self.session or not ids:
            return
        self.app_state.saved |= set(ids)
        self.app_state.write(self.session.directory)


# ---------------------------------------------------------------------------
# Save naming ('holiday001.bmp', 'PalmClix 2026-11-28 001.png') and Windows names

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".bmp")
SAVE_HINT = "Please enter file name. Photo number will be appended automatically by the system[from 001]"
SAVE_FOLDER_HINT = "The photos are saved together in a new folder with this name."
_WINDOWS_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED = ({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
                     | {f"{device}{n}" for device in ("COM", "LPT") for n in "123456789¹²³"})


def base_name(typed: str) -> str:
    """The typed name, trimmed, without an image extension the user may have added."""
    base = (typed or "").strip()
    lower = base.lower()
    for extension in IMAGE_EXTENSIONS:
        if lower.endswith(extension) and len(lower) > len(extension):
            return base[:-len(extension)].strip()
    return base


def separator(base: str) -> str:
    """'' when the name ends in a letter, otherwise a space."""
    return "" if base and base[-1].isalpha() else " "


def file_name(base: str, number: int, extension: str) -> str:
    return f"{base}{separator(base)}{number:03d}.{extension}"


def default_name(date) -> str:
    return "PalmClix " + date.strftime("%Y-%m-%d")


def default_save_name(manifest) -> str:
    """'PalmClix yyyy-MM-dd' for the session's download date in local time (today if unknown)."""
    created = manifest.created_date if manifest else None
    return default_name(created.astimezone() if created else datetime.now())


def windows_name_problem(base: str):
    """Why Windows cannot use `base` as a folder / file-name prefix, or None."""
    if not base:
        return "Please enter file name."
    if _WINDOWS_FORBIDDEN.search(base):
        return 'A file name can\'t contain any of the following characters:\n\\ / : * ? " < > |'
    if base[-1] in " .":
        return "A file name can't end with a space or a period."
    if base.split(".")[0].rstrip(" ").upper() in _WINDOWS_RESERVED:
        return f"“{base}” is a device name Windows reserves. Choose another name."
    if len(base) > 200:
        return "The file name is too long."
    return None


MAX_PATH = 260                    # characters, the terminating NUL included
MAX_FOLDER_PATH = MAX_PATH - 12   # CreateDirectory keeps room for an 8.3 file name


def windows_length(text) -> int:
    """A path's length as Windows counts it (UTF-16 code units)."""
    return len(str(text).encode("utf-16-le")) // 2


def path_too_long(folder, names):
    """The first path a Save into `folder` needs that Windows cannot use without
    long-path support, or None. Each photo is written to a temporary file in the
    same folder first (atomic_write_bytes), whose name can be the longer one."""
    folder_length = windows_length(folder)
    if folder_length >= MAX_FOLDER_PATH:
        return Path(folder)
    for name in names:
        if folder_length + 1 + max(windows_length(name), TEMPORARY_NAME_LENGTH) >= MAX_PATH:
            return Path(folder) / name
    return None


TRANSFER_FOLDER = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}-[0-9]{2}(-[0-9]+)?")


def unique_folder(root, now=None) -> Path:
    """root\\yyyy-MM-dd_HH-mm-ss, or ...-2, -3 ... when that exists."""
    stamp = (now or datetime.now()).strftime("%Y-%m-%d_%H-%M-%S")
    folder, suffix = Path(root) / stamp, 2
    while folder.exists():
        folder, suffix = Path(root) / f"{stamp}-{suffix}", suffix + 1
    return folder


def prune_transfer_folders(root, older_than=86400, now=None) -> int:
    """Deletes Transfer folders (only PalmClix-named ones) older than a day."""
    now = time.time() if now is None else now
    removed = 0
    try:
        names = os.listdir(root)
    except OSError:
        return 0
    for name in names:
        path = Path(root) / name
        if TRANSFER_FOLDER.fullmatch(name) and path.is_dir() and not path.is_symlink():
            if now - SessionLibrary.last_modified(path) > older_than:
                shutil.rmtree(path, ignore_errors=True)
                removed += not path.exists()
    return removed


# ---------------------------------------------------------------------------
# Photo Close-Up and the Image Process dialog geometry

ZOOM_STEPS = (0.25, 0.33, 0.5, 0.67, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0)


def zoom_in(current: float) -> float:
    return next((step for step in ZOOM_STEPS if step > current + 0.001), ZOOM_STEPS[-1])


def zoom_out(current: float) -> float:
    return next((step for step in reversed(ZOOM_STEPS) if step < current - 0.001), ZOOM_STEPS[0])


def zoomed(image, zoom: float):
    """Crisp pixels from 100 % upwards, smooth when zoomed out."""
    if abs(zoom - 1.0) < 1e-9:
        return image
    size = (max(1, round(image.width * zoom)), max(1, round(image.height * zoom)))
    resample = Image.Resampling.NEAREST if zoom >= 1 else Image.Resampling.LANCZOS
    return image.resize(size, resample)


def closeup_title(index: int, total: int) -> str:
    return f"Photo close-up — Photo {index + 1} of {total}" if total > 0 else "Photo close-up"


def closeup_size(photo_size, screen_size) -> tuple:
    """Client size showing a photo at 100 %, at least 320x240 and within the screen."""
    width, height = photo_size
    screen_width, screen_height = screen_size
    return (min(max(width, 320), screen_width - 60), min(max(height, 240), screen_height - 80))


IMAGE_PROCESS_SIZE = (340, 276)
IMAGE_PROCESS_LAYOUT = {           # spec 1.2: x, y, w, h in the 340x276 client area
    "group": (14, 14, 312, 212),
    "brightness_label": (40, 42, 78, 20), "brightness_value": (136, 44, 30, 16),
    "brightness_slider": (180, 40, 144, 30),
    "contrast_label": (40, 76, 78, 20), "contrast_value": (136, 78, 30, 16),
    "contrast_slider": (180, 74, 144, 30),
    "quality_box": (14, 110, 312, 116),
    "high_quality": (40, 144, 146, 20), "high_speed": (40, 178, 144, 20),
    "default": (14, 236, 100, 28), "ok": (226, 236, 100, 28),
}


def image_process_origin(size, parent, visible) -> tuple:
    """Where the dialog opens (top-left screen coordinates): beside the camera window so
    the live preview stays in view, to its right if the screen has room, else to its
    left, else centred over it; the top lines up with the photo grid (camera top + 110)."""
    width, height = size
    px, py, pw, ph = parent
    vx, vy, vw, vh = visible
    gap = 8
    top = max(min(py + 110, vy + vh - height), vy)
    if px + pw + gap + width <= vx + vw:
        return px + pw + gap, top
    if px - gap - width >= vx:
        return px - gap - width, top
    return round(px + pw / 2 - width / 2), round(py + ph / 2 - height / 2)


# ---------------------------------------------------------------------------
# The camera window (538x480, the original MyDSC skin)

W, H = 538, 480
KEY = (255, 0, 254)               # chroma key: made transparent by -transparentcolor
KEY_HEX = "#ff00fe"
BUTTONS = [                       # name, x, y, w, h: Skin/Setup.ini [BTN] / [BTN_SIZE]
    ("About", 466, 134, 36, 37),
    ("Minimize", 36, 170, 36, 37),
    ("Exit", 466, 176, 36, 37),
    ("Download", 173, 393, 42, 36),
    ("Save", 269, 393, 42, 36),
    ("Twain", 223, 393, 42, 36),
    ("SelectAll", 319, 399, 26, 24),
    ("ImageAdjust", 347, 399, 26, 24),
    ("PreviousPage", 61, 407, 87, 32),
    ("NextPage", 391, 407, 87, 32),
]
# The original tooltip wording (Language.ini [ENGLISH] 0-9) plus the Windows shortcut.
TIPS = {
    "Minimize": "Minimize (Ctrl+M)",
    "About": "About",
    "Exit": "Exit (Alt+F4)",
    "SelectAll": "Select all photos in this page (Ctrl+Alt+A)",
    "Save": "Save photos (Ctrl+S)",
    "Download": "Download photos (Ctrl+D)",
    "Twain": "Transfer photos (Ctrl+T)",
    "PreviousPage": "Page up (Ctrl+[)",
    "NextPage": "Page down (Ctrl+])",
    "ImageAdjust": "Edit image (Ctrl+E)",
}
ARTWORK_NAMES = (["Main", "MainShaped", "Progress1", "Progress2", "ImageFrame1", "ImageFrame2",
                  "ImageFrame3", "AVI_Logo"]
                 + [f"{name}{variant}" for name, *_ in BUTTONS for variant in (1, 2, 3, 4)])
LCD_COLOR = (255, 100, 100)
SELECT_SEGMENT_X, PAGE_SEGMENT_X, SEGMENT_TOP = 75, 340, 365
SEGMENT_SIZE = (114, 22)
STATUS_LINE = (95, 53, 350)       # x, top, width (20 px high)
PROGRESS_LINE = (90, 348, 355)
PROGRESS_BAR = (192, 365)


def is_lcd_ink(rgb) -> bool:
    """A pixel of LCD text, also where anti-aliasing blends RGB(255,100,100) with black."""
    r, g, b = rgb[:3]
    return r > 60 and r > 2 * g + 20 and r > 2 * b + 20


def cell_rect(cell: int) -> tuple:
    column, row = cell % 4, cell // 4
    return int(round(95 + column * 89.5)), 122 + row * 77, 77, 58


def button_at(x, y):
    for name, bx, by, bw, bh in BUTTONS:
        if bx <= x < bx + bw and by <= y < by + bh:
            return name
    return None


def cell_at(x, y):
    for cell in range(PHOTOS_PER_PAGE):
        cx, cy, cw, ch = cell_rect(cell)
        if cx <= x < cx + cw and cy <= y < cy + ch:
            return cell
    return None


def photo_at(x, y, page: int, photo_count: int):
    cell = cell_at(x, y)
    if cell is None:
        return None
    index = page * PHOTOS_PER_PAGE + cell
    return index if index < photo_count else None


class Artwork:
    """The skin images, read into memory at once."""

    def __init__(self, folder=None):
        self.folder = Path(folder or ASSETS)
        self.images, self.missing = {}, []
        for name in ARTWORK_NAMES:
            path = self.folder / f"{name}.png"
            try:
                with Image.open(path) as image:
                    image.load()
                    self.images[name] = image.convert("RGBA")
            except (OSError, ValueError):
                self.missing.append(name)
        shaped = self.images.get("MainShaped")
        if shaped is None:
            shaped = self.images.get("Main")        # the rectangular original as a fallback
        self.body = self.mask = None
        self.key_image = Image.new("RGB", (W, H), KEY)
        if shaped is not None:
            # Flattened onto the colour key with a HARD alpha threshold, so the
            # outline never blends with magenta; fully transparent pixels become KEY.
            self.mask = shaped.getchannel("A").point(lambda a: 255 if a >= 128 else 0)
            flat = Image.new("RGB", (W, H), KEY)
            flat.paste(shaped.convert("RGB"), (0, 0), self.mask)
            self.body = flat

    @property
    def complete(self) -> bool:
        return self.body is not None

    def is_body(self, x, y) -> bool:
        try:
            return self.body is not None and self.body.getpixel((int(x), int(y))) != KEY
        except (IndexError, ValueError):
            return False


def load_font(size: int):
    """Bold monospace: Consolas / Courier New on Windows, DejaVu / Liberation / Menlo
    elsewhere, Pillow's own font as the last resort."""
    for name, index in (("consolab.ttf", 0), ("courbd.ttf", 0), ("DejaVuSansMono-Bold.ttf", 0),
                        ("LiberationMono-Bold.ttf", 0), ("Menlo.ttc", 1)):
        try:
            return ImageFont.truetype(name, size, index=index)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


@dataclasses.dataclass
class FrameState:
    status: str = READY
    progress: str = EMPTY_GALLERY
    fraction: float = 0.0
    photo_count: int = 0
    page: int = 0
    selected: frozenset = frozenset()
    hovered_photo: int | None = None
    hovered_button: str | None = None
    pressed_button: str | None = None
    busy: bool = False
    clip_frames: frozenset = frozenset()


def _fit(draw, text: str, font, width: int) -> str:
    """Middle-truncates text with '…' until it fits `width` pixels."""
    if draw.textlength(text, font=font) <= width:
        return text
    for keep in range(len(text) - 1, 1, -1):
        head, tail = (keep + 1) // 2, keep // 2
        candidate = text[:head].rstrip() + "…" + text[len(text) - tail:].lstrip()
        if draw.textlength(candidate, font=font) <= width:
            return candidate
    return "…"


def _text_top(font, top: int, height: int) -> int:
    try:
        ascent, descent = font.getmetrics()
    except AttributeError:
        return top
    return top + (height - (ascent + descent)) // 2


def draw_status_line(frame, text: str, x: int, top: int, width: int, font):
    """White text with a black 1-pixel outline, centred in a 20-pixel line. Line breaks
    (a backend error can carry OpenCV's multi-line text) become spaces: Pillow cannot
    measure multi-line text, and the line has room for one row only."""
    draw = ImageDraw.Draw(frame)
    text = _fit(draw, " ".join(str(text).split()), font, width - 4)
    tx = x + (width - draw.textlength(text, font=font)) / 2
    ty = _text_top(font, top, 20)
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (1, 1)):
        draw.text((tx + dx, ty + dy), text, font=font, fill=(0, 0, 0))
    draw.text((tx, ty), text, font=font, fill=(255, 255, 255))


def draw_lcd_text(frame, text: str, segment_x: int, offset: int, font):
    """RGB(255,100,100) text in an LCD segment, clipped to the segment."""
    width, height = SEGMENT_SIZE
    box = (segment_x, SEGMENT_TOP, segment_x + width, SEGMENT_TOP + height)
    segment = frame.crop(box)
    ImageDraw.Draw(segment).text((offset, _text_top(font, 0, height)), text, font=font, fill=LCD_COLOR)
    frame.paste(segment, box[:2])


def compose_frame(state: FrameState, artwork: Artwork, font, thumbnail=None):
    """The whole 538x480 camera window as one RGB image; KEY wherever the body is not."""
    frame = artwork.body.copy()
    images = artwork.images
    for cell in range(PHOTOS_PER_PAGE):
        x, y, w, h = cell_rect(cell)
        index = state.page * PHOTOS_PER_PAGE + cell
        exists = index < state.photo_count
        # ImageFrame1 = normal, ImageFrame2 = selected, ImageFrame3 = under the mouse.
        name = ("ImageFrame2" if exists and index in state.selected
                else "ImageFrame3" if exists and index == state.hovered_photo else "ImageFrame1")
        border = images.get(name)
        if border is not None:
            frame.paste(border, (x, y), border)
        if not exists:
            continue
        thumb = thumbnail(index) if thumbnail is not None else None
        if thumb is not None:
            if thumb.size != (w - 8, h - 8):
                thumb = thumb.resize((w - 8, h - 8), Image.Resampling.LANCZOS)
            frame.paste(thumb if thumb.mode == "RGB" else thumb.convert("RGB"), (x + 4, y + 4))
        badge = images.get("AVI_Logo")
        if index in state.clip_frames and badge is not None:
            frame.paste(badge, (x + 4 + (w - 8) - badge.width, y + 4 + (h - 8) - badge.height), badge)
    for name, x, y, w, h in BUTTONS:
        variant = (4 if state.busy and name == "Download" else 3 if state.pressed_button == name
                   else 2 if state.hovered_button == name else 1)
        image = images.get(f"{name}{variant}") or images.get(f"{name}1")
        if image is not None:
            frame.paste(image, (x, y), image)
    bar_x, bar_y = PROGRESS_BAR
    trough = images.get("Progress2")
    if trough is not None:
        frame.paste(trough, (bar_x, bar_y), trough)
    lit = images.get("Progress1")
    fill = max(0.0, min(1.0, float(state.fraction)))
    if lit is not None and fill > 0:
        part = lit.crop((0, 0, max(1, int(lit.width * fill)), lit.height))
        frame.paste(part, (bar_x, bar_y), part)
    select_label, selected, page_label, pages = lcd_texts(len(state.selected), state.page, state.photo_count)
    draw_lcd_text(frame, select_label, SELECT_SEGMENT_X, 4, font)
    draw_lcd_text(frame, selected, SELECT_SEGMENT_X, 74, font)
    draw_lcd_text(frame, page_label, PAGE_SEGMENT_X, 4, font)
    draw_lcd_text(frame, pages, PAGE_SEGMENT_X, 74, font)
    draw_status_line(frame, state.status, *STATUS_LINE, font)
    draw_status_line(frame, state.progress, *PROGRESS_LINE, font)
    # Like the original's window region: nothing outside the camera outline.
    return Image.composite(frame, artwork.key_image, artwork.mask)
