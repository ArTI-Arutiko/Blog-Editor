import re
import tkinter as tk
from tkinter import ttk, messagebox

OPEN_EDITOR = '打开文档编辑器'
OPEN_MOD_EDITOR = '打开模组编辑器'
DEFAULTS = {'正文': 'Ctrl+Alt+0', **{f'标题 {i}': f'Ctrl+Alt+{i}' for i in range(1, 7)},
            '独立公式': 'Ctrl+Alt+F', '行内公式': 'Ctrl+F', '代码块': 'Ctrl+Alt+D',
            '新段落': 'Enter', '换行': 'Shift+Enter', '保存': 'Ctrl+S',
            '撤销': 'Ctrl+Z', '重做': 'Ctrl+Y', OPEN_EDITOR: 'Ctrl+E',
            '快速打开': 'Ctrl+P', '查找与替换': 'Ctrl+H', '专注模式': 'F11',
            '新建文章': 'Ctrl+N', '另存为': 'Ctrl+Shift+S',
            OPEN_MOD_EDITOR: 'Ctrl+M'}
DEFAULT_BLACKLIST = ('Ctrl+Alt+P', 'Ctrl+Alt+Left', 'Ctrl+Alt+Right', 'Ctrl+Alt+L')
MODIFIERS = ('Ctrl', 'Alt', 'Shift')
RESERVED = ('Ctrl+C', 'Ctrl+V', 'Ctrl+X', 'Ctrl+A', 'Alt+F4')


def canonical(value):
    """Accept different modifier orders in a hand-edited settings file."""
    if not isinstance(value, str):
        return ''
    parts = [part.strip().title() for part in value.split('+')]
    modifiers, key = parts[:-1], parts[-1]
    ordered = [name for name in MODIFIERS if name in modifiers]
    if len(ordered) != len(modifiers):
        return ''
    return '+'.join(ordered + [key])


def chord(event):
    key = event.keysym.title()
    if key in ('Return', 'Kp_Enter'):
        key = 'Enter'
    elif 48 <= event.keycode <= 57 or 65 <= event.keycode <= 90:
        key = chr(event.keycode)
    mods = [name for name, mask in (('Ctrl',4), ('Alt',0x20008), ('Shift',1)) if event.state & mask]
    return '+'.join(mods + [key])


def valid_blacklist(value):
    return isinstance(value, str) and bool(re.fullmatch(
        r'(?:Ctrl\+)?(?:Alt\+)?(?:Shift\+)?(?:Enter|F[1-9]|F1[0-2])|'
        r'(?:Ctrl\+(?:Alt\+)?|Alt\+)(?:Shift\+)?(?:[A-Z0-9]|Left|Right|Up|Down)', value))


def valid(value, blacklist=DEFAULT_BLACKLIST):
    return valid_blacklist(value) and value not in RESERVED and value not in blacklist


def load_blacklist(data):
    values = data.get('shortcut_blacklist')
    if not isinstance(values, list):
        return DEFAULT_BLACKLIST
    names = tuple(dict.fromkeys(filter(valid_blacklist, map(canonical, values))))
    return names if names or not values else DEFAULT_BLACKLIST


def load_keys(data, blacklist):
    saved = data.get('shortcuts')
    if not isinstance(saved, dict):
        saved = {}
    keys = {}
    for name, default in DEFAULTS.items():
        raw = saved.get(name, default)
        value = canonical(raw)
        if raw != '' and not valid(value, ()):
            value = default
        keys[name] = '' if value in blacklist or value in keys.values() else value
    return keys


def opener_label(keys, action=OPEN_EDITOR):
    return '(' + (keys[action] or '未设置').replace('+', ' + ') + ')'


def capture_key(event, blacklist, status, accept):
    if event.keysym in ('Control_L', 'Control_R', 'Shift_L', 'Shift_R', 'Alt_L', 'Alt_R'):
        return 'break'
    value = chord(event)
    if value in blacklist:
        status.configure(text=f'{value} 已列入快捷键黑名单，请换一个组合。')
        return
    elif not valid(value, blacklist):
        status.configure(text='可用 Ctrl 或 Alt 加字母、数字、方向键，或 Enter、F1–F12。')
    else:
        accept(value)
    return 'break'


def configure_opener(editor, action=OPEN_EDITOR):
    dialog = tk.Toplevel(editor)
    dialog.withdraw()
    dialog.transient(editor)
    dialog.title(action + ' · 快捷键')
    dialog.recording_shortcut = True
    frame = ttk.Frame(dialog, padding=16)
    frame.pack(fill='both', expand=True)
    ttk.Label(frame, text='请按下新的快捷键，按 Esc 取消。').pack(anchor='w')
    status = ttk.Label(frame, text='当前快捷键 ' + opener_label(editor.shortcut_keys, action), width=52)
    status.pack(anchor='w', pady=10)

    def apply(value):
        for name, key in editor.shortcut_keys.items():
            if name != action and key == value:
                status.configure(text=f'{value} 已用于「{name}」，请换一个组合。')
                return
        if value in editor.blacklist:
            status.configure(text=f'{value} 已列入快捷键黑名单，请换一个组合。')
            return
        try:
            editor.store_shortcuts({**editor.shortcut_keys, action: value}, editor.blacklist)
        except (OSError, ValueError) as error:
            messagebox.showerror('无法保存', str(error), parent=dialog)
            return
        dialog.destroy()

    def capture(event):
        if event.keysym == 'Escape':
            dialog.destroy()
            return 'break'
        return capture_key(event, editor.blacklist, status, apply)

    ttk.Button(frame, text='恢复默认', command=lambda: apply(DEFAULTS[action])).pack(side='left')
    ttk.Button(frame, text='取消', command=dialog.destroy).pack(side='right')
    dialog.bind('<KeyPress>', capture)
    editor.center_dialog(dialog)
    dialog.grab_set()
    dialog.focus_set()


def refresh_buttons(editor):
    for name, button in (('保存', editor.save_button), ('另存为', editor.save_as_button)):
        button.configure(text=(name + '  ' + editor.shortcut_keys[name]).rstrip())


def setup(editor):
    text = editor.body_editor
    keys = editor.shortcut_keys
    actions = {'正文': lambda e: text.heading(0),
               **{f'标题 {i}': lambda e, n=i: text.heading(n) for i in range(1,7)},
               '独立公式': text.display_math, '行内公式': text.inline_math, '代码块': text.code,
               '新段落': text.enter, '换行': lambda e: text.type_text('\n'),
               '撤销': lambda e: text.edit_undo(),
               '重做': lambda e: text.edit_redo()}

    def dispatch(event, value):
        for name, action in actions.items():
            if value == keys[name]:
                action(event)
                return 'break'
        if any(value == DEFAULTS[name] for name in actions):
            return 'break'

    text.dispatch_shortcut = dispatch
    refresh_buttons(editor)

    def configure():
        dialog = tk.Toplevel(editor)
        dialog.withdraw()
        dialog.transient(editor)
        dialog.title('配置快捷键')
        frame = ttk.Frame(dialog, padding=14)
        frame.pack(fill='both', expand=True)
        ttk.Label(frame, text='点击快捷键，再按新组合键。Esc 取消本次录入。').pack(anchor='w')
        rows = ttk.Frame(frame)
        rows.pack(fill='both', expand=True, pady=8)
        status = ttk.Label(frame)
        status.pack(anchor='w')
        footer = ttk.Frame(frame)
        footer.pack(fill='x', pady=6)
        draft, buttons = keys.copy(), {}
        recording = None

        def refresh():
            nonlocal recording
            recording = None
            dialog.recording_shortcut = False
            seen = {}
            conflict = ''
            for name, value in draft.items():
                buttons[name].configure(text=value or '未设置')
                if not value:
                    continue
                if not valid(value, editor.blacklist):
                    conflict = f'{value} 不可设置'
                if value in seen:
                    conflict = f'{value} 重复分配给 {seen[value]} 和 {name}'
                seen[value] = name
            status.configure(text=conflict)
            save.configure(state='disabled' if conflict else 'normal')

        def record(name):
            nonlocal recording
            refresh()
            recording = name
            dialog.recording_shortcut = True
            buttons[name].configure(text='请按快捷键…')
            save.configure(state='disabled')
            dialog.focus_set()

        def assign(value):
            draft[recording] = value
            refresh()

        def capture(event):
            if recording is None:
                return
            if event.keysym == 'Escape':
                refresh()
                return 'break'
            return capture_key(event, editor.blacklist, status, assign)

        def apply():
            if any(value in editor.blacklist for value in draft.values()):
                return
            try:
                editor.store_shortcuts(draft, editor.blacklist)
            except (OSError, ValueError) as error:
                messagebox.showerror('无法保存', str(error), parent=dialog)
                return
            refresh_buttons(editor)
            dialog.destroy()
            text.focus_set()

        def reset():
            draft.update(load_keys({}, editor.blacklist))
            refresh()

        for i, name in enumerate(draft):
            col, row = divmod(i, (len(draft)+1)//2)
            ttk.Label(rows, text=name).grid(row=row,column=2*col,sticky='w',padx=8)
            buttons[name] = ttk.Button(rows, width=18, command=lambda n=name: record(n))
            buttons[name].grid(row=row,column=2*col+1,pady=3)
        ttk.Button(footer,text='恢复默认',command=reset).pack(side='left')
        save = ttk.Button(footer,text='保存',command=apply)
        save.pack(side='right')
        ttk.Button(footer,text='取消',command=dialog.destroy).pack(side='right',padx=6)
        dialog.bind('<KeyPress>', capture)
        refresh()
        editor.center_dialog(dialog)
        dialog.grab_set()
        dialog.focus_set()

    return configure
