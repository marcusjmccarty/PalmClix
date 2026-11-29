"""2.0 catalog planning: every marker class, skips, unsupported stop, caps (offline)."""
import pathlib
import sys
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import palmclix  # noqa: E402
from palmclix import (CATALOG_BYTES, MAX_TOTAL_BYTES, ProtocolError, chunk_sizes,  # noqa: E402
                      parse_catalog, plan_photos)
from synthetic_camera import make_catalog, record  # noqa: E402

# Spec 1.1: every marker the original ToyCam.dll knows.
ORIGINAL_STILLS = [0x5a, 0x7a, 0x4a, 0x6a, 0x56, 0x76, 0x43, 0x63, 0x51, 0x71, 0x41, 0x61, 0x42, 0x62]
ORIGINAL_CLIPS = [0x53, 0x73, 0x52, 0x72]
SUPPORTED_STILLS = {0x56: (640, 480, False), 0x76: (640, 480, True), 0x43: (320, 240, False),
                    0x63: (320, 240, True), 0x41: (352, 288, False), 0x61: (352, 288, True),
                    0x42: (176, 144, False), 0x62: (176, 144, True)}
SUPPORTED_CLIPS = {0x53: (320, 240), 0x52: (352, 288), 0x72: (176, 144)}
UNCONFIRMED = [0x4a, 0x6a, 0x5a, 0x7a, 0x51, 0x71, 0x73]


class SupportedMarkerTests(unittest.TestCase):
    def test_every_supported_still(self):
        for code, (w, h, compressed) in SUPPORTED_STILLS.items():
            with self.subTest(marker=hex(code)):
                plan = parse_catalog(make_catalog([code]))
                self.assertEqual(plan.records, 1)
                self.assertEqual(len(plan.entries), 1)
                entry = plan.entries[0]
                self.assertEqual(entry, {'index': 1, 'catalog_slot': 1, 'marker': f'0x{code:02x}',
                                         'kind': 'still', 'width': w, 'height': h,
                                         'compressed': compressed, 'frames': 1,
                                         'byte_count': w * h // (2 if compressed else 1)})
                self.assertEqual(plan.photo_count, 1)
                self.assertEqual(plan.skipped_slots, [])
                self.assertIsNone(plan.unsupported_stop)
                self.assertEqual(plan.warnings, [])

    def test_every_supported_clip_uses_byte_7_as_frame_count(self):
        for code, (w, h) in SUPPORTED_CLIPS.items():
            for frames in (1, 3, 17, 255):
                with self.subTest(marker=hex(code), frames=frames):
                    plan = parse_catalog(make_catalog([(code, frames)]))
                    entry = plan.entries[0]
                    self.assertEqual((entry['kind'], entry['width'], entry['height']), ('clip', w, h))
                    self.assertFalse(entry['compressed'])          # clip frames are never compressed
                    self.assertEqual(entry['frames'], frames)
                    self.assertEqual(entry['byte_count'], frames * w * h)
                    self.assertEqual(plan.photo_count, frames)

    def test_size_table_matches_the_original_and_libgphoto2(self):
        self.assertEqual(set(palmclix.STILL_FORMATS) | set(palmclix.CLIP_FORMATS) |
                         set(palmclix.UNCONFIRMED_FORMATS), set(ORIGINAL_STILLS + ORIGINAL_CLIPS))
        self.assertEqual(set(palmclix.UNCONFIRMED_FORMATS), set(UNCONFIRMED))

    def test_mixed_catalog_order_and_photo_numbering(self):
        plan = parse_catalog(make_catalog([0x01, 0x56, 0x76, 0x43, (0x53, 3), 0x63]))
        self.assertEqual(plan.records, 6)
        self.assertEqual([e['catalog_slot'] for e in plan.entries], [2, 3, 4, 5, 6])
        self.assertEqual(plan.markers, ['0x56', '0x76', '0x43', '0x53', '0x63'])
        self.assertEqual(plan.total_bytes, 307200 + 153600 + 76800 + 3 * 76800 + 38400)
        photos = plan_photos(plan.entries)
        self.assertEqual([p['id'] for p in photos], [f'P{i:03d}' for i in range(1, 8)])
        self.assertEqual([(p['entry'], p['frame'], p['kind']) for p in photos],
                         [(1, 1, 'still'), (2, 1, 'still'), (3, 1, 'still'), (4, 1, 'clip-frame'),
                          (4, 2, 'clip-frame'), (4, 3, 'clip-frame'), (5, 1, 'still')])
        self.assertEqual([p['compressed'] for p in photos], [False, True, False, False, False, False, True])
        self.assertEqual(photos[0]['hq'], 'photos/P001_hq.png')
        self.assertEqual(photos[6]['hs'], 'photos/P007_hs.png')


class SkippedMarkerTests(unittest.TestCase):
    def test_every_unknown_marker_is_skipped_without_counting(self):
        known = set(ORIGINAL_STILLS + ORIGINAL_CLIPS)
        unknown = [code for code in range(1, 256) if code not in known]
        self.assertEqual(len(unknown), 255 - 18)
        for code in unknown:
            with self.subTest(marker=hex(code)):
                catalog = make_catalog([0x56, code, 0x56])
                plan = parse_catalog(catalog)
                self.assertEqual(plan.records, 3)
                self.assertEqual([e['catalog_slot'] for e in plan.entries], [1, 3])
                self.assertEqual([e['index'] for e in plan.entries], [1, 2])
                self.assertEqual(plan.skipped_slots, [{'slot': 2, 'marker': f'0x{code:02x}',
                                                       'record_hex': catalog[16:32].hex(' ')}])
                self.assertEqual(len(plan.warnings), 1)
                self.assertIn('skipped', plan.warnings[0])

    def test_01_is_skipped_at_any_slot_with_any_bounds(self):
        seven = (ROOT / 'tests/fixtures/after_power_loss_catalog.bin').read_bytes()
        plan = parse_catalog(seven)
        self.assertEqual([s['slot'] for s in plan.skipped_slots], [1])
        self.assertEqual(plan.skipped_slots[0]['record_hex'],
                         '01 0a 80 00 13 af ff 00 00 27 25 00 1f 28 00 2a')
        for slot in (1, 2, 5, 8):
            with self.subTest(slot=slot):
                markers = [0x56] * 8
                markers[slot - 1] = 0x01
                plan = parse_catalog(make_catalog(markers))
                self.assertEqual(len(plan.entries), 7)
                self.assertEqual([s['slot'] for s in plan.skipped_slots], [slot])
                self.assertNotIn(slot, [e['catalog_slot'] for e in plan.entries])
        altered = bytearray(seven)
        altered[1] ^= 0x01          # different allocation bounds: still just skipped
        self.assertEqual(len(parse_catalog(bytes(altered)).entries), 7)
        several = parse_catalog(make_catalog([0x01, 0x01, 0x56, 0x01]))
        self.assertEqual([s['slot'] for s in several.skipped_slots], [1, 2, 4])
        self.assertEqual([e['catalog_slot'] for e in several.entries], [3])

    def test_only_skipped_slots_means_zero_entries_not_an_error(self):
        plan = parse_catalog(make_catalog([0x01]))
        self.assertEqual((plan.records, len(plan.entries), plan.photo_count, plan.total_bytes), (1, 0, 0, 0))
        empty = parse_catalog(bytes(CATALOG_BYTES))
        self.assertEqual((empty.records, len(empty.entries), empty.warnings), (0, 0, []))


class UnsupportedStopTests(unittest.TestCase):
    def test_every_unconfirmed_marker_stops_the_plan(self):
        for code in UNCONFIRMED:
            with self.subTest(marker=hex(code)):
                catalog = make_catalog([0x01, 0x56, 0x76, code, 0x56, 0x02, (0x53, 2)])
                plan = parse_catalog(catalog)
                self.assertEqual(plan.records, 7)
                self.assertEqual([e['catalog_slot'] for e in plan.entries], [2, 3])
                self.assertEqual(plan.unsupported_stop, {'slot': 4, 'marker': f'0x{code:02x}',
                                                         'remaining_records': 4})
                # Unknown markers after the stop are left on the camera, not "skipped".
                self.assertEqual([s['slot'] for s in plan.skipped_slots], [1])
                self.assertIn('4 catalog entries left on the camera', plan.warnings[-1])
                self.assertIn('2 entries before it', plan.warnings[-1])

    def test_stop_at_first_record_plans_nothing(self):
        plan = parse_catalog(make_catalog([0x5a] + [0x56] * 29))
        self.assertEqual(plan.entries, [])
        self.assertEqual(plan.unsupported_stop, {'slot': 1, 'marker': '0x5a', 'remaining_records': 30})

    def test_spec_example_remaining_records(self):
        catalog = make_catalog([0x56] * 11 + [0x5a] + [0x56] * 18)
        plan = parse_catalog(catalog)
        self.assertEqual(plan.records, 30)
        self.assertEqual(len(plan.entries), 11)
        self.assertEqual(plan.unsupported_stop, {'slot': 12, 'marker': '0x5a', 'remaining_records': 19})

    def test_unconfirmed_marker_still_needs_a_terminator(self):
        catalog = bytes([0x56] * CATALOG_BYTES)
        with self.assertRaisesRegex(ProtocolError, 'terminator'):
            parse_catalog(catalog)
        catalog = bytearray(make_catalog([0x5a]))
        catalog[16::16] = bytes([0x56]) * len(catalog[16::16])
        with self.assertRaisesRegex(ProtocolError, 'terminator'):
            parse_catalog(bytes(catalog))


class ZeroFrameAndCapTests(unittest.TestCase):
    def test_zero_frame_clip_is_an_empty_entry_with_a_warning(self):
        plan = parse_catalog(make_catalog([(0x53, 0), 0x56]))
        self.assertEqual(len(plan.entries), 2)
        clip = plan.entries[0]
        self.assertEqual((clip['kind'], clip['frames'], clip['byte_count']), ('clip', 0, 0))
        self.assertEqual(plan.photo_count, 1)
        self.assertEqual(len(plan.warnings), 1)
        self.assertIn('0 frames', plan.warnings[0])
        self.assertEqual([p['entry'] for p in plan_photos(plan.entries)], [2])

    def test_total_byte_cap(self):
        # three 255-frame 352x288 clips = 77.6 MB > 64 MiB
        with self.assertRaisesRegex(ProtocolError, 'safety limit'):
            parse_catalog(make_catalog([(0x52, 255)] * 3))
        plan = parse_catalog(make_catalog([(0x52, 255)] * 2))   # 51.7 MB is fine
        self.assertLessEqual(plan.total_bytes, MAX_TOTAL_BYTES)

    def test_entry_cap(self):
        with patch.object(palmclix, 'MAX_ENTRIES', 3):
            self.assertEqual(len(parse_catalog(make_catalog([0x42] * 3))), 3)
            with self.assertRaisesRegex(ProtocolError, 'more than 3 entries'):
                parse_catalog(make_catalog([0x42] * 4))
        # A real catalog can never exceed the default cap (1023 records + terminator).
        self.assertEqual(len(parse_catalog(make_catalog([0x42] * 1023))), 1023)

    def test_bad_lengths(self):
        for size in (0, 1, CATALOG_BYTES - 1, CATALOG_BYTES + 1):
            with self.subTest(size=size), self.assertRaises(ProtocolError):
                parse_catalog(bytes(size))

    def test_record_helper_layout(self):
        raw = record(0x53, 3)
        self.assertEqual(raw[0], 0x53)
        self.assertEqual(raw[7], 3)
        self.assertEqual(len(raw), 16)


class ChunkPlanTests(unittest.TestCase):
    def test_chunking_matches_1_0_and_libgphoto2_except_exact_multiples(self):
        self.assertEqual(chunk_sizes(307200), [32768] * 9 + [12288])
        self.assertEqual(chunk_sizes(153600), [32768] * 4 + [22528])
        self.assertEqual(chunk_sizes(76800), [32768] * 2 + [11264])
        self.assertEqual(chunk_sizes(38400), [32768, 5632])
        self.assertEqual(chunk_sizes(25344), [25344])
        self.assertEqual(chunk_sizes(1), [1])
        self.assertEqual(chunk_sizes(0), [])

    def test_exact_multiple_of_0x8000_never_sends_an_empty_read(self):
        self.assertEqual(chunk_sizes(0x8000), [0x8000])
        self.assertEqual(chunk_sizes(0x10000), [0x8000, 0x8000])
        self.assertEqual(chunk_sizes(0x8001), [0x8000, 1])
        self.assertEqual(chunk_sizes(32 * 76800), [0x8000] * 75)   # 32-frame 320x240 clip
        for size in (1, 0x7fff, 0x8000, 0x8001, 0x18000, 307200, 2457600):
            with self.subTest(size=size):
                sizes = chunk_sizes(size)
                self.assertEqual(sum(sizes), size)
                self.assertTrue(all(0 < s <= 0x8000 for s in sizes))
                self.assertTrue(all(s == 0x8000 for s in sizes[:-1]))


if __name__ == '__main__':
    unittest.main()
