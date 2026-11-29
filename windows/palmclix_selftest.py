"""PalmClix for Windows: the hidden verification modes (no window, no USB).

    PalmClix.exe --self-test REPORT [--session DIR]
    PalmClix.exe --dump-luts FILE
    PalmClix.exe --render-snapshots DIR [--session DIR]

palmclix_win.py runs these before it creates any Tk window, so they work
headless on any OS and inside the windowed PalmClix.exe, whose stdout is gone:
every result goes to a file and the exit code (0 = pass). None of them starts
the USB helper or reads or writes settings.json or the photo library; the
self-test works in a temporary folder that it deletes again.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import struct
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

import palmclix_core as core


class Report:
    def __init__(self):
        self.lines, self.passed, self.failed = [], 0, 0

    def check(self, condition, name, detail=""):
        if condition:
            self.passed += 1
            self.lines.append(f"PASS  {name}")
        else:
            self.failed += 1
            self.lines.append(f"FAIL  {name}" + (f" — {detail}" if detail else ""))

    def info(self, text):
        self.lines.append(f"INFO  {text}")


def gradient(width, height, seed=0):
    """A deterministic RGB test image (R by column, G by row, B diagonal)."""
    red = Image.frombytes("L", (width, 1), bytes((x * 3 + seed) & 255 for x in range(width))).resize((width, height))
    green = Image.frombytes("L", (1, height), bytes((y * 5 + seed * 7) & 255 for y in range(height))).resize((width, height))
    blue = Image.frombytes("L", (width, height), b"".join(
        bytes((x + y + seed * 13) & 255 for x in range(width)) for y in range(height)))
    return Image.merge("RGB", (red, green, blue))


def write_png(image, path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    core.atomic_write_bytes(path, core.encode_png(image))


def synthesize_session(folder, photos=13):
    """A session like the backend writes: `photos` stills (the last a 32x24 clip frame),
    plus one record whose files are missing and one that points outside the session."""
    folder = Path(folder)
    records = []
    for number in range(1, photos + 1):
        pid = f"P{number:03d}"
        clip = number == photos
        width, height = (32, 24) if clip else (64, 48)
        write_png(gradient(width, height, number), folder / "photos" / f"{pid}_hq.png")
        write_png(gradient(width, height, number + 100), folder / "photos" / f"{pid}_hs.png")
        records.append({"id": pid, "number": number, "entry": number, "frame": 1,
                        "kind": "clip-frame" if clip else "still", "width": width, "height": height,
                        "compressed": False, "hq": f"photos/{pid}_hq.png", "hs": f"photos/{pid}_hs.png"})
    records.append({"id": "P900", "hq": "photos/P900_hq.png", "hs": "photos/P900_hs.png"})
    records.append({"id": "P901", "hq": "../escape.png", "hs": "C:/Windows/win.ini"})
    manifest = {
        "schema": core.SESSION_SCHEMA, "app_version": core.APP_VERSION,
        "created_utc": "2026-11-28T20:00:00+00:00", "source": "replay", "camera_usb_id": "2770:9120",
        "model_id": "09 05 01 19", "complete": True, "error": None, "catalog_records": 30,
        "skipped_slots": [{"slot": 1, "marker": "0x01", "record_hex": "01 0a 80"}],
        "unsupported_stop": {"slot": 16, "marker": "0x5a", "remaining_records": 14},
        "entries": [], "photos": records,
        "decode_failures": [{"entry": 14, "frame": 1, "error": "bad data"}], "recovery_probe": None,
    }
    core.write_json(folder / core.MANIFEST, manifest)
    return folder


# ---------------------------------------------------------------------------
# --self-test


def check_tone_tables(log):
    c100 = core.tone_table(0, 100)
    log.check([c100[i] for i in (63, 64, 100, 191, 192)] == [0, 0, 72, 254, 255],
              "LUT b=0 c=+100: T[63]=0 T[64]=0 T[100]=72 T[191]=254 T[192]=255",
              str([c100[i] for i in (63, 64, 100, 191, 192)]))
    log.check(core.contrast_gain(100) == 2.0, "contrast c=+100 -> g = 2.0 exactly")
    tiny = core.contrast_gain(-100)
    log.check(2.2e-8 < tiny < 2.3e-8, "contrast c=-100 -> g = 2.235e-8 (not 0)", repr(tiny))
    log.check(set(core.tone_table(0, -100)) == {128}, "LUT c=-100: every entry 128")
    b50 = core.tone_table(50, 0)
    log.check(b50[0] == 50 and b50[204] == 254 and b50[205] == 255, "LUT b=+50 c=0")
    bm = core.tone_table(-100, 0)
    log.check(bm[100] == 0 and bm[101] == 1 and bm[255] == 155, "LUT b=-100 c=0")
    log.check(core.tone_table(0, 0) == core.IDENTITY, "LUT 0/0 is the identity")
    log.check(set(core.contrast_lut_for_gain(0.0)) == {127}, "contrast g == 0 -> every entry 127")
    c50 = core.contrast_lut(-50)
    log.check((c50[0], c50[100], c50[255]) == (64, 114, 191), "LUT c=-50 (g=0.5, f=64)")
    c37 = core.contrast_lut(37)
    log.check([c37[i] for i in (33, 34, 35, 200, 221, 222)] == [0, 0, 1, 227, 255, 255], "LUT c=+37 (k=34)")
    lc, both = core.contrast_lut(100), core.tone_table(50, 100)
    log.check(both[0] == lc[50] and both[50] == lc[100] and both[220] == lc[255], "brightness is applied before contrast")
    log.check(core.tone_table(500, -500) == core.tone_table(100, -100), "out-of-range settings clamp to +-100")
    monotonic = all(all(a <= b for a, b in zip(t, t[1:])) for t in core.lut_dump().values())
    log.check(monotonic, "all 64 --dump-luts tables are non-decreasing")
    log.check(core.round_setting(36.5) == 37 and core.round_setting(-36.5) == -37 and core.round_setting(140) == 100,
              "slider values round half away from zero and clamp")
    ramp = Image.frombytes("RGB", (256, 1), b"".join(bytes((v, 255 - v, (v * 7) & 255)) for v in range(256)))
    same = True
    for table in core.lut_dump().values():
        out = core.apply_tone(ramp, table).tobytes()
        if out != bytes(table[b] for b in ramp.tobytes()):
            same = False
    log.check(same, "Image.point(table*3) equals the per-byte definition on R, G and B")


def check_save_names(log):
    cases = [("holiday", 1, "bmp", "holiday001.bmp"), ("PalmClix 2026-11-28", 1, "png", "PalmClix 2026-11-28 001.png"),
             ("trip_", 12, "jpg", "trip_ 012.jpg"), ("Party 2", 7, "png", "Party 2 007.png"),
             ("Été", 3, "png", "Été003.png"), ("x", 1000, "png", "x1000.png")]
    for base, number, ext, expected in cases:
        name = core.file_name(base, number, ext)
        log.check(name == expected, f"save name {expected}", name)
    log.check(core.separator("abc") == "" and core.separator("abc1") == " " and core.separator("abc)") == " "
              and core.separator("") == " ", "separator: none after a letter, a space otherwise")
    log.check(core.base_name("  holiday.PNG ") == "holiday" and core.base_name(".bmp") == ".bmp"
              and core.base_name("PalmClix 2026-11-28") == "PalmClix 2026-11-28", "typed extension removed from the name")
    log.check(core.default_name(datetime(2026, 11, 28, 21, 5)) == "PalmClix 2026-11-28", "default Save name")
    bad = ["", "a:b", "x/y", 'say "hi"', "CON", "nul.txt", "com1", "LPT9.png", "name.", "name "]
    good = ["Holiday", "PalmClix 2026-11-28", "trip_2", "CONSOLE", "x.y"]
    log.check(all(core.windows_name_problem(n) for n in bad) and not any(core.windows_name_problem(n) for n in good),
              "Windows file-name rules (reserved devices, forbidden characters, trailing dot/space)")


def check_bmp(log):
    mydsc = bytes([0x42, 0x4d, 0x36, 0x10, 0x0e, 0x00, 0, 0, 0, 0, 0x36, 0, 0, 0, 0x28, 0, 0, 0,
                   0x80, 0x02, 0, 0, 0xe0, 0x01, 0, 0, 0x01, 0, 0x18, 0, 0, 0, 0, 0,
                   0x00, 0x10, 0x0e, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    for width, height in ((640, 480), (322, 240)):
        image = gradient(width, height, 3)
        data = core.encode_bmp(image)
        row = (width * 3 + 3) & ~3
        log.check(len(data) == 54 + row * height, f"BMP {width}x{height} is {54 + row * height} bytes", str(len(data)))
        fields = struct.unpack("<2sIHHIIiiHHIIiiII", data[:54])
        log.check(fields == (b"BM", 54 + row * height, 0, 0, 54, 40, width, height, 1, 24, 0, row * height, 0, 0, 0, 0),
                  f"BMP {width}x{height} header (BI_RGB, 24 bpp, bottom-up, no resolution)")
        r, g, b = image.getpixel((0, height - 1))
        tr, tg, tb = image.getpixel((width - 1, 0))
        last = 54 + (height - 1) * row + (width - 1) * 3
        log.check(tuple(data[54:57]) == (b, g, r) and tuple(data[last:last + 3]) == (tb, tg, tr),
                  f"BMP {width}x{height} pixel order (bottom-up BGR)")
        pad = row - width * 3
        log.check(all(data[54 + y * row + width * 3 + k] == 0 for y in range(height) for k in range(pad)),
                  f"BMP {width}x{height} row padding is zero")
        if width == 640:
            log.check(data[:54] == mydsc, "BMP 640x480 header is byte-identical to MyDSC's")
        with Image.open(io.BytesIO(data)) as back:
            back.load()
            log.check(back.convert("RGB").tobytes() == image.tobytes(), f"BMP {width}x{height} decodes back identically")


def check_gallery(log):
    log.check([core.page_count(n) for n in (0, 1, 12, 13, 26)] == [0, 1, 1, 2, 3], "page count (12 per page)")
    selection = core.toggle_page(set(), 0, 26)
    log.check(selection == set(range(12)), "SelectAll selects only the current page")
    log.check(core.toggle_page(selection, 0, 26) == set(), "SelectAll on a fully selected page deselects it")
    selection = core.toggle_page({3, 20}, 0, 26)
    log.check(selection == set(range(12)) | {20}, "partly selected page -> whole page; other pages untouched")
    selection = core.toggle_page(selection, 2, 26)
    log.check(selection == set(range(12)) | {20, 24, 25}, "last (partial) page selects its 2 photos")
    log.check(core.toggle_page(selection, 2, 26) == set(range(12)) | {20}, "last page toggles off alone")
    log.check(core.toggle_page({1}, 5, 26) == {1} and core.toggle_page(set(), 0, 0) == set(), "empty page: nothing happens")
    log.check(core.lcd_texts(0, 0, 0) == ("<SELECT>", "000", "<PAGE>", "00/00")
              and core.lcd_texts(3, 1, 26) == ("<SELECT>", "003", "<PAGE>", "02/03"), "LCD texts")
    log.check(core.gallery_line(10, 8) == "10 photos • 8 not saved yet" and core.gallery_line(1, 0) == "1 photo • all saved"
              and core.gallery_line(0, 0) == core.EMPTY_GALLERY, "gallery status wording")
    log.check(core.download_result(0, 0, 19, 0) == "No photos could be downloaded • 19 left on camera"
              and core.download_result(0, 0, None, 2) == "No photos could be downloaded"
              and core.download_result(0, 1, None, 0) == "No photos on the camera, 1 skipped"
              and core.download_result(7, 1, 19, 0) == "Downloaded 7 photos, 1 skipped • 19 left on camera",
              "download result wording")


def check_events(log):
    def fraction(text):
        event = core.parse_event(core.EVENT_PREFIX + text)
        return None if event is None else core.progress_fraction(event)

    def near(a, b):
        return a is not None and abs(a - b) < 1e-9
    log.check(near(fraction('{"event":"metadata","model_id":"09 05 01 19"}'), 0.03), "metadata -> 0.03")
    log.check(near(fraction('{"event":"catalog","entries":10,"photos":10}'), 0.07), "catalog -> 0.07")
    log.check(near(fraction('{"event":"chunk","entry":5,"total_entries":10,"completed_bytes":1536000,'
                            '"total_bytes":3072000}'), 0.435), "chunk half way -> 0.435")
    log.check(near(fraction('{"event":"photo","index":5,"total":10,"id":"P005"}'), 0.9), "photo 5/10 -> 0.90")
    log.check(near(fraction('{"event":"done","photos":10}'), 1.0), "done -> 1.0")
    log.check(fraction('{"event":"stage","stage":"transfer"}') is None, "stage leaves the bar alone")
    log.check(core.parse_event("Reading catalog") is None and core.parse_event("PALMCLIX_EVENT {broken") is None
              and core.parse_event('PALMCLIX_EVENT {"no_event":1}') is None, "non-event lines are diagnostics")
    log.check(core.failure_reason(2) == "The USB helper exited with code 2."
              and core.failure_reason(0xC0000005, None, None, "MemoryError")
              == "The USB helper crashed (exception 0xC0000005).\nMemoryError"
              and core.failure_reason(1, None, "USB timeout", "x") == "USB timeout"
              and core.failure_reason(1, "Camera not found", "USB timeout", "x") == "Camera not found",
              "failure text: error event, then manifest error, then how the helper ended + its last line")
    run = core.DownloadRun("2026-11-28_13-05-09_abcdef", Path("x.partial"), demo=False)
    catalog = run.handle_line(core.EVENT_PREFIX + json.dumps(
        {"event": "catalog", "entries": 9, "photos": 10, "skipped_slots": 1, "unsupported_stop": True,
         "total_bytes": 100, "markers": ["0x56"]}))
    chunk = run.handle_line(core.EVENT_PREFIX + '{"event":"chunk","entry":3,"total_entries":9,'
                                                '"completed_bytes":50,"total_bytes":100}')
    run.handle_line(core.EVENT_PREFIX + '{"event":"warning","message":"slot 1 skipped"}')
    error = run.handle_line(core.EVENT_PREFIX + '{"event":"error","message":"USB timeout"}')
    run.handle_line("[PYI-1234:ERROR] Failed to execute script")
    log.check(catalog.get("status") == "Camera: 10 photos • 1 skipped • some left on camera"
              and catalog.get("progress") == "Reading 9 items…" and chunk.get("progress") == "Receiving photo 3/9"
              and error.get("status") == "USB error" and run.last_error == "USB timeout"
              and run.warnings == ["slot 1 skipped"] and run.last_diagnostic is None,
              "download progress wording, warnings and the last error")


def check_session_ids(log):
    sid = core.make_session_id(datetime(2026, 11, 28, 13, 5, 9))
    log.check(core.is_valid_session_id(sid) and sid.startswith("2026-11-28_13-05-09_") and len(sid) == 26,
              "session id yyyy-MM-dd_HH-mm-ss_<6 hex>", sid)
    log.check(not any(core.is_valid_session_id(s) for s in ("../2026-11-28_13-05-09_abcdef", "2026-11-28_13-05-09_ABCDEF",
                                                            "2026-11-28_13-05-09_abcdef.partial",
                                                            "2026-11-28_13-05-09_abcdef\n")),
              "malformed session ids are refused")
    library = core.SessionLibrary(Path("lib"))
    log.check(library.staging_folder(sid) == Path("lib", "Sessions", sid + ".partial")
              and library.folder(sid) == Path("lib", "Sessions", sid), "staging Sessions\\<id>.partial -> Sessions\\<id>")


def check_synthetic_session(log, scratch):
    folder = synthesize_session(scratch / "Library" / "Sessions" / "2026-11-28_20-00-00_abc123")
    manifest = core.SessionManifest.load(folder)
    log.check([p.id for p in manifest.photos] == [f"P{n:03d}" for n in range(1, 14)], "synthetic session: 13 photos in order")
    log.check(manifest.dropped_photos == ["P900", "P901"], "records with missing or escaping files are ignored",
              str(manifest.dropped_photos))
    log.check(manifest.photos[12].is_clip_frame and not manifest.photos[0].is_clip_frame, "clip-frame kind recognised")
    log.check(manifest.skipped_slots == [(1, "0x01")] and manifest.unsupported_stop == {
        "slot": 16, "marker": "0x5a", "remaining_records": 14} and len(manifest.decode_failures) == 1
        and manifest.complete and manifest.error is None, "skipped_slots / unsupported_stop / decode_failures parsed")
    log.check(manifest.created_date == datetime(2026, 11, 28, 20, 0, tzinfo=timezone.utc)
              and manifest.created_date.timestamp() == 1_795_896_000, "created_utc parsed")
    log.check(all(core.resolve_relative(folder, bad) is None for bad in
                  ("../x", "C:/x", "..\\x", "/etc/hosts", "\\\\server\\x", "~/x", "photos/../../x", "a:b")),
              "manifest paths cannot leave the session folder")
    store = core.PhotoStore()
    store.open(manifest)
    store.load_all()
    log.check(store.unsaved_count == 13, "unsaved count 13 before saving")
    store.mark_saved(["P001", "P003"])
    again = core.AppState.load(folder)
    log.check(again.saved == {"P001", "P003"} and again.unsaved_count(manifest.photos) == 11,
              "app_state.json {\"saved\": [...]} round trip -> 11 unsaved")
    log.check(store.thumbnails_loaded == 13 and not store.load_errors, "13 thumbnail bases decoded")
    thumb = store.thumbnail(0)
    log.check(thumb is not None and thumb.size == core.THUMB_SIZE, "thumbnails are 69x50")
    full = store.processed_full(12)
    log.check(full is not None and full.size == (32, 24), "full-resolution clip frame 32x24")
    log.check(store.full_base(0, True).tobytes() == gradient(64, 48, 1).tobytes()
              and store.full_base(0, False).tobytes() == gradient(64, 48, 101).tobytes(),
              "HQ and HS bases decode bit-exact")
    store.set_preview(core.ToneSettings(40, 30, True))
    log.check(store.thumbnail(0).tobytes() == core.apply_tone(core.thumbnail_base(gradient(64, 48, 1)),
                                                              core.tone_table(40, 30)).tobytes(),
              "thumbnails follow the Image Process preview")
    for contents, label in (("{ not json", "corrupt manifest"), ('{"schema":"palmclix-session/1","photos":[]}', "wrong schema")):
        bad = scratch / f"bad-{len(label)}"
        bad.mkdir(parents=True, exist_ok=True)
        (bad / core.MANIFEST).write_text(contents, encoding="utf-8")
        try:
            core.SessionManifest.load(bad)
            refused = False
        except core.SessionError:
            refused = True
        log.check(refused, f"{label} -> empty gallery")
    try:
        core.SessionManifest.load(scratch / "missing")
        log.check(False, "missing session -> empty gallery")
    except core.SessionError:
        log.check(True, "missing session -> empty gallery")
    return store


def check_library(log, scratch):
    library = core.SessionLibrary(scratch / "Housekeeping")

    def make(sid, staging=False, photos=0, saved=(), failures=0, recovery=False, manifest=None, with_manifest=True):
        folder = library.staging_folder(sid) if staging else library.folder(sid)
        (folder / "photos").mkdir(parents=True, exist_ok=True)
        records = []
        for number in range(1, photos + 1):
            pid = f"P{number:03d}"
            (folder / "photos" / f"{pid}_hq.png").write_bytes(b"\0")
            records.append({"id": pid, "number": number, "hq": f"photos/{pid}_hq.png", "hs": f"photos/{pid}_hq.png"})
        probe = None
        if recovery:
            (folder / "recovery").mkdir(exist_ok=True)
            (folder / "recovery" / "EXPERIMENTAL_extra_stream.pgm").write_bytes(b"\0")
            probe = {"status": "unverified-candidate-saved", "candidate_path": "recovery/EXPERIMENTAL_extra_stream.pgm"}
        body = {"schema": core.SESSION_SCHEMA, "complete": True, "photos": records,
                "decode_failures": [{"entry": 90 + k, "frame": 1, "error": "bad data"} for k in range(failures)],
                "recovery_probe": probe}
        if with_manifest:
            (folder / core.MANIFEST).write_text(manifest if manifest is not None else json.dumps(body), encoding="utf-8")
        if saved:
            core.AppState(set(saved)).write(folder)
        return folder

    def age(folder):
        old = time.time() - 2 * 86400
        for base, dirs, files in os.walk(folder):
            for name in dirs + files:
                os.utime(os.path.join(base, name), (old, old))
        os.utime(folder, (old, old))

    current_id = "2026-11-27_10-00-00_aaaaaa"
    current = make(current_id, photos=3, saved=["P001"], failures=1, recovery=True)
    all_saved = make("2026-11-26_09-00-00_bbbbbb", photos=2, saved=["P001", "P002"])
    lost = make("2026-11-25_08-00-00_cccccc", photos=2)
    unreadable = make("2026-11-24_07-00-00_dddddd", manifest="{ not json")
    crashed = make("2026-11-23_06-00-00_eeeeee", staging=True, with_manifest=False)
    crashed_photos = make("2026-11-22_05-00-00_abcdef", staging=True, photos=2)
    in_use = make("2026-11-28_12-00-00_ffffff", staging=True, with_manifest=False)
    (library.sessions_folder / "My notes").mkdir()
    (library.sessions_folder / "desktop.ini").write_bytes(b"")
    age(crashed)
    age(crashed_photos)
    names = [f.path.name for f in library.managed_folders()]
    log.check(names == [p.name for p in (crashed_photos, crashed, unreadable, lost, all_saved, current, in_use)],
              "library: only <id> and <id>.partial folders are PalmClix's", str(names))
    manifest = core.SessionManifest.load(current)
    log.check(manifest.recovery_candidate is not None and manifest.recovery_candidate.name == "EXPERIMENTAL_extra_stream.pgm",
              "manifest: Recovery Lab candidate found")
    plan = library.replacement_plan(current_id, manifest, core.AppState.load(current))
    log.check(plan.folders == [crashed_photos, crashed, unreadable, lost, all_saved, current],
              "replace: the current session and every left-over folder, except staging in use and foreign files",
              str([p.name for p in plan.folders]))
    log.check((plan.unsaved_photos, plan.hidden_unsaved_photos, plan.undecoded_photos, plan.recovery_streams,
               plan.unreadable_folders) == (2, 4, 1, 1, 1) and plan.needs_consent and plan.has_hidden_data,
              "replace: counts unsaved, hidden unsaved, undecodable, Recovery Lab and unreadable data")
    log.check(plan.revealable == [crashed_photos, unreadable, lost, current],
              "replace: Show in Explorer offers exactly the folders with hidden data")
    text = core.replace_prompt_message(plan, False)
    log.check(text == ("2 photo(s) downloaded earlier haven't been saved yet. Downloading again replaces them with the "
                       "photos now on the camera.\n\nIt also deletes 4 unsaved photos from earlier downloads, the raw "
                       "camera data of 1 photo that could not be decoded, an unverified Recovery Lab stream and 1 earlier "
                       "download folder that PalmClix cannot open, which PalmClix does not show. Click Show in Explorer "
                       "to keep a copy first."), "replace question names everything it deletes", text)
    plain = core.ReplacementPlan(unsaved_photos=3)
    log.check(core.replace_prompt_message(plain, True) == ("3 photo(s) downloaded earlier haven't been saved yet. "
                                                           "Downloading again replaces them with the offline demo photos.")
              and not plain.has_hidden_data and not core.ReplacementPlan().needs_consent,
              "replace question: the Mac wording; the demo names the demo photos")
    log.check(library.newest_session()[0] == current_id
              and library.newest_session(excluding=current_id)[0] == "2026-11-26_09-00-00_bbbbbb",
              "launch fallback: the newest session that opens (never a staging folder)")
    new_session = make("2026-11-28_13-00-00_123456", photos=1, saved=["P001"])
    removed = library.remove(plan.folders + [new_session], keeping=new_session)
    log.check([f.path for f in library.managed_folders()] == [in_use, new_session]
              and (library.sessions_folder / "My notes").is_dir() and len(removed) == len(plan.folders)
              and all(line.startswith("Removed") for line in removed),
              "adopting a download removes exactly the planned folders", "; ".join(removed))
    quiet = library.replacement_plan(None, None, core.AppState())
    log.check(quiet.folders == [new_session] and not quiet.needs_consent, "fully saved folders go without a question")


def check_exports(log, scratch):
    folder = scratch / "Saved"
    base = gradient(322, 240, 7)
    source = folder / "base.png"
    write_png(base, source)
    record = core.PhotoRecord("P001", 1, 1, 1, "still", 322, 240, False, source, source)
    tone = core.ToneSettings(40, 30, True)
    processed = base.point(core.tone_table(40, 30) * 3)
    for fmt in ("png", "bmp"):
        for settings, expected, label in ((core.NEUTRAL, base, "0/0"), (tone, processed, "40/30")):
            target = folder / f"out {label.replace('/', '-')}.{core.format_extension(fmt)}"
            core.export_photo(record, target, fmt, settings)
            back = core.open_rgb(target)
            log.check(back.tobytes() == expected.tobytes(), f"{fmt.upper()} save at {label} is bit-exact")
    jpeg = folder / "out.jpg"
    core.export_photo(record, jpeg, "jpeg", tone)
    log.check(core.open_rgb(jpeg).size == (322, 240), "JPEG save decodes at 322x240")
    missing = core.PhotoRecord("P002", 2, 2, 1, "still", 322, 240, False, folder / "missing_hq.png", source)
    core.export_photo(missing, folder / "fallback.png", "png", core.NEUTRAL)
    log.check((folder / "fallback.png").is_file(), "a missing base falls back to the other quality")
    log.check(not [p for p in folder.iterdir() if p.name.startswith(".palmclix-")], "no temporary files are left behind")
    first = core.unique_folder(folder, datetime(2026, 11, 28, 13, 5, 9))
    first.mkdir()
    log.check(first.name == "2026-11-28_13-05-09"
              and core.unique_folder(folder, datetime(2026, 11, 28, 13, 5, 9)).name == "2026-11-28_13-05-09-2",
              "Transfer folders are unique")


def check_artwork_and_frame(log):
    art = core.Artwork()
    log.check(not art.missing, f"all {len(core.ARTWORK_NAMES)} artwork images load", ", ".join(art.missing))
    log.info(f"artwork folder: {core.ASSETS}")
    if art.missing and not art.complete:
        return
    log.check(art.images["MainShaped"].size == (core.W, core.H), "MainShaped is 538x480")
    if core.FROZEN:
        log.check(core.ICON_PNG.is_file(), "the window icon is bundled")
    font = core.load_font(11)
    log.info(f"font: {getattr(font, 'path', 'Pillow default')}")
    thumbs = {i: gradient(69, 50, i) for i in range(26)}
    state = core.FrameState(status="Downloaded 26 photos, 1 skipped", progress="26 photos • 26 not saved yet",
                            fraction=0.5, photo_count=26, page=0, selected=frozenset({0, 2}), hovered_photo=1,
                            hovered_button="ImageAdjust", busy=True, clip_frames=frozenset({3}))
    frame = core.compose_frame(state, art, font, thumbs.get)
    empty = core.compose_frame(core.FrameState(), art, font)
    for label, image in (("main", frame), ("empty", empty)):
        body = image.getpixel((60, 250))
        log.check(image.size == (core.W, core.H) and image.getpixel((3, 3)) == core.KEY, f"{label}: corner (3,3) is the colour key")
        log.check(body[2] > body[0] and body[2] > 90, f"{label}: camera body at (60,250) is bluish", str(body))
        outside = sum(1 for y in range(0, core.H, 2) for x in range(0, core.W, 2)
                      if art.mask.getpixel((x, y)) == 0 and image.getpixel((x, y)) != core.KEY)
        log.check(outside == 0, f"{label}: nothing is drawn outside the camera body", f"{outside} pixels")
    lcd = [x for y in range(core.SEGMENT_TOP, core.SEGMENT_TOP + 22) for x in range(core.W)
           if core.is_lcd_ink(frame.getpixel((x, y)))]
    log.check(any(x < 189 for x in lcd) and any(x >= 340 for x in lcd)
              and all(core.SELECT_SEGMENT_X <= x < 189 or core.PAGE_SEGMENT_X <= x < 454 for x in lcd),
              "LCD text in RGB(255,100,100) inside the SELECT and PAGE segments")
    x, y, w, h = core.cell_rect(0)
    log.check(frame.crop((x + 4, y + 4, x + 4 + 69, y + 4 + 50)).tobytes() == thumbs[0].tobytes(),
              "thumbnail drawn inside its 4-pixel frame")
    x, y, _, _ = core.cell_rect(3)
    badge = art.images["AVI_Logo"].convert("RGB")
    log.check(frame.crop((x + 45, y + 40, x + 73, y + 54)).tobytes() == badge.tobytes(), "AVI badge on clip frames")
    log.check(frame.crop((173, 393, 215, 429)).tobytes() == art.images["Download4"].convert("RGB").tobytes(),
              "Download shows its busy artwork")
    log.check(core.TIPS == {"Minimize": "Minimize (Ctrl+M)", "About": "About", "Exit": "Exit (Alt+F4)",
                            "SelectAll": "Select all photos in this page (Ctrl+Alt+A)", "Save": "Save photos (Ctrl+S)",
                            "Download": "Download photos (Ctrl+D)", "Twain": "Transfer photos (Ctrl+T)",
                            "PreviousPage": "Page up (Ctrl+[)", "NextPage": "Page down (Ctrl+])",
                            "ImageAdjust": "Edit image (Ctrl+E)"}, "tooltips: original wording + Windows shortcut")
    start = time.perf_counter()
    for step in range(40):
        core.compose_frame(state, art, font, thumbs.get)
    log.info(f"camera window redraw: {(time.perf_counter() - start) / 40 * 1000:.1f} ms")
    start = time.perf_counter()
    for step in range(200):
        table = core.tone_table(step % 201 - 100, (step * 7) % 201 - 100)
        for k in range(12):
            core.apply_tone(thumbs[k], table)
    log.info(f"slider step, 12 thumbnails re-processed: {(time.perf_counter() - start) / 200 * 1000:.2f} ms")


def check_dialog_geometry(log):
    size = (340, 304)
    screen = (0, 0, 1440, 900)
    right = core.image_process_origin(size, (451, 104, 538, 480), screen)
    left = core.image_process_origin(size, (890, 104, 538, 480), screen)
    centred = core.image_process_origin(size, (0, 0, 538, 480), (0, 0, 600, 500))
    log.check(right == (997, 214) and left == (542, 214) and centred == (99, 88),
              "ImageProcess opens beside the camera (right, else left, else centred)", f"{right} {left} {centred}")
    log.check(core.IMAGE_PROCESS_SIZE == (340, 276) and core.IMAGE_PROCESS_LAYOUT["ok"] == (226, 236, 100, 28),
              "ImageProcess: spec 1.2 client size and rectangles")
    log.check(core.zoom_in(1.0) == 1.5 and core.zoom_out(1.0) == 0.75 and core.zoom_in(4.0) == 4.0
              and core.zoom_out(0.25) == 0.25, "Close-Up zoom steps")
    log.check(core.closeup_size((640, 480), (1920, 1080)) == (640, 480) and core.closeup_size((32, 24), (1920, 1080))
              == (320, 240) and core.closeup_title(0, 10) == "Photo close-up — Photo 1 of 10",
              "Close-Up size and title")


def check_settings(log, scratch):
    path = scratch / "settings.json"
    log.check(core.ToneSettings.from_settings(core.load_settings(path)) == core.NEUTRAL,
              "settings default to 0 / 0 / High Quality")
    data = {}
    core.ToneSettings(25, -10, False).store(data)
    core.save_settings(path, data)
    back = core.load_settings(path)
    log.check(core.ToneSettings.from_settings(back) == core.ToneSettings(25, -10, False) and back["quality"] == 0,
              "settings round trip (quality 0 = High Speed)")
    legacy = {"format": "both", "profile": "legacy", "import_parent": "C:\\x", "last_import": "C:\\y",
              "demo_capture": "C:\\z.pcap", "window_pos": [10, 20]}
    log.check(core.migrate_settings(legacy) and legacy == {"save_format": "png", "window_pos": [10, 20]},
              "1.1 settings: keys removed, 'both' -> Save format png", str(legacy))
    jpeg = {"format": "jpeg"}
    core.migrate_settings(jpeg)
    kept = {"format": "png", "save_format": "bmp"}
    core.migrate_settings(kept)
    log.check(jpeg == {"save_format": "jpeg"} and kept == {"save_format": "bmp"} and not core.migrate_settings(kept),
              "1.1 format 'jpeg' -> jpeg; an existing Save format wins")
    log.check(core.ToneSettings.from_settings({"brightness": 400, "contrast": "-7", "quality": 5})
              == core.ToneSettings(100, -7, True), "settings are clamped")


def check_fixture(log, directory):
    try:
        manifest = core.SessionManifest.load(directory)
    except core.SessionError as exc:
        log.check(False, f"load fixture session {directory}", str(exc))
        return
    photos = manifest.photos
    log.check(photos and not manifest.dropped_photos, f"fixture: {len(photos)} photos load, none dropped")
    log.check([p.number for p in photos] == list(range(1, len(photos) + 1)), "fixture: photos in gallery order")
    store = core.PhotoStore()
    store.open(manifest)
    store.load_all()
    log.check(store.thumbnails_loaded == len(photos) and not store.load_errors, "fixture: every base decodes",
              "; ".join(store.load_errors))
    def size_ok(index, photo):
        image = store.full_base(index, True)
        return image is not None and (photo.width <= 0 or image.size == (photo.width, photo.height))
    log.check(all(size_ok(i, p) for i, p in enumerate(photos)), "fixture: decoded sizes match the manifest")
    clips = sum(p.is_clip_frame for p in photos)
    log.info(f"fixture: {len(photos)} photos, {clips} clip frame(s), {len(manifest.skipped_slots)} skipped slot(s)")


def run_self_test(report_path, session_dir=None) -> int:
    log = Report()
    log.info(f"PalmClix for Windows {core.APP_VERSION} self-test, "
             f"{'packaged' if core.FROZEN else 'source'}, Python {sys.version.split()[0]}")
    scratch = Path(tempfile.mkdtemp(prefix="palmclix-self-test-"))
    try:
        for step in (check_tone_tables, check_save_names, check_bmp, check_gallery, check_events, check_session_ids,
                     lambda lg: check_synthetic_session(lg, scratch), lambda lg: check_library(lg, scratch),
                     lambda lg: check_exports(lg, scratch), check_artwork_and_frame, check_dialog_geometry,
                     lambda lg: check_settings(lg, scratch)):
            try:
                step(log)
            except Exception:
                log.check(False, "self-test step crashed", traceback.format_exc().strip().replace("\n", " | "))
        if session_dir:
            try:
                check_fixture(log, Path(session_dir))
            except Exception:
                log.check(False, "fixture session check crashed", traceback.format_exc().strip().replace("\n", " | "))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    verdict = "SELF-TEST PASSED" if log.failed == 0 else "SELF-TEST FAILED"
    log.lines.append(f"{verdict}: {log.passed} passed, {log.failed} failed")
    Path(report_path).write_text("\n".join(log.lines) + "\n", encoding="utf-8")
    return 0 if log.failed == 0 else 1


# ---------------------------------------------------------------------------
# --dump-luts and --render-snapshots


def dump_luts(path) -> int:
    Path(path).write_text(json.dumps(core.lut_dump()) + "\n", encoding="ascii")
    return 0


def closeup_snapshot(image, zoom=0.5):
    """The Close-Up's content: the photo at `zoom`, centred in a window sized for 100 %."""
    width, height = core.closeup_size(image.size, (1920, 1080))
    canvas = Image.new("RGB", (width, height), (51, 51, 51))
    shown = core.zoomed(image, zoom)
    canvas.paste(shown, ((width - shown.width) // 2, (height - shown.height) // 2))
    return canvas


def render_snapshots(out_dir, session_dir=None) -> int:
    """main.png (photos 1 and 3 selected, photo 2 under the mouse), main_adjusted.png
    (brightness 40 / contrast 30), main_empty.png and closeup.png (photo 1 at 50 %)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    scratch = None
    try:
        if session_dir is None:
            scratch = Path(tempfile.mkdtemp(prefix="palmclix-snapshots-"))
            session_dir = synthesize_session(scratch / "2026-11-28_20-00-00_abc123")
        manifest = core.SessionManifest.load(session_dir)
        art = core.Artwork()
        if not art.complete:
            raise RuntimeError(f"camera artwork missing in {core.ASSETS}")
        font = core.load_font(11)
        store = core.PhotoStore()
        store.open(manifest)
        store.load_all()
        count = len(store.photos)
        clips = frozenset(i for i, p in enumerate(store.photos) if p.is_clip_frame)

        def frame(**changes):
            state = core.FrameState(status=core.READY, progress=core.gallery_line(count, store.unsaved_count),
                                    photo_count=count, clip_frames=clips)
            for key, value in changes.items():
                setattr(state, key, value)
            return core.compose_frame(state, art, font, store.thumbnail)
        frame(selected=frozenset(i for i in (0, 2) if i < count),
              hovered_photo=1 if count > 1 else None).save(out / "main.png")
        store.set_preview(core.ToneSettings(40, 30, True))
        frame(progress=core.ToneSettings(40, 30, True).summary).save(out / "main_adjusted.png")
        store.set_preview(core.NEUTRAL)
        core.compose_frame(core.FrameState(), art, font).save(out / "main_empty.png")
        if count:
            closeup_snapshot(store.processed_full(0)).save(out / "closeup.png")
    finally:
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)
    return 0
