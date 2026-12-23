"""Manual mod activation and a local, source-only mod editor."""
import json
from pathlib import Path
from queue import Queue
import re
from tempfile import NamedTemporaryFile
from threading import Thread
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from editor_theme import BORDER, PANEL, SELECTED, TEXT, tree_ink
from mod_store import ENTRIES, generate_key, package, sign, update_hashes, verify
from shortcuts import chord


FILES = ('format.py', 'manifest.json')
TEMPLATE = '''"""统计当前文章目录，运行时只读取文件名。"""


def register(editor):
    page = editor.category("我的工具").page("{id}")
    page.select("文件类型", [".md", ".mdx"])
    page.add_task("统计文章", count)


def count(ctx):
    suffix = ctx.options["文件类型"]
    total = sum(1 for path in ctx.articles.rglob("*" + suffix) if path.is_file())
    ctx.log(f"{{ctx.articles}} 中有 {{total}} 篇 {{suffix}} 文章。")
'''


SAMPLES = {
    '.eft': ('统计文章目录中的 Markdown 文档', TEMPLATE),
    '.emd': ('添加 /hello 指令和正文按钮', '''def register(md):
    md.commands.add("hello", "插入问候", hello)
    md.buttons.add("hello", "问候", hello)


def hello(ctx):
    name = ctx.ask("如何称呼？")
    if name:
        ctx.insert("你好，" + name + "！")
'''),
    '.edc': ('调整按钮圆角和代码背景', '''def register(editor):
    editor.style.set("button.radius", 9)
    editor.style.set("code.background", "#17191f")
    editor.style.set("code.keyword", "#c9adff")
'''),
}


def _files(folder):
    return ENTRIES[folder.suffix.lower()], 'manifest.json'


def _workspace(root, folder):
    """Only edit source packages. Never follow a link into a live installation."""
    folder = Path(folder)
    if not folder.absolute().is_relative_to(root.absolute()):
        raise ValueError('请将模组放入 Mods 后再编辑。')
    relative = folder.absolute().relative_to(root.absolute())
    if (folder.suffix.lower() not in ENTRIES or '..' in relative.parts or
            any(part.lower().endswith(tuple(ENTRIES)) for part in relative.parts[:-1])):
        raise ValueError('请选择 Mods 目录下独立的 .eft、.emd 或 .edc 文件夹。')
    current = root
    for part in ('', *relative.parts):
        current /= part
        if current.is_symlink() or current.is_junction():
            raise ValueError('模组路径不能经过链接或联接点。')
    for name in (*_files(folder), 'manifest.sig'):
        path = folder / name
        if path.is_symlink() or path.is_junction() or (
                path.exists() and (not path.is_file() or path.stat().st_nlink > 1)):
            raise ValueError(f'请将 {name} 替换为普通文件。')
    return folder


def _create(root, identifier, suffix='.eft'):
    description, template = SAMPLES[suffix]
    if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,79}', identifier):
        raise ValueError('ID 请使用 1 至 80 位小写字母、数字、点、下划线或短横线，首字符需为字母或数字。')
    folder = _workspace(root, root / (identifier + suffix))
    folder.mkdir(parents=True)
    manifest = dict(manifest_version=1, id=identifier, name=identifier, version='1.0.0',
                    author='本地作者', api_version=1, description=description,
                    dependencies='*', conflicts=[], integrity=dict(algorithm='SHA256', files={}))
    (folder / ENTRIES[suffix]).write_text(template.format(id=identifier), encoding='utf-8', newline='\n')
    (folder / 'manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    update_hashes(folder)
    return folder


def _read(folder):
    return {name: (folder / name).read_bytes() if (folder / name).exists() else None
            for name in _files(folder)}


def _decode(data):
    return data.decode('utf-8-sig').replace('\r\n', '\n') if data else ''


def _save(folder, previous, contents):
    if _read(folder) != previous:
        raise ValueError('文件已在窗口外修改。请先复制需要保留的内容，再重新打开模组。')
    for name, content in contents.items():
        if previous[name] is not None and content == _decode(previous[name]):
            continue  # Preserve original encoding and line endings of signed files.
        stream = NamedTemporaryFile(dir=folder, delete=False)
        temp = Path(stream.name)
        try:
            with stream:
                stream.write(content.encode('utf-8'))
            temp.replace(folder / name)
        finally:
            temp.unlink(missing_ok=True)


def _external_path(root, chosen):
    path = Path(chosen).resolve()
    if (path.is_relative_to(root.resolve()) or
            path.is_relative_to((root.parent / 'InstalledMods').resolve()) or
            any(part.lower().endswith(tuple(ENTRIES)) for part in path.parent.parts)):
        raise ValueError('请将私钥与导出的压缩包放在 Mods、InstalledMods 和模组文件夹之外。')
    return path


def _confirm(parent, info):
    fingerprint = info.get('fingerprint')
    heading = f'{info["name"]}  ·  {info["id"]}  ·  {info["version"]}\n'
    if fingerprint:
        prompt = ('首次使用此签名。请通过作者独立公布的渠道核对公钥指纹。\n\n'
                  f'SHA-256\n{fingerprint[:32]}\n{fingerprint[32:]}\n\n'
                  '已核对指纹，并信任此作者为这个模组签名？')
    else:
        prompt = ('缺少作者签名，无法确认来源。仅建议用于自己开发的本地模组。\n\n'
                  '确认了解代码内容并允许执行这个未签名模组？')
    return messagebox.askyesno('确认模组来源', heading + '\n' + prompt +
        '\n\nPython 代码会以你的权限运行，可能读写个人文件。', icon='warning',
        default=messagebox.NO, parent=parent)


class _Window(tk.Toplevel):
    def __init__(self, app, store, title, parent=None):
        super().__init__(parent or app)
        self.withdraw()
        self.transient(self.master)
        self.title(title)
        self.app, self.store = app, store
        self.running = False
        self.buttons = []
        self.fields = {}
        self.body = ttk.Frame(self, padding=16)
        self.body.pack(fill='both', expand=True)
        self.status = tk.StringVar(self)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.bind('<Escape>', lambda e: self.close())

    def display(self, width, height):
        scale = self.app.ui_scale
        width, height = self.app.position_window(self, round(width * scale), round(height * scale))
        self.minsize(min(width, round(650 * scale)), min(height, round(400 * scale)))
        self.deiconify()
        self.grab_set()
        self.focus_set()

    def row(self, **options):
        frame = ttk.Frame(self.body)
        frame.pack(fill='x', **options)
        return frame

    def button(self, row, title, command, side='left'):
        button = ttk.Button(row, text=title, width=0, command=lambda: self.attempt(command))
        button.pack(side=side, padx=(0, 6))
        self.buttons.append(button)
        return button

    def attempt(self, command):
        if self.running:
            return
        try:
            command()
        except Exception as error:
            messagebox.showerror('操作未完成', str(error), parent=self)

    def close(self):
        if not self.running:
            self.destroy()

    def run(self, action, success):
        """Wait for hashes and the worker without blocking Tk. Prompt only on the UI thread."""
        self.running = True
        self.status.set('正在检查模组…')
        for button in self.buttons:
            button.state(['disabled'])
        for field in self.fields.values():
            field.configure(state='disabled')
        events, answers = Queue(), Queue()

        def approve(info):
            events.put(('approve', info))
            return answers.get()

        def job():
            try:
                events.put(('done', action(approve)))
            except Exception as error:
                events.put(('error', str(error)))

        def poll():
            if not events.empty():
                kind, value = events.get()
                if kind == 'approve':
                    accepted = False
                    try:
                        accepted = _confirm(self, value)
                    finally:
                        answers.put(accepted)
                else:
                    self.running = False
                    for button in self.buttons:
                        button.state(['!disabled'])
                    for field in self.fields.values():
                        field.configure(state='normal')
                    if kind == 'error':
                        self.status.set('操作未完成，当前启用的版本未变更。')
                        messagebox.showerror('模组检查失败', value, parent=self)
                    else:
                        self.status.set('检查完成。')
                        self.attempt(lambda: success(value))
                    return
            self.after(40, poll)

        Thread(target=job, daemon=True).start()
        self.after(40, poll)


def _changes(rows, selected, plan, remove):
    direct = set(selected)
    if not direct or not direct.issubset(plan) or not set(plan).issubset(rows):
        raise ValueError('模组列表有变化，请重新检查后选择。')
    sections = [('手动选择' if remove else '添加', selected)]
    if remove:
        sections.append(('连带删除（依赖上述模组）', [mid for mid in plan if mid not in direct]))
    for heading, ids in sections:
        yield heading + f'  ·  {len(ids)} 个', [
            f'{mid}  ·  {rows[mid]["name"]}  ·  {rows[mid]["version"]}' for mid in ids]


def _confirm_changes(parent, rows, selected, plan, remove):
    """Review every ID, including dependents, before changing the active version."""
    sections = list(_changes(rows, selected, plan, remove))
    operation = '删除' if remove else '添加'
    dialog = _Window(parent.app, parent.store, '确认' + operation + ' Mods', parent)
    text = ('以下模组将从当前版本中删除。Mods 目录中的源文件会保留。' if remove else
            '添加时会执行 Python 注册代码。请只添加你信任的模组。')
    ttk.Label(dialog.body, text=text).pack(fill='x', pady=(0, 10))
    panel = ttk.Frame(dialog.body)
    panel.pack(fill='both', expand=True)
    review = tk.Text(panel, height=1, width=1, wrap='char', padx=12, pady=8,
                     background=PANEL, foreground=TEXT, borderwidth=0, spacing3=5)
    scroll = ttk.Scrollbar(panel, command=review.yview)
    scroll.pack(side='right', fill='y')
    review.configure(yscrollcommand=scroll.set)
    review.pack(fill='both', expand=True)
    review.tag_configure('title', foreground='#81CBFF', spacing1=8)
    review.tag_configure('related', foreground='#F6B55B', spacing1=12)
    for index, (title, items) in enumerate(sections):
        review.insert('end', title + '\n', 'related' if index else 'title')
        for item in items:
            review.insert('end', item + '\n')
    review.configure(state='disabled')
    accepted = False

    def confirm():
        nonlocal accepted
        accepted = True
        dialog.close()

    footer = dialog.row(pady=(12, 0))
    dialog.button(footer, f'确认{operation} {len(plan)} 个', confirm, 'right')
    cancel = dialog.button(footer, '取消', dialog.close, 'right')
    dialog.display(660, 420)
    cancel.focus_set()
    parent.wait_window(dialog)
    parent.grab_set()
    return accepted


class _Manager(_Window):
    def __init__(self, app, store, trial, refresh, remove):
        super().__init__(app, store, '删除 Mods' if remove else '添加 Mods')
        self.trial, self.refresh, self.remove = trial, refresh, remove
        self.rows, self.checked = {}, set()
        top = self.row()
        if not remove:
            self.button(top, '模组编辑器', self.edit, 'right')
        self.button(top, '重新检查', self.inspect, 'right')
        self.button(top, '全选', lambda: self.all(True))
        self.button(top, '全不选', lambda: self.all(False))
        self.counter = ttk.Label(top)
        self.counter.pack(side='left', padx=6)
        hint = ('仅显示已安装的模组。删除前可查看所有受影响的模组。' if remove else
                '仅显示未安装的 .eft、.emd 和 .edc 模组。')
        ttk.Label(self.body, style='Muted.TLabel', text=hint + ' 点击一行或按空格切换。'
                  ).pack(fill='x', pady=(8, 4))
        panel = ttk.Frame(self.body)
        panel.pack(fill='both', expand=True)
        self.list = tree = ttk.Treeview(panel, columns=('name', 'version', 'sign'),
                                        show='tree headings', selectmode='browse', height=1)
        for col, title, size in [('#0', '选择', 64), ('name', 'ID  /  模组', 340),
                                 ('version', '版本', 84), ('sign', '来源检查', 150)]:
            tree.heading(col, text=title, anchor='w')
            tree.column(col, width=round(size * app.ui_scale), stretch=col == 'name')
        tree.tag_configure('unsigned', foreground=tree_ink(tree, '#E7C583'))
        scroll = ttk.Scrollbar(panel, command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        tree.pack(side='left', fill='both', expand=True)
        tree.bind('<ButtonRelease-1>', lambda e: self.toggle(tree.identify_row(e.y)))
        tree.bind('<space>', lambda e: self.toggle(tree.focus()))
        tree.bind('<<TreeviewSelect>>', self.details)
        ttk.Label(self.body, textvariable=self.status, width=1, style='Muted.TLabel').pack(
            fill='x', pady=8)
        ttk.Separator(self.body).pack(fill='x')
        warning = ('删除会同时移除依赖所选模组的其他模组。Mods 中的源文件会保留。' if remove else
                   '模组可以读写你的文件，请自行确认来源与安全性。检查和试运行通过后才会启用。')
        ttk.Label(self.body, text=warning).pack(fill='x', pady=(10, 14))
        footer = self.row()
        self.button(footer, '回退上一版', self.rollback)
        self.button(footer, '删除所选…' if remove else '添加所选…', self.apply, 'right')
        self.button(footer, '关闭', self.close, 'right')
        self.display(780, 490)
        self.inspect()

    def inspect(self, message=''):
        self.list.delete(*self.list.get_children())
        self.rows.clear()
        self.all(False)

        def display(rows):
            for info in rows:
                mid, fingerprint = info['id'], info.get('fingerprint')
                self.rows[mid] = info
                name = f'{Path(info["path"]).suffix[1:].upper()}   {mid}  /  {info["name"]}'
                sign_text = '签名  ' + fingerprint[:10] + '…' if fingerprint else '未签名'
                self.list.insert('', 'end', iid=mid, values=(name, info['version'], sign_text),
                                 tags=() if fingerprint else ('unsigned',))
            self.all(not self.remove)
            text = '当前没有已安装的模组。' if self.remove else '没有可添加的模组。'
            if self.rows:
                text = '已安装的模组' if self.remove else f'来源  {self.store.mods}'
            self.status.set(message or text)

        read = self.store.installed if self.remove else self.store.available
        self.run(lambda approve: read(), display)

    def mark(self, mid):
        on = mid in self.checked
        images = getattr(self.app, 'checkbox_images', None)
        if images:
            self.list.item(mid, image=images[int(on)])
        else:
            self.list.item(mid, text='☑' if on else '☐')

    def count(self):
        self.counter.configure(text=f'已选 {len(self.checked)} / {len(self.rows)}')

    def all(self, checked):
        self.checked = set(self.rows) if checked else set()
        for mid in self.rows:
            self.mark(mid)
        self.count()

    def toggle(self, mid):
        if not self.running and mid in self.rows:
            self.checked.symmetric_difference_update((mid,))
            self.mark(mid)
            self.count()
        return 'break'

    def details(self, event):
        info = self.rows.get(self.list.focus())
        if not self.running and info:
            self.status.set(info['path'])

    def edit(self):
        info = self.rows.get(self.list.focus())
        folder = Path(info['path']) if info else None
        child = _Editor(self.app, self.store, self.trial, self, folder)
        self.wait_window(child)
        self.grab_set()
        self.inspect()

    def apply(self):
        ids = [mid for mid in self.rows if mid in self.checked]
        if not ids:
            self.status.set('请先勾选要操作的模组。')
            return

        def review(plan):
            if not _confirm_changes(self, self.rows, ids, plan, self.remove):
                self.status.set('本次操作已取消。')
                return
            if self.remove:
                self.run(lambda approve: self.store.remove(ids, confirmed=plan),
                         lambda _: self.switched(f'已删除 {len(plan)} 个模组，源文件已保留。'))
            else:
                self.run(lambda approve: self.store.add(ids, self.trial, approve),
                         lambda _: self.switched(f'已添加 {len(ids)} 个模组。'))

        if self.remove:
            self.run(lambda approve: self.store.removal_plan(ids), review)
        else:
            review(ids)

    def rollback(self):
        if messagebox.askyesno('回退上一版', '恢复上次操作前的模组列表？源文件会保留。', parent=self):
            self.run(lambda approve: self.store.rollback(), lambda _: self.switched('已回退上一版。'))

    def switched(self, message):
        self.refresh()
        shared = sum(len(ids) > 1 for ids in self.app.mods.catalog.get('providers', {}).values())
        if shared:
            message += f'  {shared} 项功能有多个实现。可在「模组管理」中选择。'
        self.inspect(message)


class _Editor(_Window):
    def __init__(self, app, store, trial, parent=None, folder=None):
        super().__init__(app, store, '模组编辑器', parent)
        self.trial = trial
        self.folder, self.previous = None, {}
        self.source = tk.StringVar(self, str(store.mods))
        top = self.row()
        for suffix in ENTRIES:
            self.button(top, '新建 ' + suffix, lambda kind=suffix: self.new(kind))
        self.button(top, '打开…', self.browse)
        self.button(top, '保存', self.save)
        ttk.Label(top, textvariable=self.source, width=1, style='Muted.TLabel').pack(
            side='left', fill='x', expand=True, padx=8)
        self.button(top, '验证并试运行', self.test, 'right')
        self.tabs = ttk.Notebook(self.body, style='Mod.TNotebook')
        self.tabs.pack(fill='both', expand=True, pady=(12, 4))
        for name in FILES:
            frame = ttk.Frame(self.tabs)
            self.tabs.add(frame, text='  ' + name + '  ')
            code = tk.Text(frame, undo=True, maxundo=500, width=1, height=1,
                           wrap='none', font=('Consolas', 11),
                           borderwidth=0, background=PANEL, foreground=TEXT,
                           insertbackground=TEXT, selectbackground=SELECTED,
                           highlightcolor=BORDER, highlightthickness=1,
                           padx=12, pady=10, spacing1=2, exportselection=False)
            vertical = ttk.Scrollbar(frame, command=code.yview)
            horizontal = ttk.Scrollbar(frame, orient='horizontal', command=code.xview)
            code.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
            vertical.pack(side='right', fill='y')
            horizontal.pack(side='bottom', fill='x')
            code.pack(fill='both', expand=True)
            code.bind('<Tab>', self.indent)
            code.bind('<Return>', self.enter)
            code.bind('<<Modified>>', self.changed)
            code.configure(state='disabled')
            self.fields[name] = code
        self.status.set('新建会生成可运行的示例。也可以打开 Mods 下的 .eft、.emd 或 .edc 文件夹。')
        ttk.Label(self.body, textvariable=self.status, width=1, style='Muted.TLabel').pack(
            fill='x', pady=6)
        ttk.Separator(self.body).pack(fill='x', pady=6)
        ttk.Label(self.body, text='保存只修改模组源文件。发布前请更新哈希并重新签名，切勿把私钥放入模组。'
                  ).pack(fill='x', pady=(0, 8))
        footer = self.row()
        self.button(footer, '更新哈希', self.hashes)
        self.button(footer, '生成密钥…', self.key)
        self.button(footer, '签名…', self.sign)
        self.button(footer, '导出 ZIP…', self.export)
        self.button(footer, '关闭', self.close, 'right')
        self.bind('<KeyPress>', self.save_shortcut)
        self.display(890, 620)
        if folder:
            self.attempt(lambda: self.open(folder))

    def save_shortcut(self, event):
        key = chord(event)
        if (key and key == self.app.shortcut_keys.get('保存') and key not in self.app.blacklist):
            self.attempt(self.save)
            return 'break'

    def indent(self, event):
        code = event.widget
        if code['state'] == 'normal':
            code.insert('insert', ' ' * (4 - int(code.index('insert').split('.')[1]) % 4))
        return 'break'

    def enter(self, event):
        code = event.widget
        if code['state'] == 'normal':
            line = code.get('insert linestart', 'insert')
            indent = re.match(r'[ \t]*', line).group()
            if line.rstrip().endswith(':'):
                indent += '    '
            if code.tag_ranges('sel'):
                code.delete('sel.first', 'sel.last')
            code.insert('insert', '\n' + indent)
            code.see('insert')
        return 'break'

    def changed(self, event=None):
        dirty = any(field.edit_modified() for field in self.fields.values())
        self.title(('• ' if dirty else '') + '模组编辑器' +
                   ('  ·  ' + self.folder.name if self.folder else ''))

    def contents(self):
        return {name: field.get('1.0', 'end-1c') for name, field in self.fields.items()}

    def dirty(self):
        return self.folder and any(value != _decode(self.previous[name])
                                   for name, value in self.contents().items())

    def leave(self):
        if not self.dirty():
            return True
        yes = messagebox.askyesnocancel('未保存的更改', '要保存当前模组的更改吗？', parent=self)
        if yes:
            self.save()
        return yes is not None

    def close(self):
        def finish():
            if self.leave():
                self.destroy()
        self.attempt(finish)

    def new(self, suffix='.eft'):
        if not self.leave():
            return
        identifier = simpledialog.askstring('新建 ' + suffix + ' 模组', '请输入模组 ID，例如 my.notes',
                                             parent=self)
        self.grab_set()
        if identifier is not None:
            self.open(_create(self.store.mods, identifier.strip(), suffix))

    def browse(self):
        if not self.leave():
            return
        self.store.mods.mkdir(parents=True, exist_ok=True)
        folder = filedialog.askdirectory(title='打开模组文件夹', mustexist=True,
                                         initialdir=self.store.mods, parent=self)
        if folder:
            self.open(Path(folder))

    def open(self, folder):
        data = _read(_workspace(self.store.mods, folder))
        text = {name: _decode(raw) for name, raw in data.items()}
        self.folder, self.previous = folder, data
        self.source.set(str(folder))
        entry = _files(folder)[0]
        previous = next(name for name in self.fields if name.endswith('.py'))
        self.fields[entry] = self.fields.pop(previous)
        self.tabs.tab(0, text='  ' + entry + '  ')
        self.reload(text)
        self.tabs.select(0)
        self.fields[entry].focus_set()
        self.status.set('在 manifest.json 中填写名称、作者和版本。试运行会执行 Python 注册代码。')

    def reload(self, text):
        for name, value in text.items():
            field = self.fields[name]
            field.configure(state='normal')
            field.delete('1.0', 'end')
            field.insert('1.0', value)
            field.mark_set('insert', '1.0')
            field.edit_reset()
            field.edit_modified(False)
        self.changed()

    def save(self):
        if not self.folder:
            raise ValueError('请先新建或打开一个模组。')
        _workspace(self.store.mods, self.folder)
        _save(self.folder, self.previous, self.contents())
        self.previous = _read(self.folder)
        for field in self.fields.values():
            field.edit_modified(False)
        self.changed()
        self.status.set('已保存源文件。若修改了代码或资源，请更新哈希。')

    def saved(self):
        if self.dirty() and not messagebox.askyesno('未保存的更改', '保存更改后继续？', parent=self):
            return False
        self.save()
        return True

    def hashes(self):
        if not self.saved():
            return
        update_hashes(self.folder)
        self.previous = _read(self.folder)
        self.reload({'manifest.json': _decode(self.previous['manifest.json'])})
        self.status.set('已更新 SHA-256 清单。已有签名可能已失效，请重新签名。')

    def key(self):
        chosen = filedialog.asksaveasfilename(title='新建私钥 · 请妥善保管，不要分享', parent=self,
            defaultextension='.pem', initialdir=Path.home(), initialfile='editor-mod-private.pem')
        if chosen:
            fingerprint = generate_key(_external_path(self.store.mods, chosen))
            messagebox.showinfo('密钥已生成', '私钥仅供自己签名，请勿分享。\n'
                '请通过独立渠道向用户公布下方公钥指纹以便核对。\n\n' + fingerprint, parent=self)

    def sign(self):
        if not self.saved():
            return
        chosen = filedialog.askopenfilename(title='选择自己的签名私钥', parent=self,
            initialdir=Path.home(), filetypes=(('密钥文件', '*.pem'), ('所有文件', '*.*')))
        if not chosen:
            return
        key = _external_path(self.store.mods, chosen)
        if messagebox.askyesno('签署模组', '仅签署自己审查过的完整模组。\n'
                '确认已更新文件哈希，并为当前模组目录中的全部文件签名？',
                default=messagebox.NO, parent=self):
            fingerprint = sign(self.folder, key)
            self.status.set('已签名。公钥指纹  ' + fingerprint)

    def test(self):
        if self.saved() and messagebox.askyesno('试运行注册代码', '验证并运行当前模组的 Python 注册代码？\n'
                '此次不会启用模组。代码具有你的文件访问权限，请自行确认安全性。',
                icon='warning', default=messagebox.NO, parent=self):
            self.run(lambda approve: self.store.test(self.folder, self.trial, approve),
                     self.test_result)

    def test_result(self, result):
        all_items = result.get('registry', result)
        self.status.set(f'试运行通过，含依赖共注册 {len(all_items.get("tasks", []))} 个操作、'
                        f'{len(all_items.get("hooks", []))} 个钩子、{len(all_items.get("extensions", []))} 个扩展。')

    def export(self):
        if not self.saved():
            return
        info = verify(self.folder)
        chosen = filedialog.asksaveasfilename(title='导出模组（请指定新文件）', parent=self,
            defaultextension='.zip', filetypes=(('ZIP 文件', '*.zip'),), initialdir=Path.home(),
            initialfile=f'{info["id"]}-{info["version"]}.zip')
        if chosen:
            package(self.folder, _external_path(self.store.mods, chosen))
            self.status.set('已导出  ' + chosen)


def show_mods(app, store, trial, refresh, *, remove=False):
    if not app.busy:
        return _Manager(app, store, trial, refresh, remove)


def show_mod_editor(app, store, trial):
    if not app.busy:
        return _Editor(app, store, trial)
