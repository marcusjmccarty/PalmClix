"""Release regression coverage: both recorded XP sessions, end to end. No device is accessed."""
import contextlib
import hashlib
import io
import json
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
from palmclix import ProtocolError, RecordedDevice, bundled_libusb_backend, transfer
from decode_palmclix import convert_raw, dsc_matched
import bayer_demosaic  # noqa: E402
from recordings import recording  # noqa: E402


class WorkflowTests(unittest.TestCase):
    def run_capture(self, path, wanted, skipped):
        with tempfile.TemporaryDirectory() as temporary:
            target = pathlib.Path(temporary) / 'import'
            camera = RecordedDevice(path)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                manifest = transfer(camera, 'auto', target, source='replay', usb_complete=camera.finished)
            camera.finished()
            self.assertEqual(len(manifest['photos']), wanted)
            self.assertEqual(sorted(p.name for p in target.iterdir()),
                             ['catalog.bin', 'entries', 'manifest.json', 'photos'])  # no Raw/Photos/Protocol
            self.assertEqual(len(list((target / 'entries').glob('E*.bin'))), wanted)
            self.assertEqual(len(list((target / 'photos').glob('P*_hq.png'))), wanted)
            self.assertEqual(len(list((target / 'photos').glob('P*_hs.png'))), wanted)
            self.assertTrue((target / 'photos' / 'P001_hq.png').stat().st_size > 1000)
            saved = json.loads((target / 'manifest.json').read_text())
            self.assertEqual(saved, manifest)
            self.assertTrue(saved['complete'])
            self.assertEqual(saved['source'], 'replay')
            self.assertEqual(saved['catalog_records'], wanted + skipped)
            self.assertEqual(len(saved['skipped_slots']), skipped)
            self.assertEqual(saved['entries'][0]['catalog_slot'], skipped + 1)
            for entry in saved['entries']:
                data = (target / entry['file']).read_bytes()
                self.assertEqual(len(data), 307200)
                self.assertEqual(entry['sha256'], hashlib.sha256(data).hexdigest())
            # High Quality base == the 1.0 dsc-matched conversion of the same raw frame,
            # for every photo of the recording
            for photo in saved['photos']:
                raw = (target / saved['entries'][photo['entry'] - 1]['file']).read_bytes()
                pgm = target.parent / f'{photo["id"]}.pgm'
                pgm.write_bytes(b'P5\n640 480\n255\n' + raw)
                with Image.open(target / photo['hq']) as image:
                    hq = np.asarray(image)
                self.assertTrue(np.array_equal(hq, convert_raw(pgm, 'dsc-matched')), photo['id'])
                with Image.open(target / photo['hs']) as hs:
                    self.assertEqual((hs.mode, hs.size), ('RGB', (640, 480)))
            # High Speed base == bilinear demosaic of the same vertically flipped frame,
            # then the 1.0 dsc-matched colour model (spec 1.3/2.5, written out here)
            for photo in saved['photos']:
                raw = (target / saved['entries'][photo['entry'] - 1]['file']).read_bytes()
                mosaic = np.ascontiguousarray(np.frombuffer(raw, np.uint8).reshape(480, 640)[::-1])
                with Image.open(target / photo['hs']) as image:
                    hs = np.asarray(image)
                self.assertTrue(np.array_equal(hs, dsc_matched(bayer_demosaic.to_rgb(mosaic, 'bilinear'))),
                                photo['id'])

    def test_full_ten_photo_replay_and_decode(self):
        self.run_capture(recording('ten'), 10, 0)

    def test_full_seven_photo_replay_and_decode(self):
        self.run_capture(recording('seven'), 7, 1)

    def test_nonpacked_mode_uses_system_libusb(self):
        with patch.object(sys, '_MEIPASS', None, create=True):
            self.assertIsNone(bundled_libusb_backend())

    def test_packaged_mode_rejects_missing_libusb(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(sys, '_MEIPASS', temporary, create=True):
                with self.assertRaisesRegex(ProtocolError, 'missing its bundled libusb'):
                    bundled_libusb_backend()


if __name__ == '__main__':
    unittest.main()
