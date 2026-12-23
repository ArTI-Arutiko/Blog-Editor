from pathlib import Path
import tempfile
import unittest

from article_checks import (FILE, IMAGE, LINK, LocalLinks, Reference, articles, asset_path,
                            check_steps, references)
from resource_panel import inventory, markup


class CheckTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.project = Path(home.name).resolve()
        self.root = self.project / 'src/content'
        self.doc = self.root / 'CTF/ABC 2026/A.md'
        self.doc.parent.mkdir(parents=True)
        self.doc.touch()
        self.image = self.project / 'public/Picture/test'
        self.file = self.project / 'public/Download/test'
        self.image.mkdir(parents=True)
        self.file.mkdir(parents=True)
        self.data = dict(imageDir='/Picture/test', downloadDir='/Download/test')

    def check(self, body, staged=()):
        return list(filter(None, check_steps(self.project, self.doc, self.data, body, staged)))

    def test_code_comments_and_external_links_are_inert(self):
        source = ('~~~md\n<img src="fake.png">\n~~~\n'
                  '<!--\n~~~\n[文档](ghost.md)\n-->\n'
                  '\x60<img src="fake.png">\x60\n'
                  '[外部](https://example.invalid)\n<img src="data:image/png,x">\n'
                  '<a href="foo%20bar.zip" download>\n文件\n</a>\n'
                  '![标题](<3.png> "title")\n[文档](A.md)')
        self.assertEqual(list(references(source)), [
            Reference(FILE, 'foo%20bar.zip', 11),
            Reference(IMAGE, '3.png', 14),
            Reference(LINK, 'A.md', 15)])
        self.assertEqual([issue.line for issue in self.check(source)], [11, 14])
        (self.file / 'foo bar.zip').touch()
        self.assertFalse(self.check(source, {self.image/'3.png'}))

    def test_local_links_routes_hidden_files_and_anchors(self):
        dest = self.doc.with_name('Other Doc.md')
        dest.write_text('---\ntitle: Other\n---\n\n### 标题 A\n正文', encoding='utf8')
        (self.doc.parent / '_hidden.md').touch()
        (self.root / '_Prepare').mkdir()
        (self.root / '_Prepare/hidden.md').touch()
        index = LocalLinks(self.project)
        self.assertEqual(set(articles(self.root)), {self.doc, dest})
        for url in ('Other%20Doc.md', '/wps/CTF/abc-2026/other-doc/', '/src/content/CTF/ABC 2026/Other Doc.md'):
            self.assertEqual(index.target(self.doc, url), dest)
        self.assertEqual(index.anchor_row(dest, '#标题-a'), 2)
        source = ('[目标](Other%20Doc.md#标题-a)\n'
                  '[错误](Other%20Doc.md#标题-b)\n[缺失](bad.md)\n[隐藏](_hidden.md)\n'
                  '## 新增\n[自身](#新增)')
        self.assertEqual([issue.line for issue in self.check(source)], [2, 3, 4])

    def test_fence_answers_and_formula(self):
        source = ('#### 答案\n<!-- 假答案 -->\n#### 过程\n### \n#### 答案\n\x60有效\x60\n'
                  '#### 过程\n$ x^2 $\n$ \\frac{1} $\n$$x\n~~~python\n#### 答案\n')
        self.assertEqual({issue.line for issue in self.check(source)}, {1, 4, 9, 10, 11})

    def test_pages_directory_routes_and_project_root_exclusions(self):
        pages = self.project / 'pages'
        pages.mkdir()
        target = pages / 'hello.md'
        target.touch()
        index = LocalLinks(self.project, pages)
        for url in ('hello.md', '/pages/hello.md', '/hello.md', '/hello/'):
            self.assertEqual(index.target(pages / 'index.md', url), target)
        for skip in ('.git', '_editor_backups', 'node_modules'):
            folder = self.project / skip
            folder.mkdir()
            (folder / 'skip.md').touch()
        self.assertEqual(set(articles(self.project, hidden=True)), {target, self.doc})

    def test_paths_do_not_leave_configured_root(self):
        for name in ('../../outside.png', '%2e%2e/%2e%2e/test.png', '/../../test.png'):
            with self.assertRaises(ValueError):
                asset_path(self.project, self.data, Reference(IMAGE, name, 1))
        with self.assertRaises(ValueError):
            asset_path(self.project, {'imageDir': '/Picture/../../outside'},
                       Reference(IMAGE, 'test.png', 1))

    def test_inventory_order_and_staging(self):
        for name in ('_hidden.png', '10.png', '3.png', 'notes.txt'):
            (self.image / name).touch()
        tmp = self.project / 'temporary'
        tmp.touch()
        staged = {self.image/'2.png': tmp, self.image/'missing.png': self.image/'gone'}
        items = inventory(self.project, self.data, '<img src="2.png">\n![a](/Picture/test/2.png)',
                          IMAGE, staged)
        self.assertEqual([item.target.name for item in items], ['2.png', '3.png', '10.png'])
        self.assertEqual(items[0].rows, (1, 2))
        self.assertEqual(items[0].source, tmp)
        self.assertTrue(items[0].staged)
        self.assertFalse(items[1].rows)
        self.assertFalse((self.image / '2.png').exists())
        filename = self.file / '压缩 #2.zip'
        filename.touch()
        item, = inventory(self.project, self.data, markup(FILE, filename), FILE, {})
        self.assertEqual(item.rows, (1,))
        self.assertEqual(item.source, filename)


if __name__ == '__main__':
    unittest.main()
