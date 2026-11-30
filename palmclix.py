#!/usr/bin/env python3
"""PalmClix SQ905 USB downloader, release 2.0 (read-only import).

The USB command sequence is the one recorded from the original Windows DSC
software and confirmed on the owner's camera (1.0). 2.0 reads the 16-byte
records of the 0x4000-byte SQ905 allocation catalog the way the original
software (ToyCam.dll) does: every still and clip format whose byte layout is
known (shared with libgphoto2's camlibs/sq905) is downloaded, markers the
original does not know (such as 0x01) are skipped without reading data, and
the transfer stops before the first format whose layout is not confirmed.

A download session is written to --output (a new or empty folder):
manifest.json, catalog.bin, entries/E001.bin ... (bytes exactly as streamed)
and photos/P001_hq.png / P001_hs.png ... (decoded after the USB session).
This program includes the camera's recorded register-clear command (0xa0) but
no explicit delete-images, firmware or webcam action, and never retries.
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import json
import os
import pathlib
import struct
import sys
import tempfile
from datetime import datetime, timezone

try:
    import fcntl  # macOS / Linux
except ImportError:  # Windows
    fcntl = None
    import msvcrt

APP_VERSION = '2.0.2'
SESSION_SCHEMA = 'palmclix-session/2'
VID, PID, ENDPOINT = 0x2770, 0x9120, 0x81
ZADIG_HINT = 'On Windows, install the WinUSB driver for the camera with Zadig (see README).'
WIDTH, HEIGHT = 640, 480
FRAME_SIZE = WIDTH * HEIGHT
STATUS_BYTE = b'\x50'
REFERENCE_HEADER = bytes.fromhex('09 05 01 19')  # SQ905 model ID, NOT photo count!
CATALOG_BYTES = 0x4000
CATALOG_ENTRY_BYTES = 16
CHUNK_BYTES = 0x8000
MAX_ENTRIES = 1024                    # safety cap on planned catalog entries
MAX_TOTAL_BYTES = 64 * 1024 * 1024    # safety cap on planned image-stream bytes
RECORD = struct.Struct('<IIII')
USB_HEADER = struct.Struct('<HQIHBHHBBI')
PGM_HEADER = f'P5\n{WIDTH} {HEIGHT}\n255\n'.encode()

# Catalog markers known to the original software (spec 1.1). Sizes of the
# supported ones are confirmed by libgphoto2 camlibs/sq905.
STILL_FORMATS = {            # marker: (width, height, compressed 2:1)
    0x56: (640, 480, False), 0x76: (640, 480, True),
    0x43: (320, 240, False), 0x63: (320, 240, True),
    0x41: (352, 288, False), 0x61: (352, 288, True),
    0x42: (176, 144, False), 0x62: (176, 144, True),
}
CLIP_FORMATS = {             # marker: (width, height); frames = record byte 7, never compressed
    0x53: (320, 240), 0x52: (352, 288), 0x72: (176, 144),
}
UNCONFIRMED_FORMATS = {      # known to the original, byte layout NOT confirmed: stop before them
    0x4a: '1024x768 photo', 0x6a: '1024x768 photo',
    0x5a: '1156x868 photo', 0x7a: '1156x868 photo',
    0x51: '160x120 photo', 0x71: '160x120 photo',
    0x73: '160x120 video clip',
}
KNOWN_MARKERS = frozenset(STILL_FORMATS) | frozenset(CLIP_FORMATS) | frozenset(UNCONFIRMED_FORMATS)

MANIFEST_KEYS = ('schema', 'app_version', 'created_utc', 'source', 'camera_usb_id', 'model_id',
                 'complete', 'error', 'catalog_records', 'skipped_slots', 'unsupported_stop',
                 'entries', 'photos', 'decode_failures', 'recovery_probe')


class ProtocolError(RuntimeError):
    pass


def model_information(header: bytes) -> dict:
    """The four ID bytes identify the device model (not the photo count)."""
    if len(header) != 4:
        raise ProtocolError(f'Expected 4-byte model identifier, got {len(header)} bytes')
    if header != REFERENCE_HEADER:
        raise ProtocolError(f'Unknown camera model ID {header.hex(" ")}; this tested '
                            'protocol variant expects 09 05 01 19. Aborting.')
    return {'model_id': header.hex(' '), 'known': True}


# ---------------------------------------------------------------------------
# Catalog


@dataclasses.dataclass
class CatalogPlan:
    """What a download will read, in catalog (= camera stream) order."""
    records: int                      # catalog records before the 0x00 terminator
    entries: list                     # planned entries (dicts), 1-based 'index'
    skipped_slots: list               # [{'slot', 'marker', 'record_hex'}]
    unsupported_stop: dict | None     # {'slot', 'marker', 'remaining_records'} or None
    warnings: list                    # human-readable messages, catalog order

    @property
    def total_bytes(self) -> int:
        return sum(e['byte_count'] for e in self.entries)

    @property
    def photo_count(self) -> int:
        return sum(e['frames'] for e in self.entries)

    @property
    def markers(self) -> list:
        return [e['marker'] for e in self.entries]

    def __len__(self):
        return len(self.entries)

    def __iter__(self):
        return iter(self.entries)

    def __getitem__(self, item):
        return self.entries[item]


def catalog_record_count(data: bytes) -> int | None:
    """Records before the first 0x00 marker, or None without a terminator."""
    for offset in range(0, min(len(data), CATALOG_BYTES), CATALOG_ENTRY_BYTES):
        if data[offset] == 0:
            return offset // CATALOG_ENTRY_BYTES
    return None


def _plural(count: int, word: str) -> str:
    if count == 1:
        return f'{count} {word}'
    return f'{count} {word[:-1]}ies' if word.endswith('y') else f'{count} {word}s'


def parse_catalog(data: bytes) -> CatalogPlan:
    """Plan a download from the 16 KB allocation catalog, like the original software.

    * Records end at the first marker 0x00 (error if there is none).
    * Supported stills and clips (sizes in STILL_FORMATS / CLIP_FORMATS) become
      entries; a clip's frame count is record byte 7 (0 frames: 0 bytes, no read).
    * Markers the original does not know (e.g. 0x01, at any slot) are skipped:
      not counted, no data read -- exactly what ToyCam.dll does.
    * Markers the original knows but whose layout is unconfirmed stop the plan:
      their data is part of the sequential stream, so nothing at or after them
      can be read safely. Everything before them is still downloaded.
    """
    if len(data) != CATALOG_BYTES:
        raise ProtocolError(f'Allocation table must be {CATALOG_BYTES} bytes, got {len(data)}')
    records = catalog_record_count(data)
    if records is None:
        raise ProtocolError('No zero terminator found in 16 KB allocation table; aborting')
    entries, skipped, warnings = [], [], []
    stop = None
    for slot in range(1, records + 1):
        record = data[(slot - 1) * CATALOG_ENTRY_BYTES:slot * CATALOG_ENTRY_BYTES]
        code = record[0]
        marker = f'0x{code:02x}'
        if code in UNCONFIRMED_FORMATS:
            stop = {'slot': slot, 'marker': marker, 'remaining_records': records - slot + 1}
            warnings.append(
                f'Catalog slot {slot} holds a {UNCONFIRMED_FORMATS[code]} (marker {marker}), a camera '
                'mode whose data layout is not confirmed. Downloading stops there: '
                f'{_plural(len(entries), "entry")} before it, '
                f'{_plural(stop["remaining_records"], "catalog entry")} left on the camera '
                f'(slot {slot} onward). Use the original Windows software for those.')
            break
        if code in STILL_FORMATS:
            width, height, compressed = STILL_FORMATS[code]
            entries.append({'index': len(entries) + 1, 'catalog_slot': slot, 'marker': marker,
                            'kind': 'still', 'width': width, 'height': height,
                            'compressed': compressed, 'frames': 1,
                            'byte_count': width * height // (2 if compressed else 1)})
        elif code in CLIP_FORMATS:
            width, height = CLIP_FORMATS[code]
            frames = record[7]
            entries.append({'index': len(entries) + 1, 'catalog_slot': slot, 'marker': marker,
                            'kind': 'clip', 'width': width, 'height': height,
                            'compressed': False, 'frames': frames,
                            'byte_count': frames * width * height})
            if frames == 0:
                warnings.append(f'Catalog slot {slot} is a video clip (marker {marker}) with 0 frames; '
                                'there is nothing to download for it.')
        else:
            skipped.append({'slot': slot, 'marker': marker, 'record_hex': record.hex(' ')})
            warnings.append(f'Catalog slot {slot} (marker {marker}) is not a photo the original '
                            'PalmClix software recognises; it is skipped, as the original does '
                            '(no data is read for it).')
        if len(entries) > MAX_ENTRIES:
            raise ProtocolError(f'Catalog lists more than {MAX_ENTRIES} entries; this safety '
                                'limit prevents oversized reads. Stopped before image DATA transfer.')
    plan = CatalogPlan(records, entries, skipped, stop, warnings)
    if plan.total_bytes > MAX_TOTAL_BYTES:
        raise ProtocolError(f'Catalog asks for {plan.total_bytes} image bytes, more than the '
                            f'{MAX_TOTAL_BYTES}-byte safety limit. Stopped before image DATA transfer.')
    return plan


def chunk_sizes(byte_count: int) -> list[int]:
    """Bulk reads for one entry: full 0x8000 chunks while more than 0x8000 remain,
    then the remainder (1...0x8000). 307200 bytes -> 9 x 32768 + 12288 (as 1.0)."""
    if byte_count < 0:
        raise ValueError('byte_count must not be negative')
    sizes = []
    remaining = byte_count
    while remaining > CHUNK_BYTES:
        sizes.append(CHUNK_BYTES)
        remaining -= CHUNK_BYTES
    if remaining:
        sizes.append(remaining)
    return sizes


def plan_photos(entries: list) -> list[dict]:
    """Gallery order: catalog order, clip frames in frame order. Numbers are stable."""
    photos = []
    for entry in entries:
        for frame in range(1, entry['frames'] + 1):
            number = len(photos) + 1
            pid = f'P{number:03d}'
            still = entry['kind'] == 'still'
            photos.append({'id': pid, 'number': number, 'entry': entry['index'], 'frame': frame,
                           'kind': 'still' if still else 'clip-frame',
                           'width': entry['width'], 'height': entry['height'],
                           'compressed': bool(entry['compressed']) if still else False,
                           'hq': f'photos/{pid}_hq.png', 'hs': f'photos/{pid}_hs.png'})
    return photos


# ---------------------------------------------------------------------------
# Events, files, manifest


def event(name: str, data: dict, json_progress=False):
    if json_progress:
        print('PALMCLIX_EVENT ' + json.dumps({'event': name, **data}), flush=True)
    elif name in ('metadata', 'catalog', 'photo', 'recovery', 'done'):
        print(f'{name.upper()}: ' + ' '.join(f'{k}={v}' for k, v in data.items()), flush=True)
    elif name == 'warning':
        print(f'WARNING: {data["message"]}', file=sys.stderr, flush=True)


def describe_error(exc: BaseException) -> str:
    text = str(exc)
    if isinstance(exc, (ProtocolError, OSError)) and text:
        return text
    return f'{type(exc).__name__}: {text}' if text else type(exc).__name__


def save_bytes_safely(path: pathlib.Path, data: bytes):
    # Use exclusive creation: never overwrite an existing file (even after a partial run).
    with path.open('xb') as f:
        f.write(data)


def _atomic_write(path: pathlib.Path, write):
    """Write via a temporary file in the same folder, then rename over path."""
    fd, temporary = tempfile.mkstemp(prefix='.palmclix-', suffix='.tmp', dir=path.parent)
    try:
        fchmod = getattr(os, 'fchmod', None)   # Windows has it only from Python 3.13
        if fchmod is not None:
            fchmod(fd, 0o644)
        with os.fdopen(fd, 'wb') as handle:
            write(handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def write_png(rgb, path: pathlib.Path):
    """8-bit RGB PNG (no alpha), never half-written."""
    from PIL import Image
    image = Image.fromarray(rgb)
    if image.mode != 'RGB':
        raise ValueError(f'Expected an RGB image, got mode {image.mode}')
    _atomic_write(path, lambda handle: image.save(handle, format='PNG'))


def write_manifest(root: pathlib.Path, manifest: dict):
    data = (json.dumps(manifest, indent=2) + '\n').encode('utf-8')
    _atomic_write(root / 'manifest.json', lambda handle: handle.write(data))


def new_manifest(source: str) -> dict:
    return {
        'schema': SESSION_SCHEMA,
        'app_version': APP_VERSION,
        'created_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'source': source,
        'camera_usb_id': f'{VID:04x}:{PID:04x}',
        'model_id': None,
        'complete': False,
        'error': None,
        'catalog_records': None,
        'skipped_slots': [],
        'unsupported_stop': None,
        'entries': [],
        'photos': [],
        'decode_failures': [],
        'recovery_probe': None,
    }


def check_output_dir(output: pathlib.Path):
    """--output must be a new or empty folder (a Finder .DS_Store is tolerated)."""
    if output.exists() or output.is_symlink():
        if not output.is_dir():
            raise ProtocolError(f'Output path exists and is not a folder: {output}')
        if any(p.name != '.DS_Store' for p in output.iterdir()):
            raise ProtocolError(f'Output folder is not empty: {output}; choose a new folder.')


def prepare_session_dir(output: pathlib.Path):
    check_output_dir(output)
    output.mkdir(parents=True, exist_ok=True)


def _entry_file(index: int) -> str:
    return f'entries/E{index:03d}.bin'


def _read_entry(root: pathlib.Path, entry: dict) -> bytes:
    if not entry.get('file'):
        raise ProtocolError(f'Entry {entry["index"]} has no data file')
    if entry['file'] != _entry_file(entry['index']):
        raise ProtocolError(f'Entry {entry["index"]} names an unexpected data file {entry["file"]!r}')
    data = (root / entry['file']).read_bytes()
    if len(data) != entry['byte_count']:
        raise ProtocolError(f'{entry["file"]} has {len(data)} bytes, expected {entry["byte_count"]}')
    if entry.get('sha256') and hashlib.sha256(data).hexdigest() != entry['sha256']:
        raise ProtocolError(f'{entry["file"]} does not match its recorded SHA-256')
    return data


def decode_photos(root: pathlib.Path, manifest: dict, *, json_progress=False, rebuild=False) -> list:
    """Build photos/*_hq.png and *_hs.png for every received entry (offline).

    Existing PNGs are kept unless rebuild is set. Updates manifest['photos'] and
    manifest['decode_failures']; a failed photo never stops the others.
    A rebuild never drops a photo from the gallery: if rebuilding it fails while
    both of its earlier PNGs are still there, they are kept and the photo stays
    in manifest['photos'] (with a warning). Returns those kept photos' failures
    ({'entry', 'frame', 'error'}); they are not decode_failures.
    """
    try:
        from decode_palmclix import entry_mosaics, render_base
        decoder_error = None
    except Exception as exc:        # e.g. a broken image library: keep the entries, report every photo
        decoder_error = exc
    received = {e['index']: e for e in manifest['entries'] if e.get('received')}
    todo = [p for p in plan_photos(manifest['entries']) if p['entry'] in received]
    photos, failures, kept = [], [], []
    if todo:
        event('stage', {'stage': 'decode'}, json_progress)
        (root / 'photos').mkdir(exist_ok=True)
    cached_index, cached, cached_error = None, None, None
    for photo in todo:
        entry = received[photo['entry']]
        targets = [(quality, root / photo[quality]) for quality in ('hq', 'hs')]
        if not rebuild:
            targets = [(quality, path) for quality, path in targets if not path.exists()]
        try:
            if targets:
                if decoder_error is not None:
                    raise decoder_error
                if cached_index != entry['index']:
                    # One read (and integrity check) per entry; clips hold many frames.
                    cached_index, cached, cached_error = entry['index'], None, None
                    try:
                        cached = entry_mosaics(_read_entry(root, entry), kind=entry['kind'],
                                               width=entry['width'], height=entry['height'],
                                               compressed=entry['compressed'], frames=entry['frames'])
                    except Exception as exc:
                        cached_error = exc
                if cached_error is not None:
                    raise cached_error
                mosaic = cached[photo['frame'] - 1]
                for quality, path in targets:
                    write_png(render_base(mosaic, quality), path)
        except Exception as exc:
            reason = describe_error(exc)
            problem = {'entry': entry['index'], 'frame': photo['frame'], 'error': reason}
            where = (f'catalog slot {entry["catalog_slot"]}' if entry['kind'] == 'still' else
                     f'frame {photo["frame"]} of the clip in catalog slot {entry["catalog_slot"]}')
            if all((root / photo[quality]).exists() for quality in ('hq', 'hs')):
                # Only possible with rebuild: keep the earlier decode in the gallery.
                kept.append(problem)
                event('warning', {'message': f'Photo {photo["number"]} ({where}) could not be rebuilt: '
                                             f'{reason}. Its existing PNG files are kept.'}, json_progress)
            else:
                failures.append(problem)
                event('warning', {'message': f'Photo {photo["number"]} ({where}) could not be decoded: {reason}'},
                      json_progress)
                continue
        photos.append(photo)
        event('photo', {'index': photo['number'], 'total': len(todo), 'id': photo['id']}, json_progress)
    manifest['photos'] = photos
    manifest['decode_failures'] = failures
    return kept


class _Session:
    """Session folder being written by transfer()."""

    def __init__(self, root: pathlib.Path, source: str, json_progress: bool):
        self.root = root
        self.json_progress = json_progress
        self.manifest = new_manifest(source)
        self.records = {}

    def save_catalog(self, data: bytes):
        save_bytes_safely(self.root / 'catalog.bin', data)
        self.manifest['catalog_records'] = catalog_record_count(data)

    def set_plan(self, plan: CatalogPlan):
        self.manifest['catalog_records'] = plan.records
        self.manifest['skipped_slots'] = [dict(s) for s in plan.skipped_slots]
        self.manifest['unsupported_stop'] = dict(plan.unsupported_stop) if plan.unsupported_stop else None
        self.manifest['entries'] = [dict(e, file=None, sha256=None, received=False) for e in plan.entries]
        self.records = {e['index']: e for e in self.manifest['entries']}

    def store_entry(self, entry: dict, data: bytes) -> pathlib.Path:
        """Keep one completely received entry, exactly as streamed."""
        (self.root / 'entries').mkdir(exist_ok=True)
        name = _entry_file(entry['index'])
        save_bytes_safely(self.root / name, data)
        self.records[entry['index']].update(file=name, sha256=hashlib.sha256(data).hexdigest(),
                                            received=True)
        return self.root / name

    def finish(self, error: BaseException | None = None):
        """Decode what was received (after the USB session), then publish the manifest.

        Raises ProtocolError (after writing the manifest) when photos were received
        but not one of them could be decoded, so the app keeps its previous gallery.
        """
        decode_photos(self.root, self.manifest, json_progress=self.json_progress)
        failures = self.manifest['decode_failures']
        undecodable = None
        if error is None and failures and not self.manifest['photos']:
            # No folder is named here: the app deletes a staging folder without photos.
            undecodable = ProtocolError(
                f'None of the {_plural(len(failures), "downloaded photo")} could be decoded '
                f'({failures[0]["error"]}); the camera still holds the photos.')
            error = undecodable
        probe = self.manifest['recovery_probe']
        if probe and probe.get('status') == 'unverified-candidate-saved':
            # Offline preview only; never a trusted gallery item.
            try:
                from decode_palmclix import convert_raw
                preview = self.root / 'recovery' / 'EXPERIMENTAL_extra_stream.png'
                if preview.exists():
                    raise ProtocolError(f'Output file already exists: {preview}')
                write_png(convert_raw(self.root / probe['candidate_path'], profile='dsc-matched'), preview)
                probe['preview_path'] = 'recovery/EXPERIMENTAL_extra_stream.png'
            except Exception as exc:
                probe['preview_error'] = str(exc)
        self.manifest['complete'] = error is None
        self.manifest['error'] = None if error is None else describe_error(error)
        write_manifest(self.root, self.manifest)
        if undecodable is not None:
            raise undecodable


# ---------------------------------------------------------------------------
# USB protocol


def ctrl_out(dev, value: int, index: int, byte: int, verbose=False):
    if verbose:
        print(f'CTRL OUT 40:0c value={value:04x} index={index:04x} payload={byte:02x}', file=sys.stderr, flush=True)
    n = dev.ctrl_transfer(0x40, 0x0c, value, index, bytes([byte]), timeout=5000)
    if n != 1:
        raise ProtocolError(f'Control OUT sent {n} of 1 expected bytes')


def ctrl_in(dev, size: int, verbose=False) -> bytes:
    response = bytes(dev.ctrl_transfer(0xc0, 0x0c, 7, 0, size, timeout=5000))
    if verbose:
        print(f'CTRL IN c0:0c value=0007 index=0000: {response.hex()}', file=sys.stderr, flush=True)
    if len(response) != size:
        raise ProtocolError(f'Short control IN: got {len(response)}, expected {size}')
    return response


def expect_status(dev, verbose=False):
    status = ctrl_in(dev, 1, verbose)
    if status != STATUS_BYTE:
        raise ProtocolError(f'Unexpected status {status.hex()}, expected 50')


def read_chunk(dev, size: int, marker: int, verbose=False, timeout=12000) -> bytes:
    ctrl_out(dev, 3, size, marker, verbose)
    data = bytes(dev.read(ENDPOINT, size, timeout=timeout))
    if len(data) != size:
        raise ProtocolError(f'Short bulk read: got {len(data)} bytes, expected {size}')
    return data


def catalog_forensic_report(data: bytes) -> dict:
    """Human-readable, offline catalog examination, NEVER a recovery claim.

    Catalog ranges may be internal camera addresses. Their semantics are not
    established, and a nonzero record is not proof of retrievable pixel data.
    """
    if len(data) != CATALOG_BYTES:
        raise ProtocolError(f'Catalog must be {CATALOG_BYTES} bytes')
    records = []
    stopped = False
    for offset in range(0, CATALOG_BYTES, CATALOG_ENTRY_BYTES):
        b = data[offset:offset + CATALOG_ENTRY_BYTES]
        if b[0] == 0:
            break
        code = b[0]
        fate = ' (left on the camera: after an unconfirmed-format entry)' if stopped else ' (downloaded)'
        if code in STILL_FORMATS:
            width, height, compressed = STILL_FORMATS[code]
            classification = f'{width}x{height} {"compressed " if compressed else ""}photo{fate}'
        elif code in CLIP_FORMATS:
            width, height = CLIP_FORMATS[code]
            classification = (f'{width}x{height} video clip, {b[7]} frames' +
                              (' (nothing to download)' if b[7] == 0 and not stopped else fate))
        elif code in UNCONFIRMED_FORMATS:
            classification = (f'{UNCONFIRMED_FORMATS[code]}, layout not confirmed ' +
                              ('(left on the camera)' if stopped else '(download stops before it)'))
            stopped = True
        else:
            classification = 'unknown to the original software (skipped, no data read)'
        records.append({
            'slot': offset//CATALOG_ENTRY_BYTES+1,
            'marker': f'0x{code:02x}',
            'record_hex': b.hex(' '),
            'address_start': f'0x{int.from_bytes(b[1:4], "big"):06x}',
            'address_end': f'0x{int.from_bytes(b[4:7], "big"):06x}',
            'supported_still': code in STILL_FORMATS,
            'classification': classification,
        })
    unknown = [r for r in records if int(r['marker'], 16) not in KNOWN_MARKERS]
    unconfirmed = [r for r in records if int(r['marker'], 16) in UNCONFIRMED_FORMATS]
    try:
        plan = parse_catalog(data)
        download_plan = {'entries': len(plan.entries), 'photos': plan.photo_count,
                         'total_bytes': plan.total_bytes, 'markers': plan.markers,
                         'skipped_slots': [s['slot'] for s in plan.skipped_slots],
                         'unsupported_stop': plan.unsupported_stop, 'warnings': plan.warnings}
    except ProtocolError as exc:
        download_plan = {'error': str(exc)}
    return {
        'catalog_records': len(records),
        'supported_640x480_stills': sum(r['marker'] == '0x56' for r in records),
        'unrecognized_slots': unknown,
        'unconfirmed_format_slots': unconfirmed,
        'download_plan': download_plan,
        'records': records,
        'verdict': ('No photo data for any unsupported slot is contained in this '
                    'catalog. Address metadata alone cannot reconstruct an image. '
                    'The XP USB capture contains only seven image payloads; the '
                    'eighth image cannot be recovered offline from those files.'),
        'experimental_probe': ('There is an opt-in, bounded extra-stream probe. It '
                               'may time out or return stale/duplicate data; it '
                               'does not target an address and must not be '
                               'considered proven slot-1 recovery.'),
    }


@contextlib.contextmanager
def camera_single_instance_lock():
    """Prevent two PalmClix instances sending commands simultaneously."""
    cache = pathlib.Path.home()/'.cache'/'PalmClix'
    cache.mkdir(parents=True, exist_ok=True)
    busy = ('Another PalmClix camera session is running. '
            'Close the other importer; do not retry simultaneously.')
    with (cache/'camera.lock').open('a+b') as fd:
        if fcntl is not None:
            try:
                fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ProtocolError(busy) from exc
            try:
                yield
            finally:
                fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
        else:
            fd.seek(0)
            try:
                msvcrt.locking(fd.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise ProtocolError(busy) from exc
            try:
                yield
            finally:
                fd.seek(0)
                msvcrt.locking(fd.fileno(), msvcrt.LK_UNLCK, 1)


def _raw_frame_digest(path: pathlib.Path) -> str | None:
    """SHA-256 of a raw 640x480 frame stored as an entry .bin (or a 1.0 PGM)."""
    data = path.read_bytes()
    if len(data) == FRAME_SIZE:
        return hashlib.sha256(data).hexdigest()
    if len(data) == len(PGM_HEADER) + FRAME_SIZE and data.startswith(PGM_HEADER):
        return hashlib.sha256(data[len(PGM_HEADER):]).hexdigest()
    return None


def forensic_extra_probe(dev, output: pathlib.Path, existing_raw: list[pathlib.Path],
                         *, verbose=False, json_progress=False):
    """EXPERIMENTAL: one additional 640x480 stream read AFTER all known good frames.

    Only the already observed 0x03 bulk-read command type is used. There is no
    direct slot-address command; this cannot specifically request the 0x01 slot.
    The trial may time out or temporarily disturb the camera; never run it on
    photos not already backed up. Do not repeat it after a timeout.
    existing_raw: the session's entries/*.bin of 640x480 stills, for duplicate checks.
    """
    recovery = output/'recovery'
    recovery.mkdir(exist_ok=True)
    report = {'attempted': True, 'status': 'not-started',
              'warning': 'Unverified extra stream, NOT confirmed photo 8 or catalog slot 1.'}
    candidate = bytearray()
    try:
        for size in chunk_sizes(FRAME_SIZE):          # 9 x 32768 + 12288, as 1.0
            # One bounded attempt; do not retry timeout, reset device, or advance.
            candidate.extend(read_chunk(dev, size, 0, verbose, timeout=2500))
        report['bytes_returned'] = len(candidate)
        if len(candidate) == FRAME_SIZE:
            digest = hashlib.sha256(candidate).hexdigest()
            existing_hashes = {d for d in (_raw_frame_digest(f) for f in existing_raw) if d}
            duplicate = digest in existing_hashes
            flat = len(set(candidate[::101])) < 3
            report.update({'sha256': digest, 'duplicate_of_known_frame': duplicate,
                           'low_variation_sample': flat})
            if duplicate or flat:
                report['status'] = 'returned-duplicate-or-padding'
            else:
                save_bytes_safely(recovery/'EXPERIMENTAL_extra_stream.pgm', PGM_HEADER + candidate)
                report['status'] = 'unverified-candidate-saved'
                report['candidate_path'] = 'recovery/EXPERIMENTAL_extra_stream.pgm'
                # Deliberately leave conversion for offline review; a stream of
                # correct length alone is not proof of a photograph.
    except Exception as exc:
        report['status'] = 'timed-out-or-usb-error'
        report['error'] = str(exc)
        report['bytes_returned'] = len(candidate)
    save_bytes_safely(recovery/'probe_report.json',
                      (json.dumps(report, indent=2)+'\n').encode())
    event('recovery', report, json_progress)
    return report


# Allocation bounds (record bytes 1-8) of the 0x01 slot in the post-power-loss XP
# session, the only catalog the Recovery Lab probe is verified on. 1.0 accepted
# that 0x01 slot only with exactly these bytes.
VERIFIED_SLOT1_BOUNDS = bytes.fromhex('0a 80 00 13 af ff 00 00')


def probe_allowed(plan: CatalogPlan, catalog: bytes) -> bool:
    """The Recovery Lab probe is restricted to the verified 8-slot/7-photo catalog,
    exactly as in 1.0: slot 1 = 0x01 with the verified allocation bounds (record
    bytes 1-8 = 0a 80 00 13 af ff 00 00), slots 2-8 = 0x56, terminator at slot 9."""
    return (plan.records == 8 and len(plan.entries) == 7 and plan.unsupported_stop is None
            and all(e['marker'] == '0x56' for e in plan.entries)
            and plan.entries[0]['catalog_slot'] == 2
            and [s['slot'] for s in plan.skipped_slots] == [1]
            and catalog[0] == 0x01 and catalog[1:9] == VERIFIED_SLOT1_BOUNDS
            and catalog[8 * CATALOG_ENTRY_BYTES] == 0)


def _usb_session(dev, requested: str, session: _Session, *, verbose=False, probe_extra=False):
    json_progress = session.json_progress
    # The captured sequence begins by requesting the camera MODEL ID.
    # The XP recordings use 0x81 and 0x82 as initial host-side read markers.
    # Live hardware keeps the already successful 0x81 behavior; replays use
    # the marker recorded in their own capture. Image DATA marker remains 0x81.
    catalog_marker = getattr(dev, 'catalog_marker', 0x81)
    ctrl_out(dev, 6, 0xf0, 0, verbose)
    expect_status(dev, verbose)
    header = ctrl_in(dev, 4, verbose)
    model = model_information(header)
    session.manifest['model_id'] = model['model_id']
    event('metadata', {'model_id': model['model_id']}, json_progress)
    # Count and types are read from CONFIG/0x20 and its 0x4000-byte catalog.
    ctrl_out(dev, 6, 0xa0, 0x50, verbose)
    expect_status(dev, verbose)
    ctrl_out(dev, 6, 0xa0, 0, verbose)
    expect_status(dev, verbose)
    ctrl_out(dev, 6, 0xf0, 0, verbose)
    expect_status(dev, verbose)
    first_bulk = read_chunk(dev, 4, catalog_marker, verbose)
    if first_bulk != header:
        raise ProtocolError(f'Metadata mismatch between control IN ({header.hex()}) '
                            f'and initial bulk IN ({first_bulk.hex()}); aborting.')
    ctrl_out(dev, 0xc0, 0, catalog_marker, verbose)
    for _ in range(3):
        ctrl_out(dev, 6, 0xa0, 0, verbose)
        expect_status(dev, verbose)
    ctrl_out(dev, 6, 0x20, 0, verbose)
    expect_status(dev, verbose)
    catalog = read_chunk(dev, CATALOG_BYTES, catalog_marker, verbose)
    session.save_catalog(catalog)
    # Complete the recorded catalog read/clear sequence before validating
    # entries. Even unsupported formats should leave the catalog register.
    ctrl_out(dev, 0xc0, 0, catalog_marker, verbose)
    ctrl_out(dev, 6, 0xa0, 0, verbose)
    expect_status(dev, verbose)
    plan = parse_catalog(catalog)
    session.set_plan(plan)
    total_entries, total_bytes = len(plan.entries), plan.total_bytes
    event('catalog', {'entries': total_entries, 'photos': plan.photo_count,
                      'skipped_slots': len(plan.skipped_slots),
                      'unsupported_stop': plan.unsupported_stop is not None,
                      'total_bytes': total_bytes, 'markers': plan.markers}, json_progress)
    for message in plan.warnings:
        event('warning', {'message': message}, json_progress)
    if probe_extra and not probe_allowed(plan, catalog):
        raise ProtocolError('Extra-frame probe is restricted to the verified 8-slot/7-photo catalog. No image reads sent.')
    if requested != 'auto' and int(requested) != plan.photo_count:
        raise ProtocolError(f'Camera allocation catalog lists {plan.photo_count} photos, '
                            f'not the requested {requested}. Stopped before DATA transfer.')
    if total_bytes == 0:
        # Nothing in the image stream to read (no entries, or only 0-frame
        # clips): like 1.0's zero-photo session, never touch the DATA register.
        for entry in plan.entries:
            session.store_entry(entry, b'')
            event('transfer', {'index': entry['index'], 'total': total_entries}, json_progress)
        return
    ctrl_out(dev, 0xc0, 0, 0x00, verbose)
    ctrl_out(dev, 6, 0x30, 0, verbose)
    expect_status(dev, verbose)

    event('stage', {'stage': 'transfer'}, json_progress)
    still_frames = []
    reads = 0
    completed = 0
    for entry in plan.entries:
        sizes = chunk_sizes(entry['byte_count'])
        if not sizes:
            # A 0-frame clip occupies no stream bytes: nothing to read or acknowledge.
            session.store_entry(entry, b'')
            event('transfer', {'index': entry['index'], 'total': total_entries}, json_progress)
            continue
        # Spec 2.3's "0x81 for entry 0" goes to the first entry actually read: in
        # both XP captures the first image read carries 0x81. A leading 0-frame
        # clip sends nothing, so it cannot use the marker up. (Clips are not yet
        # verified on the camera.)
        marker = 0x81 if reads == 0 else 0x00
        reads += 1
        payload = bytearray()
        for size in sizes:
            payload.extend(read_chunk(dev, size, marker, verbose))
            completed += size
            event('chunk', {'entry': entry['index'], 'total_entries': total_entries,
                            'completed_bytes': completed, 'total_bytes': total_bytes}, json_progress)
        if len(payload) != entry['byte_count']:
            raise ProtocolError(f'Entry {entry["index"]}: expected {entry["byte_count"]} bytes, got {len(payload)}')
        path = session.store_entry(entry, bytes(payload))
        # Preserve captured ordering: boundary command follows every entry.
        ctrl_out(dev, 0xc0, 0, marker, verbose)
        if entry['kind'] == 'still' and (entry['width'], entry['height']) == (WIDTH, HEIGHT) \
                and not entry['compressed']:
            still_frames.append(path)
        event('transfer', {'index': entry['index'], 'total': total_entries}, json_progress)
    if probe_extra:
        session.manifest['recovery_probe'] = forensic_extra_probe(
            dev, session.root, still_frames, verbose=verbose, json_progress=json_progress)
    # End-of-sequence command exactly as in the XP recording, including after
    # an optional experimental read. The extra read itself is NOT recorded.
    ctrl_out(dev, 6, 0xa0, 0, verbose)
    expect_status(dev, verbose)


def transfer(dev, requested: str, output: pathlib.Path, *, verbose=False, json_progress=False,
             probe_extra=False, source='camera', usb_complete=None) -> dict:
    """One carefully bounded transfer into a new session folder; returns the manifest.

    Photos are decoded only after the USB session has ended. If anything fails
    (USB error, protocol mismatch), the entries already received are kept and
    decoded, manifest.json is written with complete=false and the error is
    re-raised -- there is no automatic retry. usb_complete (optional) is called
    right after the last USB command, e.g. to verify a strict replay.
    """
    output = pathlib.Path(output)
    prepare_session_dir(output)
    session = _Session(output, source, json_progress)
    try:
        _usb_session(dev, requested, session, verbose=verbose, probe_extra=probe_extra)
        if usb_complete is not None:
            usb_complete()
    except Exception as exc:
        try:
            session.finish(error=exc)
        except Exception as secondary:
            print(f'ERROR while saving the partial session: {describe_error(secondary)}',
                  file=sys.stderr, flush=True)
        raise
    session.finish()
    manifest = session.manifest
    event('done', {'photos': len(manifest['photos']),
                   'entries': sum(1 for e in manifest['entries'] if e['received']),
                   'output': os.path.abspath(output)}, json_progress)
    return manifest


def decode_session(directory: pathlib.Path, *, rebuild=False, json_progress=False) -> dict:
    """--decode-session: (re)build the photos of an existing session, offline."""
    root = pathlib.Path(directory)
    try:
        manifest = json.loads((root / 'manifest.json').read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ProtocolError(f'Cannot read {root / "manifest.json"}: {exc}') from exc
    if not isinstance(manifest, dict) or manifest.get('schema') != SESSION_SCHEMA:
        raise ProtocolError(f'{root / "manifest.json"} is not a {SESSION_SCHEMA} session manifest')
    if not isinstance(manifest.get('entries'), list):
        raise ProtocolError(f'{root / "manifest.json"} has no entries list')
    kept = decode_photos(root, manifest, json_progress=json_progress, rebuild=rebuild)
    problems = manifest['decode_failures'] + kept
    if problems and len(manifest['photos']) == len(kept):
        # Leave the existing manifest (and gallery) untouched when nothing decodes.
        raise ProtocolError(f'None of the photos in {root} could be {"rebuilt" if rebuild else "decoded"} '
                            f'({problems[0]["error"]}); manifest left unchanged.')
    write_manifest(root, manifest)
    event('done', {'photos': len(manifest['photos']),
                   'entries': sum(1 for e in manifest['entries'] if e.get('received')),
                   'output': os.path.abspath(root)}, json_progress)
    return manifest


def describe_plan(plan: CatalogPlan) -> list[str]:
    lines = [f'Allocation catalog: {_plural(plan.records, "record")}; '
             f'{_plural(len(plan.entries), "entry")} to download '
             f'({_plural(plan.photo_count, "photo")}, {plan.total_bytes} bytes)']
    rows = [(e['catalog_slot'],
             f'  catalog slot {e["catalog_slot"]}, entry {e["index"]}: marker {e["marker"]}, '
             f'{e["width"]}x{e["height"]} ' +
             ((f'{"compressed " if e["compressed"] else ""}still' if e['kind'] == 'still'
               else f'clip, {e["frames"]} frames') + f', {e["byte_count"]} bytes'))
            for e in plan.entries]
    rows += [(s['slot'], f'  catalog slot {s["slot"]}: marker {s["marker"]} skipped '
                         '(unknown to the original software; no data read)')
             for s in plan.skipped_slots]
    lines += [text for _, text in sorted(rows)]
    if plan.unsupported_stop:
        stop = plan.unsupported_stop
        lines.append(f'  catalog slot {stop["slot"]}: marker {stop["marker"]} has an unconfirmed layout; '
                     f'stopping there ({_plural(stop["remaining_records"], "catalog entry")} left on the camera)')
    return lines


# ---------------------------------------------------------------------------
# Offline replay


def pcap_events(filename: pathlib.Path):
    with filename.open('rb') as f:
        head = f.read(24)
        if len(head) != 24 or head[:4] != b'\xd4\xc3\xb2\xa1' or struct.unpack_from('<I', head, 20)[0] != 249:
            raise ProtocolError('Expected little-endian USBPcap .pcap, linktype 249')
        events = []
        while record := f.read(16):
            if len(record) != 16:
                raise ProtocolError('Truncated pcap record')
            _, _, inclen, _ = RECORD.unpack(record)
            packet = f.read(inclen)
            if len(packet) != inclen:
                raise ProtocolError('Truncated pcap packet')
            if len(packet) < USB_HEADER.size:
                continue
            h, _, status, _, info, _, _, ep, transfer, length = USB_HEADER.unpack_from(packet)
            if h < USB_HEADER.size or h > len(packet):
                raise ProtocolError('Bad USBPcap record header')
            events.append(dict(endpoint=ep, transfer=transfer, incoming=bool(info & 1),
                               data=packet[h:], length=length, status=status))
    return events


class RecordedDevice:
    """Strict virtual USB device from the owner's ten-photo recording."""
    def __init__(self, capture):
        self.events = pcap_events(capture)[6:]  # skip enumeration only
        self.pos = 0
        # Initial control OUT data for 4-byte model read records marker byte.
        candidates = [e['data'][-1] for e in self.events
                      if e['transfer'] == 2 and not e['incoming']
                      and e['data'][:8] == bytes.fromhex('40 0c 03 00 04 00 01 00')]
        if len(candidates) != 1 or candidates[0] not in (0x81, 0x82):
            raise ProtocolError('Cannot identify supported initial read marker from capture')
        self.catalog_marker = candidates[0]

    def next(self):
        if self.pos >= len(self.events):
            raise ProtocolError('Replay passed end of trace')
        e = self.events[self.pos]
        self.pos += 1
        return e

    def ctrl_transfer(self, bm, req, value, index, data_or_length, timeout=None):
        e = self.next()
        size = data_or_length if isinstance(data_or_length, int) else len(data_or_length)
        expected = struct.pack('<BBHHH', bm, req, value, index, size)
        if bm == 0x40:
            expected += bytes(data_or_length)
        if e['transfer'] != 2 or e['incoming'] or e['data'] != expected:
            raise ProtocolError(f'Control replay mismatch at event {self.pos}: expected {expected.hex()}, actual {e}')
        reply = self.next()
        if reply['transfer'] != 2 or not reply['incoming']:
            raise ProtocolError(f'Missing control reply at event {self.pos}')
        return len(data_or_length) if bm == 0x40 else reply['data']

    def read(self, ep, n, timeout=None):
        req = self.next()
        if req['transfer'] != 3 or req['incoming'] or req['endpoint'] != ep:
            raise ProtocolError(f'Unexpected bulk request at event {self.pos}')
        reply = self.next()
        if reply['transfer'] != 3 or not reply['incoming'] or reply['endpoint'] != ep or len(reply['data']) != n:
            raise ProtocolError(f'Bad bulk response at event {self.pos}: {len(reply["data"])} vs {n}')
        return reply['data']

    def finished(self):
        if self.pos != len(self.events):
            raise ProtocolError(f'Replay has {len(self.events) - self.pos} unmatched events')


# ---------------------------------------------------------------------------
# USB device setup (no proprietary commands)


def _configuration_missing(error):
    """PyUSB raises USBError('Configuration not set') for USB config 0.

    Do not interpret other USB errors (permissions, BUSY, disconnect) as an
    unconfigured device. In particular, never reset an already configured
    camera just to recover from an unrelated failure.
    """
    return 'configuration not set' in str(error).lower()


def ensure_camera_configuration(dev, *, verbose=False):
    """Select a USB configuration only if the device has none active.

    Configuring an already configured device can reset endpoint/device state.
    This deliberately avoids unconditional dev.set_configuration().
    """
    try:
        cfg = dev.get_active_configuration()
        if verbose:
            print(f'USB: configuration {cfg.bConfigurationValue} already active; '
                  'leaving it unchanged.', file=sys.stderr, flush=True)
        return cfg, False
    except Exception as exc:
        if not _configuration_missing(exc):
            raise ProtocolError(f'Could not determine USB configuration: {exc}') from exc

    # Read the descriptor (no proprietary command) to find the device's
    # supported configuration; the PalmClix has one, value 1.
    if dev.bNumConfigurations != 1:
        raise ProtocolError(f'Expected one PalmClix configuration; '
                            f'found {dev.bNumConfigurations}. Not changing it.')
    cfg_desc = dev[0]
    desired = cfg_desc.bConfigurationValue
    if desired != 1:
        raise ProtocolError(f'Unexpected configuration value {desired}; refusing to select it.')
    print('USB: PalmClix is present but unconfigured. '
          'Selecting configuration 1 once (no camera photo commands).',
          file=sys.stderr, flush=True)
    try:
        dev.set_configuration(desired)
        cfg = dev.get_active_configuration()
    except Exception as exc:
        raise ProtocolError('PalmClix has no active USB configuration, '
                            f'and selecting configuration {desired} failed: {exc}. '
                            'Release the camera from UTM/Wine, unplug it and plug it back in, '
                            'and run --usb-status. No camera download commands were sent.') from exc
    if cfg.bConfigurationValue != desired:
        raise ProtocolError(f'USB configuration verification failed: '
                            f'expected {desired}, got {cfg.bConfigurationValue}.')
    return cfg, True


def bundled_libusb_backend():
    """Use PyInstaller-bundled libusb, or ordinary PyUSB discovery from source."""
    packaged = getattr(sys, '_MEIPASS', None)
    if not packaged:
        return None
    name = 'libusb-1.0.dll' if os.name == 'nt' else 'libusb-1.0.0.dylib'
    library = pathlib.Path(packaged) / name
    if not library.is_file():
        raise ProtocolError(f'Standalone app is missing its bundled {name}; '
                            'please rebuild the app.')
    import usb.backend.libusb1
    backend = usb.backend.libusb1.get_backend(find_library=lambda _: str(library))
    if backend is None:
        raise ProtocolError(f'Could not load bundled libusb library: {library}')
    return backend


def open_camera(*, verbose=False):
    try:
        import usb.core
        import usb.util
    except ImportError as exc:
        raise ProtocolError('PyUSB missing. Install requirements.txt') from exc
    backend = bundled_libusb_backend()
    dev = usb.core.find(idVendor=VID, idProduct=PID, backend=backend)
    if dev is None:
        raise ProtocolError('PalmClix 2770:9120 not found. Release it from UTM and close Wine. '
                            f'{ZADIG_HINT}')
    try:
        cfg, changed = ensure_camera_configuration(dev, verbose=verbose)
        interface = cfg[(0, 0)].bInterfaceNumber
        try:
            usb.util.claim_interface(dev, interface)
        except Exception as exc:
            raise ProtocolError(f'Unable to claim PalmClix interface {interface}: {exc}. '
                                'Close Wine and release the camera from the XP VM.') from exc
        if verbose:
            print(f'USB: claimed interface {interface}; configuration '
                  f'{cfg.bConfigurationValue} ({"newly selected" if changed else "unchanged"}).',
                  file=sys.stderr, flush=True)
        return dev
    except Exception:
        usb.util.dispose_resources(dev)
        raise


def usb_status(*, prepare=False, verbose=False):
    """Read standard USB configuration status; optionally configure/claim.

    --usb-status doesn't issue proprietary commands or change configuration.
    --prepare-usb conditionally configures an unconfigured camera, then claims
    and releases interface 0; it does NOT request photographs.
    """
    try:
        import usb.core
        import usb.util
    except ImportError as exc:
        raise ProtocolError('PyUSB missing. Install requirements.txt') from exc
    backend = bundled_libusb_backend()
    dev = usb.core.find(idVendor=VID, idProduct=PID, backend=backend)
    if dev is None:
        raise ProtocolError(f'PalmClix 2770:9120 not detected by libusb. {ZADIG_HINT}')
    if not prepare:
        try:
            cfg = dev.get_active_configuration()
            print(f'USB status: configured (value={cfg.bConfigurationValue}); '
                  'no changes made.')
        except Exception as exc:
            if _configuration_missing(exc):
                print('USB status: UNCONFIGURED (USB configuration 0). '
                      'Try --prepare-usb; no changes were made.')
            else:
                raise ProtocolError(f'Cannot read active configuration: {exc}') from exc
        finally:
            usb.util.dispose_resources(dev)
        return 0
    camera = open_camera(verbose=verbose)
    try:
        print('USB prepare: configuration active; interface 0 successfully claimed. '
              'No proprietary commands sent; no photos read.')
    finally:
        usb.util.dispose_resources(camera)
    return 0


def inspect_device():
    try:
        import usb.core
    except ImportError as exc:
        raise ProtocolError('PyUSB missing. Install requirements.txt') from exc
    backend = bundled_libusb_backend()
    dev = usb.core.find(idVendor=VID, idProduct=PID, backend=backend)
    if dev is None:
        print(f'PalmClix 2770:9120 not detected. {ZADIG_HINT}')
        return 1
    print(f'Detected device: {dev.idVendor:04x}:{dev.idProduct:04x}, configurations={dev.bNumConfigurations}')
    for cfg in dev:
        print(f'Configuration {cfg.bConfigurationValue}')
        for itf in cfg:
            print(f'  Interface {itf.bInterfaceNumber}, alternate {itf.bAlternateSetting}, class=0x{itf.bInterfaceClass:02x}')
            for ep in itf:
                print(f'    Endpoint 0x{ep.bEndpointAddress:02x}, attrs=0x{ep.bmAttributes:02x}, max-packet={ep.wMaxPacketSize}')
    print('INSPECT mode sends no vendor-specific commands.')
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--inspect', action='store_true', help='USB descriptors only')
    mode.add_argument('--usb-status', action='store_true', help='Read active USB configuration without changing it')
    mode.add_argument('--prepare-usb', action='store_true', help='Select USB config only if unconfigured; claim and release interface; no camera commands')
    mode.add_argument('--ready-check', action='store_true', help='Safely configure and claim USB interface, then release; no photo commands')
    mode.add_argument('--forensics', type=pathlib.Path, metavar='CATALOG.BIN', help='Read-only offline analysis of known and unknown catalog slots')
    mode.add_argument('--catalog', type=pathlib.Path, metavar='FILE.BIN', help='Offline: show the download plan for a 16 KB camera allocation table')
    mode.add_argument('--simulate', type=pathlib.Path, metavar='CAPTURE.PCAP', help='Safe offline full USB replay into a session folder')
    mode.add_argument('--download', metavar='N|auto', help='Live download into a session folder; auto takes every photo the catalog lists, N must match that count')
    mode.add_argument('--decode-session', type=pathlib.Path, metavar='DIR', help='Offline: build missing photos/*.png of a session from entries/*.bin and manifest.json')
    p.add_argument('--rebuild', action='store_true', help='With --decode-session: rebuild every photo, overwriting '
                   'existing PNGs (a photo that cannot be rebuilt keeps them)')
    p.add_argument('--probe-extra-frame', action='store_true',
                   help='Experimental: AFTER the verified 7-photo read, attempt at most one additional raw frame')
    p.add_argument('--i-accept-experimental-probe', action='store_true',
                   help='Second opt-in required for an unverified read past the known photo stream')
    p.add_argument('--output', type=pathlib.Path, default=pathlib.Path('palmclix_output'),
                   help='Session folder to create (must be new or empty)')
    p.add_argument('--i-accept-experimental-usb', action='store_true', help='Required for live commands')
    p.add_argument('--json-progress', action='store_true', help='Machine-readable progress events for native GUI')
    p.add_argument('--verbose', action='store_true')
    a = p.parse_args(argv)
    if a.rebuild and a.decode_session is None:
        p.error('--rebuild requires --decode-session')
    if a.download is None and (a.probe_extra_frame or a.i_accept_experimental_probe):
        print('NOTE: --probe-extra-frame only applies to --download; ignored.', file=sys.stderr)
    try:
        if a.inspect:
            return inspect_device()
        if a.usb_status:
            return usb_status()
        if a.prepare_usb or a.ready_check:
            return usb_status(prepare=True, verbose=a.verbose)
        if a.forensics:
            print(json.dumps(catalog_forensic_report(a.forensics.read_bytes()), indent=2))
            return 0
        if a.catalog:
            print('\n'.join(describe_plan(parse_catalog(a.catalog.read_bytes()))))
            return 0
        if a.decode_session is not None:
            decode_session(a.decode_session, rebuild=a.rebuild, json_progress=a.json_progress)
            return 0
        if a.simulate:
            dev = RecordedDevice(a.simulate)
            transfer(dev, 'auto', a.output, verbose=a.verbose, json_progress=a.json_progress,
                     source='replay', usb_complete=dev.finished)
            print('PASS: Full USB transfer sequence matches recorded XP session.', file=sys.stderr)
            return 0
        if a.download != 'auto':
            try:
                if int(a.download) < 0:
                    raise ValueError
            except ValueError:
                p.error('--download must be auto or a non-negative integer photo count')
        if a.probe_extra_frame and not a.i_accept_experimental_probe:
            p.error('--probe-extra-frame requires --i-accept-experimental-probe; backup photos with XP first')
        if a.probe_extra_frame and a.download != 'auto':
            p.error('Extra-frame probe requires --download auto')
        if not a.i_accept_experimental_usb:
            p.error('Live commands require --i-accept-experimental-usb')
        check_output_dir(a.output)      # refuse an unusable output folder before touching the camera
        import usb.util
        with camera_single_instance_lock():
            dev = open_camera(verbose=a.verbose)
            try:
                transfer(dev, a.download, a.output, verbose=a.verbose,
                         json_progress=a.json_progress, probe_extra=a.probe_extra_frame,
                         source='camera')
            finally:
                try:
                    usb.util.dispose_resources(dev)
                except Exception as exc:    # e.g. unplugged: never mask the transfer's own error
                    print(f'USB: could not release the camera cleanly: {describe_error(exc)}',
                          file=sys.stderr, flush=True)
        return 0
    except (ProtocolError, OSError) as exc:
        event('error', {'message': describe_error(exc)}, a.json_progress)
        print('ERROR:', describe_error(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        event('error', {'message': describe_error(exc)}, a.json_progress)
        print(f'ERROR ({type(exc).__name__}): {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
