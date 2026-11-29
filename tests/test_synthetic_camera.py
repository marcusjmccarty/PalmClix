"""Full 2.0 transfers against a strict synthetic camera (offline; USB is never opened)."""
import collections
import contextlib
import hashlib
import io
import json
import pathlib
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import bayer_demosaic  # noqa: E402
import decode_palmclix  # noqa: E402
import palmclix  # noqa: E402
from decode_palmclix import dsc_matched, mosaic_from_clip_frame  # noqa: E402
from palmclix import ProtocolError, main, transfer  # noqa: E402
from sq905_encoder import encode_still, smooth_mosaic  # noqa: E402
from synthetic_camera import SyntheticCamera, make_catalog, pseudo_random  # noqa: E402

MANIFEST_KEYS = {'schema', 'app_version', 'created_utc', 'source', 'camera_usb_id', 'model_id',
                 'complete', 'error', 'catalog_records', 'skipped_slots', 'unsupported_stop',
                 'entries', 'photos', 'decode_failures', 'recovery_probe'}
ENTRY_KEYS = {'index', 'catalog_slot', 'marker', 'kind', 'width', 'height', 'compressed', 'frames',
              'byte_count', 'file', 'sha256', 'received'}
PHOTO_KEYS = {'id', 'number', 'entry', 'frame', 'kind', 'width', 'height', 'compressed', 'hq', 'hs'}
EVENT_KEYS = {'metadata': {'model_id'},
              'catalog': {'entries', 'photos', 'skipped_slots', 'unsupported_stop', 'total_bytes', 'markers'},
              'stage': {'stage'},
              'chunk': {'entry', 'total_entries', 'completed_bytes', 'total_bytes'},
              'transfer': {'index', 'total'},
              'photo': {'index', 'total', 'id'},
              'warning': {'message'},
              'done': {'photos', 'entries', 'output'},
              'error': {'message'}}

# Spec section 4 test catalog: 0x01, 0x56, 0x76, 0x43, a 3-frame 0x53 clip, 0x63.
MIXED_RECORDS = [0x01, 0x56, 0x76, 0x43, (0x53, 3), 0x63]

# Spec 1.3/2.5 written out independently of decode_palmclix.render_base: High Quality =
# VNG, High Speed = bilinear, both followed by the 1.0 dsc-matched colour model
# (bayer_demosaic is OpenCV's arithmetic; tests/test_bayer_demosaic.py checks that).
SPEC_DEMOSAIC = {'hq': 'vng', 'hs': 'bilinear'}


def spec_base(mosaic, quality):
    return dsc_matched(bayer_demosaic.to_rgb(np.ascontiguousarray(mosaic, dtype=np.uint8), SPEC_DEMOSAIC[quality]))


def mixed_payloads():
    still = pseudo_random('still-0x56', 640 * 480)
    compressed_640, decoded_640 = encode_still(smooth_mosaic(640, 480))
    small = pseudo_random('still-0x43', 320 * 240)
    frames = [pseudo_random(f'clip-frame-{k}', 320 * 240) for k in (1, 2, 3)]
    compressed_320, decoded_320 = encode_still(smooth_mosaic(320, 240, phase=0.7))
    payloads = [still, compressed_640, small, b''.join(frames), compressed_320]
    return payloads, {'frames': frames, 'decoded_640': decoded_640, 'decoded_320': decoded_320}


def events_from(text):
    prefix = 'PALMCLIX_EVENT '
    return [json.loads(line[len(prefix):]) for line in text.splitlines() if line.startswith(prefix)]


def run_quietly(function, *args, **kwargs):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        result = function(*args, **kwargs)
    return result, out.getvalue(), err.getvalue()


def png(path):
    """Fully loaded copy of an image file (file closed), keeping its format name."""
    with Image.open(path) as image:
        copy = image.copy()
        copy.format = image.format
    return copy


@contextlib.contextmanager
def fake_usb_modules():
    """Stand-in pyusb for main()'s --download path; yields the devices it released."""
    usb = types.ModuleType('usb')
    core = types.ModuleType('usb.core')
    util = types.ModuleType('usb.util')

    def forbidden(**kwargs):
        raise AssertionError('real USB discovery attempted in a test')
    core.find = forbidden
    disposed = []
    util.dispose_resources = disposed.append
    usb.core, usb.util = core, util
    with patch.dict(sys.modules, {'usb': usb, 'usb.core': core, 'usb.util': util}):
        yield disposed


@contextlib.contextmanager
def fake_live_camera(camera):
    """Route main()'s --download path to the synthetic camera: no libusb, no lock file."""
    with fake_usb_modules() as disposed, \
            patch.object(palmclix, 'open_camera', lambda verbose=False: camera), \
            patch.object(palmclix, 'camera_single_instance_lock', contextlib.nullcontext):
        yield disposed


class MixedCatalogTransferTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = make_catalog(MIXED_RECORDS)
        cls.payloads, cls.parts = mixed_payloads()
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = pathlib.Path(cls.temp.name) / 'session'
        cls.camera = SyntheticCamera(cls.catalog, cls.payloads)
        # Record where the camera conversation stood at every decoding step.
        cls.decode_steps = []
        real_write_png, real_entry_mosaics = palmclix.write_png, decode_palmclix.entry_mosaics

        def write_png(rgb, path):
            cls.decode_steps.append(('write_png', cls.camera.pos))
            return real_write_png(rgb, path)

        def entry_mosaics(*args, **kwargs):
            cls.decode_steps.append(('entry_mosaics', cls.camera.pos))
            return real_entry_mosaics(*args, **kwargs)
        with patch.object(palmclix, 'write_png', write_png), \
                patch.object(decode_palmclix, 'entry_mosaics', entry_mosaics):
            cls.manifest, out, cls.stderr = run_quietly(transfer, cls.camera, 'auto', cls.root, json_progress=True)
        cls.camera.finished()
        cls.events = events_from(out)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_exact_chunk_sizes_and_read_markers(self):
        expected = ([(1, 32768, 0x81)] * 9 + [(1, 12288, 0x81)] +      # 0x56 640x480 raw
                    [(2, 32768, 0x00)] * 4 + [(2, 22528, 0x00)] +      # 0x76 640x480 2:1
                    [(3, 32768, 0x00)] * 2 + [(3, 11264, 0x00)] +      # 0x43 320x240 raw
                    [(4, 32768, 0x00)] * 7 + [(4, 1024, 0x00)] +       # 0x53 clip, 3 frames
                    [(5, 32768, 0x00), (5, 5632, 0x00)])               # 0x63 320x240 2:1
        self.assertEqual(self.camera.data_reads, expected)
        # one boundary command per entry, carrying that entry's read marker
        self.assertEqual(self.camera.boundaries, [0x81, 0x00, 0x00, 0x00, 0x00])
        # the skipped 0x01 slot caused no read at all
        self.assertEqual(sum(size for _, size, _ in self.camera.data_reads), sum(map(len, self.payloads)))

    def test_every_entry_lands_in_its_own_file(self):
        files = sorted(p.name for p in (self.root / 'entries').iterdir())
        self.assertEqual(files, ['E001.bin', 'E002.bin', 'E003.bin', 'E004.bin', 'E005.bin'])
        for index, payload in enumerate(self.payloads, 1):
            data = (self.root / 'entries' / f'E{index:03d}.bin').read_bytes()
            self.assertEqual(data, payload, f'entry {index}')
            entry = self.manifest['entries'][index - 1]
            self.assertEqual(entry['file'], f'entries/E{index:03d}.bin')
            self.assertEqual(entry['sha256'], hashlib.sha256(payload).hexdigest())
            self.assertTrue(entry['received'])
        self.assertEqual((self.root / 'catalog.bin').read_bytes(), self.catalog)

    def test_manifest_describes_the_session(self):
        m = json.loads((self.root / 'manifest.json').read_text())
        self.assertEqual(m, self.manifest)
        self.assertEqual((m['schema'], m['app_version'], m['source']),
                         ('palmclix-session/2', palmclix.APP_VERSION, 'camera'))
        self.assertEqual((m['complete'], m['error'], m['model_id']), (True, None, '09 05 01 19'))
        self.assertEqual(m['catalog_records'], 6)
        self.assertEqual(m['skipped_slots'], [{'slot': 1, 'marker': '0x01',
                                               'record_hex': self.catalog[:16].hex(' ')}])
        self.assertIsNone(m['unsupported_stop'])
        self.assertEqual([(e['catalog_slot'], e['marker'], e['kind'], e['width'], e['height'],
                           e['compressed'], e['frames'], e['byte_count']) for e in m['entries']],
                         [(2, '0x56', 'still', 640, 480, False, 1, 307200),
                          (3, '0x76', 'still', 640, 480, True, 1, 153600),
                          (4, '0x43', 'still', 320, 240, False, 1, 76800),
                          (5, '0x53', 'clip', 320, 240, False, 3, 230400),
                          (6, '0x63', 'still', 320, 240, True, 1, 38400)])
        self.assertEqual([(p['id'], p['entry'], p['frame'], p['kind'], p['compressed']) for p in m['photos']],
                         [('P001', 1, 1, 'still', False), ('P002', 2, 1, 'still', True),
                          ('P003', 3, 1, 'still', False), ('P004', 4, 1, 'clip-frame', False),
                          ('P005', 4, 2, 'clip-frame', False), ('P006', 4, 3, 'clip-frame', False),
                          ('P007', 5, 1, 'still', True)])
        self.assertEqual(m['decode_failures'], [])
        self.assertIsNone(m['recovery_probe'])

    def test_manifest_keys_exactly_as_spec(self):
        m = self.manifest
        self.assertEqual(set(m), MANIFEST_KEYS)
        self.assertEqual(list(m), list(palmclix.MANIFEST_KEYS))
        for entry in m['entries']:
            self.assertEqual(set(entry), ENTRY_KEYS)
        for photo in m['photos']:
            self.assertEqual(set(photo), PHOTO_KEYS)
        for skipped in m['skipped_slots']:
            self.assertEqual(set(skipped), {'slot', 'marker', 'record_hex'})

    def test_photos_are_decoded_rgb_pngs_of_the_right_size(self):
        for photo in self.manifest['photos']:
            for quality in ('hq', 'hs'):
                image = png(self.root / photo[quality])
                self.assertEqual((image.format, image.mode), ('PNG', 'RGB'))
                self.assertEqual(image.size, (photo['width'], photo['height']))
        self.assertEqual(sorted(p.name for p in (self.root / 'photos').iterdir()),
                         sorted(f'P{i:03d}_{q}.png' for i in range(1, 8) for q in ('hq', 'hs')))
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),
                         ['catalog.bin', 'entries', 'manifest.json', 'photos'])

    def test_decoded_pixels_follow_the_libgphoto2_orientation(self):
        def same(photo_id, mosaic):
            for quality in ('hq', 'hs'):
                got = np.asarray(png(self.root / 'photos' / f'{photo_id}_{quality}.png'))
                self.assertTrue(np.array_equal(got, spec_base(mosaic, quality)), f'{photo_id} {quality}')
        same('P001', np.frombuffer(self.payloads[0], np.uint8).reshape(480, 640)[::-1])
        same('P002', self.parts['decoded_640'])
        same('P003', np.frombuffer(self.payloads[2], np.uint8).reshape(240, 320)[::-1])
        for k, frame in enumerate(self.parts['frames']):          # frame order, de-mirrored
            same(f'P00{4 + k}', np.frombuffer(frame, np.uint8).reshape(240, 320)[:, ::-1])
        same('P007', self.parts['decoded_320'])
        self.assertTrue(np.array_equal(mosaic_from_clip_frame(self.parts['frames'][0], 320, 240),
                                       np.frombuffer(self.parts['frames'][0], np.uint8).reshape(240, 320)[:, ::-1]))

    def test_compressed_photo_resembles_its_source(self):
        target = spec_base(smooth_mosaic(640, 480), 'hq').astype(int)
        got = np.asarray(png(self.root / 'photos/P002_hq.png')).astype(int)
        self.assertLess(np.abs(got - target).mean(), 8)

    def test_json_events(self):
        events = self.events
        for item in events:
            self.assertEqual(set(item) - {'event'}, EVENT_KEYS[item['event']], item)
        names = [e['event'] for e in events]
        self.assertEqual(names[:2], ['metadata', 'catalog'])
        self.assertEqual(events[1], {'event': 'catalog', 'entries': 5, 'photos': 7, 'skipped_slots': 1,
                                     'unsupported_stop': False, 'total_bytes': 806400,
                                     'markers': ['0x56', '0x76', '0x43', '0x53', '0x63']})
        self.assertEqual(names[2], 'warning')
        self.assertIn('slot 1', events[2]['message'])
        self.assertEqual([e['stage'] for e in events if e['event'] == 'stage'], ['transfer', 'decode'])
        chunks = [e for e in events if e['event'] == 'chunk']
        self.assertEqual(len(chunks), 28)
        self.assertEqual([c['completed_bytes'] for c in chunks],
                         [int(x) for x in np.cumsum([s for _, s, _ in self.camera.data_reads])])
        self.assertTrue(all(c['total_bytes'] == 806400 and c['total_entries'] == 5 for c in chunks))
        self.assertEqual([c['entry'] for c in chunks], [e for e, _, _ in self.camera.data_reads])
        self.assertEqual([(e['index'], e['total']) for e in events if e['event'] == 'transfer'],
                         [(i, 5) for i in range(1, 6)])
        self.assertEqual([(e['index'], e['total'], e['id']) for e in events if e['event'] == 'photo'],
                         [(i, 7, f'P{i:03d}') for i in range(1, 8)])
        self.assertEqual(events[-1], {'event': 'done', 'photos': 7, 'entries': 5, 'output': str(self.root)})
        # photo events follow the transfer events (the USB-side ordering is checked below)
        self.assertLess(names.index('transfer'), names.index('photo'))
        self.assertGreater(names.index('photo'), max(i for i, n in enumerate(names) if n == 'chunk'))

    def test_decoding_starts_only_after_the_last_usb_command(self):
        # Every USB step, including the last boundary command and the end-of-session
        # clear, was sent before the first entry was decoded or any PNG was written.
        self.assertEqual(self.camera.script[-3:], [('out', 0xc0, 0, 0x00), ('out', 6, 0xa0, 0), ('in', 1, b'\x50')])
        self.assertEqual(collections.Counter(step for step, _ in self.decode_steps),
                         {'entry_mosaics': 5, 'write_png': 14})
        self.assertEqual({position for _, position in self.decode_steps}, {len(self.camera.script)})


class SimulateCliTests(unittest.TestCase):
    def test_mixed_catalog_replay_through_main(self):
        payloads, _ = mixed_payloads()
        camera = SyntheticCamera(make_catalog(MIXED_RECORDS), payloads, catalog_marker=0x82)
        with tempfile.TemporaryDirectory() as temp:
            capture = pathlib.Path(temp) / 'mixed.pcap'
            camera.write_pcap(capture)
            out = pathlib.Path(temp) / 'replay'
            code, stdout, stderr = run_quietly(main, ['--simulate', str(capture), '--json-progress',
                                                      '--output', str(out)])
            self.assertEqual(code, 0, stderr)
            self.assertIn('PASS', stderr)
            manifest = json.loads((out / 'manifest.json').read_text())
            self.assertEqual((manifest['source'], manifest['complete']), ('replay', True))
            self.assertEqual(len(manifest['photos']), 7)
            for index, payload in enumerate(payloads, 1):
                self.assertEqual((out / f'entries/E{index:03d}.bin').read_bytes(), payload)
            events = events_from(stdout)
            self.assertEqual(events[-1]['event'], 'done')
            self.assertEqual(len([e for e in events if e['event'] == 'chunk']), 28)

    def test_replay_with_missing_events_fails_strictly(self):
        payloads, _ = mixed_payloads()
        camera = SyntheticCamera(make_catalog(MIXED_RECORDS), payloads)
        camera.script.insert(-2, ('out', 6, 0xa0, 0))      # an extra recorded command never sent
        camera.script.insert(-2, ('in', 1, b'\x50'))
        with tempfile.TemporaryDirectory() as temp:
            capture = pathlib.Path(temp) / 'mixed.pcap'
            camera.write_pcap(capture)
            out = pathlib.Path(temp) / 'replay'
            code, stdout, _ = run_quietly(main, ['--simulate', str(capture), '--json-progress',
                                                 '--output', str(out)])
            self.assertEqual(code, 1)
            self.assertEqual(events_from(stdout)[-1]['event'], 'error')


class ChunkingAndEmptyEntryTests(unittest.TestCase):
    def run_camera(self, records, payloads, **camera_options):
        camera = SyntheticCamera(make_catalog(records), payloads, **camera_options)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = pathlib.Path(temp.name) / 'session'
        manifest, out, _ = run_quietly(transfer, camera, 'auto', root, json_progress=True)
        camera.finished()
        return camera, root, manifest, events_from(out)

    def test_exact_multiple_of_0x8000(self):
        clip = pseudo_random('clip32', 32 * 320 * 240)          # 2457600 bytes = 75 x 0x8000
        still = pseudo_random('after-clip', 640 * 480)
        camera, root, manifest, _ = self.run_camera([(0x53, 32), 0x56], [clip, still])
        self.assertEqual(camera.data_reads, [(1, 0x8000, 0x81)] * 75 +
                         [(2, 32768, 0x00)] * 9 + [(2, 12288, 0x00)])
        self.assertEqual(camera.boundaries, [0x81, 0x00])
        self.assertEqual((root / 'entries/E001.bin').read_bytes(), clip)
        self.assertEqual((root / 'entries/E002.bin').read_bytes(), still)
        self.assertEqual(len(manifest['photos']), 33)
        self.assertEqual(manifest['photos'][31]['frame'], 32)
        self.assertEqual(manifest['photos'][32]['kind'], 'still')

    def test_zero_frame_clip_and_unknown_markers_read_nothing(self):
        still = pseudo_random('0x43', 320 * 240)
        camera, root, manifest, events = self.run_camera([(0x53, 0), 0x02, 0x43, 0x01], [b'', still])
        # the first entry actually read gets the 0x81 marker
        self.assertEqual(camera.data_reads, [(2, 32768, 0x81)] * 2 + [(2, 11264, 0x81)])
        self.assertEqual(camera.boundaries, [0x81])
        self.assertEqual([s['slot'] for s in manifest['skipped_slots']], [2, 4])
        clip = manifest['entries'][0]
        self.assertEqual((clip['frames'], clip['byte_count'], clip['received']), (0, 0, True))
        self.assertEqual((root / 'entries/E001.bin').read_bytes(), b'')
        self.assertEqual([p['entry'] for p in manifest['photos']], [2])
        self.assertEqual(manifest['photos'][0]['id'], 'P001')
        warnings = [e['message'] for e in events if e['event'] == 'warning']
        self.assertEqual(len(warnings), 3)
        self.assertTrue(any('0 frames' in w for w in warnings))

    def test_only_empty_entries_never_touch_the_data_register(self):
        camera, root, manifest, events = self.run_camera([(0x72, 0)], [b''], data_phase=False)
        self.assertEqual(camera.data_reads, [])
        self.assertEqual((manifest['complete'], len(manifest['entries']), manifest['photos']), (True, 1, []))
        self.assertNotIn('stage', [e['event'] for e in events])

    def test_zero_supported_entries_is_a_normal_session(self):
        for records in ([0x01], []):
            with self.subTest(records=records):
                camera, root, manifest, events = self.run_camera(records, [], data_phase=False)
                self.assertTrue(manifest['complete'])
                self.assertEqual((manifest['entries'], manifest['photos']), ([], []))
                self.assertEqual(manifest['catalog_records'], len(records))
                self.assertTrue((root / 'catalog.bin').is_file())
                self.assertTrue((root / 'manifest.json').is_file())
                self.assertEqual(events[-1], {'event': 'done', 'photos': 0, 'entries': 0, 'output': str(root)})

    def test_unsupported_stop_downloads_what_comes_before(self):
        still = pseudo_random('before-stop', 640 * 480)
        camera, root, manifest, events = self.run_camera([0x56, 0x7a, 0x56, 0x01], [still])
        self.assertEqual(camera.data_reads, [(1, 32768, 0x81)] * 9 + [(1, 12288, 0x81)])
        self.assertEqual(manifest['unsupported_stop'], {'slot': 2, 'marker': '0x7a', 'remaining_records': 3})
        self.assertEqual(set(manifest['unsupported_stop']), {'slot', 'marker', 'remaining_records'})
        self.assertEqual(manifest['skipped_slots'], [])
        self.assertEqual(len(manifest['photos']), 1)
        catalog = next(e for e in events if e['event'] == 'catalog')
        self.assertTrue(catalog['unsupported_stop'])
        self.assertTrue(any('3 catalog entries left on the camera' in e['message']
                            for e in events if e['event'] == 'warning'))

    def test_requested_count_must_match_before_any_data_read(self):
        camera = SyntheticCamera(make_catalog([0x56, 0x56]), [], data_phase=False)
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp) / 'session'
            with self.assertRaisesRegex(ProtocolError, 'not the requested 3'):
                run_quietly(transfer, camera, '3', root)
            camera.finished()
            manifest = json.loads((root / 'manifest.json').read_text())
            self.assertFalse(manifest['complete'])
            self.assertIn('not the requested 3', manifest['error'])
            self.assertFalse(any(e['received'] for e in manifest['entries']))

    def test_unknown_model_stops_after_the_id(self):
        camera = SyntheticCamera(make_catalog([0x56]), [], model=bytes.fromhex('09 05 01 32'))
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp) / 'session'
            with self.assertRaisesRegex(ProtocolError, 'Unknown camera model'):
                run_quietly(transfer, camera, 'auto', root)
            self.assertEqual(camera.pos, 3)
            manifest = json.loads((root / 'manifest.json').read_text())
            self.assertEqual(set(manifest), MANIFEST_KEYS)
            self.assertEqual((manifest['complete'], manifest['model_id'], manifest['catalog_records']),
                             (False, None, None))

    def test_output_must_be_new_or_empty(self):
        camera = SyntheticCamera(make_catalog([0x01]), [], data_phase=False)
        with tempfile.TemporaryDirectory() as temp:
            busy = pathlib.Path(temp) / 'busy'
            busy.mkdir()
            (busy / 'precious.png').write_bytes(b'MINE')
            with self.assertRaisesRegex(ProtocolError, 'not empty'):
                transfer(camera, 'auto', busy)
            self.assertEqual(camera.calls, [])
            self.assertEqual((busy / 'precious.png').read_bytes(), b'MINE')
            a_file = pathlib.Path(temp) / 'file'
            a_file.write_bytes(b'x')
            with self.assertRaisesRegex(ProtocolError, 'not a folder'):
                transfer(camera, 'auto', a_file)
            finder = pathlib.Path(temp) / 'finder'
            finder.mkdir()
            (finder / '.DS_Store').write_bytes(b'')
            manifest, _, _ = run_quietly(transfer, camera, 'auto', finder)
            self.assertTrue(manifest['complete'])


class InterruptedTransferTests(unittest.TestCase):
    def test_usb_error_mid_transfer_keeps_received_photos_and_exits_1(self):
        payloads, _ = mixed_payloads()
        # Reads 1-10 are entry 1, 11-15 entry 2; fail inside entry 3 (0x43).
        camera = SyntheticCamera(make_catalog(MIXED_RECORDS), payloads, fail_on_read=17)
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp) / 'staging.partial'
            with fake_live_camera(camera) as disposed:
                code, stdout, stderr = run_quietly(main, ['--download', 'auto', '--i-accept-experimental-usb',
                                                          '--json-progress', '--output', str(root)])
            self.assertEqual(code, 1)
            self.assertEqual(disposed, [camera])                     # interface released once
            self.assertEqual(camera.calls_after_failure, 0)           # no retry, no further commands
            events = events_from(stdout)
            self.assertEqual(events[-1]['event'], 'error')
            self.assertIn('simulated cable pull', events[-1]['message'])
            self.assertNotIn('done', [e['event'] for e in events])
            self.assertEqual([e['id'] for e in events if e['event'] == 'photo'], ['P001', 'P002'])
            manifest = json.loads((root / 'manifest.json').read_text())
            self.assertEqual(set(manifest), MANIFEST_KEYS)
            self.assertFalse(manifest['complete'])
            self.assertIn('simulated cable pull', manifest['error'])
            self.assertEqual([e['received'] for e in manifest['entries']], [True, True, False, False, False])
            self.assertEqual([e['file'] for e in manifest['entries']],
                             ['entries/E001.bin', 'entries/E002.bin', None, None, None])
            self.assertEqual(sorted(p.name for p in (root / 'entries').iterdir()), ['E001.bin', 'E002.bin'])
            self.assertEqual([p['id'] for p in manifest['photos']], ['P001', 'P002'])
            for photo in manifest['photos']:
                self.assertEqual(png(root / photo['hq']).size, (640, 480))
                self.assertTrue((root / photo['hs']).is_file())
            self.assertEqual(manifest['decode_failures'], [])

    def test_release_failure_after_unplug_does_not_mask_the_error(self):
        payloads, _ = mixed_payloads()
        camera = SyntheticCamera(make_catalog(MIXED_RECORDS), payloads, fail_on_read=12)
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp) / 'staging.partial'
            with fake_live_camera(camera):
                def gone(device):
                    raise OSError(19, 'No such device (it may have been disconnected)')
                sys.modules['usb.util'].dispose_resources = gone
                code, stdout, stderr = run_quietly(main, ['--download', 'auto', '--i-accept-experimental-usb',
                                                          '--json-progress', '--output', str(root)])
            self.assertEqual(code, 1)
            self.assertIn('simulated cable pull', events_from(stdout)[-1]['message'])
            self.assertIn('could not release the camera cleanly', stderr)
            self.assertEqual([p['id'] for p in json.loads((root / 'manifest.json').read_text())['photos']], ['P001'])

    def test_error_in_first_entry_leaves_an_empty_partial_session(self):
        payloads, _ = mixed_payloads()
        camera = SyntheticCamera(make_catalog(MIXED_RECORDS), payloads, fail_on_read=1)
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp) / 'staging.partial'
            with self.assertRaises(OSError):
                run_quietly(transfer, camera, 'auto', root)
            manifest = json.loads((root / 'manifest.json').read_text())
            self.assertEqual((manifest['complete'], manifest['photos']), (False, []))
            self.assertFalse((root / 'entries').exists())


class LiveSessionGuardTests(unittest.TestCase):
    """--download holds the single-instance camera lock; session files are never overwritten."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = pathlib.Path(temp.name)
        home = patch.object(pathlib.Path, 'home', classmethod(lambda cls: self.temp / 'home'))
        home.start()                                   # the lock file lives in a temporary home
        self.addCleanup(home.stop)

    def lock_is_held(self):
        try:
            with palmclix.camera_single_instance_lock():
                return False
        except ProtocolError:
            return True

    def download(self, output):
        return run_quietly(main, ['--download', 'auto', '--i-accept-experimental-usb', '--json-progress',
                                  '--output', str(output)])

    def test_download_refuses_while_another_session_holds_the_lock(self):
        opened = []
        with fake_usb_modules(), patch.object(palmclix, 'open_camera', lambda verbose=False: opened.append(1)):
            with palmclix.camera_single_instance_lock():
                code, stdout, _ = self.download(self.temp / 'session')
        self.assertEqual(code, 1)
        self.assertEqual(opened, [])                   # the camera was never opened
        self.assertEqual([e['event'] for e in events_from(stdout)], ['error'])
        self.assertIn('Another PalmClix camera session', events_from(stdout)[0]['message'])
        self.assertFalse((self.temp / 'session').exists())
        self.assertTrue((self.temp / 'home/.cache/PalmClix/camera.lock').is_file())

    def test_download_holds_the_lock_for_the_whole_camera_session(self):
        camera = SyntheticCamera(make_catalog([0x56]), [pseudo_random('locked', 640 * 480)])
        seen = []
        real_transfer = palmclix.transfer

        def open_camera(verbose=False):
            seen.append(('open', self.lock_is_held()))
            return camera

        def locked_transfer(*args, **kwargs):
            seen.append(('transfer', self.lock_is_held()))
            try:
                return real_transfer(*args, **kwargs)
            finally:
                seen.append(('after transfer', self.lock_is_held()))
        with fake_usb_modules() as disposed, patch.object(palmclix, 'open_camera', open_camera), \
                patch.object(palmclix, 'transfer', locked_transfer):
            code, _, stderr = self.download(self.temp / 'session')
        self.assertEqual(code, 0, stderr)
        camera.finished()
        self.assertEqual(seen, [('open', True), ('transfer', True), ('after transfer', True)])
        self.assertEqual(disposed, [camera])
        self.assertFalse(self.lock_is_held())          # released when the session ends

    def test_session_files_are_never_overwritten(self):
        existing = self.temp / 'E001.bin'
        existing.write_bytes(b'FIRST')
        with self.assertRaises(FileExistsError):
            palmclix.save_bytes_safely(existing, b'SECOND')
        self.assertEqual(existing.read_bytes(), b'FIRST')
        # catalog.bin and entries/E*.bin are written that way
        root = self.temp / 'session'
        (root / 'entries').mkdir(parents=True)
        (root / 'catalog.bin').write_bytes(b'OLD CATALOG')
        (root / 'entries/E001.bin').write_bytes(b'OLD ENTRY')
        session = palmclix._Session(root, 'camera', False)
        catalog = make_catalog([0x56])
        with self.assertRaises(FileExistsError):
            session.save_catalog(catalog)
        session.set_plan(palmclix.parse_catalog(catalog))
        with self.assertRaises(FileExistsError):
            session.store_entry(session.manifest['entries'][0], pseudo_random('new', 640 * 480))
        self.assertEqual((root / 'catalog.bin').read_bytes(), b'OLD CATALOG')
        self.assertEqual((root / 'entries/E001.bin').read_bytes(), b'OLD ENTRY')
        self.assertFalse(session.manifest['entries'][0]['received'])


class DecoderFailureTests(unittest.TestCase):
    def test_no_decodable_photo_is_an_error_but_keeps_the_raw_data(self):
        payloads, _ = mixed_payloads()
        camera = SyntheticCamera(make_catalog(MIXED_RECORDS), payloads)
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp) / 'staging.partial'
            # simulate a broken image library inside the bundle
            with fake_live_camera(camera), patch.dict(sys.modules, {'decode_palmclix': None}):
                code, stdout, _ = run_quietly(main, ['--download', 'auto', '--i-accept-experimental-usb',
                                                     '--json-progress', '--output', str(root)])
            camera.finished()                                  # the USB session itself completed
            self.assertEqual(code, 1)
            events = events_from(stdout)
            self.assertEqual(events[-1]['event'], 'error')
            message = events[-1]['message']
            self.assertIn('None of the 7 downloaded photos could be decoded', message)
            self.assertIn('the camera still holds the photos', message)
            # The app deletes a staging folder that has no photos, so no folder is named.
            self.assertNotIn(str(root), message)
            self.assertNotIn('kept in', message)
            self.assertEqual(len([e for e in events if e['event'] == 'warning']), 1 + 7)
            manifest = json.loads((root / 'manifest.json').read_text())
            self.assertFalse(manifest['complete'])
            self.assertIn('could be decoded', manifest['error'])
            self.assertEqual(manifest['photos'], [])
            self.assertEqual(len(manifest['decode_failures']), 7)
            self.assertTrue(all(e['received'] for e in manifest['entries']))
            self.assertEqual(len(list((root / 'entries').iterdir())), 5)
            # once the decoder works again, the session can be rebuilt offline
            code, _, _ = run_quietly(main, ['--decode-session', str(root)])
            self.assertEqual(code, 0)
            self.assertEqual(len(json.loads((root / 'manifest.json').read_text())['photos']), 7)

    def test_decode_session_leaves_manifest_alone_when_nothing_decodes(self):
        payloads, _ = mixed_payloads()
        camera = SyntheticCamera(make_catalog(MIXED_RECORDS), payloads)
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp) / 'session'
            run_quietly(transfer, camera, 'auto', root)
            before = (root / 'manifest.json').read_bytes()
            with patch.dict(sys.modules, {'decode_palmclix': None}):
                code, _, _ = run_quietly(main, ['--decode-session', str(root), '--rebuild'])
            self.assertEqual(code, 1)
            self.assertEqual((root / 'manifest.json').read_bytes(), before)


class DecodeSessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name) / 'session'
        payloads, _ = mixed_payloads()
        camera = SyntheticCamera(make_catalog(MIXED_RECORDS), payloads)
        self.manifest, _, _ = run_quietly(transfer, camera, 'auto', self.root)
        self.original = {p.name: p.read_bytes() for p in (self.root / 'photos').iterdir()}

    def decode(self, *extra):
        code, stdout, stderr = run_quietly(main, ['--decode-session', str(self.root), '--json-progress', *extra])
        return code, events_from(stdout), stderr

    def test_rebuilds_missing_photos_and_keeps_existing_ones(self):
        (self.root / 'photos/P003_hq.png').unlink()
        (self.root / 'photos/P005_hs.png').unlink()
        Image.new('RGB', (640, 480)).save(self.root / 'photos/P001_hq.png')    # user-visible "edit"
        edited = (self.root / 'photos/P001_hq.png').read_bytes()
        code, events, _ = self.decode()
        self.assertEqual(code, 0)
        self.assertEqual((self.root / 'photos/P003_hq.png').read_bytes(), self.original['P003_hq.png'])
        self.assertEqual((self.root / 'photos/P005_hs.png').read_bytes(), self.original['P005_hs.png'])
        self.assertEqual((self.root / 'photos/P001_hq.png').read_bytes(), edited)
        self.assertEqual(events[-1]['event'], 'done')
        self.assertEqual(events[-1]['photos'], 7)
        manifest = json.loads((self.root / 'manifest.json').read_text())
        self.assertEqual(manifest['photos'], self.manifest['photos'])
        # --rebuild overwrites everything with freshly decoded photos
        code, events, _ = self.decode('--rebuild')
        self.assertEqual(code, 0)
        self.assertEqual({p.name: p.read_bytes() for p in (self.root / 'photos').iterdir()}, self.original)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),
                         ['catalog.bin', 'entries', 'manifest.json', 'photos'])

    def test_rebuild_from_entries_alone(self):
        for path in (self.root / 'photos').iterdir():
            path.unlink()
        (self.root / 'photos').rmdir()
        code, events, _ = self.decode()
        self.assertEqual(code, 0)
        self.assertEqual({p.name: p.read_bytes() for p in (self.root / 'photos').iterdir()}, self.original)
        self.assertEqual([e['id'] for e in events if e['event'] == 'photo'], [f'P{i:03d}' for i in range(1, 8)])

    def damage_clip_entry(self):
        damaged = bytearray((self.root / 'entries/E004.bin').read_bytes())
        damaged[100] ^= 0xff                          # no longer matches its SHA-256
        (self.root / 'entries/E004.bin').write_bytes(bytes(damaged))

    def test_damaged_entry_becomes_a_decode_failure(self):
        self.damage_clip_entry()
        for name in ('P004_hs.png', 'P005_hq.png', 'P006_hq.png', 'P006_hs.png'):
            (self.root / 'photos' / name).unlink()   # no complete earlier pair to fall back on
        code, events, _ = self.decode('--rebuild')
        self.assertEqual(code, 0)
        manifest = json.loads((self.root / 'manifest.json').read_text())
        self.assertEqual([p['id'] for p in manifest['photos']], ['P001', 'P002', 'P003', 'P007'])
        self.assertEqual([(f['entry'], f['frame']) for f in manifest['decode_failures']], [(4, 1), (4, 2), (4, 3)])
        for failure in manifest['decode_failures']:
            self.assertEqual(set(failure), {'entry', 'frame', 'error'})
            self.assertIn('SHA-256', failure['error'])
        warnings = [e['message'] for e in events if e['event'] == 'warning']
        self.assertEqual(len(warnings), 3)
        self.assertTrue(all('could not be decoded' in w for w in warnings), warnings)
        self.assertEqual(events[-1]['photos'], 4)
        # nothing is deleted: the remaining single PNGs of the failed photos stay as they were
        self.assertEqual((self.root / 'photos/P004_hq.png').read_bytes(), self.original['P004_hq.png'])
        self.assertEqual((self.root / 'photos/P005_hs.png').read_bytes(), self.original['P005_hs.png'])

    def test_rebuild_never_drops_a_photo_whose_pngs_are_still_there(self):
        (self.root / 'entries/E003.bin').unlink()      # P003's entry is gone
        self.damage_clip_entry()                       # P004-P006 can no longer be rebuilt
        code, events, _ = self.decode('--rebuild')
        self.assertEqual(code, 0)
        manifest = json.loads((self.root / 'manifest.json').read_text())
        self.assertEqual(manifest['photos'], self.manifest['photos'])          # the gallery is unchanged
        self.assertEqual(manifest['decode_failures'], [])
        self.assertEqual({p.name: p.read_bytes() for p in (self.root / 'photos').iterdir()}, self.original)
        warnings = [e['message'] for e in events if e['event'] == 'warning']
        self.assertEqual(len(warnings), 4)
        self.assertTrue(all('could not be rebuilt' in w and 'existing PNG files are kept' in w
                            for w in warnings), warnings)
        self.assertEqual([e['id'] for e in events if e['event'] == 'photo'], [f'P{i:03d}' for i in range(1, 8)])
        self.assertEqual(events[-1], {'event': 'done', 'photos': 7, 'entries': 5, 'output': str(self.root)})

    def test_rebuild_that_rebuilds_nothing_leaves_the_session_alone(self):
        for path in (self.root / 'entries').iterdir():
            path.unlink()
        before = (self.root / 'manifest.json').read_bytes()
        code, events, _ = self.decode('--rebuild')
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]['event'], 'error')
        self.assertIn('could be rebuilt', events[-1]['message'])
        self.assertIn('manifest left unchanged', events[-1]['message'])
        self.assertEqual((self.root / 'manifest.json').read_bytes(), before)
        self.assertEqual({p.name: p.read_bytes() for p in (self.root / 'photos').iterdir()}, self.original)

    def test_rejects_non_sessions_and_misuse(self):
        with tempfile.TemporaryDirectory() as temp:
            code, stdout, _ = run_quietly(main, ['--decode-session', temp, '--json-progress'])
            self.assertEqual(code, 1)
            self.assertEqual(events_from(stdout)[-1]['event'], 'error')
            (pathlib.Path(temp) / 'manifest.json').write_text('{"schema": "something-else"}')
            self.assertEqual(run_quietly(main, ['--decode-session', temp])[0], 1)
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            main(['--simulate', 'x.pcap', '--rebuild'])


if __name__ == '__main__':
    unittest.main()
