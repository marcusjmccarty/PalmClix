"""PalmClix for Windows 2.0, tested headless on any OS (no window, no USB).

The Windows app keeps everything except Tk and Win32 in windows/palmclix_core.py,
which most of this suite tests directly (with the Tk-free self-test and
build-check helpers). windows/palmclix_win.py runs as a subprocess through its
hidden verification flags, which are handled before any Tk window exists, and
WindowLogicTests drives its PalmClixApp with tkinter replaced by fakes, so no
Tcl interpreter or window is ever created. Every backend run is an offline
replay of a synthetic recording.
"""
import ast
import contextlib
import io
import json
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime, timezone
from unittest import mock

import numpy as np
from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[1]
WINDOWS = ROOT / 'windows'
for folder in (ROOT, WINDOWS, ROOT / 'tools'):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import build_checks  # noqa: E402
import decode_palmclix  # noqa: E402
import palmclix  # noqa: E402
import palmclix_core as core  # noqa: E402
import palmclix_selftest as selftest  # noqa: E402
from make_synthetic_captures import write_capture  # noqa: E402

GUI_SOURCES = ('palmclix_win.py', 'palmclix_core.py', 'palmclix_selftest.py')


def scratch():
    return tempfile.TemporaryDirectory(prefix='palmclix-win-test-', ignore_cleanup_errors=True)


def child_environment(folder):
    """A hidden-flag run that cannot reach the real settings, library or temp folder."""
    folder = pathlib.Path(folder)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', TEMP=str(folder), TMP=str(folder), TMPDIR=str(folder),
               PALMCLIX_LIBRARY_ROOT=str(folder / 'library'), PALMCLIX_SETTINGS=str(folder / 'settings.json'))
    env.pop('PALMCLIX_DEMO_CAPTURE', None)
    return env


def run_win(folder, *arguments):
    return subprocess.run([sys.executable, '-B', str(WINDOWS / 'palmclix_win.py'), *map(str, arguments)],
                          capture_output=True, text=True, timeout=300, env=child_environment(folder))


def pixels(path):
    with Image.open(path) as image:
        return image.convert('RGB')


class ToneTableTests(unittest.TestCase):
    def test_every_setting_matches_decode_palmclix(self):
        for b in range(-100, 101):
            self.assertEqual(core.brightness_lut(b), decode_palmclix.brightness_lut(b))
        for c in range(-100, 101):
            self.assertEqual(core.contrast_lut(c), decode_palmclix.contrast_lut(c), c)
            self.assertEqual(core.contrast_gain(c), decode_palmclix.contrast_gain(c))
        mismatches = [(b, c) for b in range(-100, 101) for c in range(-100, 101)
                      if core.tone_table(b, c) != decode_palmclix.image_process_lut(b, c)]
        self.assertEqual(mismatches, [])

    def test_dump_has_the_reference_shape(self):
        self.assertEqual(core.lut_dump(), decode_palmclix.lut_dump())
        self.assertEqual(core.LUT_CHECK_VALUES, decode_palmclix.LUT_CHECK_VALUES)

    def test_pil_point_is_bit_exact_with_adjust(self):
        rng = np.random.default_rng(2002)
        array = rng.integers(0, 256, (48, 64, 3), dtype=np.uint8)
        image = Image.fromarray(array, 'RGB')
        for b, c in ((0, 0), (40, 30), (-100, 100), (37, -50), (100, -100), (1, -1), (-37, 10)):
            out = np.asarray(core.apply_tone(image, core.tone_table(b, c)))
            np.testing.assert_array_equal(out, decode_palmclix.adjust(array, b, c), err_msg=f'{b}/{c}')

    def test_spot_values_and_clamping(self):
        self.assertEqual([core.tone_table(0, 100)[i] for i in (63, 64, 100, 191, 192)], [0, 0, 72, 254, 255])
        self.assertEqual(set(core.tone_table(0, -100)), {128})
        self.assertEqual(core.tone_table(0, 0), list(range(256)))
        self.assertEqual(core.tone_table(500, -500), core.tone_table(100, -100))
        self.assertEqual([core.round_setting(v) for v in (0.49, 0.5, -0.5, -36.5, 99.6, 250, -250)],
                         [0, 1, -1, -37, 100, 100, -100])

    def test_tone_settings(self):
        self.assertEqual(core.ToneSettings.from_settings({}), core.NEUTRAL)
        tone = core.ToneSettings.from_settings({'brightness': 250, 'contrast': '-7', 'quality': 0})
        self.assertEqual(tone, core.ToneSettings(100, -7, False))
        self.assertEqual(tone.summary, 'Brightness 100 • Contrast -7 • High Speed')
        self.assertTrue(core.ToneSettings.from_settings({'quality': 'x', 'brightness': True}).high_quality)
        data = {}
        core.ToneSettings(25, -10, True).store(data)
        self.assertEqual(data, {'brightness': 25, 'contrast': -10, 'quality': 1})


class ExportTests(unittest.TestCase):
    MYDSC_640 = bytes([0x42, 0x4d, 0x36, 0x10, 0x0e, 0x00, 0, 0, 0, 0, 0x36, 0, 0, 0, 0x28, 0, 0, 0,
                       0x80, 0x02, 0, 0, 0xe0, 0x01, 0, 0, 0x01, 0, 0x18, 0, 0, 0, 0, 0,
                       0x00, 0x10, 0x0e, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])

    def test_bmp_is_mydsc_format(self):
        for width, height in ((640, 480), (322, 240), (3, 2)):
            image = selftest.gradient(width, height, 5)
            data = core.encode_bmp(image)
            row = (width * 3 + 3) & ~3
            self.assertEqual(len(data), 54 + row * height)
            with Image.open(io.BytesIO(data)) as back:
                self.assertEqual(back.convert('RGB').tobytes(), image.tobytes())
            if width == 640:
                self.assertEqual(data[:54], self.MYDSC_640)
            # bottom-up BGR, zero padding
            r, g, b = image.getpixel((0, height - 1))
            self.assertEqual(tuple(data[54:57]), (b, g, r))
            self.assertTrue(all(data[54 + y * row + width * 3 + k] == 0
                                for y in range(height) for k in range(row - width * 3)))

    def test_exports_are_exact_and_atomic(self):
        with scratch() as folder:
            folder = pathlib.Path(folder)
            base = selftest.gradient(322, 240, 9)
            source = folder / 'P001_hq.png'
            selftest.write_png(base, source)
            record = core.PhotoRecord('P001', 1, 1, 1, 'still', 322, 240, False, source, folder / 'P001_hs.png')
            tone = core.ToneSettings(40, 30, True)
            expected = base.point(core.tone_table(40, 30) * 3).tobytes()
            for fmt in ('png', 'bmp'):
                target = folder / f'out.{core.format_extension(fmt)}'
                core.export_photo(record, target, fmt, tone)
                self.assertEqual(pixels(target).tobytes(), expected, fmt)
            core.export_photo(record, folder / 'out.jpg', 'jpeg', tone)
            with Image.open(folder / 'out.jpg') as jpeg:
                self.assertEqual((jpeg.format, jpeg.size), ('JPEG', (322, 240)))
            # The High Speed file is missing: the High Quality one stands in.
            core.export_photo(record, folder / 'speed.png', 'png', core.ToneSettings(0, 0, False))
            self.assertEqual(pixels(folder / 'speed.png').tobytes(), base.tobytes())
            self.assertEqual([p.name for p in folder.iterdir() if p.name.startswith('.palmclix-')], [])
            self.assertEqual([core.format_extension(k) for k in core.SAVE_FORMAT_KEYS], ['png', 'jpg', 'bmp'])
            self.assertEqual([core.format_title(k) for k in core.SAVE_FORMAT_KEYS],
                             ['PNG (lossless)', 'JPEG', 'BMP (original format)'])


class NamingTests(unittest.TestCase):
    def test_save_names(self):
        cases = [('holiday', 1, 'bmp', 'holiday001.bmp'), ('Holiday', 12, 'png', 'Holiday012.png'),
                 ('PalmClix 2026-11-28', 1, 'png', 'PalmClix 2026-11-28 001.png'), ('trip_', 12, 'jpg', 'trip_ 012.jpg'),
                 ('Party 2', 7, 'png', 'Party 2 007.png'), ('Été', 3, 'png', 'Été003.png'), ('x', 1000, 'png', 'x1000.png')]
        for base, number, extension, expected in cases:
            self.assertEqual(core.file_name(base, number, extension), expected)
        self.assertEqual(core.base_name('  holiday.PNG '), 'holiday')
        self.assertEqual(core.base_name('holiday.jpeg'), 'holiday')
        self.assertEqual(core.base_name('.bmp'), '.bmp')
        self.assertEqual(core.base_name('Holiday 2026.txt'), 'Holiday 2026.txt')

    def test_default_name_uses_the_download_date(self):
        with scratch() as folder:
            session = selftest.synthesize_session(pathlib.Path(folder) / 'S')
            manifest = core.SessionManifest.load(session)
        local = datetime(2026, 11, 28, 20, 0, tzinfo=timezone.utc).astimezone()
        self.assertEqual(core.default_save_name(manifest), 'PalmClix ' + local.strftime('%Y-%m-%d'))
        self.assertEqual(core.default_save_name(None), 'PalmClix ' + datetime.now().strftime('%Y-%m-%d'))

    def test_windows_name_rules(self):
        for bad in ('', 'a:b', 'a/b', 'a\\b', 'a*b', 'a?b', 'a"b', 'a<b', 'a>b', 'a|b', 'tab\tname',
                    'CON', 'con', 'Nul.txt', 'COM1', 'lpt9.png', 'COM¹', 'CONOUT$', 'name.', 'name ', 'x' * 201):
            self.assertIsNotNone(core.windows_name_problem(bad), repr(bad))
        for good in ('Holiday', 'PalmClix 2026-11-28', 'trip_2', 'CONSOLE', 'COM10', 'x.y', 'Été 2026'):
            self.assertIsNone(core.windows_name_problem(good), good)

    def test_path_length_counts_the_temporary_file(self):
        # Every photo is first written to '.palmclix-XXXXXXXX.tmp' beside it (atomic_write_bytes).
        with scratch() as folder:
            handle, name = tempfile.mkstemp(prefix=core.TEMPORARY_PREFIX, suffix=core.TEMPORARY_SUFFIX, dir=folder)
            os.close(handle)
            self.assertEqual(len(pathlib.Path(name).name), core.TEMPORARY_NAME_LENGTH)
        self.assertEqual(core.TEMPORARY_NAME_LENGTH, 22)
        root = 'C:\\' + 'p' * 100

        def folder_of(length):
            return root + '\\' + 'f' * (length - len(root) - 1)
        names = ['holiday001.png', 'holiday002.png']                 # 14 characters: the temporary name is longer
        self.assertIsNone(core.path_too_long(folder_of(236), names))  # 236 + 1 + 22 = 259
        self.assertEqual(core.path_too_long(folder_of(237), names), pathlib.Path(folder_of(237)) / 'holiday001.png')
        long_names = ['x' * 30 + '001.png']                           # 37 characters: the photo's own name is longer
        self.assertIsNone(core.path_too_long(folder_of(221), long_names))
        self.assertIsNotNone(core.path_too_long(folder_of(222), long_names))
        self.assertEqual(core.path_too_long(folder_of(248), []), pathlib.Path(folder_of(248)))   # CreateDirectory
        self.assertIsNone(core.path_too_long(folder_of(247), []))
        self.assertEqual(core.windows_length('a\U0001f4f7b'), 4)    # UTF-16: the camera emoji counts twice


class GalleryAndWordingTests(unittest.TestCase):
    def test_pages_and_select_page(self):
        self.assertEqual([core.page_count(n) for n in (0, 1, 12, 13, 26)], [0, 1, 1, 2, 3])
        self.assertEqual(list(core.page_indices(2, 26)), [24, 25])
        self.assertEqual(core.toggle_page(set(), 0, 26), set(range(12)))
        self.assertEqual(core.toggle_page(set(range(12)), 0, 26), set())
        self.assertEqual(core.toggle_page({3, 20}, 0, 26), set(range(12)) | {20})
        self.assertEqual(core.toggle_page({1}, 5, 26), {1})
        self.assertTrue(core.is_page_fully_selected({24, 25}, 2, 26))
        self.assertFalse(core.is_page_fully_selected(set(), 0, 0))

    def test_lcd_and_status_lines(self):
        self.assertEqual(core.lcd_texts(0, 0, 0), ('<SELECT>', '000', '<PAGE>', '00/00'))
        self.assertEqual(core.lcd_texts(3, 1, 26), ('<SELECT>', '003', '<PAGE>', '02/03'))
        self.assertEqual(core.lcd_texts(1, 9, 13), ('<SELECT>', '001', '<PAGE>', '02/02'))
        self.assertEqual(core.gallery_line(10, 8), '10 photos • 8 not saved yet')
        self.assertEqual(core.gallery_line(1, 0), '1 photo • all saved')
        self.assertEqual(core.gallery_line(0, 0), 'Download →')
        self.assertEqual(core.READY, 'Ready — connect PalmClix')
        self.assertEqual(core.download_result(7, 1, 19, 0), 'Downloaded 7 photos, 1 skipped • 19 left on camera')
        self.assertEqual(core.download_result(0, 0, 19, 0), 'No photos could be downloaded • 19 left on camera')
        self.assertEqual(core.download_result(0, 1, None, 0), 'No photos on the camera, 1 skipped')
        self.assertEqual(core.download_result(1, 0, None, 0), 'Downloaded 1 photo')

    def test_download_problems_alert(self):
        with scratch() as folder:
            manifest = core.SessionManifest.load(selftest.synthesize_session(pathlib.Path(folder) / 'S'))
        title, text = core.download_problems(manifest, ['w1', 'w2', 'w3', 'w4', 'w5', 'w6', 'w7'])
        self.assertEqual(title, 'Some photos were not downloaded')
        self.assertIn('14 catalog entries from slot 16 on use a picture mode (marker 0x5a)', text)
        self.assertIn('1 photo could not be decoded and are not shown.', text)
        self.assertIn('• w6', text)
        self.assertNotIn('w7', text)
        manifest.photos, manifest.unsupported_stop, manifest.decode_failures = [], None, [{'entry': 1}]
        self.assertEqual(core.download_problems(manifest, [])[0], 'No photos were downloaded')
        manifest.decode_failures = []
        self.assertIsNone(core.download_problems(manifest, ['skipped slot 1']))


class EventTests(unittest.TestCase):
    def event(self, **payload):
        return core.EVENT_PREFIX + json.dumps(payload)

    def test_parsing_and_fractions(self):
        self.assertIsNone(core.parse_event('PASS: Full USB transfer sequence matches recorded XP session.'))
        self.assertIsNone(core.parse_event('PALMCLIX_EVENT {broken'))
        self.assertIsNone(core.parse_event('PALMCLIX_EVENT [1, 2]'))
        fractions = [core.progress_fraction(core.parse_event(line)) for line in (
            self.event(event='metadata', model_id='09 05 01 19'), self.event(event='catalog', entries=10),
            self.event(event='chunk', completed_bytes=1536000, total_bytes=3072000),
            self.event(event='photo', index=5, total=10), self.event(event='done', photos=10),
            self.event(event='stage', stage='decode'), self.event(event='chunk', completed_bytes='x'))]
        expected = [0.03, 0.07, 0.435, 0.9, 1.0, None, 0.07]
        for got, want in zip(fractions, expected):
            if want is None:
                self.assertIsNone(got)
            else:
                self.assertAlmostEqual(got, want)

    def test_failure_reasons(self):
        self.assertEqual(core.failure_reason(1, 'Camera not found', 'USB timeout', 'x'), 'Camera not found')
        self.assertEqual(core.failure_reason(1, None, 'USB timeout', 'x'), 'USB timeout')
        self.assertEqual(core.failure_reason(2), 'The USB helper exited with code 2.')
        self.assertEqual(core.failure_reason(-9, None, None, 'MemoryError'), 'The USB helper crashed (signal 9).\nMemoryError')
        self.assertEqual(core.exit_description(0xC0000005), 'crashed (exception 0xC0000005)')
        self.assertEqual(core.exit_description(None), 'could not be started')

    def test_download_run_wording(self):
        run = core.DownloadRun('2026-11-28_13-05-09_abcdef', pathlib.Path('x.partial'), demo=True)
        updates = [run.handle_line(line) for line in (
            self.event(event='metadata', model_id='09 05 01 19'),
            self.event(event='catalog', entries=9, photos=10, skipped_slots=1, unsupported_stop=False,
                       total_bytes=946000, markers=['0x56', '0x76']),
            self.event(event='stage', stage='transfer'),
            self.event(event='chunk', entry=3, total_entries=9, completed_bytes=473000, total_bytes=946000),
            self.event(event='transfer', index=3, total=9),
            self.event(event='stage', stage='decode'),
            self.event(event='photo', index=4, total=10, id='P004'),
            self.event(event='warning', message='Catalog slot 1 skipped'),
            self.event(event='recovery', status='unverified-candidate-saved'),
            self.event(event='done', photos=10, entries=9, output='/x'),
            self.event(event='mystery'),
            'Traceback (most recent call last):', '[PYI-123:ERROR] Failed to execute script', '   ',
            self.event(event='error', message='USB timeout'))]
        self.assertEqual(updates[0], {'log': ['Model ID: 09 05 01 19'], 'fraction': 0.03,
                                      'status': 'Camera model identified', 'progress': 'Model ID: 09 05 01 19'})
        self.assertEqual(updates[1]['status'], 'Camera: 10 photos • 1 skipped')
        self.assertEqual(updates[1]['progress'], 'Reading 9 items…')
        self.assertEqual(updates[1]['log'], ['Catalog: 9 entries, 10 photos, 1 skipped slot(s), 946000 bytes, markers 0x56 0x76'])
        self.assertEqual(updates[2], {'log': ['Starting USB transfer…']})
        self.assertEqual(updates[3]['progress'], 'Receiving photo 3/9')
        self.assertAlmostEqual(updates[3]['fraction'], 0.435)
        self.assertEqual(updates[4]['log'], ['Received item 3 of 9'])
        self.assertEqual(updates[5]['progress'], 'Decoding photos…')
        self.assertEqual(updates[6]['progress'], 'Decoding photo 4/10')
        self.assertEqual(updates[9]['progress'], 'Download complete')
        self.assertEqual(updates[10]['log'], ['Event mystery'])
        self.assertEqual(updates[14]['status'], 'Replay error')
        self.assertEqual(run.warnings, ['Catalog slot 1 skipped'])
        self.assertTrue(run.recovery_candidate)
        self.assertEqual(run.last_error, 'USB timeout')
        self.assertEqual(run.last_diagnostic, 'Traceback (most recent call last):')
        self.assertEqual(updates[13], {'log': []})
        empty = core.DownloadRun('id', pathlib.Path('x'), demo=False)
        self.assertEqual(empty.handle_line(self.event(event='catalog', entries=0, photos=0, unsupported_stop=True))['progress'],
                         'No supported photos on the camera')
        self.assertEqual(empty.handle_line(self.event(event='error', message='x'))['status'], 'USB error')


class SessionTests(unittest.TestCase):
    def test_manifest_loading(self):
        with scratch() as folder:
            session = selftest.synthesize_session(pathlib.Path(folder) / '2026-11-28_20-00-00_abc123')
            # Only one quality left for P002: the other stands in for it.
            (session / 'photos' / 'P002_hs.png').unlink()
            data = json.loads((session / core.MANIFEST).read_text(encoding='utf-8'))
            data['photos'].append(dict(data['photos'][0]))          # duplicate id
            data['photos'].append('not a record')
            (session / core.MANIFEST).write_text(json.dumps(data), encoding='utf-8')
            manifest = core.SessionManifest.load(session)
            self.assertEqual([p.id for p in manifest.photos], [f'P{n:03d}' for n in range(1, 14)])
            self.assertEqual(manifest.dropped_photos, ['P900', 'P901', '#16', '#17'])
            self.assertEqual(manifest.photos[1].hs, manifest.photos[1].hq)
            self.assertTrue(manifest.photos[12].is_clip_frame)
            self.assertEqual((manifest.source, manifest.model_id, manifest.catalog_records), ('replay', '09 05 01 19', 30))
            self.assertEqual(manifest.skipped_slots, [(1, '0x01')])
            self.assertEqual(manifest.created_date, datetime(2026, 11, 28, 20, tzinfo=timezone.utc))
            for contents in ('{ not json', '{"schema":"palmclix-session/1","photos":[]}', '{"schema":"palmclix-session/2"}', '[]'):
                (session / core.MANIFEST).write_text(contents, encoding='utf-8')
                with self.assertRaises(core.SessionError):
                    core.SessionManifest.load(session)
            with self.assertRaises(core.SessionError):
                core.SessionManifest.load(session / 'missing')

    def test_paths_cannot_leave_the_session(self):
        root = pathlib.Path('Session')
        self.assertEqual(core.resolve_relative(root, 'photos/P001_hq.png'), root / 'photos' / 'P001_hq.png')
        self.assertEqual(core.resolve_relative(root, 'photos//P001_hq.png'), root / 'photos' / 'P001_hq.png')
        for bad in ('../x.png', 'photos/../../x', './x', '/etc/hosts', '\\\\server\\share\\x', 'C:/Windows/x',
                    'C:x', '..\\x', 'photos\\x.png', '~/x', 'x.png:stream', '', None, 7):
            self.assertIsNone(core.resolve_relative(root, bad), repr(bad))

    def test_session_ids(self):
        sid = core.make_session_id(datetime(2026, 11, 28, 13, 5, 9))
        self.assertRegex(sid, r'^2026-11-28_13-05-09_[0-9a-f]{6}$')
        self.assertTrue(core.is_valid_session_id(sid))
        with mock.patch.object(core.secrets, 'token_hex', return_value='0a1b2c') as token:
            self.assertEqual(core.make_session_id(datetime(2026, 11, 28, 13, 5, 9)), '2026-11-28_13-05-09_0a1b2c')
        token.assert_called_once_with(3)
        # Fixed ids: a random suffix of digits only would read the same in upper case.
        fixed = '2026-11-28_13-05-09_0a1b2c'
        self.assertTrue(core.is_valid_session_id('2026-11-28_13-05-09_123456'))
        for bad in ('../' + fixed, '2026-11-28_13-05-09_0A1B2C', fixed + '.partial', fixed + '\n', fixed[:-1],
                    fixed + '0', '2026-11-28_13-05-09_0a1b2g', None, 5):
            self.assertFalse(core.is_valid_session_id(bad), repr(bad))

    def test_app_state_round_trip(self):
        with scratch() as folder:
            folder = pathlib.Path(folder)
            self.assertEqual(core.AppState.load(folder).saved, set())
            core.AppState({'P003', 'P001'}).write(folder)
            self.assertEqual(json.loads((folder / 'app_state.json').read_text(encoding='utf-8')), {'saved': ['P001', 'P003']})
            (folder / 'app_state.json').write_text('{"saved": "P001"}', encoding='utf-8')
            self.assertEqual(core.AppState.load(folder).saved, set())

    def test_photo_store(self):
        with scratch() as folder:
            session = selftest.synthesize_session(pathlib.Path(folder) / 'S')
            manifest = core.SessionManifest.load(session)
            store = core.PhotoStore()
            generation = store.open(manifest)
            self.assertIsNone(store.thumbnail(0))                  # not loaded yet
            self.assertFalse(store.install(generation - 1, 0, None, None, []))   # stale load ignored
            store.load_all()
            self.assertEqual(store.thumbnails_loaded, 13)
            self.assertEqual(store.thumbnail(0).size, core.THUMB_SIZE)
            high = store.thumbnail(0).tobytes()
            store.set_preview(core.ToneSettings(0, 0, False))
            self.assertNotEqual(store.thumbnail(0).tobytes(), high)  # High Speed base
            store.set_preview(core.ToneSettings(40, 30, False))
            expected = core.apply_tone(core.thumbnail_base(selftest.gradient(64, 48, 101)), core.tone_table(40, 30))
            self.assertEqual(store.thumbnail(0).tobytes(), expected.tobytes())
            self.assertEqual(store.processed_full(0).tobytes(),
                             core.apply_tone(selftest.gradient(64, 48, 101), core.tone_table(40, 30)).tobytes())
            with mock.patch.object(core, 'FULL_CACHE_BUDGET', 64 * 48 * 3 * 2):
                for index in range(5):
                    store.full_base(index, True)
                self.assertLessEqual(store._full_bytes, 64 * 48 * 3 * 2)
            store.commit_quality(False)
            self.assertTrue(all(not quality for _, quality in store._full))
            self.assertEqual(store.unsaved_count, 13)
            store.mark_saved(['P001', 'P003'])
            self.assertEqual(core.AppState.load(session).saved, {'P001', 'P003'})
            self.assertEqual(store.unsaved_count, 11)


class LibraryTests(unittest.TestCase):
    def test_housekeeping_matches_the_mac(self):
        report = selftest.Report()
        with scratch() as folder:
            selftest.check_library(report, pathlib.Path(folder))
        self.assertEqual(report.failed, 0, '\n'.join(report.lines))
        self.assertGreaterEqual(report.passed, 9)

    def test_staging_in_use_is_kept_for_an_hour(self):
        with scratch() as folder:
            library = core.SessionLibrary(folder)
            staging = library.staging_folder('2026-11-28_12-00-00_ffffff')
            staging.mkdir(parents=True)
            (staging / 'catalog.bin').write_bytes(b'\0')
            self.assertEqual(library.replacement_plan(None, None, core.AppState()).folders, [])
            later = time.time() + core.SessionLibrary.STAGING_IN_USE_SECONDS + 5
            self.assertEqual(library.replacement_plan(None, None, core.AppState(), now=later).folders, [staging])

    def test_prompt_wording(self):
        plan = core.ReplacementPlan(undecoded_photos=2)
        self.assertTrue(plan.needs_consent)
        self.assertEqual(core.replace_prompt_message(plan, False),
                         'Downloading again deletes the raw camera data of 2 photos that could not be decoded, which '
                         'PalmClix does not show. Click Show in Explorer to keep a copy first.')
        plan = core.ReplacementPlan(unsaved_photos=1, hidden_unsaved_photos=1, hidden_unsaved_folders=1, recovery_streams=2)
        self.assertEqual(core.replace_prompt_message(plan, True),
                         "1 photo(s) downloaded earlier haven't been saved yet. Downloading again replaces them with the "
                         'offline demo photos.\n\nIt also deletes 1 unsaved photo from an earlier download and 2 '
                         'unverified Recovery Lab streams, which PalmClix does not show. Click Show in Explorer to '
                         'keep a copy first.')
        self.assertEqual(core.REPLACE_TITLE, 'Replace the photos in PalmClix?')
        self.assertEqual(core.listing(['a', 'b', 'c']), 'a, b and c')

    def test_adoption_and_rename_retry(self):
        with scratch() as folder:
            library = core.SessionLibrary(folder)
            sid = library.new_session_id(datetime(2026, 11, 28, 13, 5, 9))
            library.staging_folder(sid).mkdir(parents=True)
            final = core.adopt_staged_session(library, sid)
            self.assertEqual(final, library.folder(sid))
            self.assertTrue(final.is_dir() and not library.staging_folder(sid).exists())
            self.assertNotEqual(library.new_session_id(datetime(2026, 11, 28, 13, 5, 9)), sid)
        calls = []

        def flaky(source, target):
            calls.append(target)
            if len(calls) < 3:
                raise PermissionError(32, 'The process cannot access the file')
        with mock.patch.object(core.os, 'rename', flaky), mock.patch.object(core.time, 'sleep'):
            core.rename_with_retry('a', 'b')
        self.assertEqual(len(calls), 3)
        with mock.patch.object(core.os, 'rename', side_effect=PermissionError(5, 'Access is denied')), \
                mock.patch.object(core.time, 'sleep'), self.assertRaises(PermissionError):
            core.rename_with_retry('a', 'b', attempts=3)

    def test_transfer_folders(self):
        with scratch() as folder:
            root = pathlib.Path(folder)
            stamp = datetime(2026, 11, 28, 13, 5, 9)
            first = core.unique_folder(root, stamp)
            first.mkdir()
            second = core.unique_folder(root, stamp)
            self.assertEqual((first.name, second.name), ('2026-11-28_13-05-09', '2026-11-28_13-05-09-2'))
            (first / 'Photo001.png').write_bytes(b'x')
            (root / 'Keep me').mkdir()
            self.assertEqual(core.prune_transfer_folders(root), 0)
            self.assertEqual(core.prune_transfer_folders(root, now=time.time() + 2 * 86400), 1)
            self.assertFalse(first.exists())
            self.assertTrue((root / 'Keep me').is_dir())


class SettingsAndPathTests(unittest.TestCase):
    def test_migration_from_1_1(self):
        legacy = {'format': 'both', 'profile': 'legacy', 'import_parent': 'C:\\Users\\x\\Pictures',
                  'last_import': 'C:\\Users\\x\\Pictures\\PalmClix_2026', 'demo_capture': 'C:\\x.pcap',
                  'window_pos': [10, 20]}
        self.assertTrue(core.migrate_settings(legacy))
        self.assertEqual(legacy, {'save_format': 'png', 'window_pos': [10, 20]})
        self.assertFalse(core.migrate_settings(legacy))
        for old, new in (('jpeg', 'jpeg'), ('JPEG', 'jpeg'), ('png', 'png'), (None, 'png')):
            data = {'format': old}
            core.migrate_settings(data)
            self.assertEqual(data, {'save_format': new})
        data = {'format': 'jpeg', 'save_format': 'bmp'}
        core.migrate_settings(data)
        self.assertEqual(data, {'save_format': 'bmp'})
        self.assertEqual(core.save_format_of({'save_format': 'gif'}), 'png')

    def test_settings_file(self):
        with scratch() as folder:
            path = pathlib.Path(folder) / 'deeper' / 'settings.json'
            self.assertEqual(core.load_settings(path), {})
            core.save_settings(path, {'current_session': '2026-11-28_13-05-09_abcdef', 'brightness': 3})
            self.assertEqual(core.load_settings(path)['brightness'], 3)
            path.write_text('[1, 2]', encoding='utf-8')
            self.assertEqual(core.load_settings(path), {})
            path.write_text('{oops', encoding='utf-8')
            self.assertEqual(core.load_settings(path), {})

    def test_locations(self):
        env = {'PALMCLIX_LIBRARY_ROOT': os.path.join('x', 'lib'), 'PALMCLIX_SETTINGS': os.path.join('x', 's.json')}
        self.assertEqual(core.library_root(env), pathlib.Path('x', 'lib'))
        self.assertEqual(core.settings_path(env), pathlib.Path('x', 's.json'))
        with mock.patch.object(core, 'IS_WINDOWS', True):
            self.assertEqual(core.library_root({'LOCALAPPDATA': 'L'}), pathlib.Path('L', 'PalmClix'))
            self.assertEqual(core.settings_path({'APPDATA': 'R'}), pathlib.Path('R', 'PalmClix', 'settings.json'))
        with mock.patch.object(core, 'IS_WINDOWS', False):
            mac_library = pathlib.Path.home() / 'Library' / 'Application Support' / 'PalmClix'
            self.assertNotEqual(core.library_root({}), mac_library)
            self.assertEqual(core.library_root({}), pathlib.Path.home() / '.palmclix-windows-dev')
            self.assertEqual(core.settings_path({}).parent, pathlib.Path.home() / '.palmclix-windows-dev')

    def test_backend_and_demo_lookup(self):
        command = core.backend_command(['--inspect'])
        self.assertEqual(command[1:], [str(ROOT / 'palmclix.py'), '--inspect'])
        self.assertIsNone(core.backend_problem())
        with scratch() as folder:
            demo = pathlib.Path(folder) / 'mine.pcap'
            demo.write_bytes(b'')
            self.assertEqual(core.demo_capture({'PALMCLIX_DEMO_CAPTURE': str(demo)}), demo)
        env = core.backend_environment()
        self.assertEqual((env['PYTHONUNBUFFERED'], env['PYTHONIOENCODING']), ('1', 'utf-8'))
        self.assertEqual(set(core.popen_flags()), {'creationflags'} if os.name == 'nt' else set())


class CompositorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.art = core.Artwork()
        cls.font = core.load_font(11)
        cls.thumbs = {i: selftest.gradient(69, 50, i) for i in range(26)}

    def compose(self, **changes):
        state = core.FrameState(photo_count=26, clip_frames=frozenset({3}))
        for key, value in changes.items():
            setattr(state, key, value)
        return core.compose_frame(state, self.art, self.font, self.thumbs.get)

    def test_artwork(self):
        self.assertEqual(self.art.missing, [])
        self.assertEqual(len(core.ARTWORK_NAMES), 48)
        self.assertEqual(self.art.body.getpixel((3, 3)), core.KEY)

    def test_shape_test_pixels_and_outline(self):
        mask = self.art.mask.tobytes()
        for frame in (self.compose(status='x' * 200, progress='y' * 200, fraction=1.0, busy=True,
                                   selected=frozenset(range(12)), hovered_button='NextPage', pressed_button='Exit'),
                      core.compose_frame(core.FrameState(), self.art, self.font)):
            self.assertEqual(frame.size, (538, 480))
            self.assertEqual(frame.getpixel((3, 3)), (255, 0, 254))
            red, _, blue = frame.getpixel((60, 250))
            self.assertTrue(blue > red and blue > 90)
            data = frame.tobytes()
            outside = sum(1 for i, m in enumerate(mask) if m == 0 and data[3 * i:3 * i + 3] != b'\xff\x00\xfe')
            self.assertEqual(outside, 0, 'pixels drawn outside the camera body')
            for box in ((230, 444, 349, 464), (414, 444, 524, 464)):     # 1.1's floating labels are gone
                self.assertEqual(frame.crop(box).tobytes(), self.art.body.crop(box).tobytes())

    def test_multi_line_texts_are_drawn_on_one_line(self):
        # An error event's message can span several lines; Pillow cannot measure that.
        message = 'None of the 3 photos could be decoded (decoder error:\n> in function demosaic\r\n\t); retry'
        run = core.DownloadRun('2026-11-28_13-05-09_0a1b2c', 'x.partial', demo=False)
        update = run.handle_line(core.EVENT_PREFIX + json.dumps({'event': 'error', 'message': message}))
        self.assertEqual(update['progress'], message)
        frame = self.compose(status=update['status'], progress=update['progress'], busy=True)
        flat = self.compose(status=update['status'], progress=' '.join(message.split()), busy=True)
        self.assertEqual(frame.tobytes(), flat.tobytes())
        self.assertNotEqual(frame.tobytes(), self.compose(status=update['status'], progress=' ', busy=True).tobytes())

    def test_lcd_text_stays_in_the_segments(self):
        frame = self.compose(selected=frozenset({0, 1, 2}), page=1)
        lcd = [x for y in range(365, 387) for x in range(538) if core.is_lcd_ink(frame.getpixel((x, y)))]
        self.assertTrue(any(75 <= x < 189 for x in lcd) and any(340 <= x < 454 for x in lcd))
        self.assertTrue(all(75 <= x < 189 or 340 <= x < 454 for x in lcd))
        empty = core.compose_frame(core.FrameState(status=' ', progress=' '), self.art, self.font)
        self.assertFalse(any(core.is_lcd_ink(empty.getpixel((x, y))) for y in range(365, 387) for x in range(192, 336)))
        self.assertTrue(core.is_lcd_ink(core.LCD_COLOR) and core.is_lcd_ink((128, 51, 52)))
        self.assertFalse(core.is_lcd_ink((84, 66, 156)) or core.is_lcd_ink((4, 2, 5)) or core.is_lcd_ink((255, 255, 255)))

    def test_frames_badge_and_buttons(self):
        # No status texts here: their outline may touch the progress bar's top row with some fonts.
        frame = self.compose(selected=frozenset({0}), hovered_photo=1, busy=True, pressed_button='Save',
                             hovered_button='Twain', fraction=0.5, status=' ', progress=' ')
        images = {name: image.convert('RGB') for name, image in self.art.images.items()}

        def region(x, y, w, h):
            return frame.crop((x, y, x + w, y + h)).tobytes()
        for cell, name in ((0, 'ImageFrame2'), (1, 'ImageFrame3'), (2, 'ImageFrame1')):
            x, y, w, h = core.cell_rect(cell)
            self.assertEqual(region(x, y, w, 4), images[name].crop((0, 0, w, 4)).tobytes(), name)
            self.assertEqual(region(x + 4, y + 4, 69, 50), self.thumbs[cell].tobytes())
        x, y, _, _ = core.cell_rect(3)
        self.assertEqual(region(x + 45, y + 40, 28, 14), images['AVI_Logo'].tobytes())
        for name, variant in (('Download', 4), ('Save', 3), ('Twain', 2), ('Exit', 1)):
            _, bx, by, bw, bh = next(b for b in core.BUTTONS if b[0] == name)
            self.assertEqual(region(bx, by, bw, bh), images[f'{name}{variant}'].tobytes(), name)
        self.assertEqual(region(192, 365, 72, 22), images['Progress1'].crop((0, 0, 72, 22)).tobytes())
        self.assertEqual(region(264, 365, 72, 22), images['Progress2'].crop((72, 0, 144, 22)).tobytes())

    def test_hit_testing_and_geometry(self):
        self.assertEqual(core.button_at(180, 400), 'Download')
        self.assertIsNone(core.button_at(3, 3))
        self.assertEqual(core.photo_at(100, 130, 0, 26), 0)
        self.assertEqual(core.photo_at(100, 130, 2, 26), 24)
        self.assertIsNone(core.photo_at(370, 300, 2, 26))
        self.assertFalse(self.art.is_body(3, 3))
        self.assertTrue(self.art.is_body(60, 250))
        self.assertEqual(core.TIPS['ImageAdjust'], 'Edit image (Ctrl+E)')
        self.assertEqual(core.TIPS['SelectAll'], 'Select all photos in this page (Ctrl+Alt+A)')
        self.assertEqual(core.image_process_origin((340, 304), (451, 104, 538, 480), (0, 0, 1440, 900)), (997, 214))
        self.assertEqual(core.image_process_origin((340, 304), (890, 104, 538, 480), (0, 0, 1440, 900)), (542, 214))
        self.assertEqual(core.image_process_origin((340, 304), (0, 0, 538, 480), (0, 0, 600, 500)), (99, 88))
        self.assertEqual(core.image_process_origin((340, 304), (451, 700, 538, 480), (0, 0, 1440, 900))[1], 596)
        self.assertEqual([core.zoom_in(z) for z in (0.25, 0.3, 1.0, 4.0)], [0.33, 0.33, 1.5, 4.0])
        self.assertEqual([core.zoom_out(z) for z in (4.0, 1.0, 0.25)], [3.0, 0.75, 0.25])
        image = selftest.gradient(64, 48)
        self.assertEqual(core.zoomed(image, 0.5).size, (32, 24))
        self.assertEqual(core.zoomed(image, 4).size, (256, 192))
        self.assertIs(core.zoomed(image, 1.0), image)
        self.assertEqual(core.closeup_size((640, 480), (1366, 768)), (640, 480))
        self.assertEqual(core.closeup_size((176, 144), (1366, 768)), (320, 240))
        self.assertEqual(core.closeup_size((640, 480), (600, 500)), (540, 420))
        self.assertEqual(core.closeup_title(2, 10), 'Photo close-up — Photo 3 of 10')


class DownloadEndToEndTests(unittest.TestCase):
    """The app's download path without Tk: the backend runs exactly as the window starts
    it (core.start_backend, cwd Sessions, --output <id>.partial), then adoption, the
    gallery, Save and app_state.json."""

    def test_demo_replay_adopt_save(self):
        with scratch() as folder:
            folder = pathlib.Path(folder)
            capture = folder / 'demo.pcap'
            counts = write_capture('demo', capture)
            library = core.SessionLibrary(folder / 'Library')
            old_id = '2026-11-27_10-00-00_aaaaaa'
            old = core.SessionManifest.load(selftest.synthesize_session(library.folder(old_id)))
            plan = library.replacement_plan(old_id, old, core.AppState())
            self.assertTrue(plan.needs_consent)
            self.assertTrue(core.replace_prompt_message(plan, True).startswith(
                "13 photo(s) downloaded earlier haven't been saved yet."))

            session_id = library.new_session_id()
            staging = library.staging_folder(session_id)
            run = core.DownloadRun(session_id, staging, True, plan.folders)
            command = core.backend_command(['--simulate', capture, '--json-progress', '--output', staging])
            process = core.start_backend(command, library.sessions_folder)
            fractions, progress = [], []
            for line in process.stdout:
                update = run.handle_line(line.rstrip('\r\n'))
                if 'fraction' in update:
                    fractions.append(update['fraction'])
                if 'progress' in update:
                    progress.append(update['progress'])
            self.assertEqual(process.wait(), 0)
            process.stdout.close()
            self.assertEqual(fractions, sorted(fractions))
            self.assertEqual((fractions[0], fractions[-1]), (0.03, 1.0))
            self.assertEqual(progress[-1], 'Download complete')
            self.assertIn('Decoding photo 10/10', progress)
            self.assertIsNone(run.last_error)

            staged = core.SessionManifest.load(staging)
            self.assertTrue(staged.complete)
            final = core.adopt_staged_session(library, session_id)
            removed = library.remove(run.replaces, keeping=final)
            self.assertEqual(removed, [f'Removed the earlier session folder {old_id}'])
            self.assertEqual([f.id for f in library.managed_folders()], [session_id])

            manifest = core.SessionManifest.load(final)
            self.assertEqual(len(manifest.photos), counts['photos'])
            self.assertEqual(manifest.entry_count, counts['entries'])
            self.assertEqual([p.number for p in manifest.photos], list(range(1, counts['photos'] + 1)))
            self.assertEqual(sum(p.is_clip_frame for p in manifest.photos), 2)
            self.assertEqual(core.download_result(len(manifest.photos), len(manifest.skipped_slots), None,
                                                  len(manifest.decode_failures)), 'Downloaded 10 photos')
            store = core.PhotoStore()
            store.open(manifest)
            store.load_all()
            self.assertEqual((store.thumbnails_loaded, store.load_errors), (10, []))
            frame = core.compose_frame(core.FrameState(photo_count=10, selected=frozenset({0, 2})),
                                       core.Artwork(), core.load_font(11), store.thumbnail)
            self.assertEqual(frame.getpixel((3, 3)), core.KEY)

            # Save photos 1 and 3 as "holiday": one folder holding only the photos.
            pictures = folder / 'Pictures' / 'holiday'
            pictures.mkdir(parents=True)
            tone = core.ToneSettings(25, -10, True)
            chosen = [manifest.photos[0], manifest.photos[2]]
            for number, photo in enumerate(chosen, 1):
                core.export_photo(photo, pictures / core.file_name('holiday', number, 'bmp'), 'bmp', tone)
            self.assertEqual(sorted(p.name for p in pictures.iterdir()), ['holiday001.bmp', 'holiday002.bmp'])
            with Image.open(manifest.photos[2].hq) as base:
                expected = base.convert('RGB').point(core.tone_table(25, -10) * 3).tobytes()
            self.assertEqual(pixels(pictures / 'holiday002.bmp').tobytes(), expected)
            store.mark_saved([p.id for p in chosen])
            self.assertEqual(core.gallery_line(len(store.photos), store.unsaved_count), '10 photos • 8 not saved yet')
            self.assertFalse(library.replacement_plan(session_id, manifest, store.app_state).has_hidden_data)

    def test_failed_run_keeps_nothing(self):
        with scratch() as folder:
            folder = pathlib.Path(folder)
            capture = folder / 'seven.pcap'
            write_capture('seven', capture)
            library = core.SessionLibrary(folder / 'Library')
            library.sessions_folder.mkdir(parents=True)
            staging = library.staging_folder(library.new_session_id())
            staging.mkdir()
            (staging / 'in the way.txt').write_text('x', encoding='utf-8')     # --output must be new or empty
            run = core.DownloadRun('x', staging, True)
            process = core.start_backend(core.backend_command(['--simulate', capture, '--json-progress', '--output', staging]),
                                         library.sessions_folder)
            for line in process.stdout:
                run.handle_line(line.rstrip('\r\n'))
            code = process.wait()
            process.stdout.close()
            self.assertEqual(code, 1)
            self.assertIn('not empty', run.last_error)
            self.assertEqual(core.failure_reason(code, run.last_error, None, run.last_diagnostic), run.last_error)
            with self.assertRaises(core.SessionError):
                core.SessionManifest.load(staging)


class HiddenFlagTests(unittest.TestCase):
    """palmclix_win.py's --dump-luts / --self-test / --render-snapshots, run like the
    packaged PalmClix.exe runs them in CI: before Tk, results in files, exit codes."""

    def test_dump_luts(self):
        with scratch() as folder:
            result = run_win(folder, '--dump-luts', pathlib.Path(folder) / 'luts.json')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads((pathlib.Path(folder) / 'luts.json').read_text(encoding='ascii')),
                             decode_palmclix.lut_dump())
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(build_checks.main(['luts', str(pathlib.Path(folder) / 'luts.json')]), 0)
            self.assertFalse((pathlib.Path(folder) / 'library').exists() or (pathlib.Path(folder) / 'settings.json').exists())

    def test_self_test_and_snapshots_of_a_replayed_session(self):
        with scratch() as folder:
            folder = pathlib.Path(folder)
            capture = folder / 'demo.pcap'
            write_capture('demo', capture)
            session = folder / 'session'
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(palmclix.main(['--simulate', str(capture), '--output', str(session)]), 0)
            report = folder / 'report.txt'
            result = run_win(folder, '--self-test', report, '--session', session)
            text = report.read_text(encoding='utf-8')
            self.assertEqual(result.returncode, 0, text)
            self.assertRegex(text.splitlines()[-1], r'^SELF-TEST PASSED: \d+ passed, 0 failed$')
            self.assertIn('INFO  fixture: 10 photos, 2 clip frame(s)', text)
            snapshots = folder / 'snapshots'
            result = run_win(folder, '--render-snapshots', snapshots, '--session', session)
            self.assertEqual(result.returncode, 0, result.stderr)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(build_checks.main(['snapshots', str(snapshots)]), 0)
            main = pixels(snapshots / 'main.png')
            x, y, _, _ = core.cell_rect(0)
            with Image.open(session / 'photos' / 'P001_hq.png') as photo:
                thumb = core.thumbnail_base(photo.convert('RGB'))
            self.assertEqual(main.crop((x + 4, y + 4, x + 73, y + 54)).tobytes(), thumb.tobytes())
            self.assertEqual(pixels(snapshots / 'closeup.png').size, (640, 480))
            self.assertFalse((folder / 'library').exists() or (folder / 'settings.json').exists())

    def test_bad_arguments(self):
        with scratch() as folder:
            self.assertEqual(run_win(folder, '--dump-luts').returncode, 2)
            self.assertEqual(run_win(folder, '--self-test', 'r.txt', '--sessionx', 'x').returncode, 2)
            failed = run_win(folder, '--render-snapshots', pathlib.Path(folder) / 'out', '--session', pathlib.Path(folder) / 'none')
            self.assertEqual(failed.returncode, 1)
            crash = pathlib.Path(folder) / 'PalmClix-crash.log'
            self.assertIn('--render-snapshots failed', crash.read_text(encoding='utf-8'))

    def test_a_packaging_gap_fails_without_a_dialog(self):
        # build_windows.ps1 runs the windowed exe: an error box would wait for a click on the runner.
        for blocked in ('palmclix_selftest', 'palmclix_core', 'PIL'):
            with scratch() as folder:
                report = pathlib.Path(folder) / 'report.txt'
                result = subprocess.run([sys.executable, '-B', '-c', BROKEN_BUNDLE_DRIVER, blocked,
                                         str(WINDOWS / 'palmclix_win.py'), '--self-test', str(report)],
                                        capture_output=True, text=True, timeout=300, env=child_environment(folder))
                self.assertEqual(json.loads(result.stdout.splitlines()[-1]), {'code': 1, 'dialogs': []},
                                 blocked + result.stderr)
                self.assertIn(f"import of {blocked} halted",
                              (pathlib.Path(folder) / 'PalmClix-crash.log').read_text(encoding='utf-8'))
                self.assertFalse(report.exists())


BROKEN_BUNDLE_DRIVER = '''
import json, os, runpy, sys
blocked, script, *arguments = sys.argv[1:]
sys.path.insert(0, os.path.dirname(script))
sys.modules[blocked] = None                    # importing it fails, as after a packaging gap
dialogs = []
try:
    import tkinter.messagebox as box            # recorded, never shown: no Tk window is created
    for name in ('showerror', 'showwarning', 'showinfo'):
        setattr(box, name, lambda *args, **kwargs: dialogs.append(args[:1]))
except ImportError:
    pass
sys.argv = [script, *arguments]
code = 'no exit'
try:
    runpy.run_path(script, run_name='__main__')
except SystemExit as exc:
    code = exc.code
except BaseException as exc:
    code = type(exc).__name__
print(json.dumps({'code': code, 'dialogs': dialogs}))
'''

FROZEN_DRIVER = '''
import os, runpy, sys
internal, executable, script, *arguments = sys.argv[1:]
sys.frozen, sys._MEIPASS, sys.executable = True, internal, executable    # as PyInstaller sets them
sys.argv = [executable, *arguments]
sys.path.insert(0, os.path.dirname(script))
if arguments == ['--where']:
    import json, palmclix_core as core
    print(json.dumps({'frozen': core.FROZEN, 'repo': core.REPO, 'assets': str(core.ASSETS), 'icon': str(core.ICON_PNG),
                      'demo': str(core.demo_capture({'PALMCLIX_DEMO_CAPTURE': script})), 'problem': core.backend_problem(),
                      'command': core.backend_command(['--inspect'])}))
else:
    runpy.run_path(script, run_name='__main__')
'''


class PackagedLayoutTests(unittest.TestCase):
    """The FROZEN branch, in a folder laid out like dist\\PalmClix (no PyInstaller needed)."""

    def test_hidden_flags_in_the_packaged_layout(self):
        with scratch() as tmp:
            tmp = pathlib.Path(tmp)
            dist, internal = tmp / 'dist' / 'PalmClix', tmp / 'dist' / 'PalmClix' / '_internal'
            (internal / 'Artwork').mkdir(parents=True)
            shutil.copytree(ROOT / 'Sources' / 'PalmClix' / 'Assets', internal / 'Assets')
            shutil.copy(ROOT / 'Artwork' / 'PalmClix_icon_1024.png', internal / 'Artwork')
            executable = dist / 'PalmClix.exe'
            executable.write_bytes(b'')
            write_capture('demo', tmp / 'demo.pcap')
            (dist / 'Demo').mkdir()
            shutil.copy(tmp / 'demo.pcap', dist / 'Demo' / 'demo_capture.pcap')

            def frozen(*arguments):
                return subprocess.run([sys.executable, '-B', '-c', FROZEN_DRIVER, str(internal), str(executable),
                                       str(WINDOWS / 'palmclix_win.py'), *map(str, arguments)],
                                      capture_output=True, text=True, timeout=300, env=child_environment(tmp))
            where = json.loads(frozen('--where').stdout)
            self.assertEqual((where['frozen'], where['repo']), (True, None))
            self.assertEqual(pathlib.Path(where['assets']), internal / 'Assets')
            self.assertEqual(pathlib.Path(where['icon']), internal / 'Artwork' / 'PalmClix_icon_1024.png')
            self.assertEqual(pathlib.Path(where['demo']), dist / 'Demo' / 'demo_capture.pcap')   # never the env override
            helper = dist / ('palmclix_backend.exe' if os.name == 'nt' else 'palmclix_backend')
            self.assertEqual(where['problem'][0], 'USB helper missing')
            self.assertEqual(where['command'], [str(helper), '--inspect'])
            helper.write_bytes(b'')
            self.assertIsNone(json.loads(frozen('--where').stdout)['problem'])

            session = tmp / 'session'
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(palmclix.main(['--simulate', str(tmp / 'demo.pcap'), '--output', str(session)]), 0)
            result = frozen('--self-test', tmp / 'report.txt', '--session', session)
            report = (tmp / 'report.txt').read_text(encoding='utf-8')
            self.assertEqual(result.returncode, 0, report + result.stderr)
            self.assertIn('self-test, packaged', report)
            self.assertIn('PASS  the window icon is bundled', report)
            self.assertIn(f'INFO  artwork folder: {internal / "Assets"}', report)
            self.assertEqual(frozen('--dump-luts', tmp / 'luts.json').returncode, 0)
            self.assertEqual(json.loads((tmp / 'luts.json').read_text(encoding='ascii')), decode_palmclix.lut_dump())
            self.assertEqual(frozen('--render-snapshots', tmp / 'shots', '--session', session).returncode, 0)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(build_checks.main(['snapshots', str(tmp / 'shots')]), 0)
            self.assertFalse((tmp / 'library').exists() or (tmp / 'settings.json').exists())


class BuildCheckTests(unittest.TestCase):
    def test_replay_checks_catch_wrong_counts(self):
        with scratch() as folder:
            folder = pathlib.Path(folder)
            counts = write_capture('demo', folder / 'demo.pcap')
            (folder / 'expected.json').write_text(json.dumps({'demo': counts}), encoding='ascii')
            helper = [sys.executable, '-B', str(ROOT / 'palmclix.py')]
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(build_checks.main(['replay', str(folder), str(folder / 'work'), *helper]), 0)
            self.assertIn('OK   demo.pcap: 9 entries, 10 photos (2 clip frames)', out.getvalue())
            (folder / 'expected.json').write_text(json.dumps({'demo': dict(counts, photos=11)}), encoding='ascii')
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(build_checks.main(['replay', str(folder), str(folder / 'again'), *helper]), 1)
            self.assertIn('expected (9, 11, 0)', err.getvalue())

    @mock.patch.dict(os.environ, {'CI': ''})     # not a build: the tests' own Python must not stop it
    def test_licence_files_of_the_bundled_components(self):
        # build_windows.ps1 step 7: what the zip carries in LICENSES\third-party (the Mac build's
        # tools/collect_licenses.py, plus Tcl/Tk for tkinter).
        from importlib import metadata
        if not any(path.is_file() for path in (pathlib.Path(sys.base_prefix) / 'LICENSE.txt',
                                               pathlib.Path(os.__file__).resolve().parent / 'LICENSE.txt')):
            self.skipTest("this Python installation has no LICENSE.txt to bundle")
        with scratch() as folder:
            folder = pathlib.Path(folder)
            out = folder / 'third-party'
            with contextlib.redirect_stdout(io.StringIO()) as printed:
                self.assertEqual(build_checks.main(['licenses', str(out)]), 0)
            requirements = (ROOT / 'requirements.txt').read_text(encoding='utf-8')
            for name in re.findall(r'^([A-Za-z0-9][A-Za-z0-9._-]*)', requirements, re.MULTILINE):
                distribution = metadata.distribution(name)
                copied = out / f"{distribution.metadata['Name']}-{distribution.version}"
                self.assertTrue(any(path.is_file() for path in copied.rglob('*')), name)
            self.assertFalse(any(path.name.lower().startswith('opencv') for path in out.iterdir()))  # not bundled since 2.0.1
            version = '.'.join(map(str, sys.version_info[:3]))
            self.assertTrue((out / f'Python-{version}' / 'LICENSE.txt').is_file())
            self.assertIn(f'OK   licence files in {out}', printed.getvalue())
            self.assertIn('Python-incorporated-software.txt', printed.getvalue())   # checked for this Python

            terms = folder / 'Python' / 'tcl' / 'tk8.6' / 'license.terms'      # where an installation keeps them
            terms.parent.mkdir(parents=True)
            terms.write_text('This software is copyrighted by the Regents of the University of California\n',
                             encoding='utf-8')
            with mock.patch.object(build_checks, 'tcl_tk_licenses', return_value=[terms]), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(build_checks.main(['licenses', str(folder / 'with-tk')]), 0)
            self.assertEqual((folder / 'with-tk' / 'Tcl-Tk' / 'tk8.6' / 'license.terms').read_bytes(), terms.read_bytes())
            with self.assertRaises(build_checks.CheckFailed) as failure, contextlib.redirect_stdout(io.StringIO()):
                build_checks.command_licenses(folder / 'again', ['palmclix-no-such-package'])
            self.assertIn('palmclix-no-such-package is not installed', str(failure.exception))


class FakeRoot:
    """Stands in for the Tk root: keeps after() jobs and answers geometry questions.
    No Tcl interpreter and no window exist in WindowLogicTests."""

    def __init__(self):
        self.jobs, self.job_id, self.destroyed = {}, 0, False

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return mock.MagicMock(name=f'root.{name}')

    def after(self, delay, callback=None, *args):
        self.job_id += 1
        self.jobs[self.job_id] = (callback, args)
        return self.job_id

    def after_idle(self, callback, *args):
        return self.after(0, callback, *args)

    def after_cancel(self, job):
        self.jobs.pop(job, None)

    def run_jobs(self):
        jobs, self.jobs = self.jobs, {}
        for callback, args in jobs.values():
            callback(*args)

    def winfo_screenwidth(self):
        return 1920

    def winfo_screenheight(self):
        return 1080

    def winfo_x(self):
        return 100

    winfo_rootx = winfo_x

    def winfo_y(self):
        return 80

    winfo_rooty = winfo_y

    def state(self):
        return 'normal'

    def destroy(self):
        self.destroyed = True


def pump(root, condition, timeout=180):
    """Runs the window's queued jobs (the 50 ms poll among them) until condition() holds."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        root.run_jobs()
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError('the window did not get there in time')


def cut_pcap(data, fraction):
    """The recording cut at the first record boundary after `fraction` of its bytes."""
    offset = 24
    while offset < len(data) * fraction:
        offset += 16 + struct.unpack_from('<I', data, offset + 8)[0]
    return data[:offset]


class WindowLogicTests(unittest.TestCase):
    """palmclix_win.PalmClixApp's own control flow, without Tk: tkinter is replaced by
    fakes, the dialogs by scripted answers, and the backend only replays recordings."""

    @classmethod
    def setUpClass(cls):
        import palmclix_win
        cls.win = palmclix_win

    @contextlib.contextmanager
    def window(self, folder, demo):
        win, folder = self.win, pathlib.Path(folder)
        alerts, opened, dialogs, answers = [], [], [], []

        class Stub:
            def __init__(self, app, *args):
                dialogs.append((type(self).__name__, args))

        class SaveDialog(Stub):
            pass

        class ImageProcessDialog(Stub):
            pass

        class AskDialog(Stub):
            pass

        class CloseUp:
            def __init__(self, app):
                self.shown, self.visible, self.is_open, self.reloads = [], False, False, 0

            def show(self, index):
                self.shown.append(index)
                self.visible = self.is_open = True

            def close(self):
                self.visible = self.is_open = False

            def reload(self):
                self.reloads += 1

        messagebox = mock.MagicMock()
        for kind in ('info', 'warning', 'error'):
            getattr(messagebox, f'show{kind}').side_effect = (
                lambda title, detail, parent=None, kind=kind: alerts.append((kind, title, detail)))
        fake_tk = mock.MagicMock()
        fake_tk.TclError = RuntimeError
        start_backend = core.start_backend

        def offline_only(command, cwd):
            self.assertIn('--simulate', command)          # never a live USB command here
            return start_backend(command, cwd)
        env = {'PALMCLIX_LIBRARY_ROOT': str(folder / 'library'), 'PALMCLIX_SETTINGS': str(folder / 'settings.json'),
               'PALMCLIX_DEMO_CAPTURE': str(demo), 'TEMP': str(folder), 'TMP': str(folder)}
        with mock.patch.dict(os.environ, env), \
                mock.patch.multiple(win, tk=fake_tk, ttk=mock.MagicMock(), messagebox=messagebox,
                                    filedialog=mock.MagicMock(), tkfont=mock.MagicMock(), ImageTk=mock.MagicMock(),
                                    IS_WINDOWS=False, SaveDialog=SaveDialog, ImageProcessDialog=ImageProcessDialog,
                                    AskDialog=AskDialog, CloseUp=CloseUp,
                                    open_path=lambda path: opened.append(pathlib.Path(path)),
                                    reveal=lambda paths: opened.append([pathlib.Path(p) for p in paths])), \
                mock.patch.object(core, 'run_backend_quick', return_value=(1, 'PalmClix 2770:9120 not detected')), \
                mock.patch.object(core, 'prune_transfer_folders'), \
                mock.patch.object(core, 'start_backend', offline_only), \
                mock.patch.object(win.PalmClixApp, 'run_modal', lambda app, dialog: answers.pop(0)):
            root = FakeRoot()
            app = win.PalmClixApp(root)
            yield types.SimpleNamespace(app=app, root=root, alerts=alerts, opened=opened, dialogs=dialogs,
                                        answers=answers)

    def test_download_select_save_transfer_edit_replace(self):
        with scratch() as tmp:
            tmp = pathlib.Path(tmp)
            demo = tmp / 'demo.pcap'
            write_capture('demo', demo)
            with self.window(tmp, demo) as w:
                app, root = w.app, w.root
                # A silent start: empty gallery, no dialog, the camera check on the status line.
                self.assertEqual((app.status, app.progress, app.photo_count), (core.READY, core.EMPTY_GALLERY, 0))
                pump(root, lambda: app.status == 'PalmClix not connected')
                self.assertEqual((w.alerts, w.dialogs), ([], []))
                self.assertFalse((tmp / 'library').exists())

                app.start_download(demo=True)
                self.assertEqual((app.activity, app.status, app.progress),
                                 ('download', 'Offline recording replay…', 'Starting transfer…'))
                app.quit()                                   # refused while the camera transfers
                self.assertFalse(root.destroyed)
                self.assertEqual(w.alerts[-1][1], 'Transfer in progress')
                pump(root, lambda: app.activity is None)
                first = app.current_id
                self.assertEqual((app.status, app.progress, app.fraction),
                                 ('Downloaded 10 photos', '10 photos • 10 not saved yet', 1.0))
                session = tmp / 'library' / 'Sessions' / first
                self.assertTrue((session / 'manifest.json').is_file() and (session / 'app_session.log').is_file())
                self.assertEqual(core.load_settings(tmp / 'settings.json')['current_session'], first)
                self.assertTrue(any(line.startswith('Command: ') for line in app.log_lines))
                pump(root, lambda: app.store.thumbnails_loaded == 10)
                self.assertEqual(app.clip_frames, frozenset({8, 9}))

                app.handle('SelectAll')
                self.assertEqual(app.selected, set(range(10)))
                app.handle('SelectAll')
                self.assertEqual(app.selected, set())
                x, y, _, _ = core.cell_rect(2)
                click = types.SimpleNamespace(x=x + 20, y=y + 20, x_root=0, y_root=0)
                for handler in (app.on_press, app.on_release, app.on_double, app.on_release):
                    handler(click)
                self.assertEqual(app.selected, {2})          # 1.1 deselected a double-clicked photo
                self.assertEqual(app.closeup.shown, [2])
                app.selected = {0, 2}

                pictures = tmp / 'Pictures'
                pictures.mkdir()
                w.answers.append(('Holiday', pictures, False, 'bmp'))
                app.handle('Save')
                kind, (name, _, has_selection, fmt) = w.dialogs[-1]
                self.assertEqual((kind, has_selection, fmt), ('SaveDialog', True, 'png'))
                self.assertRegex(name, r'^PalmClix \d{4}-\d{2}-\d{2}$')
                self.assertEqual(app.activity, 'saving')
                pump(root, lambda: app.activity is None)
                holiday = pictures / 'Holiday'
                self.assertEqual(sorted(p.name for p in holiday.iterdir()), [f'Holiday{n:03d}.bmp' for n in range(1, 11)])
                self.assertEqual((app.status, app.progress), ('Saved 10 photos to Holiday', '10 photos • all saved'))
                settings = core.load_settings(tmp / 'settings.json')
                self.assertEqual((settings['save_format'], settings['save_directory'], settings['last_saved_folder']),
                                 ('bmp', str(pictures), str(holiday)))
                self.assertEqual(core.AppState.load(session).saved, {f'P{n:03d}' for n in range(1, 11)})
                w.answers += [('Holiday', pictures, True, 'bmp'), 'Cancel']
                app.handle('Save')                           # same names: asked once, Cancel writes nothing
                self.assertEqual(w.dialogs[-1][1][:3], ('File name duplicated, overwrite it?',
                                                        'Photos with these names already exist in “Holiday”.',
                                                        ['Overwrite', 'Cancel']))
                self.assertIsNone(app.activity)
                # 237 + 1 + 14 characters fit Windows' 259, the temporary file's 237 + 1 + 22 do not.
                with mock.patch.object(self.win, 'IS_WINDOWS', True):
                    app.save([0], pathlib.Path('C:\\' + 'p' * 226), 'holiday', 'png')
                self.assertEqual(w.alerts[-1][:2], ('error', 'Cannot save photos'))
                self.assertIn('is too long for Windows', w.alerts[-1][2])
                self.assertIsNone(app.activity)
                app.reveal_last_saved()
                self.assertEqual(w.opened[-1], [holiday])

                app.handle('Twain')
                self.assertEqual(app.activity, 'transfer')
                pump(root, lambda: app.activity is None)
                self.assertEqual(app.status, 'Opened 2 photos in File Explorer')
                self.assertEqual(w.opened[-1].parent, tmp / 'PalmClix Transfer')
                self.assertEqual(sorted(p.name for p in w.opened[-1].iterdir()), ['Photo001.png', 'Photo002.png'])
                app.selected = set()
                app.handle('Twain')
                self.assertEqual(w.alerts[-1][1], 'Please select photo')

                w.answers += [core.ToneSettings(40, 30, False), None]
                app.handle('ImageAdjust')
                self.assertEqual(w.dialogs[-1], ('ImageProcessDialog', (core.NEUTRAL,)))
                self.assertEqual(app.progress, 'Brightness 40 • Contrast 30 • High Speed')
                settings = core.load_settings(tmp / 'settings.json')
                self.assertEqual((settings['brightness'], settings['contrast'], settings['quality']), (40, 30, 0))
                app.handle('ImageAdjust')                     # closed with Esc: nothing changes
                self.assertEqual((app.tone, app.store.preview), (core.ToneSettings(40, 30, False),) * 2)

                app.start_download(demo=True)                 # all saved: replaced without a question
                pump(root, lambda: app.activity is None)
                second = app.current_id
                self.assertNotEqual(second, first)
                self.assertEqual([f.id for f in app.library.managed_folders()], [second])
                w.answers.append('Cancel')
                app.start_download(demo=True)                 # 10 unsaved photos now: asked first
                self.assertIsNone(app.activity)
                self.assertEqual(w.dialogs[-1][1], (
                    'Replace the photos in PalmClix?', "10 photo(s) downloaded earlier haven't been saved yet. "
                    'Downloading again replaces them with the offline demo photos.', ['Download', 'Cancel'],
                    'Download', 'Cancel'))
                self.assertEqual(app.current_id, second)

                app.set_page(3)
                self.assertEqual(app.page, 0)
                app.refresh_menu()
                app.closeup_action()
                self.assertEqual(app.closeup.shown[-1], 0)
                app.show_log()
                self.assertEqual(w.opened[-1], tmp / 'PalmClix Diagnostics.log')
                app.quit()
                self.assertTrue(root.destroyed)
                self.assertEqual(core.load_settings(tmp / 'settings.json')['window_pos'], [100, 80])

    def test_failed_and_interrupted_replays(self):
        with scratch() as tmp:
            tmp = pathlib.Path(tmp)
            capture = tmp / 'capture.pcap'
            capture.write_bytes(b'not a USB recording')
            with self.window(tmp, capture) as w:
                app, root = w.app, w.root
                app.start_download(demo=True)
                pump(root, lambda: app.activity is None and w.alerts)
                self.assertEqual(app.status, 'Transfer failed — previous photos kept')
                kind, title, detail = w.alerts[-1]
                self.assertEqual((kind, title), ('error', 'PalmClix transfer failed'))
                self.assertIn('Expected little-endian USBPcap', detail)
                self.assertTrue(detail.endswith('Avoid repeated attempts after unexpected USB failures.'))
                self.assertTrue((tmp / 'library' / 'last_failed_download.log').is_file())
                self.assertEqual((app.library.managed_folders(), app.current_id), ([], None))

                # A recording that ends half way: the photos received before are kept.
                write_capture('demo', capture)
                capture.write_bytes(cut_pcap(capture.read_bytes(), 0.6))
                app.start_download(demo=True)
                pump(root, lambda: app.activity is None and len(w.alerts) == 2)
                kind, title, detail = w.alerts[-1]
                received = app.photo_count
                self.assertTrue(0 < received < 10)
                self.assertEqual(title, f'Transfer interrupted — {received} photo(s) received')
                self.assertIn('Replay passed end of trace', detail)
                self.assertEqual(app.status, f'Transfer interrupted — {core.count(received, "photo")} received')
                self.assertFalse(app.store.session.complete)
                self.assertEqual(core.load_settings(tmp / 'settings.json')['current_session'], app.current_id)

    def test_camera_check_never_overlaps_a_usb_helper(self):
        # --inspect is a second libusb client (the Mac's check is passive): never two at once.
        with scratch() as tmp:
            tmp = pathlib.Path(tmp)
            demo = tmp / 'demo.pcap'
            write_capture('demo', demo)
            with self.window(tmp, demo) as w:
                app, root, inspect = w.app, w.root, core.run_backend_quick
                # The silent check at start still runs: a live download and a USB check wait for it.
                self.assertTrue(app.inspecting)
                app.start_download(demo=False)
                app.verify_usb()                              # the first request counts
                self.assertEqual((app.activity, app.status), (None, 'Checking USB…'))
                self.assertIn('start_download', app.after_inspect.__qualname__)
                with mock.patch.object(core, 'backend_problem', return_value=('USB helper missing', 'not found')):
                    pump(root, lambda: not app.inspecting and w.alerts)
                self.assertEqual(w.alerts, [('error', 'USB helper missing', 'not found')])   # the download, afterwards
                self.assertEqual(inspect.call_args_list, [mock.call(['--inspect'])])

                # Ctrl+K during a check joins it; nothing starts while its result says "not connected".
                app.check_camera(False)
                app.check_camera(True)
                self.assertEqual(app.status, 'Checking USB…')
                app.start_download(demo=False)
                pump(root, lambda: not app.inspecting and len(w.alerts) == 2)
                self.assertEqual(inspect.call_count, 2)                    # one helper for both requests
                self.assertEqual(w.alerts[-1][:2], ('info', 'PalmClix not connected'))
                self.assertIn('The download or USB check asked for during the camera check was not started', app.log_lines)
                self.assertIsNone(app.activity)

                # A demo replay needs no USB and never waits; no check starts while a helper has the camera.
                app.check_camera(False)
                app.start_download(demo=True)
                self.assertEqual(app.activity, 'download')
                app.check_camera(True)
                self.assertEqual(app.log_lines[-1], 'Camera check skipped while the camera is busy')
                self.assertFalse(app.menu_rules()['check'] or app.menu_rules()['download'])
                pump(root, lambda: app.activity is None and not app.inspecting)
                self.assertEqual(inspect.call_count, 3)
                self.assertTrue(app.menu_rules()['check'] and app.menu_rules()['download'])
                app.activity = 'usbCheck'
                self.assertFalse(app.menu_rules()['check'])
                app.check_camera(True)
                self.assertEqual(inspect.call_count, 3)
                app.activity = 'saving'                         # no helper has the camera then
                self.assertTrue(app.menu_rules()['check'])
                app.activity = None

    def test_enter_presses_the_focused_button(self):
        win = self.win

        class Button:                       # stands in for ttk.Button
            def __init__(self):
                self.default, self.handlers, self.pressed = None, {}, 0

            def invoke(self):
                self.pressed += 1

            def configure(self, **options):
                self.default = options.get('default', self.default)

            def bind(self, sequence, handler, add=None):
                self.added = add
                self.handlers[sequence] = handler

        class Top:
            focus = None

            def focus_get(self):
                if isinstance(self.focus, Exception):
                    raise self.focus
                return self.focus

        top, download, cancel, defaults = Top(), Button(), Button(), []
        with mock.patch.multiple(win, ttk=types.SimpleNamespace(Button=Button), tk=types.SimpleNamespace(TclError=RuntimeError)):
            for focus in (download, cancel):
                top.focus = focus
                self.assertEqual(win.press_return(top, lambda: defaults.append('default')), 'break')
            self.assertEqual((download.pressed, cancel.pressed, defaults), (1, 1, []))
            for focus in (None, object(), KeyError('.!toplevel.!combobox.popdown.f.l'), RuntimeError('bad window')):
                top.focus = focus
                win.press_return(top, lambda: defaults.append('default'))
            self.assertEqual((download.pressed, cancel.pressed, defaults), (1, 1, ['default'] * 4))

            win.default_follows_focus([download, cancel], download)
            self.assertEqual(download.added, '+')
            cancel.handlers['<FocusIn>'](None)
            self.assertEqual((download.default, cancel.default), ('normal', 'active'))
            cancel.handlers['<FocusOut>'](None)
            self.assertEqual((download.default, cancel.default), ('active', 'normal'))
        # Ask (Replace, Overwrite), Save and ImageProcess all go through it.
        source = (WINDOWS / 'palmclix_win.py').read_text(encoding='utf-8')
        self.assertEqual(source.count('self.top.bind("<Return>", lambda e: press_return(self.top, '), 3)
        self.assertEqual(source.count('self.top.bind("<Return>"'), 3)
        self.assertEqual(source.count('default_follows_focus(['), 2)
        self.assertEqual(source.count('default_follows_focus(widgets, self.default_button)'), 1)

    def test_dialog_logic(self):
        win = self.win

        class Var:
            def __init__(self, value=None):
                self.value = value

            def get(self):
                return self.value

            def set(self, value):
                self.value = value

        class Label:
            text = None

            def configure(self, **options):
                self.text = options.get('text')

        class Scale:          # Tk runs the -command synchronously inside set()
            def __init__(self, dialog, which):
                self.dialog, self.which, self.value = dialog, which, None

            def set(self, value):
                self.value = value
                self.dialog.slider_moved(self.which, value)

        previews, closed = [], []
        dialog = object.__new__(win.ImageProcessDialog)
        dialog.app = types.SimpleNamespace(preview_tone=previews.append)
        dialog.original = dialog.settings = core.ToneSettings(25, 10, True)
        dialog.updating = False
        dialog.brightness, dialog.contrast = Scale(dialog, 'brightness'), Scale(dialog, 'contrast')
        dialog.brightness_value, dialog.contrast_value, dialog.quality = Label(), Label(), Var(1)
        dialog.close = closed.append
        dialog.show(dialog.settings)
        self.assertEqual((previews, dialog.brightness_value.text, dialog.contrast_value.text), ([], '25', '10'))
        dialog.slider_moved('brightness', '-36.6')
        self.assertEqual((previews[-1], dialog.brightness.value, dialog.brightness_value.text),
                         (core.ToneSettings(-37, 10, True), -37, '-37'))
        dialog.quality.set(0)
        dialog.quality_chosen()
        self.assertEqual(previews[-1], core.ToneSettings(-37, 10, False))
        dialog.update(core.NEUTRAL)                     # Default: controls and preview only
        self.assertEqual((previews[-1], dialog.quality.get(), dialog.contrast_value.text), (core.NEUTRAL, 1, '0'))
        dialog.slider_moved('contrast', 55.2)
        self.assertEqual(previews[-1], core.ToneSettings(0, 55, True))
        self.assertEqual(len(previews), 4)
        dialog.cancel()                                 # close box / Esc
        self.assertEqual((previews[-1], closed), (core.ToneSettings(25, 10, True), [None]))

        with scratch() as tmp:
            save = object.__new__(win.SaveDialog)
            save.has_selection, save.top, save.name_entry = True, None, mock.MagicMock()
            save.name, save.folder = Var('  Holiday.png '), Var(tmp)
            save.scope, save.format = Var('selected'), Var('BMP (original format)')
            save.close = closed.append
            with mock.patch.object(win, 'messagebox') as box:
                save.confirm()
                self.assertEqual(closed[-1], ('Holiday', pathlib.Path(tmp), True, 'bmp'))
                for bad in ('CON', 'a:b', '   ', 'trip.', 'lpt1.jpg'):
                    save.name.set(bad)
                    save.confirm()
                save.name.set('Holiday')
                save.folder.set(os.path.join(tmp, 'missing'))
                save.confirm()
                self.assertEqual((box.showerror.call_count, len(closed)), (6, 2))
                save.folder.set(tmp)
                save.scope.set('all')
                save.format.set('JPEG')
                save.confirm()
                self.assertEqual(closed[-1], ('Holiday', pathlib.Path(tmp), False, 'jpeg'))
                # Relative folders would depend on where PalmClix.exe was started.
                previous = os.getcwd()
                os.chdir(tmp)
                try:
                    (pathlib.Path(tmp) / 'Pictures').mkdir()
                    for relative in ('.', 'Pictures', '   '):
                        save.folder.set(relative)
                        save.confirm()
                finally:
                    os.chdir(previous)
                self.assertEqual((box.showerror.call_count, len(closed)), (9, 3))
                self.assertIn('“Pictures” is not a full folder path.', box.showerror.call_args_list[-2].args[1])
                self.assertIn('No folder is given.', box.showerror.call_args_list[-1].args[1])


class PackagingTests(unittest.TestCase):
    """What the frozen build relies on."""

    def imports(self, name):
        tree = ast.parse((WINDOWS / name).read_text(encoding='utf-8'))
        found = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found |= {alias.name.split('.')[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module.split('.')[0])
        return found

    def test_gui_never_imports_the_excluded_modules(self):
        # PalmClix.spec excludes cv2, numpy and usb from PalmClix.exe; the backend runs separately.
        forbidden = {'numpy', 'cv2', 'usb', 'palmclix', 'decode_palmclix', 'sq905_decompress', 'bayer_demosaic'}
        for name in GUI_SOURCES:
            self.assertFalse(self.imports(name) & forbidden, name)
        for name in ('palmclix_core.py', 'palmclix_selftest.py'):
            self.assertNotIn('tkinter', self.imports(name), name)

    def test_spec(self):
        spec = (WINDOWS / 'PalmClix.spec').read_text(encoding='utf-8')
        calls = {}
        for node in ast.walk(ast.parse(spec)):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and getattr(node.value.func, 'id', '') == 'Analysis':
                calls[node.targets[0].id] = {kw.arg: ast.literal_eval(kw.value) for kw in node.value.keywords
                                             if kw.arg in ('hiddenimports', 'excludes')}
        self.assertEqual(calls['gui']['excludes'], ['cv2', 'numpy', 'usb'])
        self.assertIn('PIL._tkinter_finder', calls['gui']['hiddenimports'])
        self.assertTrue({'decode_palmclix', 'sq905_decompress', 'bayer_demosaic', 'usb.backend.libusb1'}
                        <= set(calls['backend']['hiddenimports']))
        self.assertEqual(calls['backend']['excludes'], ['tkinter'])

    def test_versions_agree(self):
        self.assertEqual(core.APP_VERSION, palmclix.APP_VERSION)
        version = core.APP_VERSION
        info = (WINDOWS / 'version_info.txt').read_text(encoding='utf-8')
        numbers = tuple(int(part) for part in version.split('.')) + (0,)
        self.assertEqual(re.findall(r'(?:filevers|prodvers)=\(([^)]*)\)', info), [', '.join(map(str, numbers))] * 2)
        self.assertEqual(re.findall(r"StringStruct\('(?:FileVersion|ProductVersion)', '([^']*)'\)", info), [version] * 2)
        readme = (WINDOWS / 'README-Windows.txt').read_text(encoding='utf-8')
        self.assertEqual(readme.splitlines()[0], f'PalmClix for Windows {version}')

    def test_build_script_and_texts(self):
        script = (WINDOWS / 'build_windows.ps1').read_text(encoding='utf-8')
        for needle in ('PalmClix-Windows.zip', 'make_synthetic_captures.py', 'build_checks.py', '--self-test',
                       '--dump-luts', '--render-snapshots', 'demo_capture.pcap', 'PALMCLIX_DEMO_CAPTURE',
                       'LICENSES', 'NOTICE.md', 'README.txt', 'tools\\run_tests.py',
                       '$Checks licenses "$Dist\\LICENSES\\third-party"', 'WaitForExit($GuiTimeout * 1000)'):
            self.assertIn(needle, script)
        self.assertNotIn('-Wait', script)            # a hidden-flag run that never ends must fail the build
        windows_sources = [script] + [(WINDOWS / name).read_text(encoding='utf-8') for name in GUI_SOURCES + ('README-Windows.txt',)]
        for text in windows_sources:
            self.assertNotIn('--format', text)
            self.assertNotIn('--profile', text)
            self.assertNotIn('reference_capture.pcap', text)
        self.assertIn('"Holiday" creates the folder Holiday', windows_sources[-1])
        gui = (WINDOWS / 'palmclix_win.py').read_text(encoding='utf-8')
        import palmclix_win          # no window: Tk starts only in main()
        # LGPL-2.1 section 6: an About box that shows copyright notices shows libusb's too.
        self.assertIn('USB access uses libusb (© 2001 Johannes Erdfelt and other libusb authors, LGPL-2.1-or-later). '
                      'The licence texts are in the LICENSES folder', palmclix_win.ABOUT_TEXT)
        for label in ('Download Photos', 'Download Offline Demo', 'Save Photos…', 'Transfer Photos',
                      'Show Last Saved Folder', 'Select All Photos', 'Deselect All', 'Edit Image…', 'Photo Close-Up',
                      'Copy Diagnostics', 'Zoom In', 'Zoom Out', 'Actual Size', 'Show Diagnostics Log',
                      'Check Camera Connection', 'Verify USB Access…', 'Recovery Lab: Experimental Extra Frame…',
                      'USB Driver Help (Zadig)…', 'Center on Screen', 'About PalmClix', '"ImageProcess"',
                      'High Quality Mode', 'High Speed Mode', '"Default"', 'Save selected photos', 'Save all photos',
                      'File name duplicated, overwrite it?', 'Please select photo', 'LGPL-2.1-or-later'):
            self.assertIn(label, gui)
        for removed in ('About TWAIN', 'Output Format', 'Color Processing', 'Import Folder', 'Raw photo'):
            self.assertNotIn(removed, gui)
        self.assertIn(core.SAVE_HINT, 'Please enter file name. Photo number will be appended automatically by the system[from 001]')


if __name__ == '__main__':
    unittest.main()
