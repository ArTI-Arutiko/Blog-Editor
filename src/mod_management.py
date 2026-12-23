"""Manage a draft of the installed snapshot's feature choices without loading Python mods."""
from tkinter import messagebox, ttk
import tkinter as tk

from editor_theme import tree_ink
from mod_catalog import resolve
from mod_dialogs import _Window
from mod_store import dependencies


KINDS = {'task': '处理任务', 'replace': '重写任务', 'command': '斜杠指令', 'button': '正文按钮',
         'preview': '预览', 'frontmatter': '文章信息', 'style': '样式', 'markdown': 'Markdown 解析',
         'import': '导入', 'event': '文章事件', 'before': '任务之前', 'after': '任务之后'}
IMPORTS = {'classify': '文件分类', 'image': '图片', 'file': '附件', 'link': '链接',
           'directory': '保存目录', 'name': '命名', 'markup': '插入格式', 'resolve': '路径解析'}


def feature_name(key):
    kind, _, name = key.partition(':')
    if kind == 'import':
        name = ' · '.join(IMPORTS.get(part, part) for part in name.split('.'))
    elif kind == 'command':
        name = '/' + name
    return KINDS.get(kind, kind) + ('    ' + name if name else '')


class FeatureManager(_Window):
    def __init__(self, app, store, refresh):
        super().__init__(app, store, '模组管理')
        self.refresh = refresh
        self.ready = False
        self.tabs = ttk.Notebook(self.body)
        self.tabs.pack(fill='both', expand=True)
        self.features = self.table('按功能', '功能', '当前生效', '可选实现')
        self.mods = self.table('按模组', '模组 · 按优先级排列', '状态', '生效 / 注册')
        self.features.bind('<Double-1>', self.choose)
        self.features.bind('<Return>', self.choose)
        self.mods.bind('<Double-1>', self.toggle)
        self.mods.bind('<space>', self.toggle)
        self.mods.bind('<Return>', self.inspect)
        self.tabs.bind('<<NotebookTabChanged>>', self.changed)
        self.filter = None
        self.overlap = tk.BooleanVar(self)
        self.options = self.row(pady=(8, 0))
        self.functions = ttk.Frame(self.options)
        self.packages = ttk.Frame(self.options)
        self.button(self.functions, '选择实现…', self.choose)
        self.button(self.functions, '显示全部', self.reset_filter)
        ttk.Checkbutton(self.functions, text='仅显示冲突项', variable=self.overlap,
                        command=self.draw).pack(side='left', padx=8)
        self.button(self.packages, '启用 / 禁用', self.toggle)
        self.button(self.packages, '查看功能', self.inspect)
        self.button(self.packages, '↑ 提高优先级', lambda: self.move(-1))
        self.button(self.packages, '↓ 降低优先级', lambda: self.move(1))
        ttk.Label(self.body, textvariable=self.status, style='Muted.TLabel', width=1).pack(fill='x', pady=10)
        bottom = self.row()
        self.button(bottom, '回退上一版', self.rollback)
        self.button(bottom, '恢复自动选择', self.defaults)
        self.button(bottom, '保存', self.save, 'right')
        self.button(bottom, '取消', self.close, 'right')
        self.display(840, 530)
        self.run(lambda _: (store.management(), store.installed()), self.loaded)

    def table(self, label, *headings):
        page = ttk.Frame(self.tabs, padding=6)
        self.tabs.add(page, text='  ' + label + '  ')
        columns = ('name', 'value', 'count')
        tree = ttk.Treeview(page, columns=columns, selectmode='browse', show='headings', height=1)
        for key, title, size in zip(columns, headings, (330, 180, 98)):
            tree.heading(key, text=title, anchor='w')
            tree.column(key, width=round(size*self.app.ui_scale), anchor='w', stretch=key != 'count')
        bar = ttk.Scrollbar(page, command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        tree.pack(fill='both', expand=True)
        tree.tag_configure('conflict', foreground=tree_ink(tree, '#f1c477'))
        return tree

    def loaded(self, result):
        catalog, infos = result
        self.original = catalog
        self.infos = {i['id']: i for i in infos}
        self.requires = {mid: dependencies(i) for mid, i in self.infos.items()}
        self.order = catalog['order'].copy()
        self.disabled = set(catalog['disabled'])
        self.choices = catalog['choices'].copy()
        self.ready = True
        self.draw()
        self.changed()

    def changed(self, event=None):
        active = self.tabs.index('current')
        self.functions.pack_forget()
        self.packages.pack_forget()
        (self.functions, self.packages)[active].pack(fill='x')
        if self.ready:
            (self.features, self.mods)[active].focus_set()

    def reset_filter(self):
        self.filter = None
        self.overlap.set(False)
        self.draw()

    def draw(self):
        if not self.ready:
            return
        current = self.current = resolve(self.original['registry'], self.requires, choices=self.choices,
                                         order=self.order, disabled=self.disabled)
        previous = [tree.focus() for tree in (self.features, self.mods)]
        for tree in (self.features, self.mods):
            tree.delete(*tree.get_children())
        for mid in self.order:
            info = self.infos[mid]
            state = ('已禁用' if mid in self.disabled else
                     '依赖已禁用' if mid in current['inactive'] else '已启用')
            count = sum(mid == v for v in current['selected'].values())
            total = sum(mid in v for v in current['providers'].values())
            self.mods.insert('', 'end', iid=mid, values=(
                f'{mid}  ·  {info["name"]}   {info["version"]}', state, f'{count} / {total}'))
        overlap = 0
        for key, owners in current['providers'].items():
            multiple = len(owners) > 1
            overlap += multiple
            if (self.filter and self.filter not in owners) or (self.overlap.get() and not multiple):
                continue
            label = current['selected'][key] or ('默认' if key.startswith(('import:', 'style:')) else '未启用')
            self.features.insert('', 'end', iid=key, values=(feature_name(key), label, len(owners)),
                                 tags=('conflict',) if multiple else ())
        for tree, old in zip((self.features, self.mods), previous):
            ids = tree.get_children()
            if ids:
                selection = old if old in ids else ids[0]
                tree.focus(selection)
                tree.selection_set(selection)
                tree.see(selection)
        self.status.set((f'仅显示 {self.filter} 提供的功能。' if self.filter else '') +
                        (f'{len(self.infos)} 个模组，{overlap} 项功能有多个实现。保存后生效，可回退。'
                         if self.infos else '还没有安装模组，请先在首页添加 Mods。'))

    def move(self, step):
        mid = self.mods.focus()
        if mid in self.order:
            i = self.order.index(mid)
            j = i + step
            if 0 <= j < len(self.order):
                self.order[i], self.order[j] = self.order[j], self.order[i]
                self.draw()

    def toggle(self, event=None):
        mid = self.mods.focus()
        if self.ready and not self.running and mid:
            self.disabled.symmetric_difference_update([mid])
            self.draw()
        return 'break'

    def inspect(self, event=None):
        mid = self.mods.focus()
        if self.ready and mid:
            self.filter = mid
            self.overlap.set(False)
            self.draw()
            self.tabs.select(0)
        return 'break'

    def choose(self, event=None):
        key = self.features.focus()
        if self.running or not self.ready or not key:
            return 'break'
        window = _Window(self.app, self.store, '选择功能实现', self)
        ttk.Label(window.body, text=feature_name(key), font=('Microsoft YaHei UI', 13, 'bold')).pack(anchor='w')
        ttk.Label(window.body, text='↑ ↓ 循环选择    Enter 确定    Esc 取消', style='Muted.TLabel').pack(anchor='w', pady=8)
        listing = tk.Listbox(window.body, exportselection=False, activestyle='none', height=4)
        scroll = ttk.Scrollbar(listing, command=listing.yview)
        scroll.pack(side='right', fill='y')
        listing.configure(yscrollcommand=scroll.set)
        listing.pack(fill='both', expand=True)
        owners = self.current['providers'][key]
        selected = self.current['selected'][key]
        choices = [*owners, None, '']
        for mid in owners:
            suffix = ('  ·  已禁用或依赖未启用' if mid in self.current['inactive'] else
                      '  ·  当前生效' if mid == selected else '')
            listing.insert('end', f'  {self.infos[mid]["name"]}   ({mid}){suffix}')
        listing.insert('end', '  自动选择   ·   优先使用排序靠前的可用模组')
        listing.insert('end', '  使用 Editor 默认' if key.startswith(('style:', 'import:', 'command:', 'replace:'))
                       else '  停用此功能')

        def select(index):
            index %= len(choices)
            listing.selection_clear(0, 'end')
            listing.selection_set(index)
            listing.activate(index)
            listing.see(index)
            return 'break'

        def confirm(event=None):
            if not listing.curselection():
                return 'break'
            owner = choices[listing.curselection()[0]]
            if owner is None:
                self.choices.pop(key, None)
            elif owner in self.current['inactive']:
                messagebox.showinfo('请先启用模组', '请在「按模组」页启用此模组及其依赖。', parent=window)
                return 'break'
            else:
                self.choices[key] = owner
            self.draw()
            window.close()
            return 'break'

        for keyname, direction in [('Up', -1), ('Down', 1)]:
            listing.bind('<' + keyname + '>', lambda e, d=direction: select(listing.index('active') + d))
        listing.bind('<Return>', confirm)
        listing.bind('<Double-1>', confirm)
        row = window.row(pady=(12, 0))
        window.button(row, '确定', confirm, 'right')
        window.button(row, '取消', window.close, 'right')
        window.display(660, 410)
        select(choices.index(selected) if selected or key in self.choices else 0)
        listing.focus_set()
        self.wait_window(window)
        self.grab_set()
        self.features.focus_set()
        return 'break'

    def defaults(self):
        if self.ready:
            self.choices.clear()
            self.draw()

    def save(self):
        if self.ready:
            choices, disabled, order = self.choices.copy(), list(self.disabled), self.order.copy()
            self.run(lambda _: self.store.configure(choices=choices, disabled=disabled,
                     order=order, expected=self.original), self.done)

    def rollback(self):
        if messagebox.askyesno('回退上一版', '恢复上次变更前的模组及功能选择？未保存的选择将丢弃。', parent=self):
            self.run(lambda _: self.store.rollback(), self.done)

    def done(self, result):
        self.refresh()
        self.close()
