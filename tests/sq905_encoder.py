# sq905_encoder.py -- test-only SQ905 2:1 encoder for the PalmClix test suite.
#
# This module is the inverse of decode_panel() from libgphoto2
# camlibs/sq905/postprocess.c and follows that function's control flow:
#
#   Copyright (c) 2003 Theodore Kilgore <kilgota@auburn.edu>
#   Camera library support under libgphoto2 for cameras with chipset from
#   Service & Quality Technologies, Taiwan (SQ905).
#
#   Python encoder: Copyright (c) 2026 the PalmClix contributors.
#   Change note: decode_panel() was translated to Python in 2026 and inverted
#   into an encoder that is used only to build test data.
#
# This library is free software; you can redistribute it and/or modify it
# under the terms of the GNU Lesser General Public License as published by the
# Free Software Foundation; either version 2.1 of the License, or (at your
# option) any later version.
#
# This library is distributed in the hope that it will be useful, but WITHOUT
# ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE. See the GNU Lesser General Public License for more
# details. A copy of the license is in LICENSES/LGPL-2.1.txt and at
# https://www.gnu.org/licenses/old-licenses/lgpl-2.1.html
#
# SPDX-License-Identifier: LGPL-2.1-or-later
"""Test-only SQ905 2:1 *encoder*: a greedy inverse of libgphoto2's decode_panel().

It walks every panel in exactly the order and with exactly the predictor of the
C decode_panel() (temp_line updated in place, the same special cases for the
first and last pixels), choosing for each pixel the 4-bit delta code whose
clamped result is closest to the wanted value. Because it feeds its own
choices back into the predictor, it also knows the exact mosaic the decoder
will produce. It is deliberately a literal transliteration of the C control
flow, independent of the vectorised formulation used in sq905_decompress.py.
"""
from __future__ import annotations

import numpy as np

DELTA_TABLE = (-144, -110, -77, -53, -35, -21, -11, -3, 2, 10, 20, 34, 52, 76, 110, 144)

_values = np.clip(np.arange(256)[:, None, None] + np.array(DELTA_TABLE)[None, None, :], 0, 255)
_BEST = np.abs(_values - np.arange(256)[None, :, None]).argmin(axis=2).tolist()  # [base][target]


def _clamp(v):
    return 0 if v < 0 else 255 if v > 255 else v


def encode_panel(target, green):
    """target: list of rows (panelwidth ints each). Returns (panel bytes, decoded rows)."""
    height, pw = len(target), len(target[0])
    temp_line = [0x80] * pw
    out = [[0] * pw for _ in range(height)]
    data = bytearray()

    def pick(base, want):
        code = _BEST[base][want]
        return code, _clamp(base + DELTA_TABLE[code])

    def plain_line(row, want):        # red/blue lines and odd green lines
        for i in range(pw // 2):
            base = temp_line[2*i] if i == 0 else (temp_line[2*i] + row[2*i - 1]) // 2
            lo, row[2*i] = pick(base, want[2*i])
            temp_line[2*i] = row[2*i]
            base = (temp_line[2*i + 1] + row[2*i]) // 2
            hi, row[2*i + 1] = pick(base, want[2*i + 1])
            temp_line[2*i + 1] = row[2*i + 1]
            data.append(lo | (hi << 4))

    def even_green_line(row, want):
        for i in range(pw // 2):
            if i == 0:
                base = (temp_line[0] + temp_line[1]) // 2
            else:
                base = (temp_line[2*i + 1] + row[2*i - 1]) // 2
            lo, row[2*i] = pick(base, want[2*i])
            temp_line[2*i] = row[2*i]
            if 2*i == pw - 2:
                base = (temp_line[2*i + 1] + row[2*i]) // 2
            else:
                base = (temp_line[2*i + 2] + row[2*i]) // 2
            hi, row[2*i + 1] = pick(base, want[2*i + 1])
            temp_line[2*i + 1] = row[2*i + 1]
            data.append(lo | (hi << 4))

    if not green:
        for m in range(height):
            plain_line(out[m], target[m])
    else:
        for m in range(height // 2):
            even_green_line(out[2*m], target[2*m])
            plain_line(out[2*m + 1], target[2*m + 1])
    return bytes(data), out


def encode_still(mosaic):
    """Oriented (h, w) mosaic -> (camera stream bytes, exact mosaic the decoder returns)."""
    mosaic = np.asarray(mosaic, dtype=np.uint8)
    h, w = mosaic.shape
    pre = np.ascontiguousarray(mosaic[:, ::-1])            # undo POCK_CAM de-mirroring
    green = np.empty((h, w // 2), dtype=np.uint8)
    green[0::2] = pre[0::2, 1::2]
    green[1::2] = pre[1::2, 0::2]
    red_bytes, red_out = encode_panel(pre[0::2, 0::2].tolist(), False)
    blue_bytes, blue_out = encode_panel(pre[1::2, 1::2].tolist(), False)
    green_bytes, green_out = encode_panel(green.tolist(), True)
    green_out = np.array(green_out, dtype=np.uint8)
    decoded = np.empty((h, w), dtype=np.uint8)
    decoded[0::2, 0::2] = red_out
    decoded[1::2, 1::2] = blue_out
    decoded[0::2, 1::2] = green_out[0::2]
    decoded[1::2, 0::2] = green_out[1::2]
    stream = (red_bytes + blue_bytes + green_bytes)[::-1]   # undo sq_preprocess reversal
    return stream, np.ascontiguousarray(decoded[:, ::-1])


def smooth_mosaic(w, h, phase=0.0):
    """A smooth, photo-like oriented GBRG-site mosaic (G at (0,0), R at (0,1), B at (1,0))."""
    y, x = np.mgrid[0:h, 0:w].astype(np.float64)
    red = 128 + 70 * np.sin(x / 97 + phase) * np.cos(y / 83)
    green = 120 + 60 * np.cos(x / 71) * np.sin(y / 101 + 0.5 + phase) + 0.04 * x
    blue = 110 + 50 * np.sin((x + y) / 89 + phase)
    mosaic = np.empty((h, w), dtype=np.float64)
    mosaic[0::2, 0::2] = green[0::2, 0::2]
    mosaic[0::2, 1::2] = red[0::2, 1::2]
    mosaic[1::2, 0::2] = blue[1::2, 0::2]
    mosaic[1::2, 1::2] = green[1::2, 1::2]
    return np.clip(np.rint(mosaic), 0, 255).astype(np.uint8)
