"""A strict, synthetic PalmClix for offline tests (no USB hardware is touched).

SyntheticCamera behaves like palmclix.RecordedDevice, but its expected USB
conversation is generated from a catalog and the image-stream bytes of the
entries the camera would send: the 1.0 XP sequence (model ID, catalog read and
clear), then -- only if there is image data -- the DATA register, per entry
full 0x8000-byte chunks followed by the remainder, then the boundary command
0xc0 with the entry's read marker (0x81 for the first entry read, 0x00 after),
and finally the end-of-session clear. Any deviation raises ReplayMismatch.

The protocol knowledge here is written independently of palmclix.py on
purpose; the tests compare the two.
"""
from __future__ import annotations

import hashlib
import struct

MODEL_ID = bytes.fromhex('09 05 01 19')
STATUS = b'\x50'
CHUNK = 0x8000
CATALOG_BYTES = 0x4000

STILL_SIZES = {0x56: (640, 480, 1), 0x76: (640, 480, 2), 0x43: (320, 240, 1), 0x63: (320, 240, 2),
               0x41: (352, 288, 1), 0x61: (352, 288, 2), 0x42: (176, 144, 1), 0x62: (176, 144, 2)}
CLIP_SIZES = {0x53: (320, 240), 0x52: (352, 288), 0x72: (176, 144)}


class ReplayMismatch(AssertionError):
    pass


class FakeUSBError(OSError):
    """Stands in for usb.core.USBError (an IOError/OSError subclass)."""


def pseudo_random(seed: str, size: int) -> bytes:
    """Deterministic bytes (SHA-256 counter stream), stable across numpy versions."""
    blocks = (size + 31) // 32
    return b''.join(hashlib.sha256(f'{seed}:{i}'.encode()).digest() for i in range(blocks))[:size]


def record(marker: int, frames: int = 0, address: int = 0x0a8000) -> bytes:
    """One plausible 16-byte catalog record (byte 7 = clip frame count)."""
    address &= 0xffffff
    end = (address + 0x93000 - 1) & 0xffffff
    return (bytes([marker]) + address.to_bytes(3, 'big') + end.to_bytes(3, 'big') +
            bytes([frames]) + bytes.fromhex('00 2b 1c 00 13 23 00 1f'))


def make_catalog(records) -> bytes:
    """16 KB catalog from records (ints = marker, or (marker, frames), or raw 16 bytes)."""
    data = bytearray()
    for i, item in enumerate(records):
        if isinstance(item, (bytes, bytearray)):
            raw = bytes(item)
        elif isinstance(item, tuple):
            raw = record(item[0], item[1], 0x0a8000 + i * 0x93000)
        else:
            raw = record(item, 0, 0x0a8000 + i * 0x93000)
        assert len(raw) == 16
        data += raw
    data += bytes(CATALOG_BYTES - len(data))  # 0x00 terminator + zero padding
    return bytes(data)


def expected_chunks(size: int) -> list[int]:
    chunks = []
    while size > CHUNK:
        chunks.append(CHUNK)
        size -= CHUNK
    if size:
        chunks.append(size)
    return chunks


class SyntheticCamera:
    """payloads: the image-stream bytes of each entry the camera sends, in order
    (one item per planned catalog entry; b'' for a 0-frame clip).

    fail_on_read: raise FakeUSBError on the n-th (1-based) image-DATA bulk read.
    probe_frame: bytes the camera returns for a Recovery Lab extra-frame read.
    """

    def __init__(self, catalog: bytes, payloads, *, catalog_marker=None, model=MODEL_ID,
                 fail_on_read=None, probe_frame=None, data_phase=None):
        if catalog_marker is not None:
            self.catalog_marker = catalog_marker
        marker = catalog_marker if catalog_marker is not None else 0x81
        self.payloads = [bytes(p) for p in payloads]
        self.fail_on_read = fail_on_read
        self.script = []
        self.calls = []            # every call made by the host, in order
        self.data_reads = []       # (entry_number, size, marker) of image-DATA bulk reads
        self.boundaries = []       # markers of per-entry 0xc0 boundary commands
        self.failed = False
        self.calls_after_failure = 0
        self.pos = 0
        s = self.script
        status = ('in', 1, STATUS)
        s += [('out', 6, 0xf0, 0), status, ('in', 4, model),
              ('out', 6, 0xa0, 0x50), status, ('out', 6, 0xa0, 0), status,
              ('out', 6, 0xf0, 0), status,
              ('out', 3, 4, marker), ('bulk', 4, model, None),
              ('out', 0xc0, 0, marker)]
        for _ in range(3):
            s += [('out', 6, 0xa0, 0), status]
        s += [('out', 6, 0x20, 0), status,
              ('out', 3, CATALOG_BYTES, marker), ('bulk', CATALOG_BYTES, catalog, None),
              ('out', 0xc0, 0, marker), ('out', 6, 0xa0, 0), status]
        if data_phase is None:
            data_phase = any(self.payloads)
        if data_phase:
            s += [('out', 0xc0, 0, 0x00), ('out', 6, 0x30, 0), status]
            first = True
            for number, payload in enumerate(self.payloads, 1):
                if not payload:
                    continue
                read_marker = 0x81 if first else 0x00
                first = False
                offset = 0
                for size in expected_chunks(len(payload)):
                    s += [('out', 3, size, read_marker),
                          ('bulk', size, payload[offset:offset + size], number)]
                    offset += size
                s.append(('out', 0xc0, 0, read_marker))
            if probe_frame is not None:
                offset = 0
                for size in expected_chunks(len(probe_frame)):
                    s += [('out', 3, size, 0x00), ('bulk', size, probe_frame[offset:offset + size], 'probe')]
                    offset += size
            s += [('out', 6, 0xa0, 0), status]

    # -- strict device interface used by palmclix --------------------------------
    def _next(self, description):
        self.calls.append(description)
        if self.failed:
            self.calls_after_failure += 1
            raise ReplayMismatch(f'Host kept talking after a USB error: {description}')
        if self.pos >= len(self.script):
            raise ReplayMismatch(f'Unexpected extra USB call {description}')
        op = self.script[self.pos]
        self.pos += 1
        return op

    def ctrl_transfer(self, bm, req, value, index, data_or_length, timeout=None):
        if bm == 0x40:
            payload = bytes(data_or_length)
            op = self._next(('out', value, index, payload.hex()))
            if req != 0x0c or len(payload) != 1 or op != ('out', value, index, payload[0]):
                raise ReplayMismatch(f'Expected {op}, host sent control OUT {req:#x} value={value:#x} '
                                     f'index={index:#x} payload={payload.hex()} at step {self.pos}')
            if value == 0xc0 and self.data_reads:
                self.boundaries.append(payload[0])
            return 1
        op = self._next(('in', value, index, data_or_length))
        if (bm, req, value, index) != (0xc0, 0x0c, 7, 0) or op[0] != 'in' or op[1] != data_or_length:
            raise ReplayMismatch(f'Expected {op}, host sent control IN {bm:#x}/{req:#x} '
                                 f'value={value:#x} size={data_or_length} at step {self.pos}')
        return op[2]

    def read(self, endpoint, size, timeout=None):
        op = self._next(('bulk', endpoint, size))
        if endpoint != 0x81 or op[0] != 'bulk' or op[1] != size:
            raise ReplayMismatch(f'Expected {op[:2]}, host read {size} bytes from {endpoint:#x} at step {self.pos}')
        if op[3] is not None and op[3] != 'probe':
            marker = self.script[self.pos - 2][3]
            self.data_reads.append((op[3], size, marker))
            if self.fail_on_read is not None and len(self.data_reads) == self.fail_on_read:
                self.failed = True
                raise FakeUSBError(5, 'Input/Output Error (simulated cable pull)')
        if op[3] == 'probe' and timeout != 2500:
            raise ReplayMismatch(f'Recovery probe read must use the 2.5 s timeout, got {timeout}')
        return op[2]

    def finished(self):
        if self.pos != len(self.script):
            raise ReplayMismatch(f'{len(self.script) - self.pos} expected USB steps were never sent; '
                                 f'next: {self.script[self.pos]}')

    # -- USBPcap export, for exercising --simulate / RecordedDevice -------------
    def write_pcap(self, path):
        """Write the expected conversation as a USBPcap capture RecordedDevice accepts."""
        header = struct.Struct('<HQIHBHHBBI')

        def packet(transfer, endpoint, incoming, data):
            body = header.pack(header.size, 0, 0, 0, 1 if incoming else 0, 1, 3, endpoint,
                               transfer, len(data)) + data
            return struct.pack('<IIII', 0, 0, len(body), len(body)) + body

        out = bytearray(struct.pack('<IHHiIII', 0xa1b2c3d4, 2, 4, 0, 0, 65535, 249))
        for _ in range(6):  # enumeration traffic RecordedDevice skips
            out += packet(2, 0x80, True, b'\x12\x01')
        for op in self.script:
            if op[0] == 'out':
                setup = struct.pack('<BBHHH', 0x40, 0x0c, op[1], op[2], 1) + bytes([op[3]])
                out += packet(2, 0x00, False, setup) + packet(2, 0x80, True, b'')
            elif op[0] == 'in':
                setup = struct.pack('<BBHHH', 0xc0, 0x0c, 7, 0, op[1])
                out += packet(2, 0x80, False, setup) + packet(2, 0x80, True, op[2])
            else:
                out += packet(3, 0x81, False, b'') + packet(3, 0x81, True, op[2])
        with open(path, 'wb') as handle:
            handle.write(out)
