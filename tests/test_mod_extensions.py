"""Exercise the extension worker, immutable installs and per-feature selection in isolation."""
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mod_api import stages
from mod_store import ENTRIES, ModError, ModStore, generate_key, sign, update_hashes, verify
from mod_worker import run_extension, trial, run_mod
from engine.core import Context


class ExtensionsTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.store = ModStore(self.home)
        source = patch('mod_store.__file__', str(self.home / 'src/app.py'))
        source.start()
        self.addCleanup(source.stop)

    def create(self, mid, code, suffix='.emd', dependencies='*'):
        path = self.store.mods / 'tools' / (mid + suffix)
        path.mkdir(parents=True)
        (path / 'manifest.json').write_bytes(json.dumps(dict(manifest_version=1, api_version=1, id=mid,
            name=mid, version='1.0', author='local', dependencies=dependencies)).encode())
        (path / ENTRIES[suffix]).write_text(code, encoding='utf8')
        update_hashes(path)
        return path

    def install(self):
        return self.store.install(trial, lambda _: True)

    def test_same_command_and_template_do_not_conflict(self):
        self.create('old', """def register(md):
    md.templates.add('CTF', '### {n}')
    md.buttons.add('test', '旧按钮', lambda ctx: 'old')
""")
        self.install()
        self.create('added', """def register(md):
    md.commands.add('ctf', '新题目', insert)
    md.buttons.add('test', '新按钮', lambda ctx: 'new')
    md.commands.add('abc', '另一个指令', lambda ctx: 'abc')

def insert(ctx):
    ctx.insert(str(ctx.next_number()))
    ctx.insert(' ' + ctx.ask('请输入题目'))
""")
        c = self.install()
        self.assertEqual(c['providers']['command:ctf'], ['old', 'added'])
        self.assertEqual([e['name'] for e in c['extensions']], ['ctf', 'test', 'abc'])
        self.assertEqual(c['selected']['button:test'], 'old')
        entry = next(e for e in c['registry']['extensions'] if e['kind'] == 'command')
        with self.assertRaisesRegex(ValueError, '未启用'):
            run_extension(self.store.folders(), c, entry, {})
        changed = self.store.configure(choices={'command:ctf': 'added'}, expected=c)
        self.assertEqual(changed['selected']['button:test'], 'old')
        self.assertIn(entry, changed['extensions'])
        result = run_extension(self.store.folders(), changed, entry, {'number': 9},
                               context=SimpleNamespace(ask=lambda prompt: '题目A'))
        self.assertEqual(result, '9 题目A')
        with self.assertRaisesRegex(ModError, '变化'):
            self.store.configure(disabled=['old'], expected=c)
        self.assertEqual(self.store.rollback(), c)
        self.assertEqual(self.store.rollback(), changed)
        after = self.store.remove(['added'], confirmed=['added'])
        self.assertEqual(after['selected']['command:ctf'], 'old')
        self.assertNotIn('command:ctf', after['choices'])
        self.assertTrue((self.store.mods / 'tools/added.emd').is_dir())

    def test_style_priority_dependency_and_preference_retention(self):
        self.create('a', "def register(e): e.style.set('button.radius', 7)", '.edc')
        self.create('b', """def register(e):
    e.style.set('button.radius', 4)
    e.style.set('window.background', '#AABBCC')
""", '.edc')
        self.create('helper', "def register(e): e.events.on_open(lambda ctx: 'hi')", dependencies={'b': '*'})
        c = self.install()
        self.assertEqual([item['value'] for item in c['extensions']], [7, '#aabbcc', None])
        ordered = self.store.configure(order=['b', 'a', 'helper'])
        self.assertEqual(ordered['extensions'][0]['value'], 4)
        selected = self.store.configure(choices={'style:button.radius': 'a', 'style:window.background': ''})
        self.assertEqual([item['value'] for item in selected['extensions']], [7, None])
        self.store.configure(disabled=['b'])
        self.create('extra', "def register(md): md.templates.add('test', 'yes')")
        added = self.install()
        self.assertEqual(added['disabled'], ['b'])
        self.assertEqual(added['inactive'], ['b', 'helper'])
        self.assertEqual(added['order'], ['b', 'a', 'helper', 'extra'])
        self.assertEqual(added['choices'], selected['choices'])
        self.assertEqual([item['value'] for item in added['extensions']], [7, 'yes'])
        self.assertEqual(set(self.store.removal_plan(['b'])), {'helper', 'b'})
        self.assertFalse(self.store.configure(disabled=[])['inactive'])

    def test_add_and_trial_reuse_inactive_packages_without_importing_them(self):
        marker = self.home / 'imported'
        self.create('base', f"""from pathlib import Path
Path({str(marker)!r}).touch()
def register(e):
    e.category('T').add_task('Run', lambda ctx: None)
""", '.eft')
        self.create('helper', f"""from pathlib import Path
def register(md):
    Path({str(marker)!r}).touch()
    md.templates.add('one', 'kept')
""", dependencies={'base': '*'})
        self.install()
        self.assertTrue(marker.is_file())
        marker.unlink()
        disabled = self.store.configure(disabled=['base'])
        addon = self.create('addon', """def register(e):
    e.hooks.replace('T/Run', lambda ctx: ctx.log('new'))
""", '.eft', {'base': '*'})
        self.store.test(addon, trial, lambda _: True)
        self.assertEqual(self.store.active(), disabled)
        self.assertFalse(marker.exists())
        updated = self.install()
        self.assertFalse(marker.exists())
        self.assertEqual(set(updated['inactive']), {'base', 'helper', 'addon'})
        self.assertFalse(updated['hooks'])
        restored = self.store.configure(disabled=[])
        self.assertEqual(restored['selected']['replace:T/Run'], 'addon')
        self.assertEqual(restored['extensions'][0]['value'], 'kept')
        self.assertFalse(marker.exists())

    def test_document_callbacks_and_template_paths(self):
        path = self.create('writer', """def register(md):
    md.preview.register('预览', render=render)
    md.markdown.register('自定义', lambda ctx: ctx.body.upper())
    md.events.before_save(lambda ctx: ctx.path.name)
    md.frontmatter.register('元数据', lambda ctx: ctx.frontmatter['pubDate'])
    md.imports.override('classify', lambda ctx: 'file' if ctx.file.suffix == '.svg' else ctx.default())
    md.imports.override('file.directory', lambda ctx: ctx.project / 'files')

def render(ctx):
    return ctx.render_template(ctx.template, content=ctx.html)
""")
        (path / 'sample.html').write_text('<main>{{content}}</main>')
        update_hashes(path)
        c = self.install()
        folders = self.store.folders()
        self.assertEqual(folders[0].suffix, '.emd')

        def call(name, **kwargs):
            item = next(e for e in c['extensions'] if e['name'] == name)
            return run_extension(folders, c, item, kwargs)

        self.assertEqual(call('classify', file='a.svg'), 'file')
        self.assertEqual(call('classify', file='b.jpg'), {'use_default': True})
        self.assertEqual(call('file.directory', project=self.home), str(self.home / 'files'))
        self.assertEqual(call('自定义', body='abc'), 'ABC')
        self.assertEqual(call('before_save', path=self.home / 'a.md'), 'a.md')
        self.assertEqual(call('元数据', frontmatter={'pubDate': date(2026, 12, 19)}), '2026-12-19')
        self.assertEqual(call('预览', template='sample.html', html='hello'), {
            'template': str(folders[0] / 'sample.html'), 'values': {'content': 'hello'}})
        with self.assertRaisesRegex(ValueError, '预览模板'):
            call('预览', template='../sample.html', html='hello')

    def test_invalid_callback_and_duplicate_key_preserve_installed(self):
        self.create('first', "def register(e): e.style.set('button.radius', 4)", '.edc')
        old = self.install()
        ptr = self.store.current.read_bytes()
        self.create('bad', "def register(e): e.style.set('button.radius', -10)", '.edc')
        self.create('badcall', "def register(md): md.commands.add('a', 'A', lambda: None)")
        self.create('collision', """def register(md):
    md.templates.add('one', 'a')
    md.commands.add('ONE', 'b', lambda ctx: 'b')
""")
        for mid in ('bad', 'badcall', 'collision'):
            with self.subTest(mid=mid), self.assertRaisesRegex(ValueError, mid):
                self.store.add([mid], trial, lambda _: True)
            self.assertEqual(self.store.current.read_bytes(), ptr)
        for changes in (dict(order=['unknown']), dict(choices={'command:fake': 'first'}),
                        dict(choices={'style:button.radius': 'unknown'}), dict(disabled=['gone'])):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.store.configure(**changes)
        self.assertEqual(self.store.active(), old)
        self.assertEqual(self.store.current.read_bytes(), ptr)

    def test_provider_bound_hooks_and_disabled_replacements(self):
        self.create('a', """def register(e):
    e.category('T').add_task('Run', lambda ctx: ctx.log('real A'))
    e.hooks.replace('T/Run', lambda ctx: ctx.log('A hook'))
""", '.eft')
        self.create('b', "def register(e): e.category('T').add_task('Run', lambda ctx: ctx.log('real B'))", '.eft')
        self.create('other', """def register(e):
    e.hooks.before('T/Run', lambda ctx: ctx.log('before'))
    e.hooks.after('T/Run', lambda ctx: ctx.log('after'))
    e.hooks.replace('T/Run', lambda ctx: ctx.log('replacement'))
""", '.eft', {'a': '*'})
        self.install()
        events = []
        ctx = Context(self.home, events.append, lambda _: '')
        chosen = self.store.configure(choices={'replace:T/Run': 'other'})
        entry = chosen['tasks'][0]
        self.assertEqual(stages(chosen, entry), ['之前 · other', '替换 · other', '之后 · other'])
        run_mod(self.store.folders(), chosen, entry, ctx, {})
        output = ''.join(events)
        self.assertNotIn('A hook', output)
        self.assertIn('replacement', output)
        events.clear()
        off = self.store.configure(choices={'before:T/Run:other': '', 'replace:T/Run': ''})
        run_mod(self.store.folders(), off, entry, ctx, {})
        self.assertIn('real A', ''.join(events))
        self.assertNotIn('before', ''.join(events))
        events.clear()
        other = self.store.configure(choices={'task:T/Run': 'b'})
        self.assertFalse(other['hooks'])
        self.assertEqual(self.store.removal_plan(['b']), ['b'])
        run_mod(self.store.folders(), other, other['tasks'][0], ctx, {})
        self.assertIn('real B', ''.join(events))

    def test_package_type_is_bound_to_signature(self):
        path = self.create('signed', "def register(e): e.templates.add('x', 'X')")
        (path / 'decoration.py').write_text("def register(e): e.style.set('button.radius', 2)")
        update_hashes(path)
        key = self.home / 'key.pem'
        generate_key(key)
        self.assertEqual(sign(path, key), verify(path)['fingerprint'])
        moved = path.rename(path.with_suffix('.edc'))
        with self.assertRaisesRegex(ModError, '签名'):
            verify(moved)


if __name__ == '__main__':
    unittest.main()
