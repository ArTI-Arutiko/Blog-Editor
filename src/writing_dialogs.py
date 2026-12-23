"""Modal writing tools. A dialog keeps its original document and never writes an article."""
from bisect import bisect_right
import re
import tkinter as tk
from tkinter import ttk, font, messagebox

from body_editor import html_ranges
from editor_theme import BORDER, PANEL, TEXT, tree_ink
from writing_markup import TEMPLATES, COMMAND


class Dialog:
    def __init__(self, tools, title):
        self.tools = tools
        self.text = tools.text
        self.editor = tools.editor
        self.window = win = tk.Toplevel(self.editor)
        win.withdraw()
        win.title(title)
        win.transient(self.editor)
        self.area = ttk.Frame(win, padding=14)
        self.area.pack(fill='both', expand=True)
        self.footer = ttk.Frame(self.area)
        self.footer.pack(side='bottom', fill='x', pady=(10, 0))
        self.status = ttk.Label(self.area, style='Muted.TLabel')
        self.status.pack(side='bottom', fill='x', pady=(7, 0))
        win.protocol('WM_DELETE_WINDOW', self.close)
        win.bind('<Escape>', self.close)

    def show(self, focus):
        self.editor.center_dialog(self.window)
        self.window.grab_set()
        focus.focus_set()

    def close(self, *_):
        self.window.destroy()
        if self.tools.active():
            self.text.focus_set()


class TemplateDialog(Dialog):
    def __init__(self, tools):
        super().__init__(tools, '管理斜杠模板')
        self.templates = tools.saved_templates()
        self.current = None
        ttk.Label(self.area, text='在空段落输入 / 和模板名，按 Enter 插入。').pack(anchor='w')
        ttk.Label(self.area, style='Muted.TLabel',
                  text='{n} 根据上方三级标题自动编号    {cursor} 指定插入后光标的位置').pack(anchor='w', pady=5)
        body = ttk.Frame(self.area)
        body.pack(fill='both', expand=True, pady=6)
        left = ttk.Frame(body)
        left.pack(side='left', fill='y', padx=(0, 10))
        self.commands = tk.Listbox(left, width=18, relief='flat', background=PANEL,
                                   highlightthickness=1, highlightbackground=BORDER, exportselection=False)
        self.commands.pack(fill='both', expand=True)
        self.commands.bind('<<ListboxSelect>>', self.select)
        self.name = ttk.Entry(left, width=16)
        self.name.pack(fill='x', pady=5)
        controls = ttk.Frame(left)
        controls.pack(fill='x')
        ttk.Button(controls, text='添加', width=6, command=self.add).pack(side='left', fill='x', expand=True)
        ttk.Button(controls, text='删除', width=6, command=self.delete).pack(side='right', fill='x', expand=True)
        self.body = tk.Text(body, width=48, height=15, undo=True, wrap='word', background=PANEL,
                            borderwidth=0, highlightthickness=1, highlightbackground=BORDER, padx=8, pady=6)
        self.body.pack(fill='both', expand=True)
        ttk.Button(self.footer, text='恢复默认', command=self.reset).pack(side='left')
        ttk.Button(self.footer, text='保存', command=self.save).pack(side='right')
        ttk.Button(self.footer, text='取消', command=self.close).pack(side='right', padx=6)
        self.name.bind('<Return>', self.add)
        self.rebuild()
        self.show(self.body if self.current else self.name)

    def read(self):
        if self.current:
            self.templates[self.current] = self.body.get('1.0', 'end-1c')

    def rebuild(self, name=None):
        self.current = None
        self.commands.delete(0, 'end')
        for key in self.templates:
            self.commands.insert('end', '/' + key)
        if self.templates:
            index = list(self.templates).index(name) if name else 0
            self.commands.selection_set(index)
            self.commands.see(index)
            self.select()
        else:
            self.body.delete('1.0', 'end')
            self.body.configure(state='disabled')
            self.status.configure(text='在左下方输入模板名，点击添加。')

    def select(self, *_):
        selected = self.commands.curselection()
        if not selected:
            return
        self.read()
        self.current = list(self.templates)[selected[0]]
        self.body.configure(state='normal')
        self.body.delete('1.0', 'end')
        self.body.insert('1.0', self.templates[self.current])
        self.body.mark_set('insert', '1.0')
        self.body.edit_reset()
        self.status.configure(text=f'正在编辑 /{self.current}   ·   在左下方输入新名称即可添加模板。')

    def add(self, *_):
        key = self.name.get().strip().lstrip('/／').casefold()
        if not COMMAND.fullmatch(key):
            self.status.configure(text='名称可包含中文、字母、数字、连字符和下划线，最多 40 字。')
        elif key in self.templates or key in self.tools.commands:
            self.status.configure(text='该命令已存在。')
        else:
            self.read()
            self.templates[key] = '{cursor}'
            self.name.delete(0, 'end')
            self.rebuild(key)
            self.body.focus_set()
        return 'break'

    def delete(self):
        if self.current:
            del self.templates[self.current]
            self.rebuild()

    def reset(self):
        self.templates = dict(TEMPLATES)
        self.rebuild()

    def save(self):
        self.read()
        for key, value in self.templates.items():
            if not value.strip() or value.count('{cursor}') > 1:
                self.rebuild(key)
                self.status.configure(text='模板内容不能为空，且最多只能有一个 {cursor}。')
                return
        try:
            self.editor.settings.save(writing_templates=self.templates.copy())
        except (ValueError, OSError) as error:
            messagebox.showerror('无法保存模板', str(error), parent=self.window)
            return
        self.close()


class TableDialog(Dialog):
    names = {'默认': '', '左对齐': 'left', '居中': 'center', '右对齐': 'right'}

    def __init__(self, tools, table, commit, row=0):
        super().__init__(tools, '编辑 Markdown 表格')
        self.table = table
        self.commit = commit
        self.row, self.col = row, 0
        self.unit = max(1, font.nametofont('TkDefaultFont').measure('0'))
        controls = ttk.Frame(self.area)
        controls.pack(fill='x', pady=(0, 8))
        for caption, op in [('＋行', self.add_row), ('删行', self.remove_row),
                            ('＋列', self.add_col), ('删列', self.remove_col)]:
            ttk.Button(controls, text=caption, width=6, command=op).pack(side='left', padx=2)
        self.alignment = ttk.Combobox(controls, values=list(self.names), state='readonly', width=8)
        self.alignment.pack(side='right', padx=3)
        self.alignment.bind('<<ComboboxSelected>>', self.align)
        ttk.Label(controls, text='本列').pack(side='right')
        pane = ttk.Frame(self.area)
        pane.pack(fill='both', expand=True)
        tree = self.grid = ttk.Treeview(pane, show='headings', selectmode='browse', height=10)
        vertical = ttk.Scrollbar(pane, command=tree.yview)
        horizontal = ttk.Scrollbar(pane, orient='horizontal', command=tree.xview)
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        vertical.pack(side='right', fill='y')
        horizontal.pack(side='bottom', fill='x')
        tree.pack(fill='both', expand=True)
        tree.bind('<ButtonRelease-1>', self.click)
        tree.bind('<KeyRelease-Up>', self.pick_row)
        tree.bind('<KeyRelease-Down>', self.pick_row)
        fields = ttk.Frame(self.area)
        fields.pack(fill='x', pady=(8, 0))
        self.location = ttk.Label(fields, width=14)
        self.location.pack(side='left')
        self.value = tk.StringVar(self.window)
        self.field = ttk.Entry(fields, textvariable=self.value)
        self.field.pack(side='left', fill='x', expand=True)
        self.value.trace_add('write', self.edit)
        for key in ('<Tab>', '<Return>'):
            self.field.bind(key, lambda e: self.advance(1))
        self.field.bind('<Shift-Tab>', lambda e: self.advance(-1))
        self.status.configure(text='第一行是表头。点选单元格后直接输入，Tab 切换。拖动列分隔线调宽。')
        ttk.Button(self.footer, text='写入正文', command=self.apply).pack(side='right')
        ttk.Button(self.footer, text='取消', command=self.close).pack(side='right', padx=6)
        self.rebuild()
        self.show(self.field)

    def rebuild(self):
        tree = self.grid
        tree.delete(*tree.get_children())
        tree.configure(columns=[f'c{i}' for i in range(len(self.table.widths))])
        for i, width in enumerate(self.table.widths):
            tree.heading(i, text=f'第 {i+1} 列')
            anchor = {'center':'center','right':'e'}.get(self.table.align[i], 'w')
            tree.column(i, width=min(200, max(6, width))*self.unit,
                        minwidth=6*self.unit, stretch=False, anchor=anchor)
        self.pixels = [tree.column(i, 'width') for i in range(len(self.table.widths))]
        for i, row in enumerate(self.table.rows):
            tree.insert('', 'end', iid=str(i), values=row, tags=('header',) if i == 0 else ())
        tree.tag_configure('header', foreground=tree_ink(tree, '#51d8ae'))
        self.select()

    def select(self):
        tree = self.grid
        tree.selection_set(str(self.row))
        tree.focus(str(self.row))
        tree.see(str(self.row))
        self.location.configure(text=('表头' if self.row == 0 else f'第 {self.row+1} 行') + f' · {self.col+1} 列')
        self.value.set(self.table.rows[self.row][self.col])
        self.field.focus_set()
        self.field.selection_range(0, 'end')
        self.alignment.set(next(k for k, v in self.names.items() if v == self.table.align[self.col]))
        for i in range(len(self.table.widths)):
            tree.heading(i, text=('● ' if i == self.col else '') + f'第 {i+1} 列')
        if tree.winfo_ismapped():
            total = sum(self.pixels)
            x = sum(self.pixels[:self.col])
            lo, hi = tree.xview()
            if x < total * lo or x + self.pixels[self.col] > total * hi:
                tree.xview_moveto(x / total)

    def edit(self, *_):
        value = self.value.get()
        self.table.rows[self.row][self.col] = value
        self.grid.set(str(self.row), self.col, value)

    def align(self, *_):
        value = self.names[self.alignment.get()]
        self.table.align[self.col] = value
        self.grid.column(self.col, anchor={'center':'center','right':'e'}.get(value, 'w'))

    def pick_row(self, *_):
        if self.grid.selection():
            self.row = int(self.grid.selection()[0])
            self.select()

    def click(self, event):
        if self.widths_changed():
            return
        row, column = self.grid.identify_row(event.y), self.grid.identify_column(event.x)
        if row and column and column != '#0':
            self.row, self.col = int(row), int(column[1:])-1
            self.select()

    def widths_changed(self):
        changed = False
        for i, old in enumerate(self.pixels):
            width = self.grid.column(i, 'width')
            if old != width:
                self.table.widths[i] = max(3, round(width/self.unit))
                self.pixels[i] = width
                changed = True
        return changed

    def advance(self, step):
        count = len(self.table.widths)
        index = (self.row * count + self.col + step) % (len(self.table.rows) * count)
        self.row, self.col = divmod(index, count)
        self.select()
        return 'break'

    def add_row(self):
        self.row += 1
        self.table.rows.insert(self.row, [''] * len(self.table.widths))
        self.rebuild()

    def add_col(self):
        self.col += 1
        for row in self.table.rows:
            row.insert(self.col, '')
        self.table.widths.insert(self.col, 14)
        self.table.align.insert(self.col, '')
        self.rebuild()

    def remove_row(self):
        if len(self.table.rows) > 1:
            self.table.rows.pop(self.row)
            self.row = min(self.row, len(self.table.rows)-1)
            self.rebuild()

    def remove_col(self):
        if len(self.table.widths) > 1:
            for row in [*self.table.rows, self.table.widths, self.table.align]:
                row.pop(self.col)
            self.col = min(self.col, len(self.table.widths)-1)
            self.rebuild()

    def apply(self):
        self.widths_changed()
        self.commit(self.table.markdown())
        self.close()


class FindDialog(Dialog):
    """Find in a snapshot and replace within one undo group. Never edit protected HTML."""
    tag = 'writer_find'

    def __init__(self, tools):
        super().__init__(tools, '查找与替换')
        t = self.text
        t.tag_configure(self.tag, background='#87551c', foreground=TEXT)
        t.tag_raise(self.tag)
        self.matches = []
        self.key = self.current = None
        self.start = len(t.get('1.0', 'insert'))
        fields = ttk.Frame(self.area)
        fields.pack(fill='x', pady=5)
        self.query = ttk.Entry(fields, width=34)
        self.replacement = ttk.Entry(fields, width=34)
        for row, (caption, field) in enumerate((('查找', self.query), ('替换为', self.replacement))):
            ttk.Label(fields, text=caption).grid(row=row, column=0, padx=(0, 8))
            field.grid(row=row, column=1, sticky='ew', pady=3)
        fields.columnconfigure(1, weight=1)
        if t.tag_ranges('sel'):
            seed = t.get('sel.first', 'sel.last')
            if '\n' not in seed and len(seed) <= 200:
                self.query.insert(0, seed)
                self.query.selection_range(0, 'end')
                self.start = len(t.get('1.0', 'sel.first'))
        self.case = tk.BooleanVar(self.window, False)
        self.regex = tk.BooleanVar(self.window, False)
        options = ttk.Frame(self.area)
        options.pack(fill='x')
        for name, value in (('区分大小写', self.case), ('正则表达式', self.regex)):
            ttk.Checkbutton(options, text=name, variable=value).pack(side='left', padx=6)
        for caption, operation in [('上一个', lambda: self.move(-1)), ('下一个', self.move),
                                   ('替换', self.replace), ('全部替换', lambda: self.replace(True))]:
            ttk.Button(self.footer, text=caption, command=operation).pack(side='left', padx=2, expand=True, fill='x')
        for field in (self.query, self.replacement):
            field.bind('<Return>', lambda e: self.move())
            field.bind('<Shift-Return>', lambda e: self.move(-1))
        self.status.configure(text='Enter 查找下一个，Shift + Enter 查找上一个。', wraplength=round(380*self.editor.ui_scale))
        self.show(self.query)

    def scan(self):
        value = self.query.get()
        source = self.text.get('1.0', 'end-1c')
        key = (value, self.regex.get(), self.case.get(), source)
        if self.key == key:
            return True
        self.text.tag_remove(self.tag, '1.0', 'end')
        self.key = self.current = None
        if not value:
            self.status.configure(text='请输入要查找的内容。')
            return False
        try:
            pattern = re.compile(value if self.regex.get() else re.escape(value),
                                 re.M | (0 if self.case.get() else re.I))
            self.matches = list(pattern.finditer(source))
        except (re.error, RecursionError, OverflowError) as error:
            self.status.configure(text=f'表达式有误  {error}')
            return False
        if not self.matches:
            self.status.configure(text='没有找到匹配项。')
            return False
        self.key = key
        self.source = source
        protected = html_ranges(source) if self.text.mode == 0 and '<' in source else []
        self.protected = []
        for left, right in protected:
            if not self.protected or self.protected[-1][1] <= left:
                self.protected.append((left, right))
            elif self.protected[-1][1] < right:
                self.protected[-1] = self.protected[-1][0], right
        self.starts = [a for a, _ in self.protected]
        return True

    def locked(self, match):
        index = bisect_right(self.starts, match.start())
        return (index and match.start() < self.protected[index-1][1]
                or index < len(self.starts) and self.starts[index] < match.end())

    def move(self, step=1):
        if self.scan():
            if self.current is None:
                if step > 0:
                    self.current = next((i for i, m in enumerate(self.matches) if m.start() >= self.start), 0)
                else:
                    self.current = next((i for i in reversed(range(len(self.matches)))
                                         if self.matches[i].start() < self.start), len(self.matches)-1)
            else:
                self.current = (self.current+step) % len(self.matches)
            self.show_match()
        return 'break'

    def show_match(self):
        t = self.text
        match = self.matches[self.current]
        t.tag_remove(self.tag, '1.0', 'end')
        left, right = match.span()
        index = f'1.0 + {left} chars'
        t.see(index)
        t.tag_add(self.tag, index, f'1.0 + {right} chars')
        hint = '  ·  HTML 已保护' if self.locked(match) else ''
        self.status.configure(text=f'{self.current+1} / {len(self.matches)}   ·   第 {t.index(index).split(".")[0]} 行{hint}')

    def replace(self, all_matches=False):
        if not self.scan():
            return
        if self.current is None and not all_matches:
            self.move()
        chosen = self.matches if all_matches else [self.matches[self.current]]
        safe = [m for m in chosen if not self.locked(m)]
        if not safe:
            self.status.configure(text='已保护 HTML。如需修改，请切到「保持显示原文」。')
            return
        replacement = self.replacement.get()
        first, last = safe[0].start(), safe[-1].end()
        parts, start = [], first
        try:
            for match in safe:
                parts.append(self.source[start:match.start()])
                parts.append(match.expand(replacement) if self.regex.get() else replacement)
                start = match.end()
        except (re.error, IndexError, OverflowError) as error:
            self.status.configure(text=f'替换表达式有误  {error}')
            return
        updated = ''.join(parts)
        if all_matches and len(safe) > 1 and not messagebox.askokcancel(
                '全部替换', f'确认替换当前正文中的 {len(safe)} 处匹配吗？', parent=self.window):
            return
        t = self.text
        t.tag_remove(self.tag, '1.0', 'end')
        t.tag_remove('sel', '1.0', 'end')
        t.clear_photos()
        t.change(f'1.0 + {first} chars', f'1.0 + {last} chars', updated, len(updated))
        self.start = first + len(updated)
        self.key = self.current = None
        skipped = len(chosen)-len(safe)
        note = f'，跳过 {skipped} 个受保护匹配' if skipped else ''
        self.status.configure(text=f'已替换 {len(safe)} 处{note}。')
        if not all_matches and self.scan():
            self.move()

    def close(self, *_):
        self.text.tag_remove(self.tag, '1.0', 'end')
        if self.current is not None:
            match = self.matches[self.current]
            self.text.tag_remove('sel', '1.0', 'end')
            self.text.mark_set('insert', f'1.0 + {match.start()} chars')
            self.text.see('insert')
        super().close()
