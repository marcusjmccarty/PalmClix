import contextlib
import io
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
from palmclix import (CATALOG_BYTES, REFERENCE_HEADER, RecordedDevice,
                      ProtocolError, model_information, parse_catalog, transfer)
from recordings import recording  # noqa: E402


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.catalog = bytearray(CATALOG_BYTES)
        for i in range(10):
            self.catalog[i*16] = 0x56

    def test_id_is_not_photo_count(self):
        self.assertEqual(model_information(REFERENCE_HEADER)['model_id'], '09 05 01 19')
        self.assertNotIn('count', model_information(REFERENCE_HEADER))
        with self.assertRaisesRegex(ProtocolError, 'Unknown camera model'):
            model_information(bytes.fromhex('09 05 01 32'))

    def test_catalog_counts_ten(self):
        result = parse_catalog(bytes(self.catalog))
        self.assertEqual(len(result), 10)
        self.assertTrue(all(row['marker'] == '0x56' and row['byte_count'] == 307200 for row in result))
        self.assertEqual(result.photo_count, 10)

    def test_other_count_from_catalog(self):
        for count in [0, 1, 3, 12]:
            table = bytearray(CATALOG_BYTES)
            for i in range(count):
                table[i*16] = 0x56
            self.assertEqual(len(parse_catalog(bytes(table))), count)

    def test_unconfirmed_format_stops_before_its_data(self):
        self.catalog[3*16] = 0x5a  # 1156x868: known to the original, layout unconfirmed
        plan = parse_catalog(bytes(self.catalog))
        self.assertEqual([e['catalog_slot'] for e in plan], [1, 2, 3])
        self.assertEqual(plan.unsupported_stop, {'slot': 4, 'marker': '0x5a', 'remaining_records': 7})
        self.assertIn('not confirmed', plan.warnings[-1])

    def test_clip_is_now_supported(self):
        self.catalog[3*16] = 0x53  # 1.0 aborted here; the original software downloads clips
        self.catalog[3*16 + 7] = 2
        plan = parse_catalog(bytes(self.catalog))
        self.assertEqual(len(plan), 10)
        self.assertEqual((plan[3]['kind'], plan[3]['frames'], plan[3]['byte_count']), ('clip', 2, 2 * 76800))
        self.assertEqual(plan.photo_count, 11)

    def test_post_power_loss_catalog_matches_seven_photos(self):
        data = (ROOT / 'tests/fixtures/after_power_loss_catalog.bin').read_bytes()
        photos = parse_catalog(data)
        self.assertEqual(len(photos), 7)
        self.assertEqual([e['catalog_slot'] for e in photos], list(range(2, 9)))
        self.assertTrue(all(e['marker'] == '0x56' for e in photos))
        self.assertEqual(photos.skipped_slots[0]['slot'], 1)

    def test_01_is_skipped_at_any_slot_like_the_original(self):
        catalog = bytearray(CATALOG_BYTES)
        catalog[:16] = bytes.fromhex('01 0a 80 00 13 af ff 00 00 27 25 00 1f 28 00 2a')
        catalog[16] = 0x56
        self.assertEqual(len(parse_catalog(bytes(catalog))), 1)
        # 1.0 refused a 0x01 anywhere but slot 1; the original simply skips it.
        catalog[0] = 0x56
        catalog[16] = 0x01
        plan = parse_catalog(bytes(catalog))
        self.assertEqual([e['catalog_slot'] for e in plan], [1])
        self.assertEqual([s['slot'] for s in plan.skipped_slots], [2])
        # only a 0x01 slot: a normal, empty plan (not an error)
        catalog[0] = 0x01
        catalog[16] = 0x00
        self.assertEqual(len(parse_catalog(bytes(catalog))), 0)
        # other allocation bounds make no difference
        catalog[16] = 0x56
        catalog[1] ^= 0x01
        self.assertEqual(len(parse_catalog(bytes(catalog))), 1)

    def test_corrupted_table_stops(self):
        with self.assertRaises(ProtocolError):
            parse_catalog(b'\x56')
        with self.assertRaisesRegex(ProtocolError, 'terminator'):
            parse_catalog(b'\x56' * CATALOG_BYTES)

    def test_captured_catalog_matches_expected_count(self):
        with tempfile.TemporaryDirectory() as folder:
            # Original 10-photo Windows capture (or its synthetic stand-in); exact USB replay
            device = RecordedDevice(recording('ten'))
            with contextlib.redirect_stdout(io.StringIO()):
                manifest = transfer(device, 'auto', pathlib.Path(folder)/'output', source='replay')
            device.finished()
            self.assertEqual(len(manifest['photos']), 10)
            session = pathlib.Path(folder)/'output'
            self.assertEqual(len(list((session/'entries').glob('E*.bin'))), 10)
            self.assertTrue(all(p.stat().st_size == 307200 for p in (session/'entries').iterdir()))
            table = (session/'catalog.bin').read_bytes()
            self.assertEqual(table, (ROOT/'sample_allocation_catalog.bin').read_bytes())
            self.assertEqual(len(parse_catalog(table)), 10)

    def test_replay_is_strict(self):
        # A transfer that stops early leaves recorded events unmatched.
        device = RecordedDevice(recording('ten'))
        device.ctrl_transfer(0x40, 0x0c, 6, 0xf0, b'\x00')
        with self.assertRaisesRegex(ProtocolError, 'unmatched events'):
            device.finished()
        with self.assertRaisesRegex(ProtocolError, 'Control replay mismatch'):
            device.ctrl_transfer(0x40, 0x0c, 6, 0x30, b'\x00')


if __name__ == '__main__':
    unittest.main()
