"""USB recordings for the replay tests.

The author's two Windows XP recordings (reference_capture.pcap: ten photos;
tests/fixtures/seven_photo_capture.pcap: seven photos after a power loss)
contain personal photos and are not part of the public repository. When a
checkout has them, recording() returns them. Otherwise it returns the
synthetic stand-in with the same public catalog, written by
tools/make_synthetic_captures.py, so every test also runs publicly.
"""
import atexit
import pathlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from make_synthetic_captures import write_capture  # noqa: E402

PRIVATE = {'ten': ROOT / 'reference_capture.pcap',
           'seven': ROOT / 'tests' / 'fixtures' / 'seven_photo_capture.pcap'}
_folder = None


def is_private(name):
    """True when the author's own recording `name` is present in this checkout."""
    return PRIVATE[name].exists()


def recording(name):
    """Path of the 'ten' or 'seven' recording: the private one if present, else synthetic."""
    if is_private(name):
        return PRIVATE[name]
    global _folder
    if _folder is None:
        _folder = pathlib.Path(tempfile.mkdtemp(prefix='palmclix-synthetic-'))
        atexit.register(shutil.rmtree, _folder, True)
    path = _folder / f'{name}.pcap'
    if not path.exists():
        write_capture(name, path)
    return path
