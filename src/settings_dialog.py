"""Project selection and portable Editor settings."""
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from editor_settings import DEFAULT_APP_NAME, article_root, resolve_path, valid_project


def browse_project(parent, current, home, *, missing=False):
    title = '找不到项目，请选择项目根目录' if missing else '选择项目根目录'
    initial = current or home
    while True:
        try:
            if initial and not initial.is_dir():
                initial = initial.parent if initial.parent.is_dir() else home
        except OSError:
            initial = home
        chosen = filedialog.askdirectory(parent=parent, title=title, mustexist=True,
                                          initialdir=str(initial or ''))
        if not chosen:
            return None
        project = resolve_path(chosen, home)
        if valid_project(project):
            return project
        messagebox.showwarning('请选择项目根目录', '这个文件夹无法打开，请重新选择。', parent=parent)
        initial = project.parent if project else home


def browse_articles(parent, project, current=''):
    if not valid_project(project):
        messagebox.showwarning('项目根目录无效', '请先选择项目根目录。', parent=parent)
        return None
    try:
        initial = article_root(project, current)
    except ValueError:
        initial = project
    while True:
        chosen = filedialog.askdirectory(parent=parent, title='选择项目中的文章目录',
                                         mustexist=True, initialdir=str(initial))
        if not chosen:
            return None
        try:
            return article_root(project, chosen)
        except ValueError as error:
            messagebox.showwarning('文章目录无效', str(error), parent=parent)


FRONT_MODES = {'auto': '自动识别 YAML', 'off': '禁用 · 全部按正文编辑',
               'blog': '原博客表单 · CTF / DF / Exp / Knw', 'mod': '模组接管'}
PREVIEWS = {'default': 'Editor 默认预览', 'html': '自定义 HTML', 'mod': '模组预览',
            'astro': '原博客 Astro 预览'}


class WritingPreferences:
    """Draft project options. Discard the whole draft when the dialog closes."""

    def __init__(self, parent, editor, project):
        self.parent, self.editor, self.project = parent, editor, project
        self.front = tk.StringVar(parent)
        self.mode = tk.StringVar(parent)
        self.path = tk.StringVar(parent)
        self.flags = {}
        parent.columnconfigure(0, weight=1)
        for column, title, var, choices in (
                (0, '文章信息 · Frontmatter', self.front, FRONT_MODES),
                (2, '预览方式', self.mode, PREVIEWS)):
            ttk.Label(parent, text=title).grid(row=column, column=0, sticky='w', pady=(6, 4))
            ttk.Combobox(parent, values=list(choices.values()), textvariable=var, state='readonly'
                         ).grid(row=column + 1, column=0, columnspan=3, sticky='ew', pady=(0, 8))
        ttk.Label(parent, text='HTML 模板   ·   在正文位置插入 {{content}}', style='Muted.TLabel'
                  ).grid(row=4, column=0, columnspan=3, sticky='w', pady=(4, 4))
        self.entry = ttk.Entry(parent, textvariable=self.path, width=36)
        self.entry.grid(row=5, column=0, sticky='ew')
        self.browse = ttk.Button(parent, text='选模板…', command=self.pick, width=0)
        self.browse.grid(row=5, column=1, padx=6)
        self.test = ttk.Button(parent, text='检查模板', command=self.check, width=0)
        self.test.grid(row=5, column=2)
        flags = ttk.Frame(parent)
        flags.grid(row=6, column=0, columnspan=3, sticky='ew', pady=(14, 8))
        for i, (key, title) in enumerate((('live', '实时刷新'), ('sync', '同步滚动'),
                                          ('keep_position', '保留预览位置'), ('scripts', '允许模板申请运行脚本'))):
            var = self.flags['preview_' + key] = tk.BooleanVar(parent)
            button = ttk.Checkbutton(flags, text=title, variable=var)
            button.grid(row=i // 2, column=i % 2, sticky='w', padx=(0, 12), pady=4)
            if key == 'scripts':
                self.script_button = button
        self.note = ttk.Label(parent, style='Muted.TLabel', wraplength=round(430 * editor.ui_scale))
        self.note.grid(row=7, column=0, columnspan=3, sticky='w')
        self.mode.trace_add('write', self.update)
        self.path.trace_add('write', lambda *_: self.flags['preview_scripts'].set(False))
        self.root = None
        self.load()

    def load(self, *_):
        self.root = resolve_path(self.project.get(), self.editor.settings.home)
        data = self.editor.settings.writing_for(self.root)
        self.front.set(FRONT_MODES.get(data['frontmatter_mode'], FRONT_MODES['auto']))
        self.mode.set(PREVIEWS.get(data['preview_mode'], PREVIEWS['default']))
        self.path.set(data['preview_template'] or '')
        for key, var in self.flags.items():
            var.set(data[key] is True)

    def update(self, *_):
        custom = self.mode.get() == PREVIEWS['html']
        for widget in (self.entry, self.browse, self.test):
            widget.state(['!disabled' if custom else 'disabled'])
        self.script_button.state(['!disabled' if custom else 'disabled'])
        self.note.configure(text='模组接管与模组预览使用「模组管理」中选定的实现。'
                            '自动识别会保留已有文章头，普通 Markdown 保存时不会自动添加。')

    def pick(self):
        path = filedialog.askopenfilename(parent=self.parent, initialdir=self.root or '',
            title='选择预览模板', filetypes=[('HTML', '*.html *.htm')])
        if path:
            from pathlib import Path
            path = Path(path)
            if self.root and path.is_relative_to(self.root):
                path = path.relative_to(self.root)
            self.path.set(path.as_posix())

    def check(self, silent=False):
        from blog_preview import test_template
        path = resolve_path(self.path.get(), self.root)
        try:
            if not path or path.suffix.lower() not in ('.html', '.htm'):
                raise ValueError('请选择 .html 或 .htm 模板。')
            test_template(path)
        except (ValueError, OSError) as error:
            messagebox.showwarning('请检查预览模板', str(error), parent=self.parent)
            return False
        if not silent:
            messagebox.showinfo('模板检查', '模板可以读取，未执行脚本。', parent=self.parent)
        return True

    def collect(self):
        front = next(k for k, label in FRONT_MODES.items() if self.front.get() == label)
        mode = next(k for k, label in PREVIEWS.items() if self.mode.get() == label)
        if mode == 'html' and not self.check(silent=True):
            return None
        from writing_extensions import items
        for key, value in [('frontmatter', front), ('preview', mode)]:
            if value == 'mod' and not items(self.editor, key) and not (key == 'preview' and items(self.editor, 'markdown')):
                messagebox.showwarning('没有可用的模组', '请先在模组管理中启用对应的 .emd 功能。', parent=self.parent)
                return None
        return dict(frontmatter_mode=front, preview_mode=mode, preview_template=self.path.get().strip(),
                    **{key: var.get() for key, var in self.flags.items()})


def show_settings(editor):
    if editor.busy or editor.page == 'editor':
        return
    dialog = tk.Toplevel(editor)
    dialog.withdraw()
    dialog.title(editor.app_name + ' 设置')
    dialog.transient(editor)
    dialog.resizable(True, False)
    tabs = ttk.Notebook(dialog)
    tabs.pack(fill='both', expand=True, padx=12, pady=(12, 0))
    body = ttk.Frame(tabs, padding=12)
    tabs.add(body, text='  常规  ')
    body.columnconfigure(0, weight=1)
    name = tk.StringVar(dialog, editor.app_name)
    project = tk.StringVar(dialog, editor.project.get())
    articles = tk.StringVar(dialog, editor.article_dir.get())
    backup = tk.BooleanVar(dialog, editor.backup.get())
    drafts = tk.BooleanVar(dialog, editor.auto_save.get())
    home = editor.settings.home
    preview = ttk.Frame(tabs, padding=12)
    tabs.add(preview, text='  文章与预览  ')
    writing = WritingPreferences(preview, editor, project)
    project.trace_add('write', writing.load)

    def select_blog():
        current = resolve_path(project.get(), home)
        chosen = browse_project(dialog, current, home)
        if chosen:
            if chosen != current:
                articles.set(article_root(chosen).relative_to(chosen).as_posix())
            project.set(str(chosen))
        return chosen

    def select_articles():
        base = resolve_path(project.get(), home)
        chosen = browse_articles(dialog, base, articles.get())
        if chosen:
            articles.set(chosen.relative_to(base).as_posix())

    def apply(event=None):
        chosen = resolve_path(project.get(), home)
        changed_paths = (project.get(), articles.get()) != (editor.project.get(), editor.article_dir.get())
        if changed_paths:
            if not valid_project(chosen):
                chosen = select_blog()
                if not chosen:
                    return
            try:
                folder = article_root(chosen, articles.get().strip())
            except ValueError as error:
                messagebox.showwarning('文章目录无效', str(error), parent=dialog)
                return
        options = writing.collect()
        if options is None:
            tabs.select(preview)
            return
        if changed_paths:
            editor.set_project(chosen, editor.source_for(chosen), folder)
        editor.settings.data.update(options)
        editor.set_app_name(name.get())
        editor.backup.set(backup.get())
        editor.auto_save.set(drafts.get())
        dialog.destroy()
        editor.save_settings(explicit=True)

    fields = ttk.Frame(body)
    fields.grid(row=0, column=0, columnspan=2, sticky='ew')
    fields.columnconfigure(0, weight=1)
    for row, title, value, caption, action in (
            (0, '应用名称', name, '恢复默认', lambda: name.set(DEFAULT_APP_NAME)),
            (2, '项目根目录', project, '浏览…', select_blog),
            (4, '文章目录（相对于项目根目录）', articles, '浏览…', select_articles)):
        ttk.Label(fields, text=title).grid(row=row, column=0, columnspan=2, sticky='w')
        ttk.Entry(fields, textvariable=value, width=48).grid(row=row+1, column=0, sticky='ew', pady=(4,10))
        ttk.Button(fields, text=caption, command=action).grid(row=row+1, column=1, padx=(8,0), pady=(4,10))
    ttk.Label(body, text='例如 src/pages、pages，填 . 使用项目根目录，留空自动查找。', style='Muted.TLabel'
              ).grid(row=4, column=0, columnspan=2, sticky='w')
    ttk.Checkbutton(body, text='处理任务写入前备份文件和图片', variable=backup).grid(
        row=5, column=0, columnspan=2, sticky='w', pady=(12,4))
    ttk.Checkbutton(body, text='自动保存本地草稿（源文件仍需手动保存）', variable=drafts).grid(
        row=6, column=0, columnspan=2, sticky='w', pady=4)
    ttk.Separator(body).grid(row=7, column=0, columnspan=2, sticky='ew', pady=14)
    ttk.Label(body, text='配置文件  ' + str(editor.settings.path or '临时设置'), style='Muted.TLabel',
              wraplength=round(470*editor.ui_scale)).grid(row=8, column=0, columnspan=2, sticky='w')
    footer = ttk.Frame(dialog)
    footer.pack(fill='x', padx=12, pady=12)
    ttk.Button(footer, text='保存', command=apply).pack(side='right')
    ttk.Button(footer, text='取消', command=dialog.destroy).pack(side='right', padx=8)
    dialog.bind('<Escape>', lambda _: dialog.destroy())
    dialog.bind('<Return>', apply)
    editor.center_dialog(dialog)
    dialog.grab_set()
    dialog.focus_set()
