"""bayer_demosaic reproduces OpenCV's Bayer conversions byte for byte.

PalmClix 2.0.0 demosaiced with cv2.cvtColor; 2.0.1 uses bayer_demosaic instead, so
the apps no longer bundle OpenCV. RECORDED holds SHA-256 digests (first 32 hex digits)
of cv2.cvtColor's output in opencv-python 5.0.0.93 (arm64 macOS, NEON) for the
deterministic mosaics below: COLOR_Bayer<layout>2BGR_VNG and COLOR_Bayer<layout>2BGR.
PalmClix's own calls are layout GR (cv2.COLOR_BayerGB2RGB_VNG is COLOR_BayerGR2BGR_VNG).
Where OpenCV is installed, the last test also compares directly.
"""
import hashlib
import importlib.util
import pathlib
import subprocess
import sys
import unittest

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bayer_demosaic as bd  # noqa: E402


def mosaic(kind, width, height):
    """Deterministic test mosaics (a SHA-256 counter stream, no NumPy RNG)."""
    count = width * height
    stream = np.frombuffer(b''.join(hashlib.sha256(f'palmclix-bayer:{kind}:{width}x{height}:{i}'.encode()).digest()
                                    for i in range((count + 31) // 32))[:count], np.uint8).reshape(height, width)
    y, x = np.indices((height, width))
    if kind == 'noise':
        return stream.copy()
    if kind == 'edges':        # hard vertical, horizontal and diagonal edges plus thin stripes
        image = np.where(x < width // 3, 40, 210) ^ np.where(y < height // 2, 0, 90)
        image = np.where((x + y) % 23 < 4, 255 - image, image)
        image = np.where(x % 7 == 3, 0, image)
        return (image ^ (stream & 7)).astype(np.uint8)
    if kind == 'extremes':     # mostly 0 and 255: clipping in both directions
        return np.where(stream < 128, 0, 255).astype(np.uint8) ^ np.where(stream % 9 == 0, stream, 0).astype(np.uint8)
    if kind == 'smooth':       # slow ramps: many equal gradients and ties
        return ((x * 3 + y * 2) // 5 % 256).astype(np.uint8)
    raise ValueError(kind)


RECORDED = {
    ('noise', 640, 480, 'GR', 'vng'): 'dc004a6280807376b2ecd0f90dbd20fa',
    ('noise', 640, 480, 'GR', 'bilinear'): '122c0149898bfdc19f617385ed2dfd99',
    ('noise', 352, 288, 'GR', 'vng'): '0b7badf1428ddf6cd53efdcb94da07d1',
    ('noise', 352, 288, 'GR', 'bilinear'): 'fd66e8d67d8108a293f113fbfc340ed7',
    ('noise', 320, 240, 'GR', 'vng'): '29197e84caec3153cf08626243764176',
    ('noise', 320, 240, 'GR', 'bilinear'): '01aa00b8a823760b8078b1391983f9b8',
    ('noise', 176, 144, 'GR', 'vng'): '89443415954331616a9c7a6613409832',
    ('noise', 176, 144, 'GR', 'bilinear'): '80b537c16e0b2a92c02f1bf305d6fddd',
    ('noise', 160, 120, 'GR', 'vng'): '9349ecedf840760b9c6bab28d8584767',
    ('noise', 160, 120, 'GR', 'bilinear'): '5c35d800591439a4d1b32551bb166ed5',
    ('noise', 101, 37, 'GR', 'vng'): 'cc6c65500547d04d22ca56102d9085c4',
    ('noise', 101, 37, 'GR', 'bilinear'): 'ff37750fad0fd70562db4dccebc3725a',
    ('noise', 33, 17, 'GR', 'vng'): '40c2a42c2599418964716197887738d9',
    ('noise', 33, 17, 'GR', 'bilinear'): 'ace438038c9ac0d7c7119a2c333bf740',
    ('noise', 17, 64, 'GR', 'vng'): '72ca1af35de8cc773a3b10ef633b8939',
    ('noise', 17, 64, 'GR', 'bilinear'): '4895e52ec5fc4929b26ef526ebcc414c',
    ('noise', 13, 11, 'GR', 'vng'): 'ae18903cfa6ff8d1f9b67877d78d2857',
    ('noise', 13, 11, 'GR', 'bilinear'): '64622d5b355aa120258f9a629b0ae23f',
    ('noise', 9, 8, 'GR', 'vng'): 'caf41d2e005f96878f1c073efb0b259f',
    ('noise', 9, 8, 'GR', 'bilinear'): 'b9cbc1f791c9cfd7e7d4725ce72c1cdc',
    ('noise', 8, 8, 'GR', 'vng'): '6e3422964671d9ae5cb61b2585f50bb0',
    ('noise', 8, 8, 'GR', 'bilinear'): '6319ad6101acc56a4c1d64f5f075d0bd',
    ('noise', 7, 5, 'GR', 'vng'): '9e846323d9ff4e93811b5b1d4d26feb0',
    ('noise', 7, 5, 'GR', 'bilinear'): '9e846323d9ff4e93811b5b1d4d26feb0',
    ('noise', 3, 3, 'GR', 'vng'): 'bf433ccbc8386d5de2ebd557620b43e6',
    ('noise', 3, 3, 'GR', 'bilinear'): 'bf433ccbc8386d5de2ebd557620b43e6',
    ('edges', 640, 480, 'GR', 'vng'): '5dc95952cb547015fe11748a81f956c9',
    ('edges', 640, 480, 'GR', 'bilinear'): '9542d289e6f77e4cee8df34d96cc6ab4',
    ('edges', 176, 144, 'GR', 'vng'): 'c63533086141be62d488f0547206cdc3',
    ('edges', 176, 144, 'GR', 'bilinear'): 'e77900a754c56120413728f9aba74ece',
    ('edges', 13, 11, 'GR', 'vng'): '8eaf20f2083b4fd0efa36088355bc7af',
    ('edges', 13, 11, 'GR', 'bilinear'): '6f14781d42c36f8479879b72db6668f6',
    ('extremes', 640, 480, 'GR', 'vng'): 'bd9f16c61c50af5e3658ef9d0b624243',
    ('extremes', 640, 480, 'GR', 'bilinear'): '333b404d8aaeb88266fd53481b390294',
    ('extremes', 176, 144, 'GR', 'vng'): '5b7af6a6736541a1e3c4672440d7f175',
    ('extremes', 176, 144, 'GR', 'bilinear'): 'f94fd9c96cb8ca213945043c9e29c622',
    ('extremes', 13, 11, 'GR', 'vng'): '8c07f903ac911cb653d569eb163fd35c',
    ('extremes', 13, 11, 'GR', 'bilinear'): 'ac3ef1f41bece572e7484cc32a65966d',
    ('smooth', 640, 480, 'GR', 'vng'): '71652a4acc45fdcf58d799a92db1fdd2',
    ('smooth', 640, 480, 'GR', 'bilinear'): 'cd63e6bd1954b8ebf5aba5982115277c',
    ('smooth', 176, 144, 'GR', 'vng'): '247870ffd8fd30b1d01336d64b842cb7',
    ('smooth', 176, 144, 'GR', 'bilinear'): 'f62f0d96b2a474df77ef962761de7099',
    ('smooth', 13, 11, 'GR', 'vng'): '7da341e996d925ac6a4d44faf920bdb8',
    ('smooth', 13, 11, 'GR', 'bilinear'): 'cdcdc2c9d181145b6e3ce38868d4120d',
    ('noise', 320, 240, 'BG', 'vng'): '78d7f5ef66c6360612b03dab5cceabc4',
    ('noise', 320, 240, 'BG', 'bilinear'): '465b851bbed4e25a11a3dacddf834eb9',
    ('noise', 21, 10, 'BG', 'vng'): '602942bae2222c4115fca9b5f8f900c6',
    ('noise', 21, 10, 'BG', 'bilinear'): 'b65c8ca618956b4327f8d6fe490ee2c4',
    ('noise', 320, 240, 'GB', 'vng'): '66837a7294eb7201934df095c33c00c0',
    ('noise', 320, 240, 'GB', 'bilinear'): '41038e6891a5b4c94facb130992c8f80',
    ('noise', 21, 10, 'GB', 'vng'): '6f031efc748e3fd737eb00f9ba0895ec',
    ('noise', 21, 10, 'GB', 'bilinear'): 'eb90f8a05909ed2802b15ad2878cf3be',
    ('noise', 320, 240, 'RG', 'vng'): 'dbf57138449e3d588052a090bafb4e7e',
    ('noise', 320, 240, 'RG', 'bilinear'): 'fc0c932b8d07151d5375f2ee8cfd4747',
    ('noise', 21, 10, 'RG', 'vng'): '0defe5450be45023295bee3c58f303c0',
    ('noise', 21, 10, 'RG', 'bilinear'): 'd1ac1fa4666000ebce98f812c566f9dc',
}


def digest(image):
    return hashlib.sha256(image.tobytes()).hexdigest()[:32]


class RecordedOpenCVTests(unittest.TestCase):
    def test_matches_recorded_opencv_output(self):
        for (kind, width, height, layout, method), expected in RECORDED.items():
            with self.subTest(kind=kind, size=f'{width}x{height}', layout=layout, method=method):
                image = (bd.vng if method == 'vng' else bd.bilinear)(mosaic(kind, width, height), layout)
                self.assertEqual((image.shape, image.dtype), ((height, width, 3), np.uint8))
                self.assertEqual(digest(image), expected)

    def test_palmclix_conversions(self):
        frame = mosaic('noise', 640, 480)
        self.assertTrue(np.array_equal(bd.to_rgb(frame, 'vng'), bd.vng(frame, 'GR')))
        self.assertTrue(np.array_equal(bd.to_rgb(frame, 'bilinear'), bd.bilinear(frame, 'GR')))
        self.assertEqual(digest(bd.to_rgb(frame, 'vng')), RECORDED[('noise', 640, 480, 'GR', 'vng')])
        with self.assertRaises(ValueError):
            bd.to_rgb(frame, 'edge-aware')

    def test_rejects_what_it_cannot_demosaic(self):
        for bad in (np.zeros((480, 640), np.uint16), np.zeros((480, 640, 3), np.uint8), np.zeros((2, 640), np.uint8)):
            with self.assertRaises(ValueError):
                bd.vng(bad)

    def test_the_apps_do_not_need_opencv(self):
        requirements = (ROOT / 'requirements.txt').read_text(encoding='utf-8').lower()
        self.assertNotIn('opencv', requirements)
        blocked = ("import sys; sys.modules['cv2'] = None; sys.path.insert(0, sys.argv[1]); "
                   "import decode_palmclix, palmclix; print('ok')")
        result = subprocess.run([sys.executable, '-B', '-c', blocked, str(ROOT)], capture_output=True, text=True,
                                timeout=120)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, 'ok'), result.stderr)


@unittest.skipUnless(importlib.util.find_spec('cv2'), 'OpenCV is not installed (CI uses RECORDED)')
class InstalledOpenCVTests(unittest.TestCase):
    def test_against_installed_opencv(self):
        import cv2
        codes = {('vng', 'GR'): cv2.COLOR_BayerGB2RGB_VNG, ('bilinear', 'GR'): cv2.COLOR_BayerGB2RGB,
                 ('vng', 'BG'): cv2.COLOR_BayerBG2BGR_VNG, ('bilinear', 'RG'): cv2.COLOR_BayerRG2BGR}
        for width, height in ((640, 480), (176, 144), (29, 9), (8, 8), (5, 4)):
            for (method, layout), code in codes.items():
                frame = mosaic('noise', width, height)
                with self.subTest(size=f'{width}x{height}', method=method, layout=layout):
                    expected = cv2.cvtColor(frame, code)
                    self.assertTrue(np.array_equal((bd.vng if method == 'vng' else bd.bilinear)(frame, layout),
                                                   expected))


if __name__ == '__main__':
    unittest.main()
