"""Round trips and temporary resources in projects without a blog schema."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from article_checks import FILE, IMAGE, LocalLinks, check_steps
from article_pictures import ImportCancelled, Pictures
from document_history import History
from document_save import blank_document, new_path, split_editor_document, write_copy
from editor_settings import EditorSettings
from engine.core import Context, read
from frontmatter_form import review, update_fields
from resource_panel import plain_inventory


class PlainMarkdownTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve()
        self.pages = self.project / 'src/content'
        self.doc = self.pages / 'CTF/post.md'
        self.other = self.pages / 'next.md'
        self.images = self.project / 'my images'
        self.files = self.project / 'files'
        for path in (self.doc.parent, self.images, self.files):
            path.mkdir(parents=True)
        self.doc.touch()
        self.src = self.project / 'a #1(2).zip'
        self.src.write_bytes(b'content')
        settings = EditorSettings()
        settings.save(project=str(self.project))
        self.editor = editor = SimpleNamespace(
            document_context=Context(self.project, lambda *_: None, None, articles=self.pages),
            document_path=self.doc, document_original='', document_front='', settings=settings,
            desk=SimpleNamespace(root=self.pages, pages={}), body_editor=SimpleNamespace())
        editor.writing = SimpleNamespace(text=editor.body_editor, untitled=False,
                                         current_document=lambda: self.source)
        self.assets = editor.body_editor.assets = self.new_assets()
        self.image = Image.new('RGB', (8, 8))

    def new_assets(self):
        assets = Pictures(self.editor)
        self.addCleanup(assets.temp.cleanup)
        return assets

    def set_mode(self, mode):
        self.editor.settings.save(frontmatter_mode=mode)

    def split(self, text):
        return split_editor_document(text, self.pages, self.doc, self.editor)

    def test_auto_optional_even_for_original_collection_paths(self):
        callback = Mock()
        review(self.editor, self.editor, self.pages, self.doc, callback, opening=True)
        callback.assert_called_once_with(self.doc)
        self.assertEqual(blank_document(self.doc, self.editor), '')
        self.assertEqual(self.doc.read_bytes(), b'')
        for literal in ('---\ntext\n---\nbody', '---\nkey: [invalid\n---\na',
                        '---\n0\n---\nnext', '---\nfalse\n---\nnext', '# hello'):
            self.assertEqual(self.split(literal), ({}, '', literal))
        self.source = '\ufeff---\r\ntitle: Hi # keep\r\n---\r\nbody\r\n'
        data, front, body = self.split(self.source)
        self.assertEqual(data, {'title': 'Hi'})
        self.assertEqual(front + body, self.source)
        self.assertEqual(write_copy(self.editor, self.other, None, data), self.source)
        self.assertEqual(update_fields(self.source, data), self.source)
        self.assertEqual(update_fields(self.source, {}), '\ufeffbody\r\n')

    def test_off_preserves_literal_header_and_restores_it_as_body(self):
        self.set_mode('off')
        self.source = '---\ntitle: Display me\n---\nHello'
        self.assertEqual(self.split(self.source), ({}, '', self.source))
        self.assertEqual(write_copy(self.editor, self.other, None, {}), self.source)
        history = History(self.project, self.doc)
        body, _ = history.prepare_restore(self.source, 'next', self.assets)
        self.assertEqual(body, self.source)

    def test_mod_metadata_only_written_by_explicit_save(self):
        self.set_mode('mod')
        self.source = 'Hello'
        with patch('writing_extensions.frontmatter', return_value={'custom': 42}) as callback:
            updated = write_copy(self.editor, self.other, None, {})
            callback.assert_called_once_with(self.editor, self.other, {}, 'save')
        self.assertEqual(updated, '---\ncustom: 42\n---\nHello')
        self.assertEqual(self.doc.read_bytes(), b'')
        with patch('writing_extensions.frontmatter', side_effect=ValueError('failed')):
            with self.assertRaisesRegex(ValueError, 'failed'):
                write_copy(self.editor, self.other, updated, {})
        self.assertEqual(read(self.other), updated)

    def test_picker_cancel_or_outside_path_touches_nothing(self):
        with patch('article_pictures.filedialog.askdirectory', return_value=''):
            with self.assertRaises(ImportCancelled):
                self.assets.add(self.image)
        with patch('article_pictures.filedialog.askdirectory', return_value=str(self.project.parent)):
            with self.assertRaises(ValueError):
                self.assets.add_download(self.src)
        self.assertFalse(self.assets.staged or self.assets.downloads)
        self.assertFalse(self.doc.read_bytes())
        self.assertNotIn('asset_directories', self.editor.settings.data)

    def test_plain_files_and_pictures_have_independent_persistent_destinations(self):
        with patch('article_pictures.filedialog.askdirectory', side_effect=[self.images, self.files]) as ask:
            pic = self.assets.add(self.image)
            self.assets.add(self.image)
            link = self.assets.add_download(self.src)
            self.assertEqual(ask.call_count, 2)
            self.assertEqual(self.new_assets().selected_directory(), self.images)
            self.assertEqual(self.new_assets().selected_directory(True), self.files)
        self.assertEqual(pic, '![](../../../my%20images/1.png)')
        self.assertIn('](../../../files/a%20%231%282%29.zip)', link)
        pending_image = self.images / '1.png'
        pending_file = self.files / self.src.name
        self.source = pic + '\n' + link
        self.assertEqual(self.assets.references(self.source), {pending_image})
        self.assertEqual(self.assets.references(self.source, downloads=True), {pending_file})
        self.assertFalse(pending_image.exists() or pending_file.exists())
        inventory = plain_inventory(self.assets, self.source, IMAGE, self.assets.staged)
        self.assertEqual([item.rows for item in inventory], [(1,), ()])
        self.assertEqual(plain_inventory(self.assets, self.source, FILE, self.assets.downloads)[0].rows, (2,))
        issues = list(filter(None, check_steps(self.project, self.doc, {}, self.source,
                       {pending_image, pending_file}, LocalLinks(self.project, self.pages), self.assets)))
        self.assertFalse(issues)
        self.assets.save(self.source)
        self.assertTrue(pending_image.exists())
        self.assertFalse((self.images / '2.png').exists())
        self.assertEqual(pending_file.read_bytes(), b'content')
        self.editor.document_path = self.other
        self.assertIsNone(self.new_assets().selected_directory())

    def test_reselecting_one_directory_preserves_the_other_on_reopen(self):
        with patch('article_pictures.filedialog.askdirectory', side_effect=[self.images, self.files, self.pages]):
            self.assets.choose_directory()
            self.assets.choose_directory(True)
            self.new_assets().choose_directory()
        reopened = self.new_assets()
        self.assertEqual(reopened.selected_directory(), self.pages)
        self.assertEqual(reopened.selected_directory(True), self.files)

    def test_overrides_share_the_same_resolver_for_import_and_save(self):
        target = self.images / 'custom.png'
        overrides = {'image.directory': 'my images', 'image.name': 'custom.png',
                     'image.markup': '<img src="custom.png" />', 'image.resolve': str(target)}
        self.editor.mods = SimpleNamespace(catalog={'extensions': [
            {'kind': 'import', 'name': name} for name in overrides]})
        with patch('writing_extensions.asset_override', side_effect=lambda _, name, default, **kw:
                   overrides.get(name, default)), patch('article_pictures.filedialog.askdirectory') as ask:
            source = self.assets.add(self.image)
            self.assertEqual(source, overrides['image.markup'])
            self.assertFalse(target.exists())
            self.assets.save(source)
            self.assertTrue(target.is_file())
            ask.assert_not_called()

    def test_invalid_mod_paths_or_unresolvable_markup_do_not_stage(self):
        overrides = {'image.directory': 'my images', 'image.name': '../oops.png',
                     'image.markup': '<img src="wrong.png" />'}
        self.editor.mods = SimpleNamespace(catalog={'extensions': [
            {'kind': 'import', 'name': name} for name in overrides]})
        with patch('writing_extensions.asset_override', side_effect=lambda _, name, default, **kw:
                   overrides.get(name, default)):
            with self.assertRaises(ValueError):
                self.assets.add(self.image)
            overrides['image.name'] = 'custom.png'
            with self.assertRaisesRegex(ValueError, 'image.resolve'):
                self.assets.add(self.image)
        self.assertFalse(self.assets.staged)
        self.assertFalse(list(self.images.iterdir()))

    def test_unwritten_draft_history_and_rebased_first_save(self):
        self.editor.writing.untitled = True
        virtual = self.editor.document_path = new_path(self.pages, (), project=self.project)
        with patch('article_pictures.filedialog.askdirectory', side_effect=[self.images, self.files]):
            self.source = self.assets.add(self.image) + '\n' + self.assets.add_download(self.src)
        history = History(self.project, virtual, untitled=True)
        history.checkpoint(self.source, 'draft', self.assets)
        self.assertFalse(virtual.exists())
        self.assertFalse(list(self.images.iterdir()))
        self.assertFalse(list(self.files.iterdir()))
        assets = self.editor.body_editor.assets = self.new_assets()
        _, staged = history.prepare_restore(self.source, '', assets)
        assets.staged.update(staged)
        assets.downloads.update(history.restored_downloads(self.source, self.source, assets))
        self.src.unlink()
        saved = write_copy(self.editor, self.other, None, {})
        self.assertTrue(saved.startswith('![](../../my%20images/1.png)\n'))
        self.assertIn('](../../files/a%20%231%282%29.zip)', saved)
        self.assertTrue((self.images / '1.png').is_file())
        self.assertEqual((self.files / self.src.name).read_bytes(), b'content')

    def test_guarded_cleanup_and_shared_links(self):
        source = '![external](../../../a%20%231%282%29.zip)'
        self.editor.document_original = source
        self.assertEqual(self.assets.changes(''), (set(), set()))
        self.editor.document_original = ''
        with patch('article_pictures.filedialog.askdirectory', return_value=self.images):
            source = self.assets.add(self.image)
        self.assets.save(source)
        self.editor.document_original = source
        self.other.write_bytes(b'![](../../my%20images/1.png)')
        self.assets.save('')
        self.assertTrue((self.images / '1.png').is_file())

    def test_save_failure_rolls_back_only_new_resources(self):
        with patch('article_pictures.filedialog.askdirectory', side_effect=[self.images, self.files]):
            source = self.assets.add(self.image) + '\n' + self.assets.add_download(self.src)
        with patch.object(self.editor.document_context, 'write', side_effect=OSError('test')):
            with self.assertRaises(OSError):
                self.assets.save(source)
        self.assertFalse(list(self.images.iterdir()))
        self.assertFalse(list(self.files.iterdir()))
        self.assertTrue(self.src.exists())
