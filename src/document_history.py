"""Local, per-document checkpoints and the editor's version browser."""
import datetime as dt
import difflib
import filecmp
import gzip
import hashlib
import json
import re
import shutil
import time
import tkinter as tk
import zlib
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from tkinter import messagebox, ttk

import yaml

from editor_theme import BG, PANEL, SELECTED, TEXT
from engine.core import read
from frontmatter_form import metadata_mode, mod_fields, split_source, update_fields
from engine.formatting import preserve_asset_links


LABELS = {
    'auto': '自动保存前', 'save': '手动保存前', 'restore': '恢复前',
    'draft': '本地草稿', 'conflict': '冲突副本', 'keep': '留存草稿',
}
VERSION = re.compile(r'(\d{8}-\d{6}-\d{6})-([a-z]+)\.md\.gz')


@contextmanager
def atomic_file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    out = NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(out.name)
    try:
        with out:
            yield out
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def path_key(path):
    return hashlib.sha256(path.as_posix().casefold().encode()).hexdigest()


class History:
    limit = 60

    def __init__(self, project, path, *, untitled=False):
        self.project = project
        # Keep existing keys so the original collection does not lose its history.
        legacy = project / 'src/content'
        if path.is_relative_to(legacy):
            key = path_key(path.relative_to(legacy))
        else:
            key = 'project-' + path_key(path.relative_to(project))
        self.root = (project / '_editor_backups' / 'untitled' / path.stem if untitled else
                     project / '_editor_backups' / 'history' / key)
        self.hashes = {}

    def check(self, path):
        if path.resolve() != path or not path.is_relative_to(self.root):
            raise ValueError('历史版本目录或文件路径异常')
        return path

    def entries(self):
        files = self.check(self.root).glob('*.md.gz')
        return sorted((p for p in files if VERSION.fullmatch(p.name)), reverse=True)

    @staticmethod
    def name(path):
        stamp, kind = VERSION.fullmatch(path.name).groups()
        timestamp = dt.datetime.strptime(stamp, '%Y%m%d-%H%M%S-%f')
        return timestamp.strftime('%Y/%m/%d  %H:%M:%S') + '   ' + LABELS.get(kind, '备份')

    def read(self, path):
        try:
            with gzip.open(self.check(path), 'rt', encoding='utf8', newline='') as f:
                return f.read()
        except (EOFError, gzip.BadGzipFile, zlib.error) as exc:
            raise ValueError('此版本已损坏，请选择其他版本') from exc

    def record(self, source, kind):
        entries = self.entries()
        if entries:
            try:
                if (VERSION.fullmatch(entries[0].name)[2] == kind
                        and self.read(entries[0]) == source):
                    return
            except (ValueError, OSError):
                pass  # A bad checkpoint shouldn't disable all future checkpoints.
        stamp = dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        path = self.check(self.root / f'{stamp}-{kind}.md.gz')
        with atomic_file(path) as f:
            f.write(gzip.compress(source.encode('utf8'), compresslevel=2))
        for old in entries[self.limit-1:]:
            self.check(old).unlink(missing_ok=True)

    def pending(self):
        entries = self.entries()
        if entries and VERSION.fullmatch(entries[0].name)[2] in ('draft', 'conflict'):
            return entries[0]

    def dismiss(self):
        entry = self.pending()
        if entry:
            stamp = VERSION.fullmatch(entry.name)[1]
            self.check(entry).rename(entry.with_name(stamp + '-keep.md.gz'))

    def resource_key(self, target, legacy):
        # Keep old snapshots readable while supporting project-relative resources.
        if target.is_relative_to(legacy):
            return path_key(target.relative_to(legacy))
        return 'project-' + path_key(target.relative_to(self.project))

    def image_path(self, target):
        return self.check(self.root / 'images' / self.resource_key(target, self.project / 'public/Picture'))

    def protect(self, target, source):
        # Only keep pictures that may disappear on exit or on explicit deletion.
        # Repeated drafts reuse the file reserved for this monotonic image number.
        destination = self.image_path(target)
        if destination == source or destination.exists():
            return
        with source.open('rb') as src, atomic_file(destination) as dst:
            shutil.copyfileobj(src, dst)

    def download_index(self, source):
        digest = hashlib.sha256(source.encode('utf8')).hexdigest()
        return self.check(self.root / 'downloads' / (digest + '.json'))

    def archive_downloads(self, source, assets):
        # Drafts with successive edits share a single immutable copy of a large file.
        index = {}
        for target in assets.references(source, downloads=True) & assets.downloads.keys():
            path = assets.downloads[target]
            if path not in self.hashes:
                with path.open('rb') as f:
                    self.hashes[path] = hashlib.file_digest(f, 'sha256').hexdigest()
            digest = self.hashes[path]
            blob = self.check(self.root / 'downloads' / digest)
            if not blob.exists():
                with path.open('rb') as f, atomic_file(blob) as out:
                    shutil.copyfileobj(f, out)
            index[self.resource_key(target, assets.public)] = digest
        if index:
            with atomic_file(self.download_index(source)) as out:
                out.write(json.dumps(index).encode())

    def restored_downloads(self, source, updated, assets):
        path = self.download_index(source)
        if not path.exists():
            return {}
        index = json.loads(path.read_text(encoding='utf8'))
        result = {}
        for target in assets.references(updated, downloads=True):
            digest = index.get(self.resource_key(target, assets.public))
            if digest is None:
                continue
            if not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest):
                raise ValueError('草稿附件索引损坏')
            blob = self.check(self.root / 'downloads' / digest)
            if not blob.is_file():
                raise ValueError('草稿附件缺失：' + target.name)
            existing = assets.downloads.get(target, target)
            if existing.exists() and not filecmp.cmp(existing, blob, shallow=False):
                raise ValueError('草稿中的同名附件内容不同：' + target.name)
            result[target] = blob
        return result

    def checkpoint(self, source, kind, assets):
        if getattr(assets, 'downloads', None):
            self.archive_downloads(source, assets)
        if assets.staged:
            wanted = assets.references(source)
            for target in wanted & assets.staged.keys():
                if not target.exists():
                    self.protect(target, assets.staged[target])
        self.record(source, kind)

    def prepare_restore(self, source, current, assets):
        # Keep the live status, dates and resource directories, even across a publish.
        mode = metadata_mode(assets.editor)
        old, _, body = split_source(source, mode)
        live, front, _ = split_source(current, mode)
        if mode == 'blog':
            for key in ('imageDir', 'downloadDir'):
                body = preserve_asset_links(body, key, old.get(key), live.get(key))
        body = body.replace('\r\n', '\n')
        staged = {}
        for target in assets.references(front + body):
            if not target.exists() and target not in assets.staged:
                copy = self.image_path(target)
                if copy.is_file():
                    staged[target] = copy
        return body, staged


class WritingSession:
    """Only real edits start a timer. Redrawing embedded objects must not save."""
    pause_ms = 3000
    max_ms = 30000

    def __init__(self, editor, toolbar, *, untitled=False):
        self.editor = editor
        self.text = editor.body_editor
        self.retarget(editor.document_path, untitled=untitled)
        self.job = self.started = None
        self.reviewing = False
        self.wrote_draft = False
        self.enabled = editor.auto_save
        self.text.on_edit = self.changed
        self.text.bind('<Destroy>', self.cancel, add='+')
        self.history_button = ttk.Button(toolbar, text='历史版本', command=lambda: show_history(self))
        self.history_button.pack(side='right', padx=6)
        ttk.Checkbutton(toolbar, text='自动保存草稿', variable=self.enabled,
                        command=self.changed).pack(side='right', padx=4)
        self.status = ttk.Label(toolbar)
        self.status.pack(side='right', padx=6)

    def retarget(self, path, *, untitled=False):
        self.path, self.untitled = path, untitled
        self.history = History(self.editor.document_context.project, path, untitled=untitled)

    def restore_draft(self):
        try:
            pending = self.history.pending()
            if not pending:
                raise ValueError('未找到本地草稿')
            source = self.history.read(pending)
            assets = self.text.assets
            body, staged = self.history.prepare_restore(source, self.editor.document_original, assets)
            downloads = self.history.restored_downloads(source, self.editor.document_front + body, assets)
            assets.staged.update(staged)
            assets.downloads.update(downloads)
            self.text.change('1.0', 'end-1c', body, offset=0)
            self.wrote_draft = True
        except (OSError, ValueError, yaml.YAMLError) as error:
            messagebox.showerror('未能恢复草稿', str(error), parent=self.editor)

    def cancel(self, event=None):
        if self.job is not None:
            self.text.after_cancel(self.job)
        self.job = self.started = None

    def loaded(self):
        self.cancel()
        self.reviewing = False
        self.wrote_draft = False
        self.status.configure(text='首次保存时选择位置' if self.untitled else '已保存')
        try:
            draft = self.history.pending()
            if draft and self.history.read(draft) != self.editor.document_original:
                self.status.configure(text='历史中有本地草稿')
        except (OSError, ValueError):
            self.status.configure(text='无法读取历史版本')

    def changed(self):
        started = self.started
        self.cancel()
        if not self.text.edit_modified():
            self.reviewing = False
            if self.wrote_draft:
                try:
                    self.history.dismiss()
                    self.wrote_draft = False
                except (OSError, ValueError):
                    self.status.configure(text='历史中有本地草稿')
                    return
            self.status.configure(text='首次保存时选择位置' if self.untitled else '已保存')
            return
        self.status.configure(text='恢复待保存' if self.reviewing else '未保存')
        if self.enabled.get():
            now = time.monotonic()
            self.started = started or now
            delay = max(0, min(self.pause_ms, self.max_ms-int((now-self.started)*1000)))
            self.job = self.text.after(delay, self.autosave)

    def autosave(self):
        self.job = None
        if not self.enabled.get() or not self.text.edit_modified():
            self.started = None
            return
        # Closing prompts, history preview and formula entry have a modal grab.
        if (self.editor.grab_current() is not None or self.text.selecting or
                self.text.paragraph_drag.origin is not None or self.text.picture_resize.drag is not None):
            self.job = self.text.after(500, self.autosave)
            return
        self.save_draft()

    def current_document(self):
        newline = '\r\n' if '\r\n' in self.editor.document_original else '\n'
        body = self.text.get('1.0', 'end-1c').replace('\r\n', '\n').replace('\n', newline)
        front = self.editor.document_front
        if front and body and not front.endswith('\n'):
            front += newline
        return front + body

    def source_changed(self):
        if self.untitled:
            return False
        return (self.path.resolve() != self.path or not self.path.is_file()
                or read(self.path) != self.editor.document_original)

    def save_draft(self):
        """Checkpoints are independent of the source file and its saved state."""
        self.cancel()
        try:
            updated = self.current_document()
            if updated == self.editor.document_original:
                if self.wrote_draft:
                    self.history.dismiss()
                    self.wrote_draft = False
                self.status.configure(text='正文未变')
                return True
            try:
                conflict = self.source_changed()
            except (OSError, UnicodeError):
                # Even a locked or unreadable article must not prevent recovery.
                conflict = True
            self.history.checkpoint(updated, 'conflict' if conflict else 'draft', self.text.assets)
            self.wrote_draft = True
            self.status.configure(text='源文件异常 · 已存副本' if conflict else
                                  dt.datetime.now().strftime('草稿已保存 %H:%M'))
            return True
        except (OSError, ValueError, yaml.YAMLError):
            self.status.configure(text='草稿保存失败')
            return False

    def save(self):
        """Commit only in response to an explicit save or confirmation."""
        if self.untitled:
            return self.editor.save_as()
        self.cancel()
        original = self.editor.document_original
        assets = self.text.assets
        updated = original
        try:
            updated = self.current_document() if self.text.edit_modified() else original
            new_front = self.editor.document_front
            reload_text = False
            if metadata_mode(self.editor) == 'mod':
                # A document opened without metadata can acquire a literal header
                # in the text widget. Don't put a second copy above it on save.
                fields, new_front, _ = split_source(updated, 'mod')
                checked = mod_fields(self.editor, self.path, fields, 'save')
                if checked != fields:
                    updated = update_fields(updated, checked)
                    new_front = split_source(updated, 'mod')[1]
                reload_text = ((checked != fields or self.editor.document_front != new_front) and
                               updated[len(new_front):].replace('\r\n', '\n') != self.text.get('1.0', 'end-1c'))
            if self.source_changed():
                if updated != original:
                    self.history.checkpoint(updated, 'conflict', assets)
                    self.wrote_draft = True
                    self.status.configure(text='文件已变更 · 已存副本')
                messagebox.showerror('未覆盖文件', '文件已在外部修改。请重新打开核对，未写入的修改可在历史版本中查看。', parent=self.editor)
                return False
            if updated != original:
                wanted, removed = assets.changes(updated)
                # Archive the outgoing text before committing any public file.
                for target in removed:
                    self.history.protect(target, target)
                self.history.record(original, 'save')
                assets.save(updated, (wanted, removed))
                self.editor.document_original = updated
                if reload_text:
                    assets.resolved.clear()
                    self.editor.load_body(self.path, original=updated)
                elif new_front != self.editor.document_front:
                    self.editor.document_front = new_front
                    assets.resolved.clear()
                self.text.edit_separator()
            elif self.wrote_draft:
                self.history.dismiss()
            self.reviewing = False
            self.wrote_draft = False
            self.text.edit_modified(False)
            self.status.configure(text='源文件已保存')
            return True
        except (OSError, ValueError, yaml.YAMLError) as error:
            message = '保存失败 · 请手动保存'
            if updated != original:
                try:
                    self.history.checkpoint(updated, 'draft', assets)
                    self.wrote_draft = True
                    message = '写入失败 · 已存草稿'
                except (OSError, ValueError, yaml.YAMLError):
                    pass
            self.status.configure(text=message)
            messagebox.showerror('无法保存', str(error), parent=self.editor)
            return False

    def restore_version(self, source):
        current = self.current_document()
        assets = self.text.assets
        body, staged = self.history.prepare_restore(source, current, assets)
        downloads = self.history.restored_downloads(source, self.editor.document_front + body, assets)
        if downloads:
            assets.downloads.update(downloads)
        if body == self.text.get('1.0', 'end-1c'):
            return
        self.history.checkpoint(current, 'restore', assets)
        assets.staged.update(staged)
        self.reviewing = True
        self.text.tag_remove('sel', '1.0', 'end')
        self.text.change('1.0', 'end-1c', body, offset=0)
        self.text.yview('1.0')
        self.text.focus_set()


def show_history(session):
    editor = session.editor
    history = session.history
    try:
        current = session.current_document()
        files = history.entries()
    except (ValueError, OSError) as error:
        messagebox.showerror('无法读取历史版本', str(error), parent=editor)
        return
    window = tk.Toplevel(editor)
    window.withdraw()
    window.transient(editor)
    window.title('历史版本 · ' + editor.document_path.name)
    frame = ttk.Frame(window, padding=14)
    frame.pack(fill='both', expand=True)
    frame.columnconfigure(1, weight=1)
    frame.rowconfigure(1, weight=1)
    ttk.Label(frame, text=f'历史版本   {len(files)}', font=('Microsoft YaHei UI', 12, 'bold')).grid(
        row=0, column=0, sticky='w', pady=(0,10))
    info = ttk.Label(frame, style='Muted.TLabel')
    info.grid(row=0, column=1, sticky='w', padx=14)
    left = ttk.Frame(frame)
    left.grid(row=1, column=0, sticky='ns')
    versions = tk.Listbox(left, width=32, height=16, exportselection=False, activestyle='none',
                          selectbackground=SELECTED, selectforeground=TEXT,
                          background=PANEL, foreground=TEXT, borderwidth=0, highlightthickness=0)
    recent = [current]
    versions.insert('end', '  当前编辑区')
    if current != editor.document_original:
        recent.append(editor.document_original)
        versions.insert('end', '  上次保存的正文')
    for entry in files:
        versions.insert('end', '  ' + history.name(entry))
    bar = ttk.Scrollbar(left, command=versions.yview)
    versions.configure(yscrollcommand=bar.set)
    bar.pack(side='right', fill='y')
    versions.pack(side='left', fill='y')
    right = ttk.Frame(frame)
    right.grid(row=1, column=1, sticky='nsew', padx=(14,0))
    preview = tk.Text(right, background=BG, foreground=TEXT, wrap='word', padx=12, pady=10,
                      spacing3=4, width=53, height=19, font=('Microsoft YaHei UI', 10))
    bar = ttk.Scrollbar(right, command=preview.yview)
    preview.configure(yscrollcommand=bar.set)
    bar.pack(side='right', fill='y')
    preview.pack(fill='both', expand=True)
    tools = ttk.Frame(frame)
    footer = ttk.Frame(frame)
    footer.grid(row=2, columnspan=2, sticky='ew', pady=(12,0))
    ttk.Label(footer, style='Muted.TLabel', text='仅恢复正文，保留当前文章信息。核对后点保存写入文件。').pack(side='left')
    chosen = None
    mode = metadata_mode(editor)
    base = split_source(current, mode)[2].replace('\r\n', '\n')
    base_name = '当前编辑区'
    compare = tk.BooleanVar(window, value=False)
    preview.tag_configure('removed', background='#371b21', foreground='#ffacab')
    preview.tag_configure('added', background='#103223', foreground='#99e3b1')

    def select(event=None):
        nonlocal chosen
        selected = versions.curselection()
        if not selected:
            return
        i = selected[0]
        chosen = None
        try:
            source = recent[i] if i < len(recent) else history.read(files[i-len(recent)])
            body = split_source(source, mode)[2].replace('\r\n','\n')
            info.configure(text=f'Markdown 原文   ·   {len(body)} 字符' if files or len(recent)>1 else '首次保存修改后，这里会留下旧版正文。')
            if i and source != current:
                chosen = source
        except (ValueError, OSError, yaml.YAMLError) as error:
            body = str(error)
            info.configure(text='无法预览这个版本')
        restore.configure(state='normal' if chosen is not None else 'disabled')
        preview.configure(state='normal')
        preview.delete('1.0', 'end')
        if compare.get() and (chosen is not None or i == 0):
            # Read the selected version as the old side, the reference as the new side.
            before, after = body.splitlines(), base.splitlines()
            added = removed = 0
            for op, a, b, c, d in difflib.SequenceMatcher(None, before, after).get_opcodes():
                if op == 'equal':
                    preview.insert('end', ''.join('  ' + line + '\n' for line in before[a:b]))
                if op in ('delete', 'replace'):
                    removed += b-a
                    preview.insert('end', ''.join('− ' + line + '\n' for line in before[a:b]), 'removed')
                if op in ('insert', 'replace'):
                    added += d-c
                    preview.insert('end', ''.join('+ ' + line + '\n' for line in after[c:d]), 'added')
            info.configure(text=f'所选版本 → {base_name}   +{added}   −{removed}')
        else:
            preview.insert('1.0', body)
        preview.yview('1.0')
        preview.configure(state='disabled')

    def apply():
        if chosen is None:
            return
        try:
            session.restore_version(chosen)
        except (ValueError, OSError, yaml.YAMLError) as error:
            messagebox.showerror('未恢复', str(error), parent=window)
            return
        window.destroy()
        editor.body_editor.focus_set()

    def pin():
        nonlocal base, base_name
        if not versions.curselection():
            return
        i = versions.curselection()[0]
        if i and chosen is None:
            return
        base = split_source(chosen or current, mode)[2].replace('\r\n', '\n')
        base_name = versions.get(i).strip()
        compare.set(True)
        select()

    tools.grid(row=3, columnspan=2, sticky='ew', pady=(6,0))
    ttk.Checkbutton(tools, text='对比差异', variable=compare, command=select).pack(side='left')
    ttk.Button(tools, text='将所选版本设为对比目标', command=pin).pack(side='left', padx=8)
    restore = ttk.Button(footer, text='恢复到编辑区', command=apply)
    restore.pack(side='right')
    ttk.Button(footer, text='关闭', command=window.destroy).pack(side='right', padx=8)
    versions.bind('<<ListboxSelect>>', select)
    window.bind('<Escape>', lambda _: window.destroy())
    initial = 1 if versions.size() > 1 else 0
    versions.selection_set(initial)
    versions.activate(initial)
    select()
    editor.center_dialog(window)
    window.grab_set()
    versions.focus_set()
    return window
