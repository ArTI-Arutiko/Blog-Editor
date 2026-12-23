import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from editor_settings import EditorSettings, article_root, display_name, resolve_path, source_for_project, valid_project


class SettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / '原目录/Editor'
        self.blog = self.base / '原目录/博客 A'
        self.input = self.blog / 'src/content/CTF'
        self.home.mkdir(parents=True)
        (self.input / '_Prepare').mkdir(parents=True)
        (self.blog / 'package.json').write_text('{}')
        self.path = self.home / 'settings.json'

    def test_writing_preferences_do_not_follow_project_switches(self):
        other = self.home.parent / 'pages'
        other.mkdir()
        settings = EditorSettings(self.home)
        settings.save(project=str(self.blog), frontmatter_mode='off', preview_mode='html',
                      preview_template='preview.html', preview_scripts=True)
        settings.switch_writing(other)
        self.assertEqual(settings.data['frontmatter_mode'], 'auto')
        self.assertEqual(settings.data['preview_mode'], 'default')
        self.assertFalse(settings.data['preview_scripts'])
        self.assertEqual(settings.data['preview_template'], '')
        settings.save(preview_mode='mod')
        settings = EditorSettings(self.home)
        settings.switch_writing(self.blog)
        self.assertEqual(settings.data['frontmatter_mode'], 'off')
        self.assertEqual(settings.data['preview_template'], 'preview.html')
        self.assertTrue(settings.data['preview_scripts'])
        settings.switch_writing(other)
        self.assertEqual(settings.data['preview_mode'], 'mod')

    def test_app_name_defaults_and_legacy_settings(self):
        self.assertEqual(EditorSettings(self.home).app_name, 'Editor')
        for value in ('', '   ', 'broken\nname', 'name\0', None, {}, 32, ['name']):
            with self.subTest(value=value):
                self.assertEqual(display_name(value), 'Editor')
        self.path.write_text('{"shortcuts":{"save":"F9"}}', encoding='utf8')
        settings = EditorSettings(self.home)
        self.assertEqual(settings.app_name, 'Editor')
        settings.save(app_name='我的笔记 & Blog')
        current = EditorSettings(self.home)
        self.assertEqual(current.app_name, '我的笔记 & Blog')
        self.assertEqual(current.data['shortcuts'], {'save': 'F9'})

    def test_name_from_json_does_not_affect_app_location(self):
        self.path.write_text('{"app_name":"  作业本  ","project":"../博客 A"}', encoding='utf8')
        settings = EditorSettings(self.home)
        self.assertEqual(settings.app_name, '作业本')
        self.assertEqual(settings.project, self.blog)
        settings.save(backup=False)
        self.assertEqual(EditorSettings(self.home).app_name, '作业本')

    def test_local_uses_executable_and_not_working_directory(self):
        with patch.object(sys, 'frozen', True, create=True), patch.object(
                sys, 'executable', str(self.home / 'Editor.exe')), patch.dict(
                'os.environ', LOCALAPPDATA=str(self.base)):
            settings = EditorSettings.local()
        self.assertEqual(settings.path, self.path)
        self.assertIsNone(settings.project)
        self.assertFalse(self.path.exists())

    def test_source_build_uses_repo_settings_and_sibling_blog(self):
        self.path.write_text('{"project":"../博客 A"}', encoding='utf8')
        with patch.object(sys, 'frozen', False, create=True), patch(
                'editor_settings.__file__', str(self.home / 'src/editor_settings.py')):
            settings = EditorSettings.local()
        self.assertEqual(settings.path, self.path)
        self.assertEqual(settings.project, self.blog)

    def test_migrate_once(self):
        legacy = self.base / '用户设置'
        legacy.mkdir()
        original = {'project': str(self.blog), 'source': str(self.input), 'collection': 'DF'}
        (legacy / 'settings.json').write_text(json.dumps(original))
        (legacy / 'shortcuts.json').write_text('{"保存":"Ctrl+F"}', encoding='utf8')
        old = EditorSettings(self.home, legacy)
        self.assertEqual(old.project, self.blog)
        self.assertEqual(old.source, self.input)
        old.save(**old.paths(old.project, old.source), auto_save=False, backup=True)
        self.assertEqual(old.data['project'], '../博客 A')
        self.assertEqual(old.data['source'], 'src/content/CTF')
        self.assertEqual(json.loads((legacy / 'settings.json').read_text()), original)
        (legacy / 'shortcuts.json').write_text('{}')
        current = EditorSettings(self.home, legacy)
        self.assertEqual(current.data['shortcuts']['保存'], 'Ctrl+F')
        self.assertFalse(current.flag('auto_save'))
        self.assertTrue(current.flag('backup'))
        self.assertEqual(current.data['collection'], 'DF')

    def test_move_pair_and_relink(self):
        settings = EditorSettings(self.home)
        settings.save(**settings.paths(self.blog, self.input))
        moved = self.base / '移动后'
        shutil.copytree(self.home.parent, moved)
        other = EditorSettings(moved / 'Editor')
        self.assertEqual(other.project, moved / self.blog.name)
        self.assertTrue(valid_project(other.project))
        self.assertEqual(other.source, other.project / 'src/content/CTF')
        new = self.base / '再次移动'
        self.assertEqual(source_for_project(str(other.source), other.project, new, other.source), new / 'src/content/CTF')
        self.assertEqual(source_for_project(str(self.base), other.project, new, self.base), self.base)
        nested = other.project / 'nested'
        chosen = nested / 'Inbox'
        self.assertEqual(source_for_project(str(chosen), other.project, nested, other.source), chosen)
        self.assertEqual(source_for_project(str(chosen), other.project, nested, chosen), chosen)
        self.assertEqual(source_for_project('Inbox', other.project, nested, other.source), chosen)
        self.assertEqual(settings.paths(self.blog, None)['source'], '')

    def test_external_path_and_unrelated_fields(self):
        settings = EditorSettings(self.home)
        settings.save(**settings.paths(self.base, self.base.parent), extra={'font': '默认'})
        settings.save(shortcuts={'保存': 'Ctrl+S'})
        reloaded = EditorSettings(self.home)
        self.assertEqual(reloaded.project, self.base)
        self.assertEqual(reloaded.source, self.base.parent)
        self.assertEqual(reloaded.data['extra'], {'font': '默认'})
        self.assertEqual(reloaded.data['shortcuts']['保存'], 'Ctrl+S')

    def test_bad_config_backed_up_before_repair(self):
        self.path.write_bytes(b'{broken')
        settings = EditorSettings(self.home)
        self.assertTrue(settings.problem)
        self.assertEqual(self.path.read_bytes(), b'{broken')
        settings.save(**settings.paths(self.blog, self.input))
        backups = list(self.home.glob('settings-invalid-*.json'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b'{broken')
        self.assertEqual(EditorSettings(self.home).project, self.blog)

    def test_invalid_values_and_project(self):
        self.path.write_text('{"project": [], "auto_save": "false", "source": null}',encoding='utf-8-sig')
        settings = EditorSettings(self.home)
        self.assertIsNone(settings.project)
        self.assertIsNone(settings.source)
        self.assertTrue(settings.flag('auto_save'))
        for value in ('', '\0', '   ', False, []):
            self.assertIsNone(resolve_path(value, self.home))
        for path in (None, self.home / 'missing', self.path):
            self.assertFalse(valid_project(path))
        for path in (self.home, self.input, self.blog / 'src/content', self.blog):
            self.assertTrue(valid_project(path))

    def test_article_directory_priority_and_confinement(self):
        root = self.home
        self.assertEqual(article_root(root), root)
        for name in ('pages', 'src/pages', 'src/content'):
            (root / name).mkdir(parents=True)
            self.assertEqual(article_root(root), root / name)
        self.assertEqual(article_root(root, '.'), root)
        self.assertEqual(article_root(root, 'pages'), root / 'pages')
        for value in ('../', str(self.blog), 'src/missing', '\0'):
            with self.assertRaises(ValueError):
                article_root(root, value)
        with self.assertRaises(ValueError):
            article_root(None)

    def test_article_location_and_task_migration(self):
        posts = self.blog / 'custom/articles'
        posts.mkdir(parents=True)
        settings = EditorSettings(self.home)
        settings.save(**settings.paths(self.blog, self.input), collection='DF')
        settings.save(**settings.project_paths(self.blog, posts),
                      task_settings={'process': {'collection': 'DF', 'source': 'src/content/CTF'}})
        migrated = EditorSettings(self.home)
        self.assertEqual(migrated.article_dir, 'custom/articles')
        self.assertNotIn('source', migrated.data)
        self.assertNotIn('collection', migrated.data)
        self.assertEqual(migrated.data['task_settings']['process']['collection'], 'DF')
        moved = self.base / 'moved'
        shutil.copytree(self.home.parent, moved)
        other = EditorSettings(moved / 'Editor')
        self.assertEqual(article_root(other.project, other.article_dir), moved / self.blog.name / 'custom/articles')

    def test_failed_replace_preserves_file(self):
        self.path.write_bytes(b'{"old":true}')
        settings = EditorSettings(self.home)
        with patch.object(Path, 'replace', side_effect=PermissionError()), self.assertRaises(PermissionError):
            settings.save(project='.')
        self.assertEqual(self.path.read_bytes(), b'{"old":true}')
        self.assertEqual(settings.data, {'old': True})
        self.assertEqual(list(self.home.glob('*.tmp')), [])

    def test_external_edits_are_not_lost(self):
        settings = EditorSettings(self.home)
        settings.save(project='../博客 A')
        self.path.write_text('{"project":"../changed"}', encoding='utf8')
        with self.assertRaises(ValueError):
            settings.save(backup=False)
        self.assertEqual(EditorSettings(self.home).project, self.home.parent / 'changed')

    def test_custom_relative_blog_path_round_trips(self):
        settings = EditorSettings(self.home)
        settings.save(project='../../elsewhere/blog')
        settings.save(**settings.paths(settings.project, None), collection='DF')
        self.assertEqual(EditorSettings(self.home).data['project'], '../../elsewhere/blog')


if __name__ == '__main__':
    unittest.main()
