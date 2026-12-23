"""Shared neutral palette for the native Tk and ttk editor surfaces."""
from functools import lru_cache
from PIL import Image, ImageDraw, ImageTk

BG = '#000000'
PANEL = '#121212'
CONTROL = '#1a1a1a'
BORDER = '#343434'
HOVER = '#292929'
SELECTED = '#444444'
TEXT = '#e8e8e8'
MUTED = '#adadad'
FOCUS = '#919191'
DISABLED = '#888888'
ACCENT = '#45ce9e'
SCROLL = '#696969'
ROW_SELECTED = '#595959'


@lru_cache(maxsize=256)
def _luminance(color):
    def linear(n):
        v = n / 255
        return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
    return sum(linear(int(color[i:i+2], 16)) * weight
               for i, weight in ((1, .2126), (3, .7152), (5, .0722)))


@lru_cache(maxsize=512)
def readable(ink, surface, minimum=4.5):
    """Keep a mod's color when legible, otherwise shade it toward black or white."""
    bg = _luminance(surface) + .05
    rgb = bytes.fromhex(ink[1:])
    end = 0 if bg * bg >= .05 * 1.05 else 255
    for step in range(11):
        if step:
            ink = '#' + bytes(round(c + (end - c) * step / 10) for c in rgb).hex()
        value = _luminance(ink) + .05
        if max(value, bg) >= minimum * min(value, bg):
            break
    return ink


def tree_ink(tree, color):
    """Tree item tags have their own foreground, independent of Treeview's."""
    from tkinter import ttk
    surface = ttk.Style(tree).lookup(tree.cget('style') or 'Treeview', 'background')
    return readable(color, surface)


def _notebook_style(root, style):
    # Clam supplies light backgrounds *and* bevels in its own tab state map.
    # All four notebooks use this one layout, including the two named styles.
    surface = [('disabled', PANEL), ('selected', '#303030'), ('active', HOVER), ('', CONTROL)]
    style.configure('TNotebook', background=BG, bordercolor=BORDER, lightcolor=BG, darkcolor=BG)
    style.configure('TNotebook.Tab', padding=(10, 5), background=CONTROL, foreground=TEXT)
    style.map('TNotebook.Tab', padding=[], background=surface, lightcolor=surface, darkcolor=surface,
              bordercolor=[('disabled', BORDER), ('focus', FOCUS), ('', BORDER)],
              foreground=[('disabled', DISABLED), ('selected', '#ffffff'),
                          ('active', '#ffffff'), ('', '#c6c6c6')])
    style.configure('Docs.TNotebook', borderwidth=0)
    style.configure('Docs.TNotebook.Tab', padding=(10, 4))
    style.configure('Mod.TNotebook.Tab', padding=(8, 5))
    # Reserve the same space on every tab, so neither the label nor the page
    # moves when switching tabs. Keep the marker visible after focus leaves.
    size = (1, max(2, round(2 * root.ui_scale)))
    empty, mark = root.tab_images = [ImageTk.PhotoImage(Image.new('RGBA', size, color), master=root)
                                    for color in ('#00000000', ACCENT)]
    style.element_create('Editor.tabmark', 'image', empty, ('selected', mark), sticky='ew')
    layout = style.layout('TNotebook.Tab')
    layout[0][1]['children'].insert(0, ('Editor.tabmark', {'side': 'bottom', 'sticky': 'ew'}))
    style.layout('TNotebook.Tab', layout)


def rounded_surface(size, radius, fill, outline, outside=BG, stroke=1):
    """Antialias the corners while keeping the straight edges pixel aligned."""
    width, height = size
    image = Image.new('RGB', (4 * width, 4 * height), outside)
    ImageDraw.Draw(image).rounded_rectangle(
        (0, 0, image.width - 1, image.height - 1), radius=4 * radius,
        fill=fill, outline=outline, width=4 * stroke)
    return image.resize(size, Image.Resampling.BOX)


def checkbox_images(root, ink='#ffffff', existing=None):
    """Keep the indicator and its click area the same size as the original."""
    scale = root.ui_scale
    side, gap = round(20 * scale), round(4 * scale)
    size = side + gap
    width = 4 * max(1, round(2 * scale))
    points = [(round(x * side * 4), round(y * side * 4))
              for x, y in ((.23, .49), (.43, .69), (.78, .28))]
    images = []
    for color in (ink, DISABLED):
        image = Image.new('RGBA', (size * 4, size * 4))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((0, 0, side * 4 - 1, side * 4 - 1), radius=round(12 * scale),
                               outline=color, width=width)
        for checked in (False, True):
            if checked:
                draw.line(points, fill=color, width=width, joint='curve')
            icon = image.resize((size, size), Image.Resampling.BOX)
            if existing:
                photo = existing[len(images)]
                photo.paste(icon)
            else:
                photo = ImageTk.PhotoImage(icon, master=root)
            images.append(photo)
    return images


def _rounded_controls(root, style):
    # Tk tiles the middle. Use wide tiles so large panels take few draw calls.
    theme = root.decoration
    bg = theme.get('window.background', BG)
    panel = theme.get('panel.background', PANEL)
    fill = theme.get('button.background', CONTROL)
    active = theme.get('button.hover', HOVER)
    selected = theme.get('button.selected', SELECTED)
    border = theme.get('button.border', BORDER)
    old = getattr(root, 'theme_images', None)
    root.theme_images = []
    root.theme_generation = getattr(root, 'theme_generation', 0) + 1
    prefix = f'D{root.theme_generation}.'

    def tile(radius, fill, outline, outside=BG, size=(240, 80)):
        photo = ImageTk.PhotoImage(rounded_surface(size, radius, fill, outline, outside), master=root)
        root.theme_images.append(photo)
        return photo

    radius = round(theme.get('panel.radius', 10) * root.ui_scale)
    style.element_create(prefix + 'ModPanel.surface', 'image', tile(radius, panel, border, bg, size=(480, 480)),
                         border=radius + 1, padding=0, width=1, height=1, sticky='nswe')
    style.configure('ModPanel.TFrame', background=panel)
    style.layout('ModPanel.TFrame', [(prefix + 'ModPanel.surface', {'sticky': 'nswe'})])

    # Keep the flat toolbar, shortcut labels and native button padding/label layout.
    if old is None:
        style.layout('Format.TButton', style.layout('TButton'))
    normal = theme.get('button.radius', 6)
    for name, outside, r in [('TButton', bg, normal), ('Menu.TButton', panel, normal),
                             ('Inset.TButton', fill, min(4, normal)), ('SelectedInset.TButton', selected, min(4, normal))]:
        radius = min(34, round(r * root.ui_scale))
        element = prefix + name + '.surface'
        disabled_outside = panel if name.endswith('Inset.TButton') else outside
        style.element_create(element, 'image', tile(radius, fill, border, outside),
                             ('disabled', tile(radius, panel, border, disabled_outside)),
                             ('selected', tile(radius, selected, ACCENT, outside)),
                             ('pressed', tile(radius, selected, FOCUS, outside)),
                             ('focus', 'active', tile(radius, active, FOCUS, outside)),
                             ('focus', tile(radius, fill, FOCUS, outside)),
                             ('active', tile(radius, active, '#555555', outside)),
                             border=radius + 1, padding=3, width=1, height=1, sticky='nswe')
        style.layout(name, [(element, {'sticky': 'nswe', 'children': [
            ('Button.padding', {'sticky': 'nswe', 'children': [('Button.label', {'sticky': 'nswe'})]})
        ]})])


def apply_theme(root, style):
    root.decoration = {}
    root.configure(background=BG)
    for option, color in {
        'Background': BG, 'Foreground': TEXT, 'insertBackground': TEXT,
        'selectBackground': SELECTED, 'inactiveSelectBackground': BORDER,
        'selectForeground': '#ffffff', 'activeBackground': HOVER,
        'activeForeground': '#ffffff', 'disabledForeground': DISABLED,
        'highlightBackground': BORDER, 'highlightColor': FOCUS,
        'Listbox.background': PANEL, 'Listbox.foreground': TEXT,
    }.items():
        root.option_add('*' + option, color)

    # Clam maps active, readonly and focused controls to its own light palette.
    style.configure('.', font='TkDefaultFont', background=BG, foreground=TEXT,
                    fieldbackground=BG, bordercolor=BORDER, lightcolor=BG, darkcolor=BG,
                    selectbackground=SELECTED, selectforeground='#ffffff',
                    troughcolor=BG, arrowcolor=TEXT, insertcolor=TEXT, focuscolor=FOCUS)
    style.map('.', background=[('disabled', BG), ('active', CONTROL)],
              foreground=[('disabled', DISABLED)],
              selectbackground=[('!focus', BORDER)], selectforeground=[('!focus', '#ffffff')])
    _notebook_style(root, style)
    states = [('disabled', PANEL), ('pressed', SELECTED), ('active', HOVER)]
    style.configure('Format.TButton', background=BG, foreground=TEXT, lightcolor=BG, darkcolor=BG, bordercolor=BG)
    style.map('Format.TButton', bordercolor=states, background=states, lightcolor=states, darkcolor=states,
              foreground=[('disabled', DISABLED), ('pressed', '#ffffff'), ('active', TEXT)])
    style.configure('Treeview.Heading', background=CONTROL, foreground=TEXT, lightcolor=CONTROL,
                    darkcolor=CONTROL, bordercolor=BORDER)
    style.map('Treeview.Heading', background=states, lightcolor=states, darkcolor=states,
              foreground=[('disabled', DISABLED), ('active', '#ffffff')])

    for name in ('TEntry', 'TCombobox'):
        style.configure(name, background=CONTROL, foreground=TEXT, fieldbackground=PANEL,
                        darkcolor=PANEL, lightcolor=PANEL, arrowcolor=TEXT)
        style.map(name, background=states, fieldbackground=[('disabled', BG), ('readonly', PANEL)],
                  foreground=[('disabled', DISABLED), ('readonly', TEXT)],
                  bordercolor=[('focus', FOCUS)], lightcolor=[('focus', PANEL)])
    style.map('Treeview', background=[('selected', ROW_SELECTED)], foreground=[('selected', '#ffffff')],
              bordercolor=[('focus', FOCUS)])
    _control_colors(root, style)
    _rounded_controls(root, style)


def _control_colors(root, style):
    values = root.decoration
    bg = values.get('window.background', BG)
    fg = values.get('window.foreground', TEXT)
    panel = values.get('panel.background', PANEL)
    fill = values.get('button.background', CONTROL)
    active = values.get('button.hover', HOVER)
    selected = values.get('button.selected', SELECTED)
    style.configure('Muted.TLabel', foreground=readable(values.get('window.muted', MUTED), bg))
    style.configure('Error.TLabel', foreground=readable('#ff938f', bg))
    style.configure('Valid.TLabel', foreground=readable('#70d59b', bg))
    states = [('disabled', panel), ('selected', selected), ('pressed', selected), ('active', active)]
    style.configure('TButton', background=fill, lightcolor=fill, darkcolor=fill, padding=6,
                    foreground=readable(fg, fill))
    style.map('TButton', background=states, lightcolor=states, darkcolor=states,
              bordercolor=[('pressed', FOCUS), ('active', '#555555')],
              foreground=[('disabled', readable(DISABLED, panel)), ('selected', readable('#ffffff', selected)),
                          ('pressed', readable('#ffffff', selected)), ('active', readable(fg, active))])
    tick = readable('#ffffff', bg)
    if hasattr(root, 'checkbox_images'):
        checkbox_images(root, tick, root.checkbox_images)
    check_hover = CONTROL if tick == '#ffffff' else bg
    style.map('TCheckbutton', background=[('disabled', BG), ('active', check_hover)],
              foreground=[('disabled', DISABLED), ('active', readable(fg, check_hover))])
    tree = values.get('tree.background', bg)
    style.configure('Treeview', background=tree, fieldbackground=tree,
                    foreground=readable(values.get('tree.foreground', fg), tree))
    thumb = readable(values.get('scrollbar.background', SCROLL), bg, 3)
    hover = readable(values.get('scrollbar.hover', '#858585'), bg, 3)
    states = [('pressed', '#999999'), ('active', hover)]
    for direction in ('Horizontal', 'Vertical'):
        name = direction + '.TScrollbar'
        style.configure(name, background=thumb, troughcolor=bg, arrowcolor=readable('#ffffff', thumb),
                        bordercolor=PANEL, lightcolor=thumb, darkcolor=thumb)
        style.map(name, background=states, lightcolor=states, darkcolor=states,
                  arrowcolor=[(state, readable('#ffffff', color)) for state, color in states])


def update_style(root, catalog):
    """Only rebuild the home surfaces when the selected style properties changed."""
    from tkinter import ttk
    from decoration import properties
    values = properties(catalog)
    if root.decoration == values:
        return
    root.decoration = values
    style = ttk.Style(root)
    bg = values.get('window.background', BG)
    panel = values.get('panel.background', PANEL)
    fg = readable(values.get('window.foreground', TEXT), bg)
    muted = values.get('window.muted', MUTED)
    border = values.get('button.border', BORDER)
    hover = values.get('button.hover', HOVER)
    root.configure(background=bg)
    style.configure('.', background=bg, foreground=fg, fieldbackground=bg, troughcolor=bg)
    _control_colors(root, style)
    _rounded_controls(root, style)
    box = root.mod_panel
    box.configure(padding=round(max(4, values.get('panel.radius', 10) * .36) * root.ui_scale))
    for widget in (box.menu, box.categories, box.regions, box.path_label, box.prompt):
        widget.configure(background=panel)
    box.path_label.configure(foreground=readable(values.get('window.foreground', TEXT), panel))
    box.prompt.configure(foreground=readable(muted, panel))
    root.resources.update_colors()
    root.flow.configure(background=bg)
    root.flow_cards.clear()
    root.log.configure(background=bg, foreground=fg, highlightbackground=border,
                       highlightcolor=hover, insertbackground=fg)
