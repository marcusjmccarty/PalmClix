#!/usr/bin/env python3
"""Write the synthetic USB recordings that PalmClix builds and tests replay.

    python tools/make_synthetic_captures.py OUTDIR

writes, byte for byte the same on every run and every platform:

  OUTDIR/ten.pcap       the public sample_allocation_catalog.bin (ten 0x56
                        records) with ten 640x480 test cards:
                        10 entries, 10 photos
  OUTDIR/seven.pcap     the public tests/fixtures/after_power_loss_catalog.bin
                        (slot 1 holds the 0x01 marker, which is skipped) with
                        seven 640x480 test cards: 7 entries, 7 photos, 1 skipped
  OUTDIR/demo.pcap      the offline demo: one still of every supported format
                        (0x56 0x76 0x43 0x63 0x41 0x61 0x42 0x62) and a
                        two-frame 320x240 clip (0x53): 9 entries, 10 photos
  OUTDIR/expected.json  the counts above, e.g.
                        {"ten": {"entries": 10, "photos": 10, "skipped": 0}, ...}

The pictures are colour test cards computed with integer arithmetic only:
colour bars, a grey ramp, a hue sweep, a ring with a cross that moves from
photo to photo, and a row of dots counting the photo number. No photograph,
font, text or random data is involved. The recordings are USBPcap files in the
form palmclix.py --simulate replays. They are produced by the test suite's own
camera model (tests/synthetic_camera.py) and SQ905 encoder
(tests/sq905_encoder.py), which are written independently of palmclix.py.
tests/recordings.py uses write_capture() for the replay tests.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))

import numpy as np  # noqa: E402

from sq905_encoder import encode_still  # noqa: E402
from synthetic_camera import CLIP_SIZES, STILL_SIZES, SyntheticCamera, make_catalog  # noqa: E402

CAPTURES = ('ten', 'seven', 'demo')
DEMO_RECORDS = (0x56, 0x76, 0x43, 0x63, 0x41, 0x61, 0x42, 0x62, (0x53, 2))
SKIPPED_MARKERS = {0x01}           # catalog slots the camera leaves out of the stream

# Camera-side ("raw") colours. The decoder's colour model
# (decode_palmclix.dsc_matched) turns them into the colours named in the
# comments, so the decoded cards show clean bars and a neutral grey ramp.
RAW = {
    'white': (160, 193, 163),      # decodes to about (235, 235, 235)
    'yellow': (158, 255, 74),      # (224, 222, 32)
    'cyan': (25, 161, 255),        # (30, 214, 243)
    'green': (2, 134, 18),         # (70, 200, 50)
    'magenta': (124, 71, 168),     # (197, 89, 160)
    'red': (173, 40, 64),          # (225, 35, 35)
    'blue': (20, 54, 152),         # (39, 87, 190)
    'orange': (255, 102, 51),      # (220, 131, 39)
    'purple': (69, 50, 162),       # (119, 63, 157)
    'sky': (56, 120, 222),         # (90, 170, 230)
    'navy': (7, 13, 31),           # (23, 30, 64)
    'black': (7, 5, 6),            # (17, 15, 16)
}
GREY_RAMP = ((7, 5, 6), (18, 19, 16), (29, 33, 27), (42, 48, 39), (55, 64, 52),     # greys 16..112
             (70, 83, 66), (87, 102, 83), (105, 124, 102), (127, 151, 125), (160, 193, 163))  # ..235
HUE_SWEEP = ('red', 'orange', 'yellow', 'green', 'cyan', 'sky', 'blue', 'purple', 'magenta', 'red')
BARS = ('white', 'yellow', 'cyan', 'green', 'magenta', 'red', 'blue')


def _ramp(stops, positions):
    """Piecewise-linear RGB between equally spaced stops; positions run 0..1023."""
    stops = np.array(stops, dtype=np.int64)
    segments = len(stops) - 1
    scaled = positions * segments
    index = scaled // 1024
    fraction = (scaled % 1024)[:, None]
    return stops[index] + ((stops[index + 1] - stops[index]) * fraction) // 1024


def test_card(width: int, height: int, number: int) -> np.ndarray:
    """Camera-side RGB test card (height, width, 3) for photo `number` (1-based)."""
    y = np.arange(height, dtype=np.int64)[:, None]
    x = np.arange(width, dtype=np.int64)[None, :]
    card = np.empty((height, width, 3), dtype=np.int64)
    card[:] = RAW['navy']
    bars_end, ramp_end, sweep_end = height * 60 // 100, height * 72 // 100, height * 84 // 100

    # Colour bars, rotated by one bar per photo.
    order = np.array([RAW[BARS[(i + number - 1) % len(BARS)]] for i in range(len(BARS))])
    card[:bars_end] = order[x[0] * len(BARS) // width]
    # A neutral grey ramp and a hue sweep, left to right.
    positions = x[0] * 1024 // width
    card[bars_end:ramp_end] = _ramp(GREY_RAMP, positions)
    card[ramp_end:sweep_end] = _ramp([RAW[name] for name in HUE_SWEEP], positions)

    # A ring with a cross inside it, moving right from photo to photo.
    cx = width // 2 + (number - 5) * width // 40
    cy = bars_end // 2
    outer = height * 22 // 100
    inner = outer - max(2, height // 40)
    half = max(1, height // 160)
    distance = (x - cx) ** 2 + (y - cy) ** 2
    card[(distance <= outer * outer) & (distance >= inner * inner)] = RAW['black']
    cross = (distance < inner * inner) & ((np.abs(x - cx) <= half) | (np.abs(y - cy) <= half))
    card[cross] = RAW['white']

    # One dot per photo number along the bottom band.
    radius = max(2, height // 40)
    dot_y = (sweep_end + height) // 2
    for k in range(number):
        dot_x = 3 * radius + 4 * radius * k
        card[(x - dot_x) ** 2 + (y - dot_y) ** 2 <= radius * radius] = RAW['white']
    return card.astype(np.uint8)


def oriented_mosaic(card: np.ndarray) -> np.ndarray:
    """RGB card -> the oriented Bayer mosaic the decoder demosaics (G R / B G sites)."""
    mosaic = np.empty(card.shape[:2], dtype=np.uint8)
    mosaic[0::2, 0::2] = card[0::2, 0::2, 1]
    mosaic[0::2, 1::2] = card[0::2, 1::2, 0]
    mosaic[1::2, 0::2] = card[1::2, 0::2, 2]
    mosaic[1::2, 1::2] = card[1::2, 1::2, 1]
    return mosaic


def catalog_for(name: str) -> bytes:
    if name == 'ten':
        return (ROOT / 'sample_allocation_catalog.bin').read_bytes()
    if name == 'seven':
        return (ROOT / 'tests' / 'fixtures' / 'after_power_loss_catalog.bin').read_bytes()
    if name == 'demo':
        return make_catalog(DEMO_RECORDS)
    raise ValueError(f'Unknown synthetic recording {name!r}; expected one of {", ".join(CAPTURES)}')


def planned_entries(catalog: bytes):
    """([(marker, frames)] of the entries the camera streams, number of skipped slots)."""
    entries, skipped = [], 0
    for offset in range(0, len(catalog), 16):
        marker = catalog[offset]
        if marker == 0x00:
            break
        if marker in STILL_SIZES:
            entries.append((marker, 1))
        elif marker in CLIP_SIZES:
            entries.append((marker, catalog[offset + 7]))
        elif marker in SKIPPED_MARKERS:
            skipped += 1
        else:
            raise ValueError(f'Catalog marker 0x{marker:02x} is not used by the synthetic recordings')
    return entries, skipped


def entry_payloads(entries):
    """Image-stream bytes of each entry, exactly as the camera would send them."""
    payloads, number = [], 1
    for marker, frames in entries:
        if marker in STILL_SIZES:
            width, height, factor = STILL_SIZES[marker]
            mosaic = oriented_mosaic(test_card(width, height, number))
            number += 1
            if factor == 2:                      # 2:1 compressed still
                payloads.append(encode_still(mosaic)[0])
            else:                                # the decoder flips the rows back
                payloads.append(np.ascontiguousarray(mosaic[::-1, :]).tobytes())
        else:
            width, height = CLIP_SIZES[marker]
            stream = bytearray()
            for _ in range(frames):              # the decoder mirrors each frame back
                mosaic = oriented_mosaic(test_card(width, height, number))
                number += 1
                stream += np.ascontiguousarray(mosaic[:, ::-1]).tobytes()
            payloads.append(bytes(stream))
    return payloads


def write_capture(name: str, path) -> dict:
    """Write synthetic recording `name` to path; return its expected counts."""
    catalog = catalog_for(name)
    entries, skipped = planned_entries(catalog)
    SyntheticCamera(catalog, entry_payloads(entries)).write_pcap(path)
    return {'entries': len(entries), 'photos': sum(frames for _, frames in entries), 'skipped': skipped}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description='Write the synthetic PalmClix USB recordings ten.pcap, seven.pcap and '
                    'demo.pcap, plus expected.json, into OUTDIR.')
    parser.add_argument('outdir', type=pathlib.Path, metavar='OUTDIR')
    args = parser.parse_args(argv)
    args.outdir.mkdir(parents=True, exist_ok=True)
    expected = {}
    for name in CAPTURES:
        path = args.outdir / f'{name}.pcap'
        expected[name] = write_capture(name, path)
        counts = expected[name]
        print(f'{path}: {counts["entries"]} entries, {counts["photos"]} photos, '
              f'{counts["skipped"]} skipped slot(s), {path.stat().st_size} bytes')
    (args.outdir / 'expected.json').write_text(json.dumps(expected, indent=2) + '\n', encoding='ascii', newline='\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
