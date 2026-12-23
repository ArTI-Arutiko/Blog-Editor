"""Bridge between an editor tab and the selected snapshot's document callbacks."""
from pathlib import Path
import json
import queue
import threading
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from engine.core import split_markdown


def items(editor, kind):
    catalog = getattr(getattr(editor, 'mods', None), 'catalog', {})
    return [item for item in catalog.get('extensions', ()) if item['kind'] == kind]


def _payload(editor, **extra):
    ctx = getattr(editor, 'document_context', None)
    path = extra.pop('path', getattr(editor, 'document_path', None))
    project = getattr(ctx, 'project', None) or editor.settings.project
    articles = getattr(ctx, 'articles', None)
    if not articles:
        from editor_settings import article_root
        articles = article_root(project, editor.settings.article_dir)
    front = split_markdown(getattr(editor, 'document_front', '') or '')[0]
    data = dict(path=path, project=project, articles=articles, frontmatter=front, filename=path.name if path else '')
    data.update(extra)
    # YAML can contain dates. Convert only the snapshot sent across the process boundary.
    return json.loads(json.dumps(data, default=str, ensure_ascii=False))


class _Prompts:
    def __init__(self, events, cancel):
        self.events, self.cancel = events, cancel

    def check(self):
        if self.cancel.is_set():
            raise ValueError('已取消模组操作')

    def ask(self, message):
        response = queue.Queue()
        self.events.put(('ask', (message, response)))
        while True:
            self.check()
            try:
                return response.get(timeout=.1)
            except queue.Empty:
                pass

    def log(self, *_):
        pass


def _invoke(editor, item, payload, *, interactive=True):
    """Never open Tk dialogs in the preview worker. Only run the selected provider."""
    from mod_worker import run_extension
    store, catalog = editor.mods.store, editor.mods.catalog

    def call(context):
        if store.active() != catalog:
            raise ValueError('已安装模组发生变化，请重新打开编辑器。')
        return run_extension(store.folders(), catalog, item, payload, context=context)

    if not interactive or not isinstance(editor, tk.Misc):
        return call(None)

    events, cancel = queue.Queue(), threading.Event()
    prompts = _Prompts(events, cancel)
    parent = editor.grab_current() or editor
    dialog = tk.Toplevel(parent)
    dialog.withdraw()
    dialog.transient(parent)
    dialog.title(item['owner'])
    ttk.Label(dialog, text='正在运行  ' + item['label'], padding=16).pack()
    ttk.Button(dialog, text='取消', command=cancel.set).pack(pady=(0, 12))
    dialog.protocol('WM_DELETE_WINDOW', cancel.set)
    dialog.bind('<Escape>', lambda _: cancel.set())
    # Map the waiting window only for slow callbacks. The original grab is restored below.
    result = []
    def run():
        try:
            events.put(('result', call(prompts)))
        except Exception as error:
            events.put(('error', str(error)))

    def show():
        editor.center_dialog(dialog)
        dialog.grab_set()

    def poll():
        nonlocal timer
        try:
            kind, data = events.get_nowait()
        except queue.Empty:
            dialog.after(25, poll)
            return
        if kind == 'ask':
            if timer:
                dialog.after_cancel(timer)
                timer = None
            if not dialog.winfo_viewable():
                show()
            message, reply = data
            answer = simpledialog.askstring(item['label'], message, parent=dialog)
            if answer is None:
                cancel.set()
            reply.put(answer)
            dialog.after(25, poll)
            return
        if timer:
            dialog.after_cancel(timer)
        result.append((kind, data))
        dialog.destroy()

    timer = dialog.after(450, show)
    # Block editing the target tab for this single transaction without blocking the Tk loop.
    old_focus = editor.focus_get()
    old_grab = editor.grab_current()
    try:
        dialog.grab_set()
        threading.Thread(target=run, daemon=True).start()
        dialog.after(25, poll)
        editor.wait_window(dialog)
    finally:
        cancel.set()
        if old_grab and old_grab.winfo_exists():
            old_grab.grab_set()
        if old_focus and old_focus.winfo_exists():
            old_focus.focus_set()
    if not result or result[0][0] == 'error':
        detail = result[0][1] if result else '窗口已关闭'
        raise ValueError(f'{item["owner"]} · {item["label"]}\n{detail}')
    return result[0][1]


def asset_override(editor, name, default, **values):
    item = next((it for it in items(editor, 'import') if it['name'] == name), None)
    if not item:
        return default
    file = values.get('file')
    if file is not None and not isinstance(file, (Path, str)):
        values['file'] = None  # Clipboard bitmaps have no original filesystem path.
    result = _invoke(editor, item, _payload(editor, fallback=default, **values),
                     interactive=not name.endswith('.resolve'))
    if result == {'use_default': True} or result is None:
        return default
    if not isinstance(result, str) or not result.strip():
        raise ValueError(f'{item["owner"]} 的 {name} 应返回非空文本或 ctx.default()')
    return result


def frontmatter(editor, path, data, action):
    providers = items(editor, 'frontmatter')
    if not providers:
        raise ValueError('未找到文章信息模组。请恢复模组或在设置中选择自动识别。')
    payload = _payload(editor, path=path, frontmatter=data, action=action)
    result = _invoke(editor, providers[0], payload)
    if result is None or result == {'use_default': True}:
        return data
    if not isinstance(result, dict):
        raise ValueError('Frontmatter 模组需要返回字段字典。')
    return {k: data[k] if k in data and payload['frontmatter'].get(k) == v else v for k, v in result.items()}


def transform_markdown(editor, body):
    providers = items(editor, 'markdown')
    if not providers:
        return body
    value = _invoke(editor, providers[0], _payload(editor, body=body, markdown=body), interactive=False)
    if value == {'use_default': True}:
        return body
    if not isinstance(value, str):
        raise ValueError('Markdown 模组应返回处理后的文本')
    return value


def preview_html(editor, body, html):
    providers = items(editor, 'preview')
    if not providers:
        if items(editor, 'markdown'):
            return '<!doctype html><meta charset="utf-8"><article>' + html + '</article>'
        raise ValueError('未找到预览模组，请检查模组管理或选择其他预览方式。')
    payload = _payload(editor, body=body, markdown=body, html=html, content=html)
    value = _invoke(editor, providers[0], payload, interactive=False)
    if isinstance(value, str) or (isinstance(value, dict) and 'template' in value):
        return value
    raise ValueError('预览模组应返回 HTML 文本或 ctx.render_template 的结果。')


def command(editor, item, start, end, prefix=''):
    """Replace a slash command or selection in one undoable edit, only on success."""
    from writing_markup import expand
    text = editor.body_editor
    start, end = text.index(start), text.index(end)
    before, original = text.get('1.0', start), text.get('1.0', 'end-1c')
    try:
        data = _payload(editor, number=int(expand('{n}', before)[0]), body=original,
                        selection=text.get(start, end) if item['kind'] == 'button' else '')
        value = _invoke(editor, item, data)
        if value is None:
            return 'break'
        if not isinstance(value, str):
            raise ValueError('指令需要返回文本，或者使用 ctx.insert()。')
        if editor.body_editor is not text or original != text.get('1.0', 'end-1c'):
            raise ValueError('文章已切换或发生修改，已取消插入。')
        value, offset = expand(value, before)
        text.focus_set()
        return text.change(start, end, prefix + value, len(prefix) + offset)
    except (ValueError, OSError) as error:
        messagebox.showerror('模组指令未完成', str(error), parent=editor)
        return 'break'


def notify(editor, name, **extra):
    for item in items(editor, 'event'):
        if item['name'] != name:
            continue
        try:
            body = editor.body_editor.get('1.0', 'end-1c')
            result = _invoke(editor, item, _payload(editor, body=body, event=name, **extra))
            if name.startswith('before_') and result is False:
                return False
        except (ValueError, OSError) as exc:
            title = '文章已保存，保存后操作未完成' if name == 'after_save' else '模组事件未完成'
            messagebox.showerror(title, str(exc), parent=editor)
            return False
    return True
