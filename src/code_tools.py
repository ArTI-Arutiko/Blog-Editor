"""Code fence controls, editing helpers and Expressive Code annotations."""
import re
import tkinter as tk
from tkinter import ttk
from editor_theme import CONTROL, HOVER, MUTED, TEXT, readable

TITLE = re.compile(r"""(?<!\S)title=(?:"([^"\n]*)"|'([^'\n]*)')""")
HIGHLIGHTS = re.compile(r'(?<!\S)\{(\d+(?:-\d+)?(?:\s*,\s*\d+(?:-\d+)?)*)\}')
LANGUAGE = re.compile(r'^[\w+#.-]+$')
LANGUAGES = ('python', 'javascript', 'typescript', 'java', 'cpp', 'c', 'csharp', 'bash',
             'powershell', 'sql', 'json', 'yaml', 'html', 'css', 'rust', 'go', 'text')
PAIRS = {'(': ')', '[': ']', '{': '}', '"': '"', "'": "'"}


def parse_header(line):
    from body_editor import FENCE
    match = FENCE.match(line)
    fence, rest = line[:match.end(1)], match[2].strip()
    title = TITLE.search(rest)
    ranges = HIGHLIGHTS.search(rest)
    rest = HIGHLIGHTS.sub('', TITLE.sub('', rest)).strip()
    language = rest.split()[0] if rest and LANGUAGE.fullmatch(rest.split()[0]) else ''
    return (fence, language, (title[1] or title[2] or '') if title else '',
            ranges[1] if ranges else '', rest[len(language):].strip())


def line_ranges(value):
    if not value:
        return []
    result = []
    for item in value.split(','):
        a, _, b = item.partition('-')
        start, end = int(a), int(b or a)
        if start < 1 or start > end:
            raise ValueError
        result.append((start, end))
    return result


class CodeTools:
    def __init__(self, text):
        self.text = text
        self.bars = []
        self.collapsed = set()
        mark = '#253529' if readable('#ffffff', text.code_bg) == '#ffffff' else '#d3f4d9'
        text.tag_configure('code_mark', background=mark)
        text.tag_lower('code_mark', 'sel')
        text.tag_configure('code_fold', elide=True)
        text.bind('<KeyPress>', self.pair, add='+')
        for key in ('Tab', 'Shift-Tab'):
            text.bind(f'<{key}>', self.indent, add='+')

    def block(self):
        row = int(self.text.index('insert').split('.')[0])
        return next(((a,b) for a,b in self.text.blocks if a < row < b), None)

    def pair(self, event):
        ch = event.char
        if (not ch or event.state & 0x2000c or (ch not in PAIRS and ch not in PAIRS.values())
                or not self.block()):
            return
        t = self.text
        sel = t.tag_ranges('sel')
        after = t.get('insert', 'insert +1c')
        if not sel and after == ch and ch in PAIRS.values():
            t.mark_set('insert', 'insert +1c')
            return 'break'
        if ch not in PAIRS:
            return
        if sel:
            a, b = self.block()
            if t.compare(sel[0], '<', f'{a+1}.0') or t.compare(sel[1], '>', f'{b-1}.end'):
                return
            value = t.get(*sel)
            t.tag_remove('sel', '1.0', 'end')
            return t.change(*sel, ch+value+PAIRS[ch])
        if after and not after.isspace() and after not in PAIRS.values():
            return
        return t.change('insert', 'insert', ch + PAIRS[ch], 1)

    def erase_pair(self):
        t = self.text
        if not t.tag_ranges('sel') and self.block():
            previous = t.get('insert -1c', 'insert')
            if PAIRS.get(previous) == t.get('insert', 'insert +1c'):
                return t.change('insert -1c', 'insert +1c', '')

    def enter(self):
        t = self.text
        line = t.get('insert linestart', 'insert')
        whitespace = re.match(r'[ \t]*', line)[0]
        indent = '\t' if whitespace.startswith('\t') else '    '
        end = line.rstrip()[-1:]
        if end in ('[', '(', '{', ':'):
            first = '\n' + whitespace + indent
            if PAIRS.get(end) == t.get('insert', 'insert +1c') and not t.tag_ranges('sel'):
                return t.change('insert', 'insert', first + '\n' + whitespace, len(first))
            return t.type_text(first)
        return t.type_text('\n' + whitespace)

    def indent(self, event):
        t = self.text
        selection = t.tag_ranges('sel')
        start, stop = selection or ('insert','insert')
        i, j = (int(t.index(x).split('.')[0]) for x in (start, stop))
        if i != j and t.index(stop).endswith('.0'):
            j -= 1
        if not any(a < i <= j < b for a,b in t.blocks):
            return
        back = bool(event.state & 1)
        if not selection and not back:
            return t.type_text('    ')
        left, right = f'{i}.0', f'{j}.end'
        lines = t.get(left, right).split('\n')
        result = '\n'.join(re.sub(r'^(?:\t| {1,4})', '', s) if back else '    '+s for s in lines)
        if result != '\n'.join(lines):
            old = int(t.index('insert').split('.')[1])
            t.tag_remove('sel', '1.0','end')
            t.change(left, right, result)
            if selection:
                t.tag_add('sel', left, right)
            else:
                t.mark_set('insert', f'{i}.{max(0,old+len(result)-len(lines[0]))}')
        return 'break'

    def highlight(self, first, last):
        t = self.text
        t.tag_remove('code_mark', f'{first}.0', f'{last}.0')
        try:
            for a,b in line_ranges(parse_header(t.get(f'{first}.0',f'{first}.end'))[3]):
                if a < last-first:
                    t.tag_add('code_mark', f'{first+a}.0', f'{min(last,first+b+1)}.0')
        except (ValueError, AttributeError):
            pass

    def apply_folds(self):
        t = self.text
        self.collapsed.intersection_update(a for a,b in t.blocks)
        if t.mode == 0:
            for a,b in t.blocks:
                if a in self.collapsed:
                    t.tag_add('code_fold', f'{a+1}.0', f'{b}.end')

    def toggle(self, a, b):
        t = self.text
        if a in self.collapsed:
            self.collapsed.remove(a)
        else:
            self.collapsed.add(a)
            if t.compare('insert','>',f'{a}.end') and t.compare('insert','<=',f'{b}.end'):
                t.mark_set('insert', f'{b}.end')
        t.render()
        t.focus_set()

    def copy(self, a, b, button):
        t = self.text
        value = t.get(f'{a+1}.0', f'{b-1}.end') if b > a+1 else ''
        t.clipboard_clear()
        t.clipboard_append(value)
        button.configure(text='已复制')
        button.after(1200, lambda: button.configure(text='复制'))

    def configure(self, a):
        t = self.text
        owner = t.winfo_toplevel()
        original = t.get(f'{a}.0',f'{a}.end')
        fence, language, title, highlight, extra = parse_header(original)
        popup = tk.Toplevel(owner)
        popup.withdraw()
        popup.title('代码块设置')
        popup.transient(owner)
        box = ttk.Frame(popup, padding=16)
        box.pack(fill='both', expand=True)
        fields = []
        for i, (key, value) in enumerate((('语言',language), ('标题',title), ('高亮行',highlight))):
            ttk.Label(box, text=key).grid(row=i, column=0, sticky='w', padx=(0,12))
            field = ttk.Combobox(box, values=LANGUAGES, width=30) if not i else ttk.Entry(box, width=32)
            field.insert(0, value)
            field.grid(row=i,column=1,pady=5,sticky='ew')
            fields.append(field)
        hint = ttk.Label(box,text='高亮行示例  1,3-5,9',style='Muted.TLabel')
        hint.grid(row=3,columnspan=2,pady=6)

        def save(*_):
            lang, caption, numbers = [w.get().strip() for w in fields]
            numbers = numbers.replace(' ','').replace('，',',')
            try:
                if numbers and not HIGHLIGHTS.fullmatch('{'+numbers+'}'):
                    raise ValueError
                line_ranges(numbers)
            except ValueError:
                hint.configure(text='请填写有效的行号，例如 1,3-5')
                return
            if lang and not LANGUAGE.fullmatch(lang):
                hint.configure(text='请填写语言标识，如 python')
                return
            if '"' in caption or chr(96) in caption:
                hint.configure(text='标题中请使用中文引号，避免反引号')
                return
            info = ' '.join(filter(None, [lang or ('text' if caption or numbers else ''),
                             f'title="{caption}"' if caption else '', '{'+numbers+'}' if numbers else '', extra]))
            popup.destroy()
            if fence+info != original:
                t.change(f'{a}.0',f'{a}.end',fence+info,0)
            t.focus_set()
            return 'break'

        ttk.Button(box, text='确定', command=save).grid(row=4,column=1,sticky='e')
        ttk.Button(box, text='取消', command=popup.destroy).grid(row=4,column=0)
        popup.bind('<Escape>',lambda _: popup.destroy())
        popup.bind('<Return>',save)
        owner.center_dialog(popup)
        popup.grab_set()
        fields[0].focus_set()
        return popup

    def make_bar(self):
        t = self.text
        bar = tk.Frame(t, bg=CONTROL, borderwidth=0)
        def button(label, action, side):
            b = tk.Button(bar,text=label,command=action,fg=TEXT,bg=CONTROL,relief='flat',
                          activebackground=HOVER,activeforeground=TEXT,bd=0,padx=6,pady=0,
                          cursor='hand2',takefocus=False)
            b.pack(side=side,fill='y')
            return b
        bar.toggle = button('▾',lambda: self.toggle(*bar.block),'left')
        bar.copy = button('复制',lambda: self.copy(*bar.block,bar.copy),'right')
        bar.language = button('',lambda: self.configure(bar.block[0]),'left')
        bar.caption = tk.Label(bar,bg=CONTROL,fg=MUTED,anchor='w')
        bar.caption.pack(side='left',fill='both',expand=True,padx=5)
        for widget in bar.winfo_children():
            widget.bind('<MouseWheel>', t.wheel)
        self.bars.append(bar)
        return bar

    def draw(self, first, last, inset, padding):
        t = self.text
        used = 0
        for a,b in (t.blocks if t.mode == 0 else []):
            if a < first or a > last:
                continue
            box = t.dlineinfo(f'{a}.0')
            if not box or box[3] < 2 or box[1] < padding:
                continue
            line = t.get(f'{a}.0',f'{a}.end')
            if not line.lstrip().startswith(('~~~', chr(96)*3)):
                continue
            bar = self.bars[used] if used < len(self.bars) else self.make_bar()
            used += 1
            bar.block = (a,b)
            folded = a in self.collapsed
            if getattr(bar,'last', None) != (line,folded):
                bar.last = (line,folded)
                _, lang, title, _, _ = parse_header(line)
                bar.language.configure(text=(lang or '纯文本') + '  ▾')
                bar.caption.configure(text=title)
                bar.toggle.configure(text='▸' if folded else '▾')
            bar.place(x=inset+5,y=box[1],width=max(1,t.winfo_width()-2*inset-10),
                      height=box[3],bordermode='outside')
        for bar in self.bars[used:]:
            bar.place_forget()
