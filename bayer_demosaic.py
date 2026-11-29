#!/usr/bin/env python3
"""Bayer demosaicing that reproduces OpenCV's 8-bit results exactly, in NumPy.

PalmClix 2.0.0 turned the camera's raw mosaic into colour with OpenCV:
cv2.cvtColor(mosaic, COLOR_BayerGB2RGB_VNG) for High Quality and
cv2.cvtColor(mosaic, COLOR_BayerGB2RGB) for High Speed. This module computes
the same images, byte for byte, with NumPy alone, so the apps no longer bundle
OpenCV (whose macOS wheel carries a GPL build of FFmpeg).

The arithmetic follows OpenCV's modules/imgproc/src/demosaicing.cpp
(Bayer2RGB_ and Bayer2RGB_VNG_8u, OpenCV 4.x), translated to vectorised NumPy
by the PalmClix contributors in 2026. tests/test_bayer_demosaic.py checks the
results against output recorded from OpenCV 5.0 (opencv-python 5.0.0.93).

Notices of the original code (full text in LICENSES/OpenCV-demosaicing.txt):
    Copyright (C) 2000-2008, Intel Corporation, all rights reserved.
    Copyright (C) 2009-2010, Willow Garage Inc., all rights reserved.
    Copyright (C) 2014, Itseez Inc., all rights reserved.
    Original code for Bayer->BGR/RGB conversion is provided by Dirk Schaefer
    from MD-Mathematische Dienste GmbH; Copyright (c) 2002,
    MD-Mathematische Dienste GmbH.
Later OpenCV changes are under the Apache License 2.0 (LICENSES/Apache-2.0.txt).
"""
from __future__ import annotations

import numpy as np

# OpenCV names a Bayer layout by the second row's second and third pixels, and its
# "...2RGB" codes are aliases of the "...2BGR" code of the neighbouring layout
# (COLOR_BayerGB2RGB is COLOR_BayerGR2BGR). Every layout here is a BGR code:
#   blue:         Bayer2RGB_'s sign that puts a non-green pixel's own value into
#                 channel 1 + blue on the first computed row (output row 1)
#   green_first:  Bayer2RGB_'s start_with_green: output pixel (1, 1) is green
#   blue_index:   Bayer2RGB_VNG_8u's blueIdx for output row 0
#   green_cell:   Bayer2RGB_VNG_8u's greenCell0: output pixel (0, 0) is green
LAYOUTS = {
    'BG': {'blue': -1, 'green_first': False, 'blue_index': 0, 'green_cell': False},
    'GB': {'blue': -1, 'green_first': True, 'blue_index': 0, 'green_cell': True},
    'RG': {'blue': 1, 'green_first': False, 'blue_index': 2, 'green_cell': False},
    'GR': {'blue': 1, 'green_first': True, 'blue_index': 2, 'green_cell': True},
}
# cv2.cvtColor(mosaic, COLOR_BayerGB2RGB[_VNG]) is the GR layout in BGR order.
PALMCLIX_LAYOUT = 'GR'

# Bayer2RGB_VNG_8u multiplies by 1 / (2 * directions used) in float32. Its scalar
# loop takes the factor from this table, whose entry for 7 directions is 0.0714286
# rather than 1/14. OpenCV's builds (SSE2 or NEON) run most pixels through an
# 8-pixel vector loop that divides 0.5f by the count instead; only the first pixel
# of a row that starts with green and the pixels after the last vector block use
# the table. The two differ only for 7 directions, by one step in rare cases.
_VNG_SCALE_TABLE = np.array([0.0, 0.5, 0.25, 0.1666666666667, 0.125, 0.1, 0.08333333333,
                             0.0714286, 0.0625], dtype=np.float32)
_VNG_SCALE_VECTOR = np.array([0.0] + [np.float32(0.5) / np.float32(n) for n in range(1, 9)],
                             dtype=np.float32)
_VECTOR_PIXELS = 8           # v_uint16x8: one 128-bit block of 8 pixels


def _vector_loop_pixels(green: np.ndarray) -> np.ndarray:
    """Which output pixels OpenCV's VNG computes in its 8-pixel vector loop.

    In padded coordinates a row runs from i = 2 to N - 3 (N = width + 4). The scalar
    loop takes i = 2 when that pixel is green, the vector loop then takes blocks of
    8 while i <= N - 10, and the scalar loop finishes the row.
    """
    height, width = green.shape
    n = width + 4
    start = np.where(green[:, 0], 3, 2)[:, None]
    blocks = np.where(n - 10 >= start, (n - 10 - start) // _VECTOR_PIXELS + 1, 0)
    position = np.arange(width)[None, :] + 2
    return (position >= start) & (position < start + blocks * _VECTOR_PIXELS)


def _check(mosaic) -> np.ndarray:
    array = np.asarray(mosaic)
    if array.ndim != 2 or array.dtype != np.uint8:
        raise ValueError(f'expected a 2-D uint8 mosaic, got {array.dtype} {array.shape}')
    if min(array.shape) < 3:
        raise ValueError(f'mosaic too small to demosaic: {array.shape[1]}x{array.shape[0]}')
    return array


def bilinear(mosaic, layout: str = PALMCLIX_LAYOUT) -> np.ndarray:
    """OpenCV's Bayer2RGB_ for 8 bits and 3 channels (cv2.COLOR_Bayer<layout>2BGR)."""
    source = _check(mosaic).astype(np.int32)
    spec = LAYOUTS[layout]
    height, width = source.shape

    centre = source[1:-1, 1:-1]
    up, down = source[:-2, 1:-1], source[2:, 1:-1]
    left, right = source[1:-1, :-2], source[1:-1, 2:]
    vertical = (up + down + 1) >> 1
    horizontal = (left + right + 1) >> 1
    diagonal = (source[:-2, :-2] + source[:-2, 2:] + source[2:, :-2] + source[2:, 2:] + 2) >> 2
    cross = (up + left + right + down + 2) >> 2

    # Inner pixel (r, c), r and c from 1; OpenCV's row counter is r - 1 and it
    # flips both the blue sign and start_with_green on every row.
    rows = np.arange(height - 2)[:, None]
    columns = np.arange(width - 2)[None, :]
    green = ((columns + rows) % 2 == 0) == spec['green_first']
    blue_plus = (rows % 2 == 0) == (spec['blue'] > 0)      # blue == +1 on this row

    own = np.where(green, vertical, diagonal)              # goes to channel 1 - blue
    other = np.where(green, horizontal, centre)            # goes to channel 1 + blue
    out = np.empty((height, width, 3), dtype=np.uint8)
    out[1:-1, 1:-1, 0] = np.where(blue_plus, own, other)
    out[1:-1, 1:-1, 1] = np.where(green, centre, cross)
    out[1:-1, 1:-1, 2] = np.where(blue_plus, other, own)
    # Borders: the first and last pixel of each row, then the first and last row.
    out[1:-1, 0] = out[1:-1, 1]
    out[1:-1, -1] = out[1:-1, -2]
    out[0] = out[1]
    out[-1] = out[-2]
    return out


def vng(mosaic, layout: str = PALMCLIX_LAYOUT) -> np.ndarray:
    """OpenCV's Bayer2RGB_VNG_8u (cv2.COLOR_Bayer<layout>2BGR_VNG)."""
    source = _check(mosaic)
    if min(source.shape) < 8:                  # OpenCV uses the simple interpolation
        return bilinear(source, layout)
    spec = LAYOUTS[layout]
    height, width = source.shape
    # Two pixels of BORDER_REFLECT_101 padding (NumPy's 'reflect').
    p = np.pad(source, 2, mode='reflect').astype(np.int32)

    def at(dy, dx):
        """p[y + dy, x + dx] for every output pixel (padded y, x from 2)."""
        return p[2 + dy:2 + dy + height, 2 + dx:2 + dx + width]

    # Gradient planes of padded rows and columns 1 .. size - 2 (index = position - 1).
    n, s = p[:-2, 1:-1], p[2:, 1:-1]
    w, e = p[1:-1, :-2], p[1:-1, 2:]
    nw, ne, sw, se = p[:-2, :-2], p[:-2, 2:], p[2:, :-2], p[2:, 2:]
    g_vertical = np.abs(nw - sw) + 2 * np.abs(n - s) + np.abs(ne - se)
    g_horizontal = np.abs(nw - ne) + 2 * np.abs(w - e) + np.abs(sw - se)
    g_anti = 2 * np.abs(ne - sw)                         # brow[N2]
    g_main = 2 * np.abs(nw - se)                         # brow[N3]
    g_anti_full = g_anti + np.abs(n - w) + np.abs(s - e)  # brow[N4]
    g_main_full = g_main + np.abs(n - e) + np.abs(s - w)  # brow[N5]
    g_green = (n + w + e + s) >> 1                        # brow[N6]

    def plane(g, dy, dx):
        """Gradient plane value at padded (y + dy, x + dx) for every output pixel."""
        return g[1 + dy:1 + dy + height, 1 + dx:1 + dx + width]

    grad_n = plane(g_vertical, -1, 0) + plane(g_vertical, 0, 0)
    grad_s = plane(g_vertical, 0, 0) + plane(g_vertical, 1, 0)
    grad_w = plane(g_horizontal, 0, -1) + plane(g_horizontal, 0, 0)
    grad_e = plane(g_horizontal, 0, 0) + plane(g_horizontal, 0, 1)

    rows = np.arange(height)[:, None]
    columns = np.arange(width)[None, :]
    green = ((rows + columns) % 2 == 0) == spec['green_cell']

    diagonal_grads = {
        False: (plane(g_anti_full, -1, 1) + plane(g_anti_full, 0, 0),            # NE
                plane(g_anti_full, 0, 0) + plane(g_anti_full, 1, -1),            # SW
                plane(g_main_full, -1, -1) + plane(g_main_full, 0, 0),           # NW
                plane(g_main_full, 0, 0) + plane(g_main_full, 1, 1)),            # SE
        True: (plane(g_anti, -1, 0) + plane(g_anti, -1, 1) + plane(g_anti, 0, 0) + plane(g_anti, 0, 1),
               plane(g_anti, 0, 0) + plane(g_anti, 0, -1) + plane(g_anti, 1, 0) + plane(g_anti, 1, -1),
               plane(g_main, -1, 0) + plane(g_main, -1, -1) + plane(g_main, 0, 0) + plane(g_main, 0, -1),
               plane(g_main, 0, 0) + plane(g_main, 0, 1) + plane(g_main, 1, 0) + plane(g_main, 1, 1)),
    }
    grad_ne, grad_sw, grad_nw, grad_se = (np.where(green, g, r) for g, r in
                                          zip(diagonal_grads[True], diagonal_grads[False]))
    grads = (grad_n, grad_s, grad_w, grad_e, grad_ne, grad_sw, grad_nw, grad_se)
    lowest = np.minimum.reduce(grads)
    highest = np.maximum.reduce(grads)
    threshold = lowest + np.maximum(highest // 2, 1)
    use = [g < threshold for g in grads]

    c = at(0, 0)
    # Per direction: (first, second, third) sums for a non-green and a green centre.
    # Non-green centre: first = its own colour (R), second = G, third = the other colour (B).
    # Green centre: first = the colour beside it (R), second = G, third = the one above it (B).
    plain = [
        (at(-2, 0) + c, 2 * at(-1, 0), at(-1, -1) + at(-1, 1)),                   # N
        (at(2, 0) + c, 2 * at(1, 0), at(1, -1) + at(1, 1)),                       # S
        (at(0, -2) + c, 2 * at(0, -1), at(-1, -1) + at(1, -1)),                   # W
        (at(0, 2) + c, 2 * at(0, 1), at(-1, 1) + at(1, 1)),                       # E
        (at(-2, 2) + c, plane(g_green, -1, 1), 2 * at(-1, 1)),                    # NE
        (at(2, -2) + c, plane(g_green, 1, -1), 2 * at(1, -1)),                    # SW
        (at(-2, -2) + c, plane(g_green, -1, -1), 2 * at(-1, -1)),                 # NW
        (at(2, 2) + c, plane(g_green, 1, 1), 2 * at(1, 1)),                       # SE
    ]
    greenish = [
        (at(-2, -1) + at(-2, 1), at(-2, 0) + c, 2 * at(-1, 0)),                   # N
        (at(2, -1) + at(2, 1), at(2, 0) + c, 2 * at(1, 0)),                       # S
        (2 * at(0, -1), at(0, -2) + c, at(-1, -2) + at(1, -2)),                   # W
        (2 * at(0, 1), at(0, 2) + c, at(-1, 2) + at(1, 2)),                       # E
        (at(-2, 1) + at(0, 1), 2 * at(-1, 1), at(-1, 0) + at(-1, 2)),             # NE
        (at(2, -1) + at(0, -1), 2 * at(1, -1), at(1, 0) + at(1, -2)),             # SW
        (at(-2, -1) + at(0, -1), 2 * at(-1, -1), at(-1, -2) + at(-1, 0)),         # NW
        (at(2, 1) + at(0, 1), 2 * at(1, 1), at(1, 2) + at(1, 0)),                 # SE
    ]
    r_sum = np.zeros_like(c)
    g_sum = np.zeros_like(c)
    b_sum = np.zeros_like(c)
    count = np.zeros_like(c)
    for mask, (r0, g0, b0), (r1, g1, b1) in zip(use, plain, greenish):
        r_sum += np.where(mask, np.where(green, r1, r0), 0)
        g_sum += np.where(mask, np.where(green, g1, g0), 0)
        b_sum += np.where(mask, np.where(green, b1, b0), 0)
        count += mask

    scale = np.where(_vector_loop_pixels(green), _VNG_SCALE_VECTOR[count], _VNG_SCALE_TABLE[count])

    def rounded(difference):
        """cvRound((int) * scale[ng]) in float32: round half to even."""
        return np.rint(difference.astype(np.float32) * scale).astype(np.int32)

    red = np.where(green, c + rounded(r_sum - g_sum), c)
    grn = np.where(green, c, c + rounded(g_sum - r_sum))
    blu = np.where(green, c + rounded(b_sum - g_sum), c + rounded(b_sum - r_sum))

    blue_index = np.where(rows % 2 == 0, spec['blue_index'], spec['blue_index'] ^ 2)
    out = np.empty((height, width, 3), dtype=np.uint8)
    red, grn, blu = (np.clip(v, 0, 255).astype(np.uint8) for v in (red, grn, blu))
    out[..., 0] = np.where(blue_index == 0, blu, red)
    out[..., 1] = grn
    out[..., 2] = np.where(blue_index == 0, red, blu)
    return out


def to_rgb(mosaic, method: str = 'vng') -> np.ndarray:
    """cv2.cvtColor(mosaic, COLOR_BayerGB2RGB_VNG) ('vng') or COLOR_BayerGB2RGB ('bilinear')."""
    if method == 'vng':
        return vng(mosaic)
    if method == 'bilinear':
        return bilinear(mosaic)
    raise ValueError(f'unknown demosaicing method {method!r}; expected vng or bilinear')
