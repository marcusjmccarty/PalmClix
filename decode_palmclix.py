#!/usr/bin/env python3
"""PalmClix SQ905 offline Bayer decoder and Image Process reference arithmetic.

'dsc-matched' is a learned approximation, NOT a bit-for-bit port of SQDLL.dll.
It was calibrated from ten matched USB raw frames and Windows DSC bitmap exports,
with leave-one-photo-out validation (see COLOR_VALIDATION.json).

The 'legacy' decoder reproduces the earlier 0.4 calibration for comparison.
All operations are offline; neither decoder interacts with the camera.

Release 2.0 adds the per-entry decoders used for download sessions (all SQ905
still and clip formats, compressed stills via sq905_decompress) and reference
implementations of the original Image Process brightness/contrast tables.
"""
import argparse
import json
import math
import struct
from pathlib import Path

import numpy as np
from PIL import Image

import bayer_demosaic
from sq905_decompress import decompress_still

DEFAULT_MATRIX = np.array([
    [1.53020974, -0.02232883, -0.03983049],
    [0.38313870,  1.77005671,  0.36287548],
    [-0.47752352, -0.42182485, 0.94828424],
    [15.10806425, 15.33150761, 12.97009732],
], dtype=np.float64)

# 10-feature quadratic RGB model (raw channels normalized to 128):
# r,g,b,r²,g²,b²,rg,rb,gb,1. Calibrated from 10 original DSC BMPs.
# Coefficients are a documented empirical fit, not the original DSC source.
DSC_MATCHED_COEFFICIENTS = np.array([
    [209.09491340, -43.65797390, -80.46794133],
    [47.65050875, 282.97481703, 128.56010420],
    [24.30034297, -8.66160650, 228.16234164],
    [-50.55282211, 0.96443395, -8.35555699],
    [11.72628396, -97.80939667, -124.32720134],
    [-37.19104166, -17.28987641, -118.97571047],
    [-58.65060882, 24.74919185, 62.23517454],
    [56.76371475, -2.00142655, -4.66443317],
    [0.59471555, 37.81088564, 117.10363157],
    [2.97209076, 7.27202760, 5.60694143],
], dtype=np.float32)

# Demosaic used for each Image Process quality mode (spec 1.3): High Quality is
# the 1.0 dsc-matched VNG pipeline, High Speed is bilinear with the same colour.
# bayer_demosaic gives exactly OpenCV's COLOR_BayerGB2RGB_VNG and COLOR_BayerGB2RGB.
QUALITY_DEMOSAIC = {'hq': 'vng', 'hs': 'bilinear'}


def decode_mosaic(path, *, profile='dsc-matched'):
    gray = np.asarray(Image.open(path).convert('L'), dtype=np.uint8)
    if gray.shape != (480, 640):
        raise ValueError(f'{path}: expected 640x480, found {gray.shape[::-1]}')
    oriented = np.ascontiguousarray(gray[::-1, :])
    if profile == 'dsc-matched':
        # VNG demosaicing scored marginally better against the independent DSC
        # reference exports than bilinear demosaicing.
        return bayer_demosaic.to_rgb(oriented, 'vng')
    if profile == 'legacy':
        return bayer_demosaic.to_rgb(oriented, 'bilinear')
    raise ValueError(f'Unsupported color profile {profile!r}')


def fit_matrix(decoded, reference):
    """Legacy 4x3 affine calibration API retained for compatibility."""
    target = np.asarray(Image.open(reference).convert('RGB'), dtype=np.uint8)
    if target.shape != decoded.shape:
        raise ValueError('Calibration BMP must be 640x480 RGB')
    valid = ((target.min(axis=2) > 8) & (target.max(axis=2) < 248)
             & (decoded.min(axis=2) > 5) & (decoded.max(axis=2) < 250))
    rgb = decoded[valid].astype(np.float64)
    ref = target[valid].astype(np.float64)
    if len(rgb) < 1000:
        raise ValueError('Insufficient unsaturated pixels for fitting')
    return np.linalg.lstsq(np.column_stack((rgb[::5], np.ones(len(rgb[::5])))), ref[::5], rcond=None)[0]


def calibrate(image, matrix=DEFAULT_MATRIX):
    rgb = image.astype(np.float32) @ matrix[:3, :].astype(np.float32) + matrix[3, :].astype(np.float32)
    return np.clip(rgb, 0, 255).astype('uint8')


def dsc_matched(image):
    """Apply the learned non-linear DSC-style color curve without large intermediates."""
    # Work in float32, with only a few 640x480 temporary arrays (<35 MB).
    rgb = image.astype(np.float32) / 128.0
    r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    features = (r, g, b, r*r, g*g, b*b, r*g, r*b, g*b)
    result = np.empty_like(rgb)
    for channel in range(3):
        v = np.full(r.shape, DSC_MATCHED_COEFFICIENTS[9, channel], dtype=np.float32)
        for k, feature in enumerate(features):
            v += DSC_MATCHED_COEFFICIENTS[k, channel] * feature
        result[:, :, channel] = np.clip(v, 0, 255)
    return result.astype(np.uint8)


def convert_raw(path, profile='dsc-matched'):
    raw = decode_mosaic(path, profile=profile)
    if profile == 'dsc-matched':
        return dsc_matched(raw)
    return calibrate(raw, DEFAULT_MATRIX)


# ---------------------------------------------------------------------------
# 2.0 session decoding: camera entry bytes -> oriented mosaic -> RGB "bases".
# The oriented mosaic is the same layout 1.0 fed to COLOR_BayerGB2RGB(_VNG).


def mosaic_from_still(data, width, height, compressed=False):
    """Bytes of one still exactly as streamed by the camera -> (height, width) mosaic.

    Uncompressed: libgphoto2's sq_preprocess reverses the buffer and then
    de-mirrors every row for the PockCam model, which amounts to a vertical
    flip -- the orientation 1.0 used for its PGM files. Compressed (2:1):
    libgphoto2's reversal + sq_decompress + de-mirroring (sq905_decompress).
    """
    data = bytes(data)
    if compressed:
        return decompress_still(data, width, height)
    if len(data) != width * height:
        raise ValueError(f'{width}x{height} photo must be {width * height} bytes, got {len(data)}')
    return np.ascontiguousarray(np.frombuffer(data, dtype=np.uint8).reshape(height, width)[::-1, :])


def mosaic_from_clip_frame(data, width, height):
    """One uncompressed clip frame -> mosaic. Clip data is already right side up
    (libgphoto2 does not reverse it) but is still de-mirrored for the PockCam."""
    data = bytes(data)
    if len(data) != width * height:
        raise ValueError(f'{width}x{height} clip frame must be {width * height} bytes, got {len(data)}')
    return np.ascontiguousarray(np.frombuffer(data, dtype=np.uint8).reshape(height, width)[:, ::-1])


def entry_mosaics(data, *, kind, width, height, compressed=False, frames=1):
    """All mosaics of one catalog entry ('still' -> 1, 'clip' -> one per frame)."""
    if kind == 'still':
        return [mosaic_from_still(data, width, height, compressed)]
    if kind == 'clip':
        size = width * height
        if len(data) != frames * size:
            raise ValueError(f'Clip of {frames} {width}x{height} frames must be '
                             f'{frames * size} bytes, got {len(data)}')
        return [mosaic_from_clip_frame(data[i * size:(i + 1) * size], width, height)
                for i in range(frames)]
    raise ValueError(f'Unknown entry kind {kind!r}')


def demosaic(mosaic, quality='hq'):
    """'hq' = VNG (High Quality Mode), 'hs' = bilinear (High Speed Mode)."""
    if quality not in QUALITY_DEMOSAIC:
        raise ValueError(f'Unknown quality {quality!r}; expected hq or hs')
    return bayer_demosaic.to_rgb(np.ascontiguousarray(mosaic, dtype=np.uint8), QUALITY_DEMOSAIC[quality])


def render_base(mosaic, quality='hq'):
    """Default-settings photo ("base"): demosaic, then the 1.0 dsc-matched colour."""
    return dsc_matched(demosaic(mosaic, quality))


def render_bases(mosaic):
    """(High Quality base, High Speed base) for one mosaic."""
    return render_base(mosaic, 'hq'), render_base(mosaic, 'hs')


# ---------------------------------------------------------------------------
# Image Process (MyDSC dialog 3000) reference arithmetic, spec section 1.3.
# The Swift app implements the same tables; these are the cross-check.

SETTING_RANGE = range(-100, 101)
LUT_CHECK_VALUES = (-100, -50, -1, 0, 1, 37, 50, 100)


def _float32(value):
    """Round a double to the nearest IEEE single, as SQDLL.dll stores g and f."""
    return struct.unpack('<f', struct.pack('<f', value))[0]


_CONTRAST_STEP = _float32(0.01)


def _setting(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise TypeError(f'{name} must be an integer, got {value!r}')
    value = int(value)
    if value not in SETTING_RANGE:
        raise ValueError(f'{name} must be in -100...100, got {value}')
    return value


def brightness_lut(b):
    """LUT_b[i] = clamp(i + b, 0, 255)."""
    b = _setting(b, 'brightness')
    return [min(255, max(0, i + b)) for i in range(256)]


def contrast_gain(c):
    """g = float32(1.0 + c * float32(0.01)), computed in double then rounded."""
    return _float32(1.0 + _setting(c, 'contrast') * _CONTRAST_STEP)


def contrast_lut_for_gain(g):
    """The contrast table for a float32 gain g (all arithmetic in double)."""
    if g == 1.0:
        return list(range(256))
    if g == 0.0:
        return [127] * 256
    if g > 1.0:
        k = math.trunc((256.0 - 256.0 / g) / 2.0)
        return [0 if i < k else 255 if i >= 256 - k else min(255, math.trunc((i - k) * g))
                for i in range(256)]
    if g > 0.0:
        f = _float32((256.0 - 256.0 * g) / 2.0)
        return [min(255, math.trunc(i * g + f)) for i in range(256)]
    raise ValueError(f'Contrast gain must not be negative, got {g}')


def contrast_lut(c):
    """Contrast table of the original Image Process dialog (c in -100...100)."""
    return contrast_lut_for_gain(contrast_gain(c))


def image_process_lut(b, c):
    """Final per-byte table T[i] = LUT_c[LUT_b[i]] (brightness first, then contrast)."""
    lb = brightness_lut(b)
    lc = contrast_lut(c)
    return [lc[v] for v in lb]


def adjust(rgb, b, c):
    """Apply the Image Process table to every byte of an 8-bit (RGB) image."""
    image = np.asarray(rgb)
    if image.dtype != np.uint8:
        raise ValueError(f'adjust() needs 8-bit image data, got {image.dtype}')
    return np.asarray(image_process_lut(b, c), dtype=np.uint8)[image]


def lut_dump(values=LUT_CHECK_VALUES):
    """{"b:c": [256 ints of T]} -- the same shape as the Swift app's --dump-luts."""
    return {f'{b}:{c}': image_process_lut(b, c) for b in values for c in values}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('raw_folder', type=Path, nargs='?')
    parser.add_argument('--output', type=Path, default=Path('palmclix_photos'))
    parser.add_argument('--profile', choices=['dsc-matched','legacy'], default='dsc-matched')
    parser.add_argument('--reference', type=Path,
                        help='Legacy mode only: fit an affine matrix to a DSC export of photo 1')
    parser.add_argument('--dump-luts', action='store_true',
                        help='Print the reference Image Process tables as JSON and exit')
    args = parser.parse_args(argv)
    if args.dump_luts:
        print(json.dumps(lut_dump()))
        return
    if args.raw_folder is None:
        parser.error('raw_folder is required (or use --dump-luts)')
    sources = sorted(args.raw_folder.glob('PalmClix_*.pgm'))
    if not sources:
        parser.error('No PalmClix_*.pgm files found')
    args.output.mkdir(parents=True, exist_ok=True)
    matrix = DEFAULT_MATRIX
    if args.reference:
        if args.profile != 'legacy':
            parser.error('--reference is supported with --profile legacy only')
        matrix = fit_matrix(decode_mosaic(args.raw_folder/'PalmClix_01.pgm', profile='legacy'), args.reference)
    if args.profile == 'legacy':
        np.savetxt(args.output/'calibration_matrix.txt', matrix, fmt='%.9f')
    for source in sources:
        rgb = (calibrate(decode_mosaic(source, profile='legacy'), matrix) if args.reference
               else convert_raw(source, profile=args.profile))
        destination = args.output/f'{source.stem}_color.png'
        Image.fromarray(rgb,'RGB').save(destination)
        print(f'Wrote {destination}')


if __name__ == '__main__':
    main()
