"""Release-candidate checks; run entirely offline, no camera USB commands."""
import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
from palmclix import APP_VERSION, RecordedDevice, ProtocolError, main, parse_catalog, transfer
from recordings import recording  # noqa: E402

EVENT_KEYS = {'metadata': {'model_id'},
              'catalog': {'entries', 'photos', 'skipped_slots', 'unsupported_stop', 'total_bytes', 'markers'},
              'stage': {'stage'},
              'chunk': {'entry', 'total_entries', 'completed_bytes', 'total_bytes'},
              'transfer': {'index', 'total'},
              'photo': {'index', 'total', 'id'},
              'warning': {'message'},
              'done': {'photos', 'entries', 'output'},
              'error': {'message'}}


def parse_events(text):
    return [json.loads(line[len('PALMCLIX_EVENT '):]) for line in text.splitlines()
            if line.startswith('PALMCLIX_EVENT ')]


class ReleaseCandidateTests(unittest.TestCase):
    def simulate(self, capture, skipped):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder) / 'new_import'
            with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()) as err:
                code = main(['--simulate', str(capture), '--json-progress', '--output', str(root)])
            self.assertEqual(code, 0, err.getvalue())
            self.assertIn('PASS: Full USB transfer sequence matches recorded XP session.', err.getvalue())
            messages = parse_events(output.getvalue())
            for message in messages:
                self.assertEqual(set(message) - {'event'}, EVENT_KEYS[message['event']], message)
            catalog = next(m for m in messages if m['event'] == 'catalog')
            total = catalog['entries']
            self.assertEqual(catalog, {'event': 'catalog', 'entries': total, 'photos': total,
                                       'skipped_slots': skipped, 'unsupported_stop': False,
                                       'total_bytes': total * 307200, 'markers': ['0x56'] * total})
            self.assertEqual(messages[0], {'event': 'metadata', 'model_id': '09 05 01 19'})
            chunks = [m for m in messages if m['event'] == 'chunk']
            self.assertEqual(len(chunks), total * 10)
            sizes = ([32768] * 9 + [12288]) * total
            self.assertEqual([m['completed_bytes'] for m in chunks],
                             [sum(sizes[:i + 1]) for i in range(len(sizes))])
            self.assertEqual([m['entry'] for m in chunks], [i // 10 + 1 for i in range(total * 10)])
            stages = [m['stage'] for m in messages if m['event'] == 'stage']
            self.assertEqual(stages, ['transfer', 'decode'])
            self.assertEqual([m['index'] for m in messages if m['event'] == 'transfer'], list(range(1, total + 1)))
            photos = [m for m in messages if m['event'] == 'photo']
            self.assertEqual([(m['index'], m['total'], m['id']) for m in photos],
                             [(i, total, f'P{i:03d}') for i in range(1, total + 1)])
            self.assertEqual(len([m for m in messages if m['event'] == 'warning']), skipped)
            self.assertEqual(messages[-1], {'event': 'done', 'photos': total, 'entries': total,
                                            'output': str(root)})
            manifest = json.loads((root / 'manifest.json').read_text())
            self.assertEqual((manifest['schema'], manifest['app_version']), ('palmclix-session/2', APP_VERSION))
            self.assertEqual(len(manifest['photos']), total)
            self.assertEqual(len(list((root / 'photos').glob('*.png'))), total * 2)
            # compare real entry names: APFS is case-insensitive, so Path('Photos').exists()
            # would be true merely because photos/ exists
            self.assertEqual(sorted(p.name for p in root.iterdir()),
                             ['catalog.bin', 'entries', 'manifest.json', 'photos'])
            return total

    def test_ten_photo_json_progress(self):
        self.assertEqual(self.simulate(recording('ten'), 0), 10)

    def test_seven_photo_json_progress(self):
        self.assertEqual(self.simulate(recording('seven'), 1), 7)

    def test_previous_import_not_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            destination = pathlib.Path(folder) / 'import'
            destination.mkdir()
            precious = destination / 'PalmClix_01.png'
            precious.write_bytes(b'MY-ORIGINAL')
            device = RecordedDevice(recording('ten'))
            with self.assertRaisesRegex(ProtocolError, 'not empty'):
                transfer(device, 'auto', destination)
            self.assertEqual(device.pos, 0)          # refused before any USB command
            self.assertEqual(precious.read_bytes(), b'MY-ORIGINAL')
            self.assertEqual(sorted(p.name for p in destination.iterdir()), ['PalmClix_01.png'])
            with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                code = main(['--simulate', str(recording('ten')), '--json-progress',
                             '--output', str(destination)])
            self.assertEqual(code, 1)
            events = parse_events(out.getvalue())
            self.assertEqual([e['event'] for e in events], ['error'])
            self.assertIn('not empty', events[0]['message'])
            self.assertEqual(precious.read_bytes(), b'MY-ORIGINAL')

    def test_unknown_catalog_type_is_skipped_not_read(self):
        # 1.0 refused the whole camera here; the original software skips the slot.
        data = bytearray((ROOT / 'tests/fixtures/after_power_loss_catalog.bin').read_bytes())
        data[16] = 0x7e
        plan = parse_catalog(bytes(data))
        self.assertEqual([s['slot'] for s in plan.skipped_slots], [1, 2])
        self.assertEqual([e['catalog_slot'] for e in plan], list(range(3, 9)))

    def test_removed_1_0_options_are_rejected(self):
        # --output keeps any session out of the checkout, should the option ever be accepted
        with tempfile.TemporaryDirectory() as temporary:
            for option in (['--format', 'png'], ['--profile', 'legacy']):
                with self.subTest(option=option), self.assertRaises(SystemExit), \
                        contextlib.redirect_stderr(io.StringIO()):
                    main(['--simulate', str(recording('ten')), '--output', str(pathlib.Path(temporary) / 'session'),
                          *option])

    def test_catalog_and_forensics_modes(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(['--catalog', str(ROOT / 'tests/fixtures/after_power_loss_catalog.bin')]), 0)
        text = out.getvalue()
        self.assertIn('8 records; 7 entries to download (7 photos, 2150400 bytes)', text)
        self.assertIn('catalog slot 1: marker 0x01 skipped', text)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(['--forensics', str(ROOT / 'tests/fixtures/after_power_loss_catalog.bin')]), 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report['download_plan']['photos'], 7)


if __name__ == '__main__':
    unittest.main()
