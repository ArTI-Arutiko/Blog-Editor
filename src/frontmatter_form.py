"""Review article metadata before opening a document."""
import datetime as dt
from pathlib import Path
import re
import tkinter as tk
from tkinter import ttk, messagebox
from urllib.parse import unquote

import yaml
from editor_theme import BG
from engine.core import Context, read, split_document, split_markdown
from engine.formatting import CTF_TITLE, DF_TITLE, TYPES, document, preserve_asset_links


def validate(key, value, collection, status, missing):
    if key in ('pubDate', 'startDate'):
        if missing and key == 'pubDate' and status != 'published' and collection != 'Exp':
            return ''
        return '' if isinstance(value, dt.date) else '请输入有效日期 YYYY-MM-DD'
    if key == 'tags':
        return '' if isinstance(value, list) and all(isinstance(x, str) for x in value) else '用逗号分隔，无标签填 []'
    if not isinstance(value, str) or not value.strip():
        return '必填'
    if key == 'title':
        if collection == 'CTF' and not CTF_TITLE.fullmatch(value):
            return '例如 Crypto 或 Crypto - Week1'
        if collection == 'DF' and not DF_TITLE.fullmatch(value):
            return '例如 2025 - Individual'
    if key == 'type' and value not in TYPES:
        return '请选择题型'
    if key == 'status' and value not in ('draft', 'published'):
        return '请选择 draft 或 published'
    if key in ('imageDir', 'downloadDir'):
        prefix = '/Picture/' if key == 'imageDir' else '/Download/'
        path = unquote(value.strip())
        if not value.strip().startswith(prefix) or not path[len(prefix):].strip('/') or '..' in path.split('/') or any(c in path for c in '\\?#'):
            return '请填写 ' + prefix + ' 下的目录'
    return ''


COLLECTION_FIELDS = {'CTF': ('type', 'imageDir', 'downloadDir'), 'DF': ('imageDir',),
                     'Exp': ('startDate',), 'Knw': ('subject',)}


def article_collection(root, path):
    """Only known collections in the original layout require the blog form."""
    parts = path.relative_to(root).parts
    if root.parts[-2:] == ('src', 'content') and len(parts) > 1 and parts[0] in COLLECTION_FIELDS:
        return parts[0]
    return None


def metadata_mode(editor):
    """Settings-less legacy callers still use the original collection rules."""
    settings = getattr(editor, 'settings', None)
    if settings is None:
        return 'blog'
    return settings.data.get('frontmatter_mode', 'auto')


def split_source(text, mode):
    if mode == 'off':
        return {}, '', text
    data, front, body = split_markdown(text)
    # Empty YAML mappings and empty headers are valid. Keep falsy scalar prose
    # (e.g. a lone 0 between two Markdown rules) visible in auto mode.
    if front and not data and mode != 'blog':
        raw = '\n'.join(front.splitlines()[1:-1])
        if raw.strip() and not isinstance(yaml.safe_load(raw), dict):
            return {}, '', text
    return data, front, body


def mod_fields(editor, path, data, action):
    from writing_extensions import frontmatter
    result = frontmatter(editor, path, data, action)
    if not isinstance(result, dict):
        raise ValueError('文章信息模组需要返回一个字段字典。')
    return result


def update_fields(original, data, *, text=None):
    """Preserve exact original YAML, comments, BOM and EOL unless fields changed."""
    old, front, body = split_source(original, "auto")
    if text is None and data == old:
        return original
    if text is None:
        text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=100000) if data else ''
    line = '\r\n' if '\r\n' in original else '\n'
    prefix = ('---\n' + text.rstrip('\n') + '\n---\n').replace('\n', line) if text.strip() else ''
    bom = '\ufeff' if original.startswith('\ufeff') else ''
    return bom + prefix + (body if front else body.removeprefix('\ufeff'))


def _plain_metadata(editor, picker, path, opened, original, *, initial=None, new=False):
    """Optional YAML editing or confirmation of metadata suggested by an extension."""
    old, front, _ = split_source(original, metadata_mode(editor))
    window = tk.Toplevel(picker)
    window.withdraw()
    window.transient(picker)
    window.title('文章信息 · ' + path.name)
    frame = ttk.Frame(window, padding=14)
    frame.pack(fill='both', expand=True)
    ttk.Label(frame, text='自定义 YAML 字段，无需填写前后分隔线。留空可移除文章信息。').pack(anchor='w')
    source = tk.Text(frame, width=62, height=14, undo=True, background=BG,
                     foreground='white', insertbackground='white')
    source.pack(fill='both', expand=True, pady=10)
    fields = '\n'.join(front.splitlines()[1:-1])
    value = fields
    if initial is not None and initial != old:
        value = yaml.safe_dump(initial, allow_unicode=True, sort_keys=False) if initial else ''
    source.insert('1.0', value)
    source.edit_reset()

    def save():
        value = source.get('1.0', 'end-1c')
        try:
            data = yaml.safe_load(value) if value.strip() else {}
            if not isinstance(data, dict):
                raise ValueError('请使用 YAML 字段列表。')
            checked = mod_fields(editor, path, data, 'save') if metadata_mode(editor) == 'mod' else data
            if checked != data:
                updated = update_fields(original, checked)
            elif value == fields:
                updated = original
            else:
                updated = update_fields(original, checked, text=value)
            if path.resolve() != path or (not new and read(path) != original):
                raise ValueError('文件已在外部修改，请重新打开。')
            if new:
                with path.open('x', encoding='utf8', newline='') as file:
                    file.write(updated)
            elif updated != original:
                Context(Path(editor.project.get()), lambda _: None, None,
                        articles=path.parent, use_prepare=False).write(path, updated)
        except (ValueError, OSError, yaml.YAMLError) as error:
            messagebox.showerror('保存失败', str(error), parent=window)
            return
        window.destroy()
        opened(path)

    def cancel(*_):
        window.destroy()
        if picker is not editor:
            picker.grab_set()

    ttk.Button(frame, text='保存文章信息' if initial is None else '确认并打开', command=save).pack(side='right')
    ttk.Button(frame, text='取消', command=cancel).pack(side='right', padx=8)
    window.protocol('WM_DELETE_WINDOW', cancel)
    window.bind('<Escape>', cancel)
    editor.center_dialog(window)
    window.grab_set()
    source.focus_set()
    return window


def review(editor, picker, root, path, opened=None, new=False, opening=False, *,
           initial=None, on_save=None, editing=False):
    """Validate fields in one place for opening, editing, first save and Save As."""
    mode = metadata_mode(editor)
    if mode != 'blog' or article_collection(root, path) is None:
        if on_save is not None:
            data = mod_fields(editor, path, initial or {}, 'save') if mode == 'mod' else initial or {}
            on_save(data)
            return
        if editing and mode == 'off':
            messagebox.showinfo('文章信息', '已关闭 Frontmatter，请直接在正文中编辑。', parent=picker)
            return
        if editing or mode == 'mod':
            try:
                original = '' if new else read(path)
                data = split_source(original, mode)[0]
                defaults = mod_fields(editor, path, data, 'open') if mode == 'mod' and not editing else None
                if editing or defaults != data:
                    return _plain_metadata(editor, picker, path, opened, original, initial=defaults, new=new)
            except (OSError, ValueError, yaml.YAMLError) as exc:
                messagebox.showerror('无法读取文章信息', str(exc), parent=picker)
                return
        if new:
            path.touch(exist_ok=False)
        opened(path)
        return
    if on_save is not None:
        return _form(editor, picker, root, path, initial, on_save, '保存文章')
    original = '' if new else read(path)
    try:
        old, front, body = split_document(original)
        empty = re.match(r'\A\ufeff?---\r?\n---(?:\r?\n|$)', original)
        if empty:
            old, front, body = {}, empty[0], original[empty.end():]
        if not front and original.lstrip('\ufeff').splitlines()[:1] == ['---']:
            raise ValueError('请检查 frontmatter 结束标记')
        if front:
            parsed = yaml.safe_load(front.lstrip('\ufeff').split('\n', 1)[1].rsplit('---', 1)[0])
            if parsed is not None and not isinstance(parsed, dict):
                raise ValueError('frontmatter 必须是字段列表')
    except (ValueError, yaml.YAMLError) as error:
        messagebox.showerror('无法读取 frontmatter', str(error), parent=picker)
        return
    def commit(data):
        if path.resolve() != path or (not new and read(path) != original):
            raise ValueError('文件已在外部修改，请重新打开')
        if new or data != old:
            updated = body
            for key in ('imageDir', 'downloadDir'):
                updated = preserve_asset_links(updated, key, old.get(key), data.get(key))
            text = document(data, updated, original)
            if new:
                with path.open('x', encoding='utf8', newline='') as output:
                    output.write(text)
            else:
                Context(Path(editor.project.get()), lambda _: None, None, articles=root).write(path, text)

    label = '保存文章信息' if picker is editor and not opening else '确认并打开'
    return _form(editor, picker, root, path, old, commit, label, opened)


def _form(editor, picker, root, path, old, commit, label, opened=None):
    collection = path.relative_to(root).parts[0]
    fields = ['title', 'status', 'pubDate', 'tags', *COLLECTION_FIELDS.get(collection, ())]
    window = tk.Toplevel(picker)
    window.withdraw()
    window.transient(picker)
    window.title('检查文章信息 · ' + (path.relative_to(root).as_posix() if not opened else path.name))
    frame = ttk.Frame(window, padding=14)
    frame.pack(fill='both', expand=True)
    ttk.Label(frame, text='输入框留空沿用原值。标签用逗号分隔，无标签填 []。').pack(anchor='w')
    footer = ttk.Frame(frame)
    footer.pack(side='bottom', fill='x', pady=(10, 0))
    width = min(round(640 * editor.ui_scale), window.winfo_screenwidth()-100)
    canvas = tk.Canvas(frame, width=width, height=int(window.winfo_screenheight()*0.65),
                       bg=BG, highlightthickness=0)
    bar = ttk.Scrollbar(frame, command=canvas.yview)
    bar.pack(side='right', fill='y')
    canvas.configure(yscrollcommand=bar.set)
    canvas.pack(fill='both', expand=True)
    cards = ttk.Frame(canvas)
    item = canvas.create_window(0, 0, window=cards, anchor='nw')
    canvas.bind('<Configure>', lambda e: canvas.itemconfigure(item, width=e.width))
    cards.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
    window.bind('<MouseWheel>', lambda e: canvas.yview_scroll(-1 if e.delta > 0 else 1, 'units'))
    inputs, results = {}, {}
    for key in fields:
        card = ttk.Frame(cards, padding=9, relief='solid', borderwidth=1)
        card.pack(fill='x', pady=4)
        current = str(old[key]) if key in old else '未填写'
        ttk.Label(card, text=f'{key}   {current}', wraplength=width-30).pack(anchor='w')
        results[key] = ttk.Label(card)
        results[key].pack(anchor='w')
        inputs[key] = tk.StringVar(window)
        options = {'status': ('draft', 'published'), 'type': TYPES}.get(key)
        entry = (ttk.Combobox(card, values=options, textvariable=inputs[key]) if options
                 else ttk.Entry(card, textvariable=inputs[key]))
        entry.pack(fill='x', pady=(4, 0))
        def reveal(event, row=card):
            top = canvas.canvasy(0)
            if row.winfo_y() < top or row.winfo_y()+row.winfo_height() > top+canvas.winfo_height():
                canvas.yview_moveto(row.winfo_y()/cards.winfo_height())
        entry.bind('<FocusIn>', reveal)

    def check(*_):
        data = old.copy()
        valid = True
        for key, var in inputs.items():
            raw = var.get()
            if raw:
                value = raw.strip()
                if key == 'tags':
                    parts = [part.strip() for part in re.split('[,，]', value) if part.strip()]
                    value = [] if value == '[]' else parts or None
                elif key.endswith('Date') and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
                    try:
                        value = dt.date.fromisoformat(value)
                    except ValueError:
                        pass
                data[key] = value
            error = validate(key, data.get(key), collection, data.get('status'), key not in data)
            valid = valid and not error
            state = '修改后' if raw else '当前'
            results[key].configure(text=state + (' · ' + error if error else ' · 合格' if key in data else ' · 可选'),
                                   style='Error.TLabel' if error else 'Valid.TLabel')
        confirm.configure(state='normal' if valid else 'disabled')
        return data if valid else None

    def cancel(*_):
        window.destroy()
        if picker is not editor:
            picker.grab_set()

    def save():
        data = check()
        if data is None:
            return
        try:
            commit(data)
        except (ValueError, OSError, yaml.YAMLError) as error:
            messagebox.showerror('保存失败', str(error), parent=window)
            return
        window.destroy()
        if opened:
            opened(path)

    ttk.Button(footer, text='取消' if picker is editor else '返回选文件', command=cancel).pack(side='left')
    confirm = ttk.Button(footer, text=label, command=save)
    confirm.pack(side='right')
    for var in inputs.values():
        var.trace_add('write', check)
    def submit(event):
        if isinstance(event.widget, (ttk.Entry, ttk.Combobox)):
            return
        confirm.invoke()
        return 'break'

    def clear_focus(event):
        if isinstance(event.widget, (ttk.Frame, ttk.Label, tk.Canvas)):
            window.focus_set()

    window.bind('<Button-1>', clear_focus)
    window.bind('<Return>', submit)
    window.bind('<KP_Enter>', submit)
    window.protocol('WM_DELETE_WINDOW', cancel)
    window.bind('<Escape>', cancel)
    check()
    editor.center_dialog(window)
    window.grab_set()
    window.focus_set()
    return window
