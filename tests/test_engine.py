import datetime as dt
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from engine.core import BACK, Context, Cancelled, contained_path, read, split_document
from engine.formatting import (metadata, find_images, images, downloads, letters,
    question_positions, clean_details, clean_fonts, valid_date)
from engine.data import questions, parse_board, article_data, board_data
from engine.fixing import fix_svg, single_to_double
from engine.tasks import TASKS, run_task
from engine.migrate_images import migrate
from engine.extract_base64 import extract


class EngineTests(unittest.TestCase):
    def setUp(self):
        # All fixtures live beside tests; never read or modify real blog content.
        base = Path(__file__).parent / 'test-temp'
        base.mkdir(exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(dir=base)
        self.root = Path(self.directory.name).resolve()
        self.logs = []
        self.answers = iter(())
        self.input_root = self.root / 'incoming'
        (self.input_root / '_Prepare').mkdir(parents=True)
        self.ctx = Context(self.root, self.logs.append, lambda _: next(self.answers), source=self.input_root)

    def tearDown(self):
        self.directory.cleanup()

    def file(self, name, text):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode('utf-8'))
        return file

    def test_cleaners(self):
        self.assertEqual(clean_details('<details><p>a</p><p>b<img src="x"></p></details>').strip(), 'a\nb\n<img src="x">')
        self.assertEqual(clean_fonts('<font style="color:red">hello</font>'), 'hello')

    def test_metadata_preserves_body_and_hyphen(self):
        body = '\r\n### title\r\n正文\\*原样\r\n'
        file = self.file('incoming/_Prepare/a.md', body)
        self.answers = iter(['Reverse - Week1', '2', '3', '', 'algorithm-reverse, xor'])
        metadata(self.ctx, file, 'CTF')
        data, _, actual_body = split_document(read(file))
        self.assertEqual(actual_body, body)
        self.assertEqual(data['tags'], ['algorithm-reverse', 'xor'])
        self.assertEqual(data['pubDate'], dt.date.today())
        self.assertTrue((self.ctx.backup_root / file.relative_to(self.root)).exists())
        self.assertIsNone(valid_date('2026-02-30'))

    def test_metadata_automatically_dates_ctf_and_df_without_prompt(self):
        for collection, title in (('CTF', 'Reverse'), ('DF', '1 - Test')):
            for status in ('draft', 'published'):
                for previous in ('', 'pubDate: invalid\n', 'pubDate: 2020-01-02\n'):
                    file = self.file('incoming/_Prepare/date.md',
                        f'---\ntitle: {title}\nstatus: {status}\ntype: Reverse\ntags: []\n{previous}---\nbody')
                    metadata(self.ctx, file, collection)
                    data, _, body = split_document(read(file))
                    self.assertEqual(data['pubDate'], dt.date(2020, 1, 2) if '2020' in previous else dt.date.today())
                    self.assertEqual(body, 'body')

    def test_metadata_routes_assets(self):
        file = self.file('incoming/_Prepare/a.md',
            '---\ntitle: Crypto\nstatus: draft\ntype: Crypto\ntags: []\n---\n### 01 A\n#### 题目\n![](data:image/png;base64,AQID)')
        self.file('public/Download/WpCTF/z/A.zip', 'fixture')
        self.answers = iter(['', 'pics', ' ', 'z', '', ''])
        task = next(label for label, key in TASKS.items() if key == 'process')
        run_task(self.ctx, task, ('metadata', 'images', 'downloads'))
        data, _, body = split_document(read(file))
        self.assertEqual(self.ctx.errors, 0)
        self.assertEqual(data['imageDir'], '/Picture/WpCTF/pics')
        self.assertEqual(data['downloadDir'], '/Download/WpCTF/z')
        self.assertIn('<img src="1.png" alt="" style="max-width: 80%; height: auto;" />', body)
        self.assertIn('href="A.zip"', body)

    def test_images(self):
        src = 'data:image/png;base64,AQID'
        original = '---\ntitle: Reverse\n---\n!\\[](' + src + ')\n![另一个](' + src + ')'
        file = self.file('incoming/_Prepare/a.md', original)
        self.answers = iter(['test'])
        images(self.ctx, file)
        result = read(file)
        self.assertEqual(result.count('style="max-width: 80%; height: auto;"'), 2)
        self.assertIn('alt="另一个"', result)
        self.assertEqual((self.root / 'public/Picture/WpCTF/test/1.png').read_bytes(), b'\x01\x02\x03')
        self.assertFalse((self.root / 'public/Picture/WpCTF/test/2.png').exists())
        for reference in ('![](https://x/a.png)', '!\\[](https://x/a.png)', '!\\[]\\([https://x/a.png](https://x/a.png))', "<img src='https://x/a.png'>"):
            self.assertEqual(len(find_images(reference)), 1)

    def test_download_failure_preserves_reference(self):
        file = self.file('incoming/_Prepare/a.md', '![](https://invalid.test/a.png)')
        self.answers = iter(['test'])
        with patch('engine.formatting.download_image', side_effect=OSError('offline')):
            images(self.ctx, file)
        self.assertEqual(split_document(read(file))[2], '![](https://invalid.test/a.png)')
        self.assertEqual(self.ctx.errors, 1)

    def test_image_directory_must_be_empty(self):
        image_root = self.root / 'public/Picture/WpCTF'
        self.file('public/Picture/WpCTF/used/old.png', 'old')
        (image_root / 'nested/sub').mkdir(parents=True)
        (image_root / 'empty').mkdir()
        article = self.file('incoming/_Prepare/a.md', '![](data:image/png;base64,AQID)')
        self.answers = iter(['used', 'nested', 'empty'])
        images(self.ctx, article)
        self.assertIn('imageDir: /Picture/WpCTF/empty', read(article))
        self.assertEqual(sum('图片目录非空' in line for line in self.logs), 2)

    def test_attachment_directory_and_backtracking(self):
        root = self.root / 'public/Download/WpCTF'
        (root / 'empty').mkdir(parents=True)
        (root / 'mixed/sub').mkdir(parents=True)
        for folder in ('mixed', 'wrong', 'correct'):
            self.file(f'public/Download/WpCTF/{folder}/one.zip', '1')
        self.file('public/Download/WpCTF/correct/two.zip', '2')
        article = self.file('incoming/_Prepare/a.md', '### One\n#### 题目\n### Two\n#### 题目\n')
        self.answers = iter(['empty', 'mixed', 'wrong', BACK, 'correct', 'a', BACK,
                             '2', '', BACK, '1', ''])
        downloads(self.ctx, article)
        result = read(article)
        self.assertLess(result.index('two.zip'), result.index('one.zip'))
        self.assertNotIn('/wrong/', result)
        for message in ('没有文件', '含有子目录', 'a - one.zip', '2 - two.zip'):
            self.assertTrue(any(message in line for line in self.logs), message)

    def test_df_image_root(self):
        self.ctx.collection = 'DF'
        file = self.file('incoming/_Prepare/df.md', '![](data:image/png;base64,AQID)')
        self.answers = iter(['test'])
        images(self.ctx, file)
        self.assertIn('imageDir: /Picture/WpDF/test', read(file))
        self.answers = iter(['test', 'moved'])
        migrate(self.ctx, file)
        self.assertIn('imageDir: /Picture/WpDF/moved', read(file))
        self.assertFalse((self.root / 'public/Picture/WpDF/test/1.png').exists())

    def test_extract_base64_files_preserves_markup_and_deduplicates(self):
        original = ('---\r\ntitle: Reverse\r\n---\r\n'
                    '<a href="data:application/pdf;base64,AQID" download="题目.pdf" class="file">下载</a>\r\n'
                    '<a download="题目.pdf" href="data:application/pdf;base64,AQID">同一文件</a>\r\n'
                    '![图](data:image/png;base64,BAUG)\r\n')
        article = self.file('incoming/_Prepare/base64.md', original)
        self.answers = iter(['Download/test'])
        extract(self.ctx, article)
        updated = read(article)
        self.assertTrue(updated.startswith('---\r\ntitle: Reverse\r\n---\r\n'))
        self.assertEqual(updated.count('/Download/test/%E9%A2%98%E7%9B%AE.pdf'), 2)
        self.assertIn('download="题目.pdf" class="file">下载</a>', updated)
        self.assertIn('<a href="/Download/test/2.png" download>图</a>', updated)
        self.assertEqual((self.root / 'public/Download/test/题目.pdf').read_bytes(), bytes([1, 2, 3]))
        self.assertEqual(len(list((self.root / 'public/Download/test').iterdir())), 2)

    def test_extract_base64_conflicts_invalid_and_unsafe_names(self):
        original = ('<a href="data:application/pdf;base64,AQID" download="../../题目.pdf">文件</a>\n'
                    '<embed src="data:application/pdf;base64,@@@">')
        article = self.file('incoming/_Prepare/base64.md', original)
        self.file('public/files/题目.pdf', 'existing')
        self.answers = iter(['files'])
        extract(self.ctx, article)
        self.assertEqual(read(self.root / 'public/files/题目.pdf'), 'existing')
        self.assertEqual((self.root / 'public/files/题目_2.pdf').read_bytes(), bytes([1, 2, 3]))
        self.assertIn('/files/%E9%A2%98%E7%9B%AE_2.pdf', read(article))
        self.assertIn('data:application/pdf;base64,@@@', read(article))
        self.assertEqual(self.ctx.errors, 1)
        self.answers = iter(['../outside', ''])
        before = read(article)
        extract(self.ctx, article)
        self.assertEqual(read(article), before)
        self.assertTrue(any('请重新拖入' in line for line in self.logs))

    def test_extract_base64_public_root_and_complete(self):
        article = self.file('incoming/_Prepare/base64.md', '<object data="data:application/octet-stream;name=test.bin;base64,AQID"></object>')
        self.answers = iter(['.'])
        run_task(self.ctx, '提取 Base64 文件')
        self.assertEqual(read(article), '<a href="/test.bin" download>文件</a>')
        self.assertEqual((self.root / 'public/test.bin').read_bytes(), bytes([1, 2, 3]))
        self.assertTrue(self.logs[-1].endswith('Complete！\n'))

    def test_base64_adds_download_to_anchor_and_preserves_content(self):
        article = self.file('incoming/_Prepare/base64.md', '<a class="file" href="data:application/pdf;base64,AQID"><b>附件</b></a>')
        self.answers = iter(['files'])
        extract(self.ctx, article)
        self.assertEqual(read(article), '<a class="file" href="/files/1.pdf" download><b>附件</b></a>')

    def test_directory_prompt_retries_outside_and_file_accepts_absolute(self):
        from engine.core import DirectoryPrompt
        root = self.root / 'public'
        directory = root / 'Download/中文 空格'
        directory.mkdir(parents=True)
        file = self.file('public/file.txt', 'file')
        self.answers = iter([str(self.input_root), str(file), str(directory)])
        self.assertEqual(self.ctx.ask_directory('目录', root), directory)
        prompt = DirectoryPrompt('目录', root)
        self.assertEqual(str(prompt), '目录')
        self.assertEqual(prompt.root, root)

    def test_existing_html_styles_and_attribute_escaping(self):
        from engine.formatting import image_html
        result = image_html('<img src="https://x/a.png" alt="a" style="border:1px solid red; height:10rem; max-width:100%;">', '/Picture/a.png', '', False)
        self.assertIn('border:1px solid red', result)
        self.assertIn('max-width: 80%; height: auto;', result)
        self.assertNotIn('height:10rem', result)
        result = image_html('', '/Picture/a.png', 'a"&<b>', True)
        self.assertIn('alt="a&quot;&amp;&lt;b&gt;"', result)

    def test_invalid_metadata_does_not_overwrite_data(self):
        output = self.file('public/data/CTF/catalog.json', '["old"]')
        self.file('src/content/CTF/bad.md', '---\ntags: [\n---\ntext')
        article_data(self.ctx, 'CTF')
        self.assertEqual(read(output), '["old"]')
        self.assertEqual(self.ctx.errors, 1)

    def test_attachment_match_priority(self):
        from engine.formatting import matching_attachments
        title = 'X X XXX'
        exact = Path(title + '.zip')
        folded = Path('x X xXx.rar')
        copies = [Path(f'x X xXx    {suffix}.zip') for suffix in ('(1)', '（1）', '(2）', '（12)')]
        rejected = [Path(f'x X xXx {suffix}.zip') for suffix in ('[1]', '{1}', '(a)', '(1)(2)')]
        self.assertEqual(matching_attachments(copies + [folded, exact], title), [exact])
        self.assertEqual(matching_attachments(copies + [folded], title), [folded])
        self.assertEqual(matching_attachments(rejected + copies, title), copies)

    def test_attachment_underscore_fallback(self):
        from engine.formatting import matching_attachments
        title = 'X X XXX'
        copies = [Path('x_X_xXX_____(7).zip'), Path('X_X XXX.zip')]
        rejected = [Path('X_X_XXX___[7].zip'), Path('X_X_XXX___{7}.zip')]
        preferred = Path('x X xxx （7).zip')
        self.assertEqual(matching_attachments(copies + rejected, title), copies)
        self.assertEqual(matching_attachments(copies + [preferred], title), [preferred])
        self.assertEqual(matching_attachments([Path('AB CD_EF.zip')], 'AB_CD EF'), [])

    def test_wrapped_attachment_priority(self):
        from engine.formatting import matching_attachments
        title = 'X X XXX'
        direct = Path('x_X_xxx_____(7).zip')
        exact = Path('attachment(X X XXX).zip')
        typo = Path('attachmentt(X X XXX).zip')
        folded = Path('attachments（x x xxx).rar')
        variant = Path('attachment(X_x_xXx____（7)).zip')
        self.assertEqual(matching_attachments([exact, direct], title), [direct])
        self.assertEqual(matching_attachments([variant, folded, exact], title), [exact])
        self.assertEqual(matching_attachments([typo, variant, folded], title), [folded])
        self.assertEqual(matching_attachments([typo], title), [])
        self.assertEqual(matching_attachments([variant, Path('attachment[X X XXX].zip')], title), [variant])
        other = Path('attachments(X X XXX).zip')
        self.assertEqual(matching_attachments([exact, other], title), [exact, other])

    def test_prefixed_attachment_priority(self):
        from engine.formatting import matching_attachments
        title = 'X X XXX'
        hyphen = Path('2026-CTF Round-x_X_xXX.zip')
        spaces = Path('2026-CTF Round    x_X_xXX.zip')
        exact = Path('2026-CTF Round-X X XXX.zip')
        wrapped = Path('attachments(x_x_xxx).zip')
        rejected = [Path('Round--x_X_xXX.zip'), Path('Round_x_X_xXX.zip'), Path('Round-x_X_xXX-extra.zip')]
        self.assertEqual(matching_attachments(rejected + [hyphen, spaces], title), [hyphen, spaces])
        self.assertEqual(matching_attachments([hyphen, exact], title), [exact])
        self.assertEqual(matching_attachments([exact, wrapped], title), [wrapped])

    def test_attachment_name_matching(self):
        article = self.file('incoming/_Prepare/a.md', '### 01   First\n#### 题目\n### 02Second\n#### 题目\n### 03 Third\n#### 题目\n')
        for name in ('First.zip', 'Second.zip', 'Third.zip', 'Third.txt'):
            self.file('public/Download/WpCTF/test/' + name, 'fixture')
        self.answers = iter(['test', '', '/', '', ''])
        downloads(self.ctx, article)
        self.assertIn('href="First.zip"', read(article))
        self.assertEqual(read(article).count(' download>'), 1)
        prompts = ''.join(self.logs)
        self.assertIn('匹配到 Second.zip', prompts)
        self.assertNotIn('匹配到 Third', prompts)

    def test_downloads_positions_and_selection(self):
        body = '### 第一题\r\n#### 题目\r\n```text\r\n#### 答案\r\n```\r\n**#### 答案**\r\nflag\r\n'
        file = self.file('incoming/_Prepare/a.md', body)
        self.file('public/Download/WpCTF/test/附件.exe', 'fixture')
        self.answers = iter(['test', 'a', ''])
        downloads(self.ctx, file)
        result = read(file)
        self.assertIn('href="%E9%99%84%E4%BB%B6.exe" download', result)
        self.assertLess(result.index('<a '), result.index('**#### 答案**'))
        self.assertEqual(len(question_positions(result)), 1)
        self.assertEqual(letters(26), 'aa')
        self.answers = iter(['1', ''])
        downloads(self.ctx, file)
        self.assertEqual(read(file).count('<a '), 1)

    def test_download_position_before_hints_and_answer_suffixes(self):
        from engine.formatting import download_sections
        body = ('### 01 Test\n#### 题目\n描述\n##### 子标题\n正文\n'
                '```text\n#### 伪标题\n```\n#### 提示\n提示内容\n#### 答案（题目flag）\nflag\n'
                '### 02 Test\n#### 题目\n描述\n#### 答案：补充\nflag\n')
        file = self.file('incoming/_Prepare/a.md', body)
        self.file('public/Download/WpCTF/test/a.zip', 'fixture')
        self.file('public/Download/WpCTF/test/b.zip', 'fixture')
        self.answers = iter(['test', '1', '1', '2', ''])
        downloads(self.ctx, file)
        result = read(file)
        self.assertEqual(result.count('<a '), 2)
        self.assertIn('href="b.zip"', result)
        self.assertLess(result.index('<a '), result.index('#### 提示'))
        self.assertGreater(result.index('<a '), result.index('##### 子标题'))
        self.assertLess(result.rindex('<a '), result.index('#### 答案：补充'))
        self.assertEqual(len(download_sections('### 题目\n描述\n### 提示\n内容')), 1)
        self.assertEqual(download_sections('```\n### 题目\n```\n<!--\n### 题目\n-->'), [])

    def test_data_schema_paths_dates_and_exclusions(self):
        source = '---\ntitle: Reverse\nstatus: published\npubDate: 2026-10-29\ntags: [xor]\ntype: Reverse\n---\n### 第一题\n#### 过程\n### 第二题\n```\n## 不是真标题\n```\n'
        self.file('src/content/CTF/Practice/A B.md', source)
        self.file('src/content/CTF/_hidden/ignored.md', source)
        self.file('src/content/CTF/Practice/_draft.md', source)
        self.file('src/content/CTF/_Prepare/root.md', source)
        self.file('src/content/CTF/Practice/_nested/deep.md', source)
        article_data(self.ctx, 'CTF')
        cache = json.loads(read(self.root / 'public/data/CTF/questions.json'))
        self.assertEqual(cache, {'practice/a-b': ['第一题', '第二题']})
        tree = json.loads(read(self.root / 'public/data/CTF/catalog.json'))
        article = tree[0]['children'][0]
        self.assertEqual(article['href'], '/wps/CTF/practice/a-b')
        self.assertEqual(article['data']['pubDate'], '2026-10-29T00:00:00.000Z')

    def test_board_preserves_old_records(self):
        self.file('src/data/InfBoard/contacts.json', '{"0": []}')
        self.file('incoming/_Prepare/1.html', '<h2>QQ</h2><p>文本<a href="https://x">链接</a></p><img src="/a" alt="图">')
        board_data(self.ctx)
        data = json.loads(read(self.root / 'src/data/InfBoard/contacts.json'))
        self.assertIn('0', data)
        self.assertEqual(data['1'][0], {'type': 'title', 'level': 2, 'text': 'QQ'})
        self.assertEqual(data['1'][1]['children'][1]['type'], 'link')

    def test_fixes(self):
        result = fix_svg("<svg><image preserveAspectRatio='none'/></svg>")
        self.assertEqual(result.count('preserveAspectRatio="xMinYMin slice"'), 2)
        self.assertEqual(fix_svg(result), result)
        self.assertEqual(single_to_double("const x = 'hi'; // 'comment'"), 'const x = "hi"; // \'comment\'')
        self.assertEqual(single_to_double("const x = /[']/g; const y = `a'b`;"), "const x = /[']/g; const y = `a'b`;")

    def test_safety_cancel_and_all_empty_routes(self):
        with self.assertRaises(ValueError):
            contained_path(self.root, '../outside')
        for coll in ('CTF', 'DF'):
            (self.root / 'src/content' / coll / '_Prepare').mkdir(parents=True)
        self.answers = iter([''] * len(TASKS))
        for task in TASKS:
            run_task(self.ctx, task)
        self.assertTrue(all(line.startswith('[') and line.endswith('\n') for line in self.logs if line.strip()))
        self.ctx.cancelled.set()
        with self.assertRaises(Cancelled):
            self.ctx.write(self.root / 'never.txt', 'no')

    def test_stage_spacing(self):
        self.ctx.log('阶段', '第一步')
        self.ctx.log('成功', '完成')
        self.ctx.log('阶段', '第二步')
        self.assertEqual(self.logs[2], '\n\n')

    def test_external_input_scope_and_backup(self):
        output = self.root / 'blog-output'
        ctx = Context(output, self.logs.append, lambda _: '', source=self.input_root)
        source = self.file('incoming/_Prepare/a.md', '<font>new</font>')
        decoy = self.file('blog-output/src/content/CTF/_Prepare/do-not-touch.md', '<font>old</font>')
        run_task(ctx, '只清理 font')
        self.assertEqual(read(source), 'new')
        self.assertEqual(read(decoy), '<font>old</font>')
        self.assertEqual(read(ctx.backup_root / '_input/a.md'), '<font>new</font>')
        with self.assertRaises(ValueError):
            ctx.write(self.input_root / 'outside.md', 'forbidden')

    def test_rebuild_removes_stale_records_and_uses_actual_location(self):
        output = self.root / 'public/data/CTF'
        self.file('public/data/CTF/catalog.json', '[{"key":"old","href":"/wps/CTF/old","data":{},"children":null}]')
        self.file('public/data/CTF/questions.json', '{"old":["旧题"]}')
        self.file('src/content/CTF/Competition/new.md', '---\ntitle: Reverse\n---\n### 新题\n')
        article_data(self.ctx, 'CTF')
        tree = json.loads(read(output / 'catalog.json'))
        self.assertEqual(tree[0]['children'][0]['href'], '/wps/CTF/competition/new')
        self.assertEqual(len(tree), 1)
        self.assertEqual(json.loads(read(output / 'questions.json')), {'competition/new': ['新题']})

    def test_repairs_only_scan_input_prepare(self):
        source = self.file('incoming/_Prepare/icon.svg', '<svg/>')
        decoy = self.file('src/assets/pictures/background/wp/icon.svg', '<svg/>')
        run_task(self.ctx, '修复 SVG')
        self.assertIn('preserveAspectRatio', read(source))
        self.assertEqual(read(decoy), '<svg/>')

    def test_migrate_images_preserves_html_and_moves_files(self):
        original = '<img src="/Picture/WpCTF/old/a.png?x=1&amp;y=2#part" alt="说明" style="max-width:80%;height:auto;">\r\n<img src="/Picture/WpCTF/old/sub/b.png">'
        article = self.file('incoming/_Prepare/move.md', original)
        old_a = self.file('public/Picture/WpCTF/old/a.png', 'image-a')
        old_b = self.file('public/Picture/WpCTF/old/sub/b.png', 'image-b')
        self.answers = iter(['old', 'new'])
        migrate(self.ctx, article)
        expected = original.replace('/Picture/WpCTF/old/', '/Picture/WpCTF/new/')
        self.assertEqual(read(article), expected)
        self.assertFalse(old_a.exists())
        self.assertFalse(old_b.exists())
        self.assertEqual(read(self.root / 'public/Picture/WpCTF/new/a.png'), 'image-a')
        self.assertEqual(read(self.root / 'public/Picture/WpCTF/new/sub/b.png'), 'image-b')
        self.assertEqual(read(self.ctx.backup_root / 'public/Picture/WpCTF/old/a.png'), 'image-a')

    def test_migrate_shared_image_is_preserved(self):
        article = self.file('incoming/_Prepare/move.md', '<img src="/Picture/WpCTF/old/a.png">')
        old = self.file('public/Picture/WpCTF/old/a.png', 'image')
        other = self.file('src/content/CTF/other.md', '![](/Picture/WpCTF/old/a.png)')
        self.answers = iter(['old', 'new'])
        migrate(self.ctx, article)
        self.assertTrue(old.exists())
        self.assertIn('/Picture/WpCTF/new/a.png', read(article))
        self.assertIn('/Picture/WpCTF/old/a.png', read(other))

    def test_migrate_preserves_shared_image_in_custom_pages(self):
        self.ctx.articles = self.root / 'pages'
        article = self.file('incoming/_Prepare/move.md', '<img src="/Picture/WpCTF/old/a.png">')
        old = self.file('public/Picture/WpCTF/old/a.png', 'image')
        self.file('pages/posts/other.md', '![](/Picture/WpCTF/old/a.png)')
        self.answers = iter(['old', 'new'])
        migrate(self.ctx, article)
        self.assertEqual(read(old), 'image')
        self.assertIn('/Picture/WpCTF/new/a.png', read(article))

    def test_migrate_project_root_ignores_dependencies_backups_and_junctions(self):
        self.ctx.articles = self.root
        article = self.file('incoming/_Prepare/move.md', '<img src="/Picture/WpCTF/old/a.png">')
        old = self.file('public/Picture/WpCTF/old/a.png', 'image')
        for folder in ('.git', 'node_modules', '_editor_backups', 'junction'):
            self.file(folder + '/other.md', '![](/Picture/WpCTF/old/a.png)')
        self.answers = iter(['old', 'new'])
        with patch.object(Path, 'is_junction', lambda p: p.name == 'junction'):
            migrate(self.ctx, article)
        self.assertFalse(old.exists())
        self.assertEqual(read(self.root / 'public/Picture/WpCTF/new/a.png'), 'image')

    def test_migrate_conflict_or_missing_changes_nothing(self):
        original = '<img src="/Picture/WpCTF/old/a.png">'
        article = self.file('incoming/_Prepare/move.md', original)
        old = self.file('public/Picture/WpCTF/old/a.png', 'image')
        new = self.file('public/Picture/WpCTF/new/a.png', 'different')
        self.answers = iter(['old', 'new'])
        with self.assertRaises(ValueError):
            migrate(self.ctx, article)
        self.assertEqual(read(article), original)
        self.assertEqual(read(old), 'image')
        self.assertEqual(read(new), 'different')
        article.write_text('<img src="/Picture/WpCTF/old/missing.png">', encoding='utf-8')
        self.answers = iter(['old', 'new'])
        with self.assertRaises(ValueError):
            migrate(self.ctx, article)


if __name__ == '__main__':
    unittest.main()
