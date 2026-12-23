"""Local reference index, backlinks and non-destructive prepublication checks.

All reported rows count from the start of the body (the same rows as BodyEditor).
The scanner only reads local files within the configured blog.
"""
from bisect import bisect_right
from dataclasses import dataclass
from functools import lru_cache
import html
import os
from pathlib import Path
import re
import time
import tkinter as tk
from tkinter import ttk
from urllib.parse import unquote, urlsplit

import yaml

from body_editor import FENCE, MATH, mask_inline_code, math_source
from editor_theme import PANEL, TEXT
from engine.core import normalized_path, read, split_document


@dataclass(frozen=True)
class Reference:
    kind: str
    url: str
    line: int


@dataclass(frozen=True)
class Issue:
    path: Path
    line: int
    message: str


IMAGE = '图片'
FILE = '附件'
LINK = '链接'
BASES = {IMAGE: ('imageDir', 'Picture'), FILE: ('downloadDir', 'Download')}
COMMENT = re.compile(r'<!--.*?(?:-->|\Z)', re.S)
HEADING = re.compile(r'^ {0,3}(#{1,6})(?:[ \t]+(.*)|$)')
REFERENCE = re.compile(
    r'<(?P<tag>img|a)\b(?P<attrs>(?:[^<>"\']|"[^"]*"|\'[^\']*\')*)>'
    r'|(?P<image>!\\?)?\[(?:\\.|[^\\\]\n])*\]\('
    r'(?P<url><[^>\n]+>|(?:\\.|[^\\()\n]|\([^()\n]*\))+?)(?:\s+"[^"]*")?\)',
    re.I)
ATTR = re.compile(r'''([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?''')
READ_ERRORS = (OSError, ValueError, RuntimeError, yaml.YAMLError)


def _blank(match):
    return re.sub(r'[^\n]', ' ', match[0])


def prose(body):
    """Blank examples without changing source line numbers."""
    lines, fence, comment = [], None, False
    for row, line in enumerate(body.split('\n'), 1):
        match = FENCE.match(line)
        if fence:
            if match and match[1].startswith(fence[0]) and not match[2].strip():
                fence = None
            lines.append('')
        elif not comment and match:
            fence = match[1], row
            lines.append('')
        else:
            visible = mask_inline_code(line)
            i = 0
            # A fence inside an HTML comment is not a code block.
            while True:
                pos = visible.find('-->' if comment else '<!--', i)
                if pos < 0:
                    break
                i = pos + (3 if comment else 4)
                comment = not comment
            lines.append(visible)
    return COMMENT.sub(_blank, '\n'.join(lines)), fence[1] if fence else None


def _references(source):
    starts = [0] + [m.end() for m in re.finditer('\n', source)]
    for match in REFERENCE.finditer(source):
        if match['tag']:
            attrs = {m[1].lower(): m[2] or m[3] or m[4] or ''
                     for m in ATTR.finditer(match['attrs'])}
            if match['tag'].lower() == 'img':
                kind, url = IMAGE, attrs.get('src', '')
            else:
                if 'href' not in attrs:
                    continue
                kind, url = (FILE if 'download' in attrs else LINK), attrs['href']
        else:
            kind = IMAGE if match['image'] else LINK
            url = re.sub(r'\\([()[\]])', r'\1', match['url'].strip('<>'))
        url = html.unescape(url.strip())
        # Skip external sites and inline data without requesting anything.
        if not re.match(r'^(?:[a-z][a-z\d+.-]*:|//)', url, re.I):
            yield Reference(kind, url, bisect_right(starts, match.start()))


def references(body):
    return _references(prose(body)[0])


def _inside(root, path):
    """Check lexical containment before touching disk, then exclude redirects."""
    target = Path(os.path.normpath(path))
    if (target.is_relative_to(root)
            and not any(':' in part for part in target.relative_to(root).parts)
            and target.resolve() == target):
        return target
    raise ValueError('路径不在博客目录内')


def asset_dir(project, data, kind):
    field, base = BASES[kind]
    value = unquote(str(data.get(field) or '').strip()).replace('\\', '/')
    if not value.startswith(f'/{base}/'):
        raise ValueError('未设置 ' + field)
    return _inside(project / 'public' / base, project / 'public' / value.lstrip('/'))


def asset_path(project, data, ref):
    name = unquote(urlsplit(ref.url).path).replace('\\', '/')
    if not name or name.startswith('//'):
        raise ValueError('资源地址无效')
    if name.startswith('/'):
        return _inside(project / 'public', project / 'public' / name[1:])
    base = asset_dir(project, data, ref.kind)
    return _inside(base, base / name)


def project_asset(project, path):
    """Validate a document-relative file or a destination from an extension."""
    target = _inside(project, path)
    relative = target.relative_to(project)
    if any(part.casefold() in {'.git', '_editor_backups', 'node_modules'}
           or getattr(os.path, 'isreserved', lambda _: False)(part)
           or part.endswith((' ', '.')) for part in relative.parts):
        raise ValueError('请选择项目内的普通资源目录')
    return target


def relative_asset(project, document, src):
    url = urlsplit(src.strip())
    name = unquote(url.path).replace('\\', '/')
    if not name or url.scheme or url.netloc or name.startswith('//') or '\0' in name:
        raise ValueError('资源地址无效')
    root = project if name.startswith('/') else document.parent
    return project_asset(project, root / name.lstrip('/'))


def _hidden(relative):
    return any(name.startswith(('_', '.')) for name in relative.parts)


def articles(root, *, hidden=False, suffixes=('.md',)):
    if root.resolve() != root:
        return
    for directory, folders, names in os.walk(root):
        base = Path(directory)
        folders[:] = sorted(f for f in folders
                            if f.casefold() not in ('node_modules', '.git', '_editor_backups')
                            and (hidden or not f.startswith(('_', '.')))
                            and not (base/f).is_symlink() and not (base/f).is_junction())
        for name in sorted(names):
            if name.lower().endswith(suffixes) and (hidden or not name.startswith(('_', '.'))):
                path = base / name
                if not path.is_symlink():
                    yield path


def _anchors(body):
    visible, _ = prose(body)
    result = {}
    for row, line in enumerate(visible.split('\n'), 1):
        match = HEADING.match(line)
        if match and match[2]:
            base = re.sub(r'[^\w\s-]', '', match[2].strip().lower()).replace(' ', '-')
            label, n = base, 0
            while label in result:
                n += 1
                label = f'{base}-{n}'
            result[label] = row
        for anchor in re.finditer(r'''<[\w-]+\s+[^>]*?\bid=["']([^'"]+)["']''', line, re.I):
            result[anchor[1]] = row
    return result


class LocalLinks:
    """Index permalink aliases once per check, not for every edit."""
    def __init__(self, project, root=None):
        self.project = project
        self.root = root or project / 'src/content'
        self.routes = None
        self.anchors = {}

    def target(self, path, url):
        parts = urlsplit(url)
        name = unquote(parts.path).replace('\\', '/')
        if not name:
            return path if parts.fragment or parts.query else None
        if name.startswith('//'):
            return None
        if name.startswith('/'):
            name = name.rstrip('/')
            if name.lower().startswith('/wps/'):
                if self.routes is None:
                    self.routes = {}
                    for article in articles(self.root):
                        rel = article.relative_to(self.root).as_posix()
                        self.routes['/wps/' + normalized_path(rel)] = article
                route = self.routes.get(name.lower())
                if route:
                    return route
            if not name.lower().endswith('.md'):
                base = self.project / 'public'
                pages = self.project / 'src/pages'
                for root, rel in ((base, name[1:]), (pages, name[1:] + '.astro'),
                                  (pages, name[1:] + '/index.astro' if name else 'index.astro')):
                    target = _inside(root, root / rel)
                    if target.is_file():
                        return target
            prefix = '/' + self.root.relative_to(self.project).as_posix() + '/'
            path = self.root / name.removeprefix(prefix).lstrip('/')
        else:
            path = path.parent / name
        target = _inside(self.root, path)
        if _hidden(target.relative_to(self.root)):
            return None
        if target.is_file():
            return target
        if not target.suffix:
            options = [target / 'index.md']
            if target != self.root:
                options.append(target.with_suffix('.md'))
            for option in options:
                if _inside(self.root, option).is_file():
                    return option
        return None

    def anchor_row(self, target, url, body=None):
        anchor = unquote(urlsplit(url).fragment)
        if not anchor or target.suffix.lower() != '.md':
            return 1
        if target not in self.anchors:
            self.anchors[target] = _anchors(body if body is not None else split_document(read(target))[2])
        anchors = self.anchors[target]
        return anchors.get(anchor) or anchors.get(anchor.lower())


@lru_cache(maxsize=1024)
def _formula_ok(expr):
    """Use the editor's mathtext normalization without allocating preview bitmaps."""
    from matplotlib.mathtext import MathTextParser
    from matplotlib.font_manager import FontProperties
    normalized = math_source(expr)
    if not normalized or len(normalized) > 8192:
        return False
    try:
        MathTextParser('path').parse('$' + normalized + '$', prop=FontProperties(math_fontfamily='cm'))
        return True
    except (ValueError, RuntimeError, OverflowError, RecursionError, IndexError, TypeError):
        return False


def _structure(path, body, source):
    rows = COMMENT.sub(_blank, body).split('\n')
    answer = None
    for num, line in enumerate(source.split('\n'), 1):
        match = HEADING.match(line)
        if not match:
            continue
        if answer and not any(r.strip() for r in rows[answer:num-1]):
            yield Issue(path, answer, '答案尚未填写')
        answer = None
        title = (match[2] or '').strip().strip('#').strip()
        raw = HEADING.match(rows[num-1])
        if not title and (not raw or not (raw[2] or '').strip().strip('#').strip()):
            yield Issue(path, num, '标题为空')
        if title.rstrip('：:').strip() == '答案':
            answer = num
    if answer and not any(r.strip() for r in rows[answer:]):
        yield Issue(path, answer, '答案尚未填写')


def check_steps(project, path, data, body, staged=(), links=None, assets=None):
    """Yield None as a progress tick between potentially expensive validations."""
    source, fence = prose(body)
    if fence:
        yield Issue(path, fence, '代码块缺少结束标记')
    yield from _structure(path, body, source)
    links = links or LocalLinks(project)
    for ref in _references(source):
        try:
            plain = assets is not None and not assets.blog
            attachment = (plain and ref.kind == LINK and
                          Path(unquote(urlsplit(ref.url).path)).suffix.lower() not in ('', '.md', '.mdx'))
            if ref.kind == LINK and not attachment:
                target = links.target(path, ref.url)
                if not target:
                    yield Issue(path, ref.line, '站内链接无效 · ' + ref.url)
                elif not links.anchor_row(target, ref.url, body if path == target else None):
                    yield Issue(path, ref.line, '未找到链接锚点 · ' + ref.url)
            else:
                target = (assets.resolve(ref.url, downloads=ref.kind != IMAGE) if assets is not None
                          else asset_path(project, data, ref))
                if not target.is_file() and target not in staged:
                    yield Issue(path, ref.line, (FILE if attachment else ref.kind) + '不存在 · ' + unquote(ref.url))
        except READ_ERRORS:
            yield Issue(path, ref.line, ref.kind + '路径无效 · ' + ref.url)
        yield None
    source = REFERENCE.sub(_blank, source)
    starts = [0] + [m.end() for m in re.finditer('\n', source)]
    for match in MATH.finditer(source):
        if not _formula_ok(match[match.lastindex]):
            yield Issue(path, bisect_right(starts, match.start()), '编辑器无法预览此公式，请核对 LaTeX')
        yield None
    # Multiline environments exported between single dollars are one formula,
    # not two unrelated unmatched markers.
    rest = MATH.sub(_blank, source)
    environment = re.compile(r'(?<!\\)\$\s*(\\begin\{([^{}]+)\}[^$]*?\\end\{\2\})\s*\$')
    for match in environment.finditer(rest):
        if not _formula_ok(match[1]):
            yield Issue(path, bisect_right(starts, match.start()), '编辑器无法预览此多行公式，请核对 LaTeX')
        yield None
    for n, line in enumerate(environment.sub(_blank, rest).split('\n'), 1):
        if re.search(r'(?<!\\)\$\$|(?<!\S)\\[\[(]|\\[\])](?!\S)|(?<!\\)\$(?![\d.])', line):
            yield Issue(path, n, '请检查公式起止符')


def jump_to(editor, row):
    text = editor.body_editor
    if text is None:
        return
    if text.pending:
        text.render()
    text.tag_remove('sel', '1.0', 'end')
    text.mark_set('insert', f'{row}.0')
    text.yview(f'{row}.0')
    text.focus_set()


def _dialog(editor, parent, title):
    window = tk.Toplevel(parent)
    window.withdraw()
    window.transient(parent)
    window.title(title)
    frame = ttk.Frame(window, padding=14)
    frame.pack(fill='both', expand=True)
    status = ttk.Label(frame, style='Muted.TLabel')
    status.pack(anchor='w', pady=(0, 8))
    table = ttk.Frame(frame)
    table.pack(fill='both', expand=True)
    tree = ttk.Treeview(table, columns=('file', 'line', 'info'), show='headings',
                        height=12, selectmode='browse')
    for name, label, width in (('file', '文档', 175), ('line', '正文行', 65), ('info', '问题', 380)):
        tree.heading(name, text=label)
        tree.column(name, width=round(width * editor.ui_scale), minwidth=45,
                    stretch=name != 'line', anchor='center' if name == 'line' else 'w')
    bar = ttk.Scrollbar(table, command=tree.yview)
    tree.configure(yscrollcommand=bar.set)
    bar.pack(side='right', fill='y')
    tree.pack(side='left', fill='both', expand=True)
    footer = ttk.Frame(frame)
    footer.pack(side='bottom', fill='x', pady=(10, 0))
    return window, frame, status, tree, footer


def _start(editor, window, tree, iterator, done):
    """Keep Tk responsive without calling Tk or mathtext on a background thread."""
    editor.center_dialog(window)
    window.grab_set()
    tree.focus_set()

    def step():
        nonlocal timer
        timer = None
        if not window.winfo_exists():
            return
        until = time.monotonic() + .018
        while time.monotonic() < until:
            try:
                next(iterator)
            except StopIteration:
                done()
                return
        timer = window.after(5, step)

    def cancel(event):
        if event.widget is window and timer is not None:
            window.after_cancel(timer)
    timer = window.after(1, step)
    window.bind('<Destroy>', cancel, add='+')


def _review(editor, parent, project, paths, current=None):
    publishing = current is None
    window, frame, status, tree, footer = _dialog(editor, parent, '发布前检查')
    status.configure(text='正在检查站内链接、图片、附件、公式和章节…')
    preview = tk.Text(frame, height=5, width=10, wrap='word', state='disabled', background=PANEL,
                      foreground=TEXT, relief='flat', padx=8, pady=5)
    preview.pack(fill='x', pady=(8, 0))
    preview.tag_configure('active', foreground='#f2c277')
    issues = {}
    approved = False

    def close(allow=False):
        nonlocal approved
        approved = allow
        window.destroy()

    def selected():
        return issues.get(next(iter(tree.selection()), None))

    def locate(event=None):
        issue = selected()
        if issue and not publishing:
            close()
            jump_to(editor, issue.line)
        return 'break'

    def reveal(event=None):
        issue = selected()
        if not issue:
            return
        preview.configure(state='normal')
        preview.delete('1.0', 'end')
        preview.insert('end', issue.message + '\n')
        try:
            raw = current[1] if current else split_document(read(issue.path))[2]
            lines = raw.split('\n')
            for n in range(max(1, issue.line-1), min(len(lines), issue.line+1)+1):
                preview.insert('end', f'{n}   {lines[n-1][:400]}\n', 'active' if n == issue.line else '')
        except READ_ERRORS:
            pass
        preview.configure(state='disabled')

    links = LocalLinks(project, editor.article_root)

    def scan():
        for i, path in enumerate(paths, 1):
            status.configure(text=f'检查中  {i} / {len(paths)}    {path.name}')
            try:
                if current:
                    data, body, staged = current
                else:
                    data, _, body = split_document(read(path))
                    staged = ()
                for issue in check_steps(project, path, data, body, staged, links,
                                         editor.body_editor.assets if current else None):
                    if issue:
                        add(issue)
                    yield
            except READ_ERRORS as error:
                add(Issue(path, 1, '无法完成检查 · ' + str(error)))
            yield

    def add(issue):
        item = tree.insert('', 'end', values=(issue.path.name, issue.line, issue.message))
        issues[item] = issue

    def done():
        count = len(issues)
        if publishing and not count:
            close(True)
            return
        if count:
            item = next(iter(issues))
            tree.focus(item)
            tree.selection_set(item)
            status.configure(text=f'{len(paths)} 篇文章中有 {count} 处待核对。' + (
                '选中一项可查看原文。' if publishing else '双击或按 Enter 定位到正文。'))
            action.configure(state='normal')
        else:
            status.configure(text='未发现问题。仅检查本地资源和站内链接。')

    window.protocol('WM_DELETE_WINDOW', close)
    window.bind('<Escape>', lambda e: close())
    tree.bind('<<TreeviewSelect>>', reveal)
    if publishing:
        action = ttk.Button(footer, text='仍然发布', command=lambda: close(True), state='disabled')
        action.pack(side='left')
    else:
        action = ttk.Button(footer, text='定位到正文', command=locate, state='disabled')
        action.pack(side='left')
        tree.bind('<Return>', locate)
        tree.bind('<Double-1>', locate)
    ttk.Button(footer, text='返回选择' if publishing else '关闭', command=close).pack(side='right')
    _start(editor, window, tree, scan(), done)
    if publishing:
        editor.wait_window(window)
        if parent.winfo_exists():
            parent.grab_set()
        return approved
    return window


def confirm_publish(editor, dialog, paths):
    if not paths:
        return True
    return _review(editor, dialog, Path(editor.project.get()).resolve(), sorted(paths))


def show_checks(editor):
    text = editor.body_editor
    staged = {path for mapping in (text.assets.staged, getattr(text.assets, 'downloads', {}))
              for path, temp in mapping.items() if temp.is_file()}
    current = split_document(editor.document_front)[0], text.get('1.0', 'end-1c'), staged
    return _review(editor, editor, editor.document_context.project, [editor.document_path], current)


def show_links(editor):
    """Prefer open buffers when looking up incoming and outgoing links."""
    index = LocalLinks(editor.document_context.project, editor.document_context.articles)
    path = editor.document_path
    buffers = {path: editor.body_editor.get('1.0', 'end-1c')}
    for doc, page in getattr(getattr(editor, 'desk', None), 'pages', {}).items():
        if doc != path and hasattr(page, 'doc_state'):
            buffers[doc] = page.doc_state['body_editor'].get('1.0', 'end-1c')
    window, frame, status, tree, footer = _dialog(editor, editor, '双向链接')
    status.configure(text='正在读取本地文档…')
    tree.heading('file', text='方向')
    tree.column('file', width=round(100 * editor.ui_scale))
    tree.heading('info', text='文档路径')
    targets, sources = {}, {}
    counts = [0, 0, 0]

    def scan():
        for doc in [path, *(p for p in articles(index.root) if p != path)]:
            outgoing = doc == path
            try:
                content = buffers[doc] if doc in buffers else split_document(read(doc))[2]
                for ref in references(content):
                    if ref.kind != LINK:
                        continue
                    try:
                        dest = index.target(doc, ref.url)
                    except READ_ERRORS:
                        dest = None
                    if outgoing:
                        if dest == path or (dest and dest.suffix.lower() != '.md'):
                            continue
                        label = '本文引用' if dest else '无效链接'
                    elif dest == path:
                        label = '引用本文'
                    else:
                        continue
                    counts[int(not outgoing)] += 1
                    link = dest if outgoing else doc
                    name = link.relative_to(index.root).as_posix() if link else ref.url
                    item = tree.insert('', 'end', values=(label, ref.line, name))
                    sources[item] = doc, ref.line
                    if dest and dest.suffix.lower() == '.md':
                        targets[item] = dest, index.anchor_row(dest, ref.url, buffers.get(dest)) or 1
            except READ_ERRORS:
                counts[2] += 1
            yield

    def done():
        summary = f'本文引用 {counts[0]} 处    引用本文 {counts[1]} 处'
        if counts[2]:
            summary += f'    未能读取 {counts[2]} 篇'
        status.configure(text=summary)
        if sources:
            tree.selection_set(next(iter(sources)))
            tree.focus(next(iter(sources)))

    def go(event=None, *, target=False):
        item = next(iter(tree.selection()), None)
        value = (targets if target else sources).get(item)
        if value:
            destination, row = value
            window.destroy()
            if destination == path:
                jump_to(editor, row)
            else:
                editor.open_document_path(destination, line=row)
        return 'break'

    def select(event=None):
        item = next(iter(tree.selection()), None)
        follow.configure(state='normal' if item in targets else 'disabled')
        position.configure(state='normal' if item in sources else 'disabled')

    position = ttk.Button(footer, text='定位引用处', command=go, state='disabled')
    position.pack(side='left')
    follow = ttk.Button(footer, text='打开目标', command=lambda: go(target=True), state='disabled')
    follow.pack(side='left', padx=6)
    ttk.Button(footer, text='关闭', command=window.destroy).pack(side='right')
    tree.bind('<<TreeviewSelect>>', select)
    tree.bind('<Double-1>', go)
    tree.bind('<Return>', go)
    window.bind('<Escape>', lambda e: window.destroy())
    _start(editor, window, tree, scan(), done)
    return window
