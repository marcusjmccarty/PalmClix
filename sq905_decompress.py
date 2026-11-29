# sq905_decompress.py -- SQ905 compressed-photo decoder for PalmClix.
#
# This module is a Python port of decode_panel() and sq_decompress() from
# libgphoto2 camlibs/sq905/postprocess.c and of sq_preprocess() from
# libgphoto2 camlibs/sq905/sq905.c:
#
#   Copyright (c) 2003 Theodore Kilgore <kilgota@auburn.edu>
#   Camera library support under libgphoto2 for cameras with chipset from
#   Service & Quality Technologies, Taiwan (SQ905).
#
#   Python port: Copyright (c) 2026 the PalmClix contributors.
#   Change note: the C functions above were translated to Python in 2026.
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
"""Exact port of libgphoto2's SQ905 2:1 photo decompression.

The camera stores a compressed still as three planar, delta-coded panels.
libgphoto2 first reverses the whole buffer (``sq_preprocess``), then decodes
the red, blue and green panels (``decode_panel``), interleaves them into a
Bayer mosaic and, for the PockCam/Magpix models, reverses every row
(``sq_decompress``). This module reproduces those steps bit for bit; it was
checked byte-for-byte against the original C functions compiled with clang.

The arithmetic of ``decode_panel`` is sequential (every pixel depends on its
left neighbour and on the pixel above it), so the inner loop is written as a
tight list comprehension over a precomputed table instead of being vectorised.
"""
from __future__ import annotations

from operator import add

import numpy as np

__all__ = [
    'DELTA_TABLE', 'RED', 'GREEN', 'BLUE',
    'SQ_MODEL_POCK_CAM', 'SQ_MODEL_PRECISION', 'SQ_MODEL_MAGPIX', 'SQ_MODEL_DEFAULT',
    'decode_panel', 'sq_decompress', 'sq_preprocess', 'decompress_still',
]

# libgphoto2 sq905.h: typedef enum { SQ_MODEL_POCK_CAM, SQ_MODEL_PRECISION,
# SQ_MODEL_MAGPIX, SQ_MODEL_DEFAULT } SQModel. PalmClix (model ID 09 05 01 19)
# is SQ_MODEL_POCK_CAM.
SQ_MODEL_POCK_CAM, SQ_MODEL_PRECISION, SQ_MODEL_MAGPIX, SQ_MODEL_DEFAULT = range(4)

# postprocess.c colour plane identifiers.
RED, GREEN, BLUE = 0, 1, 2

# postprocess.c decode_panel(): int delta_table[].
DELTA_TABLE = (-144, -110, -77, -53, -35, -21, -11, -3,
               2, 10, 20, 34, 52, 76, 110, 144)

# Every pixel is MAX(MIN((a + b) / 2 + delta, 0xff), 0) with a, b in 0..255 (the
# "left pixel" special case is a + delta, which equals (a + a) / 2 + delta).
# Precompute it for each 4-bit code and each sum a + b in 0..510.
_SPAN = 511


def _build_step_table() -> list[int]:
    table = []
    for delta in DELTA_TABLE:
        for total in range(_SPAN):
            value = total // 2 + delta          # C integer division, total >= 0
            table.append(0 if value < 0 else 255 if value > 255 else value)
    return table


_STEP = _build_step_table()


def _code_offsets(panel: bytes, count: int) -> list[int]:
    """Per output pixel: 4-bit code * _SPAN, low nibble first (left pixel)."""
    codes = np.frombuffer(panel, dtype=np.uint8, count=count).astype(np.intp)
    offsets = np.empty(count * 2, dtype=np.intp)
    offsets[0::2] = (codes & 0x0F) * _SPAN     # delta_left  = panel[k] & 0x0f
    offsets[1::2] = (codes >> 4) * _SPAN       # delta_right = (panel[k] >> 4) & 0xff
    return offsets.tolist()


def decode_panel(panel: bytes, panelwidth: int, height: int, color: int) -> bytes:
    """Port of postprocess.c decode_panel(); returns panelwidth*height bytes.

    The C function keeps ``temp_line`` (the previously decoded line, initially
    0x80) and walks each output line left to right:

    * red/blue panels and the odd lines of the green panel: the first pixel is
      ``temp_line[0] + delta``; every other pixel ``j`` is
      ``(temp_line[j] + pixel[j-1]) / 2 + delta``;
    * even lines of the green panel: the first pixel is
      ``(temp_line[0] + temp_line[1]) / 2 + delta``; every other pixel ``j`` is
      ``(temp_line[j+1] + pixel[j-1]) / 2 + delta``, except the last, which
      uses ``temp_line[j]``.

    All of these have the form ``x[j] = STEP[code[j]][up[j] + x[j-1]]`` once
    ``up`` is the appropriately shifted previous line and ``x[-1]`` is seeded
    with ``temp_line[0]``, which is what the loops below compute.
    """
    if panelwidth <= 0 or panelwidth % 2 or height <= 0:
        raise ValueError(f'Invalid SQ905 panel size {panelwidth}x{height}')
    if color == GREEN and height % 2:
        raise ValueError(f'SQ905 green panel height must be even, got {height}')
    needed = panelwidth // 2 * height
    if len(panel) < needed:
        raise ValueError(f'SQ905 panel needs {needed} bytes, got {len(panel)}')
    offsets = _code_offsets(panel, needed)
    step = _STEP
    width = panelwidth
    line = [0x80] * width                       # temp_line[i] = 0x80
    pixels: list[int] = []
    extend = pixels.extend
    position = 0
    if color != GREEN:
        for _ in range(height):
            prev = line[0]
            line = [prev := step[s + prev]
                    for s in map(add, offsets[position:position + width], line)]
            position += width
            extend(line)
    else:
        for _ in range(height // 2):
            # even line: above-values come from temp_line[j + 1] (last: temp_line[j])
            above = line[1:]
            above.append(line[-1])
            prev = line[0]
            line = [prev := step[s + prev]
                    for s in map(add, offsets[position:position + width], above)]
            position += width
            extend(line)
            # odd line: same form as the red/blue panels
            prev = line[0]
            line = [prev := step[s + prev]
                    for s in map(add, offsets[position:position + width], line)]
            position += width
            extend(line)
    return bytes(pixels)


def sq_decompress(data: bytes, w: int, h: int, model: int = SQ_MODEL_POCK_CAM) -> np.ndarray:
    """Port of postprocess.c sq_decompress(); returns the (h, w) uint8 Bayer mosaic.

    ``data`` must already have been through :func:`sq_preprocess` (byte
    reversal), exactly as in libgphoto2's get_file_func().
    """
    if w <= 0 or h <= 0 or w % 4 or h % 2:
        raise ValueError(f'Unsupported SQ905 compressed photo size {w}x{h}')
    needed = w * h // 2
    if len(data) < needed:
        raise ValueError(f'Compressed {w}x{h} photo needs {needed} bytes, got {len(data)}')
    # red = data; blue = data + w*h/8; green = data + w*h/4;
    red = decode_panel(data[:w * h // 8], w // 2, h // 2, RED)
    blue = decode_panel(data[w * h // 8:w * h // 4], w // 2, h // 2, BLUE)
    green = decode_panel(data[w * h // 4:needed], w // 2, h, GREEN)
    output = np.empty((h, w), dtype=np.uint8)
    green_lines = np.frombuffer(green, dtype=np.uint8).reshape(h, w // 2)
    # Reds in even rows, even columns; blues in odd rows, odd columns
    output[0::2, 0::2] = np.frombuffer(red, dtype=np.uint8).reshape(h // 2, w // 2)
    output[1::2, 1::2] = np.frombuffer(blue, dtype=np.uint8).reshape(h // 2, w // 2)
    # greens: even rows, odd columns; then odd rows, even columns
    output[0::2, 1::2] = green_lines[0::2]
    output[1::2, 0::2] = green_lines[1::2]
    if model in (SQ_MODEL_MAGPIX, SQ_MODEL_POCK_CAM):
        output = output[:, ::-1]                # de-mirroring: reverse every row
    return np.ascontiguousarray(output)


def sq_preprocess(data: bytes, w: int, h: int, comp_ratio: int, is_in_clip: bool,
                  model: int = SQ_MODEL_POCK_CAM) -> bytes:
    """Port of sq905.c sq_preprocess(); returns a new buffer instead of working in place."""
    if comp_ratio not in (1, 2):
        raise ValueError(f'Unsupported SQ905 compression ratio {comp_ratio}')
    size = w * h // comp_ratio
    if len(data) < size:
        raise ValueError(f'{w}x{h} SQ905 data needs {size} bytes, got {len(data)}')
    buffer = bytearray(data)
    if not is_in_clip:
        # Turning the picture right-side up (clip frames already are).
        buffer[:size] = buffer[size - 1::-1] if size else b''
    if model == SQ_MODEL_POCK_CAM and comp_ratio == 1:
        # POCK_CAM de-mirroring; compressed photos are de-mirrored after
        # decompression instead (see sq_decompress).
        rows = np.frombuffer(bytes(buffer[:w * h]), dtype=np.uint8).reshape(h, w)
        buffer[:w * h] = rows[:, ::-1].tobytes()
    return bytes(buffer)


def decompress_still(stream: bytes, w: int, h: int, model: int = SQ_MODEL_POCK_CAM) -> np.ndarray:
    """Camera bytes of one compressed still -> (h, w) Bayer mosaic, as libgphoto2 does it.

    Equivalent to ``sq_preprocess(model, 2, 0, data, w, h)`` followed by
    ``sq_decompress(model, output, data, w, h)``.
    """
    expected = w * h // 2
    if len(stream) != expected:
        raise ValueError(f'Compressed {w}x{h} photo must be {expected} bytes, got {len(stream)}')
    return sq_decompress(sq_preprocess(stream, w, h, 2, False, model), w, h, model)
