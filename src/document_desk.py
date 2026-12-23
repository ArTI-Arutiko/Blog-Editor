"""Document tabs, keyboard navigation and per-project reading positions."""
import re
import tkinter as tk
from tkinter import ttk
import yaml
import blog_preview
import document_save
import shortcuts

from editor_theme import CONTROL, HOVER, TEXT
from engine.core import split_document
from article_checks import articles
from body_editor import MODES
from format_toolbar import tooltip


def recent(editor, root):
    if editor.settings.data.get('reading_project') != editor.settings.data.get('project'):
        return {}
    if editor.settings.data.get('reading_dir', 'src/content') != editor.settings.data.get('article_dir', 'src/content'):
        return {}
    locations = editor.settings.data.get('reading_positions', {})
    if not isinstance(locations, dict):
        return {}
    order = editor.settings.data.get('recent_documents', [])
    if not isinstance(order, list):
        order = []
    return {name: locations[name] for name in [*order, *locations]
            if isinstance(name, str) and isinstance(locations.get(name), str)
            and re.fullmatch(r'\d{1,8}\.\d{1,9}', locations[name])}


def quick_open(editor, parent, root, open_path, hidden=False):
    """Filter on article titles and paths without loading article bodies into the UI."""
    positions = recent(editor, root)
    rows = []
    for path in articles(root, hidden=hidden):
        if path.suffix.lower() != '.md' or path.resolve() != path:
            continue
        try:
            with path.open(encoding='utf-8-sig') as f:
                title = split_document(f.read(16384))[0].get('title')
        except (ValueError, yaml.YAMLError, OSError):
            title = None
        name = path.relative_to(root).as_posix()
        rows.append((path, name, str(title or path.stem)))
    ranking = {name: i for i, name in enumerate(positions)}
    rows.sort(key=lambda r: (ranking.get(r[1], len(ranking)), r[1].casefold()))
    dialog = tk.Toplevel(parent)
    dialog.withdraw()
    dialog.title('快速打开 · 最近编辑')
    dialog.transient(parent)
    box = ttk.Frame(dialog, padding=14)
    box.pack(fill='both', expand=True)
    query = tk.StringVar(dialog)
    entry = ttk.Entry(box, textvariable=query, width=60)
    entry.pack(fill='x')
    hint = ttk.Label(box, style='Muted.TLabel')
    hint.pack(fill='x', pady=7)
    tree = ttk.Treeview(box, columns=('title','path'), show='headings', height=13, selectmode='browse')
    tree.heading('title', text='文章标题')
    tree.column('title', width=round(220*editor.ui_scale))
    tree.heading('path', text='文档位置')
    tree.column('path', width=round(390*editor.ui_scale))
    scrollbar = ttk.Scrollbar(box, command=tree.yview)
    tree.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side='right', fill='y')
    tree.pack(fill='both', expand=True)

    def refresh(*_):
        tree.delete(*tree.get_children())
        terms = query.get().casefold().split()
        for i, (path, name, title) in enumerate(rows):
            if all(word in (title+' '+name).casefold() for word in terms):
                tree.insert('', 'end', iid=str(i), values=(title, name))
        matches = tree.get_children()
        hint.configure(text=f'按标题或路径搜索   ·   {len(matches)} 篇   ·   最近编辑的文章排在前面')
        if matches:
            tree.selection_set(matches[0])
            tree.focus(matches[0])
            tree.see(matches[0])

    def move(event):
        choices = tree.get_children()
        if choices:
            i = choices.index(tree.focus()) if tree.focus() in choices else -1
            item = choices[(i + (1 if event.keysym == 'Down' else -1)) % len(choices)]
            tree.selection_set(item)
            tree.focus(item)
            tree.see(item)
        return 'break'

    def close(*_):
        dialog.destroy()
        if parent is not editor and parent.winfo_exists():
            parent.grab_set()
        return 'break'

    def choose(event):
        if tree.selection():
            path = rows[int(tree.selection()[0])][0]
            close()
            open_path(path)
        return 'break'

    query.trace_add('write', refresh)
    refresh()
    for widget in (entry, tree):
        widget.bind('<Down>', move)
        widget.bind('<Up>', move)
        widget.bind('<Return>', choose)
    tree.bind('<Double-1>', choose)
    dialog.bind('<Escape>', close)
    dialog.protocol('WM_DELETE_WINDOW', close)
    editor.center_dialog(dialog)
    dialog.grab_set()
    entry.focus_set()
    return dialog


class DocumentDesk:
    """Each page owns a live Tk text, including its undo stack, timers and staged files."""
    fields = ('document_path', 'document_context', 'document_original', 'document_front',
              'writing', 'body_editor', 'save_state', 'save_button', 'save_as_button',
              'formatting_row', 'configure_keys')

    def __init__(self, editor, root):
        self.editor, self.root = editor, root
        self.pages = {}
        self.active = None
        self.minimal = False
        self.closing = False
        self.actions = ttk.Frame(editor.route)
        self.actions.pack(side='right')
        for label, action in (('＋', editor.pick_document), ('快速打开', self.search),
                              ('工具 ▾', self.menu), ('预览', self.preview), ('专注', self.focus_mode),
                              ('×', self.close)):
            button = ttk.Button(self.actions, style='Format.TButton', text=label, command=action, width=0)
            button.pack(side='left', padx=2)
            if label == '工具 ▾':
                self.menu_button = button
            if label == '专注':
                self.focus_button = button
            if label in ('＋', '×'):
                tooltip(button, '打开或新建文档' if label == '＋' else '关闭当前标签页')
        self.book = ttk.Notebook(editor.navigation, style='Docs.TNotebook')
        self.book.pack(fill='both', expand=True)
        self.book.bind('<<NotebookTabChanged>>', self.switched)
        self.book.bind('<Button-2>', self.middle_close)

    def search(self):
        quick_open(self.editor, self.editor, self.root, self.editor.open_document_path)

    def preview(self):
        blog_preview.toggle(self.editor)

    def menu(self):
        import article_checks
        app = self.editor
        tool = app.body_editor.writing_tools
        if hasattr(self, 'popup'):
            self.popup.destroy()
        self.popup = menu = tk.Menu(self.menu_button, tearoff=False, background=CONTROL, foreground=TEXT,
                       activebackground=HOVER, activeforeground='white')
        menu.add_command(label='新建文章', command=app.new_document, accelerator=app.shortcut_keys['新建文章'])
        drafts = document_save.pending_drafts(self.root, app.document_context.project) - self.pages.keys()
        if drafts:
            recover = tk.Menu(menu, tearoff=False, background=CONTROL, foreground=TEXT,
                              activebackground=HOVER, activeforeground='white')
            for path in sorted(drafts):
                recover.add_command(label=path.stem, command=lambda p=path: app.new_document(p))
            menu.add_cascade(label='恢复未命名草稿', menu=recover)
        menu.add_separator()
        if len(self.pages) > 1:
            switch = tk.Menu(menu, tearoff=False, background=CONTROL, foreground=TEXT,
                             activebackground=HOVER, activeforeground='white')
            for path in self.pages:
                switch.add_command(label=self.pages[path].path_label.cget('text'),
                                   command=lambda p=path: self.activate(p))
            menu.add_cascade(label='切换文档', menu=switch)
            menu.add_separator()
        for label, action in [
            ('插入块     /', tool.insert_menu), ('自定义模板', tool.templates),
            ('表格', tool.table), ('无序列表', lambda: tool.list('无序列表')),
            ('有序列表', lambda: tool.list('有序列表')), ('待办事项', lambda: tool.list('待办事项')),
            ('格式刷', tool.brush), ('查找与替换', tool.find),
            (None, None), ('双向链接', lambda: article_checks.show_links(app)),
            ('发布前检查', lambda: article_checks.show_checks(app))]:
            if not label:
                menu.add_separator()
            else:
                menu.add_command(label=label, command=action, accelerator=app.shortcut_keys.get(label,''))
        btn = self.menu_button
        try:
            menu.tk_popup(btn.winfo_rootx(), btn.winfo_rooty()+btn.winfo_height())
        finally:
            menu.grab_release()

    def focus_mode(self):
        app = self.editor
        if not self.minimal:
            self.split = app.panes.sashpos(0)
            app.panes.forget(app.sidebar)
            app.mode_heading.pack_forget()
        else:
            app.panes.add(app.sidebar, weight=1)
            app.panes.update_idletasks()
            app.panes.sashpos(0, self.split)
            app.mode_heading.pack(before=self.book, fill='x', pady=(5,8))
        self.minimal = not self.minimal
        self.focus_button.configure(text='退出专注' if self.minimal else '专注')
        self.set_tools()
        app.body_editor.focus_set()

    def set_tools(self):
        page = self.pages[self.active]
        if self.minimal:
            page.toolbar.pack_forget()
            self.editor.formatting_row.pack_forget()
        else:
            page.toolbar.pack(before=self.editor.body_editor.frame, fill='x', pady=(4,6))
            self.editor.formatting_row.pack(after=page.toolbar, fill='x', pady=(0,6))

    def track(self):
        app = self.editor
        if app.writing.untitled:
            return
        name = self.active.relative_to(self.root).as_posix()
        positions = recent(app, self.root)
        position = app.body_editor.source_index('insert')
        if not self.closing:
            positions.pop(name, None)
            positions = {name: position, **dict(list(positions.items())[:39])}
        else:
            positions[name] = position
        try:
            app.settings.save(reading_positions=positions, recent_documents=list(positions),
                              reading_dir=app.settings.data.get('article_dir', 'src/content'),
                              reading_project=app.settings.data.get('project'))
        except (OSError, ValueError):
            app.save_state.configure(text='未保存阅读位置')

    def suspend(self):
        if self.active is None:
            return
        app = self.editor
        page = self.pages[self.active]
        self.track()
        app.writing.cancel()
        if not self.closing and app.auto_save.get() and app.body_editor.edit_modified():
            app.writing.save_draft()
        page.doc_state = {key: getattr(app, key) for key in self.fields}

    def create(self, path):
        self.suspend()
        self.active = path
        page = self.pages[path] = ttk.Frame(self.book)
        self.book.add(page, text=path.name)
        self.book.select(page)
        return page

    def retarget(self, path):
        """Keep the active widget and notebook order when a document gets a new path."""
        page = self.pages[self.active]
        self.pages = {path if p == self.active else p: tab for p, tab in self.pages.items()}
        self.active = self.editor.document_path = path
        page.path_label.configure(text=path.relative_to(self.root).as_posix())
        self.editor.writing.retarget(path)

    def ready(self):
        app = self.editor
        text, path = app.body_editor, self.active
        callback = text.on_edit
        def changed():
            if app.body_editor is not text:
                return
            if callback:
                callback()
            self.label()
            app.resources.changed()
        text.on_edit = changed
        position = None if app.writing.untitled else recent(app, self.root).get(path.relative_to(self.root).as_posix())
        if position:
            text.mark_set('insert', position)
            text.see('insert')
        self.track()
        self.set_tools()
        app.resources.refresh()
        text.focus_set()

    def label(self):
        if self.active in self.pages:
            word = ('● ' if self.editor.body_editor.edit_modified() else '') + self.active.name
            page = self.pages[self.active]
            if self.book.tab(page, 'text') != word:
                self.book.tab(page, text=word)

    def switched(self, _):
        current = self.book.select()
        for path, page in self.pages.items():
            if str(page) == current and self.active != path:
                self.activate(path)
                break

    def activate(self, path):
        app = self.editor
        if self.active != path:
            self.suspend()
            page = self.pages[path]
            self.active = path
            for name, value in page.doc_state.items():
                setattr(app, name, value)
            self.book.select(page)
            app.mode_button.configure(text=MODES[app.body_editor.mode])
            shortcuts.refresh_buttons(app)
            self.set_tools()
            self.track()
            app.resources.refresh()
            if app.body_editor.edit_modified():
                app.writing.changed()
        app.body_editor.focus_set()

    def middle_close(self, event):
        try:
            tab = self.book.index(f'@{event.x},{event.y}')
        except tk.TclError:
            return
        self.activate(list(self.pages)[tab])
        self.close()

    def close(self):
        if len(self.pages) == 1:
            self.editor.show_categories()
            return
        if not self.editor.leave_document():
            return
        self.track()
        page = self.pages.pop(self.active)
        self.active = None
        self.book.forget(page)
        page.destroy()
        self.switched(None)

    def finish(self):
        self.closing = True
        try:
            for path in [self.active, *(p for p in self.pages if p != self.active)]:
                self.activate(path)
                if not self.editor.leave_document():
                    return False
                self.track()
            if self.minimal:
                self.focus_mode()
            blog_preview.close(self.editor)
            self.actions.destroy()
            return True
        finally:
            self.closing = False
