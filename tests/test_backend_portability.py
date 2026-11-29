"""Windows portability of the shared Python backend, checked on any platform.

The Windows helper is built with Python 3.12, which has neither fcntl nor
os.fchmod there, and its PyInstaller bundle carries libusb-1.0.dll instead of
libusb-1.0.0.dylib. These tests take those differences into account by
patching, so a macOS or Linux run covers the Windows code paths as well.
"""
import contextlib
import io
import json
import os
import pathlib
import stat
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import palmclix  # noqa: E402
from palmclix import ProtocolError, bundled_libusb_backend, main  # noqa: E402
from recordings import recording  # noqa: E402


@contextlib.contextmanager
def without_fchmod():
    """Remove os.fchmod for the duration, as on Windows before Python 3.13."""
    saved = getattr(os, 'fchmod', None)
    if saved is not None:
        del os.fchmod
    try:
        yield
    finally:
        if saved is not None:
            os.fchmod = saved


class FakeMsvcrt:
    """Byte-range locking like msvcrt.locking: a second lock on the same file fails."""
    LK_UNLCK, LK_NBLCK = 0, 2

    def __init__(self):
        self.calls = []
        self.locked = set()

    def locking(self, fd, mode, nbytes):
        self.calls.append((mode, nbytes))
        key = os.fstat(fd).st_ino
        if mode == self.LK_NBLCK:
            if key in self.locked:
                raise PermissionError(13, 'Permission denied')
            self.locked.add(key)
        elif mode == self.LK_UNLCK:
            self.locked.discard(key)


class BundledLibusbTests(unittest.TestCase):
    def packaged(self, os_name, *files):
        """Pretend to run inside a PyInstaller bundle holding `files` on an `os_name` system."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        bundle = pathlib.Path(temporary.name)
        for name in files:
            (bundle / name).write_bytes(b'')
        for patcher in (patch.object(sys, '_MEIPASS', str(bundle), create=True),
                        patch.object(palmclix, 'os', SimpleNamespace(name=os_name))):
            patcher.start()
            self.addCleanup(patcher.stop)
        return bundle

    def loaded_library(self):
        """The library path bundled_libusb_backend() hands to PyUSB."""
        import usb.backend.libusb1
        seen = []

        def get_backend(find_library):
            seen.append(find_library('usb-1.0'))
            return 'backend'

        with patch.object(usb.backend.libusb1, 'get_backend', get_backend):
            self.assertEqual(bundled_libusb_backend(), 'backend')
        return pathlib.Path(seen[0])

    def test_windows_helper_loads_the_bundled_dll(self):
        bundle = self.packaged('nt', 'libusb-1.0.dll', 'libusb-1.0.0.dylib')
        self.assertEqual(self.loaded_library(), bundle / 'libusb-1.0.dll')

    def test_windows_helper_names_the_missing_dll(self):
        self.packaged('nt', 'libusb-1.0.0.dylib')
        with self.assertRaisesRegex(ProtocolError, r'missing its bundled libusb-1\.0\.dll; please rebuild'):
            bundled_libusb_backend()

    def test_mac_helper_loads_the_bundled_dylib(self):
        bundle = self.packaged('posix', 'libusb-1.0.dll', 'libusb-1.0.0.dylib')
        self.assertEqual(self.loaded_library(), bundle / 'libusb-1.0.0.dylib')

    def test_mac_helper_names_the_missing_dylib(self):
        self.packaged('posix', 'libusb-1.0.dll')
        with self.assertRaisesRegex(ProtocolError, r'missing its bundled libusb-1\.0\.0\.dylib'):
            bundled_libusb_backend()

    def test_camera_not_found_explains_the_windows_driver(self):
        self.assertIn('Zadig', palmclix.ZADIG_HINT)
        self.assertIn('WinUSB', palmclix.ZADIG_HINT)


class CameraNotFoundTests(unittest.TestCase):
    """Every USB entry point names the Windows driver fix when libusb sees no camera.

    PyUSB's device search is replaced by one that finds nothing, and no libusb
    backend is loaded, so no USB device or library is touched.
    """

    def setUp(self):
        import usb.core
        self.searches = []

        def find(**criteria):
            self.searches.append(criteria)
            return None

        for patcher in (patch.object(usb.core, 'find', find),
                        patch.object(palmclix, 'bundled_libusb_backend', lambda: None)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def assert_searched_for_the_camera(self):
        self.assertTrue(self.searches)
        for criteria in self.searches:
            self.assertEqual((criteria['idVendor'], criteria['idProduct']), (0x2770, 0x9120))

    def test_open_camera_names_the_driver_fix(self):
        with self.assertRaises(ProtocolError) as raised:
            palmclix.open_camera()
        self.assertIn(palmclix.ZADIG_HINT, str(raised.exception))
        self.assert_searched_for_the_camera()

    def test_usb_status_and_prepare_name_the_driver_fix(self):
        for prepare in (False, True):
            with self.subTest(prepare=prepare), self.assertRaises(ProtocolError) as raised, \
                    contextlib.redirect_stdout(io.StringIO()):
                palmclix.usb_status(prepare=prepare)
            self.assertIn(palmclix.ZADIG_HINT, str(raised.exception))
        self.assert_searched_for_the_camera()

    def test_inspect_device_names_the_driver_fix(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(palmclix.inspect_device(), 1)
        self.assertIn(palmclix.ZADIG_HINT, out.getvalue())
        self.assert_searched_for_the_camera()


class AtomicWriteWithoutFchmodTests(unittest.TestCase):
    def test_atomic_write_without_fchmod(self):
        with tempfile.TemporaryDirectory() as temporary, without_fchmod():
            self.assertFalse(hasattr(os, 'fchmod'))
            target = pathlib.Path(temporary) / 'manifest.json'
            palmclix._atomic_write(target, lambda handle: handle.write(b'{"complete": true}'))
            self.assertEqual(target.read_bytes(), b'{"complete": true}')
            self.assertEqual([p.name for p in pathlib.Path(temporary).iterdir()], ['manifest.json'])

    @unittest.skipIf(os.name == 'nt' or not hasattr(os, 'fchmod'), 'file modes apply where os.fchmod sets them')
    def test_atomic_write_keeps_readable_mode_where_fchmod_exists(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = pathlib.Path(temporary) / 'P001_hq.png'
            palmclix._atomic_write(target, lambda handle: handle.write(b'png'))
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)

    def test_replay_without_fchmod_saves_every_photo(self):
        with tempfile.TemporaryDirectory() as temporary, without_fchmod():
            session = pathlib.Path(temporary) / 'session'
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                code = main(['--simulate', str(recording('seven')), '--json-progress', '--output', str(session)])
            self.assertEqual(code, 0, err.getvalue())
            manifest = json.loads((session / 'manifest.json').read_text())
            self.assertTrue(manifest['complete'])
            self.assertEqual(manifest['decode_failures'], [])
            self.assertEqual(len(manifest['photos']), 7)
            self.assertEqual(len(list((session / 'photos').glob('P*_hq.png'))), 7)
            self.assertEqual(len(list((session / 'photos').glob('P*_hs.png'))), 7)


class CameraLockWithoutFcntlTests(unittest.TestCase):
    def test_camera_lock_uses_msvcrt_without_fcntl(self):
        fake = FakeMsvcrt()
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(pathlib.Path, 'home', classmethod(lambda cls: pathlib.Path(temporary))), \
                patch.object(palmclix, 'fcntl', None), \
                patch.object(palmclix, 'msvcrt', fake, create=True):
            with palmclix.camera_single_instance_lock():
                with self.assertRaisesRegex(ProtocolError, 'Another PalmClix camera session is running'):
                    with palmclix.camera_single_instance_lock():
                        pass
            with palmclix.camera_single_instance_lock():   # released after the first session
                pass
            self.assertTrue((pathlib.Path(temporary) / '.cache' / 'PalmClix' / 'camera.lock').is_file())
        lock, unlock = (FakeMsvcrt.LK_NBLCK, 1), (FakeMsvcrt.LK_UNLCK, 1)
        self.assertEqual(fake.calls, [lock, lock, unlock, lock, unlock])
        self.assertEqual(fake.locked, set())


if __name__ == '__main__':
    unittest.main()
