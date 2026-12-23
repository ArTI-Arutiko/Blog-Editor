import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
from zipfile import ZipFile

from mod_store import ModStore, ModError, dependencies, generate_key, sign, package, scan, update_hashes, verify


class ModStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.key = self.home / 'private.pem'
        self.store = ModStore(self.home)
        self.trial = Mock(return_value={'tasks': [{'owner': 'a', 'path': '示例/操作'}], 'hooks': []})
        self.approve = Mock(return_value=True)
        self.host = self.home / 'src/app.py'
        self.host.parent.mkdir()
        self.host.write_text('print(1)')
        # Limit host-change tests to this fixture even during active source edits.
        source = patch('mod_store.__file__', str(self.host))
        source.start()
        self.addCleanup(source.stop)

    def create(self, mid='a', **fields):
        folder = self.store.mods / '上层目录/任意层级' / (mid + '.eft')
        folder.mkdir(parents=True)
        (folder / 'format.py').write_text('raise AssertionError("do not import")')
        (folder / 'sub').mkdir()
        (folder / 'sub/模板.md').write_bytes(b'hello')
        meta = dict(id=mid, name='测试', version='1.2.3', manifest_version=1, api_version=1,
                    author=['作者'], dependencies='*')
        meta.update(fields)
        (folder / 'manifest.json').write_text(json.dumps(meta))
        update_hashes(folder)
        return folder

    def install(self):
        return self.store.install(self.trial, self.approve)

    def test_discovery_boundaries_and_no_startup_scan(self):
        self.assertEqual(scan(self.store.mods), [])
        with self.assertRaisesRegex(ModError, '没有找到'):
            self.install()
        mod = self.create()
        (mod / 'unrelated.eft').mkdir()
        (self.store.mods / 'other.emd/ignored.eft').mkdir(parents=True)
        (self.store.mods / 'style.edc/ignored.emd').mkdir(parents=True)
        self.assertEqual(set(scan(self.store.mods)), {mod, self.store.mods / 'other.emd',
                                                     self.store.mods / 'style.edc'})
        (mod / 'manifest.json').unlink()
        with patch('mod_store.scan', side_effect=AssertionError()):
            self.assertEqual(self.store.active(), {})
        with self.assertRaisesRegex(ModError, '缺少 manifest.json'):
            self.install()
        self.approve.assert_not_called()
        self.trial.assert_not_called()

    def test_metadata_and_manifest_duplicate(self):
        manifest = self.create() / 'manifest.json'
        valid = manifest.read_text(encoding='utf8')
        for obj in ({'id': 'a/b'}, {'author': []}, {'name': ''}, {'manifest_version': True},
                    {'version': '$'}, {'api_version': 2}, {'editor_version': '>=9'},
                    {'dependencies': ['x']}, {'conflicts': {}}, {'integrity': {}}):
            with self.subTest(obj=obj), self.assertRaises(ModError):
                manifest.write_text(json.dumps(dict(json.loads(valid), **obj)), encoding='utf8')
                verify(manifest.parent)
        manifest.write_text('{"name":"two",' + valid[1:], encoding='utf8')
        with self.assertRaisesRegex(ModError, '重复'):
            verify(manifest.parent)

    def test_exact_inventory_and_traversal(self):
        mod = self.create()
        manifest = mod / 'manifest.json'
        data = verify(mod)
        self.assertEqual(set(data['integrity']['files']), {'sub/模板.md', 'format.py'})
        bad = json.loads(manifest.read_text(encoding='utf8'))
        bad['integrity']['files']['../escape'] = '0' * 64
        manifest.write_text(json.dumps(bad))
        with self.assertRaisesRegex(ModError, 'escape'):
            verify(mod)
        update_hashes(mod)
        (mod / 'extra.py').write_text('pass')
        with self.assertRaisesRegex(ModError, 'extra.py'):
            self.install()
        update_hashes(mod)
        (mod / 'extra.py').unlink()
        with self.assertRaisesRegex(ModError, 'extra.py'):
            self.install()
        (mod / 'extra.py').write_text('edited')
        with self.assertRaisesRegex(ModError, 'extra.py'):
            self.install()
        self.trial.assert_not_called()

    def test_no_links(self):
        mod = self.create()
        try:
            os.link(mod / 'format.py', mod / 'second.py')
        except OSError as error:
            self.skipTest(f'无法创建硬链接：{error}')
        with self.assertRaisesRegex(ModError, '链接'):
            update_hashes(mod)

    def test_sign_and_export(self):
        mod = self.create()
        fingerprint = generate_key(self.key)
        with self.assertRaises(FileExistsError):
            generate_key(self.key)
        with self.assertRaises(ModError):
            generate_key(mod / 'unsafe.pem')
        self.assertEqual(sign(mod, self.key), fingerprint)
        self.assertEqual(verify(mod)['fingerprint'], fingerprint)
        archive = self.home / 'a.zip'
        package(mod, archive)
        with ZipFile(archive) as output:
            self.assertEqual(set(output.namelist()), {'a.eft/' + name for name in (
                'manifest.json', 'manifest.sig', 'format.py', 'sub/模板.md')})
        with self.assertRaises(FileExistsError):
            package(mod, archive)
        with self.assertRaises(ModError):
            package(mod, mod / 'archive.zip')
        (mod / 'format.py').write_text('pass')
        update_hashes(mod)
        with self.assertRaisesRegex(ModError, '签名校验失败'):
            self.install()
        self.approve.assert_not_called()
        sign(mod, self.key)
        (mod / 'manifest.sig').write_text('{}')
        with self.assertRaisesRegex(ModError, '签名校验失败'):
            self.install()
        self.trial.assert_not_called()

    def test_trust_and_pin(self):
        mod = self.create()
        fingerprint = generate_key(self.key)
        sign(mod, self.key)
        self.approve.return_value = False
        with self.assertRaisesRegex(ModError, '未授权'):
            self.install()
        self.trial.assert_not_called()
        self.assertFalse(self.store.current.exists())
        self.approve.return_value = True
        self.store.test(mod, self.trial, self.approve)
        self.assertFalse(self.store.current.exists())
        self.approve.reset_mock()
        self.install()
        self.assertEqual(self.store.available(), [])
        self.store.remove(['a'], confirmed=['a'])
        self.install()
        self.assertEqual(self.approve.call_count, 1)
        self.assertEqual(self.approve.call_args.args[0]['fingerprint'], fingerprint)
        self.store.remove(['a'], confirmed=['a'])
        (mod / 'manifest.sig').unlink()
        with self.assertRaisesRegex(ModError, '签名'):
            self.install()
        other = self.home / 'other.pem'
        generate_key(other)
        sign(mod, other)
        with self.assertRaisesRegex(ModError, '签名'):
            self.install()
        self.assertEqual(self.store.installed(), [])
        self.store.rollback()
        self.assertEqual(self.store.installed()[0]['fingerprint'], fingerprint)

    def test_export_refuses_accidentally_copied_key(self):
        mod = self.create()
        generate_key(self.key)
        (mod / 'sub/renamed.txt').write_bytes(self.key.read_bytes())
        update_hashes(mod)
        archive = self.home / 'unsafe.zip'
        with self.assertRaisesRegex(ModError, '私钥'):
            package(mod, archive)
        self.assertFalse(archive.exists())

    def test_batch_validation_before_approval(self):
        first = self.create('one', dependencies={'two': '>=1.0'})
        with self.assertRaisesRegex(ModError, 'one.*two'):
            self.install()
        sec = self.create('two', conflicts=['one'])
        with self.assertRaisesRegex(ModError, 'two.*one'):
            self.install()
        meta = sec / 'manifest.json'
        raw = json.loads(meta.read_text(encoding='utf8'))
        for changes, message in [({'version': '0.5'}, 'one.*two'), ({'id': 'one'}, 'id 冲突'),
                                 ({'dependencies': {'one': ''}}, '循环依赖')]:
            meta.write_text(json.dumps(dict(raw, conflicts=[], **changes)))
            with self.assertRaisesRegex(ModError, message):
                self.install()
        self.approve.assert_not_called()
        self.trial.assert_not_called()
        meta.write_text(json.dumps(dict(raw, conflicts=[])))
        self.install()
        self.assertEqual(self.trial.call_args.args[0], self.store.folders())
        self.assertEqual([item['id'] for item in self.store.installed()], ['two', 'one'])
        self.assertNotIn(first, self.store.folders())

    def test_catalog_and_files_independent_of_sources(self):
        mod = self.create()
        self.assertEqual(self.install(), self.trial.return_value)
        (mod / 'format.py').write_text('elsewhere')
        reloaded = ModStore(self.home)
        self.assertEqual(reloaded.active(), self.trial.return_value)
        folder, = reloaded.folders()
        self.assertNotEqual((folder / 'format.py').read_text(), 'elsewhere')
        (folder / 'extra.txt').write_bytes(b'new')
        with self.assertRaisesRegex(ModError, '改动'):
            reloaded.folders()
        (folder.parent / 'index.json').write_bytes(b'{}')
        with self.assertRaisesRegex(ModError, '哈希'):
            reloaded.active()

    def test_failed_registration_preserves_snapshot(self):
        self.create()
        self.install()
        expected = self.store.current.read_bytes()
        self.create('new')
        self.trial.side_effect = RuntimeError('register failed')
        with self.assertRaisesRegex(RuntimeError, 'register failed'):
            self.install()
        self.assertEqual(self.store.current.read_bytes(), expected)
        self.assertEqual(len(list(self.store.versions.iterdir())), 1)
        self.assertEqual(self.store.active(), self.trial.return_value)

    def test_staging_changed_during_confirmation_never_runs(self):
        self.create()

        def alter(_):
            next(self.store.versions.glob('*/0.eft/format.py')).write_text('pass')
            return True

        self.approve.side_effect = alter
        with self.assertRaisesRegex(ModError, '改动'):
            self.install()
        self.trial.assert_not_called()
        self.assertFalse(self.store.current.exists())

    def test_registration_must_not_alter_files_or_program(self):
        self.create()
        self.install()
        expected = self.store.current.read_bytes()
        self.create('new')

        def modify(folders):
            (folders[0] / 'format.py').write_text('other')
            update_hashes(folders[0])
            return {}

        self.trial.side_effect = modify
        with self.assertRaisesRegex(ModError, '改动'):
            self.install()
        self.assertEqual(self.store.current.read_bytes(), expected)

        for path in (self.host, self.home / 'Editor.exe'):
            self.trial.side_effect = lambda _: path.write_text('changed')
            with self.assertRaisesRegex(ModError, '本体'):
                self.install()
            self.assertEqual(self.store.current.read_bytes(), expected)

    def test_disable_and_rollback(self):
        self.create()
        first = self.install()
        self.create('new')
        self.trial.return_value = {'tasks': ['修改']}
        second = self.install()
        self.assertEqual(self.approve.call_count, 2)
        self.assertEqual(self.store.rollback(), first)
        self.assertEqual(self.store.rollback(), second)
        self.store.disable()
        self.assertEqual(self.store.active(), {})
        self.assertEqual(self.store.folders(), [])
        self.assertEqual(self.store.rollback(), second)
        with self.assertRaises(ModError):
            self.store.rollback()

    def test_legacy_suffixed_folders_and_switchable_menus(self):
        from hashlib import sha256
        self.create()
        legacy = self.install()
        # Emulate an old record before suffixes and feature selections were saved.
        state = json.loads(self.store.current.read_bytes())
        index = self.store.folders()[0].parent / 'index.json'
        data = json.loads(index.read_bytes())
        data['records'][0].pop('suffix')
        index.write_bytes(json.dumps(data).encode())
        state['active']['sha256'] = sha256(index.read_bytes()).hexdigest()
        self.store.current.write_bytes(json.dumps(state).encode())
        original = self.store.current.read_bytes()
        old = self.store.management()
        self.assertEqual(old['providers']['task:示例/操作'], ['a'])
        self.assertEqual(original, self.store.current.read_bytes())
        result = self.store.configure(disabled=['a'], expected=old)
        self.assertFalse(result['tasks'])
        self.assertEqual(self.store.rollback(), legacy)
        self.assertEqual(self.store.folders()[0].suffix, '.eft')

    def test_available_ignores_installed_sources_and_add_is_incremental(self):
        old = self.create('old')
        self.install()
        self.assertFalse(self.store.available())
        self.create('next', dependencies={'old': '*'})
        self.create('later')
        (old / 'format.py').write_text('unfinished edit')
        self.assertEqual([info['id'] for info in self.store.available()], ['later', 'next'])
        self.approve.reset_mock()
        self.store.add(['next'], self.trial, self.approve)
        self.approve.assert_called_once()
        self.assertEqual(self.approve.call_args.args[0]['id'], 'next')
        self.assertEqual([i['id'] for i in self.store.installed()], ['old', 'next'])
        self.assertNotEqual((self.store.folders()[0] / 'format.py').read_text(), 'unfinished edit')
        self.assertEqual([i['id'] for i in self.store.available()], ['later'])
        with self.assertRaises(ModError):
            self.store.add(['old'], self.trial, self.approve)
        self.store.rollback()
        self.assertEqual([i['id'] for i in self.store.installed()], ['old'])

    def test_transitive_removal_preserves_unrelated_mod_and_rollback(self):
        # base -> left/right -> both -> leaf, plus an unrelated package.
        self.create('base')
        for mid in ('left', 'right'):
            self.create(mid, dependencies={'base': '*'})
        self.create('both', dependencies={'left': '>=1', 'right': '*'})
        self.create('leaf', dependencies={'both': '*'})
        self.create('other')
        self.trial.return_value = dict(tasks=[
            dict(owner='base', path='工具/测试'), dict(owner='other', path='独立/其它')],
            hooks=[dict(owner='left', mode='after', path='工具/测试')])
        original = self.install()
        self.trial.reset_mock()
        self.approve.reset_mock()
        with patch('mod_store.scan', side_effect=AssertionError('uninstall scanned sources')):
            self.assertEqual(set(self.store.removal_plan(['left'])), {'left', 'both', 'leaf'})
            self.assertEqual(set(self.store.removal_plan(['right', 'left'])), {'left','right','both','leaf'})
            plan = self.store.removal_plan(['base'])
            self.assertEqual(set(plan), {'base', 'left', 'right', 'both', 'leaf'})
            previous = self.store.current.read_bytes()
            with self.assertRaisesRegex(ModError, '重新确认'):
                self.store.remove(['base'], confirmed=['base'])
            self.assertEqual(self.store.current.read_bytes(), previous)
            self.store.remove(['base'], confirmed=plan)
        self.trial.assert_not_called()
        self.approve.assert_not_called()
        self.assertEqual(self.store.active(), dict(tasks=[dict(owner='other', path='独立/其它')], hooks=[]))
        self.assertEqual([i['id'] for i in self.store.installed()], ['other'])
        self.assertEqual({i['id'] for i in self.store.available()}, set(plan))
        self.assertEqual(self.store.rollback(), original)
        self.assertEqual(len(self.store.installed()), 6)

    def test_remove_to_empty_allows_readding_same_id(self):
        mod = self.create()
        original = self.install()
        source = (mod / 'format.py').read_bytes()
        with self.assertRaises(ModError):
            self.store.removal_plan([])
        with self.assertRaises(ModError):
            self.store.removal_plan(['unknown'])
        self.store.remove(['a'], confirmed=['a'])
        self.assertEqual(self.store.active(), {'tasks': [], 'hooks': []})
        self.assertEqual(self.store.installed(), [])
        self.assertEqual((mod / 'format.py').read_bytes(), source)
        self.assertEqual(self.install(), original)

    def test_missing_dependency_and_order_for_selection(self):
        self.create('engine')
        self.create('plugin', dependencies={'engine': '*'})
        with self.assertRaisesRegex(ModError, 'plugin.*engine'):
            self.store.add(['plugin'], self.trial, self.approve)
        self.trial.assert_not_called()
        self.store.add(['engine'], self.trial, self.approve)
        self.assertEqual(self.store.installed()[0]['dependencies'], '*')
        self.store.add(['plugin'], self.trial, self.approve)
        with self.assertRaisesRegex(ModError, '尚未添加'):
            self.install()
        self.assertEqual(self.store.removal_plan(['plugin']), ['plugin'])

    def test_legacy_hook_relationships_are_removed_with_target(self):
        self.create('a')
        self.create('hook')
        self.trial.return_value['hooks'].append(dict(owner='hook', path='示例/操作', mode='replace'))
        self.install()
        self.assertEqual(set(self.store.removal_plan(['a'])), {'a', 'hook'})
        self.assertEqual(self.store.removal_plan(['hook']), ['hook'])

    def test_wildcard_and_legacy_dependency_syntax(self):
        for raw in ({}, {'dependencies': {}}, {'dependencies': '*'}):
            self.assertEqual(dependencies(raw), {})
        self.assertEqual(dependencies({'dependencies': {'one': '*'}}), {'one': ''})
        for bad in [None, 'bad', ['one'], {'*': '*'}, {'name': 123}]:
            with self.subTest(value=bad), self.assertRaises(ModError):
                dependencies({'dependencies': bad})


if __name__ == '__main__':
    unittest.main()
