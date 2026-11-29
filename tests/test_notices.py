"""The notices both apps ship refer only to licence files that exist, and name every one."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
REFERENCE = re.compile(r'LICENSES/([A-Za-z0-9._-]+\.txt)')
SOURCES = ('NOTICE.md', 'README.md', 'bayer_demosaic.py', 'sq905_decompress.py', 'tests/sq905_encoder.py')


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


if __name__ == '__main__':
    unittest.main()
