"""Markdown source with in-place formatting. Images are display-only."""
import re
from bisect import bisect_right
from os.path import relpath
import mimetypes
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from tkinter import font, messagebox, ttk
from tkinterdnd2 import COPY, DND_FILES, REFUSE_DROP
from bs4 import BeautifulSoup
from writing_extensions import asset_override
from article_outline import ArticleOutline, HEADING
from editor_theme import BG, BORDER, CONTROL, FOCUS, HOVER, MUTED, PANEL, SELECTED, TEXT, readable
import tkinter as tk
from tkinter.scrolledtext import ScrolledText
from functools import lru_cache

FENCE = re.compile(r'^ {0,3}(\x60{3,}|~{3,})(.*)$')
LONG_LINE = 2048
CODE_CJK = re.compile(r'[\u3000-\u303f\u3400-\u9fff\uff01-\uff60]+')
MATH = re.compile(r'(?<!\\)\$\$(.+?)(?<!\\)\$\$|\\\[(.+?)\\\]|\\\((.+?)\\\)|(?<![\\$])\$(?!\$)((?:\\\$|[^\n$])+?(?:\n[ \t]*)?)(?<!\\)\$(?!\$)', re.S)


@lru_cache(1)
def math_parser():
    from matplotlib.mathtext import MathTextParser
    return MathTextParser('agg')


def math_source(expression):
    """Normalize exports for display only. Keep the original TeX for editing."""
    expr = ' '.join(expression.splitlines()).strip().replace('，', ',')
    expr = re.sub(r'\\\\(?=[a-zA-Z])', lambda _: chr(92), expr)
    expr = expr.replace(r'\_', '_')
    aliases = {'mod':r'\quad\mathrm{mod}\,', 'bmod':r'\;\mathrm{mod}\;',
               'lt':'<', 'gt':'>', 'ge':r'\geq', 'le':r'\leq',
               'lvert':'|', 'rvert':'|', 'bigl':'', 'bigr':'',
               'frac':r'\dfrac', 'tfrac':r'\frac', 'displaystyle':''}
    expr = re.sub(r'\\([a-zA-Z]+)', lambda m: aliases.get(m[1], m[0]), expr)
    expr = re.sub(r'\\pmod\b\s*(\{(?:[^{}]|\{[^{}]*\})*\}|\\[a-zA-Z]+|[^\s{}])',
                  lambda m: r'\quad(\mathrm{mod}\,' + m[1] + ')', expr)
    expr = re.sub(r'(\\math(?:cal|bb|bf|rm))\s+([a-zA-Z])', r'\1{\2}', expr)
    return re.sub(r'(?<![a-zA-Z\\])(gcd|sin|cos|tan|log|ln|exp|max|min)(?=\s*\()',
                  lambda m: '\\' + m[1], expr)


@lru_cache(512)
def formula(expression, dpi, block):
    from matplotlib.font_manager import FontProperties
    import numpy as np
    from PIL import Image
    try:
        expr = math_source(expression)
        if not expr:
            return None
        size = 15 if block else 13.5
        scale = 2 if len(expr) < 256 else 1
        face = FontProperties(size=size, math_fontfamily='cm')
        raster = math_parser().parse('$' + expr + '$', dpi=dpi*scale, prop=face)
        alpha = Image.fromarray(np.asarray(raster.image))
        em = size*dpi*scale/72
        # Tk centers inline images. Center the math axis (the fraction bar),
        # not the bounding box, which shifts with every subscript/superscript.
        axis = round(alpha.height-raster.depth-em*.31)
        half = max(axis, alpha.height-axis) + scale
        pad = max(scale,round(em*.11))
        mask = Image.new('L', (alpha.width+2*pad, 2*half))
        mask.paste(alpha, (pad,half-axis))
        if scale > 1:
            mask = mask.resize((round(mask.width/scale),round(mask.height/scale)),Image.Resampling.LANCZOS)
        image = Image.new('RGB', mask.size, BG)
        image.paste(TEXT, (0, 0, *mask.size), mask)
        return image
    except (ValueError, RuntimeError, OverflowError, RecursionError, IndexError):
        return None


LINK = re.compile(r'<!--.*?-->|<a\b[^>]*>.*?</a\s*>', re.I | re.S)


MODES = ('从不显示原文', '选中显示原文', '保持显示原文')
HTML = re.compile(
    r'<!--.*?-->|<a\b[^>]*\sdownload\b[^>]*>.*?</a\s*>'
    r'|</?[A-Za-z][\w:-]*(?=[\s/>])(?:[^<>"\']|"[^"]*"|\'[^\']*\')*>', re.I | re.S)


ASSETS = re.compile(HTML.pattern + r'|!\\?\[[^\]\n]*\]\((?P<url><[^>\n]+>|(?:[^()\n]|\([^()\n]*\))+?)(?:\s+"[^"]*")?\)', re.I | re.S)


def inline_spans(line):
    """Pair equal-length backtick runs on one prose line, skipping escaped openers."""
    runs = list(re.finditer(r'\x60+', line))
    # Index closing runs once. Unpaired delimiters remain ordinary text.
    next_run = {}
    ends = {}
    for run in reversed(runs):
        left, right = run.span()
        size = right - left
        pos = left
        while pos and line[pos-1] == '\\':
            pos -= 1
        escaped = (left-pos) % 2
        ends[left] = escaped, next_run.get(size-escaped)
        next_run[size] = right
    # A quoted title or filename on a real tag may contain literal backticks.
    tags = iter(ASSETS.finditer(line)) if '<' in line or '![' in line else iter(())
    tag = next(tags, None)
    consumed = 0
    for run in runs:
        left, right = run.span()
        if left < consumed:
            continue
        while tag and (tag.end() <= left or tag.start() < consumed):
            tag = next(tags, None)
        if tag and tag.start() < left:
            continue
        escaped, end = ends[left]
        if escaped:
            yield left-1, left+1, 0
            left += 1
        if end is not None:
            yield left, end, right-left
            consumed = end


def mask_inline_code(source, style=None, first_row=1):
    """Keep offsets stable for HTML, image, download and formula recognition."""
    if '\x60' not in source:
        return source
    lines = source.split('\n')
    for i, line in enumerate(lines):
        if '\x60' not in line:
            continue
        chunks = []
        last = 0
        for left, right, size in inline_spans(line):
            if style:
                style(first_row+i, line, left, right, size)
            if size:
                chunks.extend((line[last:left], ' '*(right-left)))
                last = right
        if chunks:
            lines[i] = ''.join(chunks) + line[last:]
    return '\n'.join(lines)


def html_ranges(source):
    fence = None
    lines = []
    for line in source.splitlines(keepends=True):
        match = FENCE.match(line)
        lines.append(' ' * len(line) if fence or match else line)
        if match:
            if not fence:
                fence = match[1]
            elif match[1].startswith(fence) and not match[2].strip():
                fence = None
    ranges = []
    stack = []
    for m in HTML.finditer(mask_inline_code(''.join(lines))):
        if not m[0].startswith('<'):
            continue
        ranges.append(m.span())
        name = re.match(r'<(/?)([\w:-]+)', m[0])
        if not name or m[0].endswith('/>') or re.search(r'</a\s*>$', m[0], re.I) and not name[1]:
            continue
        tag = name[2].lower()
        if name[1]:
            for i in range(len(stack)-1, -1, -1):
                if stack[i][0] == tag:
                    ranges.append((stack[i][1],m.end()))
                    del stack[i:]
                    break
        elif tag not in 'area base br col embed hr img input link meta param source track wbr'.split():
            stack.append((tag,m.start()))
    return sorted(ranges, key=lambda span: (span[0], -span[1]))


@lru_cache(256)
def download_label(name, dpi, prefix="↓ 下载  "):
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.truetype('msyh.ttc', round(12*dpi/72))
    label = prefix + name
    image = Image.new('RGB', (int(font.getlength(label))+20, sum(font.getmetrics())+10), CONTROL)
    ImageDraw.Draw(image).text((10, 4), label, font=font, fill='#9bdaff')
    return image


CODE_COLORS = {'keyword':'#c6a7ff', 'string':'#a4dbb2', 'number':'#ffc38e',
               'comment':'#95a9c2', 'function':'#81caff', 'operator':'#81d8d2'}


@lru_cache(64)
def code_colors(language, source):
    from pygments.lexers import get_lexer_by_name
    from pygments.token import Keyword, String, Number, Comment, Name, Operator
    from pygments.util import ClassNotFound
    if language in ('text','plaintext','output') or len(source) > 60000:
        return {}
    try:
        lexer = get_lexer_by_name(language or 'python')
    except ClassNotFound:
        return {}
    groups = ((Keyword,'keyword'), (String,'string'), (Number,'number'),
              (Comment,'comment'), (Name.Function,'function'), (Name.Builtin,'function'),
              (Name.Class,'function'), (Operator,'operator'))
    starts = [0] + [m.end() for m in re.finditer('\n', source)]
    spans = {}
    def point(offset):
        row = bisect_right(starts, offset)-1
        return row, offset-starts[row]
    for offset, token, value in lexer.get_tokens_unprocessed(source):
        if not value:
            continue
        for family, style in groups:
            if token in family:
                spans.setdefault(style, []).extend((point(offset), point(offset+len(value))))
                break
    return spans


CHARACTER_FORMATS = {'斜体': 'em', '粗体': 'strong', '下划线': 'u',
                     '中划线': 's', '上标': 'sup', '下标': 'sub'}
ALIGNMENTS = {'左对齐': 'left', '右对齐': 'right', '居中对齐': 'center', '两端对齐': 'justify'}
FORMAT_TAG = re.compile(r'</?(?:em|strong|u|s|sup|sub|div(?=\s|>)|p(?=\s|>))(?: style="text-align: (?:left|right|center|justify);?")?>', re.I)
ALIGN_OPEN = re.compile(r'<div style="text-align: (left|right|center|justify);?">', re.I)


class BodyEditor(ScrolledText):
    def __init__(self, parent, **options):
        super().__init__(parent, **options)
        from article_pictures import Pictures
        self.assets = Pictures(self.winfo_toplevel())
        self.bind('<Control-v>', self.paste_picture)
        self.bind('<<Paste>>', self.paste_picture)
        self.corners = []
        self.visible_canvases = 0
        self.wheel_job = None
        self.wheel_delta = 0
        self.bind('<MouseWheel>', self.wheel)
        self.setup_scrollbar()
        self.edges = {}
        theme = getattr(self.winfo_toplevel(), 'decoration', {})
        self.code_bg = theme.get('code.background', PANEL)
        self.number_color = readable(FOCUS, self.code_bg)
        self.code_radius = theme.get('code.radius', 5)
        face = theme.get('document.font', 'Microsoft YaHei UI')
        size = theme.get('document.font_size', 11)
        code_font = theme.get('code.font', 'Consolas'), theme.get('code.font_size', 11)
        self.line_number_font = font.Font(root=self, family=code_font[0], size=code_font[1])
        paper = theme.get('document.background', theme.get('window.background', BG))
        if theme:
            ink = theme.get('document.foreground', theme.get('window.foreground', TEXT))
            selection = theme.get('document.selection', SELECTED)
            self.configure(font=(face, size), background=paper, foreground=readable(ink, paper),
                           insertbackground=readable(theme.get('document.caret', '#ffffff'), paper),
                           selectbackground=selection, selectforeground=readable('#ffffff', selection),
                           inactiveselectbackground=selection if 'document.selection' in theme else BORDER,
                           padx=theme.get('document.padding', 12))
        self.code_rows = {}
        self.blocks = []
        self.math_ranges = []
        self.link_lines = []
        self.rich_lines = set()
        self.view_y = None
        self.highlight_job = None
        self.dirty_blocks = set()
        self.gutter_job = None
        self.configure(yscrollcommand=self.scrolled)
        self.formula_cache = {}
        self.picture_cache = {}
        self.picture_width = 0
        self.bind('<Configure>', self.resize_pictures)
        self.mode = 0
        self.loading = False
        self.batch_edit = False
        self.formatting = False
        self.caret_job = None
        self.bind('<FocusIn>', self.schedule_caret, add='+')
        self.bind('<KeyPress>', self.schedule_caret, add='+')
        self.photos = []
        self.drop_line = tk.Frame(self, background='#58a6ff', height=3)
        self.drop_target_register(DND_FILES)
        self.dnd_bind('<<DropEnter>>', self.drag_position)
        self.dnd_bind('<<DropPosition>>', self.drag_position)
        self.dnd_bind('<<DropLeave>>', lambda e: self.drop_line.place_forget())
        self.dnd_bind('<<Drop>>', self.drop_files)
        self.pending = None
        self.configure(spacing1=3, spacing2=3, spacing3=4,
                       relief='flat', borderwidth=0, highlightthickness=1,
                       highlightbackground=BORDER, highlightcolor=HOVER)
        if 'document.line_spacing' in theme:
            gap = theme['document.line_spacing']
            self.configure(spacing1=gap, spacing2=gap, spacing3=gap)
        for level, point_size in enumerate((22, 19, 17, 15, 13, 12), 1):
            self.tag_configure(f'h{level}', font=(face, point_size + size - 11, 'bold'), spacing1=10, spacing3=6)
        self.format_fonts = {}
        self.tag_configure('fmt_u', underline=True)
        self.tag_configure('fmt_s', overstrike=True)
        self.tag_configure('fmt_sup', offset='4p')
        self.tag_configure('fmt_sub', offset='-3p')
        for alignment in ALIGNMENTS.values():
            self.tag_configure('align_'+alignment, justify='left' if alignment == 'justify' else alignment)
        self.tag_configure('paragraph', spacing1=str(theme.get('document.paragraph_spacing', 9))+'p')
        # Tk paints an inline tag's background through the entire line spacing.
        self.tag_configure('inline_paragraph', spacing1='3p')
        self.tag_configure('code', font=code_font, background=self.code_bg,
                           foreground=readable(theme.get('code.foreground', TEXT), self.code_bg),
                           lmargin1='36p', lmargin2='49p', rmargin='18p',
                           spacing1=2, spacing2=2, spacing3=2, wrap='char')
        self.tag_configure('code_top', spacing1='9p')
        self.tag_configure('code_bottom', spacing3='9p')
        self.tag_configure('code_cjk', font=('Microsoft YaHei UI', 10))
        self.tag_configure('inline_code', font=('Consolas', 11), background=HOVER, foreground=TEXT)
        self.tag_configure('inline_cjk', font=('Microsoft YaHei UI', 10))
        for name, color in CODE_COLORS.items():
            self.tag_configure('syntax_'+name, foreground=readable(theme.get('code.'+name, color), self.code_bg))
        self.tag_configure('marker', foreground=readable(MUTED, paper))
        self.tag_configure('language', font=('Consolas', 10, 'bold'), background=CONTROL,
                           foreground=TEXT, spacing1='5p', spacing3='5p')
        self.tag_configure('gap', font=('Microsoft YaHei UI', 5))
        self.tag_configure('math', foreground=readable('#91d5ff', paper))
        self.tag_configure('block', justify='center', spacing1=8, spacing3=8)
        self.tag_configure('hidden', elide=True)
        self.tag_raise('sel')
        from line_selection import LineEndHighlights
        self.line_ends = LineEndHighlights(self)
        self.selecting = False
        self.selection_job = None
        self.drag_bounds = None
        self.drag_scroll_job = None
        self.drag_pointer = None
        self.drag_endpoint = None
        self.bind('<ButtonPress-1>', self.begin_selection, add='+')
        self.bind('<Double-ButtonPress-1>', lambda e: self.begin_selection(e, 2))
        self.bind('<Triple-ButtonPress-1>', lambda e: self.begin_selection(e, 3))
        self.bind('<B1-Motion>', self.drag_code)
        self.bind('<B1-Leave>', self.drag_code)
        self.bind('<B1-Enter>', self.stop_drag_scroll)
        self.bind('<ButtonRelease-1>', self.end_selection, add='+')
        self.bind('<FocusOut>', self.cancel_selection, add='+')
        for key in ('Left', 'Right', 'Up', 'Down', 'Home', 'End', 'Prior', 'Next'):
            self.bind(f'<Shift-{key}>', self.select_code_key)
        self.bind('<<SelectAll>>', self.select_all_code)
        self.bind('<BackSpace>', self.backspace)
        self.bind('<Destroy>', self.cleanup)
        self.native = self._w + '_native'
        self.tk.call('rename', self._w, self.native)
        self.tk.createcommand(self._w, self.proxy)
        self.outline = ArticleOutline(self)
        from picture_resize import PictureResize
        self.picture_resize = PictureResize(self)
        from paragraph_drag import ParagraphDrag
        self.paragraph_drag = ParagraphDrag(self)
        self.on_edit = None
        from code_tools import CodeTools
        self.code_tools = CodeTools(self)

    def drop_index(self, event):
        x = int(event.x_root) - self.winfo_rootx()
        y = int(event.y_root) - self.winfo_rooty()
        n = int(self.index(f'@{x},{y}').split('.')[0])
        for first, last in self.blocks + self.link_lines:
            if first <= n <= last:
                return self.index(f'{last}.end')
        for start, end, block in self.math_ranges:
            if block and int(start.split('.')[0]) <= n <= int(end.split('.')[0]):
                return self.index(end.split('.')[0]+'.end')
        line = self.get(f'{n}.0',f'{n}.end')
        while line.strip() and not HEADING.match(line):
            following = self.get(f'{n+1}.0',f'{n+1}.end')
            if not following.strip() or HEADING.match(following) or FENCE.match(following) or following.lstrip().startswith(('<a ', '$$', r'\[')):
                break
            n += 1
            line = following
        return self.index(f'{n}.end')

    def drag_position(self, event):
        if self.pending or not hasattr(self, 'link_lines'):
            self.render()
        y = int(event.y_root) - self.winfo_rooty()
        if y < 12 or y > self.winfo_height()-12:
            self.yview_scroll(-1 if y < 12 else 1, 'units')
        index = self.drop_index(event)
        bounds = self.dlineinfo(index)
        bottom = bounds[1]+bounds[3] if bounds else self.winfo_height()-4
        self.drop_line.place(x=8, y=min(bottom,self.winfo_height()-4), relwidth=1, width=-16)
        return COPY

    def file_markup(self, source, origin):
        editor = self.winfo_toplevel()
        if not isinstance(source, Path):
            return self.assets.add(source)
        path = source.resolve()
        if not path.is_file():
            raise ValueError('文件不存在或为目录：' + str(source))
        if origin == 'drop':
            markup = editor.resources.drag_markup(source) if hasattr(editor, 'resources') else None
            if markup:
                return markup
        mime = mimetypes.guess_type(path.name)[0] or ''
        if (path.is_relative_to(editor.document_context.articles)
                and (getattr(editor, 'dragged_article', None) == path or path.suffix.lower() in ('.md', '.mdx'))):
            kind = 'link'
        elif mime.startswith('image/') or path.suffix.lower() in ('.heic','.heif','.avif','.webp','.ico'):
            kind = 'image'
        else:
            kind = 'file'
        kind = asset_override(editor, 'classify', kind, file=path, filename=path.name, mime=mime, origin=origin)
        if kind == 'link':
            relative = Path(relpath(path, editor.document_path.parent)).as_posix()
            label = re.sub(r'([\\\[\]])', r'\\\1', path.name)
            url = quote(relative, safe='/')
            return asset_override(editor, 'link.markup', f'[{label}]({url})', url=url, label=label,
                                  file=path, filename=path.name)
        if kind == 'image':
            return self.assets.add(path)
        if kind == 'file':
            return self.assets.add_download(path)
        raise ValueError('文件分类需要返回 image、file 或 link。')

    def import_files(self, sources, origin, insert):
        from article_pictures import ImportCancelled
        staged, downloads = self.assets.staged.copy(), self.assets.downloads.copy()
        try:
            markup = '\n\n'.join(self.file_markup(source, origin) for source in sources)
            insert(markup)
            return True
        except (ImportCancelled, OSError, ValueError) as error:
            self.assets.staged, self.assets.downloads = staged, downloads
            if not isinstance(error, ImportCancelled):
                messagebox.showerror('无法插入资源', str(error), parent=self.winfo_toplevel())
            return False

    def drop_files(self, event):
        self.drop_line.place_forget()
        if self.pending or not hasattr(self, 'link_lines'):
            self.render()
        index = self.source_index(self.drop_index(event))
        paths = [Path(p) for p in self.tk.splitlist(event.data)]
        def insert(markup):
            self.clear_photos()
            before, after = self.get('1.0',index), self.get(index,'end-1c')
            prefix = '\n' * max(0, 2-len(before)+len(before.rstrip('\n'))) if before else ''
            suffix = '\n' * max(0, 2-len(after)+len(after.lstrip('\n')))
            self.change(index, index, prefix + markup + suffix)
            self.focus_set()
        return COPY if paths and self.import_files(paths, 'drop', insert) else REFUSE_DROP

    def paste_picture(self, event):
        from PIL import ImageGrab, Image
        try:
            clip = ImageGrab.grabclipboard()
            if isinstance(clip, Image.Image):
                sources = [clip]
            elif isinstance(clip, list) and clip:
                sources = list(map(Path, clip))
            else:
                return
            self.import_files(sources, 'clipboard', self.type_text)
        except (OSError, ValueError) as error:
            messagebox.showerror('无法粘贴资源', str(error), parent=self.winfo_toplevel())
        return 'break'

    def setup_scrollbar(self):
        style = ttk.Style(self)
        name = 'Article.Vertical.TScrollbar'
        style.configure(name, arrowsize=max(12, self.winfo_pixels('8p')), gripcount=0)
        self.vbar.destroy()
        self.vbar = ttk.Scrollbar(self.frame, orient='vertical', command=self.yview, style=name)
        self.vbar.pack(side='right', fill='y', before=self._w)
        self.vbar.bind('<MouseWheel>', self.wheel)

    def scrolled(self, first, last):
        self.vbar.set(first,last)
        self.line_ends.queue()
        self.outline.queue_scroll()
        self.picture_resize.scrolled()
        self.schedule_caret()
        self.queue_gutter()
        self.paragraph_drag.scrolled()

    def wheel(self, event):
        if hasattr(self, 'writing_tools'):
            self.writing_tools.hide()
        if event.state & 1:
            if event.widget is not self:
                self.event_generate('<Shift-MouseWheel>', delta=event.delta)
                return 'break'
            return
        # Keep the native 40 px per detent, including fractional touchpad motion.
        self.wheel_delta -= event.delta
        if self.wheel_job is None:
            self.scroll_wheel()
        return 'break'

    def scroll_wheel(self):
        self.wheel_job = None
        pixels = int(self.wheel_delta / 3)
        if pixels:
            self.wheel_delta -= 3 * pixels
            self.yview_scroll(pixels, 'pixels')
            # The first event is immediate. Combine bursts into one update per frame.
            self.wheel_job = self.after(12, self.scroll_wheel)

    def queue_gutter(self):
        if self.gutter_job is None and (self.blocks or self.visible_canvases or
                getattr(getattr(self, 'code_tools', None), 'bars', ())):
            self.gutter_job = self.after_idle(self.draw_gutter)

    def draw_gutter(self):
        self.gutter_job = None
        height = self.winfo_height()
        first = int(self.index('@0,0').split('.')[0])
        last = int(self.index(f'@0,{height}').split('.')[0])
        border = self.winfo_pixels(self.cget('borderwidth')) + self.winfo_pixels(self.cget('highlightthickness'))
        inset = border + self.winfo_pixels(self.cget('padx'))
        padding = border + self.winfo_pixels(self.cget('pady'))
        radius = round(self.winfo_fpixels(str(self.code_radius)+'p'))
        margin = self.winfo_pixels(self.tag_cget('code','lmargin1'))
        count = 0
        ascent = self.line_number_font.metrics('ascent')

        def item(x, y, w, h, bg, drawing):
            nonlocal count
            if count == len(self.corners):
                canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
                canvas.bind('<MouseWheel>', self.wheel)
                canvas.placement = canvas.drawing = None
                self.corners.append(canvas)
            canvas = self.corners[count]
            count += 1
            if canvas.placement != (x,y,w,h):
                canvas.place(x=x,y=y,width=w,height=h,bordermode='outside')
                canvas.placement = (x,y,w,h)
            if canvas.drawing == (bg, w, drawing):
                return None
            canvas.drawing = (bg, w, drawing)
            canvas.delete('all')
            if canvas.cget('background') != bg:
                canvas.configure(bg=bg)
            return canvas

        # One opaque strip per visible block, including wrapped continuations.
        for opening, closing in (self.blocks if self.code_rows else ()):
            if opening >= last:
                break
            if self.mode == 0 and opening in self.code_tools.collapsed:
                continue
            a, b = max(first, opening+1), min(last, closing-1)
            if a > b:
                continue
            head = self.dlineinfo(f'{a}.0')
            tail = self.dlineinfo(f'{b}.end')
            top = max(padding, head[1]) if head else padding
            bottom = min(height-padding, tail[1]+tail[3]) if tail else height-padding
            if bottom <= top:
                continue
            rows = []
            width = margin
            for line in range(a, b+1):
                box = head if line == a else self.dlineinfo(f'{line}.0')
                if box and box[0] > inset:
                    width = box[0]-inset
                    rows.append((self.code_rows[line], box[1]+box[4]-ascent-top))
            canvas = item(inset, top, width, bottom-top, self.code_bg, rows)
            if canvas:
                for number, y in rows:
                    canvas.create_text(width-radius, y, text=number, anchor='ne',
                                       font=self.line_number_font, fill=self.number_color)
        for line in range(first, last+1):
            for index,top,color in (self.edges.get(line, ()) if radius else ()):
                box = self.dlineinfo(index)
                if not box:
                    continue
                y = box[1] if top else box[1]+box[3]-radius
                for left in (True,False):
                    x = inset if left else self.winfo_width()-inset-radius
                    canvas = item(x,y,radius,radius,self.cget('background'),(top,left,color))
                    if not canvas:
                        continue
                    x0,y0 = (0 if left else -radius),(0 if top else -radius)
                    canvas.create_oval(x0,y0,x0+2*radius,y0+2*radius,fill=color,outline='')
        for canvas in self.corners[count:self.visible_canvases]:
            canvas.place_forget()
            canvas.placement = None
        self.visible_canvases = count
        self.code_tools.draw(first, last, inset, padding)

    def schedule_caret(self, event=None):
        if self.caret_job is None:
            self.caret_job = self.after_idle(self.align_caret)

    def align_caret(self):
        self.caret_job = None
        if self.focus_get() is not self:
            return
        box = self.bbox('insert')
        if box:
            x, y, _, height = box
            if self.tk.call('tk', 'windowingsystem') == 'win32':
                from native_ime_font import match_composition_font
                face = self.cget('font')
                for tag in self.tag_names('insert'):
                    face = self.tag_cget(tag, 'font') or face
                match_composition_font(self, face)
            self.tk.call('tk', 'caret', self._w, '-x', x, '-y', y, '-height', height)


    def cleanup(self, event):
        self.line_ends.cancel()
        self.outline.cleanup()
        self.picture_resize.cleanup()
        self.paragraph_drag.cleanup()
        self.stop_drag_scroll()
        if self.wheel_job is not None:
            self.after_cancel(self.wheel_job)
        if self.highlight_job is not None:
            self.after_cancel(self.highlight_job)
        if self.selection_job is not None:
            self.after_cancel(self.selection_job)
        if self.gutter_job is not None:
            self.after_cancel(self.gutter_job)
        if self.caret_job is not None:
            self.after_cancel(self.caret_job)
        self.assets.temp.cleanup()
        if self.pending:
            self.after_cancel(self.pending)
        self.tk.deletecommand(self._w)

    def resize_pictures(self, event):
        if event.width != self.picture_width:
            self.picture_width = event.width
            target = round(self.winfo_fpixels('630p'))
            self.configure(padx=max(round(self.winfo_fpixels('16p')), (event.width-target)//2))
            if self.pending:
                self.after_cancel(self.pending)
            self.pending = self.after(150, self.render)

    def picture(self, src, cache, style=''):
        from PIL import Image, ImageOps, ImageTk, ImageDraw, ImageFont
        from picture_resize import column_width, display_width
        editor = self.winfo_toplevel()
        width, explicit = display_width(column_width(self), style)
        try:
            url = urlsplit(src.strip())
            if url.scheme or url.netloc or not url.path:
                raise ValueError()
            target = self.assets.resolve(src)
            if not target.is_file():
                target = self.assets.staged.get(target, target)
            if not target.is_file():
                raise ValueError()
            key = (target, target.stat().st_mtime_ns, width, explicit)
            photo = cache.get(key) or self.picture_cache.get(key)
            if photo is None:
                with Image.open(target) as original:
                    image = ImageOps.exif_transpose(original)
                    if explicit and image.width < width:
                        scale = min(width/image.width, 4096/image.height)
                        image = image.resize((max(1,round(image.width*scale)),
                                              max(1,round(image.height*scale))), Image.Resampling.LANCZOS)
                    else:
                        image.thumbnail((width, 4096), Image.Resampling.LANCZOS)
                    photo = ImageTk.PhotoImage(image.convert('RGBA'), master=self)
        except (OSError, ValueError, SyntaxError, OverflowError, Image.DecompressionBombError):
            key = ('missing', width)
            photo = cache.get(key) or self.picture_cache.get(key)
            if photo is None:
                scale = editor.ui_scale
                image = Image.new('RGB', (min(width, round(240*scale)), round(90*scale)), 'black')
                font = ImageFont.truetype('msyh.ttc', round(16*scale))
                ImageDraw.Draw(image).text((image.width/2,image.height/2),'无图片',
                                           anchor='mm',font=font,fill='white')
                photo = ImageTk.PhotoImage(image, master=self)
        cache[key] = photo
        return photo, key[0] != 'missing'

    def cycle_mode(self):
        self.paragraph_drag.cancel()
        self.mode = (self.mode + 1) % len(MODES)
        self.render()
        self.focus_set()
        return MODES[self.mode]

    def touches_html(self, args):
        source = self.get('1.0', 'end-1c')
        if '<' not in source:
            return False
        spans = html_ranges(source)
        indexes = args[1:] if args[0] == 'delete' else args[1:3] if args[0] == 'replace' else args[1:2]
        for i in range(0, len(indexes), 2):
            start = len(self.get('1.0', indexes[i]))
            end = len(self.get('1.0', indexes[i+1])) if i+1 < len(indexes) else start + (args[0] == 'delete')
            if any(start < right and end > left and not (start <= left and end >= right) for left, right in spans):
                return True
        return False

    def format_selection(self, action):
        self.clear_photos()
        selected = self.tag_ranges('sel')
        start, end = selected or ('insert', 'insert')
        if action in ALIGNMENTS:
            start = self.index(f'{start} linestart')
            end = self.index(f'{end} lineend')
            while self.compare(start, '>', '1.0') and self.get(f'{start} -1 line', f'{start} -1 line lineend').strip():
                start = self.index(f'{start} -1 line')
            while self.get(f'{end} +1 char', f'{end} +1 char lineend').strip():
                end = self.index(f'{end} +1 char lineend')
        elif not selected:
            self.focus_set()
            self.render()
            return
        if action in ALIGNMENTS or action == '清除格式':
            source = self.get('1.0','end-1c')
            left = len(self.get('1.0',start))
            right = len(self.get('1.0',end))
            wrappers = r'(?P<open>' + ALIGN_OPEN.pattern + r')\n\n(?P<body>.*?)\n\n</div>'
            for wrapper in re.finditer(wrappers,source,re.S):
                if wrapper.start('body') <= left <= right <= wrapper.end('body'):
                    if action in ALIGNMENTS or (left,right) == wrapper.span('body'):
                        start = f'1.0 + {wrapper.start()} chars'
                        end = f'1.0 + {wrapper.end()} chars'
                    break
        if action == '清除格式':
            opening = r'(?:<(?:em|strong|u|s|sup|sub)>)+$'
            closing = r'^(?:</(?:em|strong|u|s|sup|sub)>)+'
            left = re.search(opening,self.get(f'{start} linestart',start))
            right = re.match(closing,self.get(end,f'{end} lineend'))
            if left and right:
                start = f'{start} - {len(left[0])} chars'
                end = f'{end} + {len(right[0])} chars'
        value = self.get(start,end)
        if not value.strip() or 'code' in self.tag_names(start):
            self.render()
            return
        if action in CHARACTER_FORMATS:
            name = CHARACTER_FORMATS[action]
            if value.startswith(f'<{name}>') and value.endswith(f'</{name}>'):
                updated = value[len(name)+2:-(len(name)+3)]
            else:
                updated = '\n'.join(f'<{name}>{line}</{name}>' if line.strip() else line for line in value.split('\n'))
        elif action in ALIGNMENTS:
            cleaned = re.sub(r'(?m)^' + ALIGN_OPEN.pattern + r'\n\n|\n\n</div>$', '', value)
            updated = f'<div style="text-align: {ALIGNMENTS[action]}">\n\n{cleaned}\n\n</div>'
        else:
            updated = re.sub(r'^' + ALIGN_OPEN.pattern + r'\n\n|\n\n</div>$', '', value)
            updated = FORMAT_TAG.sub('', updated)
            updated = re.sub(r'(\*\*|~~)(.+?)\1|(?<!\*)\*([^*\n]+)\*', lambda m: m[2] or m[3], updated)
        if updated != value:
            # Formatting only rewrites wrappers and keeps embedded objects intact.
            self.formatting = True
            try:
                self.change(start,end,updated)
            finally:
                self.formatting = False
        else:
            self.render()
        self.focus_set()

    def style_markup(self, source):
        if self.mode == 2:
            return source
        active = []
        previous = 0
        output = list(source)
        def index(offset):
            return f'1.0 + {offset} chars'

        for match in FORMAT_TAG.finditer(source):
            token = match[0].lower()
            alignment = ALIGN_OPEN.fullmatch(token)
            name = token.strip('</>').split()[0]
            if name == 'p' or name == 'div' and not (alignment or any(n == 'div' for n, _ in active)):
                continue
            if active and match.start() > previous:
                start, end = index(previous), index(match.start())
                kinds = {n for n, _ in active}
                for name_tag, style in active:
                    if style:
                        self.tag_add('align_'+style,start,end)
                    elif name_tag in ('u','s','sup','sub'):
                        self.tag_add('fmt_'+name_tag,start,end)
                appearance = ('strong' in kinds, 'em' in kinds, bool(kinds & {'sup','sub'}))
                if any(appearance):
                    tag = self.format_fonts.get(appearance)
                    if not tag:
                        from tkinter import font
                        face = font.Font(root=self,font=self.cget('font')).actual()
                        bold, italic, small = appearance
                        tag = 'fmt_font_' + str(len(self.format_fonts))
                        self.tag_configure(tag,font=(face['family'],max(1,face['size']-2*small),
                                                    'bold' if bold else 'normal','italic' if italic else 'roman'))
                        self.format_fonts[appearance] = tag
                        self.tag_raise('sel')
                    self.tag_add(tag,start,end)
            if token.startswith('</'):
                for i in range(len(active)-1,-1,-1):
                    if active[i][0] == name:
                        del active[i]
                        break
            else:
                active.append((name, alignment[1] if alignment else None))
            start, end = index(match.start()), index(match.end())
            editing = self.mode == 1 and self.compare(start,'<=','insert') and self.compare('insert','<',end)
            if not editing:
                self.tag_add('hidden',start,end)
            if name == 'div':
                self.tag_add('hidden',start,index(match.end()+1))
            output[match.start():match.end()] = ' '*len(token)
            previous = match.end()
        return ''.join(output)

    def edit_in_place(self, args, *, move_caret=False):
        """Let Tk move existing tags and embedded objects with a local edit."""
        if self.pending or self.view_y is not None or self.formatting:
            return False
        operation = args[0]
        if operation == 'insert' and len(args) == 3:
            start = end = self.index(args[1])
            value = args[2]
        elif operation == 'delete' and len(args) in (2, 3):
            start = self.index(args[1])
            end = self.index(args[2] if len(args) == 3 else start + ' +1 chars')
            value = ''
        elif operation == 'replace' and len(args) == 4:
            start, end, value = self.index(args[1]), self.index(args[2]), args[3]
        else:
            return False
        first, last = int(start.split('.')[0]), int(end.split('.')[0])
        if last-first not in (0, 1, 2) or self.compare(end, '>', 'end-1c'):
            return False
        if '\r' in value or ('\n' in value and value not in ('\n', '\n\n')):
            return False
        if any(n in self.rich_lines for n in range(first, last+1)):
            return False
        old = self.get(f'{first}.0', f'{last}.end')
        new = self.get(f'{first}.0', start) + value + self.get(end, f'{last}.end')
        delta = first + value.count('\n') - last
        code = next(((a,b) for a,b in self.blocks if a <= last and b >= first), None)
        if code:
            if not (code[0] < first <= last < code[1]):
                return False
            if delta and code[1] > int(self.index('end-1c').split('.')[0]):
                return False  # Unclosed fence: the final content row is also the bottom edge.
            if any(FENCE.match(s) for s in (old+'\n'+new).split('\n')):
                return False
        elif '\x60' in old+new and any(FENCE.match(s) for s in (old+'\n'+new).split('\n')):
            return False
        elif re.search(r'[<>$~]|\\[()\[\]]|!\[', mask_inline_code(old+'\n'+new)):
            # A delimiter can change the interpretation of distant rows.
            return False
        if move_caret:
            # A paragraph break/merge can bypass the widget proxy entirely.
            self.outline.close()
            self.paragraph_drag.cancel()
            self.edit_separator()
        self.tk.call(self.native, *args)
        if move_caret:
            self.mark_set('insert', f'{start} + {len(value)} chars')
            self.edit_separator()
        if delta:
            self.shift_rows(first, delta)
        if delta or last != first or HEADING.match(old) or HEADING.match(new):
            self.outline.edited(first, last, new, delta, bool(code))
        if max(len(old), len(new)) >= LONG_LINE:
            self.tag_remove('layout_segment', f'{first}.0', f'{last+delta+1}.0')
            for n, line in enumerate(new.split('\n'), first):
                self.segment_line(n, line)
        if code and self.mode != 2:
            opening, closing = code
            if delta or start.endswith('.0'):
                self.style_code_body(opening, closing+delta)
            self.dirty_blocks.add(opening)
            if self.highlight_job is not None:
                self.after_cancel(self.highlight_job)
            self.highlight_job = self.after(85, self.highlight_changes)
        elif self.mode != 2 and (delta or last != first or '\x60' in old+new or start.endswith('.0') or not old or not new or
                                 HEADING.match(old) or HEADING.match(new)):
            self.restyle_paragraphs(first, last+delta)
        if delta or code:
            self.queue_gutter()
        if move_caret:
            self.reveal_insert()
        self.schedule_caret()
        if self.on_edit:
            self.on_edit()
        return True

    def segment_line(self, n, line):
        """Break long Tk text runs for width measurement, without changing wrapping or source."""
        if len(line) < LONG_LINE:
            return
        # Alternating ranges of a tag with no visual properties bound the amount
        # of text that Tk needs to measure at each wrapped display line.
        # Numeric Tk columns are UTF-16 units on Windows. Never split a surrogate pair.
        if line.isascii():
            stops = [f'{n}.{i}' for i in range(0, len(line), 128)]
        else:
            stops = [f'{n}.0 + {i} chars' for i in range(0, len(line), 128)]
        if len(stops) % 2:
            stops.append(f'{n}.end')
        self.tag_add('layout_segment', *stops)

    def shift_rows(self, row, delta):
        """Only metadata uses absolute source rows. Tk maintains the actual spans."""
        def shift(n):
            return n+delta if n > row else n

        def index(pos):
            n, column = pos.split('.')
            return f'{shift(int(n))}.{column}'

        self.blocks = [(shift(a), shift(b)) for a,b in self.blocks]
        self.code_tools.collapsed = {shift(n) for n in self.code_tools.collapsed}
        self.link_lines = [(shift(a), shift(b)) for a,b in self.link_lines]
        self.math_ranges = [(index(a), index(b), block) for a,b,block in self.math_ranges]
        self.rich_lines = {shift(n) for n in self.rich_lines}
        self.dirty_blocks = {shift(n) for n in self.dirty_blocks}
        if self.mode != 2:
            self.code_rows = {n: n-a for a,b in self.blocks for n in range(a+1,b)}
            self.edges = {shift(n): [(index(pos), top, color) for pos,top,color in edges]
                          for n,edges in self.edges.items()}

    def restyle_paragraphs(self, first, last):
        # A run of empty Markdown lines alternates between spacing and editable rows.
        total = int(self.index('end-1c').split('.')[0])
        active = int(self.index('insert').split('.')[0])
        start = first
        while start > 1 and not self.get(f'{start-1}.0', f'{start-1}.end'):
            start -= 1
        stop = last
        while stop < total and not self.get(f'{stop+1}.0', f'{stop+1}.end'):
            stop += 1
        self.tag_remove('paragraph', f'{start}.0', f'{stop+2}.0')
        self.tag_remove('hidden', f'{start}.0', f'{stop+1}.0')
        self.tag_remove('gap', f'{start}.0', f'{stop+1}.0')
        for tag in ('marker','h1','h2','h3','h4','h5','h6','inline_code','inline_cjk','inline_paragraph'):
            self.tag_remove(tag, f'{first}.0', f'{last+1}.0')
        empty_run = 0
        for n in range(start, stop+1):
            line = self.get(f'{n}.0', f'{n}.end')
            empty_run = 0 if line else empty_run+1
            self.style_prose(n, line, empty_run, active, total)
            if '\x60' in line:
                mask_inline_code(line, self.style_inline, n)

    def style_inline(self, row, line, left, right, size):
        def point(offset):
            return f'{row}.0 + {offset} chars'

        if self.mode == 1 and self.compare(point(left), '<=', 'insert') and self.compare('insert', '<', point(right)):
            return
        if not size:  # A literal backtick escaped in prose.
            self.tag_add('hidden', point(left), point(left+1))
            return
        a, b = left+size, right-size
        if line[a] == line[b-1] == ' ' and line[a:b].strip(' '):
            a += 1
            b -= 1
        if 'paragraph' in self.tag_names(f'{row}.0'):
            self.tag_add('inline_paragraph',f'{row}.0',f'{row+1}.0')
        self.tag_add('hidden', point(left), point(a), point(b), point(right))
        self.tag_add('inline_code', point(a), point(b))
        for match in CODE_CJK.finditer(line, a, b):
            self.tag_add('inline_cjk', point(match.start()), point(match.end()))

    def style_prose(self, n, line, empty_run, active, total):
        if self.mode == 2:
            return
        start, end = f'{n}.0', f'{n+1}.0'
        editing = self.mode == 1 and n == active
        heading = HEADING.match(line)
        if heading:
            self.tag_add('h'+str(len(heading[1])), start, end)
            self.tag_add('marker' if editing else 'hidden', start, f'{n}.{heading.end()}')
        elif not line and not editing:
            if self.mode == 0 and empty_run % 2 and n != active and 1 < n < total:
                self.tag_add('hidden', start, end)
                self.tag_add('paragraph', end, f'{n+2}.0')
            elif self.mode != 0:
                self.tag_add('gap', start, end)

    def style_code_body(self, first, last):
        start, stop = f'{first+1}.0', f'{last}.0'
        self.tag_add('code', start, stop)
        self.tag_remove('code_top', start, stop)
        self.tag_remove('code_bottom', start, stop)
        self.tag_add('code_top', start, f'{first+2}.0')
        self.tag_add('code_bottom', f'{last-1}.0', stop)

    def highlight_changes(self):
        self.highlight_job = None
        for first,last in self.blocks:
            if first not in self.dirty_blocks:
                continue
            for style in CODE_COLORS:
                self.tag_remove('syntax_'+style, f'{first+1}.0', f'{last}.0')
            self.tag_remove('code_cjk', f'{first+1}.0', f'{last}.0')
            info = FENCE.match(self.get(f'{first}.0', f'{first}.end'))[2].strip().split()
            snippet = self.get(f'{first+1}.0', f'{last-1}.end')
            self.highlight_code(first, info, snippet)
            self.code_tools.highlight(first, last)
        self.dirty_blocks.clear()

    def highlight_code(self, first, info, snippet):
        if not snippet.isascii():
            spans = [f'{row}.0 + {pos} chars'
                     for row, line in enumerate(snippet.split('\n'), first+1)
                     for match in CODE_CJK.finditer(line) for pos in match.span()]
            if spans:
                self.tag_add('code_cjk', *spans)
        language = info[0].lower() if info else ''
        for style, spans in code_colors(language, snippet).items():
            indices = [f'{first+1+row}.0 + {col} chars' for row, col in spans]
            self.tag_add('syntax_'+style, *indices)

    def code_bounds(self, index):
        row = int(self.index(index).split('.')[0])
        for first, last in self.blocks:
            if first > row:
                break
            if row > last:
                continue
            final = int(self.index('end-1c').split('.')[0])
            if self.mode == 2:
                return f'{first}.0', self.index(f'{min(last, final)}.end')
            if first == final:
                end = self.index(f'{first}.end')
                return end, end
            start = f'{first+1}.0'
            return start, self.index(f'{last-1}.end') if last > first+1 else start

    def clamp_code_index(self, index, bounds):
        low,high = bounds
        if self.compare(index,'<',low):
            return low
        if self.compare(index,'>',high):
            return high
        return self.index(index)

    def code_selection(self, start, end):
        """Clamp selections started in code and expand selections entering it."""
        start, end = self.index(start), self.index(end)
        anchor = self.tk.call('tk::TextAnchor', self._w)
        if anchor not in self.mark_names():
            return start, end
        bounds = self.code_bounds(anchor)
        if bounds:
            return self.clamp_code_index(start,bounds),self.clamp_code_index(end,bounds)
        for first,last in self.blocks:
            block_start,block_end = f'{first}.0',self.index(f'{last}.end')
            if self.compare(start, '<', block_end) and self.compare(end, '>', block_start):
                if self.compare(start, '>', block_start):
                    start = block_start
                if self.compare(end, '<', block_end):
                    end = block_end
        return start, end

    def normalize_code_selection(self):
        self.selection_job = None
        selected = self.tag_ranges('sel')
        if len(selected) != 2:
            return
        start, end = map(str, selected)
        anchor = self.tk.call('tk::TextAnchor', self._w)
        bounds = self.code_bounds(anchor) if anchor in self.mark_names() else None
        if bounds:
            caret = self.clamp_code_index('insert',bounds)
            if not self.compare('insert','==',caret):
                self.tk.call(self.native,'mark','set','insert',caret)
                self.see(caret)
                self.schedule_caret()
        limited = self.code_selection(start,end)
        if limited != (start,end):
            self.tk.call(self.native,'tag','remove','sel','1.0','end')
            self.tk.call(self.native,'tag','add','sel',*limited)

    def proxy(self, *args):
        if args[:3] == ('mark','set','insert') and self.drag_bounds:
            args = (*args[:3],self.clamp_code_index(args[3],self.drag_bounds))
        if args[:3] == ('tag','add','sel') and self.blocks:
            if self.drag_bounds:
                # Native double/triple clicks and Shift-click also go through here.
                # Clamp before Tk changes sel, including the final line's newline.
                args = (*args[:3], *(self.clamp_code_index(i, self.drag_bounds) for i in args[3:]))
            elif self.focus_get() is self and self.selection_job is None:
                # A selection from prose expands to whole blocks after Tk trims its tail.
                self.selection_job = self.after_idle(self.normalize_code_selection)
        edit = args[0] in ('insert', 'delete', 'replace')
        undo = args[:2] in (('edit','undo'), ('edit','redo'))
        if undo and not self.tk.call(self.native, 'edit', 'can' + args[1]):
            return ''
        if (edit or undo) and not self.loading:
            self.outline.close()
            self.paragraph_drag.cancel()
        if edit and not (self.loading or self.batch_edit) and self.edit_in_place(args):
            return ''
        if edit and self.mode == 0 and not self.loading and not self.formatting and self.touches_html(args):
            self.bell()
            return ''
        if edit or undo:
            self.remember_view()
            if self.photos and edit:
                args = list(args)
                count = len(args)-1 if args[0]=='delete' else 2 if args[0]=='replace' else 1
                for i in range(1, count+1):
                    args[i] = self.source_index(args[i])
            self.clear_photos()
        if undo:
            self.loading = True
        try:
            result = self.tk.call(self.native, *args)
        finally:
            if undo:
                self.loading = False
        if (edit or undo) and not (self.loading or self.batch_edit):
            # Restore rendered spans before Tk can repaint a source-only frame.
            self.render()
        elif edit or undo or (self.mode == 1 and not self.selecting
                              and args[:3] == ('mark','set','insert')):
            self.queue_render()
        if edit or undo or args[:3] == ('mark','set','insert'):
            self.schedule_caret()
        if (edit or undo) and not self.loading and self.on_edit:
            self.on_edit()
        return result

    def source_index(self, index):
        line = self.index(index).split('.')[0]
        column = self.tk.call('string', 'length', self.get(line+'.0', index))
        return f'{line}.{column}'

    def clear_photos(self):
        if not self.photos:
            return
        self.picture_resize.reset()
        self.remember_view()
        changed = self.edit_modified()
        self.configure(undo=False)
        for key, photo in self.photos:
            self.tk.call(self.native, 'delete', key)
        self.photos.clear()
        self.configure(undo=True)
        self.edit_modified(changed)

    def remember_view(self):
        """Keep the partially visible display line, even if it is a tall image."""
        if self.view_y is not None or self.loading or not self.winfo_ismapped():
            return
        top = self.index('@0,0')
        box = self.dlineinfo(top)
        if box:
            self.mark_set('view_anchor', top)
            self.mark_gravity('view_anchor', 'left')
            self.view_y = box[1]

    def restore_view(self):
        if self.view_y is None:
            return
        y, self.view_y = self.view_y, None
        box = self.dlineinfo('view_anchor')
        if not box:
            self.yview('view_anchor')
            box = self.dlineinfo('view_anchor')
        self.mark_unset('view_anchor')
        if box and box[1] != y:
            self.yview_scroll(box[1] - y, 'pixels')

    def reveal_insert(self):
        # bbox clips glyphs at the viewport edge. Use the entire display line.
        box = self.dlineinfo('insert')
        if not box:
            self.see('insert')
            return
        pad = sum(self.winfo_pixels(self.cget(k)) for k in ('pady','borderwidth','highlightthickness'))
        bottom = self.winfo_height() - pad
        if box[3] > bottom-pad:
            self.see('insert')
        elif box[1] < pad:
            self.yview_scroll(box[1]-pad, 'pixels')
        elif box[1]+box[3] > bottom:
            self.yview_scroll(box[1]+box[3]-bottom, 'pixels')

    def begin_selection(self, event, clicks=1):
        self.cancel_selection()
        self.selecting = True
        anchor = self.tk.call('tk::TextAnchor',self._w)
        hit = self.index(f'@{event.x},{event.y}')
        # Showing the active line's source can move the next line under a
        # stationary mouse between the two clicks. Keep the first click's gap.
        if (clicks > 1 and self.mode == 1 and not event.state & 1
                and anchor in self.mark_names() and self.compare(anchor, '==', anchor+' lineend')):
            hit = self.index(anchor)
        if event.state & 1:
            if not self.tag_ranges('sel') or anchor not in self.mark_names():
                self.mark_set(anchor, 'insert')
        self.drag_bounds = self.code_bounds(anchor if event.state & 1 else hit)
        if self.drag_bounds and self.selection_job is not None:
            self.after_cancel(self.selection_job)
            self.selection_job = None
        if event.state & 4:
            return
        end = self.index(hit+' lineend')
        if hit != end:
            # A zero-width hidden prefix can be hit at the exact left margin.
            if clicks == 1 and 'hidden' not in self.tag_names(hit):
                return
            start = self.index(hit+' linestart')
            if (self.tk.call(self.native, 'count', '-displayindices', start, end)
                    and (clicks == 1 or self.get(start, end).strip())):
                return
        # Tk treats the entire remaining width as one character. Clicking in
        # its right half must still land *before* the newline.
        box = self.bbox(end)
        if not box:
            return
        if event.state & 1:
            self.tk.call('tk::TextResetAnchor', self._w, hit)
            self.tk.setvar('::tk::Priv(selectMode)', 'char')
            self.select_to_line_end(anchor, end)
            return 'break'
        self.tk.call('tk::TextButton1', self._w, box[0]+1, box[1]+box[3]//2)
        if self.index('insert') != end:
            self.mark_set('insert', end)
            self.mark_set(anchor, 'insert')
        self.tag_remove('sel','1.0','end')
        if clicks > 1:
            # Native word selection skips hidden comments and embedded images
            # while scanning whitespace, potentially including the next block.
            stop = self.index(end+' +1 indices')
            limit = self.drag_bounds[1] if self.drag_bounds else 'end-1c'
            if self.compare(stop, '<=', limit):
                self.tag_add('sel', end, stop)
        return 'break'

    def select_to_line_end(self, anchor, end):
        # A line containing only hidden markup looks empty. Keep it outside
        # the selected newline in both directions of a drag.
        anchor = self.index(anchor)
        if self.drag_bounds:
            end = self.clamp_code_index(end, self.drag_bounds)
        elif self.mode == 0:
            forward = self.compare(anchor, '<', end)
            later = end if forward else anchor
            start = self.index(later+' linestart')
            if (start != later and self.compare(anchor if forward else end, '<', start)
                    and not self.tk.call(self.native, 'count', '-displayindices', start, later)):
                if forward:
                    end = start
                else:
                    anchor = start
        self.tk.setvar('::tk::Priv(mouseMoved)', 1)
        self.set_selection(anchor, end)

    def stop_drag_scroll(self, event=None):
        if self.drag_scroll_job is not None:
            self.after_cancel(self.drag_scroll_job)
            self.drag_scroll_job = None
        self.drag_pointer = None

    def cancel_selection(self, event=None):
        self.stop_drag_scroll()
        self.drag_bounds = self.drag_endpoint = None
        self.selecting = False

    def set_selection(self, anchor, target):
        """Apply resolved endpoints once, without clearing and repainting first."""
        first, last = (target, anchor) if self.compare(target, '<', anchor) else (anchor, target)
        native = self.native
        if first == last:
            self.tk.call(native, 'tag', 'remove', 'sel', '1.0', 'end')
        else:
            self.tk.call(native, 'tag', 'add', 'sel', first, last)
            self.tk.call(native, 'tag', 'remove', 'sel', '1.0', first)
            self.tk.call(native, 'tag', 'remove', 'sel', last, 'end')
        self.mark_set('insert', target)

    def select_code_key(self, event):
        """Resolve Shift navigation before Tk moves the caret or scrolls the page."""
        anchor = self.tk.call('tk::TextAnchor', self._w)
        starting = not self.tag_ranges('sel') or anchor not in self.mark_names()
        origin = self.index('insert' if starting else anchor)
        bounds = self.code_bounds(origin)
        if not bounds:
            return
        key = event.keysym
        ctrl = bool(event.state & 4)
        forward = key in ('Right', 'Down', 'End', 'Next')
        sign = 1 if forward else -1
        if key in ('Home', 'End'):
            target = bounds[int(forward)] if ctrl else 'insert display line' + ('end' if forward else 'start')
        elif key in ('Prior', 'Next'):
            box = self.dlineinfo('insert')
            lines = max(1, self.winfo_height() // max(1, box[3]) - 1) if box else 1
            target = f'insert {sign * lines:+d} displaylines'
        elif key in ('Up', 'Down'):
            if ctrl:
                target = self.tk.call('tk::TextNextPara' if forward else 'tk::TextPrevPara', self._w, 'insert')
            else:
                target = self.tk.call('tk::TextUpDownLine', self._w, sign)
        elif ctrl:
            target = (self.tk.call('tk::TextNextWord', self._w, 'insert') if forward else
                      self.tk.call('tk::TextPrevPos', self._w, 'insert', 'tcl_startOfPreviousWord'))
        else:
            target = f'insert {sign:+d} displayindices'
        target = self.clamp_code_index(target, bounds)
        if starting:
            self.mark_set(anchor, origin)
        if self.index('insert') != target:
            self.set_selection(self.clamp_code_index(origin, bounds), target)
            self.reveal_insert()
        return 'break'

    def select_all_code(self, event):
        bounds = self.code_bounds('insert')
        anchor = self.tk.call('tk::TextAnchor', self._w)
        if bounds:
            self.mark_set(anchor, bounds[0])
            self.set_selection(*bounds)
            return 'break'
        if self.blocks:
            self.mark_set(anchor, 'insert')

    def drag_code(self, event):
        if not self.drag_bounds:
            if (self.selecting and event.type == tk.EventType.Motion
                    and not event.state & 4 and 0 <= event.y < self.winfo_height()
                    and self.tk.getvar('::tk::Priv(selectMode)') == 'char'):
                return self.drag_from_prose(event)
            return
        if event.state & 4:  # Keep Ctrl-click's normal no-drag behavior.
            self.stop_drag_scroll()
            return 'break'
        self.drag_pointer = (event.x, event.y)
        self.update_code_drag()
        # Suppress both TextSelectTo and the unbounded TextAutoScan timer.
        return 'break'

    def drag_from_prose(self, event):
        """When dragging from outside, treat a code block as a single object."""
        hit = self.index(f'@{event.x},{event.y}')
        row = int(hit.split('.')[0])
        for first, last in self.blocks:
            if row < first:
                break
            if row <= last:
                anchor = self.index(self.tk.call('tk::TextAnchor', self._w))
                start = f'{first}.0'
                target = self.index(f'{last}.end') if self.compare(anchor, '<', start) else start
                if self.drag_endpoint != target or self.index('insert') != target:
                    # Tk otherwise ignores a drag that returns exactly to its origin.
                    self.tk.setvar('::tk::Priv(mouseMoved)', 1)
                    self.drag_endpoint = target
                    self.set_selection(anchor, target)
                return 'break'
        self.drag_endpoint = None
        if self.compare(hit, '==', hit+' lineend'):
            self.select_to_line_end(self.tk.call('tk::TextAnchor', self._w), hit)
            return 'break'

    def update_code_drag(self):
        x, y = self.drag_pointer
        low, high = self.drag_bounds
        height = self.winfo_height()
        direction = -1 if y < 0 else 1 if y >= height else 0
        if direction:
            edge = 'linestart' if direction < 0 else 'lineend'
            gap = self.index(f'@0,{0 if direction < 0 else height} display {edge}')
        else:
            hit = self.index(f'@{x},{y}')
            gap = hit if self.compare(hit, '==', hit+' lineend') else self.tk.call('tk::TextClosestGap', self._w, x, y)
        target = self.clamp_code_index(gap, self.drag_bounds)
        moved = target != self.drag_endpoint
        if moved:
            self.drag_endpoint = target
            if self.tk.getvar('::tk::Priv(selectMode)') == 'char':
                anchor = self.tk.call('tk::TextAnchor', self._w)
                origin = self.clamp_code_index(anchor, self.drag_bounds)
                self.set_selection(origin, target)
            else:
                # Keep native word/line expansion, with the proxy guarding its writes.
                self.tk.call('tk::TextSelectTo', self._w, x, y)
        limit = low if direction < 0 else high
        if not direction or target == limit:
            if moved and direction and target == limit:
                self.reveal_insert()
            self.stop_drag_scroll()
        elif self.drag_scroll_job is None:
            self.drag_scroll_job = self.after(35, self.scroll_code_drag)

    def scroll_code_drag(self):
        self.drag_scroll_job = None
        if not self.drag_bounds or not self.drag_pointer:
            return
        _, y = self.drag_pointer
        distance = y if y < 0 else y-self.winfo_height()+1
        step = min(self.winfo_pixels('18p'), abs(distance)+6)
        self.yview_scroll(-step if y < 0 else step, 'pixels')
        self.update_code_drag()

    def end_selection(self, event):
        was_code = self.drag_bounds is not None
        self.cancel_selection()
        if not was_code:
            self.click(event)
        if self.mode == 1:
            self.queue_render()

    def queue_render(self):
        if self.pending:
            self.after_cancel(self.pending)
        self.pending = self.after_idle(self.render)

    def click(self, event):
        if self.mode == 2 or self.tag_ranges('sel'):
            return
        index = self.index(f'@{event.x},{event.y}')
        for key, photo in self.photos:
            if self.compare(index, '==', key):
                if self.mode == 1:
                    self.mark_set('insert', key + ' +2 indices')
                else:
                    offset = len(self.get('1.0', key))
                    pos = self.source_index(key)
                    self.sync()
                    for left,right in html_ranges(self.get('1.0','end-1c')):
                        if left <= offset < right:
                            self.tag_add('sel', f'1.0 + {left} chars', f'1.0 + {right} chars')
                            return
                    for start,end,block in self.math_ranges:
                        if start == pos:
                            self.math_dialog(start,end,block,True)
                            return
                break

    def render(self, draw=True):
        self.remember_view()
        try:
            long_rows = self._render(draw)
            if draw and self.winfo_ismapped() and self.winfo_width() > 100:
                # Tk otherwise repeatedly measures partial wraps of huge lines in
                # idle callbacks while the user is already scrolling or typing.
                for row in long_rows:
                    self.tk.call(self.native, 'count', '-update', '-ypixels',
                                 f'{row}.0', f'{row+1}.0')
        finally:
            if draw:
                self.restore_view()
                self.line_ends.queue()

    def _render(self, draw):
        if self.highlight_job is not None:
            self.after_cancel(self.highlight_job)
            self.highlight_job = None
        self.dirty_blocks.clear()
        if self.pending:
            self.after_cancel(self.pending)
        self.pending = None
        self.schedule_caret()
        self.clear_photos()
        for tag in self.tag_names():
            if tag != 'sel':
                self.tag_remove(tag, '1.0', 'end')
        draw = draw and self.mode != 2
        cursor = int(self.index('insert').split('.')[0]) if self.mode == 1 else -1
        raw_source = self.get('1.0', 'end-1c')
        lines = raw_source.split('\n')
        long_rows = []
        starts = [0] + [m.end() for m in re.finditer('\n', raw_source)]

        def point(offset):
            row = bisect_right(starts, offset)-1
            return self.index(f'{row+1}.0 + {offset-starts[row]} chars')

        # A plain-looking row may be inside a multi-line HTML element.
        self.rich_lines = set()
        if self.mode == 0 and '<' in raw_source:
            for left, right in html_ranges(raw_source):
                self.rich_lines.update(range(bisect_right(starts, left), bisect_right(starts, right-1)+1))
        self.edges = {}
        self.code_rows = {}
        self.blocks = []
        fence = None
        plain = lines.copy()
        empty_run = 0
        active_line = int(self.index('insert').split('.')[0])
        for n, line in enumerate(lines, 1):
            self.segment_line(n, line)
            if len(line) >= 8192:
                long_rows.append(n)
            empty_run = empty_run + 1 if not line else 0
            start, end = f'{n}.0', f'{n+1}.0'
            match = FENCE.match(line)
            if fence or match:
                plain[n-1] = ' ' * len(line)
                if not fence:
                    fence = (n, match[1])
                    self.tag_add('marker', start, end)
                elif match and match[1].startswith(fence[1]) and not match[2].strip():
                    self.blocks.append((fence[0], n))
                    self.tag_add('marker', start, end)
                    if not fence[0] <= cursor <= n:
                        opening = FENCE.match(lines[fence[0]-1])
                        label = opening[2].strip()
                        stop = f'{fence[0]}.{opening.end(1)}' if label or self.mode == 0 else f'{fence[0]+1}.0'
                        self.tag_add('hidden', f'{fence[0]}.0', stop)
                        self.tag_add('hidden', start, f'{n}.end')
                    fence = None
                continue
            self.style_prose(n, line, empty_run, active_line, len(lines))
        if fence:
            self.blocks.append((fence[0], len(lines)+1))
        if self.mode != 2:
            for first, last in self.blocks:
                self.tag_add('code', f'{first}.0', f'{last+1}.0')
                self.tag_add('language', f'{first}.0', f'{first+1}.0')
                if last <= first+1:
                    continue
                self.style_code_body(first, last)
                info = FENCE.match(lines[first-1])[2].strip().split()
                header = self.mode == 0 or bool(info) or first <= cursor <= last
                top = first if header else first+1
                bottom = min(last,len(lines))
                self.edges.setdefault(top,[]).append((f'{top}.0',True,CONTROL if header else self.code_bg))
                self.edges.setdefault(bottom,[]).append((f'{bottom}.end',False,self.code_bg))
                for number in range(first+1,last):
                    self.code_rows[number] = number-first
                self.highlight_code(first, info, '\n'.join(lines[first:last-1]))
                self.code_tools.highlight(first, last)
        self.code_tools.apply_folds()
        self.math_ranges = []
        source = mask_inline_code('\n'.join(plain), self.style_inline if self.mode != 2 else None)
        images = []
        comment_rows = set()
        self.link_lines = []
        def link(match):
            raw = match[0]
            if raw.startswith('<!--'):
                first = bisect_right(starts, match.start())
                last = bisect_right(starts, match.end()-1)
                comment_rows.update(range(first+1, last+1))
                return raw
            if not raw.lower().startswith('<a'):
                return raw
            anchor = BeautifulSoup(raw, 'html.parser').a
            if not anchor or not anchor.has_attr('download') or not anchor.get('href'):
                return raw
            try:
                name = unquote(urlsplit(anchor['href']).path.rsplit('/',1)[-1])
            except ValueError:
                return raw
            start, end = point(match.start()), point(match.end())
            self.link_lines.append((int(start.split('.')[0]), int(end.split('.')[0])))
            if draw and not (self.mode == 1 and self.compare(start,'<','insert') and self.compare('insert','<',end)):
                picture = download_label(name[:255], round(self.winfo_fpixels('1i')))
                images.append((start,end,picture,False))
            return re.sub(r'[^\n]', ' ', raw)
        source = LINK.sub(link, source)
        cache = {}
        resizable = {}
        def badge(match):
            raw = match[0]
            markdown = raw.startswith('!')
            if not markdown and not raw.startswith('<'):
                return raw
            is_image = markdown or re.match(r'<img\b', raw, re.I)
            if not is_image and self.mode != 0:
                return raw
            start, end = point(match.start()), point(match.end())
            self.link_lines.append((int(start.split('.')[0]), int(end.split('.')[0])))
            editing = self.mode == 1 and self.compare(start,'<','insert') and self.compare('insert','<',end)
            if raw.startswith('<!--') and self.mode == 0:
                self.tag_add('hidden', start, end)
                return re.sub(r'[^\n]', ' ', raw)
            if draw and not editing:
                if is_image:
                    style = ''
                    if markdown:
                        src = match['url'].strip('<>')
                    else:
                        img = BeautifulSoup(raw, 'html.parser').img
                        src = img.get('src','') if img else ''
                        style = img.get('style','') if img else ''
                    picture, available = self.picture(src, cache, style)
                    if available:
                        resizable[start] = raw_source[match.start():match.end()]
                else:
                    picture = download_label('HTML',round(self.winfo_fpixels('1i')), '')
                images.append((start,end,picture,False))
            return re.sub(r'[^\n]', ' ', raw)
        source = self.style_markup(source)
        source = ASSETS.sub(badge, source)
        if draw:
            self.picture_cache = cache
        math_images = {}
        dpi = round(self.winfo_fpixels('1i'))
        for match in MATH.finditer(source):
            if not match.lastindex:
                continue
            start, end = point(match.start()), point(match.end())
            block = match.lastindex <= 2
            self.math_ranges.append((start, end, block))
            self.tag_add('math', start, end)
            if block:
                self.tag_add('block', start, end)
            if self.mode == 1 and self.compare(start,'<','insert') and self.compare('insert','<',end):
                continue
            if not draw:
                continue
            from PIL import ImageTk
            key = (match[match.lastindex], dpi, block)
            photo = math_images.get(key) or self.formula_cache.get(key)
            if photo is None:
                picture = formula(*key)
                if picture is None and self.mode == 0:
                    picture = download_label('公式 · 点击编辑', dpi, '')
                if picture is None:
                    continue
                photo = ImageTk.PhotoImage(picture, master=self)
            math_images[key] = photo
            images.append((start,end,photo,block))
        if draw:
            self.formula_cache = math_images
        for first, last in self.link_lines:
            self.rich_lines.update(range(first, last+1))
        for start, end, _ in self.math_ranges:
            self.rich_lines.update(range(int(start.split('.')[0]), int(end.split('.')[0])+1))
        self.rich_lines.update(comment_rows)
        self.outline.reset(plain, self.math_ranges, comment_rows)
        if self.mode == 2:
            self.queue_gutter()
            for tag in self.tag_names():
                if tag not in ('sel', 'layout_segment'):
                    self.tag_remove(tag, '1.0', 'end')
            return long_rows
        if images:
            from PIL import ImageTk
            changed = self.edit_modified()
            self.configure(undo=False)
            images.sort(key=lambda row: tuple(map(int, row[0].split("."))))
            for start,end,picture,block in reversed(images):
                photo = picture if isinstance(picture, ImageTk.PhotoImage) else ImageTk.PhotoImage(picture, master=self)
                paragraph = 'paragraph' in self.tag_names(start)
                self.tag_add('hidden',start,end)
                key = self.image_create(start, image=photo, padx=2)
                if start in resizable:
                    self.picture_resize.targets[key] = resizable[start], photo
                self.tag_remove('hidden',key,key+' +1 indices')
                if paragraph:
                    self.tag_add('paragraph',key,key+' +1 indices')
                if block:
                    self.tag_add('block',key,key+' +1 indices')
                self.photos.append((key, photo))
            self.configure(undo=True)
            self.edit_modified(changed)
        self.queue_gutter()
        return long_rows

    def sync(self):
        if self.pending:
            self.after_cancel(self.pending)
        self.render(draw=False)
        self.queue_render()
        return int(self.index('insert').split('.')[0])

    def change(self, start, end, value, offset=None):
        if offset is None and self.edit_in_place(('replace', start, end, value), move_caret=True):
            return 'break'
        start, end = self.source_index(start), self.source_index(end)
        self.clear_photos()
        self.edit_separator()
        # Defer painting until the caret has reached its final source position.
        self.batch_edit = True
        try:
            self.replace(start, end, value)
        finally:
            self.batch_edit = False
        self.mark_set('insert', f'{start} + {len(value) if offset is None else offset} chars')
        self.render()
        self.edit_separator()
        self.reveal_insert()
        return 'break'

    def type_text(self, value):
        selection = self.tag_ranges('sel')
        return self.change(*(selection or ('insert','insert')), value)

    def heading(self, level):
        n = self.sync()
        start = f'{n}.0'
        line = self.get(start,f'{n}.end')
        prefix = HEADING.match(line)
        old = prefix.end() if prefix else 0
        marker = '#' * level + ' ' if level else ''
        offset = len(self.get(start,'insert'))
        return self.change(start,f'{n}.{old}',marker,len(marker)+max(0,offset-old))

    def math_dialog(self, start, end, block, existing=False):
        start, end = self.index(start), self.index(end)
        raw = self.get(start,end)
        if existing:
            size = 2 if raw.startswith(('$$',r'\[',r'\(')) else 1
            left, value, right = raw[:size], raw[size:-size], raw[-size:]
        else:
            left, right = ('$$\n','\n$$') if block else ('$','$')
            value = HEADING.sub('',raw) if block else raw
        editor = self.winfo_toplevel()
        dialog = tk.Toplevel(editor)
        dialog.withdraw()
        dialog.transient(editor)
        dialog.title('编辑 LaTeX 公式')
        field = tk.Text(dialog, width=54, height=7, undo=True, wrap='word',
                        bg=BG, fg=TEXT, insertbackground='white', font=('Consolas',12))
        field.pack(fill='both',expand=True,padx=12,pady=12)
        field.insert('1.0', value)
        field.edit_reset()
        field.edit_modified(False)
        from PIL import ImageTk
        dpi = round(self.winfo_fpixels('1i'))
        preview = tk.Canvas(dialog, background=PANEL, highlightthickness=0,
                            width=1, height=round(dpi*1.25))
        preview.pack(fill='x',padx=12)
        preview_job = None

        def stop_preview(event=None):
            nonlocal preview_job
            if preview_job is not None:
                preview.after_cancel(preview_job)
                preview_job = None

        def paint_preview(event=None):
            stop_preview()
            expr = field.get('1.0','end-1c')
            picture = formula(expr, dpi, block) if expr.strip() else None
            w, h = preview.winfo_width(), preview.winfo_height()
            preview.delete('all')
            preview.photo = None
            if picture is None:
                hint = '暂时无法预览，请检查公式或命令。仍可保存原文。' if expr.strip() else '在上方输入 LaTeX 公式'
                preview.create_text(w//2,h//2,text=hint,fill='#efbf78' if expr.strip() else MUTED,
                                    width=max(1,w-20), justify='center')
                return
            if picture.width > w-16 or picture.height > h-12:
                picture = picture.copy()
                picture.thumbnail((max(1,w-16),max(1,h-12)))
            preview.photo = ImageTk.PhotoImage(picture, master=dialog)
            preview.create_image(w//2,h//2,image=preview.photo)

        def schedule_preview(event):
            nonlocal preview_job
            if field.edit_modified():
                field.edit_modified(False)
                stop_preview()
                preview_job = preview.after(150,paint_preview)

        preview.bind('<Configure>',paint_preview)
        preview.bind('<Destroy>',stop_preview)
        field.bind('<<Modified>>',schedule_preview)
        footer = ttk.Frame(dialog,padding=10)
        footer.pack(fill='x')

        def apply(event=None):
            expr = field.get('1.0','end-1c')
            if not expr.strip():
                field.bell()
                return 'break'
            self.clear_photos()
            if not existing or expr != value:
                self.change(start,end,left+expr+right)
            else:
                self.render()
            dialog.destroy()
            self.focus_set()
            return 'break'

        ttk.Button(footer,text='取消',command=dialog.destroy).pack(side='left')
        confirm_text = '确认' if 'Ctrl+Enter' in editor.blacklist else '确认  Ctrl+Enter'
        ttk.Button(footer,text=confirm_text,command=apply).pack(side='right')
        if 'Ctrl+Enter' not in editor.blacklist:
            field.bind('<Control-Return>',apply)
        if 'Ctrl+F' not in editor.blacklist:
            field.bind('<Control-f>',apply)
        if not block:
            field.bind('<Return>',apply)
        dialog.bind('<Escape>',lambda e: dialog.destroy())
        editor.center_dialog(dialog)
        dialog.grab_set()
        field.focus_set()
        return 'break'

    def open_math(self, block):
        n = self.sync()
        for start,end,kind in self.math_ranges:
            if self.compare(start,'<=','insert') and self.compare('insert','<',end):
                return self.math_dialog(start,end,kind,True)
        span = (f'{n}.0',f'{n}.end') if block else self.tag_ranges('sel') or ('insert','insert')
        return self.math_dialog(*span,block)

    def display_math(self, event):
        if self.mode == 0:
            return self.open_math(True)
        n = self.sync()
        for start,end,block in self.math_ranges:
            if block and self.compare(start,'<=','insert') and self.compare('insert','<=',end):
                self.mark_set('insert',end)
                return 'break'
        line = HEADING.sub('', self.get(f'{n}.0',f'{n}.end'))
        return self.change(f'{n}.0',f'{n}.end','$$\n'+line+'\n$$',3+len(line))

    def inline_math(self, event):
        if self.mode == 0:
            return self.open_math(False)
        self.sync()
        for start,end,block in self.math_ranges:
            if self.compare(start,'<','insert') and self.compare('insert','<',end):
                self.mark_set('insert',end)
                return 'break'
        if self.get('insert-1c','insert+1c') == '$$':
            self.mark_set('insert','insert+1c')
            return 'break'
        self.type_text('$$')
        self.mark_set('insert','insert-1c')
        return 'break'

    def code(self, event):
        n = self.sync()
        for first,last in self.blocks:
            if first <= n <= last:
                self.mark_set('insert',f'{last}.end')
                return self.type_text('\n\n')
        prefix = '\n\n' if self.get(f'{n}.0',f'{n}.end') else ''
        ticks = chr(96)*3
        return self.change(f'{n}.end',f'{n}.end',prefix+ticks+'\n\n'+ticks,len(prefix)+4)

    def backspace(self, event):
        if self.code_tools.erase_pair():
            return 'break'
        if not self.tag_ranges('sel') and self.compare('insert', '==', 'insert linestart'):
            for first, last in reversed(self.blocks):
                if last >= int(self.index('insert').split('.')[0]):
                    continue
                between = self.get(f'{last}.end','insert')
                if not between.strip():
                    return self.change(f'{first}.0', 'insert', '')
                break
        return self.merge_paragraph(event)

    def merge_paragraph(self, event):
        if self.mode == 2 or self.tag_ranges('sel'):
            return
        start = self.index('insert linestart')
        if not self.compare('insert', '==', start) or self.get('insert -2 chars', 'insert') != '\n\n':
            return
        line = int(start.split('.')[0])
        if any(first <= line <= last for first, last in self.blocks):
            return
        return self.change('insert -2 chars', 'insert', '')

    def enter(self, event):
        if self.pending:
            self.render()
        n = int(self.index('insert').split('.')[0])
        for first,last in self.blocks:
            if first <= n < last:
                return self.code_tools.enter()
        if hasattr(self, 'writing_tools') and self.writing_tools.enter(event):
            return 'break'
        if n in self.rich_lines:
            position = tuple(map(int, self.source_index('insert').split('.')))
            for start,end,block in self.math_ranges:
                if tuple(map(int, start.split('.'))) < position < tuple(map(int, end.split('.'))):
                    self.clear_photos()
                    self.mark_set('insert',end)
                    break
        return self.type_text('\n\n')
