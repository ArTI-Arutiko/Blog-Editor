"""Sidebar for local and staged media. No resource files are written here."""
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import os
from pathlib import Path
import re
from tkinter import messagebox, ttk
from tkinterdnd2 import COPY, DND_FILES, REFUSE_DROP
from urllib.parse import quote, unquote, urlsplit

from PIL import Image, ImageOps, ImageTk

from article_checks import FILE, IMAGE, READ_ERRORS, asset_dir, jump_to, references
from editor_theme import MUTED, PANEL, tree_ink
from engine.core import split_markdown


DOCUMENT = '文档'
PICTURE_SUFFIXES = {'.jpeg', '.jpg', '.png', '.webp', '.gif', '.bmp', '.tiff', '.tif',
                    '.svg', '.avif', '.ico', '.jpe', '.heif', '.heic', '.apng'}


@dataclass(frozen=True)
class Resource:
    target: Path
    source: Path
    rows: tuple
    staged: bool


def _sort_key(item):
    # Order 1.png, 2.png, 10.png numerically.
    return [int(token) if token.isdecimal() else token
            for token in re.split(r'(\d+)', item.name.casefold())]


def inventory(project, data, body, kind, staged):
    """Merge on-disk and staged entries by their final, frontmatter-relative names."""
    folder = asset_dir(project, data, kind)
    rows = defaultdict(list)
    for ref in references(body):
        if ref.kind == kind:
            try:
                # Compare against the verified files below, without resolving
                # every parent directory again for every use of every image.
                name = unquote(urlsplit(ref.url).path).replace('\\', '/')
                target = project / 'public' / name.lstrip('/') if name.startswith('/') else folder / name
                rows[target].append(ref.line)
            except READ_ERRORS:
                continue
    files = {}
    if folder.is_dir():
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_file(follow_symlinks=False):
                    path = Path(entry.path)
                    files[path] = path
    for path, source in staged.items():
        if (path.parent == folder and path not in files and path.resolve() == path
                and source.is_file() and not source.is_symlink()):
            files[path] = source
    return [Resource(path, files[path], tuple(rows[path]), path != files[path])
            for path in sorted(files, key=_sort_key)
            if not path.name.startswith(('.', '_'))
            and (kind != IMAGE or path.suffix.lower() in PICTURE_SUFFIXES)]


def plain_inventory(assets, body, kind, staged):
    """Include references from all folders, plus unused files in the chosen one."""
    rows = defaultdict(list)
    downloads = kind == FILE
    for ref in references(body):
        if (ref.kind == IMAGE) == downloads:
            continue
        try:
            path = assets.resolve(ref.url, downloads)
            if downloads and path.suffix.casefold() in ('.md', '.mdx') and path not in staged:
                continue
            rows[path].append(ref.line)
        except READ_ERRORS:
            continue
    files = {path: path for path in rows if path.is_file()}
    folder = assets.selected_directory(downloads)
    if folder and folder.is_dir():
        with os.scandir(folder) as entries:
            for item in entries:
                if item.name.startswith(('.', '_')) or not item.is_file(follow_symlinks=False):
                    continue
                path = Path(item.path)
                suffix = path.suffix.casefold()
                if ((kind == IMAGE) == (suffix in PICTURE_SUFFIXES) and
                        suffix not in ('.md', '.mdx') and path.resolve() == path):
                    files[path] = path
    for target, source in staged.items():
        if target not in files and target.resolve() == target and source.is_file() and not source.is_symlink():
            files[target] = source
    return [Resource(path, files[path], tuple(rows[path]), path != files[path])
            for path in sorted(files, key=_sort_key)]


def markup(kind, path):
    name = quote(path.name, safe='')
    if kind == IMAGE:
        return f'<img src="{name}" alt="" style="max-width: 80%; height: auto;" />'
    return f'<a href="{name}" download>文件</a>'


def _thumbnail(path, size):
    """This worker does not own Tcl objects or touch Tk."""
    with Image.open(path) as source:
        source.draft('RGB', size)
        if source.width * source.height > 50_000_000:
            return None
        image = ImageOps.exif_transpose(source)
        image.thumbnail(size, Image.Resampling.LANCZOS)
        frame = Image.new('RGBA', size, PANEL)
        frame.alpha_composite(image.convert('RGBA'),
                              ((size[0]-image.width)//2, (size[1]-image.height)//2))
        return frame


class ResourcePanel:
    """One sidebar per Editor. Reuses the existing file tree unchanged."""
    def __init__(self, editor):
        self.editor = editor
        self.directory = editor.directory_pane
        self.tabs = ttk.Frame(editor.sidebar)
        self.buttons = {}
        for n, name in enumerate((DOCUMENT, IMAGE, FILE)):
            self.tabs.columnconfigure(n, weight=1, uniform='resources')
            button = ttk.Button(self.tabs, text=name, width=0, command=lambda t=name: self.show(t))
            button.grid(row=0, column=n, sticky='ew', padx=(0, 2))
            self.buttons[name] = button
        self.panel = ttk.Frame(editor.sidebar)
        scale = editor.ui_scale
        self.size = round(52 * scale), round(40 * scale)
        top = ttk.Frame(self.panel)
        top.pack(fill='x', pady=(0, 6))
        ttk.Button(top, text='刷新', width=0, command=self.refresh).pack(side='right')
        self.folder_button = ttk.Button(top, text='目录…', width=0, command=self.choose_directory)
        self.overview = ttk.Label(top, style='Muted.TLabel')
        self.overview.pack(side='left', fill='x', expand=True)
        self.goto = ttk.Button(self.panel, text='定位引用', command=self.jump, state='disabled')
        self.goto.pack(side='bottom', fill='x', pady=(4, 0))
        self.detail = ttk.Label(self.panel, style='Muted.TLabel', wraplength=round(190*scale))
        self.detail.pack(side='bottom', fill='x', pady=(6, 0))
        self.detail.bind('<Configure>', lambda e: self.detail.configure(wraplength=max(e.width-4, 50)))
        style = ttk.Style(editor)
        style.configure('Media.Treeview', rowheight=round(48*scale))
        self.tree = tree = ttk.Treeview(self.panel, selectmode='browse', show='tree',
                                         columns=('status',), style='Media.Treeview')
        tree.column('#0', minwidth=round(40*scale), width=round(150*scale))
        tree.column('status', anchor='center', stretch=False, width=round(60*scale))
        self.update_colors()
        self.bar = ttk.Scrollbar(self.panel, command=tree.yview)
        tree.configure(yscrollcommand=self._scrolled)
        self.bar.pack(side='right', fill='y')
        tree.pack(fill='both', expand=True)
        tree.bind('<<TreeviewSelect>>', self._describe)
        tree.bind('<Double-1>', self.jump)
        tree.bind('<Return>', self.jump)
        tree.bind('<Configure>', self._queue_thumbnails)
        tree.drag_source_register(1, DND_FILES)
        tree.dnd_bind('<<DragInitCmd>>', self._drag)
        tree.dnd_bind('<<DragEndCmd>>', self._end_drag)
        self.kind = DOCUMENT
        self.document = None
        self.rows = {}
        self.drag = None
        self.refresh_job = self.thumb_job = None
        self.images = OrderedDict()
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='sidebar-preview')
        self.future = None
        self.panel.bind('<Destroy>', self._close)

    def update_colors(self):
        self.tree.tag_configure('unused', foreground=tree_ink(self.tree, MUTED))
        self.tree.tag_configure('used', foreground=tree_ink(self.tree, '#acd7c3'))

    def _close(self, event):
        self._cancel()
        self.worker.shutdown(wait=False, cancel_futures=True)
        self.images.clear()

    def _cancel(self):
        for job in (self.refresh_job, self.thumb_job):
            if job is not None:
                self.editor.after_cancel(job)
        self.refresh_job = self.thumb_job = None

    def _active(self):
        text = self.editor.body_editor
        return bool(self.editor.page == 'editor' and text is not None
                    and text.winfo_exists() and self.editor.document_path)

    def changed(self):
        if self.kind != DOCUMENT:
            if self.refresh_job is not None:
                self.editor.after_cancel(self.refresh_job)
            self.refresh_job = self.editor.after(450, self.refresh)

    def refresh(self):
        self.show(self.kind)

    def choose_directory(self):
        from article_pictures import ImportCancelled
        try:
            self.editor.body_editor.assets.choose_directory(self.kind == FILE)
            self.refresh()
        except ImportCancelled:
            pass
        except READ_ERRORS as error:
            messagebox.showerror('无法选择资源目录', str(error), parent=self.editor)

    def show(self, kind):
        self._cancel()
        active = self._active()
        doc = self.editor.document_path if active else None
        if not active:
            kind = DOCUMENT
        same = kind == self.kind and self.document == doc
        self.kind, self.document = kind, doc
        if active and not self.tabs.winfo_manager():
            self.tabs.pack(side='top', fill='x', before=self.directory, pady=(0, 8))
        elif not active:
            self.tabs.pack_forget()
        for name, button in self.buttons.items():
            button.state(['selected' if name == kind else '!selected'])
        if kind == DOCUMENT:
            self.panel.pack_forget()
            if not self.directory.winfo_manager():
                self.directory.pack(fill='both', expand=True)
            self.rows.clear()
            self.images.clear()
            self.drag = None
            return
        self.directory.pack_forget()
        if not self.panel.winfo_manager():
            self.panel.pack(fill='both', expand=True)
        text = self.editor.body_editor
        staged = text.assets.staged if kind == IMAGE else getattr(text.assets, 'downloads', {})
        error = ''
        try:
            body = text.get('1.0', 'end-1c')
            if text.assets.blog:
                self.folder_button.pack_forget()
                data, _, _ = split_markdown(self.editor.document_front)
                items = inventory(self.editor.document_context.project, data, body, kind, staged)
            else:
                self.folder_button.pack(side='right', before=self.overview, padx=2)
                items = plain_inventory(text.assets, body, kind, staged)
        except READ_ERRORS as exc:
            items, error = [], str(exc)
        tree = self.tree
        scroll = tree.yview()[0] if same else 0
        selection = tree.selection() if same else ()
        tree.delete(*tree.get_children())
        self.rows = {(item.target.name if text.assets.blog else
                      item.target.relative_to(text.assets.project).as_posix()): item for item in items}
        tree.configure(style='Media.Treeview' if kind == IMAGE else 'Treeview')
        used = 0
        for name, item in self.rows.items():
            used += bool(item.rows)
            status = '已引用' if item.rows else '未引用'
            tree.insert('', 'end', iid=name, text=item.target.name, values=(status,),
                        tags=('used' if item.rows else 'unused',))
        self.overview.configure(text=error or f'{len(items)} 个 · 已引用 {used}')
        tree.yview_moveto(scroll)
        if selection and tree.exists(selection[0]):
            tree.selection_set(selection[0])
            tree.focus(selection[0])
        self._describe()
        self._queue_thumbnails()

    def _describe(self, event=None):
        item = self.rows.get(next(iter(self.tree.selection()), ''))
        self.goto.configure(state='normal' if item and item.rows else 'disabled',
                            text='下一处引用' if item and len(item.rows) > 1 else '定位引用')
        if not item:
            info = '拖入正文即可引用，双击可定位。' if self.rows else '当前目录没有可用的' + self.kind
        else:
            info = item.target.relative_to(self.editor.document_context.project).as_posix()
            if item.staged:
                info += ' · 暂存'
            if item.rows:
                info += f' · 引用 {len(item.rows)} 次'
        self.detail.configure(text=info)

    def jump(self, event=None):
        selection = self.tree.selection()
        if self.refresh_job is not None:
            self.refresh()
        if selection and self._active():
            item = self.rows.get(selection[0])
            if item and item.rows:
                current = int(self.editor.body_editor.index('insert').split('.')[0])
                jump_to(self.editor, next((r for r in item.rows if r > current), item.rows[0]))
        return 'break'

    def _drag(self, event=None):
        item = self.rows.get(next(iter(self.tree.selection()), ''))
        if not item or not self._active() or not item.source.is_file():
            return REFUSE_DROP, DND_FILES, ''
        self.drag = self.document, self.kind, item
        return COPY, DND_FILES, (str(item.source),)

    def _end_drag(self, event):
        self.drag = None

    def drag_markup(self, path):
        """Only a drag originating here can reuse an asset without importing it."""
        if not self.drag or not self._active():
            return None
        document, kind, item = self.drag
        if document == self.editor.document_path and item.source == Path(path):
            if not item.source.is_file() or item.source.is_symlink():
                raise ValueError('文件已移动，请刷新资源列表。')
            return self.editor.body_editor.assets.markup(item.target, kind == FILE)
        return None

    def _scrolled(self, first, last):
        self.bar.set(first, last)
        self._queue_thumbnails()

    def _queue_thumbnails(self, event=None):
        if self.kind == IMAGE and self.rows and self.thumb_job is None:
            self.thumb_job = self.editor.after(30, self._draw_thumbnails)

    def _draw_thumbnails(self):
        """Decode just the visible rows, one at a time and off the Tk thread."""
        self.thumb_job = None
        if self.kind != IMAGE or not self.tree.winfo_ismapped():
            return
        if self.future is not None:
            if not self.future.done():
                self._queue_thumbnails()
                return
            try:
                image = self.future.result()
            except (OSError, ValueError, SyntaxError, OverflowError, Image.DecompressionBombError,
                    RuntimeError, IndexError, EOFError):
                image = None
            self.images[self.thumb_key] = ImageTk.PhotoImage(image, master=self.tree) if image else None
            self.future = None
            if len(self.images) > 96:
                self.images.popitem(last=False)
        names = self.tree.get_children()
        start, end = self.tree.yview()
        for name in names[int(start*len(names)):int(end*len(names))+1]:
            path = self.rows[name].source
            try:
                key = path, path.stat().st_mtime_ns
            except OSError:
                continue
            if key not in self.images:
                self.thumb_key = key
                self.future = self.worker.submit(_thumbnail, path, self.size)
                self._queue_thumbnails()
                return
            self.images.move_to_end(key)
            photo = self.images[key]
            if photo and str(photo) not in self.tree.item(name, 'image'):
                self.tree.item(name, image=photo)
