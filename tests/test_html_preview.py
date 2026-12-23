"""Exercise local preview with disposable projects and no browser."""
from http.client import HTTPResponse
from io import BytesIO
import json
from pathlib import Path
from queue import SimpleQueue
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from unittest.mock import Mock

from bs4 import BeautifulSoup

import blog_preview
import html_preview


class LocalRendering(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.packet = dict(file='notes/Hello.md', data={}, body='# Hello', staged={})
        self.theme = self.root / 'theme'
        self.theme.mkdir()
        self.template = self.theme / 'test.html'

    def preview(self, **options):
        text, files, scripts = html_preview.render(self.packet, self.root, '/random/', 'abc', **options)
        return BeautifulSoup(text, 'html.parser'), files, scripts

    def test_default_and_staged_images_without_metadata(self):
        self.packet['body'] = '# 文档\n\n![one](../assets/picture%201.png)\n\n|A|B|\n|-|-|\n|1|2|\n\n~~~python\nprint(3)\n~~~'
        staged = self.root / 'temp'
        staged.write_bytes(b'picture')
        self.packet['staged']['assets/picture 1.png'] = str(staged)
        soup, files, scripts = self.preview()
        self.assertFalse(scripts)
        self.assertEqual(soup.title.text, 'Hello')
        self.assertEqual(soup.h1.text, '文档')
        self.assertEqual(soup.td.text, '1')
        self.assertEqual(soup.code.text.strip(), 'print(3)')
        self.assertEqual(files[soup.img['src']], ('image/png', staged))
        self.assertNotIn(str(self.root), str(soup))
        self.assertFalse((self.root / 'assets').exists())

    def test_article_paths_and_blog_compatibility(self):
        folder = self.root / 'public/Picture/A'
        folder.mkdir(parents=True)
        (folder / '1.png').write_bytes(b'img')
        self.packet.update(data={'imageDir':'/Picture/A'}, body='<img src="1.png">')
        self.assertFalse(self.preview()[1])
        self.packet['blog'] = True
        soup, files, _ = self.preview()
        self.assertEqual(files[soup.img['src']], ('image/png', folder / '1.png'))
        self.packet.update(body='<img src="file:///secret.png"><img src="//remote/pic.png">'
                                '<img src="../../../notes/a.png"><img src="data:image/png;base64,AA==">')
        soup, files, _ = self.preview()
        self.assertFalse(files)
        self.assertEqual([img.get('src') for img in soup.find_all('img')],
                         [None, None, None, 'data:image/png;base64,AA=='])

    def test_templates_escaping_css_fonts_and_trusted_scripts(self):
        self.packet.update(body='测试\n\n<script>bad()</script><a href="javascript:void(0)" onclick="bad()">x</a>',
                           data={'title':'<b>text</b> {{filename}}', 'tags':['x']})
        self.template.write_text(
            '<title>{{title}}</title><span>{{filename}}</span><pre>{{markdown}}</pre>'
            '<s>{{frontmatter}}</s><i>{{wordcount}}</i><main>{{content}}</main>'
            '<link rel="stylesheet" href="style.css"><script src="run.js"></script>',
            encoding='utf8')
        (self.theme / 'style.css').write_text(
            '@import url("sub/base.css"); @import "other.css"; p{background:url(../private.png)}',
            encoding='utf8')
        (self.theme / 'sub').mkdir()
        (self.theme / 'sub/base.css').write_text('@font-face{src:url("../font.woff2")}', encoding='utf8')
        (self.theme / 'other.css').write_text('@import "style.css";', encoding='utf8')
        (self.theme / 'font.woff2').touch()
        (self.theme / 'run.js').touch()
        (self.root / 'private.png').touch()
        soup, files, scripts = self.preview(template=self.template)
        self.assertFalse(scripts)
        self.assertIsNone(soup.script)
        self.assertEqual(soup.title.text, self.packet['data']['title'])
        self.assertEqual(soup.span.text, 'Hello.md')
        self.assertEqual(soup.pre.text, self.packet['body'])
        self.assertEqual(json.loads(soup.s.text), self.packet['data'])
        self.assertTrue(soup.i.text.isdecimal())
        self.assertNotIn('bad()', str(soup.main))
        self.assertNotIn('onclick', soup.main.a.attrs)
        self.assertEqual(len(files), 4)
        css = files[soup.link['href']][1]
        self.assertNotIn(b'private', css)
        self.assertIn(b'@import url("/random/asset/', css)
        self.assertIn(b'@import "/random/asset/', css)
        soup, files, scripts = self.preview(template=self.template, scripts=True)
        self.assertTrue(scripts)
        self.assertEqual(len(soup.select('script')), 1)
        self.assertEqual(soup.script['nonce'], 'abc')
        self.assertEqual(files[soup.script['src']][1], self.theme / 'run.js')

    def test_mod_can_supply_page_or_local_template(self):
        self.template.write_text('<p>{{author}}</p>{{content}}', encoding='utf8')
        with patch('writing_extensions.transform_markdown', return_value='# Changed'), \
             patch('writing_extensions.preview_html') as callback:
            callback.return_value = {'template':str(self.template), 'values':{'author':'<Author>'}}
            soup, _, _ = self.preview(mod=object())
            self.assertEqual(soup.p.text, '<Author>')
            self.assertEqual(soup.h1.text, 'Changed')
            self.assertEqual(callback.call_args.args[1], '# Changed')
            callback.return_value = '<main>{{title}}</main><script>alert(1)</script>'
            soup, _, scripts = self.preview(mod=object())
            self.assertEqual(soup.main.text, '{{title}}')
            self.assertFalse(scripts)

    def test_template_restrictions(self):
        self.template.write_text('<html></html>', encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'content'):
            self.preview(template=self.template)
        self.template.write_text('<script>{{markdown}}</script>', encoding='utf8')
        with self.assertRaisesRegex(ValueError, '脚本'):
            self.preview(template=self.template, scripts=True)
        self.template.write_text('<article>{{content}}</article><script src="{{title}}.js"></script>',
                                 encoding='utf8')
        with self.assertRaisesRegex(ValueError, '脚本'):
            self.preview(template=self.template, scripts=True)

    def test_script_trust_is_explicit_and_still_allows_scriptless_preview(self):
        self.template.write_text('{{content}}', encoding='utf8')
        options = {'preview_mode':'html', 'preview_template':'theme/test.html'}
        editor = SimpleNamespace(body_editor=True, settings=SimpleNamespace(data=options),
                                 document_context=SimpleNamespace(project=self.root))
        with patch.object(blog_preview, 'Preview') as preview, \
             patch('blog_preview.messagebox.askyesno', return_value=False) as confirm:
            for choice in (None, 'true', True):
                editor.blog_preview = None
                options['preview_scripts'] = choice
                blog_preview.toggle(editor)
                self.assertFalse(preview.call_args.kwargs['scripts'])
                self.assertEqual(confirm.called, choice is True)
            confirm.return_value = True
            editor.blog_preview = None
            blog_preview.toggle(editor)
            self.assertTrue(preview.call_args.kwargs['scripts'])

    def test_no_node_session(self):
        editor = SimpleNamespace(settings=SimpleNamespace(data={}), after=lambda *args: 'job',
                                 after_cancel=lambda job: None, document_context=SimpleNamespace(project=self.root))
        with patch('blog_preview._launch') as launch, patch('blog_preview._trace'):
            session = blog_preview.Preview(editor)
            try:
                self.assertEqual(session.inbox.get(timeout=2)['url'], session.local.url)
                launch.assert_not_called()
            finally:
                session.stop(False)

    def test_local_server_scope_refresh_and_retry(self):
        self.template.write_text('<div>{{content}}</div>', encoding='utf8')
        (self.root / 'secret.txt').write_text('sensitive', encoding='utf8')
        inbox = SimpleQueue()
        local = html_preview.LocalPreview(self.root, 'Preview', inbox, template=self.template)
        self.addCleanup(local.stop, False)

        def request(action, *, root=False, headers=None, post=False, expected=200):
            # Drive the HTTP handler with a memory stream. No socket access needed.
            method = 'POST' if post else 'GET'
            path = ('/' if root else local.route) + action
            raw = f'{method} {path} HTTP/1.0\r\n'
            for name, value in {'Host':local.host, **(headers or {})}.items():
                raw += f'{name}: {value}\r\n'
            sock = Mock()
            sock.makefile.return_value = BytesIO((raw + '\r\n').encode())
            output = BytesIO()
            sock.sendall.side_effect = output.write
            html_preview._Request(sock, ('127.0.0.1', 10001), local.http)
            output.seek(0)
            sock.makefile.return_value = output
            with HTTPResponse(sock) as response:
                response.begin()
                self.assertEqual(response.status, expected)
                return response.read()

        def wait_for(check):
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                state = json.loads(request('status/0'))
                if check(state):
                    return state
                time.sleep(.03)
            self.fail(state)

        self.assertIn(b'function viewer()', request(''))
        for action, args in [('secret.txt', {}), ('../secret.txt', {}), ('', {'root':True}),
                             ('status/0', {'headers':{'Origin':'null'}}), ('left', {'post':True}),
                             ('', {'headers':{'Host':'example.net'}})]:
            request(action, expected=404, **args)
        local.submit(dict(self.packet, position=.2))
        first = wait_for(lambda s: s['revision'] == 1)
        self.assertEqual(first['position'], .2)
        self.assertIn('Hello', first['html'])
        self.assertNotIn('html', json.loads(request('status/1')))
        self.template.write_text('invalid', encoding='utf8')
        local.submit(dict(self.packet, body='next'))
        self.assertEqual(wait_for(lambda s: s['error'])['html'], first['html'])
        self.template.write_text('<div>{{content}}</div>', encoding='utf8')
        request('retry', post=True, headers={'Origin':local.origin}, expected=204)
        self.assertIn('next', wait_for(lambda s: s['revision'] == 2)['html'])
        request('scroll/1/0.7', post=True, headers={'Origin':local.origin}, expected=204)
        self.assertEqual(json.loads(request('status/2'))['position'], .2)
        request('scroll/2/0.7', post=True, headers={'Origin':local.origin}, expected=204)
        self.assertEqual(json.loads(request('status/2'))['position'], .7)
