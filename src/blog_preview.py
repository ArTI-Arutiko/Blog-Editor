"""Browser lifecycle shared by local Markdown, HTML, mod and Astro previews."""
from pathlib import Path
import ctypes
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import tkinter as tk
from tkinter import messagebox
import webbrowser

from editor_settings import DEFAULT_APP_NAME, resolve_path
from engine.core import split_markdown
from html_preview import LocalPreview, test_template


def _browsers():
    # Prefer Chrome. Some Edge installations exit cleanly shortly after the
    # first navigation in a fresh app profile, before displaying the article.
    for name in ('Google/Chrome/Application/chrome.exe', 'Microsoft/Edge/Application/msedge.exe'):
        for home in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA'):
            if os.getenv(home):
                browser = Path(os.environ[home]) / name
                if browser.is_file():
                    yield browser
                    break


def _browser():
    return next(_browsers(), None)


def _spawn(*args, **options):
    """Do not pass PyInstaller's temporary DLL search path to Node or Chromium."""
    if sys.platform != 'win32' or not getattr(sys, 'frozen', False):
        return subprocess.Popen(*args, **options)
    kernel = ctypes.windll.kernel32
    previous = ctypes.create_unicode_buffer(32768)
    length = kernel.GetDllDirectoryW(len(previous), previous)
    if not 0 < length < len(previous) or not kernel.SetDllDirectoryW(None):
        return subprocess.Popen(*args, **options)
    try:
        return subprocess.Popen(*args, **options)
    finally:
        kernel.SetDllDirectoryW(previous.value)


def _trace(event):
    """Bounded local diagnostics. Never log the URL, document or exception text."""
    home = os.getenv('LOCALAPPDATA')
    if not home:
        return
    log = Path(home) / 'ArTIEditor' / 'preview.log'
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        mode = 'w' if log.exists() and log.stat().st_size >= 64 * 1024 else 'a'
        with log.open(mode, encoding='utf8') as stream:
            stream.write(time.strftime('%Y-%m-%d %H:%M:%S ') + event + '\n')
    except OSError:
        pass


class ViewerSession:
    """A browser launcher may exit while the real window continues polling."""
    def __init__(self):
        self.displayed = False
        self.leaving = False
        self.exited = False
        self.deadline = 0

    def activity(self, now, event='alive'):
        self.displayed |= event == 'displayed'
        self.leaving = event == 'leaving'
        self.deadline = now + 5

    def check_exit(self, code, now):
        if not self.exited:
            self.exited = True
            self.deadline = now + 5
            _trace(f'browser process exited ({code})')
        if now < self.deadline:
            return None
        if not self.displayed:
            _trace('exit before first frame' + (' (page left)' if self.leaving else ''))
        # A launcher can exit with code 0 even if the first frame never arrived.
        # A pagehide beacon still lets the user cancel a slow startup.
        if not self.displayed and not self.leaving:
            return 'fallback'
        return 'error' if code else 'closed'


def _launch(project, app_name=DEFAULT_APP_NAME):
    node = shutil.which('node')
    if not node:
        raise ValueError('请先安装博客所需的 Node.js 22.12 或更新版本，再开启实时预览。')
    if not (project / 'astro.config.mjs').is_file() or not (project / 'node_modules/astro').is_dir():
        raise ValueError('此博客缺少 astro.config.mjs 或 Astro 依赖。请检查博客目录并安装项目依赖。')
    script = Path(__file__).resolve().with_suffix('.mjs')
    if not script.is_file():
        raise ValueError('找不到预览模块 blog_preview.mjs，请检查应用安装。')
    return _spawn([node, str(script)], cwd=project, stdin=subprocess.PIPE,
                  env={**os.environ, 'EDITOR_DISPLAY_NAME': app_name},
                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                  encoding='utf8', errors='replace',
                  creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def _snapshot(editor, project, *, astro=True):
    text = editor.body_editor
    file = Path(editor.document_path).resolve().relative_to(project)
    data = split_markdown(editor.document_front)[0]
    if astro:
        data.setdefault('title', file.stem)
        if not isinstance(data.get('tags'), list):
            data['tags'] = []
    root = project / 'public' if astro else project
    staged = {Path(target).relative_to(root).as_posix(): str(temp)
              for target, temp in text.assets.staged.items() if Path(target).is_relative_to(root)}
    resolved = {} if astro else {url: str(path) for (doc, kind, url, _), path in
                                 getattr(text.assets, 'resolved', {}).items()
                                 if kind == 'image' and doc == editor.document_path}
    return dict(body=text.get('1.0', 'end-1c'), file=file.as_posix(), data=data,
                staged=staged, resolved=resolved, blog=getattr(text.assets, 'blog', astro))


def preview_mode(options, project):
    chosen = options.get('preview_mode')
    if chosen is None and (project / 'src/layouts/WPs/WPSlug.astro').is_file() and (
            project / 'astro.config.mjs').is_file():
        return 'astro'
    return chosen if chosen in ('astro', 'html', 'mod') else 'default'


def _position(text):
    start, end = text.yview()
    return round(min(1., max(0., start / max(.00001, 1. - end + start))), 5)


class Preview:
    """Keep one browser view across editor tabs. Only Astro needs Node."""
    def __init__(self, editor, *, mode='default', template=None, scripts=False):
        self.editor = editor
        self.project = Path(editor.document_context.project).resolve()
        self.mode = mode
        options = editor.settings.data
        self.live = options.get('preview_live') is not False
        self.sync = options.get('preview_sync') is not False
        self.keep = options.get('preview_keep_position') is not False
        self.inbox, self.outbox = queue.SimpleQueue(), queue.SimpleQueue()
        app_name = getattr(editor, 'app_name', DEFAULT_APP_NAME)
        self.node = self.local = None
        if mode == 'astro':
            self.node = _launch(self.project, app_name)
        else:
            self.local = LocalPreview(self.project, app_name, self.inbox, template=template,
                                      scripts=scripts, keep=self.keep)
            self.inbox.put({'url': self.local.url})
        self.stopped = threading.Event()
        self.page_left = self.dismiss = False
        self.geometry = None
        self.browser = None
        self.viewer = ViewerSession()
        self.browsers = iter(_browsers())
        self.last = self.position = None
        self.check_at = 0
        self.url = None
        self.job = editor.after(10, self.tick)
        _trace('start')
        if self.node:
            threading.Thread(target=self.read, daemon=True).start()
            threading.Thread(target=self.write, daemon=True).start()

    def read(self):
        error = ''
        with self.node.stdout as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                except ValueError:
                    if 'Error' in line:
                        error = line[:240]
                    continue
                if isinstance(record, dict):
                    self.inbox.put(record)
        code = self.node.wait()
        if not self.stopped.is_set():
            _trace(f'node process exited ({code})')
        self.inbox.put({'error': error or f'预览进程意外停止（退出码 {code}），请检查 Node.js 和博客依赖。'})

    def write(self):
        # A cold Node startup or a large code block must not block Tk on a full pipe.
        try:
            with self.node.stdin as stream:
                while not self.stopped.is_set():
                    packet = self.outbox.get()
                    if packet is None:
                        break
                    stream.write(json.dumps(packet, ensure_ascii=False, default=str) + '\n')
                    stream.flush()
                # EOF alone could mean a broken pipe. Only ask the browser to
                # close when Editor explicitly requested it.
                if self.dismiss:
                    stream.write('{"close":true}\n')
                    stream.flush()
        except (OSError, ValueError):
            if not self.stopped.is_set():
                self.inbox.put({'error':'与本地预览进程的连接中断。请重新打开博客预览。'})

    def open_browser(self, url):
        if not re.fullmatch(r'http://127\.0\.0\.1:\d{1,5}/[0-9a-f]{48}/', url):
            raise ValueError('预览地址无效。')
        self.url = url
        browser = next(self.browsers, None)
        if not browser:
            _trace('default browser')
            if not webbrowser.open_new(url):
                raise ValueError('请安装 Edge 或 Chrome 后重试。')
            return
        from ctypes.wintypes import RECT
        app = self.editor
        rect = RECT(0, 0, app.winfo_screenwidth(), app.winfo_screenheight())
        ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0)
        scale = app.ui_scale
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        minimum, _ = app.minsize()
        split = max(minimum + 16, round(width * .56))
        original = app.state()
        if original == 'zoomed':
            app.state('normal')
            app.update_idletasks()
        self.geometry = original, app.geometry()
        # On a narrow screen allow the preview to overlap the sidebar instead of
        # shrinking the main window below its existing minimum size.
        left = rect.left + min(split, max(0, width - round(380 * scale)))
        self.window_args = [
            '--window-position=' + str(round(left / scale)) + ',' + str(round(rect.top / scale)),
            '--window-size=' + str(round((rect.right - left) / scale)) + ',' + str(round(height / scale))]
        try:
            self.start_browser(browser)
        except OSError:
            alternate = next(self.browsers, None)
            if not alternate:
                raise
            self.start_browser(alternate)
        app.geometry(f'{split-16}x{height-round(45*scale)}+{rect.left}+{rect.top}')

    def start_browser(self, browser):
        # A separate profile keeps drafts out of the user's normal browser cache
        # and prevents a running browser session from reusing its own geometry.
        profile = TemporaryDirectory(prefix='arti-browser-', ignore_cleanup_errors=True)
        args = [str(browser), '--app=' + self.url, '--user-data-dir=' + profile.name,
                '--no-first-run', '--no-default-browser-check', '--disable-background-networking',
                '--disable-background-mode', '--disable-sync', *self.window_args]
        _trace('launch ' + browser.name)
        self.viewer = ViewerSession()
        process = self.browser = _spawn(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL)
        def cleanup():
            # The process may only have handed the window to another process.
            # Keep its profile available until the preview session also ends.
            process.wait()
            self.stopped.wait()
            if self.node:
                self.node.wait()
            profile.cleanup()
        threading.Thread(target=cleanup, daemon=True).start()

    def check_browser(self, now):
        if self.browser is None or (code := self.browser.poll()) is None:
            return
        result = self.viewer.check_exit(code, now)
        if result == 'fallback':
            alternate = next(self.browsers, None)
            if not alternate:
                raise ValueError('预览浏览器未能连接到本机服务。请检查 Chrome 或 Edge 后重试。')
            self.start_browser(alternate)
        elif result == 'error':
            raise ValueError(f'预览浏览器意外退出（退出码 {code}）。请重新打开博客预览。')
        return result == 'closed'

    def tick(self):
        if self.stopped.is_set():
            return
        self.job = None
        app = self.editor
        text = getattr(app, 'body_editor', None)
        if not text or not text.winfo_exists() or Path(app.document_context.project).resolve() != self.project:
            close(app, 'document left')
            return
        try:
            while not self.inbox.empty():
                msg = self.inbox.get()
                if 'error' in msg:
                    raise ValueError(msg['error'])
                if msg.get('viewer') in ('opened', 'alive', 'leaving', 'displayed'):
                    if msg['viewer'] != 'alive':
                        _trace('page ' + msg['viewer'])
                    self.viewer.activity(time.monotonic(), msg['viewer'])
                if msg.get('pageLeft'):
                    # A reload can race the unload beacon. Drain the queue
                    # before acting, in case the same page already reconnected.
                    self.page_left = True
                elif msg.get('viewer'):
                    self.page_left = False
                if 'url' in msg:
                    self.open_browser(msg['url'])
                if self.sync and 'position' in msg and self.last and self.last['file'] == Path(app.document_path).relative_to(self.project).as_posix():
                    top, bottom = text.yview()
                    text.yview_moveto(min(1., max(0., float(msg['position']))) * (1. - bottom + top))
                    self.position = _position(text)
            now = time.monotonic()
            if self.check_browser(now) or (self.page_left and self.browser is None):
                close(app, 'viewer left', dismiss=False)
                return
            packet = {}
            if now >= self.check_at:
                self.check_at = now + .55
                if self.live or not self.last or self.last['file'] != Path(app.document_path).relative_to(self.project).as_posix():
                    draft = _snapshot(app, self.project, astro=self.mode == 'astro')
                    if draft != self.last:
                        packet.update(draft, keep=self.keep)
                        self.last = draft
            current = _position(text) if self.sync else None
            if self.sync and current != self.position:
                self.position = packet['position'] = current
            if packet:
                if self.local:
                    # Capture this document's identity on Tk before handing work to
                    # the renderer. A later tab switch must not redirect a callback.
                    mod = None
                    if self.mode == 'mod' and 'file' in packet:
                        mod = SimpleNamespace(settings=app.settings, mods=app.mods,
                                              document_path=app.document_path, document_front=app.document_front,
                                              document_context=app.document_context, app_name=app.app_name)
                    self.local.submit(packet, mod)
                else:
                    self.outbox.put(packet)
            self.job = app.after(75, self.tick)
        except (tk.TclError, ValueError, OSError) as error:
            close(app, 'failed ' + type(error).__name__, dismiss=False)
            messagebox.showerror('博客预览', str(error), parent=app)

    def stop(self, dismiss=True):
        self.dismiss = dismiss
        self.stopped.set()
        self.outbox.put(None)
        if self.local:
            self.local.stop(dismiss)
        if self.job is not None:
            self.editor.after_cancel(self.job)
        if self.geometry:
            state, geometry = self.geometry
            self.editor.geometry(geometry)
            if state == 'zoomed':
                self.editor.state(state)
        if not self.node:
            return
        # Closing stdin shuts the worker even when the main program exits.
        def reap():
            try:
                self.node.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.node.terminate()
                self.node.wait()
        threading.Thread(target=reap, daemon=True).start()


def close(editor, reason='editor close', *, dismiss=True):
    preview = getattr(editor, 'blog_preview', None)
    if preview is not None:
        editor.blog_preview = None
        _trace(reason)
        preview.stop(dismiss=dismiss)


def toggle(editor):
    if getattr(editor, 'blog_preview', None) is not None:
        close(editor)
    elif getattr(editor, 'body_editor', None):
        try:
            project = Path(editor.document_context.project).resolve()
            options = editor.settings.data
            mode = preview_mode(options, project)
            trusted = getattr(editor, '_preview_trusted', set())
            if mode == 'astro' and project not in trusted:
                if not messagebox.askyesno('信任此博客的预览配置？',
                        f'博客目录\n{project}\n\n预览会运行这里的 Astro 配置和插件。'
                        '编辑器只把草稿传给本机预览，不会保存或发布文章。'
                        '\n\n仅在信任此目录时继续。本次启动期间记住此选择。',
                        parent=editor, default=messagebox.NO):
                    return
                editor._preview_trusted = trusted | {project}
            template, scripts = None, False
            if mode == 'html':
                template = resolve_path(options.get('preview_template'), project)
                if not template:
                    raise ValueError('请先在设置中选择 HTML 模板。')
                test_template(template)
                if options.get('preview_scripts') is True:
                    scripts = messagebox.askyesno(
                        '允许此模板运行脚本？',
                        f'{template}\n\n脚本可以读取预览中的文章。请确认你信任模板及其引用的本地脚本。'
                        '\n选择“否”仍可预览，所有模板脚本会停用。',
                        parent=editor, default=messagebox.NO)
            editor.blog_preview = Preview(editor, mode=mode, template=template, scripts=scripts)
        except (OSError, ValueError) as error:
            _trace('startup failed ' + type(error).__name__)
            messagebox.showerror('博客预览', str(error), parent=editor)
