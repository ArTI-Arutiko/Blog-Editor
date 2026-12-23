"""Native Python GUI and processing engine. Only the optional Astro preview uses Node."""
import json
import datetime as dt
import os
from os.path import isreserved
from pathlib import Path
import queue
import sys
import sysconfig
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk
from tkinter import font as tkfont
from PIL import ImageTk
from tkinterdnd2 import TkinterDnD, DND_FILES, COPY, REFUSE_DROP

if __name__ == '__main__' and sys.argv[1:2] == ['--mod-worker']:
    import mod_worker
    mod_worker.main(sys.argv[2])
    raise SystemExit

from mod_panel import ModPanel
from mod_workspace import ModWorkspace
from mod_api import stages, uses_native
from mod_worker import run_mod
from editor_settings import article_root, EditorSettings, display_name, resolve_path, source_for_project, valid_project
from settings_dialog import browse_articles, browse_project, show_settings
from engine.core import read, AttachmentPrompt, BACK, Context, Cancelled, ArticlePrompt, DirectoryPrompt, contained_path
import shortcuts
from shortcut_blacklist import show_blacklist
from editor_theme import (BG, BORDER, CONTROL, MUTED, SELECTED, TEXT,
                          apply_theme, checkbox_images, readable, rounded_surface, tree_ink)
from body_editor import BodyEditor, MODES
from document_history import WritingSession
from document_desk import DocumentDesk, quick_open
import document_save
from resource_panel import ResourcePanel
import writing_tools
import writing_extensions
from format_toolbar import formatting_toolbar
from frontmatter_form import review
from attachment_picker import AttachmentPicker
from engine.publishing import PublishPrompt
from engine.tasks import TASKS, CATEGORIES, PROCESS_OPTIONS, DATA_OPTIONS, process_selection, data_selection, run_task, workflow_steps


class Editor(TkinterDnD.Tk):
    def __init__(self, visible=True, *, settings=None):
        # Render at the screen's native DPI instead of letting Windows stretch a bitmap.
        if sys.platform == 'win32':
            import ctypes
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except (AttributeError, OSError):
                ctypes.windll.user32.SetProcessDPIAware()
        # tkdnd relies on this variable, which can be absent in launcher environments.
        architecture = os.environ.get('PROCESSOR_ARCHITECTURE')
        if sys.platform == 'win32':
            os.environ['PROCESSOR_ARCHITECTURE'] = {
                'win-amd64': 'AMD64', 'win-arm64': 'ARM64', 'win32': 'x86'
            }[sysconfig.get_platform()]
        try:
            super().__init__()
        finally:
            if architecture is None:
                os.environ.pop('PROCESSOR_ARCHITECTURE', None)
            else:
                os.environ['PROCESSOR_ARCHITECTURE'] = architecture
        if not visible:
            self.withdraw()
        self.ui_scale = self.winfo_fpixels('1i') / 96
        # Tk's Windows defaults can fall back to small bitmap Chinese glyphs.
        for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont',
                     'TkCaptionFont', 'TkSmallCaptionFont', 'TkIconFont', 'TkTooltipFont', 'TkFixedFont'):
            tkfont.nametofont(name).configure(family='Microsoft YaHei UI', size=10)
        self.option_add('*Font', 'TkDefaultFont')
        style = ttk.Style(self)
        style.theme_use('clam')
        apply_theme(self, style)
        self.checkbox_images = checkbox_images(self)
        off, on, disabled_off, disabled_on = self.checkbox_images
        style.element_create('Large.Checkbutton.indicator', 'image', off,
                             ('disabled', 'selected', disabled_on), ('disabled', disabled_off), ('selected', on))
        def large_indicator(layout):
            return [('Large.Checkbutton.indicator' if name == 'Checkbutton.indicator' else name,
                     dict(options, **({'children': large_indicator(options['children'])} if 'children' in options else {})))
                    for name, options in layout]
        style.layout('TCheckbutton', large_indicator(style.layout('TCheckbutton')))
        style.configure('Treeview', rowheight=round(25 * self.ui_scale), indent=round(24 * self.ui_scale))
        self.settings = settings or (EditorSettings.local() if visible else EditorSettings())
        width, height = self.position_window(self, round(1250*self.ui_scale), round(800*self.ui_scale))
        self.minsize(min(width, round(760*self.ui_scale)), min(height, round(500*self.ui_scale)))
        self.answers = queue.Queue()
        self.waiting_for_input = False
        self.attachment_prompt = None
        self.article_prompt = False
        self.directory_root = None
        self.directory_tree_snapshot = None
        self.busy = False
        self.cancelled = threading.Event()
        self.events = queue.Queue()
        self.category = None
        self.region = None
        self.page = 'categories'
        self.steps = []
        self.active_step = None
        self.selected_step = None
        self.stage_errors = 0
        self.process_options = tuple(PROCESS_OPTIONS)
        self.data_options = tuple(DATA_OPTIONS)
        self.auto_publish_data = False
        self.reverse_publish = False
        self.picker = None
        self.publish_dialog = None
        self.config_buttons = []
        self.task_buttons = {}
        self.blacklist = shortcuts.load_blacklist(self.settings.data)
        self.shortcut_keys = shortcuts.load_keys(self.settings.data, self.blacklist)
        self.open_editor_hint = tk.StringVar(self, value=shortcuts.opener_label(self.shortcut_keys))
        self.open_mod_hint = tk.StringVar(self, value=shortcuts.opener_label(self.shortcut_keys, shortcuts.OPEN_MOD_EDITOR))
        self.foreground_keys = None
        self.settings_error = None
        self.article_dir = tk.StringVar(value=self.settings.article_dir)
        self.last_project = self.settings.project
        self.last_source = self.settings.source
        self.project = tk.StringVar(value=str(self.last_project or ''))
        self.source = tk.StringVar(value=str(self.last_source or ''))
        collection = self.settings.data.get('collection')
        self.collection = tk.StringVar(value=collection if collection in ('CTF','DF') else 'CTF')
        self.task = tk.StringVar()
        self.mods = ModWorkspace(self)
        # Preserve the original blog profile on upgrade without imposing it on new projects.
        if self.last_project and any(t['owner'] == 'arti.blog' for t in self.mods.catalog['tasks']):
            self.settings.data.setdefault('frontmatter_mode', 'blog')
            if (self.last_project / 'src/layouts/WPs/WPSlug.astro').is_file():
                self.settings.data.setdefault('preview_mode', 'astro')
        self.status = tk.StringVar(value='就绪：选择博客目录和操作，再开始。')
        self.backup = tk.BooleanVar(value=self.settings.flag('backup'))
        self.auto_save = tk.BooleanVar(value=self.settings.flag('auto_save'))
        self.desk = None
        self.panes = panes = ttk.Panedwindow(self, orient='horizontal')
        panes.pack(fill='both', expand=True)
        content = ttk.Frame(panes)
        self.sidebar = sidebar = ttk.Frame(panes, padding=(8, 12, 12, 12), width=280)
        panes.add(content, weight=4)
        panes.add(sidebar, weight=1)
        # Set the initial split once; subsequent dragging stays under user control.
        def initial_split(event):
            if event.width > 1:
                panes.sashpos(0, round(event.width * 0.82))
                panes.unbind('<Configure>')
        panes.bind('<Configure>', initial_split)
        # The document desk has its own route and notebook. Mod navigation never
        # touches either the desk or the permanent home toolbar.
        self.route = route = ttk.Frame(content, padding=12)
        ttk.Button(route, text='← 返回', command=self.go_back).pack(side='left')
        ttk.Label(route, text='文档编辑器', font=('Microsoft YaHei UI', 13)).pack(side='left', padx=15)
        self.navigation = ttk.Frame(content, padding=(12, 0, 12, 6))
        self.home = ttk.Frame(content, padding=(12, 10, 12, 8))
        self.home.pack(fill='both', expand=True)
        self.create_home_heading()
        self.mod_panel = ModPanel(self.home, self)
        self.mod_panel.pack(fill='both', expand=True)
        self.back_button = self.mod_panel.back
        self.breadcrumb = self.mod_panel.path
        self.workspace = self.mod_panel.workspace
        self.navigation_buttons = []
        self.tight_workspace = False
        top = ttk.Frame(self.workspace, padding=(12, 5))
        top.pack(fill='x')
        ttk.Label(top, text='项目根目录').grid(row=0, column=0, padx=5)
        self.project_input = ttk.Entry(top, textvariable=self.project)
        self.project_input.grid(row=0, column=1, sticky='ew')
        self.project_button = ttk.Button(top, text='选择目录', command=self.choose_project)
        self.project_button.grid(row=0, column=2, padx=5)
        ttk.Label(top, text='输入父目录').grid(row=1, column=0, padx=5)
        self.source_input = ttk.Entry(top, textvariable=self.source)
        self.source_input.grid(row=1, column=1, sticky='ew', pady=5)
        self.source_button = ttk.Button(top, text='选择输入目录', command=self.choose_source)
        self.source_button.grid(row=1, column=2)
        self.path_controls = (self.settings_button, self.blacklist_button, self.project_button, self.source_button,
                              self.project_input, self.source_input)
        self.source_hint = ttk.Label(top, text='当前操作从输入父目录下的 _Prepare 读取文件。', style='Muted.TLabel')
        self.source_hint.grid(row=2, column=1, sticky='w')
        ttk.Label(top, text='处理规则').grid(row=3, column=0)
        self.collection_selector = ttk.Combobox(top, textvariable=self.collection, values=('CTF', 'DF'), state='readonly', width=10)
        self.collection_selector.grid(row=3, column=1, sticky='w', pady=5)
        self.source_fields = top.grid_slaves(row=1) + top.grid_slaves(row=2)
        self.collection_fields = top.grid_slaves(row=3)
        self.task_cards = ttk.Frame(top)
        self.task_cards.grid(row=4, column=0, columnspan=3, sticky='ew', pady=6)
        ttk.Checkbutton(top, text='写入前备份被修改文件（含图片）', variable=self.backup).grid(row=5, column=1, sticky='w')
        top.columnconfigure(1, weight=1)
        output = ttk.Frame(self.workspace)
        workflow = ttk.Frame(output)
        workflow.pack(fill='x')
        flow_hint = ttk.Label(workflow, text='执行流程 · 点击步骤查看独立输出')
        flow_hint.pack(side='left')
        ttk.Button(workflow, text='查看当前步骤', command=self.follow_step).pack(side='right')
        self.step_picker = ttk.Combobox(workflow, state='readonly')
        self.step_picker.bind('<<ComboboxSelected>>', lambda _: self.select_step(self.step_picker.current()))
        self.flow = tk.Canvas(output, height=round(82 * self.ui_scale), background=BG, highlightthickness=0)
        self.flow_cards = {}
        self.flow.pack(fill='x', pady=(5, 0))
        flow_scroll = ttk.Scrollbar(output, orient='horizontal', command=self.flow.xview)
        flow_scroll.pack(fill='x')
        self.flow.configure(xscrollcommand=flow_scroll.set)
        self.log_title = tk.StringVar(value='步骤输出')
        log_label = ttk.Label(output, textvariable=self.log_title)
        log_label.pack(anchor='w', pady=(6, 4))
        self.log = scrolledtext.ScrolledText(output, wrap='word', font=('Microsoft YaHei UI', 10),
            background=BG, foreground=TEXT, insertbackground=TEXT, selectbackground=SELECTED, state='disabled')
        self.log.vbar.destroy()
        self.log.vbar = ttk.Scrollbar(self.log.frame, orient='vertical', command=self.log.yview)
        self.log.vbar.pack(side='right', fill='y')
        self.log.configure(yscrollcommand=self.log.vbar.set)
        self.undo_button = ttk.Button(self.log.frame, text='回溯', command=self.undo_attachment)

        def fit_workflow(event):
            # Keep the log and its undo button accessible when the toolbar wraps.
            full_height = (workflow.winfo_reqheight() + self.flow.winfo_reqheight()
                           + flow_scroll.winfo_reqheight() + log_label.winfo_reqheight() + 15)
            compact = event.height < full_height + self.undo_button.winfo_reqheight() + 12
            if compact == bool(self.step_picker.winfo_manager()):
                return
            if compact:
                for item in (flow_hint, self.flow, flow_scroll, log_label):
                    item.pack_forget()
                self.step_picker.pack(side='left', fill='x', expand=True, padx=(0, 6))
                self.update_step_picker()
            else:
                self.step_picker.pack_forget()
                flow_hint.pack(side='left')
                self.flow.pack(before=self.log.frame, fill='x', pady=(5, 0))
                flow_scroll.pack(before=self.log.frame, fill='x')
                log_label.pack(before=self.log.frame, anchor='w', pady=(6, 4))

        output.bind('<Configure>', fit_workflow)
        self.bind_class('EditorShortcut', '<KeyPress>', self.route_shortcut)
        if sys.platform == 'win32':
            from native_ime_font import focus_input
            self.bind_all('<FocusIn>', focus_input, add='+')
        self.bind_all('<Map>', self.install_shortcut, add='+')
        bottom = ttk.Frame(self.workspace, padding=(12, 5))
        bottom.pack(side='bottom', fill='x')
        input_hint = ttk.Label(bottom, text='回车发送，必填项不能为空。目录提示时可拖入一个文件夹，验证通过后自动提交。')
        input_hint.pack(anchor='w')
        row = ttk.Frame(bottom)
        row.pack(fill='x', pady=5)
        self.input = ttk.Entry(row)
        self.input.pack(side='left', fill='x', expand=True)
        self.input.bind('<Return>', lambda _: self.send())
        for widget, field in ((self.input, 'answer'), (self.log, 'answer'), (self.project_input, 'project'), (self.source_input, 'source')):
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind('<<Drop>>', lambda event, target=field: self.drop_directory(event, target))
        ttk.Button(row, text='选择路径', command=self.choose_input).pack(side='left', padx=4)
        ttk.Button(row, text='发送', command=self.send).pack(side='left')
        self.start_button = ttk.Button(row, text='开始', command=self.toggle_run)
        self.start_button.pack(side='left', padx=4)
        ttk.Label(bottom, textvariable=self.status).pack(anchor='w')
        output.pack(fill='both', expand=True, padx=12)

        def fit_controls(event):
            # Reserve room for the path fields, task cards, input and at least one line of log.
            tight = event.height < 12 * self.undo_button.winfo_reqheight()
            if tight == self.tight_workspace:
                return
            self.tight_workspace = tight
            pad = 0 if tight else 5
            for frame in (top, bottom):
                frame.configure(padding=(12, pad))
            for button in (self.project_button, self.source_button, *row.winfo_children()):
                if isinstance(button, ttk.Button):
                    button.configure(padding=(6, 1 if tight else 6))
            for field in (self.source_input, self.collection_selector):
                field.grid_configure(pady=pad)
            self.mods.show_fields()
            self.task_cards.grid_configure(pady=1 if tight else 6)
            for button in self.task_buttons.values():
                button.pack_configure(ipady=4 if tight else 14)
            row.pack_configure(pady=pad)
            if tight:
                input_hint.pack_forget()
            else:
                input_hint.pack(before=row, anchor='w')

        self.workspace.bind('<Configure>', fit_controls)
        self.directory_pane = sidebar = ttk.Frame(self.sidebar)
        sidebar.pack(fill='both', expand=True)
        ttk.Label(sidebar, text='目录树').pack(anchor='w', pady=(0, 6))
        self.directory_create = ttk.Button(sidebar, text='新建文件夹', command=self.create_tree_directory, state='disabled')
        self.directory_create.pack(side='bottom', fill='x', pady=(5, 0))
        self.directory_tree = ttk.Treeview(sidebar, columns=('path',), displaycolumns=(), show='tree', selectmode='browse')
        self.directory_tree.column('#0', width=260)
        self.directory_tree.drag_source_register(1, DND_FILES)
        self.dragged_article = None
        self.directory_tree.dnd_bind('<<DragInitCmd>>', self.drag_content_file)
        self.directory_tree.dnd_bind('<<DragEndCmd>>', lambda _: setattr(self, 'dragged_article', None))
        scrollbar = ttk.Scrollbar(sidebar, orient='vertical', command=self.directory_tree.yview)
        scrollbar.pack(side='right', fill='y')
        self.directory_tree.configure(yscrollcommand=scrollbar.set)
        self.directory_tree.pack(side='left', fill='both', expand=True)
        self.directory_tree.bind('<<TreeviewOpen>>', self.expand_tree_directory)
        self.directory_tree.bind('<<TreeviewSelect>>', self.update_directory_create)
        self.directory_tree.bind('<ButtonRelease-1>', self.fill_tree_directory)
        self.directory_tree.bind('<Double-1>', self.open_tree_directory)
        self.project.trace_add('write', self.refresh_directory_tree)
        self.task.trace_add('write', self.on_task_change)
        self.collection.trace_add('write', self.preview_workflow)
        self.refresh_directory_tree()
        self.log.pack(side='left', fill='both', expand=True)
        self.resources = ResourcePanel(self)
        self.apply_decoration()
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.show_categories()
        self.after(40, self.poll)
        if visible:
            if sys.platform == 'win32':
                from foreground_keys import ForegroundKeys
                self.foreground_keys = ForegroundKeys(self)
            self.after_idle(self.initialize_project)

    def show_categories(self):
        if self.busy:
            return
        leaving_desk = self.page == 'editor'
        if leaving_desk:
            if not self.finish_documents():
                self.editor_switch.state(['selected'])
                return
            self.navigation.pack_forget()
            self.route.pack_forget()
            for child in self.navigation.winfo_children():
                child.destroy()
            self.restore_home_heading()
            self.home.pack(fill='both', expand=True)
            self.after_idle(self.layout_mode_heading)
        self.body_editor = None
        self.category = self.region = None
        self.page = 'categories'
        self.display_mod_page()
        if leaving_desk:
            self.resources.refresh()
            self.refresh_directory_tree()

    def heading_switch(self, label, action, hint, command, *, selected=False):
        pair = ttk.Frame(self.mode_heading)
        switch = ttk.Checkbutton(pair, text=label, command=command)
        switch.state(['selected' if selected else '!selected', '!alternate'])
        switch.grid(row=0, column=0, sticky='w')
        key = ttk.Button(pair, textvariable=hint, style='Format.TButton', width=0, cursor='hand2',
                         command=lambda: shortcuts.configure_opener(self, action))
        key.grid(row=0, column=1, padx=(3, 0))
        return switch, key

    def create_home_heading(self):
        self.mode_heading = self.home_heading = heading = ttk.Frame(self.home)
        heading.pack(fill='x', pady=(0, 8))
        self.editor_tools = self.home_tools = ttk.Frame(heading)
        self.mods.controls(self.home_tools)
        self.mod_switch = self.mod_key_button = None
        if self.mods.store and not self.mods.safe:
            self.mod_switch, self.mod_key_button = self.heading_switch(
                '模组编辑器', shortcuts.OPEN_MOD_EDITOR, self.open_mod_hint, self.open_mod_editor)
        self.home_switch, self.home_key = self.heading_switch(
            '文档编辑器', shortcuts.OPEN_EDITOR, self.open_editor_hint, self.show_editor)
        self.settings_tools = ttk.Frame(heading)
        self.settings_button = ttk.Button(self.settings_tools, width=0, command=lambda: show_settings(self))
        self.set_app_name(self.settings.app_name)
        self.settings_button.pack(side='left', padx=(0, 8))
        self.blacklist_button = ttk.Button(self.settings_tools, width=0, text='快捷键黑名单',
                                           command=lambda: show_blacklist(self))
        self.blacklist_button.pack(side='left')
        self.home_controls = tuple(w for w in (
            *self.home_tools.winfo_children(), self.mod_switch, self.mod_key_button,
            self.home_switch, self.home_key) if w is not None)
        self.restore_home_heading()
        heading.bind('<Configure>', self.layout_mode_heading)
        self.settings_tools.bind('<Configure>', self.layout_mode_heading)
        self.after_idle(self.layout_mode_heading)

    def restore_home_heading(self):
        self.mode_heading = self.home_heading
        self.editor_tools = self.home_tools
        self.editor_switch, self.editor_key_button = self.home_switch, self.home_key
        self.editor_switch.state(['!selected', '!alternate'])

    def show_document_heading(self):
        self.home.pack_forget()
        self.route.pack(fill='x')
        self.navigation.pack(fill='both', expand=True)
        self.mode_heading = heading = ttk.Frame(self.navigation)
        heading.pack(fill='x', pady=(5, 8))
        self.mode_title = ttk.Label(heading, text='编辑文档', font=('Microsoft YaHei UI', 19))
        self.editor_tools = ttk.Frame(heading)
        self.editor_switch, self.editor_key_button = self.heading_switch(
            '文档编辑器', shortcuts.OPEN_EDITOR, self.open_editor_hint, self.show_categories, selected=True)
        heading.bind('<Configure>', self.layout_mode_heading)
        self.after_idle(self.layout_mode_heading)

    def open_mod_editor(self):
        popup = self.mods.open_editor()
        switch = self.mod_switch if self.page != 'editor' else None
        if switch is not None:
            switch.state(['selected' if popup else '!selected'])
            if popup:
                def closed(event):
                    if event.widget is popup and switch.winfo_exists():
                        switch.state(['!selected'])
                popup.bind('<Destroy>', closed, add='+')

    def layout_mode_heading(self, event=None):
        heading = self.mode_heading
        if not heading.winfo_exists() or heading.winfo_width() <= 1:
            return
        width = heading.winfo_width()
        gap = round(8 * self.ui_scale)

        def fit_pair(switch, key):
            # Measure the actual buttons even before their enclosing frame has resized.
            label, hint = switch.winfo_reqwidth(), key.winfo_reqwidth()
            if label + 3 + hint > width:
                key.grid(row=1, column=0, padx=0)
                return max(label, hint)
            key.grid(row=0, column=1, padx=(3, 0))
            return label + 3 + hint

        tools, doc = self.editor_tools, self.editor_switch.master
        left = tools.winfo_reqwidth()
        right = fit_pair(self.editor_switch, self.editor_key_button)
        if heading is self.home_heading:
            mod = self.mod_switch.master if self.mod_switch else None
            middle = fit_pair(self.mod_switch, self.mod_key_button) if mod else 0
            settings = self.settings_tools
            options = settings.winfo_reqwidth()
            heading.columnconfigure(2, weight=1)
            tools.grid(row=0, column=0, sticky='w')
            if left + middle + right + options + 3 * gap <= width:
                if mod:
                    mod.grid(row=0, column=1, columnspan=1, sticky='w', padx=gap, pady=0)
                doc.grid(row=0, column=2, columnspan=1, sticky='w', pady=0)
                settings.grid(row=0, column=3, columnspan=1, sticky='e', pady=0)
            else:
                # Only the available width and the permanent controls affect this layout.
                separate = left + options + gap > width
                settings.grid(row=int(separate), column=0 if separate else 3,
                              columnspan=4 if separate else 1, sticky='e', pady=(gap if separate else 0, 0))
                row = 1 + int(separate)
                paired = mod and middle + right + gap <= width
                if mod:
                    mod.grid(row=row, column=0, columnspan=2 if paired else 4, sticky='w', padx=0, pady=(gap, 0))
                doc.grid(row=row + int(bool(mod and not paired)), column=2 if paired else 0,
                         columnspan=2 if paired else 4, sticky='e', pady=(gap, 0))
            return

        heading.columnconfigure(1, weight=1)
        split = left + right + gap > width
        tools.grid(row=0, column=0, columnspan=3 if split else 1, sticky='w')
        doc.grid(row=int(split), column=0 if split else 2, columnspan=3 if split else 1,
                 sticky='e', pady=(gap if split else 0, 0))
        title = self.mode_title.winfo_reqwidth() + 2 * gap
        if left + title + right <= width:
            delta = left - right if 2 * max(left, right) + title <= width else 0
            self.mode_title.grid(row=0, column=1, padx=(gap + max(-delta, 0), gap + max(delta, 0)))
        else:
            self.mode_title.grid_remove()

    def show_editor(self, quick=False, *, new=False):
        if self.busy or self.page == 'editor':
            return
        project = self.require_project()
        if not project:
            if self.editor_switch.winfo_exists():
                self.editor_switch.state(['!selected'])
            return
        self.save_settings()
        self.page = 'editor'
        self.refresh_directory_tree()
        self.show_document_heading()
        self.document_path = None
        if new:
            self.new_document()
        else:
            self.pick_document(quick)

    def new_document(self, path=None):
        if self.busy:
            return
        if self.page != 'editor':
            self.show_editor(new=True)
            return
        root = self.article_root
        recovering = path is not None
        if not recovering:
            path = document_save.new_path(root, self.desk.pages if self.desk else (), project=Path(self.project.get()))
        self.edit_body(root, path, untitled=True)
        if recovering:
            self.writing.restore_draft()

    def pick_document(self, quick=False):
        root = self.article_root
        dialog = tk.Toplevel(self)
        dialog.withdraw()
        dialog.title('选择文档')
        dialog.transient(self)
        body = ttk.Frame(dialog, padding=14)
        body.pack(fill='both', expand=True)
        toolbar = ttk.Frame(body)
        toolbar.pack(fill='x', pady=(0, 8))
        folder = root
        up = ttk.Button(toolbar, text='上一级')
        up.pack(side='left')
        show_hidden = tk.BooleanVar(dialog, value=False)
        def refresh_visibility():
            visible = folder
            if not show_hidden.get():
                while any(part.startswith('_') for part in visible.relative_to(root).parts):
                    visible = visible.parent
            attempt(browse, visible)

        ttk.Checkbutton(toolbar, text='显示隐藏', variable=show_hidden,
                        command=refresh_visibility).pack(side='right')
        location = ttk.Label(toolbar)
        location.pack(side='left', padx=8)
        pane = ttk.Frame(body)
        pane.pack(fill='both', expand=True)
        tree = ttk.Treeview(pane, show='tree', selectmode='browse', height=13)
        tree.column('#0', width=round(540 * self.ui_scale))
        bar = ttk.Scrollbar(pane, command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        tree.pack(fill='both', expand=True)
        footer = ttk.Frame(body)
        footer.pack(fill='x', pady=(10, 0))

        def cancel(*_):
            dialog.destroy()
            if self.desk:
                self.body_editor.focus_set()
            else:
                self.show_categories()

        def check(path):
            if path.resolve() != path or not path.is_relative_to(root):
                raise ValueError('请选择文章目录内的普通目录或文件')

            if not show_hidden.get() and any(part.startswith('_') for part in path.relative_to(root).parts):
                raise ValueError('文档和文件夹名称不能以下划线开头')

        def browse(path):
            nonlocal folder
            check(path)
            entries = sorted((item for item in path.iterdir()
                              if item.name.casefold() not in ('.git', 'node_modules', '_editor_backups')
                              and (show_hidden.get() or not item.name.startswith('_')) and not item.is_symlink() and not item.is_junction()
                              and (item.is_dir() or item.is_file() and item.suffix.lower() == '.md')),
                             key=lambda item: (not item.is_dir(), item.name.casefold()))
            folder = path
            location.configure(text=path.relative_to(root.parent).as_posix())
            up.configure(state='disabled' if path == root else 'normal')
            tree.delete(*tree.get_children())
            for item in entries:
                tree.insert('', 'end', iid=item.name, text=('▸  ' if item.is_dir() else '    ') + item.name)
            tree.yview_moveto(0)
            tree.focus_set()

        def move_selection(event):
            if event.state & 0x2000d:  # Leave modified arrows to the shortcut bindings.
                return
            down = event.keysym == 'Down'
            selection = tree.selection()
            step = tree.next if down else tree.prev
            target = step(selection[0]) if selection else ''
            if not target:
                entries = tree.get_children()
                if not entries:
                    return 'break'
                target = entries[0 if down else -1]
            tree.selection_set(target)
            tree.focus(target)
            tree.see(target)
            return 'break'

        def opened(path, *, created=False):
            dialog.destroy()
            if self.desk and path in self.desk.pages:
                self.desk.activate(path)
            else:
                self.edit_body(root, path, created=created)

        def open_path(path):
            check(path)
            if self.desk and path in self.desk.pages:
                opened(path)
            elif path.is_dir():
                browse(path)
            elif path.is_file() and path.suffix.lower() == '.md':
                review(self, dialog, root, path, opened)
            else:
                raise ValueError('文档已不存在，请重新选择')

        def activate(event=None):
            selection = tree.selection()
            if selection and (event is None or event.keysym == 'Return' or tree.identify_row(event.y) == selection[0]):
                attempt(open_path, folder / selection[0])
            return 'break'

        def create(directory):
            kind = '文件夹' if directory else 'Markdown 文件'
            name = simpledialog.askstring('新建' + kind, '在当前目录新建' + kind + '，请输入名称', parent=dialog)
            dialog.grab_set()
            if name is None:
                return
            name = name.strip()
            if not name or name.lower() in ('.', '..', '.md') or Path(name).name != name or isreserved(name):
                raise ValueError('请输入有效的单个名称')
            if name.startswith('_'):
                raise ValueError('新建名称不能以下划线开头')
            if not directory and not name.lower().endswith('.md'):
                name += '.md'
            path = folder / name
            check(path)
            if directory:
                path.mkdir()
            else:
                if path.exists():
                    raise ValueError('同名文件已存在')
                review(self, dialog, root, path, lambda p: opened(p, created=True), new=True)
                return
            open_path(path)

        def attempt(action, value):
            try:
                action(value)
            except (ValueError, OSError) as error:
                messagebox.showerror('无法完成操作', str(error), parent=dialog)

        def search():
            quick_open(self, dialog, root, lambda p: attempt(open_path, p), show_hidden.get())

        ttk.Button(toolbar, text='快速打开', command=search).pack(side='right', padx=5)
        up.configure(command=lambda: attempt(browse, folder.parent))
        ttk.Button(footer, text='新建文件', command=lambda: attempt(create, False)).pack(side='left')
        ttk.Button(footer, text='新建文件夹', command=lambda: attempt(create, True)).pack(side='left', padx=6)
        ttk.Button(footer, text='打开', command=activate).pack(side='right')
        ttk.Button(footer, text='取消', command=cancel).pack(side='right', padx=6)
        def blank():
            dialog.destroy()
            self.new_document()

        def shortcut(event):
            key = shortcuts.chord(event)
            if key and key == self.shortcut_keys.get('新建文章') and key not in self.blacklist:
                blank()
                return 'break'

        ttk.Button(footer, text='新建文章', command=blank).pack(side='left')
        dialog.bind('<KeyPress>', shortcut)
        tree.bind('<Up>', move_selection)
        tree.bind('<Down>', move_selection)
        tree.bind('<Return>', activate)
        tree.bind('<Double-1>', activate)
        def go_up(event):
            up.invoke()
            return 'break'

        dialog.bind('<Escape>', go_up)
        dialog.protocol('WM_DELETE_WINDOW', cancel)
        try:
            browse(root)
        except (ValueError, OSError) as error:
            cancel()
            messagebox.showerror('请检查博客输出目录', str(error), parent=self)
            return
        self.center_dialog(dialog)
        dialog.grab_set()
        tree.focus_set()
        if quick:
            search()

    def open_document_path(self, path, line=None):
        if self.busy or not self.desk:
            return
        root = self.desk.root
        path = Path(path)
        if (not path.is_relative_to(root) or path.resolve() != path or not path.is_file()
                or path.suffix.lower() != '.md'):
            messagebox.showerror('无法打开', '请选择文章目录内的 Markdown 文件。', parent=self)
            return

        def opened(target):
            if target in self.desk.pages:
                self.desk.activate(target)
            else:
                self.edit_body(root, target)
            if line:
                self.body_editor.mark_set('insert', f'{max(1,int(line))}.0')
                self.body_editor.see('insert')

        if path in self.desk.pages:
            opened(path)
        else:
            review(self, self, root, path, opened, opening=True)

    def edit_body(self, root, path, *, untitled=False, created=False):
        if not self.desk:
            self.desk = DocumentDesk(self, root)
            tools = self.editor_tools
            ttk.Button(tools, text='文章信息', command=self.edit_front).pack(side='left')
            ttk.Button(tools, text='配置快捷键', command=lambda: self.configure_keys()).pack(side='left', padx=6)
            self.mode_button = ttk.Button(tools, text=MODES[0], command=lambda:
                self.mode_button.configure(text=self.body_editor.cycle_mode()))
            self.mode_button.pack(side='left')
            self.after_idle(self.layout_mode_heading)
        if path in self.desk.pages:
            self.desk.activate(path)
            return
        page = self.desk.create(path)
        self.document_path = path
        self.document_context = Context(Path(self.project.get()), lambda _: None, None, articles=root, use_prepare=False)
        self.mode_button.configure(text=MODES[0])
        page.toolbar = toolbar = ttk.Frame(page)
        toolbar.pack(fill='x', pady=(4,6))
        self.save_as_button = ttk.Button(toolbar, command=self.save_as)
        self.save_as_button.pack(side='right', padx=(5, 0))
        self.save_button = ttk.Button(toolbar, command=self.save_body)
        self.save_button.pack(side='right')
        self.body_editor = BodyEditor(page, undo=True, wrap='word',
            font=('Microsoft YaHei UI', 11), background=BG, foreground=TEXT,
            insertbackground='white', selectbackground=SELECTED, padx=12, pady=10)
        self.writing = WritingSession(self, toolbar, untitled=untitled)
        self.save_state = self.writing.status
        page.path_label = ttk.Label(toolbar, text=path.stem if untitled else path.relative_to(root).as_posix())
        page.path_label.pack(side='left')
        self.formatting_row = formatting_toolbar(page, self)
        self.configure_keys = shortcuts.setup(self)
        self.load_body(path)
        tools = writing_tools.install(self)
        footer = ttk.Frame(page)
        footer.pack(side='bottom', fill='x')
        ttk.Label(footer, textvariable=tools.stats, style='Muted.TLabel').pack(side='left')
        ttk.Button(footer, text='＋ 插入', width=0, style='Format.TButton',
                   command=tools.insert_menu).pack(side='right')
        self.body_editor.pack(fill='both', expand=True)
        for item in writing_extensions.items(self, 'button'):
            def invoke(feature=item):
                text = self.body_editor
                start, end = text.tag_ranges('sel') or ('insert', 'insert')
                writing_extensions.command(self, feature, start, end)
            ttk.Button(footer, text=item['label'], width=0, command=invoke).pack(side='right', padx=3)
        self.desk.ready()
        writing_extensions.notify(self, 'on_new' if untitled or created else 'on_open')

    def load_body(self, path, *, original=None):
        text = self.body_editor
        if original is None:
            original = document_save.blank_document(path, self) if self.writing.untitled else read(path)
        data, front, body = document_save.split_editor_document(original, self.desk.root, path, self)
        text.image_dir = str(data.get('imageDir') or '').strip()
        normalized = body.replace('\r\n', '\n')
        if normalized != text.get('1.0', 'end-1c'):
            cursor = text.index('insert')
            text.loading = True
            try:
                text.delete('1.0', 'end')
                text.insert('1.0', normalized)
            finally:
                text.loading = False
            text.mark_set('insert', cursor)
            # Before the first layout the viewport is only one pixel high.
            # Asking Tk to reveal the caret then can crop the first heading.
            if text.winfo_ismapped():
                text.see('insert')
            else:
                text.yview('1.0')
            text.edit_reset()
        self.document_original = original
        self.document_front = front
        text.edit_modified(False)
        self.writing.loaded()
        if hasattr(text, 'writing_tools'):
            self.resources.refresh()
        text.render()
        text.focus_set()

    def save_body(self):
        if self.writing.untitled:
            return self.save_as()
        if not writing_extensions.notify(self, 'before_save'):
            return False
        saved = self.writing.save()
        if saved:
            writing_extensions.notify(self, 'after_save')
        if saved and self.desk:
            self.desk.label()
            self.resources.refresh()
        return saved

    def save_as(self):
        return document_save.save_as(self)

    def finish_documents(self):
        if self.desk:
            if not self.desk.finish():
                return False
            self.desk = None
            return True
        return self.leave_document()

    def edit_front(self):
        if self.settings.data.get('frontmatter_mode') == 'off':
            messagebox.showinfo('文章信息', '已关闭 Frontmatter，请直接在正文中编辑。', parent=self)
            return
        if self.writing.untitled:
            self.save_as()
            return
        if self.body_editor.edit_modified() and not messagebox.askokcancel(
                '文章信息', '先将正文写入源文件，再打开文章信息？', parent=self, default=messagebox.CANCEL):
            return
        if self.save_body():
            review(self, self, self.article_root,
                   self.document_path, self.load_body, editing=True)

    def leave_document(self):
        text = getattr(self, 'body_editor', None)
        if text is not None and not writing_extensions.notify(self, 'before_close'):
            if not messagebox.askyesno('关闭前检查未通过',
                    '模组未允许关闭此文章。要仅这一次跳过检查吗？\n未保存的修改仍会单独询问。',
                    parent=self, default=messagebox.NO):
                return False
        if text is None or not text.edit_modified():
            return True
        self.writing.cancel()
        drafts = self.auto_save.get()
        note = '选择“否”只保留本地草稿。' if drafts else '选择“否”将放弃未保存的修改。'
        answer = messagebox.askyesnocancel('正文尚未写入源文件', f'要将修改写入 {self.document_path.name} 吗？\n'+note,
                                           parent=self, default=messagebox.NO if drafts else messagebox.CANCEL)
        if answer is None:
            self.writing.changed()
            return False
        if answer:
            return self.save_body()
        if drafts and not self.writing.save_draft():
            messagebox.showerror('未能保留草稿', '请先复制正文或检查备份目录，当前文档仍保持打开。', parent=self)
            return False
        return True

    def display_mod_page(self):
        self.navigation_buttons = self.mod_panel.display(
            self.mods.menu, self.category, self.region, working=self.page == 'workspace')

    def choose_category(self, category):
        if self.busy or category not in self.mods.menu:
            return
        in_workspace = self.page == 'workspace'
        if in_workspace and category == self.category:
            return
        self.category = category
        self.region = None
        pages = self.mods.menu[category]
        if None in pages:
            self.show_workspace()
        elif in_workspace and len(pages) == 1:
            self.choose_region(next(iter(pages)))
        else:
            self.show_regions()

    def show_regions(self):
        self.page = 'regions'
        self.region = None
        self.display_mod_page()

    def choose_region(self, region):
        if self.busy or self.category not in self.mods.menu:
            return
        if region not in self.mods.menu[self.category]:
            return
        if self.page == 'workspace' and self.region == region:
            return
        self.region = region
        self.show_workspace()

    def show_workspace(self):
        self.page = 'workspace'
        self.display_mod_page()
        tasks = tuple(self.mods.tasks())
        self.show_task_buttons(tasks)
        self.task.set(tasks[0])
        self.status.set('选择处理方式后开始；尚未执行任何文件操作。')

    def go_back(self):
        if self.busy:
            return
        if self.page == 'workspace' and self.region:
            self.show_regions()
        else:
            self.show_categories()

    def show_task_buttons(self, tasks):
        self.config_buttons = []
        for child in self.task_cards.winfo_children():
            child.destroy()
        for column in range(self.task_cards.grid_size()[0]):
            self.task_cards.columnconfigure(column, weight=0, uniform='')
        self.task_buttons = {}
        for column, task in enumerate(tasks):
            self.task_cards.columnconfigure(column, weight=1, uniform='task')
            card = ttk.Frame(self.task_cards)
            card.grid(row=0, column=column, sticky='nsew', padx=4)
            descriptor = self.mods.tasks()[task]
            caption = descriptor['path'].split('/')[-1]
            if descriptor['native'] == 'publish' and self.reverse_publish:
                caption = '取消发布'
            button = ttk.Button(card, text=caption,
                                command=lambda value=task: self.select_task(value))
            button.pack(fill='both', expand=True, ipady=4 if self.tight_workspace else 14)
            self.task_buttons[task] = button
            if descriptor['options'] or descriptor['native'] in ('process', 'data', 'publish'):
                self.config_button = ttk.Button(card, text='配置', width=6, command=lambda value=task: self.configure_process(value))
                self.config_button.place(relx=1, rely=1, anchor='se', x=-4, y=-4)
                self.config_buttons.append(self.config_button)
            if descriptor['native'] == 'publish':
                reverse_button = ttk.Button(card, text='逆', width=3, command=self.toggle_publication)
                reverse_button.place(relx=0, rely=1, anchor='sw', x=4, y=-4)
                self.config_buttons.append(reverse_button)

    def toggle_publication(self):
        if self.busy:
            return
        self.reverse_publish = not self.reverse_publish
        self.task_buttons['发布'].configure(text='取消发布' if self.reverse_publish else '发布')
        self.select_task('发布')

    def select_task(self, task):
        if not self.busy and task in self.mods.tasks():
            self.task.set(task)

    def configure_process(self, task=None):
        if self.busy:
            return
        if task:
            self.select_task(task)
        descriptor = self.mods.current
        operation = descriptor['native']
        if not operation:
            return self.mods.configure(descriptor)
        if operation == 'publish':
            return self.configure_publication()
        is_data = operation == 'data'
        available = DATA_OPTIONS if is_data else PROCESS_OPTIONS
        current = self.data_options if is_data else self.process_options
        dialog = tk.Toplevel(self)
        dialog.withdraw()
        dialog.title(('生成数据' if is_data else '处理文章') + ' · 配置')
        dialog.transient(self)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=20)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='选择需要执行的功能，按下列顺序处理：').pack(anchor='w', pady=(0, 10))
        choices = {}
        for key, label in available.items():
            variable = tk.BooleanVar(value=key in current)
            choices[key] = variable
            check = ttk.Checkbutton(body, text=label, variable=variable)
            check.pack(anchor='w', pady=4)
            if key == 'downloads' and self.collection.get() != 'CTF':
                check.state(['disabled'])
        footer = ttk.Frame(body)
        footer.pack(fill='x', pady=(15, 0))
        def save():
            selected = tuple(key for key, variable in choices.items() if variable.get())
            try:
                data_selection(selected) if is_data else process_selection(selected, self.collection.get())
            except ValueError as error:
                messagebox.showwarning('请选择功能', str(error), parent=dialog)
                return
            if is_data:
                self.data_options = selected
            else:
                self.process_options = selected
            self.preview_workflow()
            dialog.destroy()
        ttk.Button(footer, text='全选', command=lambda: [value.set(True) for value in choices.values()]).pack(side='left')
        ttk.Button(footer, text='取消', command=dialog.destroy).pack(side='right')
        ttk.Button(footer, text='确定', command=save).pack(side='right', padx=6)
        dialog.bind('<Escape>', lambda _: dialog.destroy())
        dialog.update_idletasks()
        width, height = dialog.winfo_reqwidth(), dialog.winfo_reqheight()
        self.position_window(dialog, width, height)
        dialog.deiconify()
        dialog.grab_set()

    def configure_publication(self):
        dialog = tk.Toplevel(self)
        dialog.withdraw()
        dialog.title(('取消发布' if self.reverse_publish else '发布') + ' · 配置')
        dialog.transient(self)
        body = ttk.Frame(dialog, padding=20)
        body.pack(fill='both', expand=True)
        auto = tk.BooleanVar(value=self.auto_publish_data)
        ttk.Checkbutton(body, text=('取消发布后' if self.reverse_publish else '发布后') + '自动生成数据', variable=auto).pack(anchor='w')
        ttk.Label(body, text='沿用旁边“生成数据”的配置，不在这里单独设置。').pack(anchor='w', pady=12)
        def save():
            self.auto_publish_data = auto.get()
            self.preview_workflow()
            dialog.destroy()
        ttk.Button(body, text='确定', command=save).pack(side='left')
        ttk.Button(body, text='取消', command=dialog.destroy).pack(side='right')
        self.center_dialog(dialog)
        dialog.grab_set()

    def position_window(self, window, width, height):
        left, top, right, bottom = 0, 0, self.winfo_screenwidth(), self.winfo_screenheight()
        if sys.platform == 'win32':
            import ctypes
            from ctypes.wintypes import RECT
            work = RECT()
            if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(work), 0):
                left, top, right, bottom = work.left, work.top, work.right, work.bottom
        # Tk geometry uses client dimensions. Reserve space for the OS frame.
        margin = round(12 * self.ui_scale)
        available_w = right - left - 2 * margin
        available_h = bottom - top - round(52 * self.ui_scale)
        width = min(width, available_w - 2 * margin)
        height = min(height, available_h - 2 * margin)
        x = left + (available_w - width) // 2
        y = top + max(margin, (available_h - height) // 2 - margin)
        window.geometry(f'{width}x{height}+{x}+{y}')
        return width, height

    def center_dialog(self, dialog):
        dialog.update_idletasks()
        width, height = dialog.winfo_reqwidth(), dialog.winfo_reqheight()
        self.position_window(dialog, width, height)
        dialog.deiconify()

    def selected_options(self):
        operation = TASKS[self.task.get()]
        if operation == 'publish':
            return {'auto_data': self.auto_publish_data, 'data': tuple(self.data_options), 'reverse': self.reverse_publish}
        return tuple(self.data_options if operation == 'data' else self.process_options)

    def show_publish_dialog(self, prompt):
        dialog = tk.Toplevel(self)
        self.publish_dialog = dialog
        dialog.withdraw()
        dialog.title(prompt.collection + (' · 选择已发布文章取消发布' if prompt.reverse else ' · 选择草稿发布'))
        dialog.transient(self)
        body = ttk.Frame(dialog, padding=16)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text=('勾选需要取消发布的文章，确认后变为草稿，原日期保留。' if prompt.reverse else '勾选需要发布的文章，确认后状态与发布日期会一起更新。')).pack(anchor='w', pady=(0, 10))
        area = ttk.Frame(body)
        area.pack(fill='both', expand=True)
        tree = ttk.Treeview(area, show='tree', selectmode='browse', height=14)
        tree.tag_configure('folder', foreground=tree_ink(tree, MUTED))
        tree.tag_configure('article', foreground=tree_ink(tree, '#ffffff'))
        tree.column('#0', width=round(540 * self.ui_scale))
        scroll = ttk.Scrollbar(area, orient='vertical', command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        tree.pack(fill='both', expand=True)
        folders = {(): tree.insert('', 'end', text=prompt.collection, open=True, tags=('folder',))}
        leaves, selected = {}, set()
        for name, title in prompt.articles:
            parts = Path(name).parts
            for depth in range(1, len(parts)):
                key = parts[:depth]
                if key not in folders:
                    folders[key] = tree.insert(folders[key[:-1]], 'end', text=parts[depth-1], open=True, tags=('folder',))
            item = tree.insert(folders[parts[:-1]], 'end', text=parts[-1], image=self.checkbox_images[0], tags=('article',))
            leaves[item] = name
        self.publish_tree = tree
        self.publish_selected = selected
        def toggle(item):
            if item in leaves:
                name = leaves[item]
                selected.remove(name) if name in selected else selected.add(name)
                tree.item(item, image=self.checkbox_images[1 if name in selected else 0])
        tree.bind('<Button-1>', lambda event: toggle(tree.identify_row(event.y)))
        tree.bind('<space>', lambda _: (toggle(tree.focus()), 'break')[-1])
        footer = ttk.Frame(body)
        footer.pack(fill='x', pady=(12, 0))
        def submit(confirm):
            if confirm and selected and not prompt.reverse:
                from article_checks import confirm_publish
                root = self.article_root / prompt.collection
                if not confirm_publish(self, dialog, [root / name for name in sorted(selected)]):
                    return
            self.answers.put(json.dumps([name for name, _ in prompt.articles if name in selected], ensure_ascii=False) if confirm else '')
            self.waiting_for_input = False
            self.publish_dialog = None
            self.input.configure(state='normal')
            if self.active_step is not None:
                self.steps[self.active_step]['state'] = '运行中'
                self.select_step(self.selected_step)
            dialog.destroy()
        ttk.Button(footer, text='确认', command=lambda: submit(True)).pack(side='left')
        ttk.Button(footer, text='取消', command=lambda: submit(False)).pack(side='right')
        dialog.protocol('WM_DELETE_WINDOW', lambda: submit(False))
        dialog.bind('<Escape>', lambda _: submit(False))
        self.input.configure(state='disabled')
        self.center_dialog(dialog)
        dialog.grab_set()

    def write(self, text):
        self.log.configure(state='normal')
        self.log.insert('end', text)
        self.log.see('end')
        self.log.configure(state='disabled')

    def on_task_change(self, *_):
        previous = self.collection.get()
        self.mods.select()
        # A collection change already redraws the task via its variable trace.
        if self.collection.get() == previous:
            self.preview_workflow()

    def preview_workflow(self, *_):
        if not self.busy:
            self.mods.show_fields()
            for task, button in self.task_buttons.items():
                button.state(['pressed'] if task == self.task.get() else ['!pressed'])
            selected = self.task_buttons.get(self.task.get())
            for inset in self.config_buttons:
                active = selected is not None and inset.master is selected.master
                inset.configure(style='SelectedInset.TButton' if active else 'Inset.TButton')
            try:
                self.reset_workflow()
            except ValueError:
                self.steps = []
                self.active_step = None
                self.selected_step = None
                self.flow.delete('all')
                self.log_title.set('请配置当前规则下需要执行的功能')
                self.update_step_picker()
                self.log.configure(state='normal')
                self.log.delete('1.0', 'end')
                self.log.configure(state='disabled')

    def reset_workflow(self):
        task = self.mods.current
        if task is None:
            return
        defaults = (workflow_steps(self.task.get(), self.collection.get(), self.selected_options())
                    if uses_native(self.mods.catalog, task) else ())
        titles = stages(self.mods.catalog, task, defaults)
        self.steps = [dict(title=title, state='等待', logs=[]) for title in titles]
        self.active_step = None
        self.selected_step = 0
        self.stage_errors = 0
        self.select_step(0)

    def update_step_picker(self):
        if not self.step_picker.winfo_manager():
            return
        self.step_picker.configure(values=[f"{i}  {step['title']} · {step['state']}"
                                           for i, step in enumerate(self.steps, 1)])
        if self.selected_step is None:
            self.step_picker.set(self.log_title.get())
        else:
            self.step_picker.current(self.selected_step)

    def draw_workflow(self):
        self.update_step_picker()
        self.flow.delete('all')
        scale = self.ui_scale
        theme = self.decoration
        background = theme.get('window.background', BG)
        card_bg = theme.get('button.background', CONTROL)
        title_color = readable(theme.get('window.foreground', TEXT), card_bg)
        colors = {'等待': MUTED, '运行中': '#58a6ff', '等待输入': '#e3b341',
                  '完成': '#3fb950', '有错误': '#ff7b72', '失败': '#ff7b72', '已停止': '#e3b341', '未执行': MUTED}
        for index, step in enumerate(self.steps):
            x = 8 + index * 182
            color = readable(colors[step['state']], card_bg)
            if index:
                self.flow.create_line(x - 20, 40, x - 3, 40, fill=readable(MUTED, background), arrow='last')
            tag = f'step{index}'
            outline = color if index == self.selected_step else BORDER
            if outline not in self.flow_cards:
                card = rounded_surface((round(160 * scale), round(64 * scale)), round(theme.get('flow.radius', 8) * scale),
                                       card_bg, outline, background, stroke=1 if outline == BORDER else 2)
                self.flow_cards[outline] = ImageTk.PhotoImage(card, master=self.flow)
            self.flow.create_image(x, 8, anchor='nw', image=self.flow_cards[outline], tags=tag)
            title = step['title'].split(' / ')[-1]
            if '完整重建' in title:
                title = '重建目录与题目' if TASKS.get(self.task.get()) == 'data' else '重建集合数据'
            self.flow.create_text(x + 10, 24, text=f'{index + 1}  {title}', anchor='w', fill=title_color,
                                  width=144, font=('Microsoft YaHei UI', 10), tags=tag)
            self.flow.create_text(x + 10, 54, text='● ' + step['state'], anchor='w', fill=color,
                                  font=('Microsoft YaHei UI', 10), tags=tag)
            self.flow.tag_bind(tag, '<Button-1>', lambda _, i=index: self.select_step(i))
        # Canvas coordinates are pixels; fonts use points and already follow DPI.
        self.flow.scale('all', 0, 0, scale, scale)
        for item in self.flow.find_all():
            if self.flow.type(item) == 'text':
                self.flow.itemconfigure(item, width=144 * scale)
        self.flow.configure(scrollregion=(0, 0, max(1, len(self.steps) * 182 * scale), 80 * scale))

    def select_step(self, index):
        self.selected_step = index
        step = self.steps[index]
        self.log_title.set(step['title'] + ' · ' + step['state'])
        self.log.configure(state='normal')
        self.log.delete('1.0', 'end')
        self.log.configure(state='disabled')
        self.write(''.join(step['logs']))
        self.draw_workflow()

    def follow_step(self):
        if self.active_step is not None:
            self.select_step(self.active_step)
            total = max(1, len(self.steps) * 182 * self.ui_scale)
            self.flow.xview_moveto(max(0, (self.active_step * 182 * self.ui_scale - self.flow.winfo_width() / 2 + 90 * self.ui_scale) / total))

    def begin_step(self, title, errors):
        following = self.active_step is None or self.selected_step == self.active_step
        if self.active_step is not None:
            self.steps[self.active_step]['state'] = '有错误' if errors > self.stage_errors else '完成'
        self.active_step = next((i for i, step in enumerate(self.steps)
                                 if step['title'] == title and step['state'] == '等待'), None)
        if self.active_step is None:
            self.active_step = len(self.steps)
            self.steps.append(dict(title=title, state='等待', logs=[]))
        self.stage_errors = errors
        self.steps[self.active_step]['state'] = '运行中'
        if following:
            self.follow_step()
        else:
            self.select_step(self.selected_step)

    def append_step_log(self, text):
        if self.active_step is None and self.steps:
            self.active_step = 0
        if self.active_step is not None:
            self.steps[self.active_step]['logs'].append(text)
            if self.selected_step == self.active_step:
                self.write(text)

    def finish_workflow(self, outcome, errors):
        if self.active_step is not None:
            self.steps[self.active_step]['state'] = (
                outcome if outcome != '完成' else ('有错误' if errors > self.stage_errors else '完成'))
        for step in self.steps:
            if step['state'] == '等待':
                step['state'] = '未执行'
        self.select_step(self.selected_step)

    def refresh_directory_tree(self, *_):
        self.directory_tree_snapshot = None
        tree = self.directory_tree
        tree.delete(*tree.get_children())
        if self.project.get().strip():
            try:
                root = resolve_path(self.project.get(), self.settings.home)
                if not valid_project(root):
                    raise ValueError('无效目录')
                if self.page == 'editor':
                    root = self.article_root
                if root.is_dir() and (self.page != 'editor' or root.resolve() == root):
                    item = tree.insert('', 'end', text=root.name or str(root), values=(str(root),), open=True)
                    self.load_tree_directories(item, root)
                    for child in tree.get_children(item):
                        if self.page != 'editor' and tree.item(child, 'text') in ('src', 'public'):
                            self.open_tree_node(child)
            except (OSError, ValueError, RuntimeError):
                pass
        self.update_directory_create()

    def load_tree_directories(self, item, directory):
        tree = self.directory_tree
        try:
            children = sorted(directory.iterdir(), key=lambda child: child.name.casefold())
            for child in children:
                if child.name.startswith(('.', '_')) or child.name.casefold() in ('node_modules', 'build', 'dist'):
                    continue
                if child.is_dir() and not child.is_symlink() and not child.is_junction():
                    node = tree.insert(item, 'end', text=child.name, values=(str(child),))
                    tree.insert(node, 'end')
                elif self.page == 'editor' and child.is_file() and not child.is_symlink():
                    tree.insert(item, 'end', text=child.name, values=(str(child),))
        except OSError:
            return

    def drag_content_file(self, event):
        selected = self.tree_selection()
        if self.page != 'editor' or not selected or not Path(selected).is_file():
            return (REFUSE_DROP, DND_FILES, '')
        self.dragged_article = Path(selected)
        return (COPY, DND_FILES, (selected,))

    def expand_tree_directory(self, _):
        item = self.directory_tree.focus()
        if item:
            self.open_tree_node(item)

    def open_tree_node(self, item):
        tree = self.directory_tree
        values = tree.item(item, 'values')
        if not values:
            return
        children = tree.get_children(item)
        if len(children) == 1 and not tree.item(children[0], 'values'):
            tree.delete(children[0])
            self.load_tree_directories(item, Path(values[0]))
        tree.item(item, open=True)

    def tree_selection(self):
        selected = self.directory_tree.selection()
        values = self.directory_tree.item(selected[0], 'values') if selected else ()
        return values[0] if values else None

    def selected_tree_directory(self):
        if not self.busy or not self.waiting_for_input or self.directory_root is None:
            return None
        return self.tree_selection()

    def update_directory_create(self, *_):
        selected = self.tree_selection()
        can_create = self.page != 'editor' and selected and (not self.busy or self.selected_tree_directory())
        self.directory_create.configure(state='normal' if can_create else 'disabled')

    def create_tree_directory(self):
        selected = self.tree_selection()
        if selected is None or (self.busy and not self.selected_tree_directory()):
            return
        name = simpledialog.askstring('新建文件夹', '输入文件夹名称：', parent=self)
        if name is None:
            return
        name = name.strip()
        try:
            if not name or Path(name).name != name or isreserved(name):
                raise ValueError('请输入单个有效的文件夹名称。')
            if name.startswith(('.', '_')) or name.casefold() in ('node_modules', 'build', 'dist'):
                raise ValueError('该名称会被目录树隐藏，请使用其他名称。')
            root = self.directory_root if self.busy else resolve_path(self.project.get(), self.settings.home)
            if not root or (not self.busy and not valid_project(root)):
                raise ValueError('请先选择博客根目录')
            parent = contained_path(root, selected)
            target = parent / name
            target.mkdir()
        except (OSError, ValueError) as error:
            messagebox.showerror('无法新建文件夹', str(error), parent=self)
            return

        tree = self.directory_tree
        item = tree.selection()[0]
        tree.delete(*tree.get_children(item))
        self.load_tree_directories(item, parent)
        tree.item(item, open=True)
        for child in tree.get_children(item):
            if tree.item(child, 'values') == (str(target),):
                tree.selection_set(child)
                tree.focus(child)
                tree.see(child)
                break
        self.update_directory_create()

    def open_tree_directory(self, event):
        tree = self.directory_tree
        item = tree.identify_row(event.y)
        if not item or not tree.item(item, 'values'):
            return
        path = Path(tree.item(item, 'values')[0])
        if self.desk and path.is_file() and path.suffix.lower() == '.md':
            self.open_document_path(path)
            return 'break'
        self.open_tree_node(item)
        self.scroll_tree_to_top(item)
        return 'break'

    def scroll_tree_to_top(self, item):
        tree = self.directory_tree
        tree.see(item)
        tree.update_idletasks()
        bounds = tree.bbox(item)
        if bounds:
            _, y, _, height = bounds
            tree.yview_scroll(y // height, 'units')

    def directory_nodes(self):
        tree = self.directory_tree
        pending = list(tree.get_children())
        while pending:
            item = pending.pop()
            values = tree.item(item, 'values')
            if values:
                yield item, values[0]
            pending.extend(tree.get_children(item))

    def restore_directory_tree(self):
        snapshot = self.directory_tree_snapshot
        if snapshot is None:
            return
        self.directory_tree_snapshot = None
        tree = self.directory_tree
        nodes = dict((path, item) for item, path in self.directory_nodes())
        for path, item in nodes.items():
            tree.item(item, open=path in snapshot['open'])
        tree.selection_remove(*tree.selection())
        for path in snapshot['selection']:
            if path in nodes:
                tree.selection_add(nodes[path])
        tree.focus(nodes.get(snapshot['focus'], ''))
        tree.update_idletasks()
        tree.yview_moveto(snapshot['scroll'])

    def reveal_directory_prompt(self, root):
        self.restore_directory_tree()
        tree = self.directory_tree
        try:
            project = resolve_path(self.project.get(), self.settings.home)
            if not project:
                return
            relative = Path(root).resolve().relative_to(project)
        except (ValueError, OSError, RuntimeError):
            return
        roots = tree.get_children()
        if not roots:
            return
        values = tree.item(tree.focus(), 'values') if tree.focus() else ()
        self.directory_tree_snapshot = {
            'open': {path for node, path in self.directory_nodes() if self.tk.getboolean(tree.item(node, 'open'))},
            'selection': [tree.item(node, 'values')[0] for node in tree.selection() if tree.item(node, 'values')],
            'focus': values[0] if values else None,
            'scroll': tree.yview()[0],
        }
        item = roots[0]
        for name in relative.parts:
            self.open_tree_node(item)
            item = next((child for child in tree.get_children(item)
                         if tree.item(child, 'text').casefold() == name.casefold()), None)
            if item is None:
                return
        pending = [item]
        while pending:
            node = pending.pop()
            self.open_tree_node(node)
            pending.extend(tree.get_children(node))
        tree.selection_set(item)
        tree.focus(item)
        self.scroll_tree_to_top(item)

    def fill_tree_directory(self, event):
        tree = self.directory_tree
        if tree.identify_region(event.x, event.y) != 'tree' or tree.identify_row(event.y) not in tree.selection():
            return
        selected = self.selected_tree_directory()
        if selected is None or not self.validate_directory(selected):
            return
        self.input.delete(0, 'end')
        self.input.insert(0, selected)
        self.input.icursor('end')
        self.input.xview_moveto(1)
        self.input.focus_set()

    def apply_decoration(self):
        from editor_theme import update_style
        update_style(self, self.mods.catalog)

    def set_app_name(self, value):
        self.app_name = display_name(value)
        self.title(self.app_name)
        caption = self.app_name + ' 设置'
        # A long window title must not push navigation off the toolbar.
        if tkfont.nametofont('TkDefaultFont').measure(caption) > round(150 * self.ui_scale):
            caption = '应用设置'
        self.settings_button.configure(text=caption)

    def initialize_project(self):
        if self.mods.warning:
            messagebox.showwarning('模组检查', self.mods.warning, parent=self)
        if self.settings.problem:
            messagebox.showwarning('无法读取应用设置',
                f'{self.settings.path}\n{self.settings.problem}\n\n重新保存时将先备份原配置。', parent=self)
        if self.require_project() and (self.settings.original is None or
                'source' in self.settings.data or 'collection' in self.settings.data):
            self.save_settings()

    @property
    def article_root(self):
        return article_root(resolve_path(self.project.get(), self.settings.home), self.article_dir.get())

    def set_project(self, project, source, articles=None):
        if project != self.last_project:
            self.settings.switch_writing(project)
        if articles is not None:
            self.article_dir.set(articles.relative_to(project).as_posix())
        elif self.last_project != project:
            try:
                article_root(project, self.article_dir.get())
            except ValueError:
                self.article_dir.set('')
        if not self.article_dir.get():
            self.article_dir.set(article_root(project).relative_to(project).as_posix())
        self.last_project = project
        self.last_source = source
        if self.project.get() != str(project):
            self.project.set(str(project))
        self.source.set(str(source or ''))

    def require_project(self):
        project = resolve_path(self.project.get(), self.settings.home)
        if not valid_project(project):
            return self.choose_project(missing=True)
        self.set_project(project, self.source_for(project))
        try:
            self.article_root
        except ValueError as error:
            messagebox.showwarning('请重新选择文章目录', str(error), parent=self)
            folder = browse_articles(self, project)
            if not folder:
                return None
            self.set_project(project, self.source_for(project), folder)
            self.save_settings(explicit=True)
        return project

    def source_for(self, project):
        return source_for_project(self.source.get(), self.last_project, project, self.last_source)

    def save_settings(self, *, explicit=False):
        project = resolve_path(self.project.get(), self.settings.home)
        paths = {}
        if not valid_project(project) and not explicit:
            return
        try:
            if valid_project(project):
                paths = self.settings.project_paths(project, self.article_root)
            self.mods.capture()
            self.settings.save(**paths, app_name=self.app_name,
                               task_settings=self.mods.configs.copy(), backup=self.backup.get(),
                               auto_save=self.auto_save.get(), shortcut_blacklist=list(self.blacklist),
                               shortcuts=self.shortcut_keys.copy())
            self.settings_error = None
        except (OSError, ValueError) as error:
            if explicit or self.settings_error != str(error):
                self.settings_error = str(error)
                hint = '\n\n请将应用放在可写的文件夹中。' if isinstance(error, OSError) else ''
                messagebox.showwarning('设置仅在本次运行生效',
                    f'无法保存 {self.settings.path}\n{error}{hint}', parent=self)

    def choose_project(self, *, missing=False):
        if self.busy or self.page == 'editor':
            return None
        project = browse_project(self, resolve_path(self.project.get(), self.settings.home),
                                 self.settings.home, missing=missing)
        if project:
            self.set_project(project, self.source_for(project))
            self.save_settings(explicit=True)
        return project

    def choose_source(self):
        selected = filedialog.askdirectory(parent=self, title='选择输入父目录（其中应包含 _Prepare）', mustexist=True)
        if selected:
            self.source.set(selected)
            self.save_settings()

    def choose_input(self):
        selected = filedialog.askdirectory(parent=self, title='选择要输入的目录')
        if selected:
            if self.directory_root is not None and not self.validate_directory(selected):
                return
            self.input.delete(0, 'end')
            self.input.insert(0, selected)

    def validate_directory(self, value):
        try:
            directory = contained_path(self.directory_root, value)
            if not directory.is_dir():
                raise ValueError('拖入的路径不是现有文件夹')
            return True
        except (OSError, ValueError) as error:
            self.status.set('目录无效，请重新拖入或输入。')
            self.write(f'[{dt.datetime.now():%H:%M:%S}] [提示] {error}；请重新拖入或输入。\n')
            return False

    def drop_directory(self, event, field='answer'):
        try:
            paths = self.tk.splitlist(event.data)
            if field == 'answer' and self.busy and self.waiting_for_input and self.article_prompt:
                if not paths or any(not Path(p).is_file() or Path(p).suffix.lower() != '.md' for p in paths):
                    raise ValueError('请拖入 .md 文章文件')
                self.input.delete(0, 'end')
                self.input.insert(0, json.dumps(list(paths), ensure_ascii=False))
                self.send()
                return COPY
            if field == 'answer' and self.waiting_for_input and self.attachment_prompt is not None and self.attachment_prompt.directory:
                if len(paths) != 1:
                    raise ValueError('请拖入一个附件')
                path = Path(paths[0])
                if path.parent.resolve() != self.attachment_prompt.directory or not path.is_file() or path.is_symlink():
                    raise ValueError('请拖入所选附件目录中的文件')
                self.input.delete(0, 'end')
                self.input.insert(0, path.name)
                self.send()
                return COPY
            if len(paths) != 1 or not Path(paths[0]).is_dir():
                raise ValueError('请一次拖入一个文件夹')
            selected = str(Path(paths[0]).resolve())
            if field != 'answer':
                if self.busy:
                    raise ValueError('执行期间不能更换输入或输出目录')
                if field == 'project':
                    project = Path(selected)
                    if not valid_project(project):
                        raise ValueError('请拖入有效的项目根目录')
                    self.set_project(project, self.source_for(project))
                else:
                    self.source.set(selected)
                self.save_settings()
            else:
                if not self.waiting_for_input or self.directory_root is None:
                    raise ValueError('请在出现目录输入提示后再拖入文件夹')
                if not self.validate_directory(selected):
                    return REFUSE_DROP
                self.input.delete(0, 'end')
                self.input.insert(0, selected)
                self.send()
            return COPY
        except (ValueError, OSError, tk.TclError) as error:
            self.status.set(str(error))
            return REFUSE_DROP

    def toggle_run(self):
        if self.busy:
            self.stop()
        else:
            self.start()

    def start(self):
        if self.busy:
            return
        task = self.task.get()
        store = self.mods.store
        if self.page != 'workspace' or not store or task not in self.mods.tasks():
            return
        project = self.require_project()
        if not project:
            return
        descriptor = self.mods.current
        needs_prepare = self.mods.needs_prepare()
        if needs_prepare and not self.source.get().strip():
            messagebox.showerror('输入目录为空', '请选择包含 _Prepare 子目录的输入父目录。', parent=self)
            return
        source = resolve_path(self.source.get(), project) if needs_prepare else project
        if not source:
            messagebox.showerror('输入目录不正确', '请选择有效的输入父目录。', parent=self)
            return
        if needs_prepare and not (source / '_Prepare').is_dir():
            messagebox.showerror('输入目录不正确', '所选目录下没有 _Prepare 子目录。', parent=self)
            return
        if needs_prepare and not (source / '_Prepare').resolve().is_relative_to(source):
            messagebox.showerror('输入目录不正确', '_Prepare 不能链接到输入父目录之外。', parent=self)
            return
        collection = self.collection.get()
        if collection not in ('CTF', 'DF'):
            messagebox.showerror('处理规则不正确', '请选择 CTF 或 DF。', parent=self)
            return
        backup = self.backup.get()
        options = self.selected_options() if descriptor['native'] else self.mods.options(descriptor)
        if uses_native(self.mods.catalog, descriptor) and descriptor['native'] in ('process', 'data'):
            try:
                data_selection(options) if TASKS[task] == 'data' else process_selection(options, collection)
            except ValueError as error:
                messagebox.showwarning('请选择功能', str(error), parent=self)
                return
        self.save_settings()
        for control in self.path_controls:
            control.state(['disabled'])
        self.start_button.configure(text='终止', state='normal')
        self.back_button.configure(state='disabled')
        for button in self.task_buttons.values():
            button.state(['disabled'])
        for button in self.config_buttons:
            button.state(['disabled'])
        self.collection_selector.configure(state='disabled')
        self.busy = True
        for button in (*self.home_controls, *self.navigation_buttons):
            button.state(['disabled'])
        self.cancelled.clear()
        self.reset_workflow()
        while not self.answers.empty():
            self.answers.get_nowait()
        self.status.set('执行中；若出现输入提示，请在下方输入后发送。')
        configured_input = resolve_path(self.source.get(), project) if descriptor['native'] else None
        args = (project, source, collection, task, backup, options, self.article_root,
                store, self.mods.catalog, descriptor, configured_input)
        # A mod worker needs to observe cancellation and shut down its child
        # process even if the user closes the GUI during a running task.
        threading.Thread(target=self.run, args=args, daemon=False).start()

    def ask(self, message):
        self.events.put(('prompt', message))
        while not self.cancelled.is_set():
            try:
                return self.answers.get(timeout=0.1)
            except queue.Empty:
                pass
        raise Cancelled()

    def run(self, project, source, collection, task, backup, options, articles, store, catalog, descriptor,
            configured_input=None):
        outcome = '完成'
        ctx = None
        try:
            ctx = Context(project, lambda text: self.events.put(('text', text)),
                          self.ask, self.cancelled, backup, source=source, collection=collection,
                          articles=articles, use_prepare=uses_native(catalog, descriptor),
                          stage=lambda title, errors: self.events.put(('stage', (title, errors))))
            def native():
                run_task(ctx, task, options)

            folders = store.folders()
            if store.active() != catalog:
                raise ValueError('已启用的模组版本发生变化，请重新加载。')
            if descriptor['native']:
                fields = {'处理规则': collection, '输入父目录': str(configured_input or ''), '功能': options}
            else:
                fields = options
            run_mod(folders, catalog, descriptor, ctx, fields, native if descriptor['native'] else None)
            status = '处理完成' if not ctx.errors else f'处理完成，存在 {ctx.errors} 项错误，请检查日志'
        except Cancelled:
            outcome = status = '已停止'
            self.events.put(('text', '已停止，已写入的文件不会自动回滚。\n'))
        except Exception as error:
            outcome = '失败'
            self.events.put(('text', f'[错误] {error}\n'))
            status = '处理失败，请检查日志'
        self.events.put(('done', (status, outcome, ctx.errors if ctx else 1)))

    def store_shortcuts(self, keys, blacklist):
        active = [value for value in keys.values() if value]
        if (keys.keys() != shortcuts.DEFAULTS.keys() or len(set(active)) != len(active)
                or not all(shortcuts.valid(value, blacklist) for value in active)
                or not all(map(shortcuts.valid_blacklist, blacklist))):
            raise ValueError('请检查快捷键是否重复、无效或已列入黑名单。')
        self.settings.save(shortcuts=keys.copy(), shortcut_blacklist=list(blacklist))
        self.shortcut_keys.update(keys)
        self.open_editor_hint.set(shortcuts.opener_label(self.shortcut_keys))
        self.open_mod_hint.set(shortcuts.opener_label(self.shortcut_keys, shortcuts.OPEN_MOD_EDITOR))
        self.after_idle(self.layout_mode_heading)
        self.blacklist = tuple(blacklist)
        if self.foreground_keys:
            self.foreground_keys.refresh()

    def save_blacklist(self, values, dialog):
        keys = {name: '' if value in values else value for name, value in self.shortcut_keys.items()}
        try:
            self.store_shortcuts(keys, values)
        except (OSError, ValueError) as error:
            messagebox.showerror('无法保存快捷键黑名单', str(error), parent=dialog)
            return False
        return True

    def install_shortcut(self, event):
        if not isinstance(event.widget, tk.Misc):
            return
        tags = event.widget.bindtags()
        if 'EditorShortcut' not in tags:
            event.widget.bindtags(('EditorShortcut', *tags))

    def route_shortcut(self, event):
        value = shortcuts.chord(event)
        if value in self.blacklist:
            return
        if value and not self.busy and event.widget.winfo_toplevel() is self and self.grab_current() is None:
            if value == self.shortcut_keys.get(shortcuts.OPEN_EDITOR):
                if self.page != 'editor':
                    self.show_editor()
                return 'break'
            if value == self.shortcut_keys.get(shortcuts.OPEN_MOD_EDITOR):
                self.open_mod_editor()
                return 'break'
            if value == self.shortcut_keys.get('新建文章'):
                self.new_document()
                return 'break'
            if value == self.shortcut_keys.get('快速打开'):
                if self.desk:
                    self.desk.search()
                else:
                    self.show_editor(quick=True)
                return 'break'
            if self.desk:
                if value == self.shortcut_keys.get('保存'):
                    self.save_body()
                    return 'break'
                if value == self.shortcut_keys.get('另存为'):
                    self.save_as()
                    return 'break'
                if value == self.shortcut_keys.get('查找与替换'):
                    self.body_editor.writing_tools.find()
                    return 'break'
                if value == self.shortcut_keys.get('专注模式'):
                    self.desk.focus_mode()
                    return 'break'
        if event.widget is self.body_editor:
            dispatch = getattr(self.body_editor, 'dispatch_shortcut', None)
            if dispatch:
                return dispatch(event, value)
        elif (value == 'Ctrl+Z' and self.waiting_for_input and self.attachment_prompt is not None
              and not getattr(event.widget.winfo_toplevel(), 'recording_shortcut', False)):
            return self.undo_attachment(event)

    def close_picker(self):
        if self.picker is not None:
            self.picker.destroy()
            self.picker = None

    def undo_attachment(self, event=None):
        if self.waiting_for_input and self.attachment_prompt is not None:
            self.send(BACK)
        return 'break'

    def send(self, answer=None):
        if self.publish_dialog is not None:
            return
        if self.busy and self.waiting_for_input:
            value = self.input.get() if answer is None else answer
            self.attachment_prompt = None
            self.undo_button.place_forget()
            self.restore_directory_tree()
            self.waiting_for_input = False
            self.article_prompt = False
            self.directory_root = None
            self.answers.put(value)
            if self.active_step is not None:
                self.steps[self.active_step]['state'] = '运行中'
                self.select_step(self.selected_step)
            self.input.delete(0, 'end')
            self.status.set('执行中；下一次输入提示会显示在这里。')
            self.update_directory_create()

    def poll(self):
        # Windows can change activation without moving Tk's logical focus.
        if self.foreground_keys:
            self.foreground_keys.sync()
        for _ in range(10000):
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == 'text':
                self.append_step_log(value)
            elif kind == 'stage':
                self.begin_step(*value)
            elif kind == 'prompt':
                self.restore_directory_tree()
                self.waiting_for_input = True
                if self.active_step is not None:
                    self.steps[self.active_step]['state'] = '等待输入'
                    self.follow_step()
                self.attachment_prompt = value if isinstance(value, AttachmentPrompt) else None
                if self.attachment_prompt is not None:
                    self.undo_button.place(relx=1, rely=1, anchor='se', x=-self.log.vbar.winfo_reqwidth()-4, y=-4)
                    self.undo_button.lift()
                self.article_prompt = isinstance(value, ArticlePrompt)
                self.directory_root = value.root if isinstance(value, DirectoryPrompt) else None
                if self.directory_root is not None:
                    self.reveal_directory_prompt(self.directory_root)
                self.status.set('等待输入：' + value)
                if isinstance(value, AttachmentPrompt) and value.titles:
                    if self.picker is None:
                        self.picker = AttachmentPicker(self)
                        self.center_dialog(self.picker)
                    self.picker.refresh(value)
                    continue
                self.close_picker()
                if isinstance(value, PublishPrompt):
                    self.show_publish_dialog(value)
                else:
                    self.input.focus_set()
            else:
                self.close_picker()
                status, outcome, errors = value
                self.restore_directory_tree()
                self.finish_workflow(outcome, errors)
                self.waiting_for_input = False
                self.article_prompt = False
                self.directory_root = None
                self.busy = False
                for control in self.path_controls:
                    control.state(['!disabled'])
                for button in (*self.home_controls, *self.navigation_buttons):
                    button.state(['!disabled'])
                self.status.set(status)
                self.start_button.configure(text='开始', state='normal')
                self.back_button.configure(state='normal')
                for button in self.task_buttons.values():
                    button.state(['!disabled'])
                for button in self.config_buttons:
                    button.state(['!disabled'])
                self.collection_selector.configure(state='readonly')
        self.update_directory_create()
        self.after(40, self.poll)

    def stop(self):
        self.close_picker()
        self.undo_button.place_forget()
        self.attachment_prompt = None
        self.cancelled.set()
        self.restore_directory_tree()
        if self.publish_dialog is not None:
            self.publish_dialog.destroy()
            self.publish_dialog = None
            self.input.configure(state='normal')
        self.waiting_for_input = False
        self.article_prompt = False
        self.directory_root = None
        self.update_directory_create()
        if self.busy:
            self.start_button.configure(text='开始', state='disabled')
            self.status.set('已请求停止；网络下载最多等待当前请求超时。')

    def close(self):
        if not self.finish_documents():
            return
        if self.busy:
            if not messagebox.askyesno('任务尚未结束', '停止正在执行的任务并关闭窗口？', parent=self):
                return
            self.stop()
        self.save_settings()
        self.destroy()


if __name__ == '__main__':
    if '--gui-self-test' in sys.argv:
        if not getattr(sys, 'frozen', False):
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
        from gui_self_test import run
        run(Editor)
    elif '--self-test' in sys.argv:
        assert TASKS and CATEGORIES
        assert callable(run_task)
        from engine.data import questions, parse_board
        from engine.formatting import find_images
        assert questions('### A\n```\n## hidden\n```\n### B') == ['A', 'B']
        assert parse_board('<h2>QQ</h2>')[0]['text'] == 'QQ'
        assert len(find_images('!\\[](https://example.com/a.png)')) == 1
    else:
        if sys.platform == 'win32':
            from single_instance import run_single_instance
            run_single_instance(Editor)
        else:
            Editor().mainloop()
