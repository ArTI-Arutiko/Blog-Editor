"""Local HTML preview. No project directory is mounted as a web root."""
from hashlib import sha256
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup
import markdown
from markdown.extensions.fenced_code import FencedCodeExtension
from markdown.extensions.tables import TableExtension
from markdown.extensions.toc import TocExtension
from markdown.extensions.sane_lists import SaneListExtension


DEFAULT_TEMPLATE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{title}}</title>
<style>
:root{color-scheme:dark;font:17px/1.85 "Microsoft YaHei UI",system-ui,sans-serif;
background:#101011;color:#e3e3e5;overflow-wrap:anywhere}
body{max-width:49rem;margin:auto;padding:3rem clamp(18px,5vw,64px) 20vh}
h1,h2,h3,h4,h5,h6{line-height:1.4;color:#fafafa;margin:1.7em 0 .72em}
article>:first-child{margin-top:0}
h1,h2{padding-bottom:.3em;border-bottom:1px solid #353538}
pre,code{font: .93em/1.65 Consolas,monospace;background:#202022;border-radius:5px}
code{padding:.12em .32em}pre{padding:1em 1.2em;border:1px solid #353538;overflow:auto}
pre code{padding:0;font-size:inherit}img{max-width:100%;height:auto;border-radius:6px}
table{display:block;overflow-x:auto;border-collapse:collapse}th,td{padding:.36em .8em;
border:1px solid #414144}th{background:#222225}blockquote{border-left:3px solid #81818a;
padding:0 1em;margin:1.5em 0;color:#bbb}hr{border:0;border-top:1px solid #444}
a{color:#93cfff;text-underline-offset:.19em}
</style></head><body><article>{{content}}</article></body></html>"""

IMAGE_TYPES = {
    '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp',
    '.gif': 'image/gif', '.bmp': 'image/bmp', '.svg': 'image/svg+xml', '.avif': 'image/avif',
    '.apng': 'image/apng', '.ico': 'image/x-icon',
}
STATIC_TYPES = {**IMAGE_TYPES, '.woff2': 'font/woff2', '.woff': 'font/woff', '.otf': 'font/otf',
                '.ttf': 'font/ttf', '.css': 'text/css'}
PLACEHOLDER = re.compile(r'\{\{(\w+)\}\}')
# Quoted @imports and url(...) use the same resolver. Leave @import url(...)
# to the second alternative so the literal "url(" is not read as a filename.
CSS_PATH = re.compile(r'''(?i)(@import\s+(?=["'])|url\(\s*)(["']?)([^)'"\r\n]+)\2''')


def test_template(path):
    path = Path(path)
    if path.suffix.lower() not in ('.html', '.htm') or not path.is_file():
        raise ValueError('请选择现有的 HTML 预览模板。')
    source = path.read_text(encoding='utf-8-sig')
    if '{{content}}' not in source and '{{markdown}}' not in source:
        raise ValueError('模板中需包含 {{content}} 或 {{markdown}} 来放置正文。')
    return source


def _local(base, src, root):
    """Resolve a relative reference without following links outside its allowed tree."""
    url = urlsplit(src)
    if url.netloc or url.scheme or not url.path:
        return None
    name = unquote(url.path)
    if name.startswith(('/', '\\')) or any(c in name for c in ':\0\\'):
        return None
    path = Path(os.path.abspath(base / name))
    if path.is_relative_to(root) and path.resolve() == path:
        return path
    return None


def _clean(soup, *, template=False):
    blocked = 'base, iframe, frame, frameset, object, embed, form, meta[http-equiv]'
    if not template:
        blocked += ',script, style, link'
    for tag in soup.select(blocked):
        tag.decompose()
    for tag in soup.find_all(True):
        for key in list(tag.attrs):
            if key.lower().startswith('on') or key in ('srcset', 'nonce', 'ping', 'srcdoc'):
                del tag[key]
        if tag.name == 'a' and not tag.get('href', '').startswith('#'):
            tag.attrs.pop('href', None)
        if tag.name == 'link' and 'stylesheet' not in tag.get('rel', []):
            tag.decompose()


class Resources:
    """Give the viewer opaque, short-lived URLs for referenced assets only."""
    def __init__(self, route):
        self.route = route
        self.files = {}
        self.urls = {}

    def register(self, path, kind, css_root=None):
        if path in self.urls:
            return self.urls[path]
        if not path.is_file():
            return ''
        stat = path.stat()
        source = f'{path}:{stat.st_mtime_ns}:{stat.st_size}'
        url = self.route + 'asset/' + sha256(source.encode()).hexdigest()
        self.urls[path] = url
        content = path
        if kind == 'text/css':
            content = self.css(path.read_text(encoding='utf-8-sig'), path.parent, css_root).encode()
        self.files[url] = (kind, content)
        return url

    def static(self, src, base, root, *, script=False):
        if src.lower().startswith('data:') and not script:
            return src
        path = _local(base, src, root)
        if not path:
            return ''
        types = {'.js': 'text/javascript', '.mjs': 'text/javascript'} if script else STATIC_TYPES
        kind = types.get(path.suffix.lower())
        return self.register(path, kind, root) if kind else ''

    def css(self, source, base, root):
        def rewrite(match):
            src = match[3].strip()
            if src.startswith(('#', 'data:')):
                return match[0]
            return match[1] + '"' + self.static(src, base, root) + '"'
        return CSS_PATH.sub(rewrite, source)

    def article(self, soup, packet, project):
        from article_checks import IMAGE, Reference, asset_path, project_asset, relative_asset
        document = project / packet['file']
        for tag in soup.select('img[src]'):
            src = tag.attrs.pop('src')
            if src.lower().startswith('data:image/'):
                tag['src'] = src
                continue
            try:
                if src in packet.get('resolved', {}):
                    target = project_asset(project, Path(packet['resolved'][src]))
                elif packet.get('blog'):
                    url = urlsplit(src)
                    if url.netloc or url.scheme:
                        continue
                    target = asset_path(project, packet['data'], Reference(IMAGE, src, 0))
                else:
                    target = relative_asset(project, document, src)
                if target.suffix.lower() not in IMAGE_TYPES:
                    continue
                staged = packet['staged'].get(target.relative_to(project).as_posix())
                value = self.register(Path(staged) if staged else target, IMAGE_TYPES[target.suffix.lower()])
                if value:
                    tag['src'] = value
            except (ValueError, OSError, RuntimeError):
                continue


def _value(value):
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False, default=str)
    return escape(str(value), quote=True)


def render(packet, project, route, nonce, *, template=None, scripts=False, mod=None):
    """Render one immutable draft. Never read Tk state from this thread."""
    body = packet['body']
    if mod is not None:
        import writing_extensions
        body = writing_extensions.transform_markdown(mod, body)
    content = markdown.markdown(body, extensions=[
        FencedCodeExtension(), TableExtension(), TocExtension(), SaneListExtension()])
    resources = Resources(route)
    article = BeautifulSoup(content, 'html.parser')
    _clean(article)
    resources.article(article, packet, project)
    content = str(article)
    data, file = packet['data'], Path(packet['file'])
    fields = dict(title=data.get('title') or file.stem, filename=file.name, markdown=body,
                  frontmatter=data)
    full_page = False
    if mod is not None:
        result = writing_extensions.preview_html(mod, body, content)
        if isinstance(result, dict):
            template = Path(result['template'])
            fields.update(result.get('values', {}))
        elif isinstance(result, str) and result.strip():
            source, full_page = result, True
        else:
            raise ValueError('预览模组未返回 HTML 或模板。')
    if not full_page:
        source = test_template(template) if template else DEFAULT_TEMPLATE
        if '{{wordcount}}' in source:
            from writing_markup import statistics
            fields['wordcount'] = statistics(body).split()[0]
    page = BeautifulSoup(source, 'html.parser')
    _clean(page, template=True)
    base = template.resolve().parent if template else None
    for tag in page.select('script'):
        if not (scripts and base and mod is None):
            tag.decompose()
            continue
        if PLACEHOLDER.search(str(tag)):
            raise ValueError('请将模板变量放在 HTML 中，避免将文章内容用作脚本。')
        if tag.has_attr('src'):
            url = resources.static(tag['src'], base, base, script=True)
            if not url:
                raise ValueError('脚本应位于模板目录内，且扩展名为 .js 或 .mjs。')
            tag['src'] = url
        tag['nonce'] = nonce
    if base:
        for tag in page.select('img[src],link[href]'):
            key = 'src' if tag.name == 'img' else 'href'
            mapped = resources.static(tag[key], base, base)
            if mapped:
                tag[key] = mapped
            else:
                del tag[key]
        for tag in page.select('style'):
            if tag.string:
                tag.string = resources.css(str(tag.string), base, base)
        for tag in page.select('[style]'):
            tag['style'] = resources.css(tag['style'], base, base)

    def insert(match):
        key = match[1]
        if key == 'content':
            return content
        return _value(fields[key]) if key in fields else match[0]

    rendered = str(page) if full_page else PLACEHOLDER.sub(insert, str(page))
    return rendered, resources.files, bool(page.find('script'))


class _Request(BaseHTTPRequestHandler):
    """Restrict all browser requests to this session's loopback URL and resource map."""
    def log_message(self, *args):
        pass  # Never log the session token or user content.

    def reply(self, code=404, content=b'', kind='text/plain', *, csp=None, asset=False):
        if isinstance(content, str):
            content = content.encode()
        self.send_response(code)
        self.send_header('Content-Type', kind + ('; charset=utf-8' if kind.startswith('text/') else ''))
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', csp or "sandbox; default-src 'none'")
        if asset:
            # Script-enabled templates use an opaque-origin iframe. Only a registered
            # asset can be read there. Status, draft and control routes stay private.
            self.send_header('Access-Control-Allow-Origin', 'null')
        else:
            self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.end_headers()
        self.wfile.write(content)

    def serve(self):
        session = self.server.session
        origin = self.headers.get('Origin')
        if self.headers.get('Host') != session.host or not self.path.startswith(session.route):
            return self.reply()
        action = self.path[len(session.route):]
        if self.command == 'GET' and action.startswith('asset/'):
            asset = session.files.get(self.path)
            if not asset or origin not in (None, 'null', session.origin):
                return self.reply()
            kind, data = asset
            if isinstance(data, Path):
                if data.resolve() != data or not data.is_file():
                    return self.reply()
                data = data.read_bytes()
            return self.reply(200, data, kind, asset=True)
        if self.command == 'POST':
            if origin != session.origin:
                return self.reply()
            session.receive(action)
            return self.reply(204)
        if origin not in (None, session.origin):
            return self.reply()
        if not action:
            session.pulse('opened')
            return self.reply(200, session.page, 'text/html', csp=session.csp)
        if re.fullmatch(r'status/[0-9]{1,16}', action):
            state = session.status(int(action[7:]))
            return self.reply(200, json.dumps(state, ensure_ascii=False), 'application/json')
        self.reply()

    def do_GET(self):
        try:
            self.serve()
        except OSError:
            pass  # The browser can discard a request on any refresh or close.

    do_POST = do_GET


class LocalPreview:
    """Coalesce incoming edits while rendering off the Tk and HTTP threads."""
    def __init__(self, project, title, inbox, *, template=None, scripts=False, keep=True):
        self.project, self.inbox = project, inbox
        self.template, self.scripts = template, scripts
        self.state = dict(revision=0, html='', sync=0, position=0, error='', close=False,
                          scripts=False, keep=keep)
        self.files = {}
        self.lock = threading.RLock()
        self.todo, self.stopped = threading.Event(), threading.Event()
        self.draft = self.leave = None
        self.displayed = False
        self.heartbeat = 0
        self.route = '/' + secrets.token_hex(24) + '/'
        self.nonce = secrets.token_hex(24)
        # Share the viewer and its retry protocol with Astro, without importing Node.
        module = Path(__file__).with_name('blog_preview.mjs').read_text(encoding='utf8')
        js = module[module.index('function viewer()'):module.index('\nlet page =')]
        self.csp = (f"default-src 'none'; script-src 'nonce-{self.nonce}'; connect-src 'self'; "
                    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'; frame-src 'self'; "
                    "img-src 'self' data:; style-src 'self' 'unsafe-inline'; font-src 'self' data:")
        self.page = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>{escape(title)} · 文档预览</title>
<style>body{{margin:0;background:#101011;color:#eee;font:16px 'Microsoft YaHei UI',sans-serif}}
iframe{{position:absolute;inset:0;border:0;width:100%;height:100%}}output{{position:fixed;z-index:2;
left:16px;top:16px;right:16px;background:#242424ef;padding:14px;border-radius:8px}}output:empty{{display:none}}
button{{color:#eee;background:#444;border:1px solid #666;padding:.3em .8em;border-radius:5px}}</style>
<body><output></output><script nonce="{self.nonce}">({js})()</script></body></html>"""
        self.http = ThreadingHTTPServer(('127.0.0.1', 0), _Request)
        self.http.session = self
        self.host = '127.0.0.1:' + str(self.http.server_port)
        self.origin = 'http://' + self.host
        self.url = self.origin + self.route
        threading.Thread(target=self.http.serve_forever, args=(.1,), daemon=True).start()
        threading.Thread(target=self.draw, daemon=True).start()

    def submit(self, packet, mod=None):
        with self.lock:
            if 'position' in packet:
                self.state['position'] = packet['position']
                self.state['sync'] += 1
            if 'file' in packet:
                self.draft = (packet, mod)
                self.todo.set()

    def draw(self):
        while self.todo.wait():
            if self.stopped.is_set():
                return
            with self.lock:
                self.todo.clear()
                target = self.draft
            packet, mod = target
            try:
                html, files, enabled = render(packet, self.project, self.route, self.nonce,
                                              template=self.template, scripts=self.scripts, mod=mod)
                with self.lock:
                    if target is self.draft or packet['file'] == self.draft[0]['file']:
                        self.files = files
                        self.state.update(revision=self.state['revision'] + 1, html=html,
                                          scripts=enabled, error='')
            except Exception as error:
                # An invalid template or failed extension must not take the viewer down.
                with self.lock:
                    self.state.update(error='本次预览未更新。' + str(error)[:350])

    def pulse(self, event):
        with self.lock:
            if self.leave:
                self.leave.cancel()
                self.leave = None
            now = time.monotonic()
            if event == 'opened':
                self.displayed = False
            elif event == 'displayed' and not self.displayed:
                self.displayed = True
            elif now - self.heartbeat < 1:
                return
            else:
                event = 'alive'
            self.heartbeat = now
            self.inbox.put(dict(viewer=event))

    def status(self, revision):
        with self.lock:
            self.pulse('displayed' if revision else 'alive')
            result = self.state.copy()
            if revision == result['revision']:
                result.pop('html')
            return result

    def receive(self, action):
        with self.lock:
            pos = re.fullmatch(r'scroll/(\d{1,16})/(0(?:\.\d+)?|1(?:\.0+)?)', action)
            if pos and int(pos[1]) == self.state['revision']:
                self.state['position'] = float(pos[2])
                self.inbox.put(dict(position=self.state['position']))
            elif action == 'retry' and self.state['error']:
                self.todo.set()
            elif action == 'left':
                self.inbox.put(dict(viewer='leaving'))
                if self.leave:
                    self.leave.cancel()
                self.leave = threading.Timer(5, self.inbox.put, args=({'pageLeft': True},))
                self.leave.daemon = True
                self.leave.start()

    def stop(self, dismiss):
        with self.lock:
            if self.leave:
                self.leave.cancel()
            self.state['close'] = dismiss
            self.stopped.set()
            self.todo.set()

        def shutdown():
            self.http.shutdown()
            self.http.server_close()
        # Give the viewer a final poll to receive the explicit close request.
        timer = threading.Timer(1.6 if dismiss else 0, shutdown)
        timer.daemon = True
        timer.start()
