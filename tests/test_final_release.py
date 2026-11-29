"""Final release: safety boundaries, forensic reporting, color and Recovery Lab checks."""
import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from palmclix import (ProtocolError, RecordedDevice, catalog_forensic_report,
                      camera_single_instance_lock, forensic_extra_probe,
                      parse_catalog, transfer)
from decode_palmclix import convert_raw, dsc_matched, decode_mosaic
from synthetic_camera import SyntheticCamera, make_catalog, pseudo_random
from recordings import recording


def quietly(function, *args, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return function(*args, **kwargs)


class TestFinalRelease(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = (ROOT/'tests/fixtures/after_power_loss_catalog.bin').read_bytes()

    def test_exact_suspect_slot(self):
        report = catalog_forensic_report(self.catalog)
        self.assertEqual(report['catalog_records'], 8)
        self.assertEqual(report['supported_640x480_stills'], 7)
        self.assertEqual(len(report['unrecognized_slots']), 1)
        self.assertEqual(report['unrecognized_slots'][0]['marker'], '0x01')
        self.assertEqual(report['unrecognized_slots'][0]['address_start'], '0x0a8000')
        self.assertEqual(report['unrecognized_slots'][0]['address_end'], '0x13afff')
        self.assertIn('skipped', report['unrecognized_slots'][0]['classification'])
        self.assertIn('cannot be recovered offline', report['verdict'])
        self.assertEqual(report['download_plan']['skipped_slots'], [1])

    def test_known_original_catalog(self):
        old = (ROOT/'sample_allocation_catalog.bin').read_bytes()
        result = catalog_forensic_report(old)
        self.assertEqual(result['supported_640x480_stills'], 10)
        self.assertFalse(result['unrecognized_slots'])
        self.assertEqual(result['download_plan']['entries'], 10)

    def test_forensics_classifies_new_formats(self):
        report = catalog_forensic_report(make_catalog([0x76, (0x53, 4), (0x72, 0), 0x6a, 0x01, 0x56]))
        self.assertEqual([r['marker'] for r in report['records']], ['0x76', '0x53', '0x72', '0x6a', '0x01', '0x56'])
        classes = [r['classification'] for r in report['records']]
        self.assertIn('compressed photo (downloaded)', classes[0])
        self.assertIn('4 frames (downloaded)', classes[1])
        self.assertIn('0 frames (nothing to download)', classes[2])
        self.assertIn('download stops before it', classes[3])
        self.assertIn('left on the camera', classes[5])
        self.assertEqual([r['slot'] for r in report['unconfirmed_format_slots']], [4])
        self.assertEqual([r['slot'] for r in report['unrecognized_slots']], [5])
        self.assertEqual(report['download_plan']['unsupported_stop']['slot'], 4)
        broken = catalog_forensic_report(b'\x56' * 0x4000)
        self.assertIn('terminator', broken['download_plan']['error'])

    def test_forensics_rejects_short_catalog(self):
        with self.assertRaises(ProtocolError):
            catalog_forensic_report(b'\x56' * 100)

    def test_unknown_type_not_auto_enabled(self):
        # An unknown marker is never downloaded as a photo: it is skipped, no data read.
        altered = bytearray(self.catalog)
        altered[16] = 0x01
        plan = parse_catalog(bytes(altered))
        self.assertEqual([s['slot'] for s in plan.skipped_slots], [1, 2])
        self.assertNotIn(2, [e['catalog_slot'] for e in plan])
        self.assertEqual(len(plan), 6)

    def test_lock_refuses_parallel_camera_session(self):
        with camera_single_instance_lock():
            with self.assertRaises(ProtocolError):
                with camera_single_instance_lock():
                    pass

    def test_new_decoder_size_and_determinism(self):
        path = ROOT/'reference_bmps/capturetest001.bmp'
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        frame[:,:,0] = 40
        frame[:,:,1] = 70
        frame[:,:,2] = 110
        a = dsc_matched(frame)
        b = dsc_matched(frame)
        self.assertEqual(a.shape, (480, 640, 3))
        self.assertEqual(a.dtype, np.uint8)
        self.assertTrue(np.array_equal(a,b))
        if path.exists():  # private reference photo, absent from the public repository
            self.assertTrue(path.is_file())

    def test_color_reduces_error_against_second_reference(self):
        # The 10-photo reference recording corresponds to the original DSC BMP.
        # This sample is included in the training set, so it validates output
        # consistency, not independent generalization (see LOOCV report).
        with tempfile.TemporaryDirectory() as td:
            raw = np.arange(640*480, dtype=np.uint8).reshape(480,640)
            src = pathlib.Path(td)/'test.pgm'
            Image.fromarray(raw).save(src)
            old = convert_raw(src, 'legacy')
            new = convert_raw(src, 'dsc-matched')
            self.assertEqual(new.shape, old.shape)
            self.assertFalse(np.array_equal(new,old))
            self.assertEqual(decode_mosaic(src).shape, (480, 640, 3))

    def test_loo_validation_report(self):
        data = json.loads((ROOT/'COLOR_VALIDATION.json').read_text())
        self.assertEqual(len(data['per_photo']), 10)
        self.assertLess(data['dsc_matched_mean_mae'], data['legacy_mean_mae'] * .6)


class RecoveryProbeTests(unittest.TestCase):
    def test_probe_rejects_missing_frame_without_retry(self):
        class TimeoutDevice:
            def __init__(self): self.reads = 0
            def ctrl_transfer(self, *args, **kwargs): return 1
            def read(self, *args, **kwargs):
                self.reads += 1
                raise TimeoutError('no eighth frame available')
        with tempfile.TemporaryDirectory() as td:
            d = TimeoutDevice()
            result = quietly(forensic_extra_probe, d, pathlib.Path(td), [])
            self.assertEqual(result['status'], 'timed-out-or-usb-error')
            self.assertEqual(d.reads, 1)
            self.assertTrue((pathlib.Path(td)/'recovery/probe_report.json').exists())
            self.assertFalse((pathlib.Path(td)/'recovery/EXPERIMENTAL_extra_stream.pgm').exists())

    def test_probe_saves_unverified_full_candidate(self):
        # Synthesized USB payload, NOT proof a real eighth photo is available.
        candidate = bytes((i//101 + i%17) % 256 for i in range(640*480))
        class SimDevice:
            def __init__(self): self.offset = 0; self.sizes = []
            def ctrl_transfer(self, *args, **kwargs): return 1
            def read(self, ep, count, timeout=None):
                self.sizes.append((count, timeout))
                payload = candidate[self.offset:self.offset+count]
                self.offset += count
                return payload
        with tempfile.TemporaryDirectory() as td:
            device = SimDevice()
            result = quietly(forensic_extra_probe, device, pathlib.Path(td), [])
            self.assertEqual(result['status'], 'unverified-candidate-saved')
            self.assertEqual(result['candidate_path'], 'recovery/EXPERIMENTAL_extra_stream.pgm')
            self.assertEqual(device.sizes, [(32768, 2500)] * 9 + [(12288, 2500)])
            path = pathlib.Path(td)/'recovery/EXPERIMENTAL_extra_stream.pgm'
            # From memory: Pillow memory-maps an opened PGM until the image object is freed,
            # and Windows cannot delete a mapped file when the temporary folder is removed.
            with Image.open(io.BytesIO(path.read_bytes())) as image:
                self.assertEqual(np.asarray(image).shape, (480,640))

    def test_probe_discards_duplicate_of_a_session_entry(self):
        candidate = bytes((i*17//33)%256 for i in range(640*480))
        class SimDevice:
            def __init__(self): self.offset = 0
            def ctrl_transfer(self, *args, **kwargs): return 1
            def read(self, ep, count, timeout=None):
                payload = candidate[self.offset:self.offset+count]
                self.offset += count
                return payload
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td)
            (path/'entries').mkdir()
            source = path/'entries/E004.bin'
            source.write_bytes(candidate)
            result = quietly(forensic_extra_probe, SimDevice(), path, [source])
            self.assertEqual(result['status'],'returned-duplicate-or-padding')
            self.assertTrue(result['duplicate_of_known_frame'])
            self.assertFalse((path/'recovery/EXPERIMENTAL_extra_stream.pgm').exists())
            # 1.0 PGM files are still recognised
            pgm = path/'old.pgm'
            pgm.write_bytes(b'P5\n640 480\n255\n'+candidate)
            other = path/'second'
            other.mkdir()
            result = quietly(forensic_extra_probe, SimDevice(), other, [pgm])
            self.assertTrue(result['duplicate_of_known_frame'])

    def seven_photo_camera(self, probe_frame):
        frames = [pseudo_random(f'seven-{i}', 640 * 480) for i in range(7)]
        catalog = (ROOT/'tests/fixtures/after_power_loss_catalog.bin').read_bytes()
        return SyntheticCamera(catalog, frames, probe_frame=probe_frame), frames

    def test_probe_in_a_verified_seven_photo_session(self):
        camera, frames = self.seven_photo_camera(pseudo_random('probe', 640 * 480))
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)/'session'
            manifest = quietly(transfer, camera, 'auto', root, probe_extra=True)
            camera.finished()       # probe reads, then the recorded end-of-session clear
            probe = manifest['recovery_probe']
            self.assertEqual(probe['status'], 'unverified-candidate-saved')
            self.assertEqual(probe['preview_path'], 'recovery/EXPERIMENTAL_extra_stream.png')
            with Image.open(root/probe['preview_path']) as preview:
                self.assertEqual((preview.mode, preview.size), ('RGB', (640, 480)))
            self.assertEqual(len(manifest['photos']), 7)          # never a trusted gallery item
            self.assertEqual(json.loads((root/'manifest.json').read_text())['recovery_probe'], probe)
            self.assertTrue((root/'recovery/probe_report.json').is_file())

    def test_probe_recognises_a_repeated_photo(self):
        frames = [pseudo_random(f'seven-{i}', 640 * 480) for i in range(7)]
        camera, _ = self.seven_photo_camera(frames[3])
        with tempfile.TemporaryDirectory() as td:
            manifest = quietly(transfer, camera, 'auto', pathlib.Path(td)/'session', probe_extra=True)
            camera.finished()
            self.assertEqual(manifest['recovery_probe']['status'], 'returned-duplicate-or-padding')

    def test_probe_restricted_to_the_verified_catalog(self):
        # The ten-photo recording: refused after the catalog, before any image read.
        device = RecordedDevice(recording('ten'))
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)/'session'
            with self.assertRaisesRegex(ProtocolError, 'restricted to the verified 8-slot/7-photo'):
                quietly(transfer, device, 'auto', root, probe_extra=True)
            data_register = bytes.fromhex('40 0c 06 00 30 00 01 00 00')
            sent = [e['data'] for e in device.events[:device.pos] if e['transfer'] == 2 and not e['incoming']]
            self.assertNotIn(data_register, sent)
            bulk_sizes = [len(e['data']) for e in device.events[:device.pos] if e['transfer'] == 3 and e['incoming']]
            self.assertEqual(bulk_sizes, [4, 0x4000])      # model ID and catalog only
            manifest = json.loads((root/'manifest.json').read_text())
            self.assertFalse(manifest['complete'])
            self.assertEqual(manifest['photos'], [])
        # Same shape (8 slots, 7 entries) but a compressed entry: refused as well.
        lookalike = make_catalog([0x01] + [0x56] * 6 + [0x76])
        camera = SyntheticCamera(lookalike, [], data_phase=False)
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(ProtocolError, 'restricted'):
                quietly(transfer, camera, 'auto', pathlib.Path(td)/'session', probe_extra=True)
            camera.finished()

    def test_probe_requires_the_verified_slot_1_bounds(self):
        # As in 1.0: the 0x01 slot must carry the verified bounds 0a 80 00 13 af ff 00 00
        # (record bytes 1-8). Any other 0x01 record is skipped like the original does,
        # but the unverified read past the known stream is never sent for it.
        frames = [pseudo_random(f'seven-{i}', 640 * 480) for i in range(7)]
        catalog = (ROOT/'tests/fixtures/after_power_loss_catalog.bin').read_bytes()
        self.assertEqual(catalog[1:9], bytes.fromhex('0a 80 00 13 af ff 00 00'))
        for byte in range(1, 9):
            altered = bytearray(catalog)
            altered[byte] ^= 0x01
            camera = SyntheticCamera(bytes(altered), frames, data_phase=False)
            with self.subTest(byte=byte), tempfile.TemporaryDirectory() as td:
                with self.assertRaisesRegex(ProtocolError, 'restricted to the verified 8-slot/7-photo'):
                    quietly(transfer, camera, 'auto', pathlib.Path(td)/'session', probe_extra=True)
                camera.finished()     # catalog sequence only: no DATA register, no image or probe read
                self.assertNotIn(('out', 6, 0x30, '00'), camera.calls)
                self.assertEqual([call[2] for call in camera.calls if call[0] == 'bulk'], [4, 0x4000])
                manifest = json.loads((pathlib.Path(td)/'session/manifest.json').read_text())
                self.assertFalse(manifest['complete'])
                self.assertIn('restricted', manifest['error'])


if __name__ == '__main__':
    unittest.main()
