"""End-to-end checks use only self-authored disposable mods and local articles."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engine.core import Context
from mod_api import stages, uses_native
from mod_store import ModStore, update_hashes, verify
from mod_worker import run_mod, trial, worker, worker_directory
from mod_workspace import task_settings


class WorkerTest(unittest.TestCase):
    def test_transient_sharing_violation_preserves_worker_error(self):
        locked = PermissionError('still in use')
        locked.winerror = 32
        with patch('mod_worker.tempfile.TemporaryDirectory') as create, patch('mod_worker.time.sleep'):
            cleanup = create.return_value.cleanup
            cleanup.side_effect = [locked, None]
            with self.assertRaisesRegex(ValueError, 'registration failed'):
                with worker_directory():
                    raise ValueError('registration failed')
            self.assertEqual(cleanup.call_count, 2)
            cleanup.side_effect = PermissionError('denied')
            with self.assertRaisesRegex(PermissionError, 'denied'):
                with worker_directory():
                    pass
            self.assertEqual(cleanup.call_count, 3)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = ModStore(self.root)
        self.log = []
        self.stages = []
        self.ctx = Context(self.root, self.log.append, lambda msg: 'pages', articles='pages',
                           stage=lambda name, errors: self.stages.append(name))
        self.ctx.articles.mkdir()
        # Editing the source checkout concurrently must not invalidate this fixture.
        source = patch('mod_store.__file__', str(self.root / 'src/app.py'))
        source.start()
        self.addCleanup(source.stop)

    def create(self, name, script, dependencies='*'):
        path = self.store.mods / 'collection' / (name + '.eft')
        path.mkdir(parents=True)
        (path / 'manifest.json').write_text(json.dumps(dict(manifest_version=1, api_version=1,
            name=name, id=name, author='test', version='1.0', dependencies=dependencies)), encoding='utf8')
        (path / 'format.py').write_text(script, encoding='utf8')
        update_hashes(path)
        return path

    def install(self):
        return self.store.install(trial, lambda _: True)

    def test_native_preset_is_signed_and_registers(self):
        folder = Path(__file__).resolve().parents[1] / 'Mods/ArTI-Blog.eft'
        self.assertTrue(verify(folder)['fingerprint'])
        tasks = trial([folder])['tasks']
        self.assertEqual([t['native'] for t in tasks], [
            'process', 'extract-base64', 'migrate-images', 'data', 'publish', 'svg', 'quotes', 'test'])

    def test_installed_copy_interaction_hooks_and_backup(self):
        task = self.create('test.tools', '''
from .helper import show

def register(editor):
    page = editor.category('工具').page('文章')
    page.select('类型', ['.md', '.mdx']).checkbox('隐藏').directory('目录').text('内容')
    page.task('演示').step('准备', prepare).step('写入', write)

def prepare(ctx):
    assert ctx.select_folder() == ctx.articles
    ctx.state["title"] = ctx.ask('题目')

def write(ctx):
    ctx.write(ctx.articles / ('test' + ctx.options['类型']), ctx.state["title"])
    show(ctx)
''')
        (task / 'helper.py').write_text('def show(ctx): ctx.log("本地模块")', encoding='utf8')
        update_hashes(task)
        self.create('test.hooks', '''
def register(editor):
    editor.hooks.before('工具/文章/演示', lambda ctx: ctx.log('开始'))
    editor.hooks.after('工具/文章/演示', lambda ctx: ctx.log('结束'))
''', {'test.tools': '>=1.0'})
        catalog = self.install()
        (task / 'format.py').write_text('raise RuntimeError("changed in source")')
        target = self.ctx.articles / 'test.md'
        target.write_text('old')
        entry = catalog['tasks'][0]
        run_mod(self.store.folders(), self.store.active(), entry, self.ctx, {'类型': '.md'})
        self.assertEqual(target.read_text(), 'pages')
        self.assertEqual((self.ctx.backup_root / 'pages/test.md').read_text(), 'old')
        self.assertEqual(self.stages, stages(catalog, entry))
        self.assertIn('本地模块', ''.join(self.log))
        self.assertTrue(self.store.folders())

    def test_replace_alternatives_and_failed_trial_leave_current(self):
        self.create('test.task', "def register(editor): editor.category('工具').native('process')")
        self.create('test.hook', """def register(editor):
    editor.hooks.replace('工具/处理文章', lambda ctx: ctx.log('replacement'))
""", {'test.task': '*'})
        catalog = self.install()
        entry = catalog['tasks'][0]
        self.assertFalse(uses_native(catalog, entry))
        run_mod(self.store.folders(), catalog, entry, self.ctx, {}, self.fail)
        self.assertIn('replacement', ''.join(self.log))
        self.create('test.other', """def register(editor):
    editor.hooks.replace('工具/处理文章', lambda ctx: ctx.log('alternate'))
""", {'test.task': '*'})
        current = self.install()
        key = 'replace:工具/处理文章'
        self.assertEqual(current['providers'][key], ['test.hook', 'test.other'])
        self.assertEqual(current['selected'][key], 'test.hook')
        catalog = self.store.configure(choices={key: 'test.other'})
        self.log.clear()
        run_mod(self.store.folders(), catalog, entry, self.ctx, {}, self.fail)
        self.assertIn('alternate', ''.join(self.log))
        self.assertNotIn('replacement', ''.join(self.log))
        self.create('test.broken', 'def register(editor): broken()')
        with self.assertRaisesRegex(ValueError, 'test.broken'):
            self.store.add(['test.broken'], trial, lambda _: True)
        self.assertEqual(self.store.active(), catalog)

    def test_all_external_hooks_require_a_direct_dependency(self):
        self.create('base', "def register(e): e.category('工具').native('process')")
        self.create('middle', "def register(e): e.category('工具').native('test')", {'base': '*'})
        original = self.install()
        for mode in ('before', 'after', 'replace'):
            with self.subTest(mode=mode):
                mid = 'addon.' + mode
                self.create(mid, f"def register(e): e.hooks.{mode}('工具/处理文章', lambda ctx: None)",
                            {'middle': '*'} if mode == 'after' else '*')
                with self.assertRaisesRegex(ValueError, f'{mid}.*base.*工具/处理文章.*直接依赖'):
                    self.store.add([mid], trial, lambda _: True)
                self.assertEqual(self.store.active(), original)

    def test_run_uses_full_target_catalog_for_partially_registered_mods(self):
        self.create('first', """def register(e):
    e.category('工具').add_task('一', lambda ctx: ctx.log('任务一'))
    e.hooks.before('工具/一', lambda ctx: ctx.log('内部钩子'))
""")
        self.create('second', "def register(e): e.category('工具').native('test')")
        self.create('addon', """def register(e):
    e.hooks.before('工具/一', lambda ctx: ctx.log('外部钩子'))
    e.hooks.after('工具/运行原测试脚本', lambda ctx: ctx.log('其他钩子'))
""", {'first': '*', 'second': '*'})
        catalog = self.install()
        entry = next(t for t in catalog['tasks'] if t['owner'] == 'first')
        run_mod(self.store.folders(), catalog, entry, self.ctx, {})
        output = ''.join(self.log)
        self.assertIn('内部钩子', output)
        self.assertIn('外部钩子', output)
        self.assertNotIn('其他钩子', output)

    def test_execution_rechecks_hook_dependencies_for_legacy_catalog(self):
        base = self.create('base', "def register(e): e.category('工具').native('process')")
        addon = self.create('addon', "def register(e): e.hooks.before('工具/处理文章', lambda ctx: None)",
                            {'base': '*'})
        catalog = trial([base, addon])
        manifest = addon / 'manifest.json'
        data = json.loads(manifest.read_text(encoding='utf8'))
        data['dependencies'] = '*'
        manifest.write_text(json.dumps(data), encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'addon.*base.*工具/处理文章.*直接依赖'):
            run_mod([base, addon], catalog, catalog['tasks'][0], self.ctx, {}, self.fail)
        self.assertEqual(self.stages, [])

    def test_native_process_bridge(self):
        self.create('test.task', "def register(editor): editor.category('工具').native('test')")
        catalog = self.install()
        native = []
        run_mod(self.store.folders(), catalog, catalog['tasks'][0], self.ctx, {}, lambda: native.append(1))
        self.assertEqual(native, [1])

    def test_duplicate_paths_keep_providers_without_losing_other_tasks(self):
        for name in ('one', 'two'):
            self.create(name, f"""def register(e):
    page = e.category('工具')
    page.add_task('演示', lambda ctx: ctx.log('{name}'))
    page.add_task('{name}', lambda ctx: None)
""")
        key = 'task:工具/演示'
        first = self.install()
        self.assertEqual(first['providers'][key], ['one', 'two'])
        self.assertEqual(first['selected'][key], 'one')
        current = self.store.configure(choices={key: 'two'}, expected=first)
        self.assertEqual({item['path'] for item in current['tasks']}, {'工具/演示', '工具/one', '工具/two'})
        entry = next(item for item in current['tasks'] if item['path'] == '工具/演示')
        run_mod(self.store.folders(), current, entry, self.ctx, {})
        self.assertIn('two', ''.join(self.log))
        self.assertNotIn('one', ''.join(self.log))
        self.assertEqual(self.store.rollback(), first)

    def test_registration_timeout(self):
        folder = self.create('timeout', 'import time\ntime.sleep(30)')
        with self.assertRaisesRegex(ValueError, '超时'):
            worker([folder], {}, timeout=.35)

    def test_legacy_values_are_independent(self):
        configs = task_settings({'source': 'pages', 'collection': 'DF'})
        configs['process']['source'] = 'src'
        self.assertEqual(configs['publish'], {'source': 'pages', 'collection': 'DF'})
        self.assertNotIn('test', configs)
