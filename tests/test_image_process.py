"""Image Process (MyDSC dialog 3000) reference arithmetic, spec section 1.3."""
import contextlib
import io
import json
import pathlib
import struct
import sys
import unittest

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import decode_palmclix as d  # noqa: E402


def f32(x):
    return struct.unpack('<f', struct.pack('<f', x))[0]


class BrightnessTests(unittest.TestCase):
    def test_brightness_is_a_clamped_offset(self):
        self.assertEqual(d.brightness_lut(0), list(range(256)))
        self.assertEqual(d.brightness_lut(40)[:3], [40, 41, 42])
        self.assertEqual(d.brightness_lut(40)[215:218], [255, 255, 255])
        self.assertEqual(d.brightness_lut(-100)[:101], [0] * 101)
        self.assertEqual(d.brightness_lut(-100)[255], 155)
        for b in range(-100, 101):
            self.assertEqual(d.brightness_lut(b), [min(255, max(0, i + b)) for i in range(256)])


class ContrastTests(unittest.TestCase):
    def test_plus_100(self):
        self.assertEqual(d.contrast_gain(100), 2.0)
        lut = d.contrast_lut(100)
        self.assertEqual([lut[i] for i in (63, 64, 100, 191, 192)], [0, 0, 72, 254, 255])
        self.assertEqual(lut[:64], [0] * 64)
        self.assertEqual(lut[192:], [255] * 64)

    def test_minus_100_is_not_zero_gain(self):
        g = d.contrast_gain(-100)
        self.assertNotEqual(g, 0.0)
        self.assertAlmostEqual(g, 2.235e-8, delta=1e-11)
        self.assertEqual(g, f32(1.0 + -100 * f32(0.01)))
        self.assertEqual(f32((256.0 - 256.0 * g) / 2.0), 128.0)
        self.assertEqual(d.contrast_lut(-100), [128] * 256)

    def test_zero_is_identity_and_zero_gain_is_127(self):
        self.assertEqual(d.contrast_gain(0), 1.0)
        self.assertEqual(d.contrast_lut(0), list(range(256)))
        self.assertEqual(d.contrast_lut_for_gain(0.0), [127] * 256)
        self.assertEqual(d.contrast_lut_for_gain(1.0), list(range(256)))

    def test_gain_rounding_uses_float32(self):
        self.assertEqual(d.contrast_gain(50), 1.5)
        self.assertEqual(d.contrast_gain(-50), 0.5)
        self.assertEqual(d.contrast_gain(37), f32(1.37))
        self.assertNotEqual(d.contrast_gain(37), 1.37)
        self.assertEqual(d.contrast_gain(1), f32(1.0 + f32(0.01)))

    def test_formulas_for_every_setting(self):
        for c in range(-100, 101):
            g = f32(1.0 + c * f32(0.01))
            lut = d.contrast_lut(c)
            self.assertEqual(len(lut), 256)
            self.assertTrue(all(0 <= v <= 255 for v in lut))
            self.assertEqual(lut, sorted(lut), f'c={c} must be monotonic')
            if g > 1:
                k = int((256.0 - 256.0 / g) / 2.0)
                for i in (k - 1, k, 128, 255 - k, 256 - k):
                    if 0 <= i < 256:
                        want = 0 if i < k else 255 if i >= 256 - k else min(255, int((i - k) * g))
                        self.assertEqual(lut[i], want, f'c={c} i={i}')
            elif g < 1:
                f = f32((256.0 - 256.0 * g) / 2.0)
                self.assertEqual(lut, [min(255, int(i * g + f)) for i in range(256)], f'c={c}')

    def test_minus_50_halves_around_the_middle(self):
        self.assertEqual(d.contrast_lut(-50)[::32], [64, 80, 96, 112, 128, 144, 160, 176])

    def test_settings_are_validated(self):
        for bad in (101, -101, 1.5, '3', True):
            with self.subTest(value=bad), self.assertRaises((ValueError, TypeError)):
                d.contrast_lut(bad)
            with self.assertRaises((ValueError, TypeError)):
                d.brightness_lut(bad)


class CombinedTableTests(unittest.TestCase):
    def test_brightness_first_then_contrast(self):
        for b, c in [(0, 0), (25, 10), (40, 30), (-100, 100), (100, -100), (-1, 37), (50, -50)]:
            lb, lc = d.brightness_lut(b), d.contrast_lut(c)
            self.assertEqual(d.image_process_lut(b, c), [lc[lb[i]] for i in range(256)])
        self.assertEqual(d.image_process_lut(0, 0), list(range(256)))     # 0/0 leaves the base unchanged
        self.assertEqual(d.image_process_lut(40, 30)[::32], [14, 55, 97, 139, 180, 222, 255, 255])

    def test_adjust_applies_the_table_to_every_byte(self):
        rgb = np.arange(256 * 3, dtype=np.uint16).reshape(16, 16, 3) % 256
        rgb = rgb.astype(np.uint8)
        table = np.array(d.image_process_lut(25, 10), dtype=np.uint8)
        out = d.adjust(rgb, 25, 10)
        self.assertEqual((out.shape, out.dtype), (rgb.shape, np.uint8))
        self.assertTrue(np.array_equal(out, table[rgb]))
        self.assertTrue(np.array_equal(d.adjust(rgb, 0, 0), rgb))
        with self.assertRaises(ValueError):
            d.adjust(rgb.astype(np.float32), 0, 0)

    def test_dump_matches_the_swift_dump_luts_shape(self):
        values = (-100, -50, -1, 0, 1, 37, 50, 100)
        dump = d.lut_dump()
        self.assertEqual(sorted(dump), sorted(f'{b}:{c}' for b in values for c in values))
        self.assertEqual(dump['0:0'], list(range(256)))
        self.assertEqual(dump['37:-1'], d.image_process_lut(37, -1))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            d.main(['--dump-luts'])
        self.assertEqual(json.loads(out.getvalue()), dump)


if __name__ == '__main__':
    unittest.main()
