"""A hover outline over the right margin of a Markdown editor."""
from bisect import bisect_right
from html import unescape
import re
import tkinter as tk
from tkinter import font

from editor_theme import ACCENT, BG, BORDER, HOVER, MUTED, PANEL, SCROLL, TEXT


HEADING = re.compile(r'^ {0,3}(#{1,6})[ \t]+')


def heading(line):
    match = HEADING.match(line)
    if not match:
        return None
    title = re.sub(r'[ \t]+#+[ \t]*$', '', line[match.end():])
    title = re.sub(r'<!--.*?-->|</?[a-zA-Z][^>]*>', '', title)
    title = re.sub(r'!?\[([^\]]*)\]\([^)]*\)', r'\1', title)
    title = re.sub(r'(\*\*|__|\x60|~~)(.+?)\1', r'\2', title)
    title = re.sub(r'\\([\\*_\x60\[\]#])', r'\1', title)
    return len(match[1]), unescape(' '.join(title.split())) or '未命名标题'


def hierarchy(items):
    """Use real parent levels, so an article starting at ### has no empty indent."""
    stack, parents, depths = [], {}, {}
    for row, (level, _) in items.items():
        while stack and stack[-1][1] >= level:
            stack.pop()
        if stack:
            parents[row] = stack[-1][0]
        depths[row] = len(stack)
        stack.append((row, level))
    return parents, depths


class ArticleOutline:
    def __init__(self, text):
        self.text = text
        self.scale = text.winfo_fpixels('1i') / 96
        self.normal = font.Font(root=text, family='Microsoft YaHei UI', size=10)
        self.bold = font.Font(root=text, family='Microsoft YaHei UI', size=10, weight='bold')
        self.header = self.px(45)
        self.row_height = max(self.px(31), self.normal.metrics('linespace') + self.px(8))
        self.items = {}
        self.rows = []
        self.folded = set()
        self.parents, self.depths = {}, {}
        self.branches = set()
        self.visible = []
        self.active = self.hover = self.jump_anchor = None
        self.offset = self.remainder = 0
        self.expanded = False
        self.timer = self.scroll_job = None
        self.thumb = self.drag = None
        self.labels = {}
        # A sibling of Text stays above its embedded images and code gutter.
        self.canvas = c = tk.Canvas(text.frame, bd=0, highlightthickness=0,
                                    background=BG, takefocus=False, cursor='hand2')
        c.bind('<Enter>', self.enter)
        c.bind('<Leave>', self.leave)
        c.bind('<Motion>', self.motion)
        c.bind('<ButtonPress-1>', self.press)
        c.bind('<B1-Motion>', self.drag_thumb)
        c.bind('<ButtonRelease-1>', self.release)
        c.bind('<MouseWheel>', self.wheel)
        c.bind('<Configure>', self.resize)
        text.bind('<Configure>', self.place, add='+')
        text.bind('<Escape>', self.close, add='+')
        text.bind('<ButtonPress-1>', self.close, add='+')
        self.place()

    def px(self, value):
        return round(self.scale * value)

    def reset(self, lines, math_ranges, comment_rows):
        """Reuse the renderer's lines with code fences already blanked out."""
        skip = comment_rows.copy()
        for start, end, block in math_ranges:
            if block:
                skip.update(range(int(start.split('.')[0])+1, int(end.split('.')[0])+1))
        items = {}
        for row, line in enumerate(lines, 1):
            if row in skip or '#' not in line[:4]:
                continue
            entry = heading(line)
            if entry:
                items[row] = entry
        self.set_items(items)

    def edited(self, first, last, new, delta, in_code):
        """Patch just the edited rows and shift subsequent destinations."""
        def shifted(row):
            return row+delta if row > last else row

        items = {shifted(r): item for r, item in self.items.items() if r < first or r > last}
        if not in_code:
            for row, line in enumerate(new.split('\n'), first):
                entry = heading(line)
                if entry:
                    items[row] = entry
        self.folded = {shifted(r) for r in self.folded}
        self.set_items(dict(sorted(items.items())))

    def set_items(self, items):
        if items == self.items:
            return
        self.items = items
        self.rows = list(items)
        self.parents, self.depths = hierarchy(items)
        self.branches = set(self.parents.values())
        self.folded.intersection_update(self.branches)
        self.jump_anchor = self.hover = None
        self.labels.clear()
        self.filter_rows()
        self.queue_scroll()
        self.draw()

    def filter_rows(self):
        self.visible = []
        hidden = set()
        for row in self.rows:
            parent = self.parents.get(row)
            if parent in hidden or parent in self.folded:
                hidden.add(row)
            else:
                self.visible.append(row)

    def queue_scroll(self):
        if self.scroll_job is None:
            self.scroll_job = self.text.after_idle(self.track)

    def track(self):
        self.scroll_job = None
        top = self.text.index('@0,0')
        if self.jump_anchor and self.jump_anchor[0] == top:
            current = self.jump_anchor[1]
        else:
            self.jump_anchor = None
            row = int(self.text.index(f'@0,{self.px(18)}').split('.')[0])
            current = self.rows[max(0, bisect_right(self.rows, row)-1)] if self.rows else None
        if current != self.active:
            self.active = current
            self.follow()
            self.draw()

    def active_parent(self):
        row = current = self.active
        while current in self.parents:
            current = self.parents[current]
            if current in self.folded:
                row = current
        return row

    def follow(self):
        if not self.expanded or not self.visible:
            return
        current = self.active_parent()
        if current is None:
            return
        index = bisect_right(self.visible, current)-1
        y = index * self.row_height
        height = self.canvas.winfo_height() - self.header
        if y < self.offset or y+self.row_height > self.offset+height:
            self.offset = max(0, y-height//3)

    def place(self, event=None):
        width = self.text.winfo_width()
        if self.expanded:
            size = min(self.px(300), max(self.px(185), int(width*.34)), max(1, width-2))
        else:
            size = self.px(21)
        self.canvas.place(in_=self.text._w, relx=1, x=-1, y=1, anchor='ne',
                          width=size, relheight=1, height=-2, bordermode='outside')

    def resize(self, event):
        self.labels.clear()
        self.follow()
        self.draw()

    def cancel_timer(self):
        if self.timer is not None:
            self.text.after_cancel(self.timer)
            self.timer = None

    def enter(self, event):
        self.cancel_timer()
        if not self.expanded and not self.text.selecting and not event.state & 0x100:
            self.timer = self.text.after(120, self.open)

    def leave(self, event):
        self.cancel_timer()
        if self.expanded and self.drag is None:
            self.timer = self.text.after(180, self.close)

    def open(self):
        self.cancel_timer()
        if self.text.selecting or self.expanded:
            return
        self.expanded = True
        self.hover = None
        self.place()
        self.follow()
        self.draw()

    def close(self, event=None):
        self.cancel_timer()
        if self.expanded:
            self.expanded = False
            self.drag = self.hover = None
            self.place()
            self.draw()

    def cleanup(self):
        self.cancel_timer()
        if self.scroll_job is not None:
            self.text.after_cancel(self.scroll_job)
            self.scroll_job = None

    def hit(self, x, y):
        if y < self.header:
            return 'fold' if self.branches and x > self.canvas.winfo_width()-self.px(42) else None
        index = (y-self.header+self.offset)//self.row_height
        return self.visible[index] if 0 <= index < len(self.visible) else None

    def motion(self, event):
        if self.expanded:
            hit = self.hit(event.x, event.y)
            if hit != self.hover:
                self.hover = hit
                self.draw()

    def jump(self, row):
        text = self.text
        pos = f'{row}.0'
        match = HEADING.match(text.get(pos, f'{row}.end'))
        if not match:
            return
        text.tag_remove('sel', '1.0', 'end')
        text.mark_set('insert', f'{row}.{match.end()}')
        text.yview(pos)
        text.focus_set()
        self.jump_anchor = text.index('@0,0'), row
        self.queue_scroll()

    def press(self, event):
        if not self.expanded:
            self.open()
            return 'break'
        if self.thumb and event.y >= self.header and event.x >= self.canvas.winfo_width()-self.px(10):
            top, size, _ = self.thumb
            self.drag = event.y-top if top <= event.y <= top+size else size//2
            self.drag_thumb(event)
            return 'break'
        row = self.hit(event.x, event.y)
        if row == 'fold':
            self.folded = set() if self.folded else self.branches.copy()
            self.filter_rows()
            self.follow()
        elif row in self.branches and event.x <= self.indent(row)+self.px(8):
            self.folded.symmetric_difference_update({row})
            self.filter_rows()
        elif row is not None:
            self.jump(row)
        self.draw()
        return 'break'

    def drag_thumb(self, event):
        if self.drag is not None and self.thumb:
            _, size, maximum = self.thumb
            travel = max(1, self.canvas.winfo_height()-self.header-size)
            self.offset = round((event.y-self.header-self.drag)*maximum/travel)
            self.draw()

    def release(self, event):
        self.drag = None
        if not (0 <= event.x < self.canvas.winfo_width() and 0 <= event.y < self.canvas.winfo_height()):
            self.leave(event)

    def wheel(self, event):
        if not self.expanded:
            return self.text.wheel(event)
        self.remainder -= event.delta*self.row_height*2
        pixels = int(self.remainder/120)
        self.remainder -= pixels*120
        self.offset += pixels
        self.hover = None
        self.draw()
        return 'break'

    def indent(self, row):
        return self.px(17 + self.depths[row]*16)

    def label(self, row, available, face):
        key = (row, available, str(face))
        if key not in self.labels:
            title = self.items[row][1]
            if face.measure(title) > available:
                lo, hi = 0, len(title)
                while lo < hi:
                    mid = (lo+hi+1)//2
                    if face.measure(title[:mid]+'…') <= available:
                        lo = mid
                    else:
                        hi = mid-1
                title = title[:lo]+'…'
            self.labels[key] = title
        return self.labels[key]

    def draw_rail(self, width, height):
        c, p = self.canvas, self.px
        right = width-p(4)
        for y in (16, 21, 26):
            c.create_line(p(3), p(y), p(5), p(y), fill=MUTED, width=p(1.5))
            c.create_line(p(7), p(y), right, p(y), fill=MUTED, width=p(1.5))
        if not self.rows or height <= p(58):
            return
        count = min(len(self.rows), max(1, (height-p(58))//p(7)))
        pitch = min(p(22), (height-p(58))//count)
        active = max(0, bisect_right(self.rows, self.active or 0)-1)*count//len(self.rows)
        for i in range(count):
            row = self.rows[i*len(self.rows)//count]
            y = p(49)+i*pitch
            length = p(15 if i == active else max(5, 13-3*self.depths[row]))
            c.create_line(right-length, y, right, y, width=p(2 if i == active else 1.4),
                          fill=ACCENT if i == active else SCROLL)

    def draw(self):
        c, p = self.canvas, self.px
        w, h = c.winfo_width(), c.winfo_height()
        c.delete('all')
        if w < 2 or h < 2:
            return
        if not self.expanded:
            self.draw_rail(w, h)
            return
        available = max(1, h-self.header)
        total = len(self.visible)*self.row_height
        maximum = max(0, total-available)
        self.offset = min(maximum, max(0, self.offset))
        current = self.active_parent()
        first = self.offset//self.row_height
        for i in range(first, min(len(self.visible), first+available//self.row_height+2)):
            row = self.visible[i]
            x = self.indent(row)
            y = self.header+i*self.row_height-self.offset
            mid = y+self.row_height//2
            if row == self.hover or row == current:
                c.create_rectangle(1, y, w-p(8), y+self.row_height, outline='',
                                   fill=HOVER if row == self.hover else PANEL)
            if row == current:
                c.create_line(p(2), y+p(5), p(2), y+self.row_height-p(5), fill=ACCENT, width=p(2))
            if row in self.branches:
                r = p(4)
                if row in self.folded:
                    points = (x-r//2, mid-r, x+r//2, mid, x-r//2, mid+r)
                else:
                    points = (x-r, mid-r//2, x+r, mid-r//2, x, mid+r//2)
                c.create_polygon(*points, fill='#969696')
            face = self.bold if row == current else self.normal
            c.create_text(x+p(10), mid, text=self.label(row, w-x-p(25), face), font=face,
                          fill=TEXT if row in (current, self.hover) else MUTED, anchor='w')
        if not self.visible:
            c.create_text(p(18), self.header+p(16), text='暂无标题', font=self.normal, fill=MUTED, anchor='w')
        self.thumb = None
        if maximum:
            size = min(available, max(p(25), round(available*available/total)))
            top = self.header+round((available-size)*self.offset/maximum)
            self.thumb = (top, size, maximum)
            c.create_line(w-p(4), top+p(2), w-p(4), top+size-p(2), capstyle='round',
                          width=p(4), fill=SCROLL)
        # The header stays fixed while the body scrolls underneath.
        c.create_rectangle(0, 0, w, self.header, fill=BG, outline='')
        c.create_text(p(17), self.header//2, text='大纲', font=self.bold, fill=TEXT, anchor='w')
        if self.branches:
            x, y, r = w-p(22), self.header//2, p(5)
            sign = -1 if self.folded else 1
            for d in (-1, 1):
                base = y+d*r
                c.create_line(x-r, base, x, base-sign*d*p(3), x+r, base,
                              width=p(1.5), fill=TEXT if self.hover == 'fold' else MUTED)
        c.create_line(0, 0, 0, h, fill=BORDER, width=2)
        c.create_line(p(13), self.header-1, w-p(13), self.header-1, fill=BORDER)
