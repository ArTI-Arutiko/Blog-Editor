"""Edit the shortcuts reserved for other applications."""
import tkinter as tk
from tkinter import ttk

import shortcuts


def show_blacklist(editor):
    dialog = tk.Toplevel(editor)
    dialog.withdraw()
    dialog.transient(editor)
    dialog.title('快捷键黑名单')
    dialog.recording_shortcut = False
    values = list(editor.blacklist)
    bindings = {key: name for name, key in editor.shortcut_keys.items() if key}

    body = ttk.Frame(dialog, padding=18)
    body.pack(fill='both', expand=True)
    ttk.Label(body, text='应用会放行名单中的快捷键，也不允许将它们分配给编辑功能。').pack(anchor='w')
    pane = ttk.Frame(body)
    pane.pack(fill='both', expand=True, pady=(12, 8))
    tree = ttk.Treeview(pane, columns=('binding',), selectmode='browse', height=7)
    tree.heading('#0', text='快捷键', anchor='w')
    tree.heading('binding', text='保存时解除的绑定', anchor='w')
    tree.column('#0', width=round(230 * editor.ui_scale))
    tree.column('binding', width=round(200 * editor.ui_scale))
    scroll = ttk.Scrollbar(pane, orient='vertical', command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side='right', fill='y')
    tree.pack(fill='both', expand=True)
    status = ttk.Label(body)
    status.pack(anchor='w', pady=(0, 10))
    footer = ttk.Frame(body)
    footer.pack(fill='x')

    def selection_changed(event=None):
        enabled = tree.selection() and not dialog.recording_shortcut
        remove_button.configure(state='normal' if enabled else 'disabled')

    def refresh(selected=None):
        dialog.recording_shortcut = False
        add_button.configure(text='添加')
        save_button.state(['!disabled'])
        tree.delete(*tree.get_children())
        for key in values:
            tree.insert('', 'end', iid=key, text=key, values=(bindings.get(key, '—'),))
        if selected:
            tree.selection_set(selected)
            tree.focus(selected)
            tree.see(selected)
        selection_changed()
        count = sum(key in bindings for key in values)
        if count:
            status.configure(text=f'保存后将解除上表中的 {count} 项绑定。', style='TLabel')
        else:
            status.configure(text='点击“添加”，再按下要放行的快捷键。', style='Muted.TLabel')

    def record():
        if dialog.recording_shortcut:
            refresh()
            return
        dialog.recording_shortcut = True
        add_button.configure(text='取消录入')
        save_button.state(['disabled'])
        selection_changed()
        status.configure(text='请按下快捷键，按 Esc 取消录入。', style='TLabel')
        dialog.focus_set()

    def capture(event):
        if event.keysym == 'Escape':
            if dialog.recording_shortcut:
                refresh()
            else:
                dialog.destroy()
            return 'break'
        if not dialog.recording_shortcut or event.keysym in (
                'Control_L', 'Control_R', 'Shift_L', 'Shift_R', 'Alt_L', 'Alt_R'):
            return
        key = shortcuts.chord(event)
        if key in values:
            tree.selection_set(key)
            tree.see(key)
            status.configure(text='该快捷键已在名单中，请按其他组合或按 Esc 取消。')
        elif not shortcuts.valid_blacklist(key):
            status.configure(text='无法识别这个组合，请重试或按 Esc 取消。')
        else:
            values.append(key)
            refresh(key)
        # The current blacklist remains effective until the draft is saved.
        if key not in editor.blacklist:
            return 'break'

    def remove():
        selected = tree.selection()
        if selected and not dialog.recording_shortcut:
            index = values.index(selected[0])
            values.pop(index)
            refresh(values[min(index, len(values)-1)] if values else None)

    def reset():
        values[:] = shortcuts.DEFAULT_BLACKLIST
        refresh()

    def save():
        if not dialog.recording_shortcut and editor.save_blacklist(tuple(values), dialog):
            dialog.destroy()

    add_button = ttk.Button(footer, text='添加', command=record)
    add_button.pack(side='left')
    remove_button = ttk.Button(footer, text='删除', command=remove)
    remove_button.pack(side='left', padx=6)
    ttk.Button(footer, text='恢复默认', command=reset).pack(side='left')
    save_button = ttk.Button(footer, text='保存', command=save)
    save_button.pack(side='right')
    ttk.Button(footer, text='取消', command=dialog.destroy).pack(side='right', padx=6)
    tree.bind('<<TreeviewSelect>>', selection_changed)
    dialog.bind('<KeyPress>', capture)
    refresh()
    editor.center_dialog(dialog)
    dialog.grab_set()
    dialog.focus_set()
