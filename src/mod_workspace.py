"""Map a cached EFT catalog onto the existing navigation, options and workflow UI."""
from copy import deepcopy
import sys
import tkinter as tk
from tkinter import filedialog, ttk

from editor_settings import resolve_path
from editor_theme import BG
from engine.tasks import TASKS
from mod_api import NATIVE, menu, uses_native
from mod_dialogs import show_mods, show_mod_editor
from mod_store import ModStore
from mod_worker import trial

NAMES = {action: name for name, action in TASKS.items()}


def task_settings(data):
    current = data.get('task_settings')
    configs = deepcopy(current) if isinstance(current, dict) else {}
    if 'source' in data or 'collection' in data:
        for action in NATIVE:
            if action != 'test':
                configs.setdefault(action, dict(source=data.get('source', ''),
                                                 collection=data.get('collection', 'CTF')))
    return configs


def scope(task):
    if task['owner'] == 'arti.blog' and task['native']:
        return task['native']
    return task['owner'] + ':' + task['path']


class ModWorkspace:
    def __init__(self, app):
        self.app = app
        self.configs = task_settings(app.settings.data)
        self.safe = '--safe-mode' in sys.argv
        self.reload()

    @property
    def store(self):
        return ModStore(self.app.settings.home) if self.app.settings.home else None

    def reload(self):
        self.warning = ''
        self.current = None
        self.catalog = {'tasks': [], 'hooks': []}
        self.menu = {}
        if self.safe:
            return
        try:
            store = self.store
            active = store.active() if store else None
            if active:
                from decoration import properties
                properties(active)
                self.menu = menu(active, NAMES)
                self.catalog = active
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
            self.warning = f'已跳过异常模组，请检查安装快照或回退上一版。\n{error}'

    def refresh(self):
        self.capture()
        self.reload()
        self.app.apply_decoration()
        self.app.show_task_buttons(())
        self.app.task.set('')
        self.app.show_categories()

    def controls(self, parent):
        if not self.store:
            return
        if self.safe:
            ttk.Label(parent, text='安全模式 · Mods 已停用').pack(side='left')
            return
        for title, remove in (('添加 Mods', False), ('删除 Mods', True)):
            ttk.Button(parent, text=title, width=0, command=lambda flag=remove:
                       show_mods(self.app, self.store, trial, self.refresh, remove=flag)
                       ).pack(side='left', padx=(0, 6))

        ttk.Button(parent, text='模组管理', width=0, command=self.manage).pack(side='left', padx=(0,6))

    def manage(self):
        from mod_management import FeatureManager
        if not self.safe and not self.app.busy and self.store:
            return FeatureManager(self.app, self.store, self.refresh)

    def open_editor(self):
        if not self.safe and self.store and not self.app.busy and self.app.grab_current() is None:
            return show_mod_editor(self.app, self.store, trial)

    def tasks(self):
        return self.menu.get(self.app.category, {}).get(self.app.region, {})

    def capture(self):
        if not self.current or self.current['native'] in ('', 'test'):
            return
        app = self.app
        project = resolve_path(app.project.get(), app.settings.home)
        source = resolve_path(app.source.get(), project)
        if project and source and source.is_relative_to(project):
            source = source.relative_to(project)
        self.configs[scope(self.current)] = dict(source=source.as_posix() if source else '',
                                                 collection=app.collection.get())

    def config(self, task):
        values = self.configs.get(scope(task), {})
        return values if isinstance(values, dict) else {}

    def select(self):
        app = self.app
        task = self.tasks().get(app.task.get())
        if not task:
            return
        self.capture()
        self.current = task
        conf = self.config(task)
        if task['native']:
            project = resolve_path(app.project.get(), app.settings.home)
            app.last_source = resolve_path(conf.get('source'), project)
            app.source.set(str(app.last_source or ''))
            collection = 'DF' if conf.get('collection') == 'DF' else 'CTF'
            if app.collection.get() != collection:
                app.collection.set(collection)

    def show_fields(self):
        app = self.app
        visible = self.current and self.current['native'] not in ('', 'test')
        prepare = visible and self.needs_prepare()
        for widget in app.source_fields:
            show = prepare and not (widget is app.source_hint and app.tight_workspace)
            widget.grid() if show else widget.grid_remove()
        for widget in app.collection_fields:
            widget.grid() if visible else widget.grid_remove()

    def needs_prepare(self):
        app = self.app
        if not uses_native(self.catalog, self.current):
            return False
        operation = self.current['native']
        if operation == 'publish':
            return app.auto_publish_data and 'boards' in app.data_options
        if operation == 'data':
            return 'boards' in app.data_options
        return operation not in ('test', '')

    def options(self, task):
        values = self.config(task)
        result = {}
        for field in task['options']:
            name, default = field['name'], field['default']
            value = values.get(name, default)
            if type(value) != type(default) or (field['values'] and value not in field['values']):
                value = default
            result[name] = value
        return result

    def configure(self, task):
        app = self.app
        dialog = tk.Toplevel(app)
        dialog.withdraw()
        dialog.title(task['path'] + ' · 配置')
        dialog.transient(app)
        footer = ttk.Frame(dialog, padding=(16, 4, 16, 12))
        footer.pack(side='bottom', fill='x')
        canvas = tk.Canvas(dialog, background=BG, highlightthickness=0, borderwidth=0)
        bar = ttk.Scrollbar(dialog, command=canvas.yview)
        bar.pack(side='right', fill='y')
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(fill='both', expand=True)
        body = ttk.Frame(canvas, padding=16)
        panel = canvas.create_window(0, 0, window=body, anchor='nw')
        canvas.bind('<Configure>', lambda event: canvas.itemconfigure(panel, width=event.width))
        body.columnconfigure(1, weight=1)
        variables = {}
        values = self.options(task)

        def browse(var):
            path = filedialog.askdirectory(parent=dialog, mustexist=True, initialdir=app.project.get())
            if path:
                var.set(path)

        for index, field in enumerate(task['options']):
            kind, name = field['kind'], field['name']
            factory = tk.BooleanVar if kind == 'checkbox' else tk.StringVar
            variables[name] = var = factory(dialog, value=values[name])
            if kind == 'checkbox':
                ttk.Checkbutton(body, text=name, variable=var).grid(row=index, column=0, columnspan=2, sticky='w', pady=5)
                continue
            ttk.Label(body, text=name).grid(row=index, column=0, sticky='w', padx=(0, 8))
            if kind == 'select':
                control = ttk.Combobox(body, textvariable=var, state='readonly', values=field['values'])
            else:
                control = ttk.Entry(body, textvariable=var, width=38)
            control.grid(row=index, column=1, sticky='ew', pady=5)
            if kind == 'directory':
                ttk.Button(body, text='浏览…', command=lambda v=var: browse(v)).grid(row=index, column=2)

        def save():
            self.configs[scope(task)] = {k: v.get() for k, v in variables.items()}
            app.save_settings(explicit=True)
            dialog.destroy()

        body.update_idletasks()
        width = max(body.winfo_reqwidth(), round(320 * app.ui_scale))
        height = body.winfo_reqheight()
        canvas.configure(width=width, height=min(height, round(450 * app.ui_scale)),
                         scrollregion=(0, 0, width, height))
        if height <= round(450 * app.ui_scale):
            bar.pack_forget()
        dialog.bind('<MouseWheel>', lambda e: canvas.yview_scroll(-int(e.delta / 120), 'units'))
        ttk.Button(footer, text='保存', command=save).pack(side='right')
        ttk.Button(footer, text='取消', command=dialog.destroy).pack(side='right', padx=6)
        dialog.bind('<Escape>', lambda _: dialog.destroy())
        app.center_dialog(dialog)
        dialog.grab_set()
