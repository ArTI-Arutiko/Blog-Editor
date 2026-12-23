"""Keyboard-driven attachment picker owned by the Editor window."""
import tkinter as tk
from tkinter import font, ttk
from editor_theme import BG, DISABLED, TEXT, tree_ink


class AttachmentPicker(tk.Toplevel):
    def __init__(self, editor):
        super().__init__(editor)
        self.withdraw()
        self.transient(editor)
        self.title('选择下载附件')
        self.editor = editor
        self.prompt = None
        body = ttk.Frame(self, padding=12)
        body.pack(fill='both', expand=True)
        self.heading = ttk.Label(body)
        self.heading.pack(anchor='w')
        pane = ttk.Frame(body)
        pane.pack(fill='both', expand=True)
        self.files = ttk.Treeview(pane, show='tree', selectmode='browse', height=10)
        self.files.column('#0', width=440)
        bar = ttk.Scrollbar(pane, command=self.files.yview)
        self.files.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        self.files.pack(fill='both', expand=True)
        self.strike = font.nametofont('TkDefaultFont').copy()
        self.strike.configure(overstrike=True)
        self.files.tag_configure('used', font=self.strike, foreground=tree_ink(self.files, DISABLED))
        self.files.bind('<<TreeviewSelect>>', self.selected)
        self.files.bind('<Double-1>', lambda e: 'break')
        for key, step in [('Up', -1), ('Left', -1), ('Down', 1), ('Right', 1)]:
            self.files.bind('<' + key + '>', lambda e, delta=step:
                            None if e.state & 0x2000d else self.move(delta))
        self.files.bind('<Return>', self.confirm)
        ttk.Label(body, text='题目队列').pack(anchor='w', pady=(8, 2))
        queue_frame = ttk.Frame(body)
        queue_frame.pack(fill='both', expand=True)
        self.queue = tk.Text(queue_frame, width=56, height=6, wrap='word', bg=BG,
                             fg=TEXT, font='TkDefaultFont', state='disabled')
        bar = ttk.Scrollbar(queue_frame, command=self.queue.yview)
        self.queue.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        self.queue.pack(fill='both', expand=True)
        self.queue.bind('<MouseWheel>', self.scroll_queue)
        self.queue.bind('<Return>', self.confirm)
        footer = ttk.Frame(body)
        footer.pack(fill='x', pady=(8, 0))
        ttk.Button(footer, text='回溯', command=editor.undo_attachment).pack(side='left')
        self.skip = ttk.Button(footer, text='跳过本题', command=lambda: editor.send('/'))
        self.skip.pack(side='left')
        self.ok = ttk.Button(footer, command=self.confirm)
        self.ok.pack(side='right')
        self.protocol('WM_DELETE_WINDOW', editor.stop)

    def scroll_queue(self, event):
        pixels = round(-event.delta / 120 * self.strike.metrics('linespace'))
        self.queue.yview_scroll(pixels, 'pixels')
        return 'break'

    def refresh(self, prompt):
        self.prompt = prompt
        self.files.delete(*self.files.get_children())
        self.finished = len(prompt.choices) == len(prompt.titles)
        self.heading.configure(text='附件已选完，请确认写入' if self.finished else prompt.titles[len(prompt.choices)])
        used = set(prompt.choices)
        self.available = []
        for path in prompt.files:
            self.files.insert('', 'end', iid=path.name, text=path.name, tags=('used',) if path in used else ())
            if path not in used and not self.finished:
                self.available.append(path.name)
        if self.available:
            self.highlight(prompt.candidate.name if prompt.candidate else self.available[0])
        self.ok.configure(text='确认写入' if self.finished else '确认选择',
                          state='normal' if self.finished or self.available else 'disabled')
        self.skip.configure(state='disabled' if self.finished else 'normal')
        self.queue.configure(state='normal')
        self.queue.delete('1.0', 'end')
        for i, title in enumerate(prompt.titles):
            if i < len(prompt.choices):
                path = prompt.choices[i]
                value = path.name if path else '已跳过'
            elif i == len(prompt.choices):
                value = '当前选择'
            else:
                value = '待选'
            self.queue.insert('end', f'{i+1}. {title}  ·  {value}\n')
        self.queue.configure(state='disabled')
        self.queue.see(f'{min(len(prompt.choices)+1, len(prompt.titles))}.0')
        self.files.focus_set()

    def highlight(self, item):
        self.files.focus(item)
        self.files.selection_set(item)
        self.files.see(item)

    def move(self, step):
        if self.available:
            item = self.files.focus()
            index = self.available.index(item) + step if item in self.available else 0
            self.highlight(self.available[max(0, min(index, len(self.available)-1))])
        return 'break'

    def selected(self, event):
        selection = self.files.selection()
        if selection and selection[0] not in self.available:
            self.files.selection_remove(*selection)
        elif selection and not self.finished:
            line = len(self.prompt.choices) + 1
            self.queue.configure(state='normal')
            self.queue.delete(f'{line}.0', f'{line}.end')
            self.queue.insert(f'{line}.0', f'▶ {line}. {self.prompt.titles[line-1]}  ·  {selection[0]}')
            self.queue.configure(state='disabled')

    def confirm(self, event=None):
        if self.editor.attachment_prompt is self.prompt:
            selected = self.files.selection()
            if self.finished:
                self.editor.send('')
            elif selected and selected[0] in self.available:
                self.editor.send(selected[0])
        return 'break'
