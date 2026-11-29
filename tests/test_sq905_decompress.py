"""SQ905 compressed-photo decoder (port of libgphoto2 postprocess.c), offline."""
import hashlib
import pathlib
import sys
import time
import unittest

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import sq905_decompress as sq  # noqa: E402
from decode_palmclix import mosaic_from_clip_frame, mosaic_from_still  # noqa: E402
from sq905_encoder import encode_still, smooth_mosaic  # noqa: E402
from synthetic_camera import pseudo_random  # noqa: E402

SIZES = [(640, 480), (320, 240), (352, 288), (176, 144)]

# SHA-256 of the output of libgphoto2's own sq_preprocess(POCK_CAM, 2, 0) +
# sq_decompress(POCK_CAM) -- the C functions copied verbatim from
# camlibs/sq905/{sq905,postprocess}.c and compiled with clang -O2 -- for the
# deterministic inputs built by golden_input() below.
C_REFERENCE_SHA256 = {
    ((640, 480), 'random'): 'dd44ce53eacc15bf6719828ee61f66c06ae684a69b4b56250fee707e164b8281',
    ((640, 480), 'zeros'): '7818f5542a0404157573be6cffc0e0c8e68ce3c0f5d17d07ccdd9313fb700baf',
    ((640, 480), 'ff'): 'a682fa570213181c0f6fd50f7da5ef6f263c855222c8f7441f19227d925383a3',
    ((640, 480), 'ramp'): '8b68efd00838fa50af4be8b869874216d2cad51a7a418aa3a2e804fbf4850103',
    ((640, 480), 'smooth'): 'd21b8af567c18393740fbdf3f448d78f4d867852b0fc0cc0597d8677ddaefb92',
    ((320, 240), 'random'): 'b5b75f5045c80d0109504eaf8c68f9e489a4480cdd6fcede3ca4c0293b6b0017',
    ((320, 240), 'zeros'): 'e2cc2a1fa6131cf4d86faa3baf78851f35a36853e2467c257b3df9d89e85cce5',
    ((320, 240), 'ff'): 'fcb02c1247622996dd8b3edea4e8de4cd31ec3bb66b3c0ecbb2c6ae376ebe249',
    ((320, 240), 'ramp'): '96d2a6bdaaa3def40a304708f18b00eb8b3c0c7de2602aaee99dc0f6fc4bf5c6',
    ((320, 240), 'smooth'): '2ac238fd1c049e4b02750c111bef717328812b5642a5192537048807a859b8c5',
    ((352, 288), 'random'): 'acb4978030ddaf20a4352178305ee410ee6e03f102fb5dc14642010e30d4a9f0',
    ((352, 288), 'zeros'): '250b7a8c7c2aff03751861c555b536d8d63c2dd0043b099655ad91bd2bada237',
    ((352, 288), 'ff'): '56d9e5a3edea3e8de78ebf188c47f17de7c3cdd877e01ec4aeee874e760dcc0b',
    ((352, 288), 'ramp'): 'ee58f03023acf3b7eb76a9d436f8a81ec3e4f0799fcbe5c136c30bacd0136cc2',
    ((352, 288), 'smooth'): 'c52933d74a5e6ed4e0870e11c0b390c7cd8ae79be47fa8ec87b75b37e22e86d4',
    ((176, 144), 'random'): '4e9604137df87beebc75f28f0564cbf75e3b64be4c337174b829ac4157481ebf',
    ((176, 144), 'zeros'): '6f51e5e322486fb217dc1056279db1a58e8a3209a8d3cf4b3de92c7bb5a04d9e',
    ((176, 144), 'ff'): 'caf2ff7b0f92df312b407ced169a03d2e4d8c37ba598619435dad0f3a13483fa',
    ((176, 144), 'ramp'): 'b70945afe3f12a7ee3215461dae1d2ee948f257865f26133062b1ea36a9a04e0',
    ((176, 144), 'smooth'): 'bc69330e32a0d3c0d4b2501022a0a10d8c20795bc434c654c9043be07f09b38a',
}


def golden_input(w, h, name):
    n = w * h // 2
    if name == 'random':
        return pseudo_random(f'golden-{w}x{h}', n)
    if name == 'zeros':
        return bytes(n)
    if name == 'ff':
        return b'\xff' * n
    if name == 'ramp':
        return bytes(i % 256 for i in range(n))
    if name == 'smooth':
        return encode_still(smooth_mosaic(w, h))[0]
    raise KeyError(name)


class DecompressTests(unittest.TestCase):
    def test_matches_libgphoto2_c_reference(self):
        for (size, name), digest in C_REFERENCE_SHA256.items():
            with self.subTest(size=size, input=name):
                w, h = size
                mosaic = sq.decompress_still(golden_input(w, h, name), w, h)
                self.assertEqual(mosaic.shape, (h, w))
                self.assertEqual(mosaic.dtype, np.uint8)
                self.assertEqual(hashlib.sha256(mosaic.tobytes()).hexdigest(), digest)

    def test_round_trip_with_greedy_encoder(self):
        for w, h in [(640, 480), (176, 144)]:
            with self.subTest(size=(w, h)):
                target = smooth_mosaic(w, h)
                stream, predicted = encode_still(target)
                self.assertEqual(len(stream), w * h // 2)
                decoded = sq.decompress_still(stream, w, h)
                # the encoder's own simulation of the C predictor agrees exactly
                self.assertTrue(np.array_equal(decoded, predicted))
                error = np.abs(decoded.astype(int) - target.astype(int)).mean()
                self.assertLess(error, 8)
                # and decode_palmclix takes the same path for compressed stills
                self.assertTrue(np.array_equal(mosaic_from_still(stream, w, h, compressed=True), decoded))

    def test_preprocess_reversal_is_required(self):
        w, h = 320, 240
        target = smooth_mosaic(w, h, phase=1.0)
        stream, _ = encode_still(target)
        good = np.abs(sq.decompress_still(stream, w, h).astype(int) - target).mean()
        unreversed = sq.sq_decompress(stream, w, h)          # skipping sq_preprocess
        bad = np.abs(unreversed.astype(int) - target).mean()
        self.assertLess(good, 8)
        self.assertGreater(bad, 20)

    def test_uncompressed_and_clip_orientation_match_sq_preprocess(self):
        for w, h in SIZES:
            raw = pseudo_random(f'orient-{w}x{h}', w * h)
            with self.subTest(size=(w, h)):
                still = mosaic_from_still(raw, w, h, compressed=False)
                self.assertEqual(still.tobytes(), sq.sq_preprocess(raw, w, h, 1, False))
                clip = mosaic_from_clip_frame(raw, w, h)
                self.assertEqual(clip.tobytes(), sq.sq_preprocess(raw, w, h, 1, True))
                # reversal + row de-mirroring == vertical flip (the 1.0 PGM orientation)
                self.assertTrue(np.array_equal(still, np.frombuffer(raw, np.uint8).reshape(h, w)[::-1]))

    def test_default_model_is_not_demirrored(self):
        w, h = 176, 144
        data = sq.sq_preprocess(golden_input(w, h, 'random'), w, h, 2, False)
        pock = sq.sq_decompress(data, w, h, sq.SQ_MODEL_POCK_CAM)
        default = sq.sq_decompress(data, w, h, sq.SQ_MODEL_DEFAULT)
        self.assertTrue(np.array_equal(pock, default[:, ::-1]))

    def test_rejects_wrong_sizes(self):
        with self.assertRaises(ValueError):
            sq.decompress_still(bytes(100), 640, 480)
        with self.assertRaises(ValueError):
            sq.decompress_still(bytes(640 * 480 // 2 + 1), 640, 480)
        with self.assertRaises(ValueError):
            sq.sq_decompress(bytes(1000), 30, 20)          # width not a multiple of 4
        with self.assertRaises(ValueError):
            sq.decode_panel(bytes(10), 8, 3, sq.GREEN)      # odd green height
        with self.assertRaises(ValueError):
            mosaic_from_still(bytes(10), 640, 480)

    def test_640x480_decode_is_fast(self):
        data = golden_input(640, 480, 'random')
        start = time.perf_counter()
        sq.decompress_still(data, 640, 480)
        self.assertLess(time.perf_counter() - start, 2.0)


if __name__ == '__main__':
    unittest.main()
