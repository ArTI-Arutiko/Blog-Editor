"""Exercise the source editor without creating windows or changing real settings."""
import tempfile
import unittest

from mod_dialogs import _changes, _create, _decode, _external_path, _read, _save, _workspace
from mod_store import ModError, ModStore, generate_key, sign, update_hashes, verify
from mod_worker import trial


class ModEditorTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.store = ModStore(home.name)
        self.root = self.store.mods

    def test_new_template_and_trial(self):
        folder = _create(self.root, 'my.notes')
        self.assertEqual(verify(folder)['id'], 'my.notes')
        self.assertEqual(verify(folder)['dependencies'], '*')
        result = self.store.test(folder, trial, lambda _: True)
        self.assertEqual(result['tasks'][0]['path'], '我的工具/my.notes/统计文章')
        self.assertEqual(result['tasks'][0]['options'][0]['default'], '.md')
        self.assertEqual(self.store.active(), {})
        with self.assertRaises(FileExistsError):
            _create(self.root, 'my.notes')

    def test_review_includes_all_dependent_ids_and_requires_current_rows(self):
        rows = {str(i): {'name': '模组', 'version': '1.0.0'} for i in range(80)}
        selected = ['1', '3']
        adding = list(_changes(rows, selected, selected, False))
        self.assertEqual(len(adding), 1)
        self.assertEqual(len(adding[0][1]), 2)
        direct, dependent = list(_changes(rows, selected, list(rows), True))
        self.assertIn('手动选择', direct[0])
        self.assertIn('连带删除', dependent[0])
        self.assertEqual(len(dependent[1]), 78)
        ids = [text.split()[0] for text in direct[1] + dependent[1]]
        self.assertCountEqual(ids, rows)
        with self.assertRaises(ValueError):
            list(_changes(rows, selected, ['1', '3', 'gone'], True))
        with self.assertRaises(ValueError):
            list(_changes(rows, selected, ['1'], True))

    def test_only_independent_source_packages(self):
        for bad in ('', '..', '../hello', 'a:b', 'folder/sub', r'foo\bar', 'a b'):
            with self.subTest(identifier=bad), self.assertRaises(ValueError):
                _create(self.root, bad)
        for bad in ('../example.eft', 'a.eft/nested.eft', 'a.EMD/nested.eft', 'a.edc/nested.emd', 'a.unknown'):
            with self.subTest(folder=bad), self.assertRaises(ValueError):
                _workspace(self.root, self.root / bad)
        with self.assertRaises(ValueError):
            _workspace(self.root, self.store.home / 'InstalledMods/x.eft')
        folder = self.root / '我的模组/工具/Example.eft'
        self.assertEqual(_workspace(self.root, folder), folder)
        for bad in (self.root / 'key.pem', self.store.home / 'InstalledMods/x.zip',
                    self.store.home / 'external.eft/key.pem'):
            with self.subTest(destination=bad), self.assertRaises(ValueError):
                _external_path(self.root, bad)
        self.assertEqual(_external_path(self.root, self.store.home / 'key.pem'),
                         self.store.home / 'key.pem')

    def test_preserve_signed_bytes_and_detect_external_changes(self):
        folder = _create(self.root, 'example')
        script = folder / 'format.py'
        script.write_bytes(b'\xef\xbb\xbf' + script.read_bytes().replace(b'\n', b'\r\n'))
        update_hashes(folder)
        key = self.store.home / 'private.pem'
        generate_key(key)
        sign(folder, key)
        original = _read(folder)
        fields = {name: _decode(data) for name, data in original.items()}
        _save(folder, original, fields)
        self.assertEqual(original, _read(folder))
        self.assertTrue(verify(folder)['fingerprint'])
        fields['format.py'] += '\n# 新增说明\n'
        _save(folder, original, fields)
        with self.assertRaises(ModError):
            verify(folder)
        with self.assertRaisesRegex(ValueError, '窗口外'):
            _save(folder, original, fields)
        self.assertEqual(script.read_text('utf-8'), fields['format.py'])
