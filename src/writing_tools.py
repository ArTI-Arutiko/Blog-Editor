"""Per-document commands and lightweight popovers inside the active BodyEditor."""
from pathlib import Path
import re
import tkinter as tk
import writing_extensions as extensions
from tkinter import filedialog, messagebox, simpledialog, ttk
from urllib.parse import quote

from body_editor import CHARACTER_FORMATS, HEADING
from editor_theme import BORDER, MUTED, PANEL, SELECTED, TEXT
from format_toolbar import icon, tooltip
from writing_dialogs import FindDialog, TableDialog, TemplateDialog
from writing_markup import (COMMAND, ITEM, LISTS, TEMPLATES, Table, continue_item,
                            expand, list_lines, statistics)


def install(editor):
    text = editor.body_editor
    if not hasattr(text, 'writing_tools'):
        text.writing_tools = WritingTools(editor, text)
    return text.writing_tools


def row_of(index):
    return int(str(index).split('.')[0])


class WritingTools:
    commands = {
        **{f'h{i}': f'标题 {i}' for i in range(1, 7)},
        'code': '代码块', 'math': '独立公式', 'image': '插入图片', 'file': '插入附件',
        'table': '表格', 'ul': '无序列表', 'ol': '有序列表', 'todo': '待办事项',
        'quote': '引用', 'line': '分隔线', 'templates': '管理模板',
    }

    def __init__(self, editor, text):
        self.editor, self.text = editor, text
        self.stats = tk.StringVar(text)
        self.paint = self.menu = self.bar = None
        self.choices = []
        self.jobs = {}
        self.old_edit = text.on_edit
        text.on_edit = self.edited
        self.later('stats', self.count, 300)
        for key in ('Up', 'Down'):
            text.bind(f'<{key}>', self.navigate, add='+')
        text.bind('<Tab>', self.tab, add='+')
        text.bind('<Shift-Tab>', self.tab, add='+')
        text.bind('<Escape>', self.escape, add='+')
        text.bind('<ButtonRelease-1>', self.selected, add='+')
        text.bind('<ButtonPress-1>', self.toggle_task, add='+')
        text.bind('<KeyRelease>', self.key_selection, add='+')
        for key in ('<Left>', '<Right>', '<Home>', '<End>', '<Prior>', '<Next>',
                    '<FocusOut>', '<Unmap>', '<ButtonPress-1>', '<Configure>'):
            text.bind(key, self.hide, add='+')
        text.bind('<Destroy>', self.cleanup, add='+')
        text.bind('<Map>', self.mapped, add='+')
        text.vbar.bind('<ButtonPress-1>', self.hide, add='+')

    def active(self):
        return self.editor.body_editor is self.text and self.text.winfo_exists()

    def later(self, name, action, delay=0):
        def run():
            self.jobs.pop(name, None)
            action()
        self.cancel(name)
        self.jobs[name] = self.text.after(delay, run) if delay else self.text.after_idle(run)

    def cancel(self, name):
        job = self.jobs.pop(name, None)
        if job:
            self.text.after_cancel(job)

    def cleanup(self, *_):
        for name in list(self.jobs):
            self.cancel(name)

    def mapped(self, *_):
        self.later('stats', self.count, 300)

    def count(self):
        if self.active() and self.paint is None:
            self.stats.set(statistics(self.text.get('1.0', 'end-1c')))

    def edited(self):
        if self.old_edit:
            self.old_edit()
        if self.active():
            self.later('stats', self.count, 750)
            if self.bar:
                self.bar.place_forget()
            t = self.text
            if self.choices or t.get('insert linestart', 'insert linestart +1c') in ('/', '／'):
                self.later('slash', self.slash)

    def hide(self, *_):
        self.cancel('selection')
        self.cancel('slash')
        if self.menu:
            self.menu.place_forget()
        if self.bar:
            self.bar.place_forget()
        self.choices = []

    def escape(self, *_):
        was_open = self.paint is not None or self.choices
        self.hide()
        if self.paint is not None:
            self.paint = None
            self.count()
        if was_open:
            return 'break'

    def saved_templates(self):
        data = self.editor.settings.data.get('writing_templates')
        if not isinstance(data, dict):
            return TEMPLATES.copy()
        return {key.casefold(): body for key, body in data.items()
                if COMMAND.fullmatch(key) and key.casefold() not in self.commands and isinstance(body, str)}

    def templates(self):
        if self.active():
            self.hide()
            return TemplateDialog(self)

    def find(self):
        if self.active():
            self.hide()
            return FindDialog(self)

    def span(self):
        t = self.text
        start, end = map(str, t.tag_ranges('sel') or (t.index('insert'),) * 2)
        first = row_of(start)
        last = row_of(end)
        if last > first and end.endswith('.0'):
            last -= 1
        if any(a <= last and b >= first for a, b in t.blocks):
            return
        return first, last

    def rewrite(self, first, last, value, select=False):
        t = self.text
        start, end = f'{first}.0', f'{last}.end'
        old = t.get(start, end)
        if old != value:
            t.tag_remove('sel', '1.0', 'end')
            offset = len(value)
            if not select and first == last and t.compare('insert', '>=', start):
                offset = max(0, offset - len(t.get('insert', end)))
            t.change(start, end, value, offset)
            if select:
                t.tag_add('sel', start, end)
        t.focus_set()
        return 'break'

    def list(self, kind):
        if not self.active():
            return
        self.hide()
        span = self.span()
        if not span:
            return
        a, b = span
        lines = self.text.get(f'{a}.0', f'{b}.end').split('\n')
        self.rewrite(a, b, '\n'.join(list_lines(lines, kind)), a != b)

    def tab(self, event):
        if not self.active() or event.state & 0x2000c:
            return
        self.flush_slash()
        if self.choices:
            return self.run()
        span = self.span()
        if span is None:
            return
        first, last = span
        lines = self.text.get(f'{first}.0', f'{last}.end').split('\n')
        match = next((ITEM.match(line) for line in lines if line.strip()), None)
        if not match:
            return
        step = ' ' * max(2, len(match[2]) + 1)
        if event.state & 1:
            lines = [re.sub(r'^(?:\t| {1,'+str(len(step))+'})', '', s) for s in lines]
        else:
            lines = [(step + s if s.strip() else s) for s in lines]
        return self.rewrite(first, last, '\n'.join(lines), first != last)

    def toggle_task(self, event):
        t = self.text
        if not self.active() or t.mode == 2 or event.state & 0x2000d:
            return
        index = t.index(f'@{event.x},{event.y}')
        row = row_of(index)
        if t.code_bounds(index):
            return
        marker = ITEM.match(t.get(f'{row}.0', f'{row}.end'))
        if not marker or not marker[4]:
            return
        column = int(index.split('.')[1])
        check = marker.start(4)
        if abs(column-check) > 1:
            return
        t.cancel_selection()
        t.tag_remove('sel', '1.0', 'end')
        t.focus_set()
        return t.change(f'{row}.{check}', f'{row}.{check+1}', 'x' if marker[4] == ' ' else ' ')

    def enter(self, event):
        if not self.active() or self.text.code_bounds('insert'):
            return
        self.flush_slash()
        if self.choices:
            return self.run()
        t = self.text
        if t.tag_ranges('sel'):
            return
        line = t.get('insert linestart', 'insert lineend')
        marker = ITEM.match(line)
        if not marker or len(t.get('insert linestart', 'insert')) < marker.end():
            return
        if not line[marker.end():].strip():
            # End an empty item, leaving an ordinary paragraph after the list.
            before = t.get('insert linestart -2 chars', 'insert linestart')
            return t.change('insert linestart', 'insert lineend', '\n' if before.strip() else '')
        return t.type_text('\n' + continue_item(marker))

    def float_at(self, panel, bounds, above=False):
        x, y, _, height = bounds
        t = self.text
        panel.update_idletasks()
        width = min(panel.winfo_reqwidth(), max(1, t.winfo_width()-12))
        size = min(panel.winfo_reqheight(), max(1, t.winfo_height()-10))
        upper = y-10
        lower = t.winfo_height()-y-height-10
        if (above and upper >= size) or (lower < size and upper > lower):
            size = min(size, max(40, upper))
            bottom = y-size-5
        else:
            size = min(size, max(40, lower))
            bottom = y+height+5
        x = max(5, min(x, t.winfo_width()-width-6))
        panel.place(x=x, y=max(4, bottom), width=width, height=size, bordermode='outside')
        panel.lift()

    def insert_menu(self):
        self.hide()
        if self.active() and self.span():
            self.text.focus_set()
            self.text.see('insert')
            self.open_menu('', False)

    def slash(self):
        t = self.text
        if not self.active() or t.focus_get() is not t:
            return
        raw = t.get('insert linestart', 'insert lineend')
        if (not re.fullmatch(r'[/／][\w-]{0,40}', raw) or not t.compare('insert', '==', 'insert lineend')
                or t.code_bounds('insert') or row_of(t.index('insert')) in t.rich_lines):
            self.hide()
            return
        self.open_menu(raw[1:].casefold(), True)

    def flush_slash(self):
        # Fast typing can queue Enter before the previous keystroke's idle refresh.
        if 'slash' in self.jobs:
            self.cancel('slash')
            self.slash()

    def open_menu(self, query, typed):
        t = self.text
        self.hide()
        definitions = {**self.commands, **{name: '模板' for name in self.saved_templates()}}
        for item in extensions.items(self.editor, 'template') + extensions.items(self.editor, 'command'):
            definitions[item['name']] = item['label'] + ' · ' + item['owner']
        choices = [key for key, name in definitions.items() if query in key or query in name]
        box = t.bbox('insert')
        if not choices or not box:
            return
        self.choices = sorted(choices, key=lambda key: (key != query, not key.startswith(query)))
        self.typed = typed
        self.origin = t.index('insert')
        if self.menu is None:
            self.menu = tk.Frame(t, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
            listing = self.listing = tk.Listbox(self.menu, width=28, font=('Microsoft YaHei UI', 10),
                bg=PANEL, fg=TEXT, bd=0, highlightthickness=0, exportselection=False,
                selectbackground=SELECTED, selectforeground=TEXT, activestyle='none', takefocus=False)
            listing.pack(fill='both', expand=True, padx=4, pady=(5, 0))
            listing.bind('<Motion>', lambda e: self.choose(self.listing.nearest(e.y)))
            listing.bind('<ButtonPress-1>', lambda e: self.run(self.listing.nearest(e.y)))
            tk.Label(self.menu, bg=PANEL, fg=MUTED, text='↑ ↓ 选择    Enter 插入    Esc 取消').pack(pady=4)
        self.listing.delete(0, 'end')
        for key in self.choices:
            self.listing.insert('end', f'  /{key}     {definitions[key]}')
        self.listing.configure(height=min(8, len(choices)))
        self.choose(0)
        self.float_at(self.menu, box)

    def choose(self, index):
        if self.choices:
            self.listing.selection_clear(0, 'end')
            self.listing.selection_set(index)
            self.listing.see(index)

    def navigate(self, event):
        if self.active() and self.choices and not (event.state & 0x2000d):
            selected = self.listing.curselection()
            index = selected[0] if selected else 0
            self.choose((index + (1 if event.keysym == 'Down' else -1)) % len(self.choices))
            return 'break'

    def target(self, typed):
        t = self.text
        line = t.get('insert linestart', 'insert lineend')
        if typed or not line.strip():
            return t.index('insert linestart'), t.index('insert lineend'), ''
        index = t.index('insert lineend')
        return index, index, '\n\n'

    def run(self, index=None):
        if not self.choices or not self.active():
            return
        index = index if index is not None else (self.listing.curselection() or (0,))[0]
        key = self.choices[index]
        t = self.text
        if self.origin != t.index('insert'):
            self.hide()
            return
        a, b, prefix = self.target(self.typed)
        self.hide()
        t.focus_set()
        for item in extensions.items(self.editor, 'template') + extensions.items(self.editor, 'command'):
            if key != item['name']:
                continue
            if item['kind'] == 'command':
                return extensions.command(self.editor, item, a, b, prefix)
            value, offset = expand(item['value'], t.get('1.0', a))
            return t.change(a, b, prefix + value, len(prefix) + offset)
        if key == 'templates':
            if self.typed:
                t.change(a, b, '')
            self.templates()
            return 'break'
        if key == 'table':
            self.table((a, b, prefix))
            return 'break'
        if key == 'math':
            if prefix:
                t.change(a, b, prefix)
                return t.display_math(None)
            t.change(a, b, '')
            return t.display_math(None)
        templates = self.saved_templates()
        if key in templates:
            value, offset = expand(templates[key], t.get('1.0', a))
        elif key in ('image', 'file'):
            filters = [('图片', '*.png *.jpg *.jpeg *.gif *.webp *.bmp *.avif *.tif *.tiff')] if key == 'image' else []
            files = filedialog.askopenfilenames(parent=self.editor, title=self.commands[key],
                                                 filetypes=filters + [('所有文件', '*.*')])
            if files:
                t.import_files(map(Path, files), 'picker', lambda text: t.change(a, b, prefix + text))
            return 'break'
        else:
            content = {'code': '\x60\x60\x60\n{cursor}\n\x60\x60\x60', 'quote': '> ', 'line': '---\n\n',
                       **{f'h{i}': '#' * i + ' ' for i in range(1, 7)},
                       **{k: LISTS[v] for k, v in self.commands.items() if v in LISTS}}
            value, offset = expand(content[key], '')
        t.tag_remove('sel', '1.0', 'end')
        return t.change(a, b, prefix+value, len(prefix)+offset)

    def table(self, target=None):
        if not self.active() or not self.span():
            return
        self.hide()
        t = self.text
        lines = t.get('1.0', 'end-1c').split('\n')
        row = row_of(t.index('insert'))-1
        existing = Table.at(lines, row) if not target else None
        if existing:
            lo, hi, data = existing
            if any(a <= hi+1 and b >= lo+1 for a, b in t.blocks):
                return
            first, last, prefix = f'{lo+1}.0', f'{hi+1}.end', ''
            initial = max(0, row-lo-1)
        else:
            data, initial = Table.empty(), 0
            first, last, prefix = target or self.target(False)

        def commit(value):
            if self.active() and t.get(first, last) != prefix+value:
                t.change(first, last, prefix + value)
        return TableDialog(self, data, commit, initial)

    def key_selection(self, event):
        if event.state & 1 or event.keysym in ('Shift_L', 'Shift_R'):
            self.selected()

    def selected(self, *_):
        if self.active() and self.text.tag_ranges('sel') and self.text.mode != 2:
            self.later('selection', self.show_bar, 100)
        elif self.bar:
            self.bar.place_forget()

    def show_bar(self):
        t = self.text
        if not self.active() or t.focus_get() is not t or t.selecting or not self.span():
            return
        bounds = t.tag_ranges('sel')
        if not bounds:
            return
        value = t.get(*bounds).strip()
        if not value or re.search(r'<!--|<img\b|<a\b|!\[', value, re.I):
            return
        if self.paint is not None:
            self.apply_brush(*bounds)
            return
        point = t.bbox(bounds[0]) or t.bbox(bounds[1])
        if not point:
            return
        if self.bar is None:
            bar = self.bar = tk.Frame(t, bg=BORDER, bd=0, padx=1, pady=1)
            for name in ('粗体', '斜体', '下划线', '中划线', '清除格式'):
                picture = icon(bar, name, round(17*self.editor.ui_scale))
                button = ttk.Button(bar, image=picture, style='Format.TButton', takefocus=False,
                                    command=lambda n=name: self.format(n))
                button.picture = picture
                button.pack(side='left')
                tooltip(button, name)
            for name, command in [('链接', self.link), ('格式刷', self.brush)]:
                ttk.Button(bar, text=name, width=5, command=command, takefocus=False).pack(side='left', fill='y')
        self.float_at(self.bar, point, above=True)

    def format(self, name):
        self.hide()
        if self.active() and self.text.tag_ranges('sel'):
            self.text.format_selection(name)

    def link(self):
        self.hide()
        t = self.text
        if self.active() and t.tag_ranges('sel'):
            left, right = map(str, t.tag_ranges('sel'))
            label = t.get(left, right)
            if '\n' in label or '<' in label:
                messagebox.showinfo('插入链接', '请在一行内选中链接文字。', parent=self.editor)
                return
            target = simpledialog.askstring('插入链接', '网址或相对路径', parent=self.editor)
            if target and target.strip():
                target = quote(target.strip(), safe='/:?@#=,;+$!%&')
                label = re.sub(r'([\\\[\]])', r'\\\1', label)
                try:
                    text = extensions.asset_override(self.editor, 'link.markup', f'[{label}]({target})',
                                                     label=label, url=target, file=None)
                    t.change(left, right, text)
                except (ValueError, OSError) as error:
                    messagebox.showerror('无法插入链接', str(error), parent=self.editor)
            t.focus_set()

    def brush(self):
        self.hide()
        if not self.active() or not self.span():
            return
        if self.paint is not None:
            return self.escape()
        t = self.text
        selection = t.tag_ranges('sel')
        pos = str(selection[0]) if selection else t.index('insert')
        if 'hidden' in t.tag_names(pos):
            hidden = t.tag_nextrange('hidden', pos)
            if hidden and t.compare(hidden[0], '==', pos):
                pos = str(hidden[1])
        if t.compare(pos, '==', pos+' lineend') and not pos.endswith('.0'):
            pos += ' -1 chars'
        tags = t.tag_names(pos)
        kinds = [kind for kind in CHARACTER_FORMATS.values() if 'fmt_'+kind in tags]
        for (bold, italic, small), tag in t.format_fonts.items():
            if tag in tags:
                if bold:
                    kinds.append('strong')
                if italic:
                    kinds.append('em')
        heading = HEADING.match(t.get(pos+' linestart', pos+' lineend'))
        alignment = next((name[6:] for name in tags if name.startswith('align_')), None)
        self.paint = kinds, heading[1] if heading else '', alignment
        t.tag_remove('sel', '1.0', 'end')
        t.focus_set()
        self.stats.set('格式刷已就绪   ·   选中目标文字，按 Esc 取消')

    def apply_brush(self, left, right):
        kinds, heading, alignment = self.paint
        self.paint = None
        t = self.text
        a, b = map(str, (left, right))
        if heading or alignment:
            a = t.index(a+' linestart')
            b = t.index(b+' lineend')
        before = t.get(a+' linestart', a)
        after = t.get(b, b+' lineend')
        for _ in range(12):
            l = re.search(r'<(em|strong|u|s|sub|sup)>$', before)
            if not l or not after.startswith(f'</{l[1]}>'):
                break
            size = len(l[0])
            a, b = t.index(f'{a} - {size} chars'), t.index(f'{b} + {size+1} chars')
            before, after = before[:-size], after[size+1:]
        old = t.get(a, b)
        # A partial tag selection must never rewrite an image, link or unmatched tag.
        wrappers = re.compile(r'<(em|strong|u|s|sub|sup)>(.*?)</\1>', re.S)
        body = old
        while wrappers.search(body):
            body = wrappers.sub(r'\2', body)
        if re.search(r'</?[A-Za-z!]', body):
            self.count()
            return
        result = []
        for line in body.split('\n'):
            if line.strip():
                prefix = HEADING.match(line)
                if prefix:
                    line = line[prefix.end():]
                for kind in kinds:
                    line = f'<{kind}>{line}</{kind}>'
                title = heading or (prefix[1] if prefix else '')
                if title:
                    line = title + ' ' + line
            result.append(line)
        updated = '\n'.join(result)
        if alignment:
            updated = f'<div style="text-align: {alignment}">\n\n{updated}\n\n</div>'
        if old != updated:
            t.tag_remove('sel', '1.0', 'end')
            t.formatting = True
            try:
                t.change(a, b, updated)
            finally:
                t.formatting = False
        self.count()
