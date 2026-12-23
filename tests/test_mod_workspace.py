"""Only an active installation can create processing menus."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from editor_settings import EditorSettings
from mod_store import ModStore
from mod_workspace import ModWorkspace


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = SimpleNamespace(settings=EditorSettings(Path(temp.name)))

    def test_first_start_ignores_sources_and_saved_task_options(self):
        store = ModStore(self.app.settings.home)
        (store.mods / 'example.eft').mkdir(parents=True)
        self.app.settings.data['task_settings'] = {'process': {'collection': 'DF'}}
        with patch('mod_store.scan', side_effect=AssertionError('scanned Mods on startup')):
            workspace = ModWorkspace(self.app)
        self.assertFalse(workspace.menu)
        self.assertFalse(workspace.warning)
        self.assertFalse(store.root.exists())

    def test_safe_mode_skips_even_the_installed_catalog(self):
        with patch.object(sys, 'argv', ['Editor', '--safe-mode']), \
             patch.object(ModStore, 'active') as active:
            workspace = ModWorkspace(self.app)
        active.assert_not_called()
        self.assertFalse(workspace.menu)
        self.assertFalse(workspace.warning)

    def test_invalid_index_clears_previously_active_menu(self):
        task = dict(owner='sample', path='工具/统计', native='')
        with patch.object(ModStore, 'active', return_value=dict(tasks=[task], hooks=[])):
            workspace = ModWorkspace(self.app)
        self.assertEqual(list(workspace.menu), ['工具'])
        workspace.current = task
        store = workspace.store
        store.root.mkdir()
        store.current.write_text('invalid', encoding='utf8')
        workspace.reload()
        self.assertTrue(workspace.warning)
        self.assertIsNone(workspace.current)
        self.assertFalse(workspace.menu)
        self.assertEqual(workspace.catalog, dict(tasks=[], hooks=[]))
