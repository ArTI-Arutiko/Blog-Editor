"""Keep the entire processing UI inside a single, size-isolated Tk frame."""
import tkinter as tk
from tkinter import ttk

from editor_theme import MUTED, PANEL, TEXT


class MenuRow(tk.Frame):
    """Reuse buttons when two pages have the same choices, e.g. the WP tabs."""

    def __init__(self, parent, choose):
        super().__init__(parent, background=PANEL)
        self.choose = choose
        self.buttons = {}

    def display(self, names, selected):
        names = tuple(names)
        if tuple(self.buttons) != names:
            for column, button in enumerate(self.buttons.values()):
                button.destroy()
                self.columnconfigure(column, weight=0, uniform='')
            self.buttons.clear()
            for column, name in enumerate(names):
                self.columnconfigure(column, weight=1, uniform='choice')
                button = ttk.Button(self, text=name, width=0, style='Menu.TButton',
                                    command=lambda n=name: self.choose(n))
                button.grid(row=0, column=column, sticky='ew', padx=3, ipady=3)
                self.buttons[name] = button
        for name, button in self.buttons.items():
            button.state(['pressed' if name == selected else '!pressed'])


class ModPanel(ttk.Frame):
    def __init__(self, parent, app):
        # Keep the square menu and workspace inside the curved edge at every DPI.
        super().__init__(parent, style='ModPanel.TFrame', padding=round(4 * app.ui_scale))
        # A changing menu or a long task label must never resize the host or the sidebar.
        self.pack_propagate(False)
        self.menu = tk.Frame(self, background=PANEL)
        self.menu.columnconfigure(1, weight=1)
        self.back = ttk.Button(self.menu, text='← 返回', style='Menu.TButton', command=app.go_back)
        self.back.grid(row=0, column=0, padx=4, pady=(4, 6))
        self.path = tk.StringVar(self)
        self.path_label = tk.Label(self.menu, textvariable=self.path, width=1, anchor='w',
                                   foreground=TEXT, background=PANEL, font=('Microsoft YaHei UI', 12))
        self.path_label.grid(row=0, column=1, sticky='ew', padx=12)
        self.categories = MenuRow(self.menu, app.choose_category)
        self.categories.grid(row=1, column=0, columnspan=2, sticky='ew', padx=1)
        self.regions = MenuRow(self.menu, app.choose_region)
        self.prompt = tk.Label(self, text='选择处理区域', background=PANEL, foreground=MUTED,
                               font=('Microsoft YaHei UI', 15))
        self.workspace = ttk.Frame(self)
        self.compact = False
        self.bind('<Configure>', self.fit_menu)

    def fit_menu(self, event):
        # Use only the host's allocated height, never the selected mod's requested size.
        compact = event.height < 12 * self.back.winfo_reqheight()
        if self.compact == compact:
            return
        self.compact = compact
        if compact:
            self.path_label.grid_remove()
            self.categories.grid(row=0, column=1, columnspan=1)
        else:
            self.categories.grid(row=1, column=0, columnspan=2)
            self.path_label.grid()

    def display(self, menu, category, region, *, working):
        pages = menu.get(category, {})
        regions = () if None in pages else pages
        self.categories.display(menu, category)
        self.regions.display(regions, region)
        self.back.configure(state='normal' if category else 'disabled')
        path = ' / '.join(part for part in (category, region) if part)
        if category and regions and not working:
            path += ' / 选择区域'
        self.path.set(path or ('选择要进行的操作' if menu else ''))
        self._show(self.menu, bool(menu), fill='x', pady=(0, 4))
        if regions and not self.regions.winfo_manager():
            self.regions.grid(row=2, column=0, columnspan=2, sticky='ew', padx=1, pady=(5, 0))
        elif not regions and self.regions.winfo_manager():
            self.regions.grid_remove()
        self._show(self.prompt, bool(regions) and not working, pady=24)
        self._show(self.workspace, working, fill='both', expand=True)
        return [*self.categories.buttons.values(), *self.regions.buttons.values()]

    @staticmethod
    def _show(widget, visible, **layout):
        if visible and not widget.winfo_manager():
            widget.pack(**layout)
        elif not visible and widget.winfo_manager():
            widget.pack_forget()
