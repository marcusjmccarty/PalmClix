"""The notices both apps ship refer only to licence files that exist, and name every one;
LICENSES/Python-incorporated-software.txt has a part for each Python the builds bundle."""
import contextlib
import io
import os
import pathlib
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT / 'tools') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tools'))

import collect_licenses  # noqa: E402

REFERENCE = re.compile(r'LICENSES/([A-Za-z0-9._-]+\.txt)')
SOURCES = ('NOTICE.md', 'README.md', 'bayer_demosaic.py', 'sq905_decompress.py', 'tests/sq905_encoder.py')
PYTHON_NOTICES = ROOT / 'LICENSES' / 'Python-incorporated-software.txt'
PART = re.compile(r"^Part \d+\. Python (\d+\.\d+), in the (?:macOS|Windows) app\n"
                  r"From Doc/license\.rst at CPython's v(\d+\.\d+\.\d+) tag:\n"
                  r"https://github\.com/python/cpython/blob/v(\S+)/Doc/license\.rst$", re.MULTILINE)


class NoticeTests(unittest.TestCase):
    def test_referenced_licence_files_exist(self):
        referenced = {}
        for source in SOURCES:
            for name in REFERENCE.findall((ROOT / source).read_text(encoding='utf-8')):
                referenced.setdefault(name, source)
        self.assertTrue({'LGPL-2.1.txt', 'OpenCV-demosaicing.txt', 'Apache-2.0.txt',
                         'Python-incorporated-software.txt'} <= set(referenced))
        for name, source in sorted(referenced.items()):
            with self.subTest(name=name):
                self.assertTrue((ROOT / 'LICENSES' / name).is_file(), f'{source} refers to LICENSES/{name}')

    def test_notice_names_every_licence_file(self):
        notice = (ROOT / 'NOTICE.md').read_text(encoding='utf-8')
        for path in sorted((ROOT / 'LICENSES').glob('*.txt')):
            with self.subTest(name=path.name):
                self.assertIn(f'LICENSES/{path.name}', notice)


class PythonNoticeTests(unittest.TestCase):
    """Both builds run tools/collect_licenses.py --python-notices with the Python they bundle."""

    def test_each_part_names_the_release_its_section_comes_from(self):
        text = PYTHON_NOTICES.read_text(encoding='utf-8')
        header = text.split('=' * 80, 1)[0]
        parts = PART.findall(text)
        self.assertTrue(parts)
        for minor, tag, linked in parts:
            with self.subTest(tag=tag):
                self.assertEqual(tag.rsplit('.', 1)[0], minor)
                self.assertEqual(linked, tag)
                self.assertIn(f'Python {minor} (the section as of {tag})', header)
        tags = collect_licenses.python_notice_tags(text)
        self.assertEqual([collect_licenses.dotted(tag) for tag in tags], [tag for _, tag, _ in parts])
        self.assertEqual(len({tag[:2] for tag in tags}), len(tags))     # one part per minor version

    def test_the_python_of_the_windows_build_has_a_part(self):
        # The workflow sets it; the Mac build's is the runner's python3, which only the build sees.
        workflow = (ROOT / '.github' / 'workflows' / 'build.yml').read_text(encoding='utf-8')
        job = re.search(r'^  windows:\n(.*?)^  \S', workflow, re.MULTILINE | re.DOTALL).group(1)
        minor = tuple(int(number) for number in re.search(r'python-version: "(\d+)\.(\d+)"', job).groups())
        tags = collect_licenses.python_notice_tags(PYTHON_NOTICES.read_text(encoding='utf-8'))
        self.assertIn(minor, {tag[:2] for tag in tags})

    def test_status_of_a_bundled_python(self):
        text = "From Doc/license.rst at CPython's v3.15.2 tag:\nFrom Doc/license.rst at CPython's v3.12.10 tag:\n"
        status = collect_licenses.python_notices_status
        self.assertEqual(status((3, 15, 2), text), ('same', (3, 15, 2)))
        self.assertEqual(status((3, 12, 10, 'final', 0), text), ('same', (3, 12, 10)))   # as sys.version_info
        self.assertEqual(status((3, 15, 3), text), ('other release', (3, 15, 2)))
        self.assertEqual(status((3, 16, 0), text), ('missing', None))
        self.assertEqual(status((3, 1, 5), text), ('missing', None))
        self.assertEqual(status((3, 15, 2), ''), ('missing', None))

    def test_only_a_ci_build_stops_without_a_part_for_its_python(self):
        check = collect_licenses.check_python_notices
        with tempfile.TemporaryDirectory(prefix='palmclix-notices-test-') as folder:
            notices = pathlib.Path(folder) / 'Python-incorporated-software.txt'
            notices.write_text("From Doc/license.rst at CPython's v3.15.2 tag:\n", encoding='utf-8')
            with mock.patch.dict(os.environ, {'CI': 'true', 'GITHUB_ACTIONS': 'true'}):
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    check(notices, (3, 15, 2))
                self.assertEqual(out.getvalue(), '  Python-incorporated-software.txt: the notices of Python 3.15.2\n')
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    check(notices, (3, 15, 3))                    # another 3.15 release: a warning
                self.assertTrue(out.getvalue().startswith('::warning title=Python notices::'), out.getvalue())
                self.assertIn('from the v3.15.2 tag, and this build bundles Python 3.15.3', out.getvalue())
                with self.assertRaises(SystemExit) as stop, contextlib.redirect_stdout(io.StringIO()) as out:
                    check(notices, (3, 16, 0))                    # another minor version: CI stops
                self.assertIn('has no notices for Python 3.16, and this build bundles Python 3.16.0 '
                              '(the file has those of 3.15.2)', str(stop.exception.code))
                self.assertTrue(out.getvalue().startswith('::error title=Python notices::'), out.getvalue())
                with self.assertRaises(SystemExit) as stop:
                    check(pathlib.Path(folder) / 'none.txt', (3, 15, 2))
                self.assertIn('none.txt is missing', str(stop.exception.code))
            with mock.patch.dict(os.environ, {'CI': '', 'GITHUB_ACTIONS': ''}), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                check(notices, (3, 16, 0))                        # outside CI: a warning only
            self.assertTrue(out.getvalue().startswith('  Warning: Python-incorporated-software.txt has no notices '
                                                      'for Python 3.16'), out.getvalue())
            self.assertIn('A CI build stops here.', out.getvalue())

    def test_the_mac_build_checks_the_notices(self):
        # The Windows build does through build_checks.py licenses (tests/test_windows_app.py).
        script = (ROOT / 'build_app.sh').read_text(encoding='utf-8')
        self.assertIn('--python-notices "$ROOT/LICENSES/Python-incorporated-software.txt"', script)


if __name__ == '__main__':
    unittest.main()
